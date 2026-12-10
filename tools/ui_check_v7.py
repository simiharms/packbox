#!/usr/bin/env python3
"""
knapsack 7 UI check (spec 7.4): drives the real app in Chromium with a build of invented names only and saves a
screenshot of every step. A developer tool, not part of the app (Playwright is not in requirements.txt).

    python tools/ui_check_v7.py --shots OUT_DIR                 # the whole flow, one packing job
    python tools/ui_check_v7.py --shots OUT_DIR --no-pack       # Parts, dialog, Build and Run only (no packing)
    python tools/ui_check_v7.py --shots OUT_DIR --dpr 2         # sharp screenshots for the docs

It starts its own app server (a free port, a temporary work folder and branding folder) and stops it at the end. The
browser part runs on Node's Playwright (require('playwright')): Playwright for Python is not a dependency of knapsack.
Packing runs a real job: on a shared machine run the whole check under the machine's lock for heavy jobs.

Checks (each prints PASS / FAIL; the exit code is 1 when one fails or the page logs an error):
  1 menu      one "Rule book" button, no Learning item; no "Review this run" card in the Result
  2 dialog    rings on when the dialog opens; only the X and Y rings (the gizmo and picker handles E, XYZE and Z are
              hidden) and a drag on the E ring's radius turns nothing; the X ring follows the pointer (0.6 rad along the
              ring turn the part 30° with snap 15°, in the orthographic view) and shows "X +30°" next to the
              pointer; the tilt readout leaves 0.0°; the release sends exactly one full rating and the counts update;
              tiltOf in the page against test/data/tilt_cases.json
  3 panel     rows red -> yellow -> green after the release; a rule with no faces at this tilt says so and takes no
              highlight; O-STAIR isolates its mask (one snap step back: 15°); a second click or Esc clears it; O-XSEC
              paints its faces and outlines them; an axis rule (O-LONG on a bar) draws its arrow and paints its faces;
              the keys work after a click on a Copies radio; at 1000 px the panel stacks below the view; O-HOLLOW
              shows the inner faces of a hollow part through the X-ray mode, which goes back off with the highlight;
              the banner of a part that fits the box only just
  4 parts     cards grouped by consumer, chips with the code, the card dots in the consumer colours, the material chip
              of a TPU file on a PA12 build, the near-miss chip of a name that cannot be read
  4b run      the pre-check rows (also the one of a part that fits only just), the text on the fixed settings names
              the chosen turn step, Execute asks before it packs a part that fits in no turn, the Build ID default
              build_YYYYMMDD_HHMM in local time
  5 result    colour mode Consumers; every copy in its own consumer's colour (through summary.parts, also for an
              unassigned pa12.stl next to pa12_hp-... files and a duplicate upload); the hover tip "B · Ben Beispiel ·
              pin_1"; the legend hover dims the others; the consumer zip downloads; stripes for consumer 9 (a
              9-consumer fixture, Parts step)
"""
from __future__ import annotations

import argparse, json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# invented names only (spec: Anna Muster, Ben Beispiel, Chloé Exemple, Jürgen Größe, orders 100001 and up)
MAIN = [  # (file name, kind, size mm)
    ("pa12_hp-Anna_Muster-100001_O1-bracket.stl", "box", (60, 30, 12)),
    ("pa12_hp-Ben_Beispiel-100002_O1-pin.stl", "cyl", (12, 40)),
    ("pa12_hp-Chloé_Exemple-100003_O2-clip.stl", "box", (40, 18, 8)),
    ("ultrasint_tpu01_basf-Jürgen_Größe-100004_O1-cube.stl", "box", (25, 25, 25)),
    ("pa12_hp-Dora_Probe-bracket.stl", "box", (35, 22, 10)),
    ("pa12.stl", "box", (20, 20, 6)),
    ("pa12_hp-Anna_Muster-100001_O3-rail.stl", "box", (500, 16, 12)),
]
DUPLICATE = "pa12_hp-Anna_Muster-100001_O1-bracket.stl"      # uploaded twice: pack renames the second <name>_2
NINE = ([f"pa12_hp-Anna_Muster-{100010 + k}_O1-tab.stl" for k in range(6)]
        + ["pa12_hp-Ben_Beispiel-100002_O2-tab.stl", "pa12_hp-Chloé_Exemple-100003_O3-tab.stl",
           "pa12_hp-Jürgen_Größe-100004_O2-tab.stl"])
