"""v0.6: customers see only their own orders; project group requests (one click for the operator); the order list
and page (thumbnails, current / previous, order again, when and where, messages in a panel); the workload as build
unit height, for staff only; the customer's settings for the operators; browser error reports."""
from __future__ import annotations

import re
from datetime import datetime

from conftest import csrf_of, login, make_group, make_user, upload
from test_flow import order


def staff_login(client, portal, email="op@example.org"):
    make_user(portal, email, "Olga Op", role="operator")
    return login(client, email)


def last_mail(portal, to):
    for m in reversed(portal.mailer.sent):
        if m["to"] == to:
            return m
    raise AssertionError(f"no mail to {to}")


# ------------------------------------------------------------------ only one's own orders
def test_group_admin_sees_only_what_waits_for_approval(client, portal):
    from orderportal.models import Order
    g = make_group(portal, name="Lab", cost_center="1-111111")
    make_user(portal, "admin@example.org", "Ada Admin", group=g, admin=True)
    make_user(portal, "mem@example.org", "Max Member", group=g)
    mine = order(portal, "admin@example.org", "rules/bracket_holes.stl", qty=1)
    theirs = order(portal, "mem@example.org", "rules/rod_150.stl", qty=1)
    with portal.Session() as db:
        o = db.get(Order, theirs)
        o.payment_method, o.payment_status, o.cost_center = "kostenstelle", "awaiting_approval", "1-111111"
        db.commit()
        n_mine, n_theirs = db.get(Order, mine).number, o.number
    login(client, "admin@example.org")
    page = client.get("/orders").text
    assert "Your orders" in page and n_mine in page and n_theirs not in page
    assert n_theirs in client.get("/approvals").text                          # to approve it
    assert client.get(f"/orders/{theirs}").status_code == 200                  # while it waits for them
    with portal.Session() as db:
        db.get(Order, theirs).payment_status = "approved"
        db.commit()
    assert client.get(f"/orders/{theirs}").status_code == 404                  # afterwards: not theirs
    assert client.get(f"/orders/{theirs}/thumb").status_code == 404
    assert n_theirs not in client.get("/reports").text
    # the "ready" email goes to the customer alone
    from orderportal import services
    with portal.Session() as db:
        to, subj, body, cc = services.email_text(db, portal.cfg, "ready", db.get(Order, theirs))
    assert to == "mem@example.org" and cc == []


# ------------------------------------------------------------------ project group requests
def request(client, tok, **f):
    return client.post("/account/groups/request", data=dict(csrf_token=tok, **f), follow_redirects=False)


