"""v0.3: the operator's overview and print jobs through the web pages (Plan print, netfabb zip, did-not-fit move,
step stamps, roles), the three.js modules without an import map, separate upload lists for New order and Design
check, Remove all."""
from __future__ import annotations

import io
import re
import zipfile

from conftest import PARTS, login, make_group, make_user
from test_flow import order


def staff_login(client, portal, email="op@example.org", role="operator", name="Olga Op"):
    make_user(portal, email, name, role=role)
    return login(client, email)


def job_id(r):
    m = re.search(r"/admin/builds/(\d+)", r.headers.get("location", ""))
    assert m, (r.status_code, r.headers.get("location"))
    return int(m.group(1))


def test_plan_print_zip_job_move_and_steps(client, portal):
    g = make_group(portal, approval_required=False)
    make_user(portal, "m@example.org", group=g)
    oid = order(portal, "m@example.org", "rules/bracket_holes.stl", qty=4, finishes=["dyeing"])
    oid2 = order(portal, "m@example.org", "rules/plate_150x100x3.stl", qty=1)
    tok = staff_login(client, portal)
    page = client.get("/admin/plan").text
    from orderportal.models import Build, Order
    with portal.Session() as db:
        it, it2 = db.get(Order, oid).items[0], db.get(Order, oid2).items[0]
        iid, iid2, pid = it.id, it2.id, it.part_id
    assert pid in page and f'name="n_{iid}"' in page and "Download for netfabb" in page
    # the zip for netfabb: the ticked parts, the download is noted on them
    r = client.post("/admin/plan", data=dict(csrf_token=tok, material="PA12", action="zip", sel=[iid, iid2],
                                             **{f"n_{iid}": "4", f"n_{iid2}": "1"}))
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    z = zipfile.ZipFile(io.BytesIO(r.content))
    assert any(n.startswith(f"{pid}_x4_PA12_dyed_") for n in z.namelist()) and "manifest.csv" in z.namelist()
    assert "downloaded" in client.get("/admin/plan").text                 # who / when on the waiting list
    # the print job with the ticked parts (3 of 4 brackets, the plate) and the customers' email
    r = client.post("/admin/plan", data=dict(csrf_token=tok, material="PA12", action="create", target="new",
                                             start="2030-05-06T08:00", notify="1", sel=[iid, iid2],
                                             **{f"n_{iid}": "3", f"n_{iid2}": "1"}), follow_redirects=False)
    bid = job_id(r)
    with portal.Session() as db:
        b = db.get(Build, bid)
        assert b.status == "planned" and b.n_copies == 4 and b.planned_start.year == 2030
        assert db.get(Order, oid).status == "queued"                         # 1 bracket still waits
    page = client.get(f"/admin/builds/{bid}").text
    assert "Print started" in page and f'name="mv_{iid}"' in page
    # one bracket did not fit: to the next print job (made for the next print day), the customer is told
    r = client.post(f"/admin/builds/{bid}/action", data=dict(csrf_token=tok, action="move", to="next", notify="1",
                                                             **{f"mv_{iid}": "1"}), follow_redirects=False)
    assert r.status_code == 303
    with portal.Session() as db:
        jobs = db.query(Build).order_by(Build.id).all()
        assert len(jobs) == 2 and jobs[1].reason == "overflow" and jobs[1].n_copies == 1
        assert jobs[1].planned_start.day == 7                               # Wed 7 May 2030 (next workday)
        nid = jobs[1].id
    # the remaining bracket into the overflow job, from Plan print ("Add to ...")
    r = client.post("/admin/plan", data=dict(csrf_token=tok, material="PA12", action="create", target=str(nid),
                                             sel=[iid], **{f"n_{iid}": "1"}), follow_redirects=False)
    assert job_id(r) == nid
    with portal.Session() as db:
        assert db.get(Build, nid).n_copies == 2 and db.get(Order, oid).status == "packed"
    # the steps of the first job; a finishing step ticked through the page is stamped with the operator
    for st in ("printing", "cooling", "post_processing"):
        client.post(f"/admin/builds/{bid}/action", data=dict(csrf_token=tok, action=st, unit="BU 1 (PA12)"))
    client.post(f"/admin/builds/{bid}/action", data=dict(csrf_token=tok, action="qm"))
    with portal.Session() as db:
        assert db.get(Build, bid).status == "post_processing"               # refused: finishing steps not ticked
    client.post(f"/admin/builds/{bid}/action", data=dict(csrf_token=tok, action="steps", step="blasted"))
    client.post(f"/admin/orders/{oid}/action", data=dict(csrf_token=tok, action="step", item=iid, step="dyed", done="1"))
    client.post(f"/admin/builds/{bid}/action", data=dict(csrf_token=tok, action="qm"))
    with portal.Session() as db:
        b = db.get(Build, bid)
        it = db.get(Order, oid).items[0]
        assert b.status == "qm" and b.stamps["printing"]["by"] == "Olga Op" and b.build_unit == "BU 1 (PA12)"
        assert it.steps["dyed"]["by"] == "Olga Op" and it.steps["blasted"]["by"] == "Olga Op"
    page = client.get(f"/admin/orders/{oid}").text
    assert "Dyed black" in page and "Olga Op" in page and "Moved to another print job" in page
    portal.worker.drain(kinds=["email"])
    subj = [m["subject"] for m in portal.mailer.sent if m["to"] == "m@example.org"]
    assert any("printing planned for" in s for s in subj) and any("next build" in s for s in subj)
    # the overview pages show the steps with their counts
    dash = client.get("/admin").text
    assert 'class="pipe"' in dash and "Needs you" in dash and "Board" in dash
    lst = client.get("/admin/orders?step=qm").text
    assert "Open" in lst and "History" in lst


