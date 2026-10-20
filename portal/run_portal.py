#!/usr/bin/env python3
"""start the order portal (one command):

    python portal/run_portal.py                 -> http://127.0.0.1:8770, demo data on the first start
    python portal/run_portal.py --no-seed --port 9000 --host 0.0.0.0
    python portal/run_portal.py --seed-only     -> create the demo data and exit

Configuration comes from the environment (PORTAL_*, see portal/README.md). The worker runs inside this process
unless PORTAL_WORKER=external (then start `python -m orderportal.worker` from portal/ as well).
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def main(argv=None):
    ap = argparse.ArgumentParser(description="3D print order portal (knapsack)")
    ap.add_argument("--host", default=os.environ.get("PORTAL_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORTAL_PORT", "8770")))
    ap.add_argument("--no-seed", action="store_true", help="do not create demo data on an empty database")
    ap.add_argument("--seed-only", action="store_true", help="create the demo data and exit")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--pack-profile", choices=("normal", "quick", "test"), help="knapsack run time for builds")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if a.pack_profile:
        os.environ["PORTAL_PACK_PROFILE"] = a.pack_profile
    os.environ.setdefault("PORTAL_BASE_URL", f"http://{'127.0.0.1' if a.host in ('0.0.0.0', '::') else a.host}:{a.port}")
    from orderportal.context import Portal
    portal = Portal()
    from orderportal import seed
    if a.seed_only or (not a.no_seed and seed.empty(portal)):
        seed.run(portal, log=print)
        if a.seed_only:
            return 0
    from orderportal.app import create_app
    import uvicorn
    app = create_app(portal)
    url = portal.cfg.base_url
    print(f"order portal: {url}  (data {portal.cfg.data_dir}, mail backend {portal.cfg.mail_backend}, payment "
          f"{portal.cfg.payment_provider}, worker {portal.cfg.worker}, packing {portal.cfg.pack_profile})")
    if not a.no_browser and not portal.cfg.production:
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=a.host, port=a.port, proxy_headers=portal.cfg.trust_proxy,
                forwarded_allow_ips="*" if portal.cfg.trust_proxy else None, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
