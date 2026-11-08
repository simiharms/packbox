"""v0.4: the worth-it rule (half the build height at 5 % packing density), knapsack 5 next to the portal (pull the
orders into knapsack, its result, take it over - against a stand-in of knapsack's app), the page tours, and the start
of the portal when an older one still runs on the port."""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from conftest import PORTAL, login, make_group, make_user
from fake_knapsack import Fake
from orderportal import __version__
from test_flow import order


@pytest.fixture
def fake():
    f = Fake()
    yield f
    f.close()


def until(pred, timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.1)
    return False


def staff_login(client, portal, email="op@example.org"):
    make_user(portal, email, "Olga Op", role="operator")
    return login(client, email)


# ------------------------------------------------------------------ the worth-it rule
def test_worth_rule_half_the_height_at_5_percent(portal):
    from orderportal import knapsack_bridge as ks, production
    box = 380 * 284 * 380 / 1000.0
    with portal.Session() as db:
        w = production.worth_cm3(db)
        assert abs(w - 0.05 * 0.5 * box) < 1e-6 and round(w) == 1025
        assert production.worth_rule(db) == "half the build height at 5 % packing density"
        # the owner's example: a print of half the build height at 5 % packing density is worth it
        half = dict(settings=dict(box=[380, 284, 380]), used_height_mm=190.0,
                    part_volume_cm3=0.05 * 380 * 284 * 190 / 1000.0, density=dict(used=0.05, box=0.025))
        v = ks.verdict(db, half)
        assert v["worth"] and v["height_share"] == 0.5 and v["share"] == 1.0 and v["density_used"] == 0.05
        assert not ks.verdict(db, dict(half, part_volume_cm3=0.045 * 380 * 284 * 190 / 1000.0))["worth"]
        # the same parts lower and denser, or the full height at a lower density: as worth it (the part volume counts)
        assert ks.verdict(db, dict(half, used_height_mm=95.0, density=dict(used=0.10)))["worth"]
        assert ks.verdict(db, dict(half, used_height_mm=380.0, part_volume_cm3=0.03 * box))["worth"]


def test_worth_rule_on_the_pages_and_in_the_settings(client, portal):
    from orderportal import production
    g = make_group(portal, approval_required=False)
    make_user(portal, "m@example.org", group=g)
    oid = order(portal, "m@example.org", "rules/bracket_holes.stl", qty=10)
    tok = staff_login(client, portal)
    with portal.Session() as db:
        from orderportal.models import Order
        vol = db.get(Order, oid).items[0].volume_cm3 * 10
        s = production.waiting_summary(db)["PA12"]
        assert abs(s["fill"] - round(vol / production.worth_cm3(db), 3)) < 1e-9 and s["worth_cm3"] == 1025
    rule = "half the build height at 5 % packing density"
    for path in ("/admin", "/admin/plan", "/admin/knapsack", "/workload"):
        assert rule in client.get(path).text, path
    # the admin changes the rule: worth_density 0 is refused, 6 % at half the height is taken
    make_user(portal, "ad@example.org", "Ada Admin", role="admin")
    tok = login(client, "ad@example.org")
    from orderportal import catalog
    with portal.Session() as db:
        pk = catalog.get(db, "packing")
    r = client.post("/admin/settings/packing", data=dict(csrf_token=tok, value=json.dumps(dict(pk, worth_density=0))),
                    follow_redirects=False)
    with portal.Session() as db:
        assert catalog.get(db, "packing")["worth_density"] == 0.05
    client.post("/admin/settings/packing", data=dict(csrf_token=tok, value=json.dumps(dict(pk, worth_density=0.06))))
    with portal.Session() as db:
        assert round(production.worth_cm3(db)) == round(0.06 * 0.5 * 380 * 284 * 380 / 1000)
        assert production.worth_rule(db) == "half the build height at 6 % packing density"


