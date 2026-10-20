"""the production flow of v0.3: parts wait for print, an operator downloads them for netfabb and makes the print job
by hand, parts that did not fit move into the next print job (the customer is told), every step of the job is
stamped (who, when), finishing steps per item, QM, the customer report (PDF) by email, pickup, the accounting CSV,
the counts per process step and the workload."""
from __future__ import annotations

import io
import zipfile
from datetime import timedelta

import pytest
from sqlalchemy import select

from conftest import make_group, make_user
from orderportal import accounting, netfabb, production, services, workload
from orderportal.models import Build, Order, User, now
from orderportal.seed import upload as seed_upload


def order(portal, email, rel, material="PA12", qty=2, finishes=(), dims=(), orientation=None):
    with portal.Session() as db:
        u = db.scalar(select(User).where(User.email == email))
        up = seed_upload(portal, db, u, rel)
        db.commit()
        uid = up.id
    portal.worker.drain(kinds=["analyse"])
    with portal.Session() as db:
        u = db.scalar(select(User).where(User.email == email))
        o = services.place_order(db, u, [dict(upload_id=uid, part_index=0, material=material, qty=qty,
                                              finishes=list(finishes), critical_dims=list(dims),
                                              orientation=orientation)])
        db.commit()
        return o.id


def pay(db, oid):
    from orderportal.models import Payment
    o = db.get(Order, oid)
    p = Payment(order_id=oid, provider="mock", provider_ref=f"t{oid}", amount_rappen=1, status="paid")
    db.add(p)
    db.flush()
    services.mark_paid(db, o, p)
    return o


def all_copies(db, *oids):
    return [(it, production.free_copies(it)) for oid in oids for it in db.get(Order, oid).items]


def test_waiting_parts_and_fill(portal):
    g = make_group(portal, approval_required=False)
    make_user(portal, "m@example.org", group=g)
    oid = order(portal, "m@example.org", "rules/bracket_holes.stl", qty=3)
    with portal.Session() as db:
        o = db.get(Order, oid)
        assert o.status == "queued" and o.payment_status == "approved"       # no approval needed for this group
        assert db.scalar(select(Build)) is None                              # nothing is packed or planned by itself
        w = production.waiting(db, "PA12")
        assert len(w) == 1 and w[0][1] == [1, 2, 3]
        s = production.waiting_summary(db)["PA12"]
        assert s["parts"] == 3 and s["orders"] == 1 and 0 < s["fill"] < 1
        assert s["volume_cm3"] == pytest.approx(3 * o.items[0].volume_cm3, rel=1e-3)
        pipe = {p["key"]: p for p in production.pipeline(db)}
        assert pipe["waiting"]["orders"] == 1 and pipe["waiting"]["parts"] == 3 and pipe["new"]["orders"] == 0
        text, kind = production.next_action(o)
        assert kind == "you" and "print job" in text


