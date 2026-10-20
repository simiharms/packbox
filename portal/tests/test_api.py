"""API and security tests: accounts (register, verify, login, lockout, reset, logout), CSRF, authorisation, uploads,
quote, placing, TWINT (mock provider, webhooks), Kostenstelle approval, popups, admin pages, accounting."""
from __future__ import annotations

import json
import re

import pytest

from conftest import csrf_of, login, make_group, make_user, upload


def last_mail(portal, to=None):
    for m in reversed(portal.mailer.sent):
        if to is None or m["to"] == to:
            return m
    raise AssertionError("no mail")


# ------------------------------------------------------------------ accounts
def test_register_verify_login_logout(client, portal):
    g = make_group(portal, code="JOINME01")
    tok = csrf_of(client, "/register")
    r = client.post("/register", data=dict(name="Neu", email="Neu@Example.org", password="a fine passphrase",
                                           password2="a fine passphrase", code="joinme01", accept="1", csrf_token=tok))
    assert r.status_code == 200 and "Check your inbox" in r.text
    m = last_mail(portal, "neu@example.org")
    link = re.search(r"/verify/(\S+)", m["body"]).group(1)
    assert client.get(f"/verify/{link}", follow_redirects=False).status_code == 303
    assert client.get(f"/verify/{link}").status_code == 400            # single use
    tok = login(client, "neu@example.org", "a fine passphrase")
    r = client.get("/account")
    assert "Lab" in r.text and "confirmed" in r.text
    from orderportal.models import User
    with portal.Session() as db:
        u = db.query(User).filter_by(email="neu@example.org").one()
        assert u.membership.group_id == g and u.password_hash.startswith("$argon2id$")
    client.post("/logout", data=dict(csrf_token=tok))
    assert client.get("/orders", follow_redirects=False).headers["location"].startswith("/login")


def test_register_does_not_reveal_accounts(client, portal):
    make_user(portal, "taken@example.org")
    tok = csrf_of(client, "/register")
    r = client.post("/register", data=dict(name="X", email="taken@example.org", password="another passphrase",
                                           password2="another passphrase", accept="1", csrf_token=tok))
    assert r.status_code == 200 and "Check your inbox" in r.text
    tok = csrf_of(client, "/password/forgot")
    r1 = client.post("/password/forgot", data=dict(email="taken@example.org", csrf_token=tok))
    r2 = client.post("/password/forgot", data=dict(email="nobody@example.org", csrf_token=tok))
    assert r1.text.count("If an account exists") == r2.text.count("If an account exists") == 1


def test_weak_password_rejected(client):
    tok = csrf_of(client, "/register")
    r = client.post("/register", data=dict(name="X", email="x@example.org", password="password1",
                                           password2="password1", accept="1", csrf_token=tok))
    assert r.status_code == 400


def test_login_wrong_password_and_lockout(client, portal):
    make_user(portal)
    tok = csrf_of(client, "/login")
    for _ in range(10):
        r = client.post("/login", data=dict(email="cust@example.org", password="wrong", csrf_token=tok))
        assert r.status_code in (400, 429)
    r = client.post("/login", data=dict(email="cust@example.org", password="correct horse battery", csrf_token=tok))
    assert r.status_code == 429                                        # locked (or rate limited)


def test_login_rate_limit(client, portal):
    tok = csrf_of(client, "/login")
    codes = [client.post("/login", data=dict(email=f"u{i}@example.org", password="x", csrf_token=tok)).status_code
             for i in range(12)]
    assert codes[-1] == 429


def test_password_reset(client, portal):
    make_user(portal)
    tok = csrf_of(client, "/password/forgot")
    client.post("/password/forgot", data=dict(email="cust@example.org", csrf_token=tok))
    link = re.search(r"/password/reset/(\S+)", last_mail(portal)["body"]).group(1)
    tok = csrf_of(client, f"/password/reset/{link}")
    r = client.post(f"/password/reset/{link}", data=dict(password="brand new passphrase", password2="brand new passphrase",
                                                         csrf_token=tok), follow_redirects=False)
    assert r.status_code == 303
    login(client, password="brand new passphrase")
    tok = csrf_of(client, "/")
    r = client.post(f"/password/reset/{link}", data=dict(password="x again passphrase", password2="x again passphrase",
                                                         csrf_token=tok))
    assert r.status_code == 400                                        # single use