def test_deadline_7_days_and_the_flag_2_days_before(client, portal, fake):
    """orders are due 7 days after they are placed; 2 days before the due date an order is flagged and its build is
    worth printing now, full or not - on Production, Plan print, knapsack, the board and knapsack's verdict"""
    from datetime import timedelta
    from orderportal import knapsack_bridge as ks, production, services
    from orderportal.models import Order, User, now
    g = make_group(portal, approval_required=False)
    make_user(portal, "m@example.org", group=g)
    oid = order(portal, "m@example.org", "rules/bracket_holes.stl", qty=1)
    with portal.Session() as db:
        o = db.get(Order, oid)
        assert o.due_date == services.standard_due(o.placed_at, {"deadline_days": 7})
        assert 7 <= (o.due_date - o.placed_at).days <= 9 and o.due_date.weekday() < 5
        s = production.waiting_summary(db)["PA12"]
        assert s["fill"] < 1 and not s["urgent"] and not s["print_now"]          # one small part: not worth it
        o.due_date = now() + timedelta(days=1, hours=12)                          # 1.5 days left: flagged
        db.commit()
        o = db.get(Order, oid)
        assert production.urgency(o) == "due" and production.urgency(o, 1.0) == ""
        s = production.waiting_summary(db)["PA12"]
        assert s["urgent"] == [o] and s["print_now"] and s["flag_days"] == 2.0
        assert production.next_action(o)[0].endswith("put it into a print job now")
        number = o.number
    tok = staff_login(client, portal)
    dash = client.get("/admin").text
    assert "PA12: print now" in dash and number in dash and "due within 2 days" in dash
    for path in ("/admin/plan", "/admin/knapsack"):
        page = client.get(path).text
        assert "⚑" in page and 'data-days="2.0"' in page and "Tick the flagged ones (due within 2 days)" in page, path
    assert "due " in client.get("/admin/orders").text
    # knapsack's result with the flagged order: print now, although not worth it by volume
    portal.cfg.knapsack = fake.url
    with portal.Session() as db:
        it = db.get(Order, oid).items[0]
        uid = db.scalar(__import__("sqlalchemy").select(User.id).where(User.email == "op@example.org"))
        pid = ks.pull(portal, [(it, production.free_copies(it))], db.get(User, uid))
    assert until(lambda: ks.PULLS[pid]["status"] != "running")
    fake.pack({fake.order[0]: 1}, height=40.0, volume=30.0)
    panel = client.get("/admin/knapsack/result").text
    assert "Print now - for the due dates" in panel and number in panel and "Not worth printing yet" not in panel
    with portal.Session() as db:
        v = ks.result(portal, db)["verdict"]
        assert not v["worth"] and v["print_now"] and v["urgent"][0]["number"] == number
        db.get(Order, oid).due_date = now() - timedelta(hours=3)
        db.commit()
        assert production.urgency(db.get(Order, oid)) == "overdue"
    assert "overdue" in client.get("/admin").text
    # the settings: flag_days cannot be longer than the deadline
    make_user(portal, "ad@example.org", "Ada Admin", role="admin")
    tok = login(client, "ad@example.org")
    from orderportal import catalog
    with portal.Session() as db:
        pk = catalog.get(db, "packing")
    client.post("/admin/settings/packing", data=dict(csrf_token=tok, value=json.dumps(dict(pk, flag_days=9))))
    with portal.Session() as db:
        assert catalog.get(db, "packing")["flag_days"] == 2


# ------------------------------------------------------------------ knapsack next to the portal
def two_orders(portal):
    """a PA12 bracket x4 with the orientation locked by the customer, goal accuracy, critical holes, kept together;
    a PA12 tube (a STEP file) x1"""
    from orderportal.models import Order
    g = make_group(portal, approval_required=False)
    make_user(portal, "m@example.org", group=g)
    R = [[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]]
    oa = order(portal, "m@example.org", "rules/bracket_holes.stl", qty=4, orientation=dict(R=R, locked=True))
    ob = order(portal, "m@example.org", "rules/tube_60x40.step", qty=1)
    with portal.Session() as db:
        a = db.get(Order, oa).items[0]
        a.goal, a.holes_critical, a.grouped = "accuracy", True, True
        db.commit()
        assert db.get(Order, oa).status == "queued" and db.get(Order, ob).status == "queued"
        return oa, ob, a.id, db.get(Order, ob).items[0].id