def test_full_pipeline(portal):
    gk = make_group(portal, "Lab", cost_center="1-234567")
    gs = make_group(portal, "Startup", "startup", None, "twint")
    make_user(portal, "admin@lab.example.org", group=gk, admin=True)
    make_user(portal, "s@startup.example.org", group=gs)
    make_user(portal, "op@example.org", name="Olivia Op", role="operator")
    make_user(portal, "op2@example.org", name="Otto Op", role="operator")
    o1 = order(portal, "admin@lab.example.org", "rules/bracket_holes.stl", qty=3, finishes=["dyeing"])
    o2 = order(portal, "s@startup.example.org", "rules/tube_60x40.stl", qty=2, finishes=["vapor_smoothing"],
               dims=[dict(text="outer diameter", nominal=60, tol=0.3)])
    o3 = order(portal, "s@startup.example.org", "traps/cup_46x46x30.stl", material="TPU", qty=2)
    with portal.Session() as db:
        assert db.get(Order, o1).status == "queued"                         # Kostenstelle in the registry
        for oid in (o2, o3):
            assert db.get(Order, oid).status == "checked"
            assert pay(db, oid).status == "queued"
        db.commit()
        op = db.scalar(select(User).where(User.email == "op@example.org"))
        op2 = db.scalar(select(User).where(User.email == "op2@example.org"))
        # ---- the netfabb download: one STL per part, the copies and the finish in the name, a manifest
        data, missing = netfabb.make_zip(portal.cfg.data_dir, [(it, len(cs)) for it, cs in all_copies(db, o1, o2)],
                                         title="test", made_by="Olivia Op")
        z = zipfile.ZipFile(io.BytesIO(data))
        names = z.namelist()
        n1 = db.get(Order, o1).items[0].part_id
        assert not missing and "manifest.csv" in names and "README.txt" in names
        assert any(n.startswith(f"{n1}_x3_PA12_dyed_") and n.endswith(".stl") for n in names), names
        import trimesh
        stl = next(n for n in names if n.startswith(n1))
        mesh = trimesh.load(io.BytesIO(z.read(stl)), file_type="stl")
        dims = sorted(mesh.extents)
        assert dims == pytest.approx(sorted(db.get(Order, o1).items[0].analysis["dims"]), abs=0.5)
        assert "outer diameter 60.0 ± 0.3" in z.read("manifest.csv").decode("utf-8-sig")
        # ---- the print job, made by hand from the waiting parts (tomorrow 08:00), the customers get the date
        with pytest.raises(services.Refused):
            production.create_job(db, "PA12", all_copies(db, o3), op)        # a job holds one material
        start = now() + timedelta(days=1)
        j = production.create_job(db, "PA12", all_copies(db, o1, o2), op, planned_start=start, notify=True)
        db.commit()
        assert j.status == "planned" and j.n_copies == 5 and j.stamps["planned"]["by"] == "Olivia Op"
        assert db.get(Order, o1).status == "packed" and db.get(Order, o2).status == "packed"
        assert production.waiting(db, "PA12") == []
        with pytest.raises(services.Refused):
            production.create_job(db, "PA12", [(db.get(Order, o1).items[0], [1])], op)   # copy already in a job
        # ---- two brackets did not fit in netfabb: they move to the next print job (made for the next print day)
        it1 = db.get(Order, o1).items[0]
        nxt = production.move_copies(db, j, {it1.id: 2}, op, to="next", notify=True)
        db.commit()
        assert nxt.reason == "overflow" and nxt.n_copies == 2 and j.n_copies == 3
        assert nxt.planned_start.date() == services.add_workdays(start, 1).date()
        o = db.get(Order, o1)
        assert o.status == "packed" and production.is_split(o)
        assert [n for _, n in production.order_jobs(o)] == [1, 2]
        assert production.next_job(db, j).id == nxt.id                     # the next job is reused, not made again
        # back to waiting, then into the next job again (from the Plan print page)
        production.move_copies(db, nxt, {it1.id: 1}, op, to="waiting", notify=False)
        db.commit()
        assert db.get(Order, o1).status == "queued" and production.free_copies(it1) == [3]
        production.add_to_job(db, nxt, [(it1, [3])], op)
        db.commit()
        assert db.get(Order, o1).status == "packed"
        jid, nid = j.id, nxt.id
    portal.worker.drain(kinds=["email"])
    subj = [m["subject"] for m in portal.mailer.sent]
    assert any("printing planned for" in s_ for s_ in subj) and any("printed in the next build" in s_ for s_ in subj)
    mv = [m for m in portal.mailer.sent if "next build" in m["subject"]][-1]
    assert mv["to"] == "admin@lab.example.org" and "2 part(s)" in mv["body"]
    # ---- the steps of the print job, each stamped; no skipping; finishing steps and QM before closing
    with portal.Session() as db:
        b = db.get(Build, jid)
        op = db.scalar(select(User).where(User.email == "op@example.org"))
        op2 = db.scalar(select(User).where(User.email == "op2@example.org"))
        with pytest.raises(services.Refused):
            production.set_job_state(db, b, "qm", op)                       # no skipping
        production.set_job_state(db, b, "printing", op, unit="BU 1 (PA12)")
        with pytest.raises(services.Refused):
            production.move_copies(db, b, {db.get(Order, o2).items[0].id: 1}, op)   # only while planned
        with pytest.raises(services.Refused):
            production.set_job_state(db, b, "cancelled", op)               # a printing job is not cancelled
        production.set_job_state(db, b, "cooling", op2)
        production.undo_job_state(db, b, op2, "pressed too early")         # a mistake: back to printing
        assert b.status == "printing" and "cooling" not in b.stamps
        production.set_job_state(db, b, "cooling", op2)
        production.set_job_state(db, b, "post_processing", op)
        assert b.build_unit == "BU 1 (PA12)" and b.stamps["cooling"]["by"] == "Otto Op"
        assert db.get(Order, o2).status == "post_processing"
        assert db.get(Order, o1).status == "packed"                         # 2 of its brackets are in the next job
        with pytest.raises(services.Refused) as ex:
            production.set_job_state(db, b, "qm", op)                       # finishing steps not ticked yet
        assert "Tick the finishing steps first" in str(ex.value)
        it2 = db.get(Order, o2).items[0]
        assert [k for k, _ in production.item_steps(it2)] == ["blasted", "smoothed"]
        with pytest.raises(services.Refused):
            production.mark_step(db, it2, "dyed", op)                       # not ordered for this item
        for it in (it2, db.get(Order, o1).items[0]):
            for k, _ in production.item_steps(it):
                production.mark_step(db, it, k, op2)
        assert it2.steps["smoothed"]["by"] == "Otto Op"
        production.set_job_state(db, b, "qm", op)
        with pytest.raises(services.Refused):
            production.set_job_state(db, b, "done", op)                     # QM not decided yet
        db.commit()
        o = db.get(Order, o2)
        assert o.status == "qm"
        with pytest.raises(services.Refused):
            services.finish_qm(db, o, op)                                    # items not passed yet
        from orderportal import qm
        plan = it2.plan
        assert len(plan) == 1 + 3 and plan[0].source == "customer" and plan[0].nominal == 60      # made at post-processing
        with pytest.raises(services.Refused):
            services.qm_item(db, it2, True, op, "")                         # not measured yet
        for m in plan:
            qm.record(db, m, m.nominal + 0.05, op)
        qm.record(db, plan[1], plan[1].nominal + 5, op)                     # out of tolerance
        with pytest.raises(services.Refused):
            services.qm_item(db, it2, True, op, "")                         # needs a note
        services.qm_item(db, it2, True, op, "dimension 2 is a draft angle, accepted with the customer")
        it1 = db.get(Order, o1).items[0]
        for m in qm.make_plan(db, it1):
            qm.record(db, m, m.nominal, op)
        services.qm_item(db, it1, True, op, "")
        production.set_job_state(db, b, "done", op)
        services.finish_qm(db, o, op)
        db.commit()
        assert db.get(Order, o1).status == "packed"                         # waits for its brackets in the next job
        assert db.get(Order, o3).status == "queued"                          # the TPU parts still wait
    portal.worker.drain(kinds=["report", "email"])
    with portal.Session() as db:
        o = db.get(Order, o2)
        assert o.status == "ready" and o.report_sent_at is not None
        from pathlib import Path
        pdf = Path(o.report_path).read_bytes()
        assert pdf.startswith(b"%PDF") and len(pdf) > 10_000
        op = db.scalar(select(User).where(User.email == "op@example.org"))
        services.ship(db, o, op, "picked up")
        db.commit()
        # the order page's history: readable, with the operators
        events = production.order_events(db, o)
        lines = [production.describe(e, o) for e in events]
        assert ("Print job", f"{db.get(Build, jid).number} → Post-processing") in lines
        rows = {r["key"]: r for r in production.order_timeline(db, o, events)}
        assert rows["printing"]["by"] == "Olivia Op" and rows["cooling"]["by"] == "Otto Op"
        assert rows["shipped"]["state"] == "done"
        # the banner counts orders, parts and print jobs per step; the overflow job is still planned
        pipe = {p["key"]: p for p in production.pipeline(db)}
        assert pipe["done"]["orders"] == 1 and pipe["planned"]["orders"] == 1 and pipe["planned"]["jobs"] == 1
        assert pipe["waiting"]["parts"] == 2                                 # the TPU cups
        w = workload.compute(db, use_cache=False)
        assert w["materials"]["PA12"]["builds_planned"] == 1 and w["materials"]["TPU"]["queued_copies"] == 2
        assert w["next_print"]["kind"] == "planned" and w["next_print"]["build"] == db.get(Build, nid).number
    m = [m for m in portal.mailer.sent if m["subject"].endswith("is ready for pickup")][-1]
    assert m["to"] == "s@startup.example.org" and m["attachments"] == [f"QM-report-{o.number}.pdf"]


