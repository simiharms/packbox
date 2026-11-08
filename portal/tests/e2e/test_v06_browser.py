"""v0.6 in the browser: a file dropped beside the drop zone is uploaded; a customer asks for a project group, the
operator accepts it with one click on Production, the customer orders for that project; a new message from the print
service opens with the order; the order list's thumbnails; the workload as build units (staff).

    pytest portal/tests/e2e/test_v06_browser.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from conftest import PARTS, make_group, make_user  # noqa: E402
from test_browser_flow import CHROMIUM, pw, server  # noqa: E402,F401
from test_v03_browser import GL, until  # noqa: E402

DROP = """async ([name, b64]) => {                       // a file dropped on the page's heading, beside the zone
  const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  const dt = new DataTransfer(); dt.items.add(new File([bytes], name));
  const h = document.querySelector('h1');
  for (const t of ['dragenter', 'dragover', 'drop']) h.dispatchEvent(new DragEvent(t, { bubbles: true, cancelable: true, dataTransfer: dt }));
}"""


def browser(p, width=1366):
    br = p.chromium.launch(executable_path=CHROMIUM if Path(CHROMIUM).exists() else None, args=GL)
    return br


def page_of(br, errs, width=1366):
    pg = br.new_context(viewport={"width": width, "height": 900}).new_page()
    pg.set_default_timeout(60_000)
    pg.on("pageerror", lambda e: errs.append(str(e)[:200]))
    pg.on("console", lambda m: m.type == "error" and errs.append(m.text[:200]))
    return pg


def login(pg, base, email, pw_="correct horse battery"):
    pg.goto(f"{base}/login?pw=1")
    pg.fill("#email", email)
    pg.fill("#password", pw_)
    pg.click("main button.primary")
    pg.wait_for_load_state("networkidle")


def test_project_request_drop_and_panel(server):  # noqa: F811
    import base64
    portal, base = server
    home = make_group(portal, "Startup", "startup", None, "twint", approval_required=False)
    make_group(portal, "Rover", "eth", "1-222222", "kostenstelle", approval_required=False)
    make_user(portal, "cara@ethz.ch", "Cara Cus", group=home)
    make_user(portal, "olga@print.example.org", "Olga Op", role="operator")
    errs = []
    with pw.sync_playwright() as p:
        br = browser(p)
        cu = page_of(br, errs)
        login(cu, base, "cara@ethz.ch")
        # ---- the request
        cu.goto(f"{base}/account")
        cu.click("#projects details summary")
        cu.fill("#gr-ks", "1-222222")
        cu.fill("#gr-note", "the rover project")
        cu.click("#group-request button.primary")
        cu.wait_for_selector("text=Request sent")
        assert "waiting for the print service" in cu.inner_text("#projects")
        # ---- the operator: one click on Production
        op = page_of(br, errs)
        login(op, base, "olga@print.example.org", "correct horse battery")
        op.goto(f"{base}/admin")
        req = op.locator("li.req").first
        assert "Cara Cus" in req.inner_text() and "in ETH's list" in req.inner_text() and "joins Rover" in req.inner_text()
        req.locator("button[value=accept]").click()
        op.wait_for_selector("text=accepted")
        assert op.locator("li.req").count() == 0
        # ---- the customer orders for Rover: the file dropped beside the zone goes up
        cu.goto(f"{base}/orders/new")
        data = base64.b64encode((PARTS / "rules" / "bracket_holes.stl").read_bytes()).decode()
        cu.evaluate(DROP, ["bracket_holes.stl", data])
        until(lambda: cu.locator("article.part").count() == 1, 240)
        until(lambda: "CHF" in cu.inner_text("#sum-total"), 90)
        cu.select_option("#project", label="Rover · 1-222222")
        assert cu.is_checked("input[name=pm][value=kostenstelle]") and cu.input_value("#ks") == "1-222222"
        until(lambda: "✓" in cu.inner_text("#ks-msg"), 30)
        until(lambda: not cu.locator("#place").is_disabled(), 30)
        cu.click("#place")
        cu.wait_for_url(re.compile(r"/orders/\d+"))
        assert "Rover" in cu.inner_text("main") and "1-222222" in cu.inner_text("main")
        order_url = cu.url
        # ---- the operator writes; the customer's order opens with the message
        op.goto(order_url.replace("/orders/", "/admin/orders/"))
        assert "The customer's settings" in op.inner_text("main")
        op.fill("#chat-text", "We print it on Monday.")
        op.click("#chat-send")
        until(lambda: "We print it on Monday." in op.inner_text("#msgs"))
        cu2 = page_of(br, errs)
        login(cu2, base, "cara@ethz.ch")
        cu2.goto(order_url)
        cu2.wait_for_selector("#msgs-panel[open]")
        until(lambda: "We print it on Monday." in cu2.inner_text("#msgs-panel"))
        cu2.click("#msgs-panel [data-close]")
        assert cu2.locator("#msgs-panel[open]").count() == 0
        assert cu2.locator("section.when").is_visible() and "Pick up at" in cu2.inner_text("section.when")
        # ---- the list with its thumbnail
        cu2.goto(f"{base}/orders")
        img = cu2.locator("li.orow img.thumb").first
        until(lambda: cu2.evaluate("(i) => i.complete && i.naturalWidth > 0", img.element_handle()), 30)
        # ---- the workload: build units, staff only
        op.goto(f"{base}/workload")
        assert op.locator("svg.unit").count() == 2
        cu2.goto(f"{base}/workload")
        assert "staff only" in cu2.inner_text("main").lower()
        br.close()
    assert not [e for e in errs if "403" not in e], errs