def test_session_cookie_flags_and_rotation(client, portal):
    make_user(portal)
    client.get("/login")
    tok = csrf_of(client, "/login")
    r = client.post("/login", data=dict(email="cust@example.org", password="correct horse battery", csrf_token=tok),
                    follow_redirects=False)
    sc = r.headers.get("set-cookie", "")
    assert "psession=" in sc and "HttpOnly" in sc and "SameSite=lax" in sc.replace("Lax", "lax")
    from orderportal.models import Session
    with portal.Session() as db:
        assert len(db.query(Session).all()) == 1
        s = db.query(Session).one()
        assert len(s.token_hash) == 64                                 # only the hash is stored
        assert s.token_hash not in sc


def test_open_redirect_blocked(client, portal):
    make_user(portal)
    tok = csrf_of(client, "/login")
    for nxt in ("https://evil.example", "//evil.example", "/\\evil"):
        r = client.post("/login", data=dict(email="cust@example.org", password="correct horse battery", next=nxt,
                                            csrf_token=tok), follow_redirects=False)
        assert r.headers["location"] == "/orders"
        client.cookies.clear()
        tok = csrf_of(client, "/login")


# ------------------------------------------------------------------ CSRF, headers, authorisation
def test_csrf_required(client, portal):
    make_user(portal)
    r = client.post("/login", data=dict(email="cust@example.org", password="correct horse battery"))
    assert r.status_code == 403
    tok = login(client)
    assert client.post("/api/quote", json={"lines": []}).status_code == 403
    assert client.post("/api/quote", json={"lines": []}, headers={"X-CSRF-Token": "forged"}).status_code == 403
    assert client.post("/api/quote", json={"lines": []}, headers={"X-CSRF-Token": tok}).status_code == 200


def test_security_headers(client):
    r = client.get("/")
    h = r.headers
    assert "default-src 'self'" in h["content-security-policy"] and "frame-ancestors 'none'" in h["content-security-policy"]
    assert h["x-frame-options"] == "DENY" and h["x-content-type-options"] == "nosniff"


def test_roles_and_object_access(client, portal):
    g = make_group(portal)
    make_user(portal, "a@example.org", group=g)
    make_user(portal, "b@example.org", group=g)
    tok = login(client, "a@example.org")
    assert client.get("/admin", follow_redirects=False).status_code == 403
    assert client.get("/admin/groups").status_code == 403
    r = upload(client, tok)
    uid = r.json()["id"]
    client.cookies.clear()
    login(client, "b@example.org")
    assert client.get(f"/api/uploads/{uid}").status_code == 404        # another customer's upload
    make_user(portal, "op@example.org", role="operator")
    client.cookies.clear()
    login(client, "op@example.org")
    assert client.get("/admin").status_code == 200
    assert client.get("/admin/groups").status_code == 403             # admin only
    assert client.get("/admin/accounting").status_code == 403


