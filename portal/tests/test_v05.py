"""v0.5: the operators' order history (period, material, customer, group - combined - and the CSV export), login
with an email code or link, guests who upload and order with TWINT, and the customer-side changes before the upload."""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime

from conftest import login, make_group, make_user
from test_flow import order


def staff_login(client, portal, email="op@example.org"):
    make_user(portal, email, "Olga Op", role="operator")
    return login(client, email)


def history_orders(portal):
    """three customers: a PA12 order picked up in September 2026 (group Lab), a TPU order cancelled in October (no
    group, TWINT), an open PA12 order"""
    from orderportal.models import Order
    g = make_group(portal, name="Lab", approval_required=False)
    make_user(portal, "anna@example.org", "Anna Arm", group=g)
    make_user(portal, "tom@example.org", '=HYPERLINK("x")')
    make_user(portal, "eva@example.org", "Eva Open", group=g)
    a = order(portal, "anna@example.org", "rules/bracket_holes.stl", qty=2)
    t = order(portal, "tom@example.org", "rules/rod_150.stl", material="TPU", qty=1)
    e = order(portal, "eva@example.org", "rules/plate_150x100x3.stl", qty=1)
    with portal.Session() as db:
        o = db.get(Order, a)
        o.status, o.shipped_at = "shipped", datetime(2026, 9, 15, 10)
        o = db.get(Order, t)
        o.status, o.cancelled_at = "cancelled", datetime(2026, 10, 3, 10)
        db.get(Order, e).placed_at = datetime(2026, 10, 20, 9)
        db.commit()
        return [db.get(Order, x).number for x in (a, t, e)]


def test_history_filters_combine(client, portal):
    na, nt, ne = history_orders(portal)
    staff_login(client, portal)

    def lists(**f):
        page = client.get("/admin/orders", params=f).text
        head, hist = page.split('id="history"', 1)
        return [n for n in (na, nt, ne) if n in head.split('data-tour="open"', 1)[1]], [n for n in (na, nt, ne) if n in hist]
    assert lists() == ([ne], [na, nt])                                     # open on top, the history below
    assert lists(month="2026-09") == ([], [na])                            # finished in September
    assert lists(month="2026-10") == ([ne], [nt])                          # open: placed in October
    assert lists(start="2026-10-01", end="2026-10-31") == ([ne], [nt])
    assert lists(material="TPU") == ([], [nt])
    assert lists(customer="anna") == ([], [na])
    with portal.Session() as db:
        from orderportal.models import Group
        gid = db.query(Group).filter(Group.name == "Lab").one().id
    assert lists(group=gid) == ([ne], [na])
    assert lists(group=-1) == ([], [nt])                                   # no group: the TWINT customer
    assert lists(group=gid, material="PA12", month="2026-09") == ([], [na])  # combined
    assert lists(group=gid, material="TPU") == ([], [])
    assert lists(group="all", start="nonsense") == ([ne], [na, nt])        # bad values are ignored


def test_history_export_csv(client, portal):
    na, nt, ne = history_orders(portal)
    staff_login(client, portal)
    r = client.get("/admin/orders/export.csv", params=dict(month="2026-10"))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert 'filename="orders-history-' in r.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig")), delimiter=";"))
    assert rows[0][:5] == ["order", "status", "placed", "finished", "due"]
    assert [x[0] for x in rows[1:]] == [nt]
    assert rows[1][3] == "2026-10-03" and rows[1][10] == "TPU" and rows[1][5] == "'=HYPERLINK(\"x\")"   # no formula
    rows = list(csv.reader(io.StringIO(client.get("/admin/orders/export.csv", params=dict(scope="all")).content
                                       .decode("utf-8-sig")), delimiter=";"))
    assert sorted(x[0] for x in rows[1:]) == sorted([na, nt, ne])
    page = client.get("/admin/orders", params=dict(material="TPU")).text
    assert "/admin/orders/export.csv?material=TPU" in page
    # customers cannot export
    make_user(portal, "c@example.org")
    login(client, "c@example.org")
    assert client.get("/admin/orders/export.csv").status_code == 403


# ------------------------------------------------------------------ login with an email code or link
def last_mail(portal, to):
    for m in reversed(portal.mailer.sent):
        if m["to"] == to:
            return m
    raise AssertionError(f"no mail to {to}")


def code_of(mail):
    return re.search(r"\b(\d{3}) (\d{3})\b", mail["body"]).group(0).replace(" ", "")


