"""v0.3's fixes in the browser, with and without WebGL, at desktop and phone widths: uploading (the cards, their 3D
view or picture, quote, Kostenstelle, the order placed; Design check -> Order these parts; Remove all) and the
tutorial (all 13 coach marks point at a visible element, the tip and its button stay on screen and clickable,
nothing covers the page, the simulated order appears).

    pytest portal/tests/e2e/test_v03_browser.py
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from test_browser_flow import CHROMIUM, PARTS, pw  # noqa: E402

GL = ["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"]
NO_GL = ["--disable-webgl", "--disable-3d-apis"]


def until(pred, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.4)
    return False


def browser(p, gl):
    return p.chromium.launch(executable_path=CHROMIUM if Path(CHROMIUM).exists() else None, args=GL if gl else NO_GL)


def login(page, base, email, password="demo-portal-2026"):
    page.goto(f"{base}/login?pw=1")
    page.fill("#email", email)
    page.fill("#password", password)
    page.click("main button.primary")
    page.wait_for_load_state("networkidle")
    while page.locator("#popup-ok").count() and page.locator("#popup-ok").is_visible():
        page.click("#popup-ok")
        page.wait_for_timeout(500)


TIP = """() => {
  const tip = document.querySelector('.tour-tip'); if (!tip || tip.hidden) return {closed: true};
  const ring = document.querySelector('.tour-ring').getBoundingClientRect(), t = tip.getBoundingClientRect();
  const btn = tip.querySelector('button.primary'), br = btn.getBoundingClientRect();
  const top = document.elementFromPoint(br.x + br.width / 2, br.y + br.height / 2);
  const cx = Math.min(Math.max(ring.x + ring.width / 2, 1), innerWidth - 1), cy = Math.min(Math.max(ring.y + ring.height / 2, 1), innerHeight - 1);
  const under = document.elementFromPoint(cx, cy);
  return {title: tip.querySelector('h3').textContent, ring: [ring.width, ring.height], tip: [t.x, t.y, t.width, t.height],
          btnOk: btn === top || btn.contains(top), covered: !!(under && under.closest('.tour-back, .modal-back')),
          vw: innerWidth, vh: innerHeight};
}"""


@pytest.mark.parametrize("gl,width", [(True, 1280), (True, 390), (False, 1280), (False, 390)])
def test_tutorial(demo, gl, width):
    base = demo["base"]
    problems, errs = [], []
    with pw.sync_playwright() as p:
        br = browser(p, gl)
        page = br.new_context(viewport={"width": width, "height": 860}).new_page()
        page.on("pageerror", lambda e: errs.append(str(e)[:200]))
        page.on("console", lambda m: m.type == "error" and errs.append(m.text[:200]))
        login(page, base, "ben@pdl.example.org")
        page.goto(f"{base}/tutorial")
        page.wait_for_load_state("networkidle")
        assert page.locator("#popup").count() == 0
        n = 0
        for _ in range(20):
            page.wait_for_timeout(1000)
            info = page.evaluate(TIP)
            if info.get("closed"):
                break
            n += 1
            x, y, w, h = info["tip"]
            if x < 0 or y < 0 or x + w > info["vw"] + 1 or y + h > info["vh"] + 1:
                problems.append(f"step {n} {info['title']}: the tip is off screen {info['tip']}")
            if not info["btnOk"]:
                problems.append(f"step {n} {info['title']}: its button is covered")
            if info["covered"]:
                problems.append(f"step {n} {info['title']}: the highlighted element is covered")
            if min(info["ring"]) < 4:
                problems.append(f"step {n} {info['title']}: nothing highlighted")
            if n == 3:
                if not until(lambda: page.locator("article.part").count() == 1, 20):
                    problems.append("the sample part did not load")
                if not until(lambda: page.locator(".pv.ready canvas" if gl else ".pv.still").count() == 1, 30):
                    problems.append("no 3D view" if gl else "no picture without WebGL")
            page.locator(".tour-tip button.primary").click()
        br.close()
    assert n == 13, f"{n} steps"
    assert not problems and not [e for e in errs if "WebGL" not in e], problems + errs


@pytest.mark.parametrize("gl,width", [(True, 1280), (False, 390)])
def test_upload_and_order(demo, gl, width):
    base = demo["base"]
    rules = PARTS / "rules"
    errs = []
    with pw.sync_playwright() as p:
        br = browser(p, gl)
        page = br.new_context(viewport={"width": width, "height": 900}).new_page()
        page.set_default_timeout(60_000)
        page.on("pageerror", lambda e: errs.append(str(e)[:200]))
        page.on("console", lambda m: m.type == "error" and errs.append(m.text[:200]))
        login(page, base, "anna@pdl.example.org")
        # Design check -> Order these parts
        page.goto(f"{base}/design-check")
        page.set_input_files("#file", str(rules / "plate_150x100x3.stl"))
        assert until(lambda: page.locator("article.part").count() == 1, 180)
        page.click("#to-order")
        page.wait_for_url("**/orders/new")
        assert until(lambda: page.locator("article.part").count() == 1, 60)
        # two more files: three cards with a view (3D, or the picture without WebGL)
        page.set_input_files("#file", [str(rules / "bracket_holes.stl"), str(rules / "tube_60x40.step")])
        assert until(lambda: page.locator("article.part").count() == 3, 240)
        view = "article.part .pv.ready canvas" if gl else "article.part .pv.still img"
        assert until(lambda: page.locator(view).count() == 3, 60), page.locator(".pv").count()
        card = page.locator("article.part", has_text="bracket_holes")
        card.locator("input[value=dyeing]").check()
        card.locator("input[type=number]").fill("3")
        assert until(lambda: "CHF" in page.inner_text("#sum-total"), 30)
        page.check("input[name=pm][value=kostenstelle]")
        page.fill("#ks", "1-234567")
        assert until(lambda: "✓" in page.inner_text("#ks-msg"), 20)
        assert until(lambda: page.locator("#place").is_enabled(), 20)
        page.click("#place")
        page.wait_for_url(re.compile(r"/orders/\d+$"))                    # the new order's page
        assert until(lambda: page.locator(".pv.ready").count() == 3, 60)
        assert "Accepted" in page.inner_text("main")
        # Remove all
        page.goto(f"{base}/orders/new")
        page.set_input_files("#file", str(rules / "rod_150.stl"))
        assert until(lambda: page.locator("article.part").count() == 1, 180)
        page.once("dialog", lambda d: d.accept())
        page.click("#clear-all")
        assert until(lambda: page.locator("article.part").count() == 0, 10)
        page.reload()
        page.wait_for_timeout(1500)
        assert page.locator("article.part").count() == 0
        br.close()
    assert not [e for e in errs if "WebGL" not in e], errs