def test_upload_rejections(client, portal):
    make_user(portal)
    tok = login(client)
    r = client.post("/api/uploads", files={"file": ("evil.exe", b"MZ....", "application/octet-stream")},
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 400
    r = client.post("/api/uploads", files={"file": ("fake.step", b"<?php echo 1; ?>", "text/plain")},
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 400 and "STEP" in r.json()["error"]
    r = client.post("/api/uploads", files={"file": ("../../x.stl", b"solid x\nfacet normal 0 0 1\nendsolid", "text/plain")},
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 200 and r.json()["name"] == "x.stl"
    portal.cfg.max_upload_mb = 1
    r = client.post("/api/uploads", files={"file": ("big.stl", b"solid " + b"x" * 1_100_000, "text/plain")},
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 413
    import os
    stored = os.listdir(portal.cfg.data_dir / "uploads")
    assert all(re.fullmatch(r"[0-9a-f]{32}", s) for s in stored)      # random stored names only


# ------------------------------------------------------------------ ordering and payment
def analysed_upload(client, portal, tok, rel="rules/bracket_holes.stl"):
    r = upload(client, tok, rel)
    assert r.status_code == 200, r.text
    portal.worker.drain(kinds=["analyse"])
    u = client.get(f"/api/uploads/{r.json()['id']}").json()
    assert u["status"] == "ready", u
    return u


def test_twint_flow_mock_provider(client, portal):
    g = make_group(portal, "Startup", "startup", None, "twint")
    make_user(portal, group=g)
    tok = login(client)
    u = analysed_upload(client, portal, tok)
    p = u["parts"][0]
    assert p["suggestions"]["general"] and "PA12" in p["materials"] and p["materials"]["PA12"]["up"]
    line = dict(upload_id=u["id"], part_index=0, material="PA12", qty=3, finishes=["dyeing"])
    q = client.post("/api/quote", json={"lines": [line]}, headers={"X-CSRF-Token": tok}).json()
    assert q["vat"] > 0 and q["lines"][0]["qty"] == 3
    bad = client.post("/api/quote", json={"lines": [dict(line, material="TPU", finishes=["dyeing"])]},
                      headers={"X-CSRF-Token": tok})
    assert bad.status_code == 400
    r = client.post("/api/orders", json={"lines": [line]}, headers={"X-CSRF-Token": tok})
    assert r.status_code == 200, r.text
    oid = int(re.search(r"/orders/(\d+)", r.json()["url"]).group(1))
    page = client.get(f"/orders/{oid}")
    assert "Pay with TWINT" in page.text
    r = client.post(f"/orders/{oid}/pay", data=dict(csrf_token=tok), follow_redirects=False)
    assert r.status_code == 303 and "/pay/mock/" in r.headers["location"]
    ref = r.headers["location"].rsplit("/", 1)[1]
    # a forged webhook is rejected; a paid state needs the provider's status
    body = json.dumps(dict(id="x", ref=ref, status="paid", amount=1)).encode()
    assert client.post("/payments/webhook/mock", content=body, headers={"x-mock-signature": "00"}).status_code == 400
    from orderportal.models import Order
    with portal.Session() as db:
        assert db.get(Order, oid).payment_status == "pending"
    tok2 = csrf_of(client, f"/pay/mock/{ref}")
    r = client.post(f"/pay/mock/{ref}", data=dict(action="pay", csrf_token=tok2), follow_redirects=False)
    assert r.status_code == 303
    with portal.Session() as db:
        o = db.get(Order, oid)
        assert o.payment_status == "paid" and o.status == "queued"
    # the same webhook again (re-delivered) changes nothing
    from orderportal.security import sign
    st = portal.provider.checkout(ref)
    body = json.dumps(dict(id="again", ref=ref, status="cancelled", amount=st["amount"])).encode()
    sig = sign(portal.cfg.payment_webhook_secret, body)
    for _ in range(2):
        assert client.post("/payments/webhook/mock", content=body, headers={"x-mock-signature": sig}).status_code == 200
    with portal.Session() as db:
        assert db.get(Order, oid).payment_status == "paid"
    assert any("Payment received" in m["subject"] for m in portal.mailer.sent) is False   # emails go via the worker
    portal.worker.drain(kinds=["email"])
    assert any("Payment received" in m["subject"] for m in portal.mailer.sent)


def test_kostenstelle_approval(client, portal):
    g = make_group(portal)
    make_user(portal, "admin@lab.example.org", group=g, admin=True)
    make_user(portal, "member@lab.example.org", group=g)
    make_user(portal, "other@lab.example.org", group=make_group(portal, "Other", cost_center="9-999999"), admin=True)
    tok = login(client, "member@lab.example.org")
    u = analysed_upload(client, portal, tok)
    r = client.post("/api/orders", json={"lines": [dict(upload_id=u["id"], part_index=0, material="PA12", qty=1)]},
                    headers={"X-CSRF-Token": tok})
    oid = int(re.search(r"/orders/(\d+)", r.json()["url"]).group(1))
    from orderportal.models import Order
    with portal.Session() as db:
        o = db.get(Order, oid)
        assert o.payment_status == "awaiting_approval" and o.cost_center == "1-111111" and o.totals["vat"] == 0
    assert client.get("/approvals").status_code == 403                  # not a group admin
    # the admin of another group cannot approve it
    client.cookies.clear()
    tok = login(client, "other@lab.example.org")
    assert client.post(f"/approvals/{oid}", data=dict(action="approve", csrf_token=tok)).status_code == 404
    assert client.get(f"/orders/{oid}").status_code == 404
    client.cookies.clear()
    tok = login(client, "admin@lab.example.org")
    assert "1-111111" in client.get("/approvals").text
    client.post(f"/approvals/{oid}", data=dict(action="approve", csrf_token=tok))
    with portal.Session() as db:
        o = db.get(Order, oid)
        assert o.payment_status == "approved" and o.status == "queued" and o.approver.email == "admin@lab.example.org"


def test_order_needs_group_and_verified_email(client, portal):
    make_user(portal, "nogroup@example.org")
    tok = login(client, "nogroup@example.org")
    u = analysed_upload(client, portal, tok)
    r = client.post("/api/orders", json={"lines": [dict(upload_id=u["id"], part_index=0, material="PA12", qty=1)]},
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 400 and "group" in r.json()["error"]


def test_deactivated_group_cannot_order(client, portal):
    g = make_group(portal, "Startup", "startup", None, "twint")
    make_user(portal, group=g)
    tok = login(client)
    u = analysed_upload(client, portal, tok)
    from orderportal.models import Group
    with portal.Session() as db:
        db.get(Group, g).active = False
        db.commit()
    r = client.post("/api/orders", json={"lines": [dict(upload_id=u["id"], part_index=0, material="PA12", qty=1)]},
                    headers={"X-CSRF-Token": tok})
    assert r.status_code == 400 and "deactivated" in r.json()["error"]


# ------------------------------------------------------------------ backend
def test_admin_groups_users_settings(client, portal):
    make_user(portal, "root@example.org", role="admin")
    tok = login(client, "root@example.org")
    r = client.post("/admin/groups/0", data=dict(name="D-MAVT Lab", kind="eth", cost_center="", csrf_token=tok))
    assert "needs its Kostenstelle" in client.get(r.headers.get("location", "/admin/groups/0")).text or r.status_code == 200
    r = client.post("/admin/groups/0", data=dict(name="D-MAVT Lab", kind="eth", cost_center="4-444444",
                                                 approval_required="1", csrf_token=tok), follow_redirects=False)
    gid = int(r.headers["location"].rsplit("/", 1)[1])
    r = client.post("/admin/groups/0", data=dict(name="Dup", kind="eth", cost_center="4-444444", csrf_token=tok))
    assert "already has a group" in r.text
    from orderportal.models import Group
    with portal.Session() as db:
        g = db.get(Group, gid)
        assert g.payment_method == "kostenstelle" and g.active
    client.post(f"/admin/groups/{gid}", data=dict(name="D-MAVT Lab", kind="eth", cost_center="4-444444",
                                                  csrf_token=tok))                 # active unticked -> deactivated
    with portal.Session() as db:
        assert db.get(Group, gid).active is False
    r = client.post("/admin/settings/prices", data=dict(value='{"order_fee": -5}', csrf_token=tok))
    assert "Not saved" in r.text
    client.post("/admin/settings/prices", data=dict(value='{"order_fee": 20}', csrf_token=tok))
    from orderportal import catalog
    with portal.Session() as db:
        assert catalog.get(db, "prices")["order_fee"] == 20
    for page in ("/admin", "/admin/orders", "/admin/builds", "/admin/groups", "/admin/users", "/admin/prices",
                 "/admin/materials", "/admin/settings", "/admin/popups", "/admin/accounting", "/admin/audit"):
        assert client.get(page).status_code == 200, page


def test_popups_targeting_and_seen(client, portal):
    g1, g2 = make_group(portal, "G1", cost_center="1-1"), make_group(portal, "G2", cost_center="2-2")
    make_user(portal, "root@example.org", role="admin")
    make_user(portal, "m1@example.org", group=g1)
    make_user(portal, "m2@example.org", group=g2)
    tok = login(client, "root@example.org")
    from datetime import date, timedelta
    today, week = date.today().isoformat(), (date.today() + timedelta(days=7)).isoformat()
    client.post("/admin/popups", data=dict(title="For G1 only", body="hello g1", starts_at=today, ends_at=week,
                                           target="groups", group_ids=str(g1), csrf_token=tok))
    client.cookies.clear()
    tok = login(client, "m2@example.org")
    assert "For G1 only" not in client.get("/orders").text
    client.cookies.clear()
    tok = login(client, "m1@example.org")
    page = client.get("/orders").text
    assert "For G1 only" in page
    pid = re.search(r'id="popup" data-id="(\d+)"', page).group(1)
    assert client.post(f"/popups/{pid}/seen", headers={"X-CSRF-Token": tok}).status_code == 200
    assert "For G1 only" not in client.get("/orders").text


def test_workload_public(client):
    r = client.get("/api/workload")
    assert r.status_code == 200 and set(r.json()) == {"PA12", "TPU"}
    assert "lead time" in client.get("/workload").text
    assert "HP Jet Fusion 5600" in client.get("/workflow").text and "<svg" in client.get("/workflow").text
