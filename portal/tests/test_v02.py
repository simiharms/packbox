"""v0.2: ETH addresses only, Kostenstelle registry (accepted at once), group-admin mode, chat with internal notes,
handover, manual status with a reason, Kostenstelle CSV import, emails, design check page."""
from __future__ import annotations

import pytest

import json
import re

from conftest import csrf_of, login, make_group, make_user
from test_api import analysed_upload


def place(client, tok, u, **kw):
    return client.post("/api/orders", json=dict(lines=[dict(upload_id=u["id"], part_index=0, material="PA12", qty=1)],
                                                **kw), headers={"X-CSRF-Token": tok})


def order_id(r):
    assert r.status_code == 200, r.text
    return int(re.search(r"/orders/(\d+)", r.json()["url"]).group(1))


def test_kostenstelle_from_registry_is_accepted_at_once(client, portal):
    make_user(portal, "nogroup@example.org")
    from orderportal import costcenters
    with portal.Session() as db:
        costcenters.upsert(db, [dict(number="5-555555", name="Lab of Testing", owner_name="Prof. T",
                                     owner_email="prof@lab.example.org"),
                                dict(number="6-666666", name="Closed", active="no")], "csv")
        db.commit()
    tok = login(client, "nogroup@example.org")
    assert client.get("/api/costcenter?number=5 555 555").json()["ok"] is True
    r = client.get("/api/costcenter?number=6-666666").json()
    assert r["ok"] is False and "no longer active" in r["error"]
    assert "prof@" not in json.dumps(client.get("/api/costcenter?number=5-555555").json())   # no email leaked
    u = analysed_upload(client, portal, tok)
    r = place(client, tok, u, payment_method="kostenstelle", cost_center="1-000000")
    assert r.status_code == 400 and "not in the list" in r.json()["error"]
    oid = order_id(place(client, tok, u, payment_method="kostenstelle", cost_center="5-555555"))
    from orderportal.models import Order
    with portal.Session() as db:
        o = db.get(Order, oid)
        assert o.payment_status == "approved" and o.status == "queued" and o.cost_center == "5-555555"
        assert o.cost_center_name == "Lab of Testing" and o.group_id is None and o.totals["vat"] == 0
    portal.worker.drain(kinds=["email"])
    subjects = {(m["to"], m["subject"]) for m in portal.mailer.sent}
    assert ("nogroup@example.org", f"Order {o.number} accepted") in subjects
    assert any(to == "prof@lab.example.org" and "Kostenstelle 5-555555" in s for to, s in subjects)


def test_kostenstelle_group_admin_mode(client, portal):
    """the optional mode of v0.1: orders of a group with approval wait for its group admin"""
    from orderportal import catalog
    with portal.Session() as db:
        catalog.put(db, "kostenstelle", dict(catalog.DEFAULTS["kostenstelle"], approval="group_admin"))
        db.commit()
    g = make_group(portal)
    make_user(portal, "admin@lab.example.org", group=g, admin=True)
    make_user(portal, "member@lab.example.org", group=g)
    make_user(portal, "other@lab.example.org", group=make_group(portal, "Other", cost_center="9-999999"), admin=True)
    tok = login(client, "member@lab.example.org")
    u = analysed_upload(client, portal, tok)
    oid = order_id(place(client, tok, u, payment_method="kostenstelle", cost_center="1-111111"))
    from orderportal.models import Order
    with portal.Session() as db:
        assert db.get(Order, oid).payment_status == "awaiting_approval"
    client.cookies.clear()
    tok = login(client, "other@lab.example.org")
    assert client.post(f"/approvals/{oid}", data=dict(action="approve", csrf_token=tok)).status_code == 404
    client.cookies.clear()
    tok = login(client, "admin@lab.example.org")
    client.post(f"/approvals/{oid}", data=dict(action="approve", csrf_token=tok))
    with portal.Session() as db:
        o = db.get(Order, oid)
        assert o.payment_status == "approved" and o.status == "queued"


def test_twint_needs_no_group_but_an_eth_address(client, portal):
    portal.cfg.allowed_email_domains = ("ethz.ch", "student.ethz.ch")
    make_user(portal, "s.student@student.ethz.ch")
    make_user(portal, "x@gmail.example")
    tok = login(client, "s.student@student.ethz.ch")
    u = analysed_upload(client, portal, tok)
    order_id(place(client, tok, u, payment_method="twint"))                 # no group needed
    client.cookies.clear()
    tok = login(client, "x@gmail.example")
    u = analysed_upload(client, portal, tok)
    r = place(client, tok, u, payment_method="twint")
    assert r.status_code == 400 and "ETH addresses only" in r.json()["error"]
    client.cookies.clear()
    tok = csrf_of(client, "/register")
    r = client.post("/register", data=dict(name="X", email="y@gmail.example", password="a fine passphrase",
                                           password2="a fine passphrase", accept="1", csrf_token=tok))
    assert r.status_code == 400 and "ETH addresses only" in r.text
    from orderportal.security import email_allowed
    assert email_allowed("a@d-mavt.ethz.ch", ("ethz.ch",)) and not email_allowed("a@notethz.ch", ("ethz.ch",))


