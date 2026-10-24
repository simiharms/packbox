"""v0.4 in the browser: the backend's tours lead from Production through Orders, Plan print and knapsack to the print
jobs (every coach mark on screen, its button clickable, something highlighted) at desktop and phone widths; the
knapsack page with knapsack 5's own page in its frame: tick an order, pull it into knapsack, knapsack packs, the
result with its verdict appears by itself (an order due within 2 days: print now), take it over -> the print job
with knapsack's layout.

    pytest portal/tests/e2e/test_v04_browser.py
"""
from __future__ import annotations

import json
import re
import sys
import time
import urllib.request
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_browser_flow import CHROMIUM, pw  # noqa: E402
from test_v03_browser import GL, until  # noqa: E402

FRAME_NOTE = "cross-origin subframe"          # knapsack's page focuses its heading inside the frame (Chrome refuses)
TIP = """() => {
  const tip = document.querySelector('.tour-tip'); if (!tip || tip.hidden) return {closed: true};
  const ring = document.querySelector('.tour-ring').getBoundingClientRect(), t = tip.getBoundingClientRect();
  const btn = tip.querySelector('button.primary'), br = btn.getBoundingClientRect();
  const top = document.elementFromPoint(br.x + br.width / 2, br.y + br.height / 2);
  return {title: tip.querySelector('h3').textContent, kicker: tip.querySelector('.kicker').textContent,
          ring: [ring.width, ring.height], tip: [t.x, t.y, t.width, t.height], btn: btn.textContent,
          btnOk: btn === top || btn.contains(top), vw: innerWidth, vh: innerHeight};
}"""


def operator(p, base, width=1280, gl=True):
    br = p.chromium.launch(executable_path=CHROMIUM if Path(CHROMIUM).exists() else None,
                           args=GL if gl else ["--disable-webgl", "--disable-3d-apis"])
    page = br.new_context(viewport={"width": width, "height": 880}).new_page()
    page.set_default_timeout(60_000)
    errs = []
    page.on("pageerror", lambda e: errs.append(str(e)[:200]))
    page.on("console", lambda m: m.type == "error" and FRAME_NOTE not in m.text and errs.append(m.text[:200]))
    page.goto(f"{base}/login?pw=1")
    page.fill("#email", "olga@print.example.org")
    page.fill("#password", "demo-staff-2026!")
    page.click("main button.primary")
    page.wait_for_load_state("networkidle")
    while page.locator("#popup-ok").count() and page.locator("#popup-ok").is_visible():
        page.click("#popup-ok")
        page.wait_for_timeout(400)
    return br, page, errs


@pytest.mark.parametrize("width", [1280, 390])
def test_backend_tours(demo, width):
    base = demo["base"]
    problems, pages, n = [], [], 0
    with pw.sync_playwright() as p:
        br, page, errs = operator(p, base, width)
        page.goto(f"{base}/admin?tour=1")
        page.wait_for_load_state("networkidle")
        for _ in range(40):
            page.wait_for_timeout(900)
            info = page.evaluate(TIP)
            if info.get("closed"):
                break
            n += 1
            x, y, w, h = info["tip"]
            where = f"{page.url.replace(base, '')} {info['title']}"
            if x < 0 or y < 0 or x + w > info["vw"] + 1 or y + h > info["vh"] + 1:
                problems.append(f"{where}: the tip is off screen {info['tip']}")
            if not info["btnOk"]:
                problems.append(f"{where}: its button is covered")
            if min(info["ring"]) < 4:
                problems.append(f"{where}: nothing highlighted")
            if info["btn"].startswith("Next:"):
                with page.expect_navigation():
                    page.locator(".tour-tip button.primary").click()
                page.wait_for_load_state("networkidle")
                pages.append(page.url.replace(base, ""))
                continue
            page.locator(".tour-tip button.primary").click()
        br.close()
    assert pages == ["/admin/orders?tour=1", "/admin/plan?tour=1", "/admin/knapsack?tour=1", "/admin/builds?tour=1"]
    assert n >= 15 and not problems and not errs, problems + errs


def ks(url, path, data=None):
    req = urllib.request.Request(url + path, data=None if data is None else json.dumps(data).encode(),
                                 headers={"X-Knapsack": "1", "Content-Type": "application/json"},
                                 method="GET" if data is None else "POST")
    from orderportal import launch
    with launch.LOCAL.open(req, timeout=60) as r:
        return json.loads(r.read())


def test_knapsack_page(demo):
    base, url = demo["base"], demo["knapsack"]
    with pw.sync_playwright() as p:
        br, page, errs = operator(p, base)
        page.goto(f"{base}/admin/knapsack")
        page.wait_for_load_state("networkidle")
        assert "knapsack 5.0" in page.inner_text("#ks-status")
        # knapsack's own page in the frame
        frame = page.frame_locator("#ks-frame")
        assert until(lambda: "Drop STEP" in frame.locator("body").inner_text(), 60)
        # tick the first waiting PA12 order with its line: all its parts are ticked, the meter follows
        form = page.locator("#ks-PA12 form.planform")
        group = form.locator("tbody.og").first
        group.locator("[data-order-tick]").check()
        boxes = group.locator("input[name=sel]")
        assert boxes.count() >= 1 and all(boxes.nth(i).is_checked() for i in range(boxes.count()))
        assert int(form.locator("[data-sel-n]").inner_text()) > 0 and "0 %" != form.locator("[data-sel-fill] .pct").inner_text()
        form.locator("input[name=replace]").check()
        form.locator("button[value=pull]").click()
        page.wait_for_url(re.compile(r"/admin/knapsack\?pull="))
        # the page follows the pull and shows the parts in knapsack
        assert until(lambda: "in knapsack:" in page.inner_text("#ks-PA12"), 180), page.inner_text("main")[:800]
        parts = ks(url, "/api/parts")
        assert parts and all(re.match(r"P\d+-\d+_", x["name"]) for x in parts)
        # the operator packs in knapsack (Quick); the result appears on the page by itself
        job = ks(url, "/api/pack", dict(settings=dict(material="PA12", run_time="quick"), name="e2e",
                                        parts=[dict(uid=x["uid"], qty=x["qty"]) for x in parts]))["id"]
        assert until(lambda: ks(url, f"/api/job/{job}")["status"] != "running", 600)
        assert until(lambda: page.locator(f'#result-panel[data-job="{job}"]').count() == 1, 30)
        verdict = page.inner_text("#result-panel .worth")
        # the first order of the list is the demo's order due tomorrow: flagged, so the build is worth printing now
        assert "Print now - for the due dates" in verdict and "P-2026-00008" in verdict, verdict
        assert "half the build height at 5 % packing density" in verdict
        page.locator("#result-panel button.go").click()
        page.wait_for_url(re.compile(r"/admin/builds/\d+$"))
        assert "knapsack's layout" in page.inner_text("main")
        assert until(lambda: (page.reload(), "3MF for HP SmartStream" in page.inner_text("main"))[1], 120)
        br.close()
    assert not errs, errs
