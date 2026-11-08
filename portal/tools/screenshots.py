"""screenshots of the main pages of a running portal with the demo data (seed.py), 1440 x 900, navy theme, plus a
phone width and a browser without WebGL.

    python portal/run_portal.py --no-browser &          (demo data on the first start; knapsack starts next to it)
    python portal/tools/screenshots.py [--base http://127.0.0.1:8770] [--out portal/docs/screenshots]

Also prints every browser console error and failed request (a page with one is reported). Start the portal with
PORTAL_RATE_LIMITS=0: the tool logs in more often than the login limit allows. The knapsack pictures pull two
orders into the knapsack that runs next to the portal and pack them there (Quick) - as the Pack button does."""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

CHROMIUM = "/opt/pw-browsers/chromium"
REPO = Path(__file__).resolve().parents[2]
GL = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]


def until(pred, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.3)
    return False


def ks(url, path, data=None):
    """knapsack's API (the requests its own page sends)"""
    req = urllib.request.Request(url + path, data=None if data is None else json.dumps(data).encode(),
                                 headers={"X-Knapsack": "1", "Content-Type": "application/json"},
                                 method="GET" if data is None else "POST")
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=60) as r:
        return json.loads(r.read())


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8770")
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "docs" / "screenshots"))
    a = ap.parse_args(argv)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for f in out.glob("*.png"):                       # the set of pictures changes between versions
        f.unlink()
    B = a.base
    problems = []
    with sync_playwright() as p:
        exe = CHROMIUM if Path(CHROMIUM).exists() else None
        br = p.chromium.launch(executable_path=exe, args=GL)

        def ctx(width=1440, height=900, browser=None):
            # bypass_csp only to pin the header for full-page pictures (the e2e tests run under the real CSP)
            c = (browser or br).new_context(viewport={"width": width, "height": height}, device_scale_factor=1,
                                            bypass_csp=True, accept_downloads=True)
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
            pg.goto(f"{B}/login?pw=1")
            pg.fill("#email", email); pg.fill("#password", pw)
            pg.click("main button.primary"); pg.wait_for_load_state("networkidle")
            if keep_popup:
                return
            while pg.locator("#popup-ok").count() and pg.locator("#popup-ok").is_visible():
                pg.click("#popup-ok"); time.sleep(0.8)

        def link(pg, path, text):
            """the href of the first link to `path...` whose text matches"""
            pg.goto(f"{B}{path}")
            loc = pg.locator("a", has_text=re.compile(text)).first
            return loc.get_attribute("href")

        c, pg = ctx()
        pg.goto(f"{B}/"); shot(pg, "01_home")
        # v0.5: the login by code - no password
        pg.goto(f"{B}/login"); shot(pg, "01b_login_by_code", full=False)
        pg.fill("#login-email", "new.student@ethz.ch"); pg.click("#code-form button.go")
        pg.wait_for_selector("#code"); shot(pg, "01c_login_code_sent", full=False)
        c.close()
        # v0.5: a guest orders without an account (TWINT): upload, price, the ETH address, the code
        c, pg = ctx()
        pg.goto(f"{B}/orders/new")
        pg.locator("details.export-help summary").click(); time.sleep(0.3)
        shot(pg, "01d_guest_new_order_help")
        pg.set_input_files("#file", [str(REPO / "test" / "rules" / "bracket_holes.stl")])
        until(lambda: pg.locator("article.part .stage.ready").count() >= 1, 240)
        until(lambda: "CHF" in pg.inner_text("#sum-total"), 60)
        pg.fill("#g-name", "Gina Gast"); pg.fill("#g-email", "gina.gast@ethz.ch")
        pg.click("#g-send"); pg.wait_for_selector("#g-code-row:not([hidden])"); time.sleep(1)
        shot(pg, "01e_guest_checkout_twint_code")
        pg.once("dialog", lambda d: d.accept())
        pg.click("#clear-all"); time.sleep(0.8)
        pg.goto(f"{B}/workflow"); shot(pg, "02_workflow_3d_overview", full=False, wait=3)
        pg.click("text=6 Cool"); time.sleep(3); shot(pg, "02b_workflow_3d_closeup", full=False, wait=0.3)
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
        shot(pg, "06b_orders_current_previous")                           # v0.6: thumbnails, when, order again
        # v0.6: a project group request (the operator accepts it below)
        pg.goto(f"{B}/account")
        pg.click("#projects details summary")
        pg.fill("#gr-name", "Alpine Robotics - gripper project"); pg.fill("#gr-ks", "2-222222")
        pg.fill("#gr-note", "the gripper prototypes")
        pg.click("#group-request button.primary"); pg.wait_for_selector("text=Request sent")
        shot(pg, "06c_account_project_request", full=False)
        pg.goto(f"{B}/orders/new")
        pg.set_input_files("#file", [str(REPO / "test" / "rules" / "bracket_holes.stl"),
                                     str(REPO / "test" / "rules" / "plate_150x100x3.stl")])
        until(lambda: pg.locator("article.part .stage.ready").count() >= 2, 240)
        until(lambda: "CHF" in pg.inner_text("#sum-total"), 60)
        br_card = pg.locator("article.part", has_text="bracket_holes")
        br_card.locator("input[value=dyeing]").check()
        br_card.locator("details.orient-fold summary").click()             # the orientation is folded away (v0.5)
        br_card.locator("button", has_text="⟲ X").click()
        br_card.locator("button.lock").click()
        until(lambda: "Your orientation" in br_card.inner_text(), 60)
        plate = pg.locator("article.part", has_text="plate_150x100x3")
        plate.locator("details.issues summary").click()
        time.sleep(1.5)
        shot(pg, "07_new_order_3d_lock_issues")
        br_card.screenshot(path=str(out / "08_part_card_orientation_locked.png")); print("shot 08")
        pg.goto(f"{B}/design-check")
        pg.set_input_files("#file", [str(REPO / "test" / "rules" / "tube_60x40.step")])
        until(lambda: pg.locator("article.part .stage.ready").count() >= 1, 120)
        time.sleep(1.5)
        shot(pg, "09_design_check")
        pg.once("dialog", lambda d: d.accept())
        pg.click("#clear-all"); time.sleep(0.8)
        pg.goto(f"{B}/orders/new")
        pg.once("dialog", lambda d: d.accept())
        pg.click("#clear-all"); time.sleep(0.8)
        pg.goto(f"{B}{link(pg, '/orders', 'P-2026-00001')}")
        until(lambda: pg.locator(".pv.ready").count() >= 1, 60)
        shot(pg, "10_order_ready_pickup", wait=1.5)
        pg.click("#open-msgs"); time.sleep(1.2)
        shot(pg, "10c_order_messages_panel", full=False)
        pg.click("#msgs-panel [data-close]"); time.sleep(0.3)
        pg.click("#order-again")                                            # v0.5: the same parts and settings
        pg.wait_for_url(re.compile(r"/orders/new$"))
        until(lambda: pg.locator("article.part .stage.ready").count() >= 1, 240)
        until(lambda: "CHF" in pg.inner_text("#sum-total"), 60)
        shot(pg, "10b_order_again_prefilled", wait=1.5)
        pg.once("dialog", lambda d: d.accept())
        pg.click("#clear-all"); time.sleep(0.8)
        pg.goto(f"{B}/reports"); shot(pg, "11_qm_reports")
        c.close()
        # Ben: his order is split over two print jobs - the print dates on his order page
        c, pg = ctx()
        login(pg, "ben@pdl.example.org", "demo-portal-2026")
        pg.goto(f"{B}{link(pg, '/orders', 'P-2026-00004')}")
        until(lambda: pg.locator(".pv.ready").count() >= 1, 60)
        shot(pg, "12_customer_order_print_dates", wait=1.2)
        c.close()
        # the operator: Production (and its tour), Orders, Plan print, knapsack, print jobs, an order with its steps
        c, pg = ctx()
        login(pg, "operator@print.example.org", "demo-staff-2026!")
        pg.goto(f"{B}/admin"); shot(pg, "13_production_overview")
        if pg.locator("li.req").count():                                     # v0.6: one click
            pg.locator("section.needs").screenshot(path=str(out / "13c_project_request_one_click.png")); print("shot 13c")
            pg.locator("li.req").first.locator("button[value=accept]").click(); pg.wait_for_load_state("networkidle")
        pg.goto(f"{B}/workload"); shot(pg, "13d_workload_build_units")
        pg.goto(f"{B}/admin?tour=1"); time.sleep(1.5)
        for _ in range(2):
            pg.click(".tour-tip button.primary"); time.sleep(1.5)
        shot(pg, "13b_production_tour", full=False, wait=0.3)
        pg.goto(f"{B}/admin/orders"); shot(pg, "14_orders_open_and_history")
        pg.goto(f"{B}/admin/orders?material=PA12&month=2026-10"); shot(pg, "14b_orders_history_filtered_export")
        pg.goto(f"{B}/admin/plan")
        form = pg.locator("form.planform").first
        form.locator("button[data-sel=all]").click(); time.sleep(0.4)
        shot(pg, "15_plan_print_netfabb")
        # knapsack: pull two PA12 orders, knapsack packs them, the result with its verdict, take it over
        pg.goto(f"{B}/admin/knapsack")
        if until(lambda: (pg.reload(), "runs at" in pg.inner_text("#ks-status"))[1], 180):
            kurl = pg.locator("#ks-status .mono").first.inner_text().strip()
            form = pg.locator("#ks-PA12 form.planform")
            for i in range(min(2, form.locator("tbody.og").count())):
                form.locator("tbody.og").nth(i).locator("[data-order-tick]").check()
            form.locator("input[name=replace]").check(); time.sleep(0.4)
            pg.locator("#pull").scroll_into_view_if_needed()
            pg.evaluate("window.scrollTo(0, document.getElementById('ks-status').getBoundingClientRect().top + scrollY - 70)")
            shot(pg, "16_knapsack_pull_orders", full=False)
            form.locator("button[value=pull]").click()
            pg.wait_for_url(re.compile(r"/admin/knapsack\?pull="))
            until(lambda: "in knapsack:" in pg.inner_text("#ks-PA12"), 300)
            parts = ks(kurl, "/api/parts")
            job = ks(kurl, "/api/pack", dict(settings=dict(material="PA12", run_time="quick"), name="next_build",
                                             parts=[dict(uid=x["uid"], qty=x["qty"]) for x in parts]))["id"]
            until(lambda: ks(kurl, f"/api/job/{job}")["status"] != "running", 900)
            until(lambda: pg.locator(f'#result-panel[data-job="{job}"]').count() == 1, 60)
            pg.click("#ks-reload"); time.sleep(10)                 # knapsack's page with its new result
            frame = pg.frame_locator("#ks-frame")
            frame.locator('button[data-step="result"]').click(); time.sleep(8)
            pg.locator("#ks-frame").scroll_into_view_if_needed(); time.sleep(1)
            pg.locator("#ks-frame").screenshot(path=str(out / "16b_knapsack_packed_in_the_portal.png")); print("shot 16b")
            pg.locator("#result-box").screenshot(path=str(out / "16c_knapsack_result_worth_it.png")); print("shot 16c")
            pg.locator("#result-panel input[name=overflow][value=next]").check()
            pg.locator("#result-panel button.go").click()
            pg.wait_for_url(re.compile(r"/admin/builds/\d+$"))
            until(lambda: (pg.reload(), "3MF for HP SmartStream" in pg.inner_text("main"))[1], 300)
            shot(pg, "16d_print_job_from_knapsack")
        else:
            problems.append("knapsack did not run next to the portal - no knapsack pictures")
        pg.goto(f"{B}/admin/builds"); shot(pg, "17_print_jobs")
        pg.goto(f"{B}{link(pg, '/admin/builds', 'PA12-2026-00003')}")
        pg.locator("table.parts input.ncopies").first.fill("2")
        shot(pg, "18_print_job_planned_did_not_fit")
        pg.goto(f"{B}{link(pg, '/admin/builds?status=done', 'PA12-2026-00001')}")
        shot(pg, "19_print_job_done_steps_qm")
        pg.goto(f"{B}{link(pg, '/admin/orders', 'P-2026-00004')}")
        shot(pg, "20_admin_order_steps_history")
        pg.locator("section.csettings-card").screenshot(path=str(out / "20b_customer_settings.png")); print("shot 20b")
        c.close()
        c, pg = ctx()
        login(pg, "admin@print.example.org", "demo-staff-2026!")
        for path, name, full in [("/admin/costcenters", "21_kostenstellen_registry", True),
                                 ("/admin/emails", "22_automatic_emails", False),
                                 ("/admin/settings", "23_settings", False),
                                 ("/admin/groups", "24_groups", True), ("/admin/popups", "25_popups", True),
                                 ("/admin/prices", "26_prices", False),
                                 ("/admin/materials", "27_materials_finishes", False),
                                 ("/admin/accounting", "28_accounting", True), ("/admin/users", "29_users", True),
                                 ("/admin/funnel", "29b_funnel", False)]:
            pg.goto(f"{B}{path}"); shot(pg, name, full=full)
        c.close()
        # a phone: the operator's overview and a customer's order page
        c, pg = ctx(390, 844)
        login(pg, "operator@print.example.org", "demo-staff-2026!")
        pg.goto(f"{B}/admin"); shot(pg, "30_phone_production", full=False)
        pg.goto(f"{B}/admin/knapsack"); shot(pg, "30b_phone_knapsack", full=False)
        c.close()
        c, pg = ctx(390, 844)                                               # v0.5: the first screen on a phone
        pg.goto(f"{B}/"); shot(pg, "30c_phone_home_guest", full=False)
        c.close()
        br.close()
        # a browser without WebGL: the part's picture instead of the 3D view, ordering works
        br2 = p.chromium.launch(executable_path=exe, args=["--disable-webgl", "--disable-3d-apis"])
        c, pg = ctx(browser=br2)
        login(pg, "eva@space.example.org", "demo-portal-2026")
        pg.goto(f"{B}/orders/new")
        pg.set_input_files("#file", [str(REPO / "test" / "rules" / "block_60.stl")])
        until(lambda: pg.locator("article.part .pv.still").count() >= 1, 120)
        time.sleep(1)
        shot(pg, "31_upload_without_webgl", full=False)
        pg.once("dialog", lambda d: d.accept())
        pg.click("#clear-all"); time.sleep(0.8)
        c.close()
        br2.close()
    problems = [x for x in problems if "WebGL" not in x and "cross-origin subframe" not in x]
    for pr in problems:
        print("PROBLEM", pr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