def test_pull_pack_take_over(portal, fake):
    from orderportal import knapsack_bridge as ks, production
    from orderportal.models import Build, Order, User
    portal.cfg.knapsack = fake.url
    oa, ob, ia, ib = two_orders(portal)
    uid = make_user(portal, "op@example.org", "Olga Op", role="operator")
    with portal.Session() as db:
        a, b = db.get(Order, oa).items[0], db.get(Order, ob).items[0]
        pa_id, pb_id = a.part_id, b.part_id
        pid = ks.pull(portal, [(a, production.free_copies(a)), (b, production.free_copies(b))], db.get(User, uid))
    assert until(lambda: ks.PULLS[pid]["status"] != "running")
    assert ks.PULLS[pid]["status"] == "done", ks.PULLS[pid]
    pa, pb = (fake.parts[u] for u in fake.order)
    # named by part id, with the customer's settings: the locked part as STL turned to its locked orientation (knapsack
    # keeps it upright), the STEP file as it was uploaded
    import io
    import trimesh
    assert pa["source"] == f"{pa_id}_bracket_holes.stl"
    assert pa["qty"] == 4 and pa["rules"] == dict(orientation="upright", priority="accuracy", holes_critical=True,
                                                  grouping="grouped")
    with portal.Session() as db:
        a = db.get(Order, oa).items[0]
        glb = portal.cfg.data_dir / "uploads" / a.upload.parts[0]["glb"]
        ex = trimesh.load(glb, force="mesh").extents
        src = (portal.cfg.data_dir / "uploads" / db.get(Order, ob).items[0].upload.stored_name).read_bytes()
    turned = trimesh.load(io.BytesIO(pa["data"]), file_type="stl").extents
    assert abs(turned[1] - ex[2]) < 0.01 and abs(turned[2] - ex[1]) < 0.01                  # y and z swapped
    assert pb["source"] == f"{pb_id}_tube_60x40.step" and pb["query"]["step_mode"] == "file" and pb["qty"] == 1
    assert pb["data"] == src and pb["rules"] == dict(orientation="auto")
    assert all(h.get("X-Knapsack") == "1" for m, _, h in fake.requests if m != "GET")
    assert not any(p.startswith("/api/pack") for _, p, _ in fake.requests)          # the portal never packs
    with portal.Session() as db:
        assert db.get(Order, oa).items[0].steps["knapsack"]["by"] == "Olga Op"
        assert db.get(Order, oa).status == "queued"                                  # pulled, not planned
    # pulled again: knapsack keeps the part and gets the new number of copies
    with portal.Session() as db:
        a = db.get(Order, oa).items[0]
        pid = ks.pull(portal, [(a, production.free_copies(a)[:2])], db.get(User, uid))
    assert until(lambda: ks.PULLS[pid]["status"] != "running")
    assert len(fake.parts) == 2 and fake.parts[pa["uid"]]["qty"] == 2
    fake.parts[pa["uid"]]["qty"] = 4
    # the operator packs in knapsack: 3 brackets and the tube fit, 1 bracket did not; a part of knapsack's own too
    jid = fake.pack({pa["uid"]: 3, pb["uid"]: 1}, {pa["uid"]: 1}, height=120.0, volume=400.0,
                    extra_rows=[dict(part="bolt_1", source="bolt.stl", placed=True),
                                dict(part="cage_1", source="(generated cage)", placed=True)])
    with portal.Session() as db:
        r = ks.result(portal, db)
        assert r["id"] == jid and r["material"] == "PA12" and r["material_ok"] and r["placed"] == 4
        assert r["foreign"] == ["bolt"] and not r["verdict"]["worth"] and r["verdict"]["share"] == round(400 / 1025.24, 3)
        rows = {x["part_id"]: x for x in r["rows"]}
        assert (rows[pa_id]["take"], rows[pa_id]["rest"], rows[pb_id]["take"]) == (3, 1, 1)
        job, nxt, _ = ks.take_over(portal, db, jid, db.get(User, uid), planned_start=datetime(2030, 5, 6, 6),
                                   notify=True, overflow="next")
        db.commit()
        jb, nb = job.id, nxt.id
    with portal.Session() as db:
        job, nxt = db.get(Build, jb), db.get(Build, nb)
        assert job.reason == "knapsack" and job.n_copies == 4 and job.summary["knapsack"]["job"] == jid
        assert job.summary["worth"]["volume_cm3"] == 400.0 and job.height_mm == 120.0
        assert nxt.reason == "overflow" and nxt.n_copies == 1 and nxt.planned_start.day == 7
        assert db.get(Order, oa).status == "packed" and production.is_split(db.get(Order, oa))
        # the same result again: refused
        with pytest.raises(ks.Refused, match="already print job"):
            ks.take_over(portal, db, jid, db.get(User, uid))
    portal.worker.drain(kinds=["email"])
    subj = [m["subject"] for m in portal.mailer.sent if m["to"] == "m@example.org"]
    assert sum("printing planned for" in s for s in subj) == 2 and sum("next build" in s for s in subj) == 1
    # knapsack's 3MF and report into the print job's folder; the parts with nothing left waiting leave knapsack
    ks.after_take_over(portal, jb, fake.url, jid, tidy=True)
    assert until(lambda: ks.FETCHES.get(jb, {}).get("status") not in (None, "running"))
    with portal.Session() as db:
        job = db.get(Build, jb)
        assert job.files["3mf"] == f"{job.number}_knapsack.3mf" and not job.files["fetch_error"]
        assert (portal.cfg.data_dir / "builds" / job.number / job.files["3mf"]).read_bytes() == f"3mf of {jid}".encode()
    assert fake.parts == {}


