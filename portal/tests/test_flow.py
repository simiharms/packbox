"""orders straight into the packer: automatic batching (fill target, due date), knapsack packing, order ids kept on
every copy, the layout editor (knapsack_edit), release with knapsack's exports, build states rolled up to the orders,
QM, the customer report (PDF) by email, the accounting CSV, the workload."""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from conftest import make_group, make_user
from orderportal import accounting, catalog, packing, services, workload
from orderportal.models import Build, Order, QMRecord, Upload, User, now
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


def test_batching_rules(portal):
    g = make_group(portal, approval_required=False)
    make_user(portal, "m@example.org", group=g)
    oid = order(portal, "m@example.org", "rules/bracket_holes.stl", qty=2)
    with portal.Session() as db:
        o = db.get(Order, oid)
        assert o.status == "queued" and o.payment_status == "approved"       # no approval needed for this group
        assert packing.plan(db) == []                                         # far from full, not due
        o.due_date = now() + timedelta(hours=30)                             # due soon -> proposed
        db.flush()
        made = packing.plan(db, profile="test")
        assert len(made) == 1 and made[0].reason == "due" and made[0].material == "PA12"
        assert packing.plan(db, "PA12", force=True) == []                    # one packing run per material
        db.rollback()
        pk = catalog.get(db, "packing")
        pk["fill_target"] = 0.0001                                            # tiny target -> full
        catalog.put(db, "packing", pk)
        db.flush()
        made = packing.plan(db, profile="test")
        assert len(made) == 1 and made[0].reason == "full"


def test_full_pipeline(portal):
    gk = make_group(portal, "Lab", cost_center="1-234567")
    gs = make_group(portal, "Startup", "startup", None, "twint")
    make_user(portal, "admin@lab.example.org", group=gk, admin=True)
    make_user(portal, "s@startup.example.org", group=gs)
    make_user(portal, "op@example.org", role="operator")
    o1 = order(portal, "admin@lab.example.org", "rules/bracket_holes.stl", qty=3, finishes=["dyeing"])
    o2 = order(portal, "s@startup.example.org", "rules/tube_60x40.stl", qty=2, finishes=["vapor_smoothing"],
               dims=[dict(text="outer diameter", nominal=60, tol=0.3)])
    o3 = order(portal, "s@startup.example.org", "traps/cup_46x46x30.stl", material="TPU", qty=2)
    with portal.Session() as db:
        assert db.get(Order, o1).status == "queued"                         # Kostenstelle in the registry
        for oid in (o2, o3):
            o = db.get(Order, oid)
            assert o.status == "checked" and o.payment_status == "pending"
            from orderportal.models import Payment
            p = Payment(order_id=oid, provider="mock", provider_ref=f"t{oid}", amount_rappen=1, status="paid")
            db.add(p)
            db.flush()
            services.mark_paid(db, o, p)
            assert o.status == "queued"
        db.commit()
    with portal.Session() as db:
        made = packing.plan(db, "PA12", force=True, profile="test") + packing.plan(db, "TPU", force=True, profile="test")
        db.commit()
        assert {b.material for b in made} == {"PA12", "TPU"}
    portal.worker.drain(kinds=["pack"])
    with portal.Session() as db:
        b = db.scalar(select(Build).where(Build.material == "PA12"))
        assert b.status == "review", b.error
        assert b.n_copies == 5 and b.height_mm > 0
        names = sorted(c.knapsack_name for c in b.copies)
        o1n = db.get(Order, o1).number.replace("-", "")
        assert names[0].startswith(o1n) and all(c.placed and c.pose["R"] for c in b.copies)
        assert db.get(Order, o1).status == "packed" and db.get(Order, o2).status == "packed"
        assert db.scalar(select(Build).where(Build.material == "TPU")).n_copies == 2
        bid = b.id
        first = names[0]
    # the layout editor: an invalid move is caught, a valid one saved
    with portal.Session() as db:
        b = db.get(Build, bid)
        res = packing.validate(portal, b, [dict(op="move", part=first, d=[-500, 0, 0])])
        assert not res["ok"] and first in res["invalid"]
        with pytest.raises(services.Refused):
            packing.save_edit(portal, db, b, [dict(op="move", part=first, d=[-500, 0, 0])])
        res = packing.validate(portal, b, [dict(op="move", part=first, d=[0, 0, 1])])
        if res["ok"]:
            packing.save_edit(portal, db, b, [dict(op="move", part=first, d=[0, 0, 1])])
            db.commit()
    packing.LAYOUTS.drop(bid)                                               # the editor also works from disk
    with portal.Session() as db:
        b = db.get(Build, bid)
        assert packing.validate(portal, b, b.edit_moves or [])["ok"]
        op = db.scalar(select(User).where(User.email == "op@example.org"))
        packing.release(portal, db, b, op)
        db.commit()
    portal.worker.drain(kinds=["export"])
    with portal.Session() as db:
        b = db.get(Build, bid)
        assert b.status == "released"
        from pathlib import Path
        for k in ("3mf", "step", "pdf"):
            assert b.files.get(k) and Path(b.files[k]).stat().st_size > 1000, (k, b.files)
        import zipfile
        model = zipfile.ZipFile(b.files["3mf"]).read("3D/3dmodel.model").decode()
        assert db.get(Order, o1).number.replace("-", "") in model           # order ids in the printer file
        with pytest.raises(services.Refused):
            services.set_build_status(db, b, "qm", op)                       # no skipping states
        for s in ("printing", "cooling", "post_processing", "qm"):
            services.set_build_status(db, b, s, op)
        db.commit()
        o = db.get(Order, o2)
        assert o.status == "qm"
        with pytest.raises(services.Refused):
            services.finish_qm(db, o, op)                                    # items not passed yet
        it = o.items[0]
        from orderportal import qm
        plan = it.plan
        assert len(plan) == 1 + 3 and plan[0].source == "customer" and plan[0].nominal == 60      # made at post-processing
        with pytest.raises(services.Refused):
            services.qm_item(db, it, True, op, "")                          # not measured yet
        for m in plan:
            qm.record(db, m, m.nominal + 0.05, op)
        qm.record(db, plan[1], plan[1].nominal + 5, op)                     # out of tolerance
        with pytest.raises(services.Refused):
            services.qm_item(db, it, True, op, "")                          # needs a note
        services.qm_item(db, it, True, op, "dimension 2 is a draft angle, accepted with the customer")
        services.finish_qm(db, o, op)
        db.commit()
        assert db.get(Order, o3).status == "packed"                         # the TPU build is still in review
    portal.worker.drain(kinds=["report", "email"])
    with portal.Session() as db:
        o = db.get(Order, o2)
        assert o.status == "ready" and o.report_sent_at is not None
        from pathlib import Path
        pdf = Path(o.report_path).read_bytes()
        assert pdf.startswith(b"%PDF") and len(pdf) > 20_000
    m = [m for m in portal.mailer.sent if m["subject"].endswith("is ready for pickup")][-1]
    assert m["to"] == "s@startup.example.org" and m["attachments"] == [f"QM-report-{o.number}.pdf"]
    # workload counts the real queue
    with portal.Session() as db:
        w = workload.compute(db, use_cache=False)
        assert w["materials"]["TPU"]["builds_planned"] == 1 and w["materials"]["PA12"]["builds_running"] == 1
        assert w["materials"]["PA12"]["lead_time_h"] > 0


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