def test_chat_and_internal_notes(client, portal):
    make_user(portal, "c1@example.org")
    make_user(portal, "c2@example.org")
    make_user(portal, "op@example.org", "Olga", role="operator")
    tok = login(client, "c1@example.org")
    u = analysed_upload(client, portal, tok)
    oid = order_id(place(client, tok, u, payment_method="twint"))
    assert client.post(f"/api/orders/{oid}/messages", json=dict(body="Is red possible?"),
                       headers={"X-CSRF-Token": tok}).status_code == 200
    assert client.post(f"/api/orders/{oid}/messages", json=dict(body="x", internal=True),
                       headers={"X-CSRF-Token": tok}).status_code == 400      # customers write no internal notes
    client.cookies.clear()
    tok = login(client, "op@example.org")
    client.post(f"/api/orders/{oid}/messages", json=dict(body="Only black, sorry."), headers={"X-CSRF-Token": tok})
    client.post(f"/api/orders/{oid}/messages", json=dict(body="customer may cancel", internal=True),
                headers={"X-CSRF-Token": tok})
    client.post(f"/admin/orders/{oid}/action", data=dict(action="take", csrf_token=tok))
    client.post(f"/admin/orders/{oid}/action", data=dict(action="next_step", note="wait for answer", csrf_token=tok))
    assert "unread customer message" in client.get("/admin").text            # under "Needs you"
    staff_view = client.get(f"/api/orders/{oid}/messages").json()["messages"]
    assert any(m["internal"] for m in staff_view)
    assert "wait for answer" in client.get(f"/admin/orders/{oid}").text
    client.cookies.clear()
    login(client, "c1@example.org")
    view = client.get(f"/api/orders/{oid}/messages").json()["messages"]
    assert [m["body"] for m in view if m["side"] != "system"] == ["Is red possible?", "Only black, sorry."]
    client.cookies.clear()
    login(client, "c2@example.org")
    assert client.get(f"/api/orders/{oid}/messages").status_code == 404     # another customer
    portal.worker.drain(kinds=["email"])
    assert any(m["to"] == "c1@example.org" and "New message" in m["subject"] for m in portal.mailer.sent)
    assert not any("customer may cancel" in m["body"] for m in portal.mailer.sent)      # internal stays internal
    from orderportal.models import Order
    with portal.Session() as db:
        o = db.get(Order, oid)
        assert o.assignee.email == "op@example.org" and o.next_step == "wait for answer"


def test_manual_status_needs_reason_and_tells_customer(client, portal):
    make_user(portal, "c1@example.org")
    make_user(portal, "op@example.org", role="operator")
    tok = login(client, "c1@example.org")
    u = analysed_upload(client, portal, tok)
    oid = order_id(place(client, tok, u, payment_method="twint"))
    client.cookies.clear()
    tok = login(client, "op@example.org")
    from orderportal.models import Order
    client.post(f"/admin/orders/{oid}/action", data=dict(action="set_status", status="shipped", note="",
                                                         csrf_token=tok))
    with portal.Session() as db:
        assert db.get(Order, oid).status != "shipped"
    client.post(f"/admin/orders/{oid}/action", data=dict(action="set_status", status="shipped",
                                                         note="customer picked it up at the desk", csrf_token=tok))
    with portal.Session() as db:
        assert db.get(Order, oid).status == "shipped"
    portal.worker.drain(kinds=["email"])
    assert any(m["to"] == "c1@example.org" and "picked up" in m["subject"] for m in portal.mailer.sent)


def test_costcenter_csv_import(client, portal):
    make_user(portal, "root@example.org", role="admin")
    tok = login(client, "root@example.org")
    text = ("Kostenstelle;Bezeichnung;Verantwortlich;E-Mail;Gueltig_bis;Aktiv\n1-100000;Lab A;Prof A;a@x.org;31.12.2030;1\n"
            "1-200000;Lab B;Prof B;b@x.org;;0\n")
    r = client.post("/admin/costcenters/import", files={"file": ("ks.csv", text.encode("utf-8"), "text/csv")},
                    data=dict(csrf_token=tok), follow_redirects=True)
    assert "2 new" in r.text
    from orderportal import costcenters
    with portal.Session() as db:
        assert costcenters.lookup(db, "1-100000")[0].owner_name == "Prof A"
        assert costcenters.lookup(db, "1-200000")[0] is None
    r = client.post("/admin/costcenters/import", files={"file": ("ks.csv", b"name;x\nfoo;1\n", "text/csv")},
                    data=dict(csrf_token=tok), follow_redirects=True)
    assert "Not imported" in r.text
    assert client.get("/admin/costcenters").status_code == 200 and client.get("/admin/emails").status_code == 200