def test_request_accept_and_order_on_the_project(client, portal):
    from orderportal.models import GroupRequest, Order, ProjectAccess, User
    home = make_group(portal, name="Startup", kind="startup", cost_center=None, payment_method="twint",
                      approval_required=False)
    rover = make_group(portal, name="Rover", cost_center="1-222222", approval_required=False)
    make_user(portal, "cus@example.org", "Cara Cus", group=home)
    tok = login(client, "cus@example.org")
    assert "Request a project group" in client.get("/account").text
    r = request(client, tok, name="", cost_center="1 222 222", note="rover project")   # matches by Kostenstelle
    assert r.status_code == 303
    r = request(client, tok, name="Brand new lab", cost_center="")
    assert r.status_code == 303
    r = request(client, tok, name="startup")                                          # already in it
    assert r.status_code == 400 and "already" in r.text
    page = client.get("/account").text
    assert "waiting for the print service" in page
    # the customer cannot decide
    with portal.Session() as db:
        r1, r2 = [x.id for x in db.query(GroupRequest).order_by(GroupRequest.id)]
        assert db.get(GroupRequest, r1).group_id == rover and db.get(GroupRequest, r2).group_id is None
    assert client.post(f"/admin/requests/{r1}", data=dict(action="accept", csrf_token=tok)).status_code == 403
    # the operator: one click each, on Production
    client.cookies.clear()
    stok = staff_login(client, portal)
    page = client.get("/admin").text
    assert "2 project group requests" in page and "in ETH's list" in page and "a new group is made" in page
    r = client.post(f"/admin/requests/{r1}", data=dict(action="accept", csrf_token=stok, back="/admin"),
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin"
    assert "Rover" in last_mail(portal, "cus@example.org")["subject"]
    r = client.post(f"/admin/requests/{r2}", data=dict(action="deny", csrf_token=stok), follow_redirects=False)
    assert r.status_code == 303 and "could not add you" in last_mail(portal, "cus@example.org")["body"]
    r = client.post(f"/admin/requests/{r2}", data=dict(action="accept", csrf_token=stok), follow_redirects=False)
    assert "answered already" in client.get(r.headers["location"]).text
    page = client.get("/admin/requests").text
    assert "accepted" in page and "denied" in page and "No open request" in page
    with portal.Session() as db:
        u = db.query(User).filter_by(email="cus@example.org").one()
        assert [g.name for g in u.groups] == ["Startup", "Rover"]
        assert db.query(ProjectAccess).count() == 1
    # the customer orders for Rover: its Kostenstelle, the order on the project's group
    client.cookies.clear()
    tok = login(client, "cus@example.org")
    page = client.get("/orders/new").text
    assert 'id="project"' in page and 'data-ks="1-222222"' in page
    up = upload(client, tok).json()["id"]
    portal.worker.drain(kinds=["analyse"])
    body = dict(lines=[dict(upload_id=up, material="PA12", qty=1)], payment_method="kostenstelle",
                cost_center="1-222222", group_id=rover)
    r = client.post("/api/orders", json=dict(body, group_id=99999), headers={"X-CSRF-Token": tok})
    assert r.status_code == 400 and "project groups" in r.json()["error"]
    r = client.post("/api/orders", json=body, headers={"X-CSRF-Token": tok})
    assert r.status_code == 200, r.text
    with portal.Session() as db:
        o = db.query(Order).filter_by(number=r.json()["order"]).one()
        assert (o.group_id, o.cost_center, o.payment_status) == (rover, "1-222222", "approved")


def test_accepting_a_new_group_makes_it(client, portal):
    from orderportal.models import Group, User
    make_user(portal, "solo@example.org", "Solo")
    tok = login(client, "solo@example.org")
    request(client, tok, name="Hydrogel lab", cost_center="1-333333")
    client.cookies.clear()
    stok = staff_login(client, portal)
    rid = re.search(r'action="/admin/requests/(\d+)"', client.get("/admin/requests").text).group(1)
    client.post(f"/admin/requests/{rid}", data=dict(action="accept", csrf_token=stok))
    with portal.Session() as db:
        g = db.query(Group).filter_by(name="Hydrogel lab").one()
        assert (g.cost_center, g.payment_method, g.approval_required) == ("1-333333", "kostenstelle", False)
        u = db.query(User).filter_by(email="solo@example.org").one()
        assert u.membership.group_id == g.id                          # no group before: it is the main group now


# ------------------------------------------------------------------ the customer's order list and page
def test_orders_list_current_previous_and_thumbnails(client, portal):
    from orderportal.models import Order
    make_user(portal, "c@example.org", "Cleo")
    a = order(portal, "c@example.org", "rules/bracket_holes.stl", qty=2)
    b = order(portal, "c@example.org", "rules/rod_150.stl", qty=1)
    with portal.Session() as db:
        o = db.get(Order, b)
        o.status, o.shipped_at = "shipped", datetime(2026, 10, 20, 10)
        na, nb = db.get(Order, a).number, o.number
        db.commit()
    tok = login(client, "c@example.org")
    page = client.get("/orders").text
    cur, prev = page.split("<h2>Previous</h2>")
    assert na in cur and "Pay with TWINT to start" in cur and nb in prev and "Picked up" in prev
    assert f'action="/orders/{b}/again"' in prev and f'action="/orders/{a}/again"' not in page
    assert f'src="/orders/{a}/thumb"' in page
    r = client.get(f"/orders/{a}/thumb")
    assert r.status_code == 200 and r.headers["content-type"] in ("image/png", "image/svg+xml")


def test_order_page_when_where_and_messages(client, portal):
    from orderportal import services
    from orderportal.models import Order, User
    make_user(portal, "c@example.org", "Cleo")
    oid = order(portal, "c@example.org", "rules/bracket_holes.stl", qty=1)
    login(client, "c@example.org")
    with portal.Session() as db:                                       # a status line does not open the panel
        services.system_message(db, db.get(Order, oid), "Your order was accepted.")
        db.commit()
    page = client.get(f"/orders/{oid}").text
    assert "Pay CHF" in page and 'id="pay-twint"' in page and 'data-unread="0"' in page and "Messages (1)" in page
    with portal.Session() as db:
        o = db.get(Order, oid)
        o.status, o.payment_status, o.ready_at = "ready", "paid", datetime(2026, 10, 22, 11)
        staff = User(email="s@example.org", name="Sam Staff", role="operator", password_hash="!")
        db.add(staff)
        db.flush()
        services.post_message(db, o, staff, "Your parts are ready - the logo came out well.")
        db.commit()
    page = client.get(f"/orders/{oid}").text
    assert "Ready for pickup" in page and "room E 12" in page and "Mon-Fri" in page
    assert 'data-unread="1"' in page and '<dialog class="panel" id="msgs-panel"' in page and 'id="chat"' in page
    assert 'class="steps cust"' in page and "Picked up" in page
    client.get(f"/api/orders/{oid}/messages")                         # polled while the panel is closed: still new
    assert 'data-unread="1"' in client.get(f"/orders/{oid}").text
    client.get(f"/api/orders/{oid}/messages", params=dict(read=1))      # shown in the open panel: read
    assert 'data-unread="0"' in client.get(f"/orders/{oid}").text


# ------------------------------------------------------------------ the workload as build unit height
def test_workload_as_build_unit_height(client, portal):
    from orderportal import catalog, production
    from orderportal.models import Order
    make_user(portal, "c@example.org")
    oid = order(portal, "c@example.org", "rules/bracket_holes.stl", qty=10)
    with portal.Session() as db:
        o = db.get(Order, oid)
        o.status, o.payment_status = "queued", "paid"
        for it in o.items:
            it.status = "queued"
        db.commit()
        vol = sum(it.volume_cm3 * it.qty for it in o.items)
        u = production.unit_heights(db)
        X, Y, Z = catalog.get(db, "packing")["box"]
    mm = vol * 1000 / (X * Y * 0.05)
    assert abs(u["PA12"]["waiting_mm"] - mm) < 0.01 and u["PA12"]["worth_mm"] == Z / 2 and u["TPU"]["waiting_mm"] == 0
    staff_login(client, portal)
    page = client.get("/workload").text
    assert '<svg class="unit"' in page and f"{round(mm)} mm" in page and "190" in page


# ------------------------------------------------------------------ the customer's settings, for the operators
def test_operator_sees_the_customer_settings(client, portal):
    from orderportal.models import Order
    make_user(portal, "c@example.org")
    oid = order(portal, "c@example.org", "rules/bracket_holes.stl", qty=2,
                dims=[dict(text="bore", nominal=8, tol=0.1)])
    with portal.Session() as db:
        o = db.get(Order, oid)
        it = o.items[0]
        it.goal, it.holes_critical, it.grouped = "accuracy", True, True
        it.orientation = dict(R=[[1, 0, 0], [0, 1, 0], [0, 0, 1]], locked=True)
        o.desired_date, o.comment = datetime(2026, 11, 20), "logo side up please"
        o.status, o.payment_status = "queued", "paid"
        it.status = "queued"
        db.commit()
    staff_login(client, portal)
    page = client.get(f"/admin/orders/{oid}").text
    cs = page.split("The customer's settings", 1)[1].split("</section>", 1)[0]
    for s in ("Dimensional accuracy", "critical", "keep together", "🔒 locked", "bore <b>8", "wants it by 20.11.2026",
              "logo side up please"):
        assert s in cs, s
    plan = client.get("/admin/plan").text
    assert "Dimensional accuracy" in plan and "Holes / threads critical" in plan and "1 critical dimension" in plan


# ------------------------------------------------------------------ browser errors, the upload's file filter
def test_browser_errors_reach_the_audit_log(client, portal):
    from orderportal.models import AuditLog
    tok = csrf_of(client, "/orders/new")
    page = client.get("/orders/new").text
    assert 'accept=".step,.stp,.stl,.3mf,model/step' in page and "application/octet-stream" in page
    r = client.post("/api/client-error", json=dict(kind="upload", message="Load failed", page="/orders/new",
                                                   file="part.stl", size=1234, type=""),
                    headers={"X-CSRF-Token": tok, "User-Agent": "Mozilla/5.0 (Macintosh) Safari/605.1.15"})
    assert r.status_code == 200
    with portal.Session() as db:
        a = db.query(AuditLog).filter_by(action="browser.error").one()
        assert a.target == "browser" and a.detail["page"] == "/orders/new" and a.detail["message"] == "Load failed"
        assert "Safari" in a.detail["browser"]
    assert client.post("/api/client-error", json={}).status_code == 403              # CSRF still applies


# ------------------------------------------------------------------ the review's findings (v0.6)
def kostenstelle_waiting(portal, email, oid):
    from orderportal.models import Order
    with portal.Session() as db:
        o = db.get(Order, oid)
        o.payment_method, o.payment_status, o.cost_center = "kostenstelle", "awaiting_approval", "1-111111"
        o.status = "checked"
        db.commit()


def test_closed_orders_are_not_the_group_admins(client, portal):
    from orderportal import services
    from orderportal.models import Order
    g = make_group(portal, name="Lab", cost_center="1-111111")
    make_user(portal, "admin@example.org", "Ada Admin", group=g, admin=True)
    make_user(portal, "mem@example.org", "Max Member", group=g)
    a = order(portal, "mem@example.org", "rules/bracket_holes.stl", qty=1)
    b = order(portal, "mem@example.org", "rules/rod_150.stl", qty=1)
    kostenstelle_waiting(portal, "mem@example.org", a)
    kostenstelle_waiting(portal, "mem@example.org", b)
    from orderportal.models import User
    with portal.Session() as db:
        mem = db.query(User).filter_by(email="mem@example.org").one()
        services.cancel(db, db.get(Order, a), mem, "changed my mind")
        o = db.get(Order, b)
        o.status = "rejected"                                    # e.g. rejected at the manual check
        db.commit()
        assert db.get(Order, a).payment_status == "awaiting_approval"
    login(client, "admin@example.org")
    for oid in (a, b):
        assert client.get(f"/orders/{oid}").status_code == 404
        assert client.get(f"/orders/{oid}/thumb").status_code == 404
        assert client.get(f"/api/orders/{oid}/messages").status_code == 404


def test_approvals_decided_list_has_no_dead_links(client, portal):
    from orderportal.models import Order
    g = make_group(portal, name="Lab", cost_center="1-111111")
    make_user(portal, "admin@example.org", "Ada Admin", group=g, admin=True)
    make_user(portal, "mem@example.org", "Max Member", group=g)
    oid = order(portal, "mem@example.org", "rules/bracket_holes.stl", qty=1)
    kostenstelle_waiting(portal, "mem@example.org", oid)
    with portal.Session() as db:
        o = db.get(Order, oid)
        o.status = "checked"
        db.commit()
        number = o.number
    tok = login(client, "admin@example.org")
    r = client.post(f"/approvals/{oid}", data=dict(action="approve", csrf_token=tok), follow_redirects=False)
    assert r.status_code == 303
    page = client.get("/approvals").text
    assert number in page.split("Decided", 1)[1] and f'href="/orders/{oid}"' not in page


def test_project_members_seen_and_removed(client, portal):
    from orderportal.models import GroupRequest, ProjectAccess, User
    home = make_group(portal, name="Home", kind="startup", cost_center=None, payment_method="twint")
    rover = make_group(portal, name="Rover", cost_center="1-222222", approval_required=False)
    make_user(portal, "cus@example.org", "Cara Cus", group=home)
    make_user(portal, "nogroup@example.org", "Nora None")
    tok = login(client, "cus@example.org")
    request(client, tok, cost_center="1-222222")
    client.cookies.clear()
    make_user(portal, "adm@example.org", "Ad Min", role="admin")
    atok = login(client, "adm@example.org")
    with portal.Session() as db:
        rid = db.query(GroupRequest).one().id
        cara = db.query(User).filter_by(email="cus@example.org").one().id
        nora = db.query(User).filter_by(email="nogroup@example.org").one().id
    client.post(f"/admin/requests/{rid}", data=dict(action="accept", csrf_token=atok))
    page = client.get(f"/admin/groups/{rover}").text
    assert "Project members" in page and "Cara Cus" in page
    r = client.post(f"/admin/groups/{rover}/members", data=dict(action="remove_project", user_id=cara, csrf_token=atok),
                    follow_redirects=False)
    assert r.status_code == 303
    with portal.Session() as db:
        assert db.query(ProjectAccess).count() == 0
        assert [g.name for g in db.get(User, cara).groups] == ["Home"]
    # the plain member actions work (their audit entry had a clashing keyword)
    r = client.post(f"/admin/groups/{rover}/members", data=dict(action="add", user_id=nora, csrf_token=atok),
                    follow_redirects=False)
    assert r.status_code == 303
    with portal.Session() as db:
        assert db.get(User, nora).membership.group_id == rover


def test_deactivated_groups_are_never_duplicated(client, portal):
    from orderportal.models import Group, GroupRequest
    old = make_group(portal, name="Old lab", cost_center="1-333333")
    space = make_group(portal, name="Space", cost_center="3-456789", approval_required=False)
    with portal.Session() as db:
        db.get(Group, old).active = False
        db.commit()
    make_user(portal, "cus@example.org", "Cara Cus")
    tok = login(client, "cus@example.org")
    for ks in ("1-333333", "1 333 333", "1333333"):                     # the Kostenstelle of a deactivated group
        r = request(client, tok, name="Old lab", cost_center=ks)
        assert r.status_code == 400 and "deactivated" in r.text
    assert request(client, tok, name="Space lab", cost_center="3456789").status_code == 303     # matched: Space
    with portal.Session() as db:
        rid = db.query(GroupRequest).one().id
        assert db.query(GroupRequest).one().group_id == space
        db.get(Group, space).active = False                             # deactivated before the decision
        db.commit()
    client.cookies.clear()
    stok = staff_login(client, portal)
    assert "Space is deactivated" in client.get("/admin/requests").text
    r = client.post(f"/admin/requests/{rid}", data=dict(action="accept", csrf_token=stok), follow_redirects=False)
    assert r.status_code == 303 and "deactivated" in client.get(r.headers["location"]).text
    with portal.Session() as db:
        assert db.query(Group).count() == 2 and db.get(GroupRequest, rid).status == "pending"


def test_browser_error_reports_cannot_reach_an_orders_history(client, portal):
    from orderportal.models import AuditLog
    tok = csrf_of(client, "/orders/new")
    client.post("/api/client-error", json=dict(kind="x", page="P-2026-00001", message="line\nbreak"),
                headers={"X-CSRF-Token": tok})
    with portal.Session() as db:
        a = db.query(AuditLog).filter_by(action="browser.error").one()
        assert a.target == "browser" and a.detail["page"] == "" and "\n" not in a.detail["message"]


def test_bad_group_ids_are_refused(client, portal):
    make_user(portal, "c@example.org")
    tok = login(client, "c@example.org")
    up = upload(client, tok).json()["id"]
    portal.worker.drain(kinds=["analyse"])
    for gid in ("\u00b2", "1e3", "-1", "x"):
        r = client.post("/api/orders", json=dict(lines=[dict(upload_id=up, material="PA12", qty=1)], group_id=gid),
                        headers={"X-CSRF-Token": tok})
        assert r.status_code == 400, gid


def test_project_group_without_a_main_group(client, portal):
    from orderportal import services
    from orderportal.models import Order, User
    p1 = make_group(portal, name="P1", cost_center="1-777777", approval_required=False)
    make_user(portal, "solo@example.org", "Solo")
    with portal.Session() as db:
        u = db.query(User).filter_by(email="solo@example.org").one()
        services.set_membership(db, u, db.get(__import__("orderportal.models", fromlist=["Group"]).Group, p1))
        db.commit()
    with portal.Session() as db:                           # the main group goes, a project group stays
        from orderportal.models import Group, ProjectAccess
        g2 = Group(name="P2", kind="startup", payment_method="twint", invite_code="P2CODE01")
        db.add(g2)
        db.flush()
        u = db.query(User).filter_by(email="solo@example.org").one()
        services.set_membership(db, u, None)
        db.add(ProjectAccess(user_id=u.id, group_id=g2.id))
        db.commit()
        assert u.primary_group.name == "P2"
    tok = login(client, "solo@example.org")
    page = client.get("/orders/new").text
    assert 'value="twint" checked' in page
    up = upload(client, tok).json()["id"]
    portal.worker.drain(kinds=["analyse"])
    r = client.post("/api/orders", json=dict(lines=[dict(upload_id=up, material="PA12", qty=1)], payment_method="twint"),
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 200, r.text
    with portal.Session() as db:
        assert db.query(Order).filter_by(number=r.json()["order"]).one().group.name == "P2"


def test_ready_when_never_promises_a_past_day(client, portal):
    from datetime import timedelta
    from orderportal import production
    from orderportal.models import Order, User, now
    make_user(portal, "c@example.org")
    late = order(portal, "c@example.org", "rules/bracket_holes.stl", qty=4)
    with portal.Session() as db:
        o = db.get(Order, late)
        o.status, o.payment_status, o.due_date = "queued", "paid", now() - timedelta(days=3)
        for it in o.items:
            it.status = "queued"
        db.commit()
        assert production.ready_when(db, o) is None
        assert production.when_text(db, o)[0] == "Ready soon - we email you"
        # split: 2 copies in a job printing tomorrow, 2 still waiting -> not before the due date
        o.due_date = now() + timedelta(days=6)
        op = db.query(User).filter_by(email="c@example.org").one()
        it = o.items[0]
        production.create_job(db, "PA12", [(it, production.free_copies(it)[:2])], op, planned_start=now() + timedelta(days=1))
        db.commit()
        assert production.ready_when(db, o) == o.due_date


def test_review_small_fixes(client, portal):
    """the workload's drawing and wording, the shop tolerance, the home tour"""
    from orderportal.models import Order
    page = client.get("/").text
    assert "workload" not in page.split('id="page-tour"', 1)[1].lower()
    make_user(portal, "c@example.org")
    oid = order(portal, "c@example.org", "rules/bracket_holes.stl", qty=1, dims=[dict(text="bore", nominal=8, tol=0)])
    with portal.Session() as db:
        o = db.get(Order, oid)
        o.status, o.payment_status = "queued", "paid"
        o.items[0].status = "queued"
        db.commit()
    staff_login(client, portal)
    assert "± shop tolerance" in client.get(f"/admin/orders/{oid}").text and "± 0.0" not in client.get("/admin/plan").text
    w = client.get("/workload").text
    assert 'viewBox="0 0 160 404"' in w
    assert '<td><div class="o-cell">' in client.get("/admin/orders").text
