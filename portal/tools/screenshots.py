"""screenshots of the main pages of a running portal with the demo data (seed.py), 1440 x 900, navy theme.

    python portal/run_portal.py --no-browser &          (demo data on first start)
    python portal/tools/screenshots.py [--base http://127.0.0.1:8770] [--out portal/docs/screenshots]

Also prints every browser console error and failed request (a page with one is reported)."""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

CHROMIUM = "/opt/pw-browsers/chromium"
REPO = Path(__file__).resolve().parents[2]


def until(pred, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.3)
    return False


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8770")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "docs" / "screenshots"))
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    B = a.base
    problems = []
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM if Path(CHROMIUM).exists() else None,
                               args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])

        def ctx():
            # bypass_csp only to pin the header for full-page pictures (the e2e test runs under the real CSP)
            c = br.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1, bypass_csp=True)
            pg = c.new_page()
            pg.set_default_timeout(60_000)
            pg.on("console", lambda m: m.type == "error" and problems.append(f"{pg.url}: console {m.text}"))
            pg.on("pageerror", lambda e: problems.append(f"{pg.url}: {e}"))
            pg.on("response", lambda r: r.status >= 400 and problems.append(f"{r.url}: HTTP {r.status}"))
            return c, pg

        def shot(pg, name, full=True, wait=0.6):
            pg.wait_for_load_state("networkidle")
            if full:
                pg.add_style_tag(content="header.top{position:static !important}")
            time.sleep(wait)
            pg.screenshot(path=str(out / f"{name}.png"), full_page=full)
            print("shot", name)

        def login(pg, email, pw, keep_popup=False):
            pg.goto(f"{B}/login")
            pg.fill("#email", email); pg.fill("#password", pw)
            pg.click("main button.primary"); pg.wait_for_load_state("networkidle")
            if keep_popup:
                return
            while pg.locator("#popup-ok").count() and pg.locator("#popup-ok").is_visible():
                pg.click("#popup-ok"); time.sleep(0.8)

        c, pg = ctx()
        pg.goto(f"{B}/"); shot(pg, "01_home")
        pg.goto(f"{B}/workflow"); shot(pg, "02_workflow_3d_overview", full=False, wait=3)
        pg.click("text=6 Cool"); time.sleep(3); shot(pg, "02b_workflow_3d_closeup", full=False, wait=0.3)
        pg.goto(f"{B}/workload"); shot(pg, "03_workload")
        pg.goto(f"{B}/tutorial"); time.sleep(1.5)
        for _ in range(3):
            pg.click(".tour-tip button.primary"); time.sleep(2.2)
        shot(pg, "04_tutorial_coach_marks", full=False, wait=0.3)
        c.close()
        # a customer (startup, TWINT): popup after login, the tutorial offer, a new order, the design check
        c, pg = ctx()
        login(pg, "clara@alpine.example.org", "demo-portal-2026", keep_popup=True)
        if pg.locator("#popup-ok").count():
            shot(pg, "05_popup_after_login", full=False)
        while pg.locator("#popup-ok").count() and pg.locator("#popup-ok").is_visible():
            pg.click("#popup-ok"); time.sleep(0.8)
        pg.goto(f"{B}/orders")
        if pg.locator("#first-tut").count():
            shot(pg, "06_orders_with_tutorial_offer", full=False)
            pg.click("#first-tut-no"); time.sleep(0.5)
        pg.goto(f"{B}/orders/new")
        pg.set_input_files("#file", [str(REPO / "test" / "rules" / "bracket_holes.stl"),
                                     str(REPO / "test" / "rules" / "plate_150x100x3.stl")])
        until(lambda: pg.locator("article.part .stage.ready").count() >= 2, 240)
        until(lambda: "CHF" in pg.inner_text("#sum-total"), 60)
        br_card = pg.locator("article.part", has_text="bracket_holes")
        br_card.locator("input[value=dyeing]").check()
        br_card.locator("button", has_text="⟲ X").click()
        br_card.locator("button.lock").click()
        until(lambda: "Your orientation" in br_card.inner_text(), 60)
        plate = pg.locator("article.part", has_text="plate_150x100x3")
        plate.locator("details.issues summary").click()
        time.sleep(1.5)
        shot(pg, "07_new_order_3d_lock_issues")
        br_card.screenshot(path=str(out / "08_part_card_orientation_locked.png")); print("shot 08")
        pg.goto(f"{B}/design-check")
        until(lambda: pg.locator("article.part .stage.ready").count() >= 1, 120)
        time.sleep(1.5)
        shot(pg, "09_design_check")
        while pg.locator("button.link", has_text="Remove").count():
            pg.locator("button.link", has_text="Remove").first.click(); time.sleep(0.6)
        pg.goto(f"{B}/orders")
        pg.locator("a", has_text="P-2026-00002").first.click()
        until(lambda: pg.locator(".pv.ready").count() >= 1, 60)
        shot(pg, "10_order_ready_3d_chat_report", wait=1.5)
        pg.goto(f"{B}/reports"); shot(pg, "11_qm_reports")
        c.close()
        # operator / admin backend
        c, pg = ctx()
        login(pg, "operator@print.example.org", "demo-staff-2026!")
        pg.goto(f"{B}/admin"); shot(pg, "12_admin_dashboard")
        pg.goto(f"{B}/admin/orders?status=packed")
        pg.locator("a", has_text="P-2026-00003").first.click()
        until(lambda: pg.locator(".pv.ready").count() >= 1, 60)
        shot(pg, "13_admin_order_handover_chat_3d", wait=1.5)
        pg.goto(f"{B}/admin/builds"); shot(pg, "14_builds_queue")
        pg.goto(f"{B}/admin/builds?status=review")
        pg.locator("a[href^='/admin/builds/']").last.click(); pg.wait_for_load_state("networkidle")
        pg.wait_for_selector("#viewer canvas", timeout=30_000); time.sleep(2.5)
        btn = pg.locator("#plist button").first
        if btn.count():
            btn.click(); pg.click("[data-mv='1,0,0']"); time.sleep(2.5)
        shot(pg, "15_build_review_editor", full=False)
        pg.goto(f"{B}/admin/builds?status=qm")
        pg.locator("a[href^='/admin/builds/']").last.click(); pg.wait_for_load_state("networkidle"); time.sleep(2.5)
        pg.locator("#qm").scroll_into_view_if_needed()
        shot(pg, "16_build_qm_measurement_plan")
        c.close()
        c, pg = ctx()
        login(pg, "admin@print.example.org", "demo-staff-2026!")
        for path, name, full in [("/admin/costcenters", "17_kostenstellen_registry", True),
                                 ("/admin/emails", "18_automatic_emails", False),
                                 ("/admin/settings", "19_settings", False),
                                 ("/admin/orders", "20_admin_orders", True), ("/admin/groups", "21_groups", True),
                                 ("/admin/popups", "22_popups", True), ("/admin/prices", "23_prices", False),
                                 ("/admin/materials", "24_materials_finishes", False),
                                 ("/admin/accounting", "25_accounting", True), ("/admin/users", "26_users", True)]:
            pg.goto(f"{B}{path}"); shot(pg, name, full=full)
        c.close()
        br.close()
    for pr in problems:
        print("PROBLEM", pr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
