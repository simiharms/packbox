#!/usr/bin/env python3
"""start the order portal (one command):

    python portal/run_portal.py                 -> http://127.0.0.1:8770, demo data on the first start
    python portal/run_portal.py --no-seed --port 9000 --host 0.0.0.0
    python portal/run_portal.py --seed-only     -> create the demo data and exit
    python portal/run_portal.py --stop          -> stop the portal running on the port

An order portal still running on the port (the window of an earlier start) is stopped first, so the version in this
folder is the one that opens; another program on the port: the next free port is used. knapsack's app (knapsack 5,
unchanged) starts next to the portal for the backend's knapsack page, unless one is running already
(PORTAL_KNAPSACK=off or --no-knapsack: without it; production: only with PORTAL_KNAPSACK set). Configuration comes from the environment (PORTAL_*, see portal/README.md). The
worker runs inside this process unless PORTAL_WORKER=external (then start `python -m orderportal.worker` from portal/).
"""
from __future__ import annotations

import argparse
import atexit
import logging
import os
import signal
import sys
import threading
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def main(argv=None):
    ap = argparse.ArgumentParser(description="3D print order portal")
    ap.add_argument("--host", default=os.environ.get("PORTAL_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORTAL_PORT", "8770")))
    ap.add_argument("--no-seed", action="store_true", help="do not create demo data on an empty database")
    ap.add_argument("--seed-only", action="store_true", help="create the demo data and exit")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-knapsack", action="store_true", help="do not start knapsack's app next to the portal")
    ap.add_argument("--keep-old", action="store_true", help="do not stop an order portal on the port: use the next one")
    ap.add_argument("--stop", action="store_true", help="stop the order portal running on the port and exit")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    from orderportal import __version__, launch
    data_dir = Path(os.environ.get("PORTAL_DATA_DIR") or (HERE / "data"))
    check_host = "127.0.0.1" if a.host in ("0.0.0.0", "::", "") else a.host
    if a.stop:                                         # the port asked for, or the one this data folder's portal took
        info = launch.read_pid_file(data_dir)
        for port in dict.fromkeys([a.port] + ([info["port"]] if isinstance(info.get("port"), int) else [])):
            if launch.portal_at(check_host, port) is not None:
                ok = launch.stop_portal(check_host, port, data_dir)
                print(f"order portal: stopped (port {port})." if ok else
                      f"order portal: could not stop the portal on port {port} - close its window.")
                return 0 if ok else 1
        print(f"order portal: no order portal runs on port {a.port}"
              + ("." if launch.port_free(check_host, a.port) else " (another program uses it)."))
        return 0
    production = os.environ.get("PORTAL_ENV") == "production"
    port = a.port
    if not a.seed_only:
        port = launch.choose_port(check_host, a.port, data_dir, replace=not (a.keep_old or production))
    os.environ.setdefault("PORTAL_BASE_URL", f"http://{check_host}:{port}")
    from orderportal.context import Portal
    portal = Portal()
    from orderportal import seed
    if a.seed_only or (not a.no_seed and seed.empty(portal)):
        seed.run(portal, log=print)
        if a.seed_only:
            return 0
    # knapsack's app next to the portal (knapsack 5, unchanged; in the background - the portal does not wait for it):
    # one already running is used as it is
    from orderportal import knapsack_bridge
    if not a.no_knapsack and portal.cfg.knapsack == "auto" and not (production and "PORTAL_KNAPSACK" not in os.environ):
        knapsack_bridge.start(portal, log_=print)
    from orderportal.app import create_app
    import uvicorn
    app = create_app(portal)
    url = portal.cfg.base_url
    server = uvicorn.Server(uvicorn.Config(app, host=a.host, port=port, proxy_headers=portal.cfg.trust_proxy,
                                           forwarded_allow_ips="*" if portal.cfg.trust_proxy else None,
                                           log_level="info"))
    app.state.server = server
    app.state.control_token = launch.write_pid_file(portal.cfg.data_dir, check_host, port)

    def cleanup():
        launch.stop_child(getattr(portal, "knapsack_proc", None))
        launch.remove_pid_file(portal.cfg.data_dir)
    atexit.register(cleanup)
    if hasattr(signal, "SIGHUP"):                       # the window is closed: stop cleanly (knapsack too)
        signal.signal(signal.SIGHUP, lambda *_: setattr(server, "should_exit", True))

    def stopped(*_):                                    # uvicorn stops gracefully, then raises SIGTERM again: tidy up
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stopped)
    print(f"order portal {__version__}: {url}  (data {portal.cfg.data_dir}, mail backend {portal.cfg.mail_backend}, "
          f"payment {portal.cfg.payment_provider}, worker {portal.cfg.worker})")
    print("order portal: to stop it, press Ctrl+C here or close this window.")
    if not a.no_browser and not portal.cfg.production:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    try:
        server.run()
    except KeyboardInterrupt:                           # Ctrl+C
        pass
    finally:
        cleanup()
    return 0


if __name__ == "__main__":
    sys.exit(main())