def test_cancel_planned_job_returns_parts(portal):
    g = make_group(portal, approval_required=False)
    make_user(portal, "m@example.org", group=g)
    make_user(portal, "op@example.org", role="operator")
    oid = order(portal, "m@example.org", "rules/bracket_holes.stl", qty=2)
    with portal.Session() as db:
        op = db.scalar(select(User).where(User.email == "op@example.org"))
        b = production.create_job(db, "PA12", all_copies(db, oid), op)
        db.commit()
        assert db.get(Order, oid).status == "packed"
        with pytest.raises(services.Refused):
            services.cancel(db, db.get(Order, oid), op, "x")                 # parts are in a print job
        production.set_job_state(db, b, "cancelled", op)
        db.commit()
        assert db.get(Order, oid).status == "queued" and production.free_copies(db.get(Order, oid).items[0]) == [1, 2]
        services.cancel(db, db.get(Order, oid), op, "customer changed the design")
        db.commit()
        assert db.get(Order, oid).status == "cancelled"


def test_knapsack_learning_data_untouched(portal, monkeypatch):
    """the portal uses knapsack's rule book read-only: no packing, no learning data written or read"""
    import os
    from pathlib import Path
    import knapsack_learn
    assert os.environ["KNAPSACK_LEARN_DIR"] == str(portal.cfg.data_dir / "knapsack-learning-unused")

    def boom(*a, **k):
        raise AssertionError("the portal touched knapsack's learning data")
    for name in ("log_job", "log_parts", "learned_weights"):
        monkeypatch.setattr(knapsack_learn, name, boom)
    import knapsack_core
    monkeypatch.setattr(knapsack_core, "pack", boom)
    g = make_group(portal, approval_required=False)
    make_user(portal, "m@example.org", group=g)
    oid = order(portal, "m@example.org", "rules/bracket_holes.stl", qty=1)
    with portal.Session() as db:
        it = db.get(Order, oid).items[0]
        assert it.analysis.get("suggestions") is not None                   # the design check ran
        from orderportal import analysis
        t = analysis.load_template(portal.cfg.data_dir, it.upload, 0, {})
        r = analysis.issues_in(t, [[1, 0, 0], [0, 0, -1], [0, 1, 0]], "PA12")   # the orientation check
        assert "verdict" in r
    d = Path(os.environ["KNAPSACK_LEARN_DIR"])
    assert not d.exists() or not any(d.rglob("*"))


