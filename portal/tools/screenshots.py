"""screenshots of the main pages of a running portal with the demo data (seed.py), 1440 x 900, navy theme.

    python portal/run_portal.py --no-browser &          (demo data on first start)
    python portal/tools/screenshots.py [--base http://127.0.0.1:8770] [--out portal/docs/screenshots]

Also prints every browser console error and failed request (a page with one is reported)."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

CHROMIUM = "/opt/pw-browsers/chromium"


def login(page, base, email, password):
    page.goto(f"{base}/login")
    page.fill("#email", email)
    page.fill("#password", password)
    page.click("button.primary")
    page.wait_for_load_state("networkidle")
    while page.locator("#popup-ok").count() and page.locator("#popup-ok").is_visible():
        page.click("#popup-ok")
        page.wait_for_timeout(800)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8770")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "docs" / "screenshots"))
    ap.add_argument("--light", action="store_true")
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    problems = []
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM if Path(CHROMIUM).exists() else None,
                               args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])

        def ctx():
            c = br.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1, bypass_csp=True)
            pg = c.new_page()
            pg.on("console", lambda m: m.type == "error" and problems.append(f"{pg.url}: console {m.text}"))
            pg.on("pageerror", lambda e: problems.append(f"{pg.url}: {e}"))
            pg.on("response", lambda r: r.status >= 400 and problems.append(f"{r.url}: HTTP {r.status}"))
            return c, pg

        def shot(pg, name, full=True):
            pg.wait_for_load_state("networkidle")
            pg.wait_for_function("[...document.images].every(i => i.complete)", timeout=20_000)
            pg.wait_for_timeout(400)
            pg.screenshot(path=str(out / f"{name}.png"), full_page=full)
            print("shot", name)

        c, pg = ctx()
        pg.goto(f"{a.base}/"); shot(pg, "01_home")
        pg.goto(f"{a.base}/workflow"); shot(pg, "02_workflow")
        pg.goto(f"{a.base}/workload"); shot(pg, "03_workload")
        pg.goto(f"{a.base}/register"); shot(pg, "04_register", full=False)
        c.close()
        # a customer (startup, TWINT) - popup after login, a new order with suggestions, the ready order
        c, pg = ctx()
        pg.goto(f"{a.base}/login")
        pg.fill("#email", "clara@alpine.example.org"); pg.fill("#password", "demo-portal-2026")
        pg.click("button.primary"); pg.wait_for_load_state("networkidle")
        if pg.locator("#popup-ok").count():
            shot(pg, "05_popup_after_login", full=False)
        while pg.locator("#popup-ok").count() and pg.locator("#popup-ok").is_visible():
            pg.click("#popup-ok"); pg.wait_for_timeout(800)
        pg.goto(f"{a.base}/orders"); shot(pg, "06_orders")
        pg.goto(f"{a.base}/orders/new")
        repo = Path(__file__).resolve().parents[2]
        pg.set_input_files("#file", [str(repo / "test" / "rules" / "bracket_holes.stl"),
                                     str(repo / "test" / "traps" / "closed_box_120x120x70.stl")])
        pg.wait_for_selector("article.part", timeout=180_000)
        pg.wait_for_function("document.querySelectorAll('article.part').length >= 2", timeout=240_000)
        pg.wait_for_function("document.querySelector('#sum-total').textContent.includes('CHF')", timeout=60_000)
        pg.locator("article.part input[type=checkbox][value=dyeing]").first.check()
        pg.wait_for_timeout(800)
        shot(pg, "07_new_order_suggestions")
        pg.locator("article.part select").nth(0).select_option("TPU")
        pg.wait_for_timeout(800)
        pg.wait_for_timeout(1200)
        pg.locator("article.part").first.screenshot(path=str(out / "08_part_tpu_finish_rules.png"))
        print("shot 08_part_tpu_finish_rules")
        while pg.locator("button.link", has_text="Remove").count():
            pg.locator("button.link", has_text="Remove").first.click(); pg.wait_for_timeout(500)
        pg.goto(f"{a.base}/orders")
        link = pg.locator("a", has_text="P-2026-00002").first
        link.click(); pg.wait_for_load_state("networkidle")
        shot(pg, "09_order_ready_with_report")
        c.close()
        # group admin: approvals
        c, pg = ctx()
        login(pg, a.base, "anna@pdl.example.org", "demo-portal-2026")
        pg.goto(f"{a.base}/approvals"); shot(pg, "10_approvals")
        c.close()
        # operator / admin backend
        c, pg = ctx()
        login(pg, a.base, "admin@print.example.org", "demo-staff-2026!")
        pg.goto(f"{a.base}/admin"); shot(pg, "11_admin_dashboard")
        pg.goto(f"{a.base}/admin/builds"); shot(pg, "12_builds_queue")
        pg.goto(f"{a.base}/admin/builds?status=review")
        pg.locator("table a").first.click(); pg.wait_for_load_state("networkidle")
        pg.wait_for_selector("#viewer canvas", timeout=30_000); pg.wait_for_timeout(2500)
        btn = pg.locator("#plist button").first
        if btn.count():
            btn.click(); pg.click("[data-mv='1,0,0']"); pg.wait_for_timeout(2500)
        shot(pg, "13_build_review_editor", full=False)
        pg.goto(f"{a.base}/admin/builds?status=qm")
        pg.locator("table a").first.click(); pg.wait_for_load_state("networkidle"); pg.wait_for_timeout(2500)
        shot(pg, "14_build_qm")
        pg.goto(f"{a.base}/admin/orders"); shot(pg, "15_admin_orders")
        pg.goto(f"{a.base}/admin/groups"); shot(pg, "16_groups")
        pg.goto(f"{a.base}/admin/popups"); shot(pg, "17_popups")
        pg.goto(f"{a.base}/admin/prices"); shot(pg, "18_prices", full=False)
        pg.goto(f"{a.base}/admin/materials"); shot(pg, "19_materials_finishes", full=False)
        pg.goto(f"{a.base}/admin/accounting"); shot(pg, "20_accounting")
        pg.goto(f"{a.base}/admin/users"); shot(pg, "21_users")
        c.close()
        br.close()
    for pr in problems:
        print("PROBLEM", pr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