def ask_code(client, email, path="/login/code", **extra):
    from conftest import csrf_of
    tok = csrf_of(client, "/login")
    return client.post(path, data=dict(email=email, csrf_token=tok, **extra), follow_redirects=False), tok


def test_code_login_makes_the_account(client, portal):
    from orderportal.models import User
    r, tok = ask_code(client, "Anna.Muster@ethz.ch")
    assert r.status_code == 200 and "a…r@ethz.ch" in r.text and 'name="code"' in r.text
    m = last_mail(portal, "anna.muster@ethz.ch")
    assert m["subject"].startswith("Your login code: ") and "/login/link/" in m["body"]
    code = code_of(m)
    with portal.Session() as db:
        assert db.query(User).filter_by(email="anna.muster@ethz.ch").one_or_none() is None   # not before the code
    r = client.post("/login/verify", data=dict(email="anna.muster@ethz.ch", code=code[:3] + " " + code[3:],
                                               csrf_token=tok), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/orders/new"          # no orders yet: the upload
    with portal.Session() as db:
        u = db.query(User).filter_by(email="anna.muster@ethz.ch").one()
        assert u.name == "Anna Muster" and u.email_verified_at and u.password_hash == "!" and u.role == "customer"
    page = client.get("/account").text
    assert "Set a password (optional)" in page and 'name="current"' not in page
    # the code is used up
    client.cookies.clear()
    _, tok = ask_code(client, "nobody@ethz.ch")
    r = client.post("/login/verify", data=dict(email="anna.muster@ethz.ch", code=code, csrf_token=tok))
    assert r.status_code == 400 and "not valid any more" in r.text


def test_wrong_codes_and_no_enumeration(client, portal):
    make_user(portal, "known@ethz.ch", "Known Person")
    r1, tok = ask_code(client, "known@ethz.ch")
    r2, _ = ask_code(client, "unknown@ethz.ch")
    strip = lambda t: re.sub(r'value="[^"]*"|\w…\w@ethz\.ch|name="csrf-token" content="[^"]+"', "", t)
    assert r1.status_code == r2.status_code == 200 and strip(r1.text) == strip(r2.text)
    code = code_of(last_mail(portal, "known@ethz.ch"))
    wrong = "000000" if code != "000000" else "111111"
    for left in (4, 3, 2, 1):
        r = client.post("/login/verify", data=dict(email="known@ethz.ch", code=wrong, csrf_token=tok))
        assert r.status_code == 400 and f"{left} tries left" in r.text
    r = client.post("/login/verify", data=dict(email="known@ethz.ch", code=wrong, csrf_token=tok))
    assert "Too many wrong codes" in r.text
    r = client.post("/login/verify", data=dict(email="known@ethz.ch", code=code, csrf_token=tok))
    assert r.status_code == 400                                  # the right code is gone with the fifth wrong one
    # other domains: no code (staff log in with their password)
    r, _ = ask_code(client, "someone@gmail.com")
    assert r.status_code == 400 and "ETH addresses" in r.text
    # a new code replaces the old one
    ask_code(client, "known@ethz.ch")
    c1 = code_of(last_mail(portal, "known@ethz.ch"))
    ask_code(client, "known@ethz.ch")
    c2 = code_of(last_mail(portal, "known@ethz.ch"))
    if c1 != c2:
        r = client.post("/login/verify", data=dict(email="known@ethz.ch", code=c1, csrf_token=tok))
        assert r.status_code == 400


def test_staff_and_deactivated_get_no_code(client, portal):
    from orderportal.models import User
    make_user(portal, "op@ethz.ch", "Op Erator", role="operator")
    make_user(portal, "gone@ethz.ch", "Gone")
    with portal.Session() as db:
        db.query(User).filter_by(email="gone@ethz.ch").one().active = False
        db.commit()
    n = len(portal.mailer.sent)
    ask_code(client, "op@ethz.ch")
    ask_code(client, "gone@ethz.ch")
    sent = portal.mailer.sent[n:]
    assert [m["to"] for m in sent] == ["op@ethz.ch"] and "password" in sent[0]["body"] and \
        not re.search(r"\b\d{3} \d{3}\b", sent[0]["body"])


def test_login_link_needs_a_press(client, portal):
    make_user(portal, "lin@ethz.ch", "Lin K")
    ask_code(client, "lin@ethz.ch", next="/reports")
    link = re.search(r"/login/link/(\S+)", last_mail(portal, "lin@ethz.ch")["body"]).group(1)
    client.cookies.clear()
    for _ in range(2):                                           # a mail scanner opening the link uses nothing up
        r = client.get(f"/login/link/{link}")
        assert r.status_code == 200 and "Log in as l…n@ethz.ch?" in r.text
    from conftest import csrf_of
    tok = csrf_of(client, f"/login/link/{link}")
    r = client.post(f"/login/link/{link}", data=dict(csrf_token=tok), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/reports"
    assert client.get("/account").status_code == 200
    client.cookies.clear()
    assert client.get(f"/login/link/{link}").status_code == 400                       # single use


def test_register_by_code_with_invite(client, portal):
    from orderportal.models import User
    g = make_group(portal, name="Lab", code="JOINME05")
    from conftest import csrf_of
    tok = csrf_of(client, "/register?code=JOINME05")
    assert 'value="JOINME05"' in client.get("/register?code=JOINME05").text
    r = client.post("/register", data=dict(name="Neo Neu", email="neo@ethz.ch", invite="JOINME05", csrf_token=tok))
    assert r.status_code == 200 and "Check your inbox" in r.text
    code = code_of(last_mail(portal, "neo@ethz.ch"))
    r = client.post("/login/verify", data=dict(email="neo@ethz.ch", code=code, csrf_token=tok),
                    follow_redirects=False)
    assert r.status_code == 303
    with portal.Session() as db:
        u = db.query(User).filter_by(email="neo@ethz.ch").one()
        assert u.name == "Neo Neu" and u.membership.group_id == g


def test_verify_link_logs_in_and_password_optional(client, portal):
    from conftest import csrf_of
    tok = csrf_of(client, "/register")
    client.post("/register", data=dict(name="Pia Pass", email="pia@ethz.ch", password="a fine passphrase",
                                       password2="a fine passphrase", accept="1", csrf_token=tok))
    link = re.search(r"/verify/(\S+)", last_mail(portal, "pia@ethz.ch")["body"]).group(1)
    r = client.get(f"/verify/{link}", follow_redirects=False)
    assert r.status_code == 303 and client.get("/account").status_code == 200        # logged in at once
    assert 'name="current"' in client.get("/account").text                          # has a password: asked for it
    tok = csrf_of(client, "/account")
    r = client.post("/account/name", data=dict(name="  Pia   Muster ", csrf_token=tok), follow_redirects=False)
    assert r.status_code == 303 and "Pia Muster" in client.get("/account").text


# ------------------------------------------------------------------ guests: upload and order with TWINT
def guest_upload(client, rel="rules/bracket_holes.stl"):
    from conftest import PARTS
    from conftest import csrf_of
    tok = csrf_of(client, "/orders/new")
    assert "pguest" in client.cookies
    p = PARTS / rel
    r = client.post("/api/uploads", files={"file": (p.name, p.read_bytes(), "application/octet-stream")},
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 200, r.text
    return tok, r.json()["id"]


def test_guest_orders_with_twint(client, portal):
    from orderportal.models import Order, Session, Upload, User
    page = client.get("/orders/new")
    assert page.status_code == 200 and "No account needed" in page.text and 'id="g-email"' in page.text
    assert 'value="kostenstelle" disabled' in page.text
    tok, uid = guest_upload(client)
    portal.worker.drain(kinds=["analyse"])
    assert client.get(f"/api/uploads/{uid}").json()["status"] == "ready"
    line = dict(upload_id=uid, part_index=0, material="PA12", qty=2)
    q = client.post("/api/quote", json=dict(lines=[line], payment_method="kostenstelle"),
                    headers={"X-CSRF-Token": tok}).json()
    assert q["payment_method"] == "twint" and q["vat"] > 0                       # guests: TWINT only
    # the code goes only to ETH addresses
    r = client.post("/api/guest/code", json=dict(email="x@gmail.com"), headers={"X-CSRF-Token": tok})
    assert r.status_code == 400 and "ETH" in r.json()["error"]
    r = client.post("/api/guest/code", json=dict(email="gina.gast@ethz.ch", name="Gina Gast"),
                    headers={"X-CSRF-Token": tok})
    assert r.json() == {"ok": True, "shown": "g…t@ethz.ch", "minutes": 15}
    m = last_mail(portal, "gina.gast@ethz.ch")
    assert m["subject"].startswith("Your order code") and "/login/link/" not in m["body"]
    code = code_of(m)
    body = dict(lines=[line], payment_method="kostenstelle", cost_center="1-111111")
    r = client.post("/api/orders", json=dict(body, guest=dict(email="gina.gast@ethz.ch", code="999999"
                                                                 if code != "999999" else "888888")),
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 400 and "tries left" in r.json()["error"]
    r = client.post("/api/orders", json=dict(body, guest=dict(email="gina.gast@ethz.ch", name="Gina Gast",
                                                                 code=code)), headers={"X-CSRF-Token": tok})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["url"].endswith("?pay=1") and "pguest" not in client.cookies
    with portal.Session() as db:
        o = db.query(Order).filter_by(number=d["order"]).one()
        u = db.get(User, o.user_id)
        assert (u.email, u.name, o.payment_method, o.payment_status) == ("gina.gast@ethz.ch", "Gina Gast", "twint",
                                                                         "pending")
        up = db.get(Upload, uid)
        assert up.user_id == u.id and up.guest_key is None and up.order_id == o.id
        assert db.query(Session).filter_by(user_id=u.id).count() == 1
    assert client.get(d["url"]).status_code == 200                               # logged in: the order, to pay
    assert "Gina Gast" in client.get("/account").text


def test_guest_uploads_are_private_and_expire(client, portal, app):
    from datetime import timedelta
    from fastapi.testclient import TestClient
    from orderportal import guests
    from orderportal.models import Upload, now
    tok, uid = guest_upload(client)
    with TestClient(app) as other:                                   # another visitor (another guest key)
        from conftest import csrf_of
        t2 = csrf_of(other, "/orders/new")
        assert other.get(f"/api/uploads/{uid}").status_code == 404
        assert other.delete(f"/api/uploads/{uid}", headers={"X-CSRF-Token": t2}).status_code == 404
        r = other.post("/api/quote", json=dict(lines=[dict(upload_id=uid, material="PA12")]),
                       headers={"X-CSRF-Token": t2})
        assert r.status_code == 400
    # no guest key (cookies off): asked to reload
    with TestClient(app) as bare:
        from conftest import csrf_of
        t3 = csrf_of(bare, "/login")
        r = bare.post("/api/uploads", files={"file": ("a.stl", b"solid a\nendsolid a\n")},
                      headers={"X-CSRF-Token": t3})
        assert r.status_code == 400 and "reload" in r.json()["error"]
    # after 24 hours the worker's housekeeping removes it
    with portal.Session() as db:
        db.get(Upload, uid).created_at = now() - timedelta(hours=25)
        db.commit()
    assert portal.worker.housekeep() == 1
    with portal.Session() as db:
        assert db.get(Upload, uid) is None
    assert guests.cleanup(portal, portal.Session()) == 0


def test_login_takes_the_guest_uploads_along(client, portal):
    from orderportal.models import Upload, User
    make_user(portal, "kim@ethz.ch", "Kim Ks")
    tok, uid = guest_upload(client)
    page = client.get("/login?next=/orders/new").text
    assert 'value="/orders/new"' in page
    from conftest import csrf_of
    tok = csrf_of(client, "/login")
    r = client.post("/login/code", data=dict(email="kim@ethz.ch", next="/orders/new", csrf_token=tok))
    code = code_of(last_mail(portal, "kim@ethz.ch"))
    r = client.post("/login/verify", data=dict(email="kim@ethz.ch", code=code, next="/orders/new", csrf_token=tok),
                    follow_redirects=False)
    assert r.headers["location"] == "/orders/new" and "pguest" not in client.cookies
    with portal.Session() as db:
        kim = db.query(User).filter_by(email="kim@ethz.ch").one()
        up = db.get(Upload, uid)
        assert up.user_id == kim.id and up.guest_key is None
    assert client.get(f"/api/uploads/{uid}").status_code == 200
    # the guests' system user never shows in the backend's user list
    make_user(portal, "adm@example.org", "Ad Min", role="admin")
    client.cookies.clear()
    login(client, "adm@example.org")
    assert "guest@portal.invalid" not in client.get("/admin/users").text


# ------------------------------------------------------------------ before the upload, order again, funnel
def test_first_screen_and_help(client, portal):
    page = client.get("/").text
    assert 'id="home-drop"' in page and "no account needed" in page and "/static/home.js" in page
    assert "a small bracket" in page and "usually ready within 7 days" in page and "Try a sample part" in page
    assert "pguest" in client.cookies                                    # the drop zone uploads as a guest
    from orderportal import catalog
    with portal.Session() as db:
        ex = catalog.examples(db)
    assert f"CHF {ex['rows'][0]['price']['PA12']:.2f}" in page and ex["fee"] == 15.0
    for path in ("/orders/new", "/design-check"):
        assert "How do I get a STEP or STL file out of my CAD program?" in client.get(path).text
    r = client.get("/upload", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/orders/new"
    nav = client.get("/workload").text
    assert 'href="/orders/new"' in nav and 'href="/design-check"' in nav and 'href="/reports"' not in nav


def test_popup_is_a_banner_until_the_first_order(client, portal):
    from datetime import timedelta
    from orderportal.models import Popup, now
    with portal.Session() as db:
        db.add(Popup(title="Holiday break", body="Closed over New Year.", starts_at=now() - timedelta(hours=1),
                     ends_at=now() + timedelta(days=3)))
        db.commit()
    make_user(portal, "new@example.org", "New Customer")
    login(client, "new@example.org")
    page = client.get("/orders/new").text
    assert 'class="popup-banner"' in page and 'class="modal-back"' not in page
    order(portal, "new@example.org", "rules/bracket_holes.stl", qty=1)
    page = client.get("/orders").text
    assert 'class="modal-back" id="popup"' in page and "popup-banner" not in page


def test_order_again_brings_the_settings(client, portal):
    from orderportal.models import Order, Upload
    make_user(portal, "re@example.org", "Re Order")
    oid = order(portal, "re@example.org", "rules/bracket_holes.stl", material="TPU", qty=3,
                dims=[dict(text="bore", nominal=8, tol=0.1)])
    tok = login(client, "re@example.org")
    assert 'id="order-again"' in client.get(f"/orders/{oid}").text
    r = client.post(f"/orders/{oid}/again", data=dict(csrf_token=tok), follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/orders/new"
    with portal.Session() as db:
        o = db.get(Order, oid)
        old = db.get(Upload, o.items[0].upload_id)
        new = db.query(Upload).filter(Upload.order_id.is_(None), Upload.user_id == o.user_id).one()
        assert new.stored_name != old.stored_name and new.sha256 == old.sha256 and new.status == "pending"
        assert (portal.cfg.data_dir / "uploads" / new.stored_name).exists()
        pre = new.prefill["0"]
        assert (pre["material"], pre["qty"]) == ("TPU", 3) and pre["critical_dims"][0]["text"] == "bore"
        nid = new.id
    portal.worker.drain(kinds=["analyse"])
    d = client.get(f"/api/uploads/{nid}").json()
    assert d["status"] == "ready" and d["prefill"]["0"]["material"] == "TPU"
    assert f"{nid}" in client.get("/orders/new").text                     # on the page, to check and order
    # someone else cannot
    make_user(portal, "other@example.org")
    client.cookies.clear()
    tok = login(client, "other@example.org")
    assert client.post(f"/orders/{oid}/again", data=dict(csrf_token=tok)).status_code == 404


def test_funnel_counts(client, portal):
    client.get("/orders/new")
    client.get("/orders/new")
    tok, uid = guest_upload(client)
    client.post("/api/guest/code", json=dict(email="fun@ethz.ch"), headers={"X-CSRF-Token": tok})
    portal.worker.drain(kinds=["analyse"])
    code = code_of(last_mail(portal, "fun@ethz.ch"))
    r = client.post("/api/orders", json=dict(lines=[dict(upload_id=uid, material="PA12", qty=1)],
                                             guest=dict(email="fun@ethz.ch", code=code)),
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 200, r.text
    from orderportal.models import FunnelCount
    with portal.Session() as db:
        got = {f.step: f.n for f in db.query(FunnelCount).all()}
    assert got == {"view": 3, "upload": 1, "upload_guest": 1, "code": 1, "order": 1, "order_guest": 1}   # guests: a part
    from test_flow import order as place                                     # every order counts, however placed
    make_user(portal, "staff.made@example.org")
    place(portal, "staff.made@example.org", "rules/bracket_holes.stl", qty=1)
    with portal.Session() as db:
        assert {f.step: f.n for f in db.query(FunnelCount).all()}["order"] == 2
    make_user(portal, "adm@example.org", "Ad Min", role="admin")
    client.cookies.clear()
    login(client, "adm@example.org")
    page = client.get("/admin/funnel").text
    assert "Funnel: from the order page to the order" in page and "Orders per 10 uploads" in page
    assert "50 %" in page                                                    # one of the two orders came from a guest


def test_a_new_database_still_gets_the_demo_data(portal):
    from orderportal import guests, seed
    from orderportal.models import User
    with portal.Session() as db:                         # made at the start, inactive, never a login
        u = db.query(User).filter_by(email=guests.SYSTEM_EMAIL).one()
        assert (u.role, u.active) == ("guest", False)
    assert seed.empty(portal)                             # it does not count as data