def test_report_shows_where_the_parts_were_but_only_the_customers_own(portal, fake, monkeypatch):
    """the QM report draws the customer's copies in the build unit from knapsack's layout - the other customers'
    parts of the same build are never drawn (their designs are their intellectual property)"""
    import numpy as np
    from orderportal import knapsack_bridge as ks, layout_view, production, reports
    from orderportal.models import Build, Order, User
    portal.cfg.knapsack = fake.url
    g = make_group(portal, approval_required=False)
    make_user(portal, "m@example.org", group=g)
    make_user(portal, "other@example.org", "Other Customer", group=g)
    oa = order(portal, "m@example.org", "rules/bracket_holes.stl", qty=2)
    ob = order(portal, "other@example.org", "rules/plate_150x100x3.stl", qty=1)
    uid = make_user(portal, "op@example.org", "Olga Op", role="operator")
    with portal.Session() as db:
        picks = [(it, production.free_copies(it)) for oid in (oa, ob) for it in db.get(Order, oid).items]
        pid = ks.pull(portal, picks, db.get(User, uid))
    assert until(lambda: ks.PULLS[pid]["status"] != "running")
    jid = fake.pack({u: fake.parts[u]["qty"] for u in fake.order})
    with portal.Session() as db:
        b, _, _ = ks.take_over(portal, db, jid, db.get(User, uid), notify=False)
        db.commit()
        bid = b.id
    ks.after_take_over(portal, bid, fake.url, jid, tidy=False)
    assert until(lambda: ks.FETCHES.get(bid, {}).get("status") not in (None, "running"))
    with portal.Session() as db:
        b = db.get(Build, bid)
        assert len(b.files["geom"]) == 2 and all((c.pose or {}).get("m") and c.pose.get("key") for c in b.placed_copies)
        for oid in (oa, ob):
            db.get(Order, oid).status = "ready"
        db.commit()
    drawn = []
    real_draw = layout_view.draw
    monkeypatch.setattr(layout_view, "draw", lambda page, x, y, w, h, parts, box, kr: (
        drawn.append([(label, V) for label, V, F in parts]), real_draw(page, x, y, w, h, parts, box, kr)))
    path = reports.make_report(portal, oa)
    assert path.exists() and path.stat().st_size > 10_000
    labels = [label for label, _ in drawn[0]]
    assert labels == ["1.1", "1.2"]                                     # the two brackets of this order, nothing else
    with portal.Session() as db:
        b = db.get(Build, bid)
        mine = sorted((c for c in b.placed_copies if c.item.order_id == oa), key=lambda c: c.copy_no)
        offsets = []
        for (label, V), c in zip(drawn[0], mine):                      # each copy placed by its own matrix
            M = np.asarray(c.pose["m"], float).reshape(3, 4)
            offsets.append(V.mean(axis=0) - M[:, 3])
            assert (V.min(axis=0) > -60).all() and (V.max(axis=0) < [440, 344, 440]).all()
        assert np.allclose(offsets[0], offsets[1])                      # the same part, 70 mm apart
        assert np.isclose(drawn[0][1][1][:, 0].mean() - drawn[0][0][1][:, 0].mean(), 70.0)
    drawn.clear()
    reports.make_report(portal, ob)                                     # the other customer: only their plate
    assert [label for label, _ in drawn[0]] == ["1.1"]


