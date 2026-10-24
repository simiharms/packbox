"""v0.5 in the browser: a guest drops a part on the home page, sees the price on New order and orders with TWINT - the
code from the email confirms the ETH address, the account is made and the guest is logged in on the order page (to
pay). At desktop and phone width. On the way: the orientation folded away, one tip on the card, the Kostenstelle
offered after a login only, the quote as an email.

    pytest portal/tests/e2e/test_v05_browser.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from conftest import PARTS  # noqa: E402
from test_browser_flow import CHROMIUM, pw, server, wait_mail  # noqa: E402,F401
from test_v03_browser import GL, until  # noqa: E402


@pytest.mark.parametrize("width", [1280, 390])
def test_guest_orders_from_the_home_page(server, width):  # noqa: F811
    portal, base = server
    errs = []
    with pw.sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM if Path(CHROMIUM).exists() else None, args=GL)
        page = br.new_context(viewport={"width": width, "height": 900}).new_page()
        page.set_default_timeout(60_000)
        page.on("pageerror", lambda e: errs.append(str(e)[:200]))
        page.on("console", lambda m: m.type == "error" and errs.append(m.text[:200]))
        page.goto(f"{base}/")
        assert page.locator("#home-drop").is_visible() and "no account needed" in page.inner_text("#home-drop")
        page.set_input_files("#home-file", str(PARTS / "rules" / "bracket_holes.stl"))
        page.wait_for_url("**/orders/new")
        assert "No account needed" in page.inner_text("#guest-note")
        until(lambda: page.locator("article.part").count() == 1, 240)
        until(lambda: "CHF" in page.inner_text("#sum-total"), 90)
        card = page.locator("article.part")
        assert card.locator("details.orient-fold").get_attribute("open") is None      # optional: folded away
        assert "PA12 - stiff and strong" in card.locator("select").first.inner_text()
        assert "Tip:" in card.inner_text() or "No issue expected" in card.inner_text()
        assert page.get_attribute("#mail-quote", "href").startswith("mailto:?subject=3D%20print%20quote")
        assert page.locator("input[value=kostenstelle]").is_disabled()                # a Kostenstelle: log in
        assert page.locator("#place").is_disabled()                                    # the code first
        page.fill("#g-name", "Gina Gast")
        page.fill("#g-email", "gina.gast@ethz.ch")
        page.click("#g-send")
        page.wait_for_selector("#g-code-row:not([hidden])")
        assert "g…t@ethz.ch" in page.inner_text("#g-sent")
        m = wait_mail(portal, lambda m: m["to"] == "gina.gast@ethz.ch" and "order code" in m["subject"])
        page.fill("#g-code", re.search(r"\b\d{3} \d{3}\b", m["body"]).group(0))
        until(lambda: not page.locator("#place").is_disabled(), 30)
        page.click("#place")
        page.wait_for_url(re.compile(r".*/orders/\d+\?pay=1"))
        assert page.locator("#pay-twint").count() == 1                                 # logged in: pay now
        assert page.locator("header form[action='/logout']").count() == 1
        br.close()
    assert not errs, errs
