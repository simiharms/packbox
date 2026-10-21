"""the browser tests' shared server with the demo data (seed.py), started once per test session"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

# this file shadows tests/conftest.py for "from conftest import ...": its helpers are re-exported here
import importlib.util as _ilu                                    # noqa: E402
_spec = _ilu.spec_from_file_location("portal_tests_base", HERE.parent / "conftest.py")
_base = _ilu.module_from_spec(_spec)
_spec.loader.exec_module(_base)
PARTS, REPO, PORTAL = _base.PARTS, _base.REPO, _base.PORTAL
make_user, make_group, csrf_of, login = _base.make_user, _base.make_group, _base.csrf_of, _base.login


@pytest.fixture(scope="session")
def knapsack_app(tmp_path_factory):
    """knapsack 5's app (unchanged) on a free port, with a work and a learning folder of its own"""
    import os
    from test_browser_flow import free_port
    from orderportal import launch
    d = tmp_path_factory.mktemp("knapsack")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PORTAL_")}
    env["KNAPSACK_LEARN_DIR"] = str(d / "learning")
    proc, url = launch.start_knapsack(REPO, d / "work", env, d / "knapsack.log", port=free_port(), wait_s=180)
    assert url, (d / "knapsack.log").read_text()[-3000:]
    yield url
    launch.stop_child(proc)


@pytest.fixture(scope="session")
def demo(tmp_path_factory, knapsack_app):
    import os
    for k in list(os.environ):
        if k.startswith("PORTAL_"):
            del os.environ[k]
    import uvicorn
    from test_browser_flow import free_port
    from orderportal import seed
    from orderportal.app import create_app
    from orderportal.context import Portal
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    portal = Portal(data_dir=tmp_path_factory.mktemp("demo") / "data", worker="thread", mail_backend="file",
                    base_url=base, rate_limits=False, knapsack=knapsack_app)
    seed.run(portal, log=lambda m: None)
    app = create_app(portal)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.1)
    from sqlalchemy import select
    from orderportal.models import Build, Order, User
    with portal.Session() as db:
        ben = db.scalar(select(User).where(User.email == "ben@pdl.example.org"))
        oid = db.scalar(select(Order.id).where(Order.user_id == ben.id).order_by(Order.id))
        bid = db.scalar(select(Build.id).where(Build.status == "planned").order_by(Build.id))
    yield dict(base=base, portal=portal, ben_order=oid, planned_job=bid, knapsack=knapsack_app)
    srv.should_exit = True
    th.join(10)
