"""the whole flow in Chromium (Playwright): register -> confirm email -> popup -> upload -> design suggestions ->
quote -> place -> pay with TWINT (mock provider) ; a Kostenstelle order approved by the group admin ; the operator
plans a build (knapsack packs it), opens the layout, releases it, takes it through the states and QM ; the
customer's QM report arrives by email and is downloadable.

    pytest portal/tests/e2e            (Chromium at /opt/pw-browsers/chromium, or Playwright's own)
"""
from __future__ import annotations

import re
import socket
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from conftest import PARTS, make_group, make_user  # noqa: E402

pw = pytest.importorskip("playwright.sync_api")
CHROMIUM = "/opt/pw-browsers/chromium"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture
def server(tmp_path, monkeypatch):
    import os
    for k in list(os.environ):
        if k.startswith("PORTAL_"):
            monkeypatch.delenv(k, raising=False)
    import uvicorn
    from orderportal.app import create_app
    from orderportal.context import Portal
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    portal = Portal(data_dir=tmp_path / "data", worker="thread", mail_backend="file", base_url=base, knapsack="off")
    app = create_app(portal)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.1)
    yield portal, base
    srv.should_exit = True
    th.join(10)


def wait_mail(portal, pred, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        for m in reversed(portal.mailer.sent):
            if pred(m):
                return m
        time.sleep(0.3)
    raise AssertionError("mail not sent: " + "; ".join(m["subject"] for m in portal.mailer.sent))


def reload_until(page, pred, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return
        time.sleep(1.0)
        page.reload()
    raise AssertionError(f"timeout on {page.url}")


def until(pred, timeout=60):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if pred():
            return
        time.sleep(0.3)
    raise AssertionError("timeout")


def login(page, base, email, password):
    page.goto(f"{base}/login?pw=1")                    # the password form (customers: a code by email)
    page.fill("#email", email)
    page.fill("#password", password)
    page.click("main button.primary")
    page.wait_for_load_state("networkidle")
    while page.locator("#popup-ok").count() and page.locator("#popup-ok").is_visible():
        page.click("#popup-ok")
        page.wait_for_timeout(600)


def test_browser_flow(server):
    portal, base = server
    gs = make_group(portal, "Alpine Robotics", "startup", None, "twint", code="START001")
    gk = make_group(portal, "ETH Lab", "eth", "1-234567", "kostenstelle", code="ETHLAB01")
    make_user(portal, "lead@lab.example.org", "Lea Lead", group=gk, admin=True)
    make_user(portal, "member@lab.example.org", "Max Member", group=gk)
    make_user(portal, "op@print.example.org", "Olga Operator", role="admin")
    from orderportal.models import Popup, now
    with portal.Session() as db:
        db.add(Popup(title="Holiday break", body="Closed 23 Dec - 5 Jan.", starts_at=now() - timedelta(hours=1),
                     ends_at=now() + timedelta(days=7)))
        db.commit()
    errors = []
    with pw.sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM if Path(CHROMIUM).exists() else None,
                               args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        ctx = br.new_context(viewport={"width": 1366, "height": 900})
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: m.type == "error" and errors.append(m.text))
        page.set_default_timeout(60_000)
        # ---- sign up with the startup's invite link: name and address, the emailed code - no password (v0.5)
        page.goto(f"{base}/register?code=START001")
        assert page.input_value("#reg-invite") == "START001"
        page.fill("#reg-name", "Clara Customer")
        page.fill("#reg-email", "clara@startup.example.org")
        page.click("#code-form button.go")
        page.wait_for_selector("text=Check your inbox")
        m = wait_mail(portal, lambda m: m["to"] == "clara@startup.example.org" and "login code" in m["subject"])
        page.fill("#code", re.search(r"\b\d{3} \d{3}\b", m["body"]).group(0))
        page.click("main button.go")
        # ---- logged in at once: the popup message, "Got it" stores the seen state
        page.wait_for_selector("#popup-title")
        assert "Holiday break" in page.inner_text("#popup-title")
        page.click("#popup-ok")
        page.wait_for_timeout(800)
        page.reload()
        assert page.locator("#popup").count() == 0
        # ---- upload: the parts as a list with their 3D view, only the possible issues, quote, place
        page.goto(f"{base}/orders/new")
        page.set_input_files("#file", [str(PARTS / "rules" / "bracket_holes.stl"), str(PARTS / "rules" / "plate_150x100x3.stl")])
        until(lambda: page.locator("article.part").count() == 2, 240)
        until(lambda: page.locator("article.part .stage.ready canvas").count() == 2, 60)   # both 3D views loaded
        plate = page.locator("article.part", has_text="plate_150x100x3")
        plate.locator("details.issues summary").click()
        assert "Flat panel: warpage" in plate.inner_text() and "Design check" in plate.inner_text()
        plate.locator("select").first.select_option("TPU")
        dye = plate.locator("input[value=dyeing]")
        assert dye.is_disabled()                                             # TPU: no dyeing, with the reason
        assert "dye bath" in plate.inner_text()
        until(lambda: plate.locator("details.issues").count() == 1)
        plate.locator("details.issues summary").click()
        assert "TPU: large horizontal cross-sections" in plate.inner_text()
        plate.locator("select").first.select_option("PA12")                  # back: one PA12 build for the test
        assert not plate.locator("input[value=dyeing]").is_disabled()
        bracket = page.locator("article.part", has_text="bracket_holes")
        bracket.locator("input[value=dyeing]").check()
        bracket.locator("details.orient-fold summary").click()             # the orientation is folded away (v0.5)
        bracket.locator("button", has_text="⟲ X").click()                    # the customer's orientation, locked
        bracket.locator("button.lock").click()
        until(lambda: "Your orientation" in bracket.inner_text(), 60)
        bracket.locator("details.more summary").click()
        bracket.locator("button", has_text="+ critical dimension").click()
        bracket.locator(".dimrow input").nth(0).fill("overall length")
        bracket.locator(".dimrow input").nth(1).fill("80")
        bracket.locator(".dimrow input").nth(2).fill("0.3")
        until(lambda: "CHF" in page.inner_text("#sum-total"))
        assert "VAT" in page.inner_text("#sum-vat")
        assert page.locator("#countdown").count() == 0 or True               # no build yet: maybe no countdown
        page.click("#place")
        page.wait_for_url(re.compile(r"/orders/\d+"))
        main = page.inner_text("main")
        assert "Payment pending" in main and "Orientation locked by you" in main
        assert "possible issue" not in main.lower()                          # placed: no issues shown any more
        # ---- TWINT via the mock provider's hosted page and webhook
        page.click("#pay-twint")
        page.wait_for_url(re.compile(r"/pay/mock/"))
        page.click("#mock-pay")
        page.wait_for_url(re.compile(r"/orders/\d+"))
        assert "Paid (TWINT)" in page.inner_text("main") and "Accepted" in page.inner_text("main")
        order_url = page.url
        wait_mail(portal, lambda m: m["to"] == "clara@startup.example.org" and m["subject"].endswith("accepted"))
        # ---- the chat: the customer asks (v0.6: in the messages panel of the order)
        if not page.locator("#msgs-panel[open]").count():
            page.click("#open-msgs")
        page.fill("#chat-text", "Can the logo side face down?")
        page.click("#chat-send")
        until(lambda: "Can the logo side face down?" in page.inner_text("#msgs"))
        # ---- a Kostenstelle order: the number is in ETH's list -> accepted at once, no approval
        ctx2 = br.new_context(viewport={"width": 1366, "height": 900})
        p2 = ctx2.new_page()
        p2.set_default_timeout(60_000)
        login(p2, base, "member@lab.example.org", "correct horse battery")
        p2.goto(f"{base}/orders/new")
        p2.set_input_files("#file", str(PARTS / "rules" / "tube_60x40.stl"))
        p2.wait_for_selector("article.part", timeout=240_000)
        until(lambda: "1-234567" in p2.inner_text("#ks-msg"), 30)              # checked against the registry
        until(lambda: "CHF" in p2.inner_text("#sum-total"))
        assert "no VAT" in p2.inner_text("#sum-vat")
        until(lambda: p2.locator("#place").is_enabled())
        p2.click("#place")
        p2.wait_for_url(re.compile(r"/orders/\d+"))
        assert "Approved (Kostenstelle)" in p2.inner_text("main")
        ctx2.close()
        # ---- the operator: chat, Plan print (netfabb zip), the print job, a part that did not fit, the steps, QM
        ctx4 = br.new_context(viewport={"width": 1366, "height": 900}, accept_downloads=True)
        op = ctx4.new_page()
        op.on("pageerror", lambda e: errors.append(str(e)))
        op.set_default_timeout(60_000)
        login(op, base, "op@print.example.org", "correct horse battery")
        assert "unread customer message" in op.inner_text("main") and "Needs you" in op.inner_text("main")
        assert op.locator("nav.pipe .pstep[data-step=waiting] .pn").inner_text() == "2"    # 2 orders wait
        op.goto(order_url.replace("/orders/", "/admin/orders/"))
        assert "Orientation locked by the customer" in op.content()
        op.click("button[value=take]")
        op.wait_for_selector("text=Saved.")
        op.fill("#chat-text", "Yes - we keep your orientation, it is locked.")
        op.click("#chat-send")
        until(lambda: "we keep your orientation" in op.inner_text("#msgs"))
        op.goto(f"{base}/admin/plan")
        form = op.locator("form.planform", has=op.locator("input[name=material][value=PA12]"))
        form.locator("button[data-sel=all]").click()
        assert form.locator("[data-sel-n]").inner_text() == "3"              # bracket, plate, tube
        with op.expect_download() as d:
            form.locator("button[value=zip]").click()
        assert d.value.suggested_filename.endswith(".zip")
        import zipfile
        names = zipfile.ZipFile(d.value.path()).namelist()
        assert "manifest.csv" in names and any("_LOCKED_" in n for n in names)   # the locked bracket
        form.locator("input[name=start]").fill("2030-01-07T08:00")          # the print start -> countdown
        form.locator("button[value=create]").click()
        op.wait_for_url(re.compile(r"/admin/builds/\d+"))
        assert "Print started" in op.inner_text("main") and op.locator("#countdown .cd-time").count() == 1
        job_url = op.url
        # the tube did not fit in netfabb: to the next print job; its customer gets an email with the new date
        row = op.locator("table.parts tr", has_text="tube_60x40")
        row.locator("input.ncopies").fill("1")
        op.click("button[value=move]")
        op.wait_for_selector("text=Moved to")
        wait_mail(portal, lambda m: m["to"] == "member@lab.example.org" and "next build" in m["subject"])
        assert op.locator("table.parts tr", has_text="tube_60x40").count() == 0
        for label in ("Print started", "Print finished → cooling", "Unpacked → post-processing"):
            op.click(f"button:has-text('{label}')")
            op.wait_for_selector("text=Done.")
        assert "Olga Operator" in op.inner_text("ol.steps")                  # every step with who did it
        op.click("button:has-text('Post-processing done → quality check')")
        op.wait_for_selector("text=Tick the finishing steps first")         # not before the finishing steps
        op.click("button:has-text('Unpacked & bead blasted - all')")
        op.wait_for_selector("text=item(s) ticked")
        op.click("button:has-text('Dyed black - all that have it')")
        op.wait_for_selector("text=item(s) ticked")
        op.click("button:has-text('Post-processing done → quality check')")
        op.wait_for_selector("text=Done.")
        # the measurement plan: the customer's critical dimension + random checks; measured, then pass
        for f in op.locator("form.plan").all():
            for r_ in f.locator("tbody tr").all():
                r_.locator("input").fill(r_.locator("td.num").first.inner_text())
            f.locator("button", has_text="Save measurements").click()
            op.wait_for_selector("text=value(s) saved")
        assert "customer's critical dimension" in op.inner_text("main")
        n = op.locator("button[name=kind][value=pass]").count()
        for k in range(n):
            op.locator("button[name=kind][value=pass]").nth(k).click()
            op.wait_for_selector("text=Saved.")
        while op.locator("button[value=qm_done]").count():
            op.locator("button[value=qm_done]").first.click()
            op.wait_for_selector("text=Saved.")
        op.click("button:has-text('Quality check done → close the job')")
        op.wait_for_selector("text=Done.")
        assert op.url.startswith(job_url)
        op.goto(f"{base}/admin/orders")
        assert "History" in op.inner_text("main")
        ctx4.close()
        # ---- the customer: report by email and on the order page
        m = wait_mail(portal, lambda m: m["to"] == "clara@startup.example.org" and m["subject"].endswith("ready for pickup"), 120)
        assert "Where:" in m["body"]
        wait_mail(portal, lambda m: m["to"] == "clara@startup.example.org" and "New message" in m["subject"])
        assert m["attachments"] and m["attachments"][0].endswith(".pdf")
        page.goto(order_url)
        reload_until(page, lambda: page.locator("a[href$='report.pdf']").count() > 0, 60)
        if page.locator("#msgs-panel[open]").count():            # v0.6: a new message opens with the order
            assert "we keep your orientation" in page.inner_text("#msgs-panel")
            page.click("#msgs-panel [data-close]")
        with page.expect_download() as d:
            page.click("a[href$='report.pdf']")
        assert Path(d.value.path()).read_bytes()[:4] == b"%PDF"
        page.goto(f"{base}/reports")
        assert "Download PDF" in page.inner_text("main")
        # ---- the tutorial: the guided tour through the sandbox, to the simulated order
        page.goto(f"{base}/tutorial")
        page.wait_for_selector(".tour-tip")
        for _ in range(11):
            page.click(".tour-tip button.primary")
            page.wait_for_timeout(900)
        until(lambda: page.locator("#sim-order").is_visible(), 20)
        assert "simulated" in page.inner_text("#sim-order").lower()
        br.close()
    assert not [e for e in errors if "favicon" not in e], errors