def test_email_templates_editable(client, portal):
    make_user(portal, "root@example.org", role="admin")
    tok = login(client, "root@example.org")
    r = client.post("/admin/settings/emails", data=dict(value=json.dumps({"ready": {"subject": "Abholbereit: {order}",
                                                                                     "body": "Hallo {name}, {pickup_location}"}}),
                                                        csrf_token=tok), follow_redirects=True)
    assert "Saved" in r.text
    r = client.post("/admin/settings/emails", data=dict(value=json.dumps({"ready": {"subject": "{order", "body": "x"}}),
                                                        csrf_token=tok), follow_redirects=True)
    assert "Not saved" in r.text


def test_design_check_page(client, portal):
    make_user(portal)
    login(client)
    r = client.get("/design-check")
    assert r.status_code == 200 and '"mode": "check"' in r.text
    assert client.get("/reports").status_code == 200


def test_locked_orientation_in_the_netfabb_file(portal):
    """the customer turns the part (here: its +Y side up) and locks it: the STL for netfabb comes turned, so the
    chosen side is up, and its name says LOCKED"""
    import io
    import zipfile
    import trimesh
    from conftest import make_group
    from test_flow import order
    from orderportal import netfabb
    from orderportal.models import Order
    g = make_group(portal, approval_required=False)
    make_user(portal, "m@example.org", group=g)
    Rx = [[1, 0, 0], [0, 0, -1], [0, 1, 0]]                                   # part +Y -> up
    oid = order(portal, "m@example.org", "rules/bracket_holes.stl", qty=2, orientation=dict(R=Rx, locked=True))
    with portal.Session() as db:
        it = db.get(Order, oid).items[0]
        assert it.orientation["locked"] and it.orientation["R"] == [[1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [0.0, 1.0, 0.0]]
        data, missing = netfabb.make_zip(portal.cfg.data_dir, [(it, 2)])
        z = zipfile.ZipFile(io.BytesIO(data))
        name = next(n for n in z.namelist() if n.endswith(".stl"))
        assert "_x2_PA12_LOCKED_" in name and not missing
        turned = trimesh.load(io.BytesIO(z.read(name)), file_type="stl").extents
        glb = portal.cfg.data_dir / "uploads" / it.upload.parts[0]["glb"]
        ext = trimesh.load(glb, force="mesh").extents                       # the part as uploaded
        assert turned == pytest.approx([ext[0], ext[2], ext[1]], abs=1e-3)   # Y and Z swapped by the turn


def test_bad_orientation_refused(portal):
    from conftest import make_group
    from test_flow import order
    import pytest
    g = make_group(portal, approval_required=False)
    make_user(portal, "m@example.org", group=g)
    from orderportal import services
    with pytest.raises(services.Refused):
        order(portal, "m@example.org", "rules/bracket_holes.stl", orientation=dict(R=[[2, 0, 0], [0, 1, 0], [0, 0, 1]],
                                                                                     locked=True))


def test_next_print_countdown(client, portal):
    from datetime import timedelta
    from orderportal.models import Build, now
    r = client.get("/api/next-print").json()
    assert r["kind"] == "none" and r["at"] is None                          # empty queue
    with portal.Session() as db:
        db.add(Build(number="PA12-2026-09999", material="PA12", status="planned", planned_start=now() + timedelta(hours=30)))
        db.commit()
    from orderportal import workload
    workload.invalidate()
    r = client.get("/api/next-print").json()
    assert r["kind"] == "planned" and r["build"] == "PA12-2026-09999" and r["at"].endswith("Z")
    assert 'id="countdown"' in client.get("/").text


def test_tutorial_sandbox(client, portal):
    r = client.get("/tutorial")
    assert r.status_code == 200 and '"mode": "tutorial"' in r.text
    tok = csrf_of(client, "/tutorial")                                     # anonymous: the double-submit token
    q = client.post("/api/tutorial/quote", json=dict(lines=[dict(material="PA12", qty=3, finishes=["dyeing"])]),
                    headers={"X-CSRF-Token": tok})
    assert q.status_code == 200 and q.json()["gross"] > 0
    q = client.post("/api/tutorial/quote", json=dict(lines=[dict(material="TPU", qty=1, finishes=["dyeing"])]),
                    headers={"X-CSRF-Token": tok})
    assert q.status_code == 400                                             # TPU is not dyed: the real rules
    o = client.post("/api/tutorial/orient", json=dict(material="PA12", R=[[1, 0, 0], [0, 1, 0], [0, 0, 1]]),
                    headers={"X-CSRF-Token": tok})
    assert o.status_code == 200 and "verdict" in o.json()
    # a new customer is offered the tutorial once; opening it (or "No thanks") ends the offer
    make_user(portal, "new@example.org")
    login(client, "new@example.org")
    assert 'id="first-tut"' in client.get("/orders").text
    client.get("/tutorial")
    assert 'id="first-tut"' not in client.get("/orders").text
    assert "Tutorial: how to order" in client.get("/workflow").text         # the submenu under Our workflow