def test_accounting_csv(portal):
    g = make_group(portal, approval_required=False, cost_center="7-777777")
    make_user(portal, "m@example.org", name="Max Muster", group=g)
    make_user(portal, "evil@example.org", name='=HYPERLINK("http://evil.example","x")', group=g)
    oid = order(portal, "m@example.org", "rules/bracket_holes.stl", qty=1)
    oid2 = order(portal, "evil@example.org", "rules/bracket_holes.stl", qty=1)
    with portal.Session() as db:
        o = db.get(Order, oid)
        o.status, o.ready_at = "ready", now()
        o2 = db.get(Order, oid2)
        o2.status, o2.ready_at = "ready", now()
        db.commit()
        t = now()
        data, n, total = accounting.export_csv(db, t.year, t.month)
        db.commit()
        assert "'=HYPERLINK" in data and not __import__("re").search(r';"?=HYPERLINK', data)         # no formula injection
        assert n == 2 and data.startswith("﻿") and "7-777777" in data and "Max Muster" in data
        assert f"{o.totals['net']:.2f}" in data
        data2, _, _ = accounting.export_csv(db, t.year, t.month)
        assert ";yes" in data2.splitlines()[1]                              # flagged as exported before
        prev = t.replace(day=1) - timedelta(days=1)
        assert accounting.export_csv(db, prev.year, prev.month)[1] == 0
