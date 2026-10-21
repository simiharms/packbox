"""knapsack 5's real app next to the portal: started as run_portal.py starts it (here with a learning folder of its
own), two orders pulled into it, knapsack packs them (the request its Pack button sends, Quick), the portal takes
the result over and saves knapsack's 3MF. knapsack itself is unchanged; its learning data is its own, as in knapsack 5
- the portal's private folder stays empty."""
from __future__ import annotations

import io
import json
import os
import time
import urllib.request
import zipfile

import pytest

from conftest import REPO, make_group, make_user
from test_flow import order
from test_v04 import free_port, until


@pytest.fixture(scope="module")
def knapsack_app(tmp_path_factory):
    from orderportal import launch
    d = tmp_path_factory.mktemp("knapsack")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PORTAL_")}
    env["KNAPSACK_LEARN_DIR"] = str(d / "learning")
    proc, url = launch.start_knapsack(REPO, d / "work", env, d / "knapsack.log", port=free_port(), wait_s=180)
    assert url, (d / "knapsack.log").read_text()[-3000:]
    yield dict(url=url, learn=d / "learning")
    launch.stop_child(proc)


def api(url, path, data=None):
    req = urllib.request.Request(url + path, data=None if data is None else json.dumps(data).encode(),
                                 headers={"X-Knapsack": "1", "Content-Type": "application/json"},
                                 method="GET" if data is None else "POST")
    from orderportal import launch
    with launch.LOCAL.open(req, timeout=60) as r:
        return json.loads(r.read())


def test_pull_pack_take_over_with_knapsack(portal, knapsack_app):
    from orderportal import knapsack_bridge as ks, production
    from orderportal.models import Build, Order, User
    url = knapsack_app["url"]
    portal.cfg.knapsack = url
    g = make_group(portal, approval_required=False)
    make_user(portal, "m@example.org", group=g)
    o1 = order(portal, "m@example.org", "rules/rod_150.stl", qty=6)
    o2 = order(portal, "m@example.org", "rules/plate_150x100x3.stl", qty=2)
    uid = make_user(portal, "op@example.org", "Olga Op", role="operator")
    with portal.Session() as db:
        picks = [(it, production.free_copies(it)) for oid in (o1, o2) for it in db.get(Order, oid).items]
        ids = [it.part_id for it, _ in picks]
        pid = ks.pull(portal, picks, db.get(User, uid), replace=True)
    assert until(lambda: ks.PULLS[pid]["status"] != "running", 300)
    assert ks.PULLS[pid]["status"] == "done", ks.PULLS[pid]
    parts = api(url, "/api/parts")
    assert sorted(p["name"].split("_")[0] for p in parts) == sorted(ids) and sorted(p["qty"] for p in parts) == [2, 6]
    # the operator presses Pack in knapsack
    job = api(url, "/api/pack", dict(settings=dict(material="PA12", run_time="quick"), name="portal_test",
                                     parts=[dict(uid=p["uid"], qty=p["qty"]) for p in parts]))["id"]
    assert until(lambda: api(url, f"/api/job/{job}")["status"] != "running", 600)
    j = api(url, f"/api/job/{job}")
    assert j["status"] == "done", j.get("error")
    with portal.Session() as db:
        r = ks.result(portal, db)
        assert r["id"] == job and r["material_ok"] and not r["foreign"]
        placed = sum(x["placed"] for x in r["rows"])
        assert placed == j["summary"]["placed"] > 0
        v = r["verdict"]
        assert v["volume_cm3"] == round(j["summary"]["part_volume_cm3"], 1) and v["worth_cm3"] == 1025
        b, nb, _ = ks.take_over(portal, db, job, db.get(User, uid), notify=False, overflow="next")
        db.commit()
        bid = b.id
        assert b.n_copies == placed and b.reason == "knapsack" and (nb is None) == (placed == 8)
    ks.after_take_over(portal, bid, url, job, tidy=True)
    assert until(lambda: ks.FETCHES.get(bid, {}).get("status") not in (None, "running"), 600)
    with portal.Session() as db:
        b = db.get(Build, bid)
        assert not b.files["fetch_error"], b.files
        z = zipfile.ZipFile(io.BytesIO((portal.cfg.data_dir / "builds" / b.number / b.files["3mf"]).read_bytes()))
        assert "3D/3dmodel.model" in z.namelist()
        assert (portal.cfg.data_dir / "builds" / b.number / b.files["pdf"]).read_bytes()[:4] == b"%PDF"
    if placed == 8:
        assert api(url, "/api/parts") == []                                    # taken over: knapsack is tidy
    # knapsack keeps its learning data as always (its own folder); the portal's private folder stays empty
    private = portal.cfg.data_dir / "knapsack-learning-unused"
    assert not private.exists() or not any(private.rglob("*"))
    time.sleep(0.5)