# a box with an enclosed cavity (O-HOLLOW) and a post 0.2 mm lower than the room of the default box (a tight fit)
EXTRAS = ["pa12_hp-Ben_Beispiel-100002_O3-housing.stl", "pa12_hp-Chloé_Exemple-100003_O4-post.stl"]


def make_fixtures(folder: Path):
    import trimesh
    folder.mkdir(parents=True, exist_ok=True)
    for name, kind, size in MAIN:
        m = trimesh.creation.box(size) if kind == "box" else trimesh.creation.cylinder(radius=size[0], height=size[1], sections=48)
        m.export(folder / name)
    nine = folder / "nine"
    nine.mkdir(exist_ok=True)
    for k, name in enumerate(NINE):
        trimesh.creation.box((10 + k, 10, 6)).export(nine / name)
    extras = folder / "extras"
    extras.mkdir(exist_ok=True)
    cavity = trimesh.creation.box((28, 28, 18))
    cavity.invert()
    trimesh.util.concatenate([trimesh.creation.box((40, 40, 30)), cavity]).export(extras / EXTRAS[0])
    trimesh.creation.box((20, 20, 359.8)).export(extras / EXTRAS[1])
    return folder


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_server(tmp: Path, port: int, extra_path: str | None):
    env = dict(os.environ, KNAPSACK7_BRANDING=str(tmp / "branding"))
    if extra_path:
        env["PYTHONPATH"] = os.pathsep.join([extra_path] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    log = open(tmp / "server.log", "w")
    proc = subprocess.Popen([sys.executable, str(ROOT / "knapsack_app.py"), "--port", str(port), "--no-browser",
                             "--work", str(tmp / "work")], cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(120):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/config", timeout=2) as r:
                if json.loads(r.read()).get("v7"):
                    return proc
        except Exception:
            time.sleep(0.5)
        if proc.poll() is not None:
            break
    proc.terminate()
    raise SystemExit(f"ui_check_v7: the app did not start (see {tmp / 'server.log'})")


JS = r"""
const { chromium } = require('playwright');
const fs = require('fs'), path = require('path');
const C = JSON.parse(process.argv[2]);
const results = [], errors = [];
const check = (id, ok, note = '') => { results.push({ id, ok: !!ok, note }); console.log(`${ok ? 'PASS' : 'FAIL'} ${id}${note ? ' - ' + note : ''}`); };
const file = (p) => ({ name: path.basename(p), mimeType: 'model/stl', buffer: fs.readFileSync(p) });
const shot = async (page, name) => { await page.waitForTimeout(400); await page.screenshot({ path: path.join(C.shots, name) }); console.log(`shot ${name}`); };
const dbg = (page) => page.evaluate(async () => (await import('/web/popup.js')).debugState());
const dview = (page) => page.evaluate(async () => (await import('/web/app.js')).debugView());

async function waitDialogReady(page) {
  await page.waitForSelector('#part-dlg[open]', { timeout: 120000 });
  await page.waitForFunction(async () => { const s = (await import('/web/popup.js')).debugState(); return s.open && s.gizmo; }, null, { timeout: 60000 });
  await page.waitForTimeout(800);
}
async function rowsStatus(page) { return page.$$eval('#pd-rb .rb-row', (els) => els.map((e) => [e.dataset.id, e.querySelector('.rb-status').className])); }

(async () => {
  const browser = await chromium.launch();
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: C.dpr, acceptDownloads: true });
  const page = await ctx.newPage();
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
  page.on('pageerror', (e) => errors.push('pageerror: ' + e.message));
  const dialogs = [];
  page.on('dialog', async (d) => { dialogs.push(d.message()); await d.accept(); });
  await page.goto(C.base);
  await page.waitForSelector('#rules-btn');
  await page.waitForTimeout(800);
  // ---- 1 menu
  check('1 menu: one Rule book button', (await page.textContent('#rules-btn')).trim() === 'Rule book' && !(await page.$('#learn-btn')) && !(await page.$('#menu')));
  check('1 menu: no Learning dialog, no Review this run card', !(await page.$('#learn-dlg')) && !(await page.$('#edit-card')) && !(await page.$('#flag-btn')));
  await shot(page, 'ui_v7_0_start.png');
  // ---- uploads: the main fixture (and a duplicate of the bracket); the dialog opens for the first part
  const main = C.main.map((f) => path.join(C.fx, f));
  await page.setInputFiles('#file', [...main, path.join(C.fx, C.duplicate)].map(file));
  await waitDialogReady(page);
  // ---- 2 dialog
  let s = await dbg(page);
  check('2 dialog: rings visible on open', s.rings && !!s.gizmo, s.gizmo);
  const h = s.handles;
  check('2 dialog: only the X and Y rings', h.X === true && h.Y === true && h.Z === false && h.E === false && h.XYZE === false, JSON.stringify(h));
  const R0 = JSON.stringify(s.R);
  const [gx, gy, gr] = s.gizmo.split(',').map(Number);
  const vb = await page.$eval('#pd-viewer canvas', (c) => { const r = c.getBoundingClientRect(); return [r.left, r.top]; });
  const ex = vb[0] + gx, ey = vb[1] + gy - 1.25 * gr;        // a point of the E ring's radius, above the centre
  await page.mouse.move(ex, ey); await page.mouse.down(); await page.mouse.move(ex + 40, ey + 10, { steps: 6 }); await page.mouse.up();
  await page.waitForTimeout(500);
  s = await dbg(page);
  check('2 dialog: a drag on the E ring turns nothing', JSON.stringify(s.R) === R0);
  // drag the X ring in the iso view, from its point at 2.2 rad (towards the camera, 0.4 ring radii from the Y ring)
  await page.click('#pd-tools [data-view="iso"]'); await page.waitForTimeout(900);
  const full = [];
  page.on('request', (r) => { if (r.url().includes('/rulebook') && r.url().includes('full=1')) full.push(Date.now()); });
  const p0 = await page.evaluate(async () => (await import('/web/popup.js')).ringPoint('X', 2.2));
  await page.mouse.move(p0[0], p0[1]); await page.waitForTimeout(200); await page.mouse.down();
  let lbl = null, ptr = null;
  for (let k = 1; k <= 12; k++) {
    const q = await page.evaluate(async (t) => (await import('/web/popup.js')).ringPoint('X', t), 2.2 + 0.05 * k);
    await page.mouse.move(q[0], q[1], { steps: 2 }); ptr = q;
    if (k === 12) {
      lbl = await page.evaluate(() => { const e = document.getElementById('pd-ring-label'); const r = e.getBoundingClientRect(); return { t: e.textContent, hidden: e.classList.contains('hidden'), x: r.left, y: r.top }; });
    }
  }
  await shot(page, 'ui_v7_2a_ring_drag.png');
  const tRelease = Date.now();
  await page.mouse.up();
  check('2 dialog: ring label X +N° while dragging', lbl && !lbl.hidden && /^X [+−]\d+°$/.test(lbl.t), lbl && lbl.t);
  // 0.6 rad along the ring = 34.4°, snapped to 30°: the grabbed point of the ring stays under the pointer
  check('2 dialog: the ring follows the pointer (0.6 rad of arc turn 30°)', lbl && lbl.t === 'X +30°', lbl && lbl.t);
  check('2 dialog: the label is next to the pointer', lbl && Math.abs(lbl.x - ptr[0] - 14) < 40 && Math.abs(lbl.y - ptr[1] - 14) < 40, lbl && `${Math.round(lbl.x - ptr[0])}, ${Math.round(lbl.y - ptr[1])}`);
  await page.waitForTimeout(2000);
  const tilt1 = await page.textContent('#pd-tilt b');
  check('2 dialog: the tilt readout leaves 0.0°', !/ 0\.0°$/.test(tilt1), tilt1);
  check('2 dialog: one full rating after the release', full.filter((t) => t >= tRelease).length === 1, `${full.filter((t) => t >= tRelease).length} requests`);
  check('2 dialog: the panel counts are shown', /\d/.test(await page.textContent('#pd-rb-counts')), await page.textContent('#pd-rb-counts'));
  const cases = JSON.parse(fs.readFileSync(C.tilt_cases, 'utf8')).cases;
  const bad = await page.evaluate(async (cs) => {
    const { tiltOf } = await import('/web/rater.js'); const out = [];
    for (const c of cs) {
      const t = tiltOf(c.R);
      const ok = Math.abs(t.tilt_deg - c.tilt_deg) <= 0.01 && Math.abs(t.lean_deg - c.lean_deg) <= 0.01 && t.axis_up === c.axis_up
        && t.lean_to === c.lean_to && JSON.stringify(t.text) === JSON.stringify(c.text) && t.up_part.every((x, i) => Math.abs(x - c.up_part[i]) <= 1e-4);
      if (!ok) out.push(c.name);
    }
    return out;
  }, cases);
  check('2 dialog: tiltOf in the page against tilt_cases.json', bad.length === 0, `${cases.length - bad.length}/${cases.length}${bad.length ? ': ' + bad.join(', ') : ''}`);
  // ---- 3 panel
  const st = await rowsStatus(page), rank = (c) => (/st-bad/.test(c) ? 0 : /st-warn/.test(c) ? 1 : /st-ok/.test(c) ? 2 : 3);
  check('3 panel: rows red -> yellow -> green after the release', st.length > 0 && st.every((r, i) => i === 0 || rank(st[i - 1][1]) <= rank(r[1])), st.map((r) => `${r[0]}:${rank(r[1])}`).join(' '));
  await shot(page, 'ui_v7_2b_dialog_dark.png');
  const stair = '#pd-rb .rb-row[data-id="O-STAIR"]';
  if (await page.$(`${stair} .rb-main`)) {
    // the box at 30° has no face in the stepping band: the row says so and takes no highlight (it would grey the part)
    const g30 = await page.textContent(`${stair} .rb-glyph`);
    await page.click(`${stair} .rb-main`); await page.waitForTimeout(500);
    check('3 panel: a rule with no faces at this tilt takes no highlight', g30 === '[no faces]' && (await dbg(page)).highlight === null, g30);
    // one snap step back along the X ring (0.3 rad of arc = 15°): the wide faces now lie in the stepping band
    const ring = (t) => page.evaluate(async (a) => (await import('/web/popup.js')).ringPoint('X', a), t);
    const b0 = await ring(2.8);
    await page.mouse.move(b0[0], b0[1]); await page.waitForTimeout(200); await page.mouse.down();
    for (let k = 1; k <= 6; k++) { const q = await ring(2.8 - 0.05 * k); await page.mouse.move(q[0], q[1], { steps: 2 }); }
    await page.mouse.up(); await page.waitForTimeout(2000);
    const tilt2 = await page.textContent('#pd-tilt b'), g15 = await page.textContent(`${stair} .rb-glyph`);
    await page.click(`${stair} .rb-main`); await page.waitForTimeout(800);
    s = await dbg(page);
    check('3 panel: O-STAIR isolates its mask', s.highlight === 'O-STAIR' && s.vertexColors && g15 === '[faces]', JSON.stringify({ hl: s.highlight, vc: s.vertexColors, glyph: g15, tilt: tilt2 }));
    await shot(page, 'ui_v7_2c_stair.png');
    await page.click(`${stair} .rb-main`); await page.waitForTimeout(400);     // the pointer still rests on the row
    check('3 panel: a second click on the rule clears the highlight', (await dbg(page)).highlight === null);
    await page.click(`${stair} .rb-main`); await page.waitForTimeout(400);
    const again = (await dbg(page)).highlight;
    await page.keyboard.press('Escape'); await page.waitForTimeout(400);
    check('3 panel: Esc clears the highlight', again === 'O-STAIR' && (await dbg(page)).highlight === null && (await page.$('#part-dlg[open]')) !== null);
  } else check('3 panel: O-STAIR row', false, 'no O-STAIR row');
  if (await page.$('#pd-rb .rb-row[data-id="O-XSEC"] .rb-main')) {     // a 'part' highlight: its faces, their outline, the box
    await page.click('#pd-rb .rb-row[data-id="O-XSEC"] .rb-main'); await page.waitForTimeout(800);
    s = await dbg(page);
    check('3 panel: O-XSEC paints its faces and outlines them', s.highlight === 'O-XSEC' && s.accentFaces > 0 && s.overlay >= 2, `faces ${s.accentFaces}, overlay ${s.overlay}`);
    await page.keyboard.press('Escape'); await page.waitForTimeout(300);
  }
  // narrow viewport: the panel stacks below the view
  await page.setViewportSize({ width: 1000, height: 800 }); await page.waitForTimeout(600);
  const stack = await page.evaluate(() => { const v = document.getElementById('pd-view').getBoundingClientRect(), s = document.getElementById('pd-side').getBoundingClientRect(); return s.top >= v.bottom - 1; });
  check('3 panel: at 1000 px the panel stacks below the view', stack);
  await shot(page, 'ui_v7_2d_dialog_narrow.png');
  await page.setViewportSize({ width: 1280, height: 800 }); await page.waitForTimeout(400);
  await page.click('#pd-apply');                                // ends the round of new parts: the others as imported
  await page.waitForFunction(() => !document.querySelector('#part-dlg[open]'));
  await page.waitForTimeout(1500);
  // the axis rule on the bar (O-LONG): its dialog from its card
  const rail = await page.$('.pcard:has(.pname:text("rail")) .edit');
  if (rail) {
    await rail.click(); await waitDialogReady(page);
    await page.waitForSelector('#pd-rb .rb-row', { timeout: 60000 });
    const row = await page.$('#pd-rb .rb-row[data-id="O-LONG"] .rb-main');
    if (row) {
      await row.click(); await page.waitForTimeout(800);
      s = await dbg(page);
      check('3 panel: O-LONG draws its arrow and paints its faces', s.highlight === 'O-LONG' && s.overlay > 0 && s.accentFaces > 0, `overlay ${s.overlay}, faces ${s.accentFaces}`);
      await shot(page, 'ui_v7_2e_axis_rule.png');
      await page.keyboard.press('Escape');
    } else check('3 panel: O-LONG row on the bar', false, (await rowsStatus(page)).map((r) => r[0]).join(' '));
    check('3 panel: the fit banner of a part that fits in no turn', !(await page.$eval('#pd-fitwarn', (e) => e.classList.contains('hidden'))), await page.textContent('#pd-fitwarn'));
    // the keys stay with the dialog after a click on Copies: grouped (the focus is on the radio)
    const Rk = JSON.stringify((await dbg(page)).R);
    await page.check('#part-dlg input[name="pd-group"][value="grouped"]'); await page.keyboard.press('t'); await page.waitForTimeout(600);
    check('2 dialog: T turns the part after a click on a Copies radio', JSON.stringify((await dbg(page)).R) !== Rk);
    await page.click('#pd-cancel');
    await page.waitForFunction(() => !document.querySelector('#part-dlg[open]'));
  } else check('3 panel: the bar card', false, 'not found');
  // ---- 4 parts
  await page.waitForTimeout(1200);
  const groups = await page.$$eval('#parts .cgroup', (els) => els.map((e) => e.textContent.trim().replace(/\s+/g, ' ')));
  check('4 parts: cards grouped by consumer', groups.length >= 4 && /Unassigned/.test(groups[groups.length - 1]), groups.join(' | '));
  const codes = await page.$$eval('#parts .pcard .pcons .ccode', (els) => els.map((e) => e.textContent));
  check('4 parts: consumer chips with the code', codes.includes('A') && codes.includes('–'), codes.join(' '));
  // colour mode Consumers (the default with named consumers): the dot of a card is the swatch of its consumer chip
  const dots = await page.$$eval('#parts .pcard', (els) => els.map((e) => { const a = e.querySelector('.pname .swatch'), b = e.querySelector('.pcons .cswatch'); return [e.querySelector('.pcons .ccode')?.textContent || '', getComputedStyle(a).backgroundColor, b ? getComputedStyle(b).backgroundColor : null]; }));
  const off = dots.filter((d) => d[2] && d[1] !== d[2]);
  check('4 parts: the card dots carry the consumer colours', (await dview(page)).colorMode === 'consumers' && dots.some((d) => d[2]) && off.length === 0, off.length ? JSON.stringify(off) : `${dots.length} cards`);
  const chips = await page.$$eval('#parts .chip.warnc', (els) => els.map((e) => e.textContent));
  check('4 parts: material chip of the TPU file', chips.some((t) => /file: TPU · build: PA12/.test(t)), chips.join(' | '));
  check('4 parts: near-miss chip', chips.some((t) => /name not read/.test(t)), chips.join(' | '));
  await page.click('.pcard:has(.pname:text("bracket")) .pbody'); await page.waitForTimeout(1500);
  await page.$eval('#side', (e) => { e.scrollTop = 0; });
  await shot(page, 'ui_v7_1_parts.png');
  // ---- build and run
  await page.click('#steps [data-step="build"]'); await page.waitForTimeout(600);
  await page.$eval('#side', (e) => { e.scrollTop = 0; });
  await shot(page, 'ui_v7_3_build.png');
  await page.click('#build-adv summary'); await page.waitForTimeout(300);
  await page.$eval('#build-adv', (e) => e.scrollIntoView());
  await shot(page, 'ui_v7_3b_build_advanced.png');
  await page.click('#steps [data-step="run"]');
  await page.waitForSelector('#precheck .pre-rows', { timeout: 60000 });
  await page.waitForTimeout(800);
  const pre = await page.textContent('#precheck');
  check('4b run: pre-check rows', /fits? the box in no turn about Z/.test(pre) && /another material/.test(pre) && /could not be read/.test(pre), pre.replace(/\s+/g, ' ').slice(0, 220));
  const setOrient = (v) => page.evaluate((x) => { const e = document.getElementById('orient'); e.value = x; e.dispatchEvent(new Event('input', { bubbles: true })); }, v);
  await setOrient('thorough'); await page.waitForTimeout(300);
  const fixedTxt = (await page.textContent('#job-summary')) + ' ' + (await page.textContent('#pinned-hint'));
  await setOrient('normal'); await page.waitForTimeout(300);
  check('4b run: the fixed-settings text names the chosen turn step', (fixedTxt.match(/\(15° steps\)/g) || []).length === 2 && !/45° steps/.test(fixedTxt), fixedTxt.replace(/\s+/g, ' ').slice(-200));
  const bid = await page.inputValue('#build-id');
  const now = new Date(), p2 = (n) => String(n).padStart(2, '0');
  const day = `build_${now.getFullYear()}${p2(now.getMonth() + 1)}${p2(now.getDate())}_`;
  check('4b run: Build ID default build_YYYYMMDD_HHMM (local time)', /^build_\d{8}_\d{4}$/.test(bid) && bid.startsWith(day), bid);
  await page.fill('#build-id', 'muster_build'); await page.waitForTimeout(200);
  check('4b run: a build ID with a consumer name is refused', /consumer's name or order number/.test(await page.textContent('#build-id-msg')));
  await page.click('#build-id-new');
  await page.$eval('#side', (e) => { e.scrollTop = 0; });
  await shot(page, 'ui_v7_4_run.png');
  if (C.pack) await result(page);
  await stripes(page);
  await extras(page);
  await finish(browser);

  async function result(page) {
    // ---- Execute (asks first: the bar fits in no turn about Z)
    await page.click('#nav-next');
    await page.waitForTimeout(1500);
    check('4b run: Execute asks before packing an unfit part', dialogs.some((m) => /do not fit the box in any turn about Z/.test(m)), dialogs.join(' | '));
    await page.waitForSelector('#result-body:not(.hidden)', { timeout: 900000 });
    await page.waitForFunction(async () => (await import('/web/app.js')).debugView().kind === 'result', null, { timeout: 120000 });
    await page.waitForTimeout(2500);
    // ---- 5 result
    let v = await dview(page);
    check('1 menu: no Review this run card in the Result', !(await page.$('#edit-card')));
    check('5 result: colour mode Consumers', v.colorMode === 'consumers', v.colorMode);
    const expect = Object.fromEntries(v.parts), wrong = v.meshes.filter((m) => !(m.name in expect) || (expect[m.name] ?? null) !== (m.consumer ?? null));
    check('5 result: every copy in its own consumer colour (summary.parts)', v.meshes.length > 0 && wrong.length === 0,
      `${v.meshes.length} copies${wrong.length ? '; wrong: ' + wrong.map((m) => m.name).join(', ') : ''}`);
    const dup = v.meshes.filter((m) => m.name.startsWith(C.duplicate.replace(/\.stl$/, '')));
    check('5 result: the duplicate upload keeps its consumer', dup.length >= 2 && dup.every((m) => m.code === 'A'), dup.map((m) => `${m.name}:${m.code}`).join(' '));
    const un = v.meshes.filter((m) => m.consumer === null);
    check('5 result: pa12.stl and the near-miss are Unassigned', un.length >= 2, un.map((m) => m.name).join(' '));
    await shot(page, 'ui_v7_5_result_consumers.png');
    // the hover tip of a copy: code · consumer · part name of the file and copy number ("B · Ben Beispiel · pin_1")
    const pin = v.meshes.find((m) => m.code === 'B');
    if (pin) {
      await page.mouse.move(pin.pt[0] - 3, pin.pt[1] - 3); await page.mouse.move(pin.pt[0], pin.pt[1], { steps: 3 }); await page.waitForTimeout(700);
      const tip = await page.$eval('#tip', (e) => (e.classList.contains('hidden') ? '' : e.querySelector('b')?.textContent || ''));
      check('5 result: the hover tip names code, consumer and copy', /^B · Ben Beispiel · pin_\d+$/.test(tip), tip);
      await page.mouse.move(5, 400); await page.waitForTimeout(300);
    } else check('5 result: the hover tip names code, consumer and copy', false, 'no copy of consumer B');
    const lrow = await page.$('#consumer-legend .clrow');
    if (lrow) {
      await lrow.hover(); await page.waitForTimeout(500);
      v = await dview(page);
      const first = await lrow.getAttribute('data-k');
      const dim = v.meshes.filter((m) => (m.consumer ?? '–') !== first);
      check('5 result: legend hover dims the others', dim.length > 0 && dim.every((m) => m.opacity <= 0.16), `${dim.length} dimmed`);
      await shot(page, 'ui_v7_5b_legend_hover.png');
      await page.mouse.move(5, 400);
    } else check('5 result: legend', false, 'no legend');
    // the consumer zip
    await page.$eval('#downloads', (e) => e.scrollIntoView());
    const btn = await page.$('#downloads button[data-k="consumers"]');
    if (btn) {
      const dl = page.waitForEvent('download', { timeout: 300000 }).catch(() => null);
      await btn.click();
      const d = await dl;
      if (d) {
        const p = path.join(C.tmp, 'consumers.zip'); await d.saveAs(p);
        const head = fs.readFileSync(p).subarray(0, 2).toString('latin1');
        check('5 result: the consumer zip downloads', head === 'PK', `${d.suggestedFilename()} ${fs.statSync(p).size} bytes`);
      } else check('5 result: the consumer zip downloads', false, await page.textContent('#dl-err'));
      await page.waitForTimeout(800);
    } else check('5 result: consumer zip button', false);
    await shot(page, 'ui_v7_6_downloads.png');
    // light theme, 1920 x 1080
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.click('#theme'); await page.waitForTimeout(1200);
    await shot(page, 'ui_v7_5c_result_light_1920.png');
    await page.click('#steps [data-step="parts"]'); await page.waitForTimeout(800);
    await page.click('.pcard:has(.pname:text("bracket")) .edit'); await waitDialogReady(page);
    await page.waitForTimeout(1500);
    await shot(page, 'ui_v7_2_dialog.png');
    await page.click('#pd-cancel');
    await page.click('#theme'); await page.setViewportSize({ width: 1280, height: 800 }); await page.waitForTimeout(500);
  }

  // ---- stripes for consumer 9 (a 9-consumer fixture; Parts step, no packing)
  async function stripes(page) {
    page.removeAllListeners('dialog'); page.on('dialog', (d) => d.accept());
    await page.click('#steps [data-step="parts"]'); await page.waitForTimeout(800);
    await page.click('#clear-parts'); await page.waitForTimeout(1500);
    await page.setInputFiles('#file', C.nine.map((f) => file(path.join(C.fx, 'nine', f))));
    await waitDialogReady(page); await page.click('#pd-apply');
    await page.waitForFunction(() => !document.querySelector('#part-dlg[open]'));
    await page.waitForTimeout(2000);
    const nineCodes = await page.$$eval('#consumer-sum .cchip', (els) => els.map((e) => [e.querySelector('.ccode').textContent, e.querySelector('.cswatch').style.background]));
    const ninth = nineCodes.find((x) => x[0] === 'I');
    check('5 result: consumer 9 (code I) has stripes in its swatch', !!ninth && /repeating-linear-gradient/.test(ninth[1]), ninth ? ninth[1].slice(0, 60) : nineCodes.map((x) => x[0]).join(''));
    await page.click('.pcard:has(.ccode:text-is("I")) .pbody'); await page.waitForTimeout(1500);
    const vs = await dview(page);
    check('5 result: consumer 9 is drawn with stripes in the 3D view', vs.meshes.some((m) => m.stripes), JSON.stringify(vs.meshes.map((m) => m.code)));
    await shot(page, 'ui_v7_7_stripes.png');
  }

  // ---- a hollow part and a part that fits the box only just (their dialogs, then the Run step; no packing)
  async function extras(page) {
    await page.click('#clear-parts');
    await page.waitForFunction(() => !document.querySelector('#parts .pcard'), null, { timeout: 60000 });
    await page.waitForTimeout(800);
    await page.setInputFiles('#file', C.extras.map((f) => file(path.join(C.fx, 'extras', f))));
    for (let k = 0; k < C.extras.length; k++) {
      await waitDialogReady(page);
      await page.waitForSelector('#pd-rb .rb-row', { timeout: 60000 });
      await page.waitForTimeout(1500);
      const name = await page.textContent('#pd-name');
      if (/housing/.test(name)) {
        const row = await page.$('#pd-rb .rb-row[data-id="O-HOLLOW"] .rb-main');
        if (row) {
          const before = (await dbg(page)).xray;
          await row.click(); await page.waitForTimeout(900);
          const s = await dbg(page);
          check('3 panel: O-HOLLOW shows the inner faces through the X-ray mode', before === false && s.highlight === 'O-HOLLOW' && s.xray === true && s.accentFaces > 0,
            JSON.stringify({ before, hl: s.highlight, xray: s.xray, faces: s.accentFaces }));
          await shot(page, 'ui_v7_2f_hollow_xray.png');
          await page.keyboard.press('Escape'); await page.waitForTimeout(500);
          check('3 panel: the X-ray mode goes back off with the highlight', (await dbg(page)).xray === false);
        } else check('3 panel: O-HOLLOW row on the hollow part', false, (await rowsStatus(page)).map((r) => r[0]).join(' '));
      } else {
        const w = await page.$eval('#pd-fitwarn', (e) => [e.classList.contains('hidden'), e.classList.contains('tight'), e.textContent]);
        check('3 panel: the banner of a part that fits the box only just', !w[0] && w[1] && /only just/.test(w[2]), `${name}: ${w[2]}`);
        await shot(page, 'ui_v7_2g_tight_fit.png');
      }
      await page.click(k + 1 < C.extras.length ? '#pd-next' : '#pd-apply');
      await page.waitForTimeout(700);
    }
    await page.waitForFunction(() => !document.querySelector('#part-dlg[open]'));
    await page.click('#steps [data-step="run"]');
    await page.waitForSelector('#precheck .pre-rows', { timeout: 60000 });
    await page.waitForTimeout(800);
    const pre = (await page.textContent('#precheck')).replace(/\s+/g, ' ');
    check('4b run: the pre-check names the part that fits only just', /1 part type fits the box only just and may stay unplaced: [A-Z] post/.test(pre), pre.slice(0, 200));
    await page.$eval('#precheck', (e) => e.scrollIntoView({ block: 'center' }));
    await shot(page, 'ui_v7_4b_precheck_tight.png');
  }

  async function finish(b) {
    const noise = errors.filter((e) => !/GL Driver Message|GPU stall/.test(e));
    check('no console errors', noise.length === 0, noise.slice(0, 5).join(' | '));
    fs.writeFileSync(path.join(C.shots, 'ui_check_v7.json'), JSON.stringify({ results, errors: noise }, null, 1));
    await b.close();
    process.exit(results.every((r) => r.ok) ? 0 : 1);
  }
})().catch((e) => { console.error('FAIL ui check crashed:', e); process.exit(2); });
"""


def main(argv=None):
    ap = argparse.ArgumentParser(description="knapsack 7 UI check (spec 7.4)")
    ap.add_argument("--shots", required=True, help="folder for the screenshots and ui_check_v7.json")
    ap.add_argument("--dpr", type=float, default=2.0, help="device scale factor of the screenshots (default 2)")
    ap.add_argument("--no-pack", dest="pack", action="store_false", help="stop before Execute (no packing job)")
    ap.add_argument("--port", type=int, default=0, help="port of the app server (default: a free one)")
    ap.add_argument("--extra-path", help="a folder put first on the server's PYTHONPATH (development only)")
    ap.add_argument("--keep", action="store_true", help="keep the temporary folder (fixtures, work folder, server log)")
    a = ap.parse_args(argv)
    shots = Path(a.shots).resolve()
    shots.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="knapsack7_ui_"))
    fx = make_fixtures(tmp / "fixtures")
    port = a.port or free_port()
    proc = start_server(tmp, port, a.extra_path)
    try:
        cfg = dict(base=f"http://127.0.0.1:{port}/", fx=str(fx), shots=str(shots), tmp=str(tmp), dpr=a.dpr, pack=a.pack,
                   main=[n for n, _, _ in MAIN], duplicate=DUPLICATE, nine=NINE, extras=EXTRAS,
                   tilt_cases=str(ROOT / "test" / "data" / "tilt_cases.json"))
        js = tmp / "ui_check_v7.js"
        js.write_text(JS)
        rc = subprocess.call(["node", str(js), json.dumps(cfg)], cwd=str(tmp))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
        if not a.keep:
            shutil.rmtree(tmp, ignore_errors=True)
        else:
            print(f"ui_check_v7: kept {tmp}")
    print(f"ui_check_v7: screenshots in {shots} - {'all checks passed' if rc == 0 else 'FAILED'}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