def test_take_over_refuses_a_wrong_material(portal, fake):
    from orderportal import knapsack_bridge as ks, production
    from orderportal.models import Order, User
    portal.cfg.knapsack = fake.url
    oa, ob, ia, ib = two_orders(portal)
    uid = make_user(portal, "op@example.org", "Olga Op", role="operator")
    with portal.Session() as db:
        a = db.get(Order, oa).items[0]
        pid = ks.pull(portal, [(a, production.free_copies(a))], db.get(User, uid))
    assert until(lambda: ks.PULLS[pid]["status"] != "running")
    jid = fake.pack({fake.order[0]: 4}, material="TPU")
    with portal.Session() as db:
        with pytest.raises(ks.Refused, match="set the material"):
            ks.take_over(portal, db, jid, db.get(User, uid))
    # knapsack not running: a clear message
    portal.cfg.knapsack = "http://127.0.0.1:9"
    with portal.Session() as db:
        with pytest.raises(ks.Unavailable):
            ks.result(portal, db)


def test_knapsack_page(client, portal, fake):
    from orderportal import knapsack_bridge as ks
    portal.cfg.knapsack = fake.url
    portal.cfg.knapsack_public_url = fake.url
    oa, ob, ia, ib = two_orders(portal)
    make_user(portal, "c@example.org")
    login(client, "c@example.org")
    for path in ("/admin/knapsack", "/admin/knapsack/state", "/admin/knapsack/result"):
        assert client.get(path).status_code == 403, path
    tok = staff_login(client, portal)
    r = client.get("/admin/knapsack")
    assert r.status_code == 200 and "Pull orders into knapsack" in r.text and 'id="ks-frame"' in r.text
    assert f"frame-src {fake.url};" in r.headers["content-security-policy"]
    assert "frame-src" not in client.get("/admin").headers["content-security-policy"]
    assert 'data-order-tick' in r.text and f'name="n_{ia}" value="4"' in r.text
    # pull the bracket order through the page
    r = client.post("/admin/knapsack/pull", data=dict(csrf_token=tok, material="PA12", sel=[ia], **{f"n_{ia}": "4"}),
                    follow_redirects=False)
    pid = re.search(r"pull=(\w+)", r.headers["location"]).group(1)
    assert until(lambda: ks.PULLS[pid]["status"] != "running")
    st = client.get(f"/admin/knapsack/state?pull={pid}").json()
    assert st["running"] and st["portal_parts"] == 1 and st["pull"]["status"] == "done" and st["pull"]["copies"] == 4
    assert "in knapsack: 4 copies" in client.get("/admin/knapsack").text
    # knapsack packs; the page's result panel and the take-over
    jid = fake.pack({fake.order[0]: 4}, height=190.0, density=0.06)
    panel = client.get("/admin/knapsack/result").text
    assert jid in panel and "Worth printing" in panel and "Create the print job from knapsack" in panel
    r = client.post("/admin/knapsack/take-over", data=dict(csrf_token=tok, job=jid, start="2030-05-06T08:00",
                                                          notify="1", overflow="waiting", tidy="1"),
                    follow_redirects=False)
    bid = int(re.search(r"/admin/builds/(\d+)", r.headers["location"]).group(1))
    assert until(lambda: ks.FETCHES.get(bid, {}).get("status") not in (None, "running"))
    page = client.get(f"/admin/builds/{bid}").text
    assert "knapsack's layout" in page and "3MF for HP SmartStream" in page and "Worth printing" in page
    f = client.get(f"/admin/builds/{bid}/file/3mf")
    assert f.status_code == 200 and f.content == f"3mf of {jid}".encode()
    assert client.get(f"/admin/builds/{bid}/file/exe").status_code == 404
    assert "Taken over" in client.get("/admin/knapsack/result").text
    # Plan print's "Pull into knapsack": with knapsack off, back to Plan print with the reason
    portal.cfg.knapsack = "off"
    r = client.post("/admin/knapsack/pull", data=dict(csrf_token=tok, material="PA12", back="plan", sel=[ib],
                                                     **{f"n_{ib}": "1"}), follow_redirects=False)
    assert r.headers["location"] == "/admin/plan#PA12"
    assert "switched off" in client.get("/admin/knapsack").text


def test_knapsack_env_keeps_knapsacks_own_learning_folder(portal, monkeypatch):
    from orderportal import context, knapsack_bridge as ks
    monkeypatch.setattr(context, "ORIGINAL_LEARN_DIR", "/home/someone/.knapsack/learning")
    monkeypatch.setenv("PORTAL_SECRET_KEY", "x" * 40)
    env = ks.knapsack_env()
    assert os.environ["KNAPSACK_LEARN_DIR"].endswith("knapsack-learning-unused")      # the portal's private one
    assert env["KNAPSACK_LEARN_DIR"] == "/home/someone/.knapsack/learning"            # knapsack's own
    assert not any(k.startswith("PORTAL_") for k in env)
    monkeypatch.setattr(context, "ORIGINAL_LEARN_DIR", None)
    assert "KNAPSACK_LEARN_DIR" not in ks.knapsack_env()


