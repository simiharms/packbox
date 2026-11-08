"""the layout at phone, tablet and desktop widths with the demo data: no control overlaps another (buttons, links,
fields, chips in the header, the backend bar and the page), no page scrolls sideways, the 3D views or their
pictures appear, and no page logs an error. Runs in Chromium under the real Content-Security-Policy.

    pytest portal/tests/e2e/test_layout.py
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
from test_browser_flow import CHROMIUM, pw  # noqa: E402

WIDTHS = (390, 768, 1024, 1280, 1440)
CUSTOMER = ["/", "/orders", "/orders/new", "/design-check", "/reports", "/workflow", "/tutorial", "/account"]   # v0.6: no /workload
STAFF = ["/admin", "/admin/orders", "/admin/orders?step=planned", "/admin/plan", "/admin/knapsack", "/admin/builds",
         "/admin/settings", "/admin/users", "/admin/costcenters", "/admin/emails", "/workload", "/admin/requests"]
# knapsack's own page in the knapsack page's frame focuses its heading; Chrome refuses that in a frame of another
# origin and says so in the console - knapsack's page, not the portal's
FRAME_NOTE = "cross-origin subframe"

# every visible control and its box; pairs that overlap by more than a few px and are not nested are reported
OVERLAPS = """() => {
  const sel = 'header a, header button, header .countdown, .staffbar a, main a.btn, main button, main input, main select,'
    + ' main textarea, main .chip, main .pstep, main .bcard, main .jobcard, main h1, main h2, .tour-tip button';
  const modal = document.querySelector('dialog[open]');      // an open panel covers the page: check the panel alone
  const els = [...document.querySelectorAll(sel)].filter((e) => {
    if (e.closest('.sub, [hidden], details:not([open]) > :not(summary)')) return false;
    if (modal && !modal.contains(e)) return false;
    const r = e.getBoundingClientRect(), cs = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none' && e.offsetParent !== null;
  });
  const clipped = (e, r) => {                       // inside a container that scrolls sideways and hides it
    for (let p = e.parentElement; p && p !== document.body; p = p.parentElement) {
      const cs = getComputedStyle(p);
      if (/(auto|scroll|hidden)/.test(cs.overflowX)) {
        const pr = p.getBoundingClientRect();
        if (r.right <= pr.left + 1 || r.left >= pr.right - 1) return true;
      }
    }
    return false;
  };
  const boxes = els.map((e) => ({ e, r: e.getBoundingClientRect() })).filter((b) => !clipped(b.e, b.r));
  const out = [];
  for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) {
    const a = boxes[i], b = boxes[j];
    if (a.e.contains(b.e) || b.e.contains(a.e)) continue;
    const w = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left);
    const h = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
    if (w > 3 && h > 3) {
      const name = (e) => e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (e.className && typeof e.className === 'string' ? '.' + e.className.trim().split(/\\s+/).join('.') : '') + ' "' + (e.textContent || e.value || '').trim().slice(0, 24) + '"';
      out.push(name(a.e) + ' x ' + name(b.e) + ` (${Math.round(w)}x${Math.round(h)})`);
    }
  }
  return { overlaps: out.slice(0, 8), sideways: document.documentElement.scrollWidth > innerWidth + 1,
           width: document.documentElement.scrollWidth };
}"""


def check_pages(br, base, email, password, paths, problems):
    for w in WIDTHS:
        ctx = br.new_context(viewport={"width": w, "height": 900})
        page = ctx.new_page()
        errs = []
        page.on("pageerror", lambda e: errs.append(str(e)[:160]))
        page.on("console", lambda m: m.type == "error" and errs.append(m.text[:160]))
        page.goto(f"{base}/login?pw=1")
        page.fill("#email", email)
        page.fill("#password", password)
        page.click("main button.primary")
        page.wait_for_load_state("networkidle")
        while page.locator("#popup-ok").count() and page.locator("#popup-ok").is_visible():
            page.click("#popup-ok")
            page.wait_for_timeout(500)
        for path in paths:
            page.goto(base + path)
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(500)
            if page.locator("#first-tut-no").count():
                page.click("#first-tut-no")
                page.wait_for_timeout(300)
            if path == "/tutorial":                       # the coach marks: the tip must not cover the menu
                page.wait_for_selector(".tour-tip")
            r = page.evaluate(OVERLAPS)
            for o in r["overlaps"]:
                problems.append(f"{email} {w}px {path}: overlap {o}")
            if r["sideways"]:
                problems.append(f"{email} {w}px {path}: the page scrolls sideways ({r['width']}px)")
            if page.locator(".pv").count() and not page.locator(".pv.ready, .pv.still").count():
                page.wait_for_timeout(2500)
                if not page.locator(".pv.ready, .pv.still").count():
                    problems.append(f"{email} {w}px {path}: no part view")
        for e in errs:
            if FRAME_NOTE not in e:
                problems.append(f"{email} {w}px: console {e}")
        ctx.close()


def test_no_overlaps_no_sideways_scroll(demo):
    base, oid, bid = demo["base"], demo["ben_order"], demo["planned_job"]
    problems = []
    with pw.sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM if Path(CHROMIUM).exists() else None,
                               args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        check_pages(br, base, "ben@pdl.example.org", "demo-portal-2026", CUSTOMER + [f"/orders/{oid}"], problems)
        check_pages(br, base, "admin@print.example.org", "demo-staff-2026!",
                    STAFF + [f"/admin/orders/{oid}", f"/admin/builds/{bid}"], problems)
        br.close()
    assert not problems, "\n".join(problems[:60])