def test_backend_pages_are_staff_only(client, portal):
    make_user(portal, "c@example.org")
    tok = login(client, "c@example.org")
    for path in ("/admin", "/admin/plan", "/admin/builds", "/admin/orders"):
        assert client.get(path).status_code == 403, path
    r = client.post("/admin/plan", data=dict(csrf_token=tok, material="PA12", action="zip", sel=["1"], n_1="1"))
    assert r.status_code == 403
    r = client.post("/admin/builds/1/action", data=dict(csrf_token=tok, action="printing"))
    assert r.status_code == 403


def test_three_js_served_without_import_map(client, portal):
    r = client.get("/")
    csp = r.headers["content-security-policy"]
    assert "script-src 'self';" in csp and "sha256" not in csp               # no inline script at all
    assert "importmap" not in r.text
    js = client.get("/vendor/jsm/controls/OrbitControls.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    assert "from '/vendor/three.module.min.js'" in js.text and "from 'three'" not in js.text
    assert client.get("/vendor/three.module.min.js").status_code == 200
    for bad in ("/vendor/../knapsack_core.py", "/vendor/%2e%2e/knapsack_core.py", "/vendor/jsm/../../../README.md"):
        assert client.get(bad).status_code == 404, bad
    pv = client.get("/static/part_view.js").text
    assert "from '/vendor/three.module.min.js'" in pv
    on = client.get("/static/order_new.js").text
    assert "import('./part_view.js')" in on and "from './part_view.js'" not in on   # the 3D view is optional


def test_design_check_and_order_uploads_are_separate(client, portal):
    make_user(portal, "c@example.org")
    tok = login(client, "c@example.org")
    p = PARTS / "rules/bracket_holes.stl"

    def up(purpose):
        return client.post("/api/uploads", files={"file": (p.name, p.read_bytes(), "application/octet-stream")},
                           data={"purpose": purpose}, headers={"X-CSRF-Token": tok})
    a = up("check").json()["id"]
    b = up("order").json()["id"]
    portal.worker.drain(kinds=["analyse"])
    assert f'"uploads": [{a}]' in client.get("/design-check").text
    assert f'"uploads": [{b}]' in client.get("/orders/new").text
    r = client.post("/api/uploads/to-order", headers={"X-CSRF-Token": tok})
    assert r.json()["moved"] == 1 and f'"uploads": [{a}, {b}]' in client.get("/orders/new").text
    r = client.post("/api/uploads/clear", json={"purpose": "order"}, headers={"X-CSRF-Token": tok})
    assert r.json()["removed"] == 2 and '"uploads": []' in client.get("/orders/new").text
    assert client.get(f"/api/uploads/{a}").status_code == 404
    # the limit counts the files of one page that did not fail, and says how to go on
    portal.cfg.max_files_per_order = 2
    up("order"); up("order")
    r = up("order")
    assert r.status_code == 400 and "Remove all" in r.json()["error"]
    assert up("check").status_code == 200                                  # the Design check has its own list


def test_tutorial_has_no_popup(client, portal):
    from datetime import timedelta
    from orderportal.models import Popup, now
    with portal.Session() as db:
        db.add(Popup(title="Holiday", body="closed", starts_at=now() - timedelta(days=1), ends_at=now() + timedelta(days=2)))
        db.commit()
    make_user(portal, "c@example.org")
    login(client, "c@example.org")
    assert 'id="popup"' in client.get("/orders").text
    t = client.get("/tutorial").text
    assert 'id="popup"' not in t and 'id="first-tut"' not in t and "tutorial.js" in t


def test_netfabb_manifest_has_no_formulas(portal):
    """customer text in the manifest cannot become a spreadsheet formula"""
    from orderportal import netfabb
    from orderportal.models import Order
    g = make_group(portal, approval_required=False)
    make_user(portal, "evil@example.org", name='=HYPERLINK("http://evil.example","x")', group=g)
    oid = order(portal, "evil@example.org", "rules/bracket_holes.stl", qty=1,
                dims=[dict(text="@SUM(1+1)", nominal=10, tol=0.2)])
    with portal.Session() as db:
        it = db.get(Order, oid).items[0]
        data, _ = netfabb.make_zip(portal.cfg.data_dir, [(it, 1)])
    text = zipfile.ZipFile(io.BytesIO(data)).read("manifest.csv").decode("utf-8-sig")
    import csv
    cells = [c for row in csv.reader(io.StringIO(text), delimiter=";") for c in row]
    assert "'=HYPERLINK(\"http://evil.example\",\"x\")" in cells
    assert not any(c[:1] in ("=", "@", "+") for c in cells)