# ------------------------------------------------------------------ the tours
TOUR = re.compile(r'<script type="application/json" id="page-tour">(.*?)</script>', re.S)
TAG = re.compile(r"<([a-zA-Z][\w-]*)((?:\s+[\w:-]+(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+))?)*)\s*/?>")
ATTR = re.compile(r"([\w:-]+)(?:\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+))?")
SEL = re.compile(r"^([a-z][\w-]*)?((?:[#.][\w-]+)*)((?:\[[\w-]+(?:=\"?[^\]\"]*\"?)?\])*)$")
# steps that are on a page only in some states (nothing planned, no next print ...)
SOMETIMES = {"#countdown", ".next-box", "[data-tour=download]", "[data-tour=create]", "[data-tour=table]",
             "[data-tour=pull]", "[data-tour=knapsack]", "[data-tour=move]", "#chat", ".chat", "#sum",
             "[data-tour=list]", "[data-tour=previous]"}          # v0.6: a customer's current / previous orders


def matches(html, sel):
    """does a simple compound selector (tag, #id, .class, [attr=value]) match an element of the page?"""
    m = SEL.match(sel.strip())
    assert m, f"unsupported selector {sel!r}"
    tag, idcls, attrs = m.group(1), m.group(2), m.group(3)
    ids = re.findall(r"#([\w-]+)", idcls)
    classes = re.findall(r"\.([\w-]+)", idcls)
    want = [(k, v.strip('"') if v else None) for k, v in re.findall(r"\[([\w-]+)(?:=([^\]]*))?\]", attrs)]
    for t in TAG.finditer(html):
        if tag and t.group(1).lower() != tag:
            continue
        a = {k: (v or "").strip("\"'") for k, v in ATTR.findall(t.group(2))}
        if ids and a.get("id") not in ids:
            continue
        if not set(classes) <= set(a.get("class", "").split()):
            continue
        if all(k in a and (v is None or a[k] == v) for k, v in want):
            return True
    return False


def test_page_tours(client, portal):
    from orderportal.models import Build, Order
    oa, ob, ia, ib = two_orders(portal)
    from orderportal import production
    from orderportal.models import User
    tok = staff_login(client, portal)
    with portal.Session() as db:
        op = db.scalar(__import__("sqlalchemy").select(User).where(User.email == "op@example.org"))
        a = db.get(Order, oa).items[0]
        b = production.create_job(db, "PA12", [(a, production.free_copies(a))], op, planned_start=datetime(2030, 5, 6))
        db.commit()
        bid = b.id
    staff_pages = ["/admin", "/admin/orders", "/admin/plan", "/admin/knapsack", "/admin/builds",
                   f"/admin/builds/{bid}", f"/admin/orders/{oa}"]
    chain = []
    for path in staff_pages:
        html = client.get(path).text
        m = TOUR.search(html)
        assert m and "data-tour-start" in html and "/static/tour.js" in html, path
        t = json.loads(m.group(1))
        assert t["name"] and len(t["steps"]) >= 3, path
        for s in t["steps"]:
            assert s["title"] and len(s["text"]) > 30, (path, s)
            alts = [x.strip() for x in s["sel"].split(",")]
            assert any(matches(html, x) for x in alts) or set(alts) & SOMETIMES, (path, s["sel"])
        if t.get("next"):
            chain.append((path, t["next"]["href"]))
    # the backend's tours lead from one page to the next
    assert chain == [("/admin", "/admin/orders"), ("/admin/orders", "/admin/plan"), ("/admin/plan", "/admin/knapsack"),
                     ("/admin/knapsack", "/admin/builds")]
    # customers: home, their orders, an order, a new order, the design check; the tutorial keeps its own coach marks
    client.post("/logout", data=dict(csrf_token=tok))
    login(client, "m@example.org")
    for path in ("/", "/orders", f"/orders/{oa}", "/orders/new", "/design-check"):
        html = client.get(path).text
        m = TOUR.search(html)
        assert m and "data-tour-start" in html, path
        for s in json.loads(m.group(1))["steps"]:
            alts = [x.strip() for x in s["sel"].split(",")]
            assert any(matches(html, x) for x in alts) or set(alts) & SOMETIMES, (path, s["sel"])
    t = client.get("/tutorial").text
    assert "page-tour" not in t and "tutorial.js" in t
    assert "import { createTour } from './tour.js'" in client.get("/static/tutorial.js").text
    # no popup over a tour
    from datetime import timedelta
    from orderportal.models import Popup, now
    with portal.Session() as db:
        db.add(Popup(title="Holiday", body="closed", starts_at=now() - timedelta(days=1), ends_at=now() + timedelta(days=2)))
        db.commit()
    assert 'id="popup"' in client.get("/orders").text and 'id="popup"' not in client.get("/orders?tour=1").text


