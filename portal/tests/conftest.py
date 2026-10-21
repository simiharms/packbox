"""fixtures: a fresh portal per test (temporary data folder, SQLite, worker driven by hand, file mail backend)"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

PORTAL = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PORTAL))
REPO = PORTAL.parent
PARTS = REPO / "test"


@pytest.fixture
def portal(tmp_path, monkeypatch):
    for k in list(__import__("os").environ):
        if k.startswith("PORTAL_"):
            monkeypatch.delenv(k, raising=False)
    from orderportal.context import Portal
    p = Portal(data_dir=tmp_path / "data", worker="off", mail_backend="file",
               base_url="http://testserver", knapsack="off")     # a test that needs knapsack sets its URL
    from orderportal.worker import Worker
    p.worker = Worker(p)                      # not started: the tests drain its jobs by hand
    return p


@pytest.fixture
def app(portal):
    from orderportal.app import create_app
    return create_app(portal, start_worker=False)


@pytest.fixture
def client(app):
    from fastapi.testclient import TestClient
    with TestClient(app) as c:
        yield c


def csrf_of(client, path="/"):
    r = client.get(path)
    m = re.search(r'name="csrf-token" content="([^"]+)"', r.text)
    assert m, r.text[:300]
    return m.group(1)


def make_user(portal, email="cust@example.org", name="Cust Omer", role="customer", group=None, admin=False,
              password="correct horse battery", verified=True):
    from orderportal import services
    from orderportal.models import User, now
    from orderportal.security import hash_password
    with portal.Session() as db:
        u = User(email=email, name=name, role=role, password_hash=hash_password(password),
                 email_verified_at=now() if verified else None)
        db.add(u)
        db.flush()
        if group is not None:
            from orderportal.models import Group
            services.set_membership(db, u, db.get(Group, group), admin)
        db.commit()
        return u.id


def make_group(portal, name="Lab", kind="eth", cost_center="1-111111", payment_method="kostenstelle",
               approval_required=True, code=None):
    from orderportal.models import Group
    from orderportal import services
    with portal.Session() as db:
        g = Group(name=name, kind=kind, cost_center=cost_center, payment_method=payment_method,
                  approval_required=approval_required, invite_code=code or services.invite_code())
        db.add(g)
        if cost_center:                                   # the number is in the Kostenstellen registry
            from orderportal import costcenters
            costcenters.upsert(db, [dict(number=cost_center, name=f"{name} KS", owner_email="owner@ks.example.org")],
                               "csv")
        db.commit()
        return g.id


def login(client, email="cust@example.org", password="correct horse battery"):
    tok = csrf_of(client, "/login")
    r = client.post("/login", data=dict(email=email, password=password, csrf_token=tok), follow_redirects=False)
    assert r.status_code == 303, r.text[:500]
    return csrf_of(client, "/account")


def upload(client, tok, rel="rules/bracket_holes.stl", name=None):
    p = PARTS / rel
    r = client.post("/api/uploads", files={"file": (name or p.name, p.read_bytes(), "application/octet-stream")},
                    headers={"X-CSRF-Token": tok})
    return r