# ------------------------------------------------------------------ starting the portal (Errno 48)
def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def run_portal(data, port, *args, log=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("PORTAL_")}
    env.update(PORTAL_DATA_DIR=str(data), PORTAL_KNAPSACK="off", PORTAL_WORKER="off", PORTAL_RATE_LIMITS="0")
    cmd = [sys.executable, str(PORTAL / "run_portal.py"), "--no-browser", "--no-seed", "--port", str(port), *args]
    if log is None:
        return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=120)
    return subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT)


def health(port):
    from orderportal import launch
    return launch.portal_at("127.0.0.1", port)


def test_a_new_start_replaces_an_older_portal(tmp_path):
    from orderportal import launch
    port = free_port()
    la, lb = open(tmp_path / "a.log", "w"), open(tmp_path / "b.log", "w")
    a = run_portal(tmp_path / "data", port, log=la)
    try:
        assert until(lambda: health(port) is not None, 60), (tmp_path / "a.log").read_text()
        info = health(port)
        assert info["version"] == __version__ and info["control"]
        assert launch.read_pid_file(tmp_path / "data")["pid"] == a.pid
        b = run_portal(tmp_path / "data", port, log=lb)                    # the second start: the older one stops
        try:
            a.wait(60)
            assert until(lambda: health(port) is not None and launch.read_pid_file(tmp_path / "data").get("pid") == b.pid, 60)
            assert "is still running on port" in (tmp_path / "b.log").read_text()
            out = run_portal(tmp_path / "data", port, "--stop")
            assert out.returncode == 0 and "stopped" in out.stdout, out.stdout + out.stderr
            b.wait(60)
            assert not (tmp_path / "data" / "portal.pid").exists()
        finally:
            if b.poll() is None:
                b.kill()
    finally:
        if a.poll() is None:
            a.kill()


def test_another_program_on_the_port_and_an_old_portal(tmp_path):
    """a program that is not the portal keeps its port (the next one is used); a v0.3 portal is recognised"""
    from orderportal import launch

    class Old(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = b'{"ok": true}' if self.path == "/healthz" else b"<title>Orders \xc2\xb7 HP MJF order portal</title>"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class Other(Old):
        def do_GET(self):
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
    old, other = ThreadingHTTPServer(("127.0.0.1", 0), Old), ThreadingHTTPServer(("127.0.0.1", 0), Other)
    for s in (old, other):
        Thread(target=s.serve_forever, daemon=True).start()
    try:
        assert launch.portal_at("127.0.0.1", old.server_address[1]) == dict(app="order-portal", version="0.3 or older",
                                                                           control=False)
        port = other.server_address[1]
        assert launch.portal_at("127.0.0.1", port) is None and not launch.port_free("127.0.0.1", port)
        said = []
        p = launch.choose_port("127.0.0.1", port, tmp_path, log=said.append)
        assert p != port and launch.port_free("127.0.0.1", p)
        assert "used by another program" in said[0] and f"using port {p}" in said[-1]
    finally:
        for s in (old, other):
            s.shutdown()
            s.server_close()


def test_control_shutdown_needs_the_token(client, app):
    class Server:
        should_exit = False
    assert client.post("/api/control/shutdown").status_code == 404                   # no token: not a v0.4 start
    app.state.control_token, app.state.server = "t" * 43, Server()
    assert client.post("/api/control/shutdown", headers={"X-Portal-Control": "t" * 43}).status_code == 404  # not local
    assert not app.state.server.should_exit
    h = client.get("/healthz").json()
    assert h == dict(ok=True, app="order-portal", version=__version__, control=True)
    assert f"order portal {__version__}" in client.get("/").text
