/* knapsack 7 app: step flow Parts -> part dialog (you orient, rings + rule-book panel) -> Build -> Run (Execute) ->
   Build room (live part motion) -> Result (consumer colours, downloads, one PDF per consumer) */
import { Viewer, THREE, VIEWS, Thumbnailer, partColor } from './viewer.js';
import { Motion, Replay } from './motion.js';
import { fusedAreaChart, densityGauge, sparkline, barRows, violText } from './charts.js';
import { initPopup, editPart, partGeometry, forgetGeometry, popupKey } from './popup.js';
import { initIssues, IssueLegend, issueGeometry, paint, decodeMask, faceTip, neutralColor, rotation4 } from './issues.js';
import { initRules, openRules } from './rulesview.js';
import { rq, tiltOf } from './rater.js';
import { ConsumerPainter, ConsumerLegend, chipHtml, swatchHtml, consumerColor, copyConsumerMap, rowByKey, hasNamed, isUnassigned,
  UNASSIGNED_CODE } from './consumers.js';
import { $, store, esc, api, fmt, mmss, penaltyWord, goalShares, wayText } from './util.js';

let CFG = null, parts = [], step = 'parts', job = null, starting = false, lastResult = null, currentPreview = null;
/* the consumers of the uploaded parts with a quantity > 0 (GET /api/consumers: rows with code, colour, texture;
   parts: uid -> consumer key; material: uid -> material check) and the Run step's pre-check (GET /api/precheck) */
let cons = { consumers: [], parts: {}, material: {}, notes: [], near_miss: 0 }, precheck = null;
const STEPS = ['parts', 'build', 'run', 'room', 'result'];
const STAGES = [['placing', 'Placing'], ['optimizing', 'Global optimizer'], ['compaction', 'Compaction'],
  ['cross-section', 'Cross-section'], ['final', 'Final check & files']];
const STAGE_ALIAS = { cage: 'placing', orienting: 'placing', prepare: 'placing', scarcity: 'placing', writing: 'final' };
/* the browser's own settings of knapsack 7: another key than 6.x (its origin differs too: port 8800) */
const SETTINGS_KEY = 'settings7';
const GROUP_KEY = 'knapsack7.groupCards';
const groupCards = { get() { try { return localStorage.getItem(GROUP_KEY) !== '0'; } catch { return true; } },
  set(on) { try { localStorage.setItem(GROUP_KEY, on ? '1' : '0'); } catch { /* storage unavailable */ } } };

/* ------------------------------------------------------------------ theme
   navy ("dark", the default) or light; the choice is remembered per browser under 'ui-theme' */
const curTheme = () => (document.documentElement.dataset.theme === 'light' ? 'light' : 'dark');
const applyTheme = (t) => { document.documentElement.dataset.theme = t === 'light' ? 'light' : 'dark'; };
applyTheme(store.get('ui-theme', 'dark'));
$('theme').onclick = () => {
  const nxt = curTheme() === 'dark' ? 'light' : 'dark'; applyTheme(nxt); store.set('ui-theme', nxt);
  recolorIssues();                                         // the issue colours have a light and a dark set
  parts.forEach((p) => { if (!p.loading) p.thumb = null; }); // part colours have a step per theme: new thumbnails
  painter.forget(); recolorView();                         // consumer colours too
  if (parts.length) renderParts();
  if (lastResult) renderConsumers(lastResult.id, lastResult.s);
  syncThemeBtn();
};
function syncThemeBtn() {
  const t = curTheme() === 'dark' ? 'switch to the light theme' : 'switch to the navy theme';
  $('theme').title = t; $('theme').setAttribute('aria-label', t);
}
syncThemeBtn();

/* ================================================================== main 3D view */
const view = new Viewer($('viewer'), {
  ortho: store.get('ortho', true), edges: store.get('edges', true), ao: store.get('ao', true), frameMode: store.get('frame', 'parts'),
  toolbar: () => $('view-tools'),
  onHover: (hit, ev) => showTip(hit, ev),
  onSection: (on, h) => sectionUI(on, h),
  onView: (v) => document.querySelectorAll('#view-tools [data-view]').forEach((b) => b.classList.toggle('on', b.dataset.view === v)),
  onUserMove: () => { hideTip(); document.querySelectorAll('#view-tools [data-view]').forEach((b) => b.classList.remove('on')); },
});
const motion = new Motion(view, {
  geomUrl: (key) => `/api/job/${motionJob}/geom/${encodeURIComponent(key)}.glb`,
  colorOf: (key) => motionColor(key),
});
let motionJob = null, motionColors = {}, replay = null;
/* the main view shows what was asked for last: an asynchronous load takes a ticket and replaces the content only while
   no newer load was started and the step did not change (a slow preview must not cover a newer one or the result) */
let viewSeq = 0;
const viewTicket = () => { const n = ++viewSeq; return () => n === viewSeq; };
const thumbs = new Thumbnailer();
/* consumer colours of the view (web/consumers.js): the parts' materials swapped, the legend of the result */
const painter = new ConsumerPainter(view);
const consLegend = new ConsumerLegend($('consumer-legend'), (key) => painter.setFocus(key));

function syncTools() {
  $('ortho').classList.toggle('on', view.isOrtho);
  $('edges-btn').classList.toggle('on', view.showEdges);
  $('xray-btn').classList.toggle('on', view.xray);
  $('ao-btn').classList.toggle('on', view.ao);
  $('toggle-box').classList.toggle('on', view.boxGroup.visible);
  document.querySelectorAll('#frame button').forEach((b) => b.classList.toggle('on', b.dataset.v === view.frameMode));
  document.querySelectorAll('#colormode button').forEach((b) => b.classList.toggle('on', b.dataset.v === colorMode));
  const iss = document.querySelector('#colormode [data-v="issues"]');
  if (iss) iss.classList.toggle('hidden', step !== 'parts');
}
document.querySelectorAll('#view-tools [data-view]').forEach((b) => (b.onclick = () => view.setView(b.dataset.view)));
$('fit').onclick = () => view.fit();
$('ortho').onclick = () => { view.setOrtho(!view.isOrtho); store.set('ortho', view.isOrtho); syncTools(); };
const toggleBox = () => { view.boxGroup.visible = !view.boxGroup.visible; store.set('boxlines', view.boxGroup.visible); view.invalidate(); syncTools(); };
$('toggle-box').onclick = toggleBox;
const toggleEdges = () => { view.setEdges(!view.showEdges); store.set('edges', view.showEdges); syncTools(); };
const toggleXray = () => { view.setXray(!view.xray); syncTools(); };
const toggleAO = () => { view.setAO(!view.ao); store.set('ao', view.ao); syncTools(); };
$('edges-btn').onclick = toggleEdges; $('xray-btn').onclick = toggleXray; $('ao-btn').onclick = toggleAO;
document.querySelectorAll('#frame button').forEach((b) => (b.onclick = () => { view.frameMode = b.dataset.v; store.set('frame', view.frameMode); syncTools(); view.fit(); }));
view.boxGroup.visible = store.get('boxlines', true);

/* ================================================================== colour modes of the main view: Parts (each part
   in its own colour), Consumers (each part in its consumer's colour, the code letter in the legend and the hover tip)
   and Issues (Parts step only: the issue map of the selected part in your orientation; neutral grey = no problem).
   The default is Consumers when the build has at least one named consumer, else Parts; a choice of the operator is
   kept until the page is loaded again. */
let colorMode = 'parts', colorChosen = false, partIss = null;
let cardsMode = 'parts';                                   // the colour mode the part cards were drawn in
const legend = new IssueLegend($('issue-legend'), () => recolorIssues(false));
document.querySelectorAll('#colormode button').forEach((b) => (b.onclick = () => { colorChosen = true; setColorMode(b.dataset.v); }));
/* the legend sits right, just below the view toolbar (which wraps on narrow windows) */
function placeLegend() {
  const st = $('stage').getBoundingClientRect(), tb = $('view-tools').getBoundingClientRect();
  $('issue-legend').style.top = `${Math.round(tb.bottom - st.top + 8)}px`;
}
window.addEventListener('resize', placeLegend);
/* the default colour mode for the consumers shown now (Parts step: /api/consumers, Result: summary.consumers) */
function defaultColorMode() {
  if (colorChosen && !(colorMode === 'issues' && step !== 'parts')) return;
  const rows = step === 'result' && lastResult ? lastResult.s.consumers : cons.consumers;
  colorMode = hasNamed(rows) ? 'consumers' : 'parts';
}

function setColorMode(m) {
  if (m === 'issues' && step !== 'parts') m = 'consumers';
  colorMode = m; syncTools(); hideTip();
  if (cardsMode !== colorMode && parts.length) renderParts();    // the cards' dots and thumbnails follow the mode
  if (step === 'parts') {
    if (m === 'issues') {
      if (currentPreview && !currentPreview.loading) preview(currentPreview, true);
      else setLabel('<b>Issue map</b> — select a part to see where it may print badly in your orientation');
      return;
    }
    legend.hide();
    if (view.content.userData.kind === 'issues-part' && currentPreview) { preview(currentPreview, true); return; }
  }
  recolorView();
}
/* the consumer colours on (Consumers mode) or off, for what the view shows now: the result, the build room / replay
   (motion: its colours by template key) or the part preview */
function recolorView() {
  const kind = view.content.userData.kind;
  if (kind === 'result') {
    if (colorMode === 'consumers' && lastResult) {
      const byKey = rowByKey(lastResult.s.consumers), copy = copyConsumerMap(lastResult.s), missing = [];
      const cage = new Set((lastResult.s.parts || []).filter((r) => r.source === CFG.cage_source).map((r) => r.part));
      painter.apply((o) => {
        const name = o.name || o.parent?.name || '';
        if (cage.has(name)) return false;                   // the cage keeps its own neutral look; its contents are coloured
        if (!(name in copy)) missing.push(name);
        return byKey.get(copy[name] ?? null) || byKey.get(null) || null;
      });
      if (missing.length) console.info('knapsack: copies without a row in summary.parts are drawn as Unassigned:', missing.slice(0, 8).join(', '));
      consLegend.render(lastResult.s.consumers, { note: legendNote(lastResult.s.consumers) });
    } else { painter.restore(); consLegend.hide(); }
  } else if (kind === 'preview' && currentPreview) {
    consLegend.hide();
    if (colorMode === 'consumers') { const row = consumerRow(currentPreview); painter.apply(() => row); } else painter.restore();
  } else if (kind === 'motion') {
    consLegend.hide();
    motion.recolor?.();
  } else consLegend.hide();
}
const legendNote = (rows) => ((rows || []).filter((r) => !isUnassigned(r)).length > (CFG?.unique_consumers || 24)
  ? 'More than 24 consumers: colours repeat; use the code letters.' : '');

/* repaint after a legend toggle (theme: false) or a theme change (new colour set, legend swatches too) */
function recolorIssues(theme = true) {
  if (partIss?.prep) paint(partIss.prep.g.attributes.color, partIss.maskArr, legend.hidden);
  if (theme && !$('issue-legend').classList.contains('hidden')) legend.render();
  view.invalidate();
}

/* parts step: the selected part in your orientation, centred in the box, with its issue map */
async function showPartIssues(p, keepView) {
  const [X, Y] = boxDims(), isCurrent = viewTicket();
  setLabel(`<b>${esc(p.name)}</b> — issue map of your orientation …`);
  try {
    const [d, prep] = await Promise.all([api(`/api/part/${p.uid}/issues?orient=best&${previewQuery(p)}`), partGeometry(p.uid)]);
    if (!isCurrent() || currentPreview !== p || colorMode !== 'issues' || step !== 'parts') return;
    d.maskArr = decodeMask(d.mask);
    d.prep = issueGeometry(prep, d.maskArr, legend.hidden);
    partIss?.prep?.g.dispose();                   // the colour buffer of the previous map
    partIss = d;
    const mesh = view.dress(new THREE.Mesh(), d.prep, neutralColor());
    mesh.quaternion.setFromRotationMatrix(rotation4(d.R));
    mesh.updateMatrixWorld(true);
    const b = new THREE.Box3().setFromObject(mesh, true), ctr = b.getCenter(new THREE.Vector3());
    mesh.position.set(X / 2 - ctr.x, Y / 2 - ctr.y, -b.min.z);
    mesh.name = p.name;
    view.setContent(mesh, 'issues-part');
    legend.render(Object.fromEntries(d.issues.map((r) => [r.key, r.share])), d.part,
      { title: 'Printing issues', sub: `${p.name} · your orientation · penalty ${fmt(d.penalty, 2)}`, place: placeLegend });
    setLabel(`<b>${esc(p.name)}</b> — issue map of your orientation (${esc(tiltOf(p.rules?.R || [[1, 0, 0], [0, 1, 0], [0, 0, 1]]).text[0].toLowerCase())}) · penalty <b>${fmt(d.penalty, 2)}</b> (${penaltyWord(d.penalty)}) · hover a face for details`);
    if (!keepView) view.setView(view.curView);
  } catch (e) { setLabel('⚠ issue map: ' + esc(e.message)); }
}

/* query of the part preview endpoints: build settings and the part's rules */
function previewQuery(p) {
  return `settings=${encodeURIComponent(JSON.stringify(gatherSettings()))}&rules=${encodeURIComponent(JSON.stringify(p.rules || {}))}`;
}

function setLabel(html) { const el = $('view-label'); if (!html) { el.classList.add('hidden'); return; } el.innerHTML = html; el.classList.remove('hidden'); }

/* the short name of a copy of the result: the part name of its file and the copy number ("bracket_2"); the copy name
   is <template>_<n>, and only the template whose name gives exactly that copy name counts (never a prefix match) */
function copyLabel(s, copy) {
  for (const t of s.templates || []) {
    const n = copy.startsWith(`${t.name}_`) ? copy.slice(t.name.length + 1) : '';
    if (/^\d+$/.test(n)) return t.part_label ? `${t.part_label}_${n}` : copy;
  }
  return copy;
}
/* ---- hover tooltip: a copy of the result with its consumer (code · name · copy), the part of the preview */
function hideTip() { $('tip').classList.add('hidden'); document.querySelectorAll('.pcard.hot').forEach((e) => e.classList.remove('hot')); }
function showTip(hit, ev) {
  hideTip();
  if (!hit) return;
  const obj = hit.object, name = obj.name || obj.parent?.name || 'part', kind = view.content.userData.kind;
  if ((kind === 'preview' || kind === 'issues-part') && currentPreview?._el) currentPreview._el.classList.add('hot');
  const row = lastResult && kind === 'result' ? (lastResult.s.parts || []).find((x) => x.part === name) : null;
  let html = `<b>${esc(name)}</b>`;
  if (row) {
    const c = rowByKey(lastResult.s.consumers).get(row.consumer ?? null);
    html = `<b>${esc(c?.code || '–')} · ${esc(c && !isUnassigned(c) ? c.display : 'Unassigned')} · ${esc(copyLabel(lastResult.s, name))}</b>`;
  } else if ((kind === 'preview' || kind === 'issues-part') && currentPreview) {
    const c = consumerRow(currentPreview);
    html = `<b>${esc(c?.code || '–')} · ${esc(c && !isUnassigned(c) ? c.display : 'Unassigned')} · ${esc(currentPreview.name)}</b>`;
  }
  const near = row && (row.nearest_part_mm >= 1e5 ? 'none' : `${row.nearest_part_mm} mm`);   // 1e6: the part has no neighbour
  if (row) html += `<br><span class="k">tilt</span> ${fmt(row.tilt_deg, 1)}° · <span class="k">HP penalty</span> ${row.hp_penalty} · <span class="k">nearest part</span> ${near}`
    + (row.classes ? `<br><span class="k">classes</span> ${esc(row.classes)}` : '');
  if (kind === 'motion') html += `<br><span class="k">stage</span> ${esc(motion.stage || '–')}`;
  html += `<br><span class="k">height at cursor</span> ${hit.point.z.toFixed(1)} mm`;
  const mask = obj.geometry?.userData.mask;                 // issue map: the problems of the face under the cursor
  if (mask && hit.faceIndex != null) html += faceTip(mask[hit.faceIndex]);
  const tip = $('tip'), sr = $('stage').getBoundingClientRect();
  tip.innerHTML = html;
  tip.style.left = `${Math.min(ev.clientX - sr.left, sr.width - (mask ? 370 : 300))}px`;
  tip.style.top = `${Math.min(ev.clientY - sr.top, sr.height - (mask ? 220 : 90))}px`;
  tip.classList.remove('hidden');
}

/* ---- section plane */
let chartCtl = null;
function areaAt(z) {
  const cs = lastResult?.s?.cross_section; if (!cs || view.content.userData.kind !== 'result') return null;
  const k = Math.floor(z / cs.dz_mm); return k >= 0 && k < cs.after.length ? cs.after[k] : null;
}
function sectionUI(on, h) {
  $('section-btn').classList.toggle('on', view.section.pinned);
  $('section-bar').classList.toggle('hidden', !view.section.pinned);
  if (view.section.pinned) $('section').value = view.section.h;
  const a = areaAt(h);
  $('section-v').textContent = `${h.toFixed(1)} mm${a !== null ? ` · ${a.toFixed(1)} cm² fused` : ''}`;
  chartCtl?.pin(view.section.pinned && view.content.userData.kind === 'result' ? view.section.h : null);
}
function toggleSection(force) {
  const s = view.section;
  s.pinned = force !== undefined ? force : !s.pinned;
  if (s.pinned && !s.h) {
    const cs = lastResult?.s?.cross_section, b = view.frameBox3();
    s.h = cs && view.content.userData.kind === 'result' && cs.metrics_after ? cs.metrics_after.critical_height_mm + 0.5 : (b.min.z + b.max.z) / 2;
  }
  view.applySection();
}
$('section-btn').onclick = () => toggleSection();
$('section-off').onclick = () => toggleSection(false);
$('section').oninput = (e) => { view.section.h = +e.target.value; view.applySection(); };

/* a key typed into a field belongs to the field. A radio or a checkbox takes only the arrows and the space bar, so the
   shortcuts keep working after a click on one (Copies: scattered / grouped in the part dialog) */
function keyOfField(e) {
  const el = e.target.closest?.('input, select, textarea');
  if (!el) return false;
  if (el.tagName === 'INPUT' && (el.type === 'radio' || el.type === 'checkbox')) return e.key.startsWith('Arrow') || e.key === ' ';
  return true;
}
document.addEventListener('keydown', (e) => {
  if (keyOfField(e)) return;
  const k = e.key.toLowerCase();
  if ($('part-dlg').open) {                                     // the part dialog: its keys (Ctrl+Z: undo)
    if (e.altKey) return;
    if (popupKey(k, e.shiftKey, e.ctrlKey || e.metaKey)) e.preventDefault();
    return;
  }
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (document.querySelector('dialog[open]')) return;
  if (['1', '2', '3', '4'].includes(k)) view.setView(VIEWS[+k - 1]);
  else if (k === 'f') view.fit();
  else if (k === 'o') { view.setOrtho(!view.isOrtho); store.set('ortho', view.isOrtho); syncTools(); }
  else if (k === 'b') toggleBox();
  else if (k === 'e') toggleEdges();
  else if (k === 'x') toggleXray();
  else if (k === 'a') toggleAO();
  else if (k === 's') toggleSection();
  else if (k === 'c' && (step === 'parts' || step === 'result')) { colorChosen = true; setColorMode(colorMode === 'consumers' ? 'parts' : 'consumers'); }
  else if (k === 'i' && step === 'parts') { colorChosen = true; setColorMode(colorMode === 'issues' ? 'parts' : 'issues'); }
  else if (k === 'escape') toggleSection(false);
  else if (view.section.pinned && (k === 'arrowup' || k === 'arrowdown')) {
    view.section.h = Math.max(0, Math.min(boxDims()[2], view.section.h + (k === 'arrowup' ? 1 : -1) * (e.shiftKey ? 10 : 1)));
    view.applySection(); e.preventDefault();
  }
});

/* ================================================================== steps */
function setStep(s) {
  if (!STEPS.includes(s)) s = 'parts';
  if (s === 'room' && !job && !motion.count) s = lastResult ? 'result' : 'run';
  if (s === 'result' && !lastResult && !job) s = 'parts';
  const prev = step; step = s;
  if (s !== prev) viewSeq++;
  if (s !== 'room' && s !== 'result') store.set('step', s);
  document.querySelectorAll('#steps button').forEach((b) => {
    const i = STEPS.indexOf(b.dataset.step);
    b.classList.toggle('on', b.dataset.step === s);
    b.classList.toggle('done', i < STEPS.indexOf(s));
  });
  document.querySelectorAll('[data-panel]').forEach((el) => el.classList.toggle('hidden', el.dataset.panel !== s));
  $('room-hud').classList.toggle('hidden', s !== 'room');
  // colour modes: Parts / Consumers in the Parts and Result steps; Issues in the Parts step only
  $('colormode-group').classList.toggle('hidden', s !== 'parts' && s !== 'result'); $('hint-i').classList.toggle('hidden', s !== 'parts');
  if (s !== prev) { if (colorMode === 'issues' && s !== 'parts') colorMode = 'consumers'; defaultColorMode(); syncTools(); }
  if (s === 'parts' && cardsMode !== colorMode && parts.length) renderParts();
  if (s !== 'parts') { legend.hide(); hideTip(); }
  if (s !== 'result') consLegend.hide();
  if (s !== prev && currentPreview && !currentPreview.loading && colorMode === 'issues') {   // the part preview follows
    const kind = view.content.userData.kind;
    if (s === 'parts' ? kind === 'preview' : (s === 'build' || s === 'run') && kind === 'issues-part') preview(currentPreview, true);
  }
  if (s === 'run') { renderJobSummary(); refreshPrecheck(); syncBuildId(); }
  if (s === 'room' && prev !== 'room') { stopReplay(); motion.attach(); view.setView(view.curView, false); }
  if (s === 'result' && lastResult && (view.content.userData.kind !== 'result' || loadedResult !== lastResult.id)) loadResultModel();
  else if (s === 'result' || s === 'parts') recolorView();
  if (s !== 'room' && s !== 'result' && (prev === 'room' || prev === 'result')) { stopReplay(); motion.detach(); }
  syncNav();
  $('side').scrollTop = 0;
}
function syncNav() {
  const ok = parts.some((p) => !p.loading && p.qty > 0);
  document.querySelector('#steps [data-step="room"]').disabled = !job && !motion.count;
  document.querySelector('#steps [data-step="result"]').disabled = !lastResult;
  const back = $('nav-back'), next = $('nav-next');
  const B = { parts: null, build: 'parts', run: 'build', room: null, result: 'run' }[step];
  back.classList.toggle('hidden', !B); back.textContent = `◂ ${B ? { parts: 'Parts', build: 'Build', run: 'Run' }[B] : ''}`;
  back.onclick = () => setStep(B);
  next.className = 'primary next'; next.disabled = false; next.classList.remove('hidden');
  if (step === 'parts') { next.textContent = 'Next: Build ▸'; next.disabled = !ok; next.onclick = () => setStep('build'); }
  else if (step === 'build') { next.textContent = 'Next: Run ▸'; next.onclick = () => setStep('run'); }
  else if (step === 'run') {
    next.textContent = job || starting ? 'Packing …' : '▶ Execute'; next.classList.add('execute'); next.classList.toggle('running', !!job || starting);
    next.disabled = !ok || !!job || starting; next.title = ok ? 'pack the parts with these settings' : 'add parts with a quantity > 0 first';
    next.onclick = execute;
  } else if (step === 'room') {
    next.classList.toggle('hidden', !job); next.textContent = '■ Cancel'; next.className = 'stage-btn danger next'; next.onclick = cancelJob;
    if (!job) next.classList.add('hidden');
  } else { next.textContent = 'New run ▸'; next.title = 'back to the parts'; next.onclick = () => setStep('parts'); }
}
document.querySelectorAll('#steps button').forEach((b) => (b.onclick = () => setStep(b.dataset.step)));
document.querySelectorAll('[data-goto-step]').forEach((b) => (b.onclick = () => setStep(b.dataset.gotoStep)));

/* ================================================================== settings: build and run. knapsack 7 pins the goal
   mix, the quality and the search and turns the orientation tolerances off (the server applies knapsack_v7.V7_PINNED);
   the browser sends only what it shows */
const SETTINGS_IDS = ['bx', 'by', 'bz', 'material', 'profile', 'gap', 'wxy', 'wz', 'wtop', 'dense-gap', 'cage-vol', 'cage-bar',
  'cage-gap', 'dense-wall', 'big-part', 'thin-wall', 'nest-min', 'orient', 'opt', 'attempts', 'workers', 'compact-time', 'csx',
  'j1', 'j5', 'peakx', 'meshstep', 'spread-lo', 'spread-hi', 'gstag'];
const CHECK_IDS = ['dense', 'cage', 'compact', 'cs', 'nest', 'spread'];
const SEG_IDS = ['floormode', 'runtime', 'matcheck'];
const segVal = (id) => document.querySelector(`#${id} .on`)?.dataset.v;
const setSegVal = (id, v) => document.querySelectorAll(`#${id} button`).forEach((b) => b.classList.toggle('on', b.dataset.v === v));
const boxDims = () => [+$('bx').value || 380, +$('by').value || 284, +$('bz').value || 380];

const MATERIAL_HINT = {
  TPU: 'TPU is not covered by HP56: large horizontal cross-sections are avoided (O-MATSURF, Forward AM TPU01, K31).',
  PA12S: 'PA12 S: few planes facing front or rear against tiger stripes (O-TIGER, HP56 p31).',
  PA12W: 'PA12 W: no down-facing faces parallel to the bed, few planes facing front or rear (O-MATSURF, O-TIGER, HP56 p30-31).',
  PA12FR: 'PA12 FR: no horizontal top surfaces, no massive parts in the centre (O-MATSURF, K11, HP56 p30-31).',
};
const PROFILE_HINT = { fast: 'Fast: the jump limit within 1 mm is 10 % higher (knapsack default, K24).', standard: 'Standard: less porosity on thin walls, bubbles more likely (HP56 p33).',
  balanced: 'Balanced: tall parts centred (HP56 p14-15); stair-stepping below 25° up / 15° down for PA12.' };
const FLOOR_HINT = {
  auto: 'The floor-first rule and the build height count only when the build volume is scarce (a quick compact pre-pack decides); with free volume parts may use a bit more height for quality (P‑FLOOR, USER 2026‑10‑17, K7).',
  always: 'Always fill the floor first and keep the build as low as possible (HP56 p18: minimise Z; p15 / p19: short buckets). Every part is pressed down at the end (settle), also in a roomy box: no spreading over the height. Auto spreads a roomy build towards your density target and keeps the floor first for a full one.',
  off: 'No floor preference: placement follows the part rules only (sensitive parts still low, P-LOW).',
};
const RUNTIME_HINT = {
  normal: 'Automatic budgets: the global optimizer gets about twice the time of the first placement (60–240 s), compaction half of it (20–90 s); a few parts in a roomy box get a fraction of them. Up to about 5 min in total.',
  quick: 'The shorter budgets: the global optimizer gets about the time of the first placement (20–180 s), compaction a third of it (10–60 s); a few parts in a roomy box get a fraction of them.',
};

/* the text on the pinned settings for the turn step chosen now (the server writes one per "Turns about Z" level) */
const pinnedText = () => CFG.pinned_texts?.[$('orient').value] || CFG.pinned_text || '';
function syncOutputs() {
  $('pinned-hint').textContent = `${pinnedText()} The goal mix, the quality, the search and the orientation tolerances have no setting in knapsack 7.`;
  $('gap-v').textContent = `${(+$('gap').value).toFixed(1)} mm`;
  $('wxy-v').textContent = `${$('wxy').value} mm`;
  $('wz-v').textContent = `${$('wz').value} mm`;
  $('wtop-v').textContent = `${$('wtop').value} mm`;
  $('csx-v').textContent = +$('csx').value ? `+${$('csx').value} mm` : 'none (the build height stays)';
  $('csx').disabled = !$('cs').checked; $('csx-wrap').classList.toggle('off', !$('cs').checked);
  const rt = segVal('runtime') || 'normal';
  $('opt-v').textContent = +$('opt').value ? `${$('opt').value} s` : `auto (${rt === 'quick' ? '20–180' : '60–240'} s)`;
  $('runtime-hint').textContent = RUNTIME_HINT[rt] || '';
  $('compact-time').disabled = !$('compact').checked; $('ct-wrap').classList.toggle('off', !$('compact').checked);
  $('cs-hint').textContent = `Its only goal: no large jumps of the fused area per layer (P-JUMPS, HP56 p6): ≤ ${+$('j1').value || 40} % within 1 mm, `
    + `≤ ${+$('j5').value || 25} % within 5 mm, peaks ≤ ${+$('peakx').value || 1.5}× the reference area (knapsack defaults).`;
  $('dense-gap').disabled = !$('dense').checked;
  $('material-hint').textContent = [MATERIAL_HINT[$('material').value], PROFILE_HINT[$('profile').value]].filter(Boolean).join(' ');
  $('floor-hint').textContent = FLOOR_HINT[segVal('floormode')] || '';
}
function saveSettings() {
  const s = {};
  SETTINGS_IDS.forEach((id) => (s[id] = $(id).value));
  CHECK_IDS.forEach((id) => (s[id] = $(id).checked));
  SEG_IDS.forEach((id) => (s[id] = segVal(id)));
  store.set(SETTINGS_KEY, s);
}
/* the settings the browser sends (the server pins the rest: knapsack_v7.V7_PINNED) */
function gatherSettings() {
  const fm = segVal('floormode') || 'auto';
  return {
    box: boxDims(), gap: +$('gap').value, wall_xy: +$('wxy').value, wall_z: +$('wz').value, wall_top: +$('wtop').value,
    material: $('material').value, print_profile: $('profile').value,
    floor_mode: fm, floor_first: fm !== 'off',
    dense_gap: $('dense').checked ? +$('dense-gap').value : 0, dense_wall: +$('dense-wall').value,
    big_part_mm: +$('big-part').value, thin_wall_mm: +$('thin-wall').value,
    cage_small: $('cage').checked, cage_volume: +$('cage-vol').value, cage_bar: +$('cage-bar').value, cage_gap: +$('cage-gap').value,
    nest_cavities: $('nest').checked, nest_min_cavity_mm: Math.max(0, +$('nest-min').value || 0),
    spread_density: $('spread').checked ? [Math.max(1, +$('spread-lo').value || 5) / 100, Math.max(1, +$('spread-hi').value || 8) / 100] : [],
    run_time: segVal('runtime') || 'normal', orient_level: $('orient').value, optimizer_time: +$('opt').value,
    attempts: Math.max(1, +$('attempts').value || 1), workers: Math.max(0, +$('workers').value || 0),
    compact: $('compact').checked, compact_time: Math.max(0, +$('compact-time').value || 0),
    cross_section: $('cs').checked, cs_extra_height: +$('csx').value,
    jump_1mm: (+$('j1').value || 40) / 100, jump_5mm: (+$('j5').value || 25) / 100, peak_x: +$('peakx').value || 1.5,
    group_stagger: Math.max(0, +$('gstag').value || 0),
  };
}
const materialCheck = () => segVal('matcheck') || 'warn';
/* the printer of the build: the preset whose box this is, else "Custom box" (the operator report names it) */
const printerName = () => (CFG.presets[$('preset').value] ? $('preset').value : 'Custom box');
let prevTimer = null, preTimer = null;
function changed(e) {
  const id = e?.target?.id || '';
  syncOutputs(); syncPreset(); drawBox(); saveSettings();
  if (['material', 'profile', 'big-part', 'thin-wall', 'dense-wall'].includes(id)) {
    if (currentPreview && view.content.userData.kind === 'preview') { clearTimeout(prevTimer); prevTimer = setTimeout(() => preview(currentPreview, true), 300); }
  }
  if (id === 'material' || id === 'matcheck') refreshConsumers();             // the material check of every card
  clearTimeout(preTimer); preTimer = setTimeout(refreshPrecheck, 400);       // after any Build change
  if (step === 'run') renderJobSummary();
}
function syncPreset() {
  const b = boxDims(), pre = $('preset');
  if (CFG.presets[pre.value] && CFG.presets[pre.value].every((v, i) => Math.abs(v - b[i]) < 0.01)) return;
  const hit = Object.entries(CFG.presets).find(([, v]) => v.every((x, i) => Math.abs(x - b[i]) < 0.01));
  pre.value = hit ? hit[0] : 'custom';
}
function drawBox() {
  view.drawBox(boxDims(), { xy: +$('wxy').value, floor: +$('wz').value, top: +$('wtop').value });
  $('section').max = boxDims()[2];
}

/* ------------------------------------------------------------------ the Build ID (spec 3.7): the build's name on every
   report and in the consumer reports' file names, default build_YYYYMMDD_HHMM in local time. Checked here (format,
   no consumer name or order number) and again by the server (POST /api/pack answers 400) */
const BUILD_RE = /^[A-Za-z0-9_.-]{1,60}$/;
const pad2 = (n) => String(n).padStart(2, '0');
function defaultBuildId(d = new Date()) {
  return `build_${d.getFullYear()}${pad2(d.getMonth() + 1)}${pad2(d.getDate())}_${pad2(d.getHours())}${pad2(d.getMinutes())}`;
}
/* ASCII form of a text (as knapsack_names.ascii_fold: ä -> ae, ß -> ss, accents dropped) */
function asciiFold(t) {
  const m = { ä: 'ae', ö: 'oe', ü: 'ue', Ä: 'Ae', Ö: 'Oe', Ü: 'Ue', ß: 'ss', æ: 'ae', Æ: 'Ae', œ: 'oe', Œ: 'Oe', ø: 'o', Ø: 'O', ł: 'l', Ł: 'L' };
  return String(t).normalize('NFC').replace(/[äöüÄÖÜßæÆœŒøØłŁ]/g, (c) => m[c]).normalize('NFKD').replace(/[̀-ͯ]/g, '').replace(/[^\x00-\x7f]/g, '');
}
const sanitizeBuildId = (t) => asciiFold(t).replace(/[^A-Za-z0-9_.-]+/g, '_').replace(/^\.+/, '').slice(0, 60).replace(/^_+|_+$/g, '');
/* the name words (3 letters or more) and the order numbers of the consumers of the uploaded parts */
function consumerTokens() {
  const words = new Set(), orders = new Set();
  for (const p of parts) {
    const f = p.file || {};
    if (p.loading || !(p.qty > 0) || !f.recognised) continue;
    for (const w of asciiFold(f.consumer || '').toLowerCase().split(/[^a-z']+/)) for (const x of [w.replace(/'/g, ''), ...w.split("'")]) if (x.length >= 3) words.add(x);
    if (f.order) orders.add(String(+f.order));
  }
  return { words, orders };
}
function buildIdProblem(b) {
  if (!BUILD_RE.test(b) || b.startsWith('.')) return `The build ID must be 1-60 characters of A-Z, a-z, 0-9, '_', '.' and '-', not starting with a dot. For example: ${sanitizeBuildId(b) || defaultBuildId()}`;
  const tok = new Set(asciiFold(b).toLowerCase().match(/[a-z]+|\d+/g) || []), { words, orders } = consumerTokens();
  if ([...tok].some((t) => words.has(t) || (/^\d+$/.test(t) && orders.has(String(+t))))) return CFG.build_id_message;
  return '';
}
let buildIdTouched = false;
function syncBuildId() {
  const el = $('build-id');
  if (!buildIdTouched || !el.value) el.value = defaultBuildId();
  checkBuildId();
}
function checkBuildId() {
  const p = buildIdProblem($('build-id').value.trim()), msg = $('build-id-msg');
  msg.className = `hint small${p ? ' bad' : ''}`;
  msg.textContent = p || '1-60 characters: A-Z a-z 0-9 _ . - · never a consumer\'s name or order number (it appears in every consumer\'s report).';
  $('build-id').setAttribute('aria-invalid', String(!!p));
  return !p;
}
$('build-id').addEventListener('input', () => { buildIdTouched = true; checkBuildId(); });
$('build-id-new').onclick = () => { buildIdTouched = false; syncBuildId(); };

/* ------------------------------------------------------------------ the rule book (header button) */
$('rules-btn').onclick = () => openRules();

/* ------------------------------------------------------------------ logo and company name of the reports (Build >
   Advanced; kept in ~/.knapsack7/branding by the server, spec 5.12) */
function syncLogo() {
  const on = !!CFG.logo;
  $('logo-prev').innerHTML = on ? `<img src="/api/branding/logo?t=${Date.now()}" alt="report logo">` : '<span class="muted small">no logo</span>';
  $('logo-del').classList.toggle('hidden', !on);
  if (CFG.logo_arg) $('logo-msg').textContent = 'This session uses the logo given with --logo; the one set here is used when knapsack starts without it.';
}
$('logo-pick').onclick = () => $('logo-file').click();
$('logo-file').onchange = async (e) => {
  const f = e.target.files[0]; e.target.value = '';
  if (!f) return;
  try { await api('/api/branding/logo', { body: f }); CFG.logo = true; $('logo-msg').textContent = 'Logo stored: it goes into the header of every report.'; }
  catch (err) { $('logo-msg').textContent = `⚠ ${err.message}`; }
  syncLogo();
};
$('logo-del').onclick = async () => {
  try { await api('/api/branding/logo', { method: 'DELETE' }); CFG.logo = false; } catch (err) { $('logo-msg').textContent = `⚠ ${err.message}`; }
  syncLogo();
};

/* ------------------------------------------------------------------ the job summary of the Run step, with the
   pre-check: part types that fit the box in no turn about Z, files of another material, names not read */
function renderJobSummary() {
  const s = gatherSettings(), used = parts.filter((p) => !p.loading && p.qty > 0);
  const pcs = used.reduce((a, p) => a + p.qty, 0), grouped = used.filter((p) => p.rules?.grouping === 'grouped').length;
  const named = (cons.consumers || []).filter((r) => !isUnassigned(r)), un = (cons.consumers || []).find(isUnassigned);
  const tilted = used.filter((p) => p.rules?.R && tiltOf(p.rules.R).tilt_deg >= 0.05).length;
  const rows = [
    ['Parts', used.length ? `${used.length} types, <b>${pcs}</b> pieces${tilted ? ` · ${tilted} tilted by you` : ''}` : '<span class="bad">no parts with a quantity &gt; 0</span>'],
    ['Consumers', named.length ? `${named.length} consumer${named.length > 1 ? 's' : ''}: ${named.slice(0, 8).map((r) => `<b>${esc(r.code)}</b> ${esc(r.display)}`).join(', ')}${named.length > 8 ? ' …' : ''}`
      + `${un ? ` · ${un.templates.length} part type${un.templates.length > 1 ? 's' : ''} unassigned` : ''}` : 'none read from the file names: one shared report'],
    ['Box', `${esc(printerName())} · ${s.box.join(' × ')} mm · ${esc(CFG.rulebook.materials[s.material] || s.material)} · ${esc(s.print_profile)}`],
    ['Distances', `gap ${s.gap} mm · walls ${s.wall_xy} / floor ${s.wall_z} / ceiling ${s.wall_top} mm${s.dense_gap ? ` · dense ${s.dense_gap} mm` : ''}`],
    ['Rules', `floor ${s.floor_mode} · copies ${grouped ? `grouped for ${grouped} part type${grouped > 1 ? 's' : ''}, the others scattered` : 'scattered'}`
      + ` · ${s.nest_cavities ? `parts inside cavities (openings from ${fmt(s.nest_min_cavity_mm, 0)} mm)` : 'no parts inside cavities'}`],
    ['Run', `${esc(CFG.run_times?.[s.run_time] || s.run_time)} · turns about Z in ${CFG.turn_steps?.[s.orient_level] ?? '?'}° steps`
      + ` · fused-area limits ${Math.round(100 * s.jump_1mm)} % / 1 mm, ${Math.round(100 * s.jump_5mm)} % / 5 mm, peak ${s.peak_x}×`],
    ['Fixed', esc(pinnedText())],
  ];
  $('job-summary').innerHTML = `<dl class="kv">${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl>`;
  renderPrecheck();
}
async function refreshPrecheck() {
  if (!CFG || !parts.some((p) => !p.loading && p.qty > 0)) { precheck = null; renderPrecheck(); return; }
  try {
    precheck = await api(`/api/precheck?settings=${encodeURIComponent(JSON.stringify(gatherSettings()))}&material_check=${materialCheck()}`);
  } catch (e) { precheck = { error: e.message }; }
  renderPrecheck();
}
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
function renderPrecheck() {
  const el = $('precheck');
  if (!el) return;
  const d = precheck;
  if (!d) { el.innerHTML = ''; return; }
  if (d.error) { el.innerHTML = `<p class="small warn-t">⚠ pre-check: ${esc(d.error)}</p>`; return; }
  const rows = [];
  if (d.unfit === null) rows.push(`<li class="muted">${esc(d.unfit_note || 'the fit check is not available')}</li>`);
  else if (d.unfit.length) {
    rows.push(`<li class="bad">⚠ ${plural(d.unfit.length, 'part type fits', 'part types fit')} the box in no turn about Z: ${d.unfit.map((u) => {
      const m = String(u.text || '').match(/\(([^()]*\d[^()]*)\)\s*$/);       // the measure of the fit check's text
      const k = (u.need_mm || []).findIndex((x, i) => x > ((u.room_mm || [])[i] ?? Infinity));
      return `${esc(u.label)}${m ? ` (${esc(m[1])})` : k >= 0 ? ` (${fmt(u.need_mm[k], 0)} > ${fmt(u.room_mm[k], 0)} mm)` : ''}`;
    }).join(', ')}</li>`);
  }
  // parts the packer's own millimetre test lets through, but its grid may not: they can stay unplaced
  if ((d.tight || []).length) rows.push(`<li class="warn-t" title="${esc(d.tight.map((u) => `${u.label}: ${u.text}`).join('\n'))}">⚠ ${plural(d.tight.length, 'part type fits', 'part types fit')} the box only just and may stay unplaced: ${d.tight.map((u) => esc(u.label)).join(', ')}</li>`);
  if (d.material.length) rows.push(`<li class="warn-t" title="${esc(d.material.map((m) => `${m.label}: ${m.text}`).join('\n'))}">⚠ ${plural(d.material.length, 'file says', 'files say')} another material: ${d.material.map((m) => esc(m.label)).join(', ')}</li>`);
  if (d.near_miss.length) rows.push(`<li class="warn-t" title="${esc(d.near_miss.map((m) => `${m.label}: ${m.reason}`).join('\n'))}">⚠ ${plural(d.near_miss.length, 'file looks', 'files look')} like a consumer name but could not be read: ${d.near_miss.map((m) => esc(m.label)).join(', ')}</li>`);
  if (!rows.length) rows.push('<li class="ok-t">✓ every part type fits the box in some turn about Z; no material or file-name warning</li>');
  el.innerHTML = `<h4>Pre-check</h4><ul class="pre-rows">${rows.join('')}</ul>`;
}

/* ================================================================== parts */
const CLASS_LABEL = { long_thin: 'thin & long', plate: 'flat & thin', flat_panel: 'flat panel', cylindrical: 'cylindrical', dense: 'dense',
  hollow: 'hollow', ribbed: 'ribbed', thin_walls: 'thin walls' };
const badges = (p) => {
  const i = p.info || {};
  return [...(i.classes || []).map((c) => `<span class="badge ${c}">${CLASS_LABEL[c] || c}</span>`),
    i.holes ? `<span class="badge holes">${i.holes} hole${i.holes > 1 ? 's' : ''}</span>` : '',
    i.big ? '<span class="badge big">big</span>' : '', i.watertight === false ? '<span class="badge warnb" title="open mesh: volume and wall analysis are approximate">open mesh</span>' : ''].join('');
};
const NEAR_TIP = 'This looks like a consumer file name but could not be read, so the part goes into the shared report. '
  + 'Rename the file to <material>-<First>_<Last>-<order>_<position>-<part>.';
/* the consumer row of a part: its consumer in the table of the build (qty > 0), else Unassigned or null */
function consumerRow(p) {
  const rows = cons.consumers || [], f = p.file || {};
  const key = p.uid in (cons.parts || {}) ? cons.parts[p.uid] : (f.recognised ? f.consumer_key : null);
  return rows.find((r) => (key === null ? isUnassigned(r) : r.key === key)) || null;
}
function consumerChipOf(p) {
  const f = p.file || {}, row = consumerRow(p);
  if (row) return chipHtml(row);
  if (f.recognised) return `<span class="cchip off" title="quantity 0: not in this build"><b class="ccode">·</b><span class="cname">${esc(f.consumer)}</span></span>`;
  return chipHtml(null);
}
/* the colour of a part's card (the dot of its name, its thumbnail), as the 3D view shows the part: its consumer's in
   the Consumers colour mode, else its own. A source colour: partColor() gives the theme's step */
function cardColor(p) {
  if (colorMode !== 'consumers') return p.color;
  const row = consumerRow(p);
  return isUnassigned(row) ? consumerColor(row) : row.color;
}
function partChips(p) {
  const f = p.file || {}, out = [];
  if (f.volume) out.push(`<span class="chip vol" title="volume number (order and position) from the file name">${esc(f.volume)}</span>`);
  const R = p.rules?.R;
  const t = R ? tiltOf(R).tilt_deg : 0;
  out.push(`<span class="chip tilt" title="tilt from the imported orientation (set in the part dialog)">tilt ${fmt(t, t % 1 ? 1 : 0)}°</span>`);
  if (p._counts) {
    const c = p._counts;
    // the quick rating leaves the slow rules open (O-XSEC): their count is shown, the part dialog rates them
    const open = c.pending ? `, ${c.pending} rated in the part dialog (Orient)` : '';
    out.push(`<span class="chip rb" title="rule book in your orientation: ${c.red || 0} red, ${c.yellow || 0} yellow, ${c.green || 0} green${open}">`
      + `<span class="bad">✕ ${c.red || 0}</span> <span class="warn-t">▲ ${c.yellow || 0}</span>${c.pending ? ` <span class="muted">… ${c.pending}</span>` : ''}</span>`);
  }
  const mc = cons.material?.[p.uid];
  if (mc?.status === 'mismatch') {
    out.push(`<span class="chip warnc" title="${esc(mc.text)}">⚠ file: ${esc(mc.family)} · build: ${esc($('material').value)}</span>`);
  }
  if (f.near_miss) out.push(`<span class="chip warnc" title="${esc(NEAR_TIP)}">⚠ name not read: ${esc(f.near_miss)}</span>`);
  if (f.prefix) out.push(`<span class="chip note" title="extra text before the material in the file name; the consumer was read after it">text before the material ignored: ${esc(f.prefix)}</span>`);
  return out.join('');
}

function cardHtml(p) {
  const i = p.info, f = p.file || {};
  return `
      <div class="thumb" title="show in the build view">${p.thumb ? `<img src="${p.thumb}" alt="">` : '<i class="spin"></i>'}</div>
      <div class="pbody">
        <div class="pname"><i class="swatch" style="background:${partColor(cardColor(p))}"></i>${esc(f.recognised ? f.part : p.name)}</div>
        <div class="pcons">${consumerChipOf(p)}</div>
        <div class="pmeta"><span class="nowrap">${i.dims.join(' × ')} mm</span>${i.volume_cm3 ? ` · <span class="nowrap">${i.volume_cm3} cm³</span>` : ''}</div>
        <div class="chips">${partChips(p)}</div>
        <div class="badges">${badges(p)}</div>
      </div>
      <div class="pside">
        <span class="stepper small"><button data-d="-1" aria-label="one less">−</button><input class="qty" type="number" min="0" max="999" value="${p.qty}" aria-label="quantity"><button data-d="1" aria-label="one more">+</button></span>
        <div class="row"><button class="ghost small edit">Orient</button><button class="icon del" title="remove">×</button></div>
      </div>`;
}

/* the cards, under one header per consumer (sorted by code, Unassigned last) or in upload order */
function renderParts() {
  const box = $('parts');
  box.innerHTML = '';
  cardsMode = colorMode;
  $('parts-head').classList.toggle('hidden', parts.length === 0);
  $('parts-empty').classList.toggle('hidden', parts.length > 0);
  $('group-cards').checked = groupCards.get();
  const groups = [];
  if (groupCards.get() && parts.some((p) => !p.loading)) {
    const by = new Map();
    for (const p of parts) {
      const row = p.loading ? null : consumerRow(p), f = p.file || {};
      const k = p.loading ? '~loading' : row ? (isUnassigned(row) ? '~unassigned' : row.key) : (f.recognised ? `~off|${f.consumer_key}` : '~unassigned');
      if (!by.has(k)) by.set(k, { k, row, name: row ? null : f.recognised ? f.consumer : null, parts: [] });
      by.get(k).parts.push(p);
    }
    const rank = (g) => (g.k === '~loading' ? 3e9 : g.k === '~unassigned' ? 2e9 : g.row ? g.row.index : 1e9);
    groups.push(...[...by.values()].sort((a, b) => rank(a) - rank(b) || String(a.name).localeCompare(String(b.name))));
  } else groups.push({ k: '', row: null, parts });
  for (const g of groups) {
    if (g.k && g.k !== '~loading') {
      const h = document.createElement('div');
      const used = g.parts.filter((p) => p.qty > 0), copies = used.reduce((a, p) => a + (+p.qty || 0), 0);
      h.className = 'cgroup';
      h.innerHTML = g.k === '~unassigned'
        ? `<b class="ccode">–</b>${swatchHtml(cons.consumers.find(isUnassigned) || null)}<span class="cname">Unassigned</span><span class="muted">shared report · ${plural(g.parts.length, 'part', 'parts')}, ${plural(copies, 'copy', 'copies')}</span>`
        : g.row ? `<b class="ccode">${esc(g.row.code)}</b>${swatchHtml(g.row)}<span class="cname">${esc(g.row.display)}</span><span class="muted">${plural(g.parts.length, 'part', 'parts')}, ${plural(copies, 'copy', 'copies')}</span>`
          : `<b class="ccode">·</b><span class="cname">${esc(g.name)}</span><span class="muted">quantity 0: not in this build</span>`;
      box.appendChild(h);
    }
    for (const p of g.parts) box.appendChild(partCard(p));
  }
  renderCount();
  renderConsumerSummary();
}
function partCard(p) {
  const el = document.createElement('div');
  p._el = el;
  el.className = 'pcard' + (p.loading ? ' loading' : '') + (currentPreview === p ? ' sel' : '');
  if (p.loading) {
    el.innerHTML = `<div class="thumb">${p.error ? '⚠' : '<i class="spin"></i>'}</div><div class="pbody"><div class="pname">${esc(p.name)}</div>
      <div class="pmeta">${p.error ? esc(p.error) : 'loading &amp; analysing …'}</div></div>
      <div class="pside">${p.error ? '<button class="icon del" title="dismiss">×</button>' : ''}</div>`;
    if (p.error) el.querySelector('.del').onclick = () => { parts = parts.filter((x) => x !== p); renderParts(); };
    return el;
  }
  el.dataset.uid = p.uid;
  el.innerHTML = cardHtml(p);
  const setQty = (v) => { p.qty = Math.max(0, v | 0); el.querySelector('.qty').value = p.qty; renderCount(); saveRules(p).then(refreshConsumers); };
  el.querySelector('.qty').oninput = (e) => { p.qty = Math.max(0, parseInt(e.target.value || '0', 10) || 0); renderCount(); };
  el.querySelector('.qty').onchange = () => saveRules(p).then(refreshConsumers);
  el.querySelectorAll('.stepper button').forEach((b) => (b.onclick = () => setQty(p.qty + +b.dataset.d)));
  el.querySelector('.edit').onclick = () => queueEdit([p]);
  el.querySelector('.del').onclick = () => removePart(p);
  el.querySelector('.thumb').onclick = () => preview(p);
  el.querySelector('.pbody').onclick = () => preview(p);
  el.ondblclick = (e) => { if (!e.target.closest('button, input')) queueEdit([p]); };
  if ((!p.thumb || p._thumbColor !== cardColor(p)) && !p._thumbing) makeThumb(p);   // the old picture stays until then
  return el;
}
$('group-cards').onchange = (e) => { groupCards.set(e.target.checked); renderParts(); };
async function makeThumb(p) {
  p._thumbing = true;
  try {
    const prep = await partGeometry(p.uid), col = cardColor(p);
    p.thumb = await thumbs.render(prep, col, p.rules?.R);
    p._thumbColor = col;
    const img = p._el?.querySelector('.thumb');
    if (img) img.innerHTML = `<img src="${p.thumb}" alt="">`;
  } catch { /* thumbnail is optional */ }
  p._thumbing = false;
  if (p.thumb && p._thumbColor !== cardColor(p) && parts.includes(p)) makeThumb(p);   // the colour mode changed meanwhile
}
function renderCount() {
  const total = parts.reduce((a, p) => a + (p.loading ? 0 : +p.qty || 0), 0), n = parts.filter((p) => !p.loading).length;
  $('parts-count').textContent = n ? `· ${n} types, ${total} pcs` : '';
  $('step-parts-n').textContent = n ? total : '';
  syncNav();
}
/* the consumers of the Parts step: every distinct consumer with its files and copies, the notes of the table (other
   spellings, a name with several order numbers) and the names not read */
function renderConsumerSummary() {
  const el = $('consumer-sum'), rows = cons.consumers || [];
  el.classList.toggle('hidden', !rows.length);
  if (!rows.length) { el.innerHTML = ''; return; }
  const used = parts.filter((p) => !p.loading && p.qty > 0);
  const files = (r) => used.filter((p) => r.templates.includes(p.uid));
  const near = parts.filter((p) => !p.loading && p.file?.near_miss).length;
  el.innerHTML = `<div class="row between"><h4>Consumers <span class="muted">${plural(rows.filter((r) => !isUnassigned(r)).length, 'consumer', 'consumers')}</span></h4></div>`
    + `<ul class="clist">${rows.map((r) => { const fs = files(r); return `<li>${chipHtml(r)}<span class="muted">${plural(fs.length, 'file', 'files')}, `
      + `${plural(fs.reduce((a, p) => a + (+p.qty || 0), 0), 'copy', 'copies')}</span></li>`; }).join('')}</ul>`
    + `${(cons.notes || []).map((n) => `<p class="hint small">${esc(n)}</p>`).join('')}`
    + `${near ? `<p class="hint small warn-t" title="${esc(NEAR_TIP)}">⚠ ${plural(near, 'file looks', 'files look')} like a consumer name but could not be read: shared report</p>` : ''}`
    + `${cons.legend_note ? `<p class="hint small">${esc(cons.legend_note)}</p>` : ''}`;
}
/* GET /api/consumers: the consumer table of the parts with a quantity > 0 and the material check of every part */
let consSeq = 0;
async function refreshConsumers() {
  const n = ++consSeq;
  try {
    const d = await api(`/api/consumers?material=${encodeURIComponent($('material').value)}&material_check=${materialCheck()}`);
    if (n !== consSeq) return;
    cons = d;
  } catch { return; }
  defaultColorMode(); syncTools();
  renderParts();
  if (step === 'parts') recolorView();
  if (step === 'run') { renderJobSummary(); checkBuildId(); }
  refreshCounts();
}
/* the rule-book counts of every card: the quick rating (full=0) of the part in its orientation, one part at a time */
let countsBusy = false;
async function refreshCounts() {
  if (countsBusy || !CFG.rulebook_panel) return;
  countsBusy = true;
  try {
    for (;;) {
      const sq = JSON.stringify(gatherSettings());
      const p = parts.find((x) => !x.loading && x._countsKey !== `${JSON.stringify(x.rules?.R || null)}|${sq}`);
      if (!p) break;
      p._countsKey = `${JSON.stringify(p.rules?.R || null)}|${sq}`;
      try {
        const R = p.rules?.R || [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
        const d = await api(`/api/part/${p.uid}/rulebook?R=${rq(R)}&full=0&settings=${encodeURIComponent(sq)}`);
        p._counts = d.counts || null;
      } catch (e) { p._counts = null; if (e.status === 501) { CFG.rulebook_panel = false; break; } }
      const c = p._el?.querySelector('.chips');
      if (c) c.innerHTML = partChips(p);
    }
  } finally { countsBusy = false; }
}
async function saveRules(p) {
  try { await api(`/api/part/${p.uid}/rules`, { body: { ...p.rules, qty: p.qty } }); } catch { /* offline */ }
}
async function removePart(p) {
  try { await api(`/api/part/${p.uid}`, { method: 'DELETE' }); } catch { /* already gone */ }
  parts = parts.filter((x) => x !== p); forgetGeometry(p.uid);
  if (currentPreview === p) { currentPreview = null; viewSeq++; if (view.content.userData.kind === 'preview') { view.setContent(null); setLabel(''); } }
  renderParts(); refreshConsumers();
}
$('clear-parts').onclick = async () => {
  const old = [...parts];                  // a file dropped while these are removed stays in the list
  for (const p of old) if (p.uid) await removePart(p);
  parts = parts.filter((p) => !old.includes(p)); renderParts(); refreshConsumers();
};

/* the part dialog one part after the other: new uploads (with "part 2 of 5"), or one part from its card. Apply ends
   the round, "Apply & next part" goes on (after the last queued part: the next card) */
let editQueue = [], editing = false;
function queueEdit(list) {
  for (const p of list) if (!editQueue.includes(p)) editQueue.push(p);
  runQueue();
}
function nextPart(p, queue) {
  if (queue && editQueue.length) return editQueue[0];
  const ok = parts.filter((x) => !x.loading && x.uid);
  if (ok.length < 2) return null;
  return ok[(ok.indexOf(p) + 1) % ok.length];
}
async function runQueue() {
  if (editing) return;
  editing = true;
  let n = editQueue.length, k = 0;
  while (editQueue.length) {
    const p = editQueue.shift();
    if (!parts.includes(p) || p.loading) continue;
    k += 1; n = Math.max(n, k + editQueue.length);
    const how = await editPart(p, { queue: n > 1 ? [k, n] : null });
    if (how === 'apply' || how === 'next') {
      await saveRules(p); p.thumb = null; p._countsKey = null;
      renderParts(); refreshConsumers(); preview(p);
    }
    if (how === 'next' && !editQueue.length) { const q = nextPart(p, null); if (q) { editQueue.push(q); n = 0; k = 0; } }   // the next card: no round count
    if (how !== 'next') editQueue = [];
  }
  editing = false;
}

/* a part in your orientation in the middle of the box (the 'eye' of v2) */
async function preview(p, keepView) {
  if (p.loading) return;
  $('density-label').classList.add('hidden');
  if (step === 'room' || step === 'result') setStep('parts');
  if (currentPreview !== p || view.content.userData.kind !== 'preview') keepView = false;
  currentPreview = p;
  document.querySelectorAll('.pcard.sel').forEach((e) => e.classList.remove('sel')); p._el?.classList.add('sel');
  if (colorMode === 'issues' && step === 'parts') return showPartIssues(p, keepView);
  legend.hide();
  const [X, Y] = boxDims();
  const url = `/api/part/${p.uid}/glb?${previewQuery(p)}`;
  setLabel(`<b>${esc(p.name)}</b> — loading …`);
  try {
    const res = await view.loadModel(url, { offset: [X / 2, Y / 2, 0], kind: 'preview', isCurrent: viewTicket() });
    if (!res || currentPreview !== p) return;
    const { r } = res;
    const ext = JSON.parse(r.headers.get('X-Extents') || '[]'), pen = +r.headers.get('X-HP-Penalty');
    const t = tiltOf(p.rules?.R || [[1, 0, 0], [0, 1, 0], [0, 0, 1]]);
    setLabel(`<b>${esc(p.name)}</b> — your orientation (${esc(t.text[0].toLowerCase())}; the packer turns it about Z only) · ${ext.join(' × ')} mm<br>`
      + `penalty <b>${pen.toFixed(2)}</b> (${penaltyWord(pen)}) · Orient on the card opens the rings and the rule book`);
    recolorView();
    if (!keepView) view.setView(view.curView);
  } catch (err) { setLabel('⚠ ' + esc(err.message)); }
}

async function uploadFiles(files) {
  if (step !== 'parts') setStep('parts');
  const fresh = [];
  for (const f of files) {
    const ph = { name: f.name, loading: true };
    parts.push(ph); renderParts();
    try {
      if (CFG.upload_cap && f.size > CFG.upload_cap) throw new Error(`${f.name}: too large (${(f.size / 1e6).toFixed(0)} MB, at most ${(CFG.upload_cap / 1e6).toFixed(0)} MB)`);
      const data = await api('/api/upload?name=' + encodeURIComponent(f.name), { body: f });
      parts.splice(parts.indexOf(ph), 1, ...data);
      fresh.push(...data);
      renderParts();
    } catch (e) { ph.error = e.message; renderParts(); }
  }
  await refreshConsumers();
  if (fresh.length) queueEdit(fresh);
}
const drop = $('drop');
drop.onclick = () => $('file').click();
drop.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') $('file').click(); };
$('file').onchange = (e) => { uploadFiles([...e.target.files]); e.target.value = ''; };
['dragenter', 'dragover'].forEach((ev) => document.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add('over'); }));
['dragleave', 'drop'].forEach((ev) => document.addEventListener(ev, (e) => { e.preventDefault(); if (ev === 'drop' || e.target === drop) drop.classList.remove('over'); }));
document.addEventListener('drop', (e) => { if (e.dataTransfer?.files?.length) uploadFiles([...e.dataTransfer.files]); });

/* ================================================================== packing job and build room */
function pill(text, cls) { const el = $('status-pill'); el.textContent = text; el.title = text; el.className = 'pill ' + (cls || ''); }
let logLen = 0, placeT0 = null, frameTimer = null, jobTemplates = [];

/* Execute: the Build ID checked, then a warning (never a block) when part types fit the box in no turn about Z */
async function execute() {
  if (job || starting) return;
  if (!checkBuildId()) { $('build-id').focus(); pill('check the build ID', 'err'); return; }
  await refreshPrecheck();
  const unfit = precheck?.unfit || [];
  if (unfit.length) {
    const copies = unfit.reduce((a, u) => a + (+u.copies || 0), 0);
    if (!window.confirm(`${plural(unfit.length, 'part type', 'part types')} (${plural(copies, 'copy', 'copies')}) do not fit the box in any turn about Z and will not be placed. Pack the rest?`)) return;
  }
  const buildId = $('build-id').value.trim();
  const payload = {
    settings: gatherSettings(), mesh_in_step: $('meshstep').value, name: buildId,
    meta: { build_id: buildId, printer: printerName(), material_check: materialCheck(), company: $('company').value.trim() },
    parts: parts.filter((p) => !p.loading && p.qty > 0).map((p) => ({ rules: p.rules, uid: p.uid, qty: p.qty })),
  };
  let d;
  starting = true; syncNav();                         // the request is on its way: a double click sends no second one
  try { d = await api('/api/pack', { body: payload }); } catch (e) {
    // a refused build ID: the full text goes under the field (a long pill would cover the step bar)
    if (/build ID/i.test(e.message)) {
      $('build-id-msg').className = 'hint small bad'; $('build-id-msg').textContent = e.message;
      $('build-id').focus(); pill('build ID refused', 'err');
    } else pill(e.message, 'err');
    return;
  } finally { starting = false; syncNav(); }
  buildIdTouched = false;                              // the next run gets a new default
  startJob(d.id, d.frames_supported);
}
/* the build-room colour of a template (motion): its consumer's colour in the Consumers mode, else its part colour */
function motionColor(key) {
  if (colorMode === 'consumers') {
    const res = lastResult && motionJob === lastResult.id ? lastResult.s : null;
    const t = res ? (res.templates || []).find((x) => x.key === key) : null;
    const ck = t ? t.consumer : key in (cons.parts || {}) ? cons.parts[key] : undefined;
    if (ck !== undefined && !t?.cage) {
      const row = rowByKey(res ? res.consumers : cons.consumers).get(ck ?? null);
      if (row) return consumerColor(row);
    }
  }
  return motionColors[key] || '#8fa3bf';
}
function startJob(id, framesSupported) {
  job = { id, frames: [], fnext: 0, supported: framesSupported, t0: performance.now(), last: null, fails: 0 };
  logLen = 0; placeT0 = null; $('log').textContent = '';
  stopReplay(); motion.forget(); motionJob = id; motionColors = {};
  $('density-label').classList.add('hidden'); setLabel('');
  view.section.pinned = false; view.section.temp = null; view.applySection();
  pill('packing …', 'run');
  setStep('room');
  renderStages(null); renderRoom(null);
  poll(); pollFrames();
}
function cancelJob() { if (job) api(`/api/job/${job.id}/cancel`, { method: 'POST' }).catch(() => {}); pill('cancelling …', 'run'); }
$('cancel').onclick = cancelJob;
$('motion-on').checked = store.get('motion', true);
$('motion-on').onchange = (e) => { store.set('motion', e.target.checked); motion.animate = e.target.checked; };
motion.animate = $('motion-on').checked;

async function poll() {
  if (!job) return;
  const j = job;
  let d;
  try { d = await api(`/api/job/${j.id}?since=${logLen}`); } catch (e) {
    if (job !== j) return;
    if (e.status === 404) {                         // knapsack was restarted (or another window took the port over)
      job = null; clearTimeout(frameTimer); pill('job lost', 'err');
      $('room-note').innerHTML = '<span class="bad">⚠ the server no longer knows this job (knapsack restarted?)</span> – press Execute to pack again.';
      syncNav(); return;
    }
    if (++j.fails === 3) pill('knapsack does not answer – retrying …', 'err');
    setTimeout(poll, 1500); return;                 // one failed request must not stop the polling
  }
  if (job !== j) return;
  if (j.fails) { if (j.fails >= 3) pill('packing …', 'run'); j.fails = 0; }
  if (d.log?.length) { $('log').textContent += d.log.join('\n') + '\n'; logLen = d.log_len; $('log').scrollTop = 1e9; }
  if (d.templates?.length) { jobTemplates = d.templates; d.templates.forEach((t) => (motionColors[t.key] = t.color)); }
  j.last = d;
  renderRoom(d);
  if (d.status === 'running') { setTimeout(poll, 700); return; }
  await pollFrames(true);
  job = null; clearTimeout(frameTimer);
  if (d.status === 'done') {
    pill('done', 'done');
    if (j.frames.length) lastFrames = { id: j.id, frames: j.frames };
    showResult(j.id, d.summary, true);
  } else if (d.status === 'cancelled') { pill('cancelled', ''); $('room-note').textContent = 'The job was cancelled.'; syncNav(); }
  else { pill('error', 'err'); $('room-note').innerHTML = `<span class="bad">⚠ ${esc(d.error || 'error')}</span> (see the log)`; syncNav(); }
}

/* frames: live part motion (only if the engine sends frames: DESIGN 3.8) */
let lastFrames = null;
async function pollFrames(final) {
  const j = job;
  if (!j || j.supported === false) return;
  clearTimeout(frameTimer);
  try {
    let more = true;
    while (more) {
      const d = await api(`/api/job/${j.id}/frames?since=${j.fnext}`);
      if (job !== j) return;
      j.supported = d.supported;
      for (const f of d.frames) { j.frames.push(f); motion.apply(f); }
      j.fnext = d.next; more = d.more;
    }
    if (j.frames.length) renderRoom(j.last);
  } catch { /* retried below */ }
  if (!final && job === j && j.supported !== false) frameTimer = setTimeout(() => pollFrames(), motion.animate ? 300 : 1500);
}

function stageOf(d) {
  const f = job?.frames?.[job.frames.length - 1];
  const s = d?.progress?.stage || f?.stage || 'placing';
  return STAGE_ALIAS[s] || s;
}
function renderStages(d) {
  const cur = d ? stageOf(d) : 'placing', idx = STAGES.findIndex(([k]) => k === cur);
  $('stages').innerHTML = STAGES.map(([k, t], i) => `<li class="${i < idx ? 'done' : i === idx ? 'on' : ''}">${esc(t)}</li>`).join('');
  $('hud-stage').textContent = (STAGES.find(([k]) => k === cur) || [0, cur])[1];
}
function progressText(d) {
  const pr = d?.progress || {}, el = d?.elapsed || 0;
  let frac = 0, txt = '', left = null;
  if (pr.stage === 'cage') txt = `building the small-parts cage (${pr.part})`;
  else if (pr.stage === 'orienting') txt = `orientations · ${(pr.index ?? 0) + 1}/${pr.total ?? '?'}${pr.part ? ` · ${pr.part}` : ''}`;
  else if (pr.stage === 'scarcity') txt = 'compact pre-pack: is the build volume scarce?';
  else if (pr.stage === 'placing') {
    const done = pr.done ?? pr.index, total = pr.total_all ?? pr.total;
    frac = total ? done / total : 0;
    if (!placeT0 && done > 0) placeT0 = { t: el, n: done };
    if (placeT0 && done - placeT0.n >= 2) left = (total - done) * ((el - placeT0.t) / (done - placeT0.n)) + (pr.estimate_s ? Math.max(0, pr.estimate_s * 0.15) : 10);
    else if (pr.estimate_s) left = Math.max(5, pr.estimate_s - el);
    txt = `placing · ${done ?? 0}/${total ?? '?'} parts${pr.part ? ` · ${pr.part}` : ''}`;
    frac *= 0.6;
  } else if (pr.stage === 'optimizing') {
    frac = 0.6 + 0.2 * Math.min(1, (pr.elapsed_s || 0) / (pr.budget_s || 60));
    left = Math.max(2, (pr.budget_s || 60) - (pr.elapsed_s || 0)) + 20;
    txt = `global optimizer${pr.evaluations ? ` · ${pr.evaluations} layouts tried` : ''}`;
  } else if (pr.stage === 'compaction') {
    frac = 0.8 + 0.08 * Math.min(1, (pr.elapsed_s || 0) / (pr.budget_s || 30));
    left = Math.max(2, (pr.budget_s || 30) - (pr.elapsed_s || 0)) + 15;
    txt = `compaction${pr.height_mm != null ? ` · build height ${fmt(pr.height0_mm, 0)} → ${fmt(pr.height_mm, 0)} mm` : ''}`;
  } else if (pr.stage === 'cross-section') {
    frac = 0.88 + 0.08 * Math.min(1, (pr.elapsed_s || 0) / (pr.budget_s || 30));
    left = Math.max(2, (pr.budget_s || 30) - (pr.elapsed_s || 0)) + 3;
    txt = `cross-section optimizer${pr.total ? ` · ${(pr.index ?? 0) + 1}/${pr.total}` : ''}`;
  } else if (pr.stage === 'writing' || pr.stage === 'final') { frac = 0.99; left = 3; txt = 'final check, 3D view and report'; }
  else txt = pr.stage ? esc(pr.stage) : 'starting …';
  if (left !== null) frac = Math.max(frac, el / (el + left));
  return { frac: Math.min(frac, 0.995), txt: `${txt} · ${mmss(el)} elapsed${left !== null ? ` · ≈ ${mmss(left)} left` : ''}` };
}
function renderRoom(d) {
  renderStages(d);
  const { frac, txt } = progressText(d);
  $('room-hud').querySelector('.bar div').style.width = `${Math.round(frac * 100)}%`;
  $('nav-next').style.setProperty('--p', `${Math.round(frac * 100)}%`);       // the green fill of Execute while packing
  $('hud-text').textContent = txt;
  if (job) pill(`packing ${Math.round(frac * 100)} %`, 'run');
  const best = motion.best || {}, frames = job?.frames || [];
  const placed = best.placed ?? d?.progress?.done ?? null;
  $('room-stats').innerHTML = [[placed ?? '–', 'placed'], [best.height_mm != null ? `${fmt(best.height_mm, 0)} mm` : '–', 'build height'],
    [best.J != null ? fmt(best.J, 1) : '–', 'objective J']].map(([b, t]) => `<div class="stat"><b>${b}</b><span>${t}</span></div>`).join('');
  const pts = frames.filter((f) => f.best?.J != null).map((f) => [f.t, f.best.J]);
  $('room-spark').innerHTML = pts.length > 1 ? `<div class="muted small">best objective J over time</div>${sparkline(pts, { label: 'best objective over time' })}` : '';
  $('room-note').innerHTML = job && job.supported === false
    ? 'This engine sends no part motion (frames): the build appears when packing is done.'
    : frames.length ? `${frames.length} frames · ${motion.count} parts in view` : 'Waiting for the first placements …';
}

/* ================================================================== result */
const REPORTS = { pdf: 'operator report', parts: 'part reports', measure: 'measurement sheet', consumers: 'consumer reports' };
const available = (kind) => (kind === 'consumers' ? CFG.consumer_reports : kind === 'pdf' ? CFG.pdf : CFG.parts_report);
/* the consumers that get a report: every row of summary.consumers with a placed copy */
const reportRows = (s) => (s.consumers || []).filter((r) => (r.copies_placed ?? 1) > 0);
async function exportFile(id, kind, btn) {
  const label = btn.textContent;
  $('dl-err').textContent = '';
  if (REPORTS[kind] && !available(kind)) {               // the server answers 501: say it without the request
    $('dl-err').textContent = `⚠ ${REPORTS[kind]} not available: the report module is not installed next to knapsack.`;
    return;
  }
  const n = kind === 'consumers' ? reportRows(lastResult?.s || {}).length : 0;
  btn.disabled = true;
  btn.textContent = kind === 'consumers' ? `Writing ${plural(n, 'consumer report', 'consumer reports')} (about ${Math.max(3, 3 * n)} s) …`
    : `generating ${REPORTS[kind] || kind.toUpperCase()} …`;
  try {
    const d = await api(`/api/job/${id}/export/${kind}`, { method: 'POST' });
    if (lastResult?.s?.files) lastResult.s.files[kind] = d.url;
    if (lastResult?.s?.files && (kind === 'parts' || kind === 'measure')) {     // written together
      lastResult.s.files.parts = `/api/job/${id}/file/parts`; lastResult.s.files.measure = `/api/job/${id}/file/measure`;
    }
    if (kind === 'consumers' && lastResult?.id === id) { lastResult.s.consumer_reports = { n: d.n, files: d.files || [], skipped: d.skipped || [] }; renderConsumers(id, lastResult.s); }
    const a = document.createElement('a'); a.href = d.url; a.download = ''; document.body.appendChild(a); a.click(); a.remove();
    btn.textContent = label.replace(' ⇣', '') + (d.seconds ? ` ✓ ${d.seconds}s` : ' ✓');
    // the report was written, but a step or section of it failed and is missing
    if ((d.incomplete || []).length) $('dl-err').textContent = `⚠ ${REPORTS[kind] || kind} written without: ${d.incomplete.join(', ')} (they failed, see the log).`;
  } catch (e) { btn.textContent = label; $('dl-err').textContent = `⚠ ${e.message}`; }
  btn.disabled = false;
}
const HP_PENALTY_HELP = 'HP penalty = how far a part orientation is from the rule-book ideal (0 = ideal): the weighted sum of the rule terms. '
  + '< 0.3 very good, 0.3–1 compromise, > 1 rules clearly violated. In knapsack 7 you set the orientation; the packer only turns it about Z.';
const DENSITY_HELP = 'Packing density = part volume / (box floor area × used build height). Targets: HP56 8–12 % (dense / mechanical 8–10 %); > 20 % strongly discouraged (HP56 p16, K5).';

function showDensityLabel(s) {
  const el = $('density-label'), d = s.density;
  if (!d || !s.placed) { el.classList.add('hidden'); return; }
  const lt = d.thirds_share ? `<span>lower third <b>${Math.round(100 * d.thirds_share[0])} %</b> of the part volume</span>` : '';
  el.innerHTML = `<div class="dl-main"><small>Packing density</small><b>${(100 * d.used).toFixed(1)} %</b></div>`
    + `<div class="dl-sub"><span>${(100 * d.box).toFixed(1)} % of the full box</span><span>height <b>${fmt(s.used_height_mm, 0)} mm</b> of ${fmt(s.settings.box[2], 0)}</span>${lt}</div>`;
  el.title = DENSITY_HELP;
  el.classList.remove('hidden');
}

async function showResult(id, s, go) {
  lastResult = { id, s };
  $('result-empty').classList.add('hidden'); $('result-body').classList.remove('hidden');
  $('res-name').textContent = s.build?.id || id;
  renderPanels(s);
  renderDownloads(id, s);
  renderConsumers(id, s);
  $('res-log').textContent = $('log').textContent;
  replayFrames = lastFrames?.id === id ? lastFrames.frames.length : s._frames || 0;
  $('replay-note').textContent = replayFrames ? `${replayFrames} frames recorded: replay how the engine placed and moved the parts.` : 'No part motion was recorded for this job (the engine sends no frames).';
  $('replay-btn').disabled = !replayFrames;
  if (!colorChosen) colorMode = hasNamed(s.consumers) ? 'consumers' : 'parts';
  syncNav();
  if (go) setStep('result');
  else if (step === 'result') await loadResultModel();
}
let replayFrames = 0;
/* the HP penalty of the placed copies (the cage aside): mean and highest, from the rows of the summary, which hold the
   penalty of each copy's final pose. The engine's own s.mean_hp_penalty is 0 for parts the operator oriented. */
function hpPenaltyOf(s) {
  const v = (s.parts || []).filter((r) => r.placed !== false && r.source !== CFG.cage_source && r.hp_penalty !== null && r.hp_penalty !== ''
    && Number.isFinite(+r.hp_penalty)).map((r) => +r.hp_penalty);
  return v.length ? { mean: v.reduce((x, y) => x + y, 0) / v.length, max: Math.max(...v) } : null;
}
/* the figures of the result panel */
function renderPanels(s) {
  const J = s.objective?.J, hp = hpPenaltyOf(s);
  const st = [[`${s.placed}/${s.requested}`, 'parts placed'], [`${fmt(s.used_height_mm, 0)} mm`, 'used height'],
    [`${((s.density?.used ?? s.fill_ratio) * 100).toFixed(1)} %`, 'packing density', DENSITY_HELP],
    [`${fmt(s.min_gap_mm, 1)} mm`, 'smallest gap'], [fmt(hp ? hp.mean : s.mean_hp_penalty, 2), `mean HP penalty${hp ? ` (max ${fmt(hp.max, 2)})` : ''}`,
      `${HP_PENALTY_HELP}${hp ? ' Mean and highest value over the placed copies, each in its final pose.' : ''}`],
    J != null ? [fmt(J, 1), 'objective J', 'holistic objective of the layout (DESIGN 3.4), lower is better: J = J0 (1000 per part that did not fit) '
      + '+ J1 (your part requirements in units of 200 / 500) + Js (every soft term, compressed below 150)'] : [`${s.runtime_s}s`, 'run time']];
  if (J != null) st.push([`${s.runtime_s}s`, 'run time']);
  $('stats').innerHTML = st.map(([b, t, tip]) => `<div class="stat" ${tip ? `title="${esc(tip)}"` : ''}><b>${b}</b><span>${t}${tip ? ' ⓘ' : ''}</span></div>`).join('');
  const un = $('unplaced');
  if (s.unplaced?.length) {
    // the part types short of copies, by consumer code and part name (the file name in the tooltip)
    const tl = new Map((s.templates || []).map((t) => [t.name, t])), byKey = rowByKey(s.consumers);
    const pp = (s.per_part || []).filter((x) => x.placed < x.requested).map((x) => {
      const t = tl.get(x.name), c = t ? byKey.get(t.consumer ?? null) : null;
      return `<li class="short" title="${esc(t?.source || x.name)}"><b class="ccode">${esc(c?.code || UNASSIGNED_CODE)}</b> `
        + `<b>${esc(t?.part_label || x.name)}</b> ${x.placed} / ${x.requested} placed</li>`;
    }).join('');
    un.innerHTML = `<b>Not everything fits:</b> ${s.placed} of ${s.requested} parts are in the box, ${s.unplaced.length} did not fit.`
      + `<ul class="fitlist">${pp}</ul>`;
    un.classList.remove('hidden');
  } else un.classList.add('hidden');
  // density against the HP56 targets (K5)
  const strict = (s.parts || []).some((r) => /dense/.test(r.classes || ''));
  $('density').innerHTML = s.density ? `${densityGauge(s.density.used, strict)}
    <p class="muted small">${(100 * s.density.used).toFixed(1)} % of the used height (${(100 * s.density.box).toFixed(1)} % of the full box). HP56 target ${strict ? '8–10 % (dense parts in the job)' : '8–12 %'}.</p>` : '<p class="muted">–</p>';
  renderCS(s);
  renderObjective(s);
  renderGroups(s);
  renderNesting(s);
  renderConflicts(s);
  $('advice').innerHTML = (s.advice || []).map((a) => `<li>${esc(a).replace(/^(CONFLICT[^:]*:)/, '<b class="bad">$1</b>')}</li>`).join('') || '<li class="muted">–</li>';
  // the labels over the view belong to the result model: not over an empty box after a reload (the app opens on
  // another step; loadResultModel sets them when the result is shown)
  if (view.content.userData.kind === 'result') { showDensityLabel(s); setLabel(resultLabel(s)); }
}
const resultLabel = (s) => `<b>Result ${esc(s.build?.id || '')}</b> — ${s.placed}/${s.requested} parts · min gap ${fmt(s.min_gap_mm, 1)} mm · height ${fmt(s.used_height_mm, 0)} mm${(s.consumers || []).length ? ` · ${plural((s.consumers || []).filter((r) => !isUnassigned(r)).length, 'consumer', 'consumers')}` : ''}`;
/* downloads: STEP / 3MF / PNG / the reports are made when pressed; the 3D view file and the report tables are ready */
function renderDownloads(id, s) {
  const f = s.files || {};
  const links = [['step', 'STEP assembly', true, 1], ['3mf', '3MF', false, 1], ['glb', '3D view (GLB)'], ['png', 'preview PNG', false, 1],
    ['pdf', 'Operator report (PDF)', true, 1], ['parts', 'Part reports (PDF)', false, 1], ['measure', 'Measurement sheet (CSV)', false, 1],
    ['consumers', 'Consumer reports (ZIP)', true, 1, 'one PDF per consumer, <build>_<consumer>.pdf'], ['csv', 'report CSV'], ['json', 'report JSON']];
  $('downloads').innerHTML = `<div class="dls">${links.map(([k, t, main, lazy, tip]) => (lazy
    ? `<button class="dl ${main ? 'main' : ''}" data-k="${k}" title="${esc(tip ? `${tip} · ` : '')}${f[k] ? 'download' : 'generated when pressed'}">${t}${f[k] ? '' : ' ⇣'}</button>`
    : (f[k] ? `<a class="dl" href="/api/job/${id}/file/${k}"${k === 'glb' ? ` download="${esc((s.build?.id || 'build') + '_view.glb')}"` : ''}>${t}</a>` : ''))).join('')}</div>`
    + '<p class="hint small">Consumer reports: one PDF per consumer with only that consumer\'s parts, named &lt;build&gt;_&lt;consumer&gt;.pdf; files without a consumer name share one report.</p>'
    + '<div id="dl-err" class="bad small" role="status"></div>';
  $('downloads').querySelectorAll('button.dl').forEach((b) => (b.onclick = () => exportFile(id, b.dataset.k, b)));
}
/* the Consumers card: code, name, copies placed / requested, issues, and the PDF of each once the zip is written. A
   consumer whose report was not written shows the writer's reason: a short one in its row, a long one (the privacy
   check's) in a line under the table */
const longReason = (r) => String(r?.reason || '').length > 30;
function renderConsumers(id, s) {
  const rows = s.consumers || [], rep = s.consumer_reports || null;
  $('cons-card').classList.toggle('hidden', !rows.length);
  if (!rows.length) return;
  const pdf = new Map((rep?.files || []).map((r) => [String(r.i), r]));
  const skipped = new Map((rep?.skipped || []).map((r) => [r.code, r]));
  const issues = (r) => {
    const mine = (s.parts || []).filter((x) => (x.consumer ?? null) === (r.key ?? null));
    const notPlaced = mine.filter((x) => x.placed === false).length, bad = mine.filter((x) => x.placed !== false && +x.hp_penalty > 1).length;
    return { n: notPlaced + bad, title: `${notPlaced} not placed, ${bad} with an HP penalty above 1 (rules clearly violated)` };
  };
  $('cons-n').textContent = `${plural(rows.filter((r) => !isUnassigned(r)).length, 'consumer', 'consumers')}${rep ? ` · ${plural(rep.n || 0, 'report', 'reports')} written` : ''}`;
  $('cons-list').innerHTML = `<table class="tbl ctab"><tr><th>consumer</th><th>copies</th><th>issues</th><th>report</th></tr>${rows.map((r, i) => {
    const key = isUnassigned(r) ? 'u' : String(i), file = pdf.get(key), sk = skipped.get(r.code), is = issues(r);
    const link = file ? `<a href="/api/job/${id}/consumer/${key}.pdf" target="_blank" rel="noopener">PDF</a>`
      : sk ? `<span class="bad" title="${esc(sk.reason || '')}">✕ ${esc(longReason(sk) ? 'not written' : sk.reason || 'not written')}</span>` : '<span class="muted">after the zip</span>';
    return `<tr><td>${chipHtml(r)}</td><td class="num">${r.copies_placed ?? '–'} / ${r.copies_requested ?? '–'}</td>`
      + `<td class="num" title="${esc(is.title)}">${is.n ? `<span class="warn-t">${is.n}</span>` : '0'}</td><td>${link}</td></tr>`;
  }).join('')}</table>${(rep?.skipped || []).filter(longReason).map((r) => `<p class="bad small cons-skip">✕ <b>${esc(r.code || '')}</b> ${esc(r.display || '')}: ${esc(r.reason)}</p>`).join('')}`
    + `${legendNote(rows) ? `<p class="hint small">${esc(legendNote(rows))}</p>` : ''}`;
}
let loadedResult = null;
async function loadResultModel() {
  if (!lastResult) return;
  legend.hide();
  const { id } = lastResult;
  motion.detach(); loadedResult = id;
  try {
    if (!await view.loadModel(`/api/job/${id}/file/glb`, { kind: 'result', isCurrent: viewTicket() })) return;
    const s = lastResult.s;
    setLabel(resultLabel(s));
    showDensityLabel(s);
    recolorView();
    requestAnimationFrame(() => view.setView(['top', 'front', 'side'].includes(view.curView) ? view.curView : 'iso'));
  } catch (e) { setLabel('⚠ ' + esc(e.message)); }
}

function renderCS(s) {
  const cs = s.cross_section;
  $('cs-card').classList.toggle('hidden', !cs?.after);
  chartCtl = null;
  if (!cs?.after) return;
  const mb = cs.metrics_before, ma = cs.metrics_after;
  chartCtl = fusedAreaChart($('cs-chart'), cs, s, {
    onHover: (z) => { if (view.content.userData.kind === 'result') { view.section.temp = z; view.applySection(); } },
    onPin: (z) => { if (view.content.userData.kind !== 'result') return; view.section.h = z; view.section.temp = null; toggleSection(true); },
  });
  const jc = chartCtl.jc;
  const tile = (b, label, cls = '') => `<div class="stat ${cls}"><b>${b}</b><span>${label}</span></div>`;
  const j = s.jumps || {}, ends = j.onset_max != null && j.finish_max != null, endLim = j.limit_finish ?? 1;
  $('cs-metrics').innerHTML = tile(`${Math.round(100 * jc.max1)} %`, `largest change within 1 mm · limit ${Math.round(100 * jc.L1)} %`, jc.max1 > jc.L1 ? 'badt' : 'okt')
    + tile(`${Math.round(100 * jc.max5)} %`, `largest change per 5 mm · limit ${Math.round(100 * jc.L5)} %`, jc.max5 > jc.L5 ? 'badt' : 'okt')
    + tile(`${ma ? fmt(ma.peak_cm2, 0) : '–'} cm²`, `peak fused area${jc.ref ? ` · limit ${fmt(jc.PX, 2)}× the reference ${fmt(jc.ref, 0)} cm²` : ''}`,
      j.peak_max != null ? (j.peak_max > jc.PX ? 'badt' : 'okt') : '')
    + (ends ? tile(`${fmt(Math.max(j.onset_max, j.finish_max), 1)}×`, `start ${fmt(j.onset_max, 1)}× · end ${fmt(j.finish_max, 1)}× the reference area (first / last 3 mm) · limit ${fmt(endLim, 1)}×`,
      Math.max(j.onset_max, j.finish_max) > endLim ? 'badt' : 'okt') : '')
    + `<div class="vlist">${jc.viol.length ? `<b class="bad">⚠ ${jc.viol.length} violation${jc.viol.length > 1 ? 's' : ''} of the fused-area limits</b><ul>${jc.viol.slice(0, 6).map((v) => `<li>${esc(violText(v))}</li>`).join('')}${jc.viol.length > 6 ? `<li>… ${jc.viol.length - 6} more</li>` : ''}</ul>`
      : '<span class="ok">✓ within the fused-area limits</span>'}<div class="muted small">limits: knapsack defaults, HP gives no number (K24)${jc.taper.length ? '; jumps against the empty powder below and above the build are judged by the first / last 3 mm instead (K25)' : ''}</div>${mb ? `<div class="muted small">optimizer: largest jump ${fmt(mb.max_jump_cm2, 0)} → ${fmt(ma.max_jump_cm2, 0)} cm² in ${cs.runtime_s ?? '–'} s · height limit ${fmt(cs.height_limit_mm, 0)} mm</div>` : ''}</div>`;
  const lb = esc(cs.before_label || 'after packing'), la = esc(cs.after_label || 'after optimizer');
  $('cs-legend').innerHTML = (mb ? `<span><i class="base"></i>${lb}</span><span><i class="now"></i>${la}</span>` : '<span><i class="now"></i>fused area</span>')
    + '<span><i class="r1"></i>change / 1 mm</span><span><i class="r5"></i>/ 5 mm</span><span><i class="lim"></i>jump limits</span>'
    + (jc.ref ? '<span><i class="limp"></i>peak limit</span>' : '');
  const rows = [], top = s.used_height_mm, dz = cs.dz_mm, n = cs.after.length;
  for (let z = 0; z < Math.min(top + 5, n * dz); z += 5) {
    const k = Math.min(Math.floor((z + 2.5) / dz), n - 1);
    rows.push(`<tr><td>${z.toFixed(0)}–${(z + 5).toFixed(0)}</td>${cs.before ? `<td>${cs.before[k].toFixed(1)}</td>` : ''}<td>${cs.after[k].toFixed(1)}</td></tr>`);
  }
  $('cs-table').innerHTML = `<table><tr><th>height mm</th>${cs.before ? `<th>${lb} cm²</th>` : ''}<th>${cs.before ? la : 'fused area'} cm²</th></tr>${rows.join('')}</table>`;
}

/* the tiered objective (knapsack_core.objective): J = J0 + J1 + Js. objective.terms are contributions to J (they add
   up to J): 'unplaced' is J0, 'quality' and 'group' hold their J1 units (tiers.J1_terms), the continuous terms their
   share of Js. objective.terms_raw are the same terms uncompressed (what enters r). */
const OBJ_UNPLACED = 1000;                     // knapsack_core.OBJ_W unplaced (J0 per part)
function objectiveTiers(o) {
  const tr = o.tiers, j1 = tr.J1_terms || {}, raw = o.terms_raw || {}, cap = tr.soft_cap ?? 150;
  const soft = Object.entries(o.terms).filter(([k]) => k !== 'unplaced')
    .map(([k, v]) => [k, Math.max(0, (+v || 0) - (+j1[k] || 0)), raw[k] != null ? Math.max(0, +raw[k] - (+j1[k] || 0)) : null])
    .sort((a, b) => b[1] - a[1]);
  const tile = (b, t, tip) => `<div class="stat" title="${esc(tip)}"><b>${b}</b><span>${t}\u00a0ⓘ</span></div>`;
  return `<div class="bigstats">${tile(fmt(tr.J0, 0), 'J0 fit', `L0: ${fmt(OBJ_UNPLACED, 0)} per part that did not fit`)}`
    + tile(fmt(tr.J1, 0), 'J1 requirements', 'L1 in whole units: 500 per base level of a grouped family beyond the levels it needs, '
      + '200 per grouped copy outside the family\'s up axis'
      + (tr.J1 > 0 ? ` – here: grouped families ${fmt(j1.group, 0)}${+j1.quality ? `, other requirements ${fmt(j1.quality, 0)}` : ''}` : ''))
    + tile(fmt(tr.Js, 1), `Js soft (< ${fmt(cap, 0)})`, `L2–L5: the continuous terms add up to r = ${fmt(tr.r, 1)}, compressed to `
      + `${fmt(cap, 0)} r / (${fmt(cap, 0)} + r): no soft term can pay for a J1 unit or a part`) + '</div>'
    + (tr.Js > 0 ? `<p class="muted small">Soft block by term: contribution to J (they add up to Js) · raw = the term in r, before the soft cap</p>`
      + barRows(soft.map(([k, v, r]) => ({ label: `${esc(k)}${r != null ? ` <span class="muted small">raw ${fmt(r, 1)}</span>` : ''}`, value: v,
        title: `${k}: ${fmt(v, 2)} of J${r != null ? `, ${fmt(r, 2)} in r (uncompressed)` : ''}` })), { dec: 1 }) : '')
    + '<p class="muted small">Layouts are compared by (copies not placed, J): fitting every part comes first.</p>';
}
function renderObjective(s) {
  const o = s.objective, opt = s.optimizer, sc = s.scarcity;
  $('obj-card').classList.toggle('hidden', !o && !opt && !sc);
  $('obj-j').textContent = o?.J != null ? `J = ${fmt(o.J, 1)}${o.tiers ? ' = J0 + J1 + Js' : ''}` : '';
  $('obj-terms').innerHTML = (o?.terms && o.tiers ? objectiveTiers(o)
    : o?.terms ? barRows(Object.entries(o.terms).sort((a, b) => b[1] - a[1]).map(([k, v]) => ({ label: esc(k), value: +v || 0 })), { dec: 1 }) : '')
    // the stages and their J
    + (o?.stages?.length ? `<p class="muted small">stages: ${o.stages.map((x) => `${esc(x.stage)} <b>${fmt(x.J, 1)}</b>`).join(' → ')}</p>` : '');
  $('opt-trace').innerHTML = opt ? `<div class="muted small">${esc(opt.method || 'optimizer')}${opt.chains ? ` · ${opt.chains} chains` : ''}${opt.evaluations ? ` · ${opt.evaluations} layouts` : ''}${opt.runtime_s ? ` · ${fmt(opt.runtime_s, 0)} s` : ''}${opt.J_greedy != null ? ` · J ${fmt(opt.J_greedy, 1)} (greedy) → ${fmt(opt.J_final, 1)}` : ''}</div>`
    + sparkline((opt.trace || []).map((t) => [t[0], t[1]]), { label: 'best objective over time' }) : '';
  $('scarcity').innerHTML = sc ? `<p class="muted small">Build volume: <b>${sc.sc >= 0.99 ? 'scarce' : sc.sc <= 0.01 ? 'relaxed' : 'partly scarce'}</b> (s = ${fmt(sc.s, 2)}, sc = ${fmt(sc.sc, 2)}, floor ${esc(sc.mode)}) · compact height ${fmt(sc.H_min_mm, 0)} of ${fmt(sc.H_usable_mm, 0)} mm usable · floor weight ${fmt(sc.floor_weight, 2)} · height allowance ${fmt(sc.allowance_mm, 0)} mm (P-FLOOR)</p>` : '';
}
/* grouped parts (U-GROUP, HP56 p17): copies side by side with their bottoms in one plane (a further level only when
   one is full), the same orientation up to a Z rotation, shuffled: no common x / y lines (P-NOARRAY) */
function renderGroups(s) {
  const g = (s.groups || []).filter((x) => (x.grouping || 'grouped') === 'grouped');
  $('groups-card').classList.toggle('hidden', !g.length);
  if (!g.length) return;
  const levels = (x) => {
    const lv = x.levels_mm || (x.base_mm != null ? [x.base_mm] : []);
    // levels_needed: the levels the family's grid quota needs (level_quota); each level beyond them is a J1 unit (500)
    const need = x.levels_needed, extra = need != null && lv.length > need;
    const band = +(s.settings?.group_stagger ?? 0) > 1;      // a stagger band (USER 2026-12-07) or one plane
    return lv.length ? `<span class="nowrap${extra ? ' bad' : ''}">${lv.length === 1 ? (band ? '✓ one level' : '✓ one plane') : `${lv.length} levels`}${need != null && lv.length > 1 ? ` (${need} needed)` : ''}</span>`
      + ` <span class="nowrap">· ${lv.map((z) => fmt(z, 0)).join(' / ')} mm</span>` : '–';
  };
  $('groups').innerHTML = `<table class="tbl"><tr><th>part</th><th>copies</th><th>same orientation</th><th>bottoms</th><th>per level</th><th>shuffled</th></tr>${g.map((x) => `<tr>
    <td class="nowrap">${esc(x.template)}</td><td>${Array.isArray(x.members) ? x.members.length : x.members}</td>
    <td>${x.orientation_same ? `✓${x.z_spins_deg?.length > 1 ? ` · ${x.z_spins_deg.length} Z spins` : ''}` : '<span class="bad">no</span>'}</td>
    <td>${levels(x)}</td><td>${(x.per_level || []).join(' / ') || '–'}</td>
    <td>${x.aligned == null ? '–' : x.aligned ? `<span class="bad">${x.aligned} lined up</span>` : '✓'}</td></tr>`).join('')}</table>
    <p class="muted small">Copies side by side, bottoms ${+(s.settings?.group_stagger ?? 0) > 1 ? `staggered within ${fmt(+s.settings.group_stagger, 0)} mm` : 'in one plane'}, same orientation up to a Z rotation, not lined up on the same XY coordinates (U-GROUP, P-NOARRAY, HP56 p17).
      A further level only when one is full: each level beyond the needed ones costs a J1 unit of the objective.</p>`;
}
/* P-NEST: the copies in the open cavity of a larger part (summary.nesting: host, way out, distance kept on the way) */
function renderNesting(s) {
  const nc = s.nest_check, rows = Array.isArray(s.nesting) ? s.nesting.filter((r) => r && r.copy) : [];
  $('nest-card').classList.toggle('hidden', !nc && !rows.length);
  if (!nc && !rows.length) return;
  const col = (n) => {                                     // the part's card colour (the cage: none)
    const nm = String(n).replace(/_\d+$/, ''), c = s.colors?.[nm] ?? (s.templates || []).find((x) => x.name === nm)?.color;
    return c ? `<i class="swatch" style="background:${esc(partColor(c))}"></i> ` : '';
  };
  const head = !nc || nc.enabled !== false
    ? (rows.length ? `<b>${rows.length}</b> part${rows.length > 1 ? 's lie' : ' lies'} in the open cavity of a larger part; each comes out of its host along a straight path that keeps the part gap.`
      : 'No part lies in the cavity of another.')
    : 'Parts inside cavities are off for this run (Build step): open cavities stayed closed while packing.';
  const chk = nc ? `<p class="muted small">${nc.pairs ?? 0} pair${nc.pairs === 1 ? '' : 's'} of parts with overlapping boxes checked exactly (a sampled FCL sweep along straight paths); `
    + `${nc.trapped?.length ? `<span class="bad">cannot come apart: ${nc.trapped.map((x) => esc(x.join(' / '))).join(', ')}</span>` : 'none trapped'}`
    + `${nc.removed?.length ? ` · <span class="bad">left out because they could not be taken out: ${nc.removed.map(esc).join(', ')}</span>` : ''}`
    + `${nc.enabled !== false && nc.min_cavity_mm != null ? ` · cavities behind openings narrower than ${fmt(nc.min_cavity_mm, 0)} mm count as closed` : ''}.</p>` : '';
  $('nesting').innerHTML = `<p class="small">${head}</p>${rows.length ? `<table class="tbl"><tr><th>part</th><th>lies in</th><th>take out towards</th><th>distance on the way</th></tr>${rows.map((r) => `<tr>
    <td class="nowrap">${col(r.copy)}${esc(r.copy)}</td><td class="nowrap">${col(r.host)}${esc(r.host)}</td>
    <td>${r.direction ? `<b>${esc(wayText(r.direction))}</b>` : '<span class="bad">none</span>'}</td>
    <td class="nowrap">${r.clearance_mm != null ? `${fmt(r.clearance_mm, 1)} mm` : '–'}${r.required_mm != null ? ` <span class="muted">(≥ ${fmt(r.required_mm, 1)})</span>` : ''}</td></tr>`).join('')}</table>` : ''}${chk}`;
}
function renderConflicts(s) {
  const list = s.conflicts_applied, byId = Object.fromEntries(CFG.rulebook.conflicts.map((c) => [c.id, c]));
  if (!Array.isArray(list)) { $('conflicts-applied').innerHTML = '<p class="muted small">This engine version does not report the conflicts it resolved. See Rules ▸ Conflicts for the resolutions.</p>'; return; }
  $('conflicts-applied').innerHTML = list.length ? list.map((x) => {
    const c = byId[x.id] || { title: x.title || '', resolution: {} };
    return `<div class="cmini"><a href="#" data-conf="${esc(x.id)}"><b>${esc(x.id)}</b></a> ${esc(c.title)}<br><span class="muted">→ ${esc(x.resolution || c.resolution.hp || '')}</span>
      ${x.parts?.length ? `<br><span class="muted small">parts: ${x.parts.slice(0, 6).map(esc).join(', ')}${x.parts.length > 6 ? ' …' : ''}</span>` : ''}</div>`;
  }).join('') : '<p class="muted small">No rule conflict affected this job.</p>';
  $('conflicts-applied').querySelectorAll('[data-conf]').forEach((a) => (a.onclick = (e) => { e.preventDefault(); openRules('conflicts', a.dataset.conf); }));
}
document.querySelectorAll('[data-rule]').forEach((a) => (a.onclick = (e) => { e.preventDefault(); openRules('catalogue', a.dataset.rule); }));

/* ---- replay of the part motion */
async function startReplay() {
  if (!lastResult) return;
  const id = lastResult.id, isCurrent = viewTicket();
  let frames = lastFrames?.id === id ? lastFrames.frames : null;
  if (!frames) {
    frames = []; let since = 0, more = true;
    try { while (more) { const d = await api(`/api/job/${id}/frames?since=${since}&limit=500`); frames.push(...d.frames); since = d.next; more = d.more; } }
    catch (e) { pill(e.message, 'err'); return; }
    lastFrames = { id, frames };
  }
  if (!frames.length || !isCurrent()) return;
  (lastResult.s.templates || []).forEach((t) => (motionColors[t.key] = t.color));
  Object.entries(lastResult.s.colors || {}).forEach(([name, c]) => { const t = (lastResult.s.templates || []).find((x) => x.name === name); if (t) motionColors[t.key] = c; });
  if (motionJob !== id) motion.forget();
  motionJob = id; motion.reset(); motion.attach(); legend.hide();
  replay = new Replay(motion, frames, (t, f) => {
    $('rp-t').value = Math.round((1000 * t) / replay.T);
    $('rp-v').textContent = `${mmss(t)} / ${mmss(replay.T)}${f?.stage ? ` · ${f.stage}` : ''}`;
    $('rp-play').textContent = replay.playing ? '❚❚' : '▶';
  });
  setSpeed(0);
  $('replay-bar').classList.remove('hidden'); setLabel('<b>Replay</b> of the part motion');
  $('density-label').classList.add('hidden');
  replay.seek(0); replay.play();
}
function setSpeed(v) {
  if (!replay) return;
  replay.speed = +v || Math.max(1, replay.T / 20);
  document.querySelectorAll('#rp-speed button').forEach((b) => b.classList.toggle('on', b.dataset.v === String(v)));
}
function stopReplay() {
  if (!replay) return;
  replay.stop(); replay = null;
  $('replay-bar').classList.add('hidden');
}
$('replay-btn').onclick = startReplay;
$('rp-play').onclick = () => { if (!replay) return; if (replay.playing) replay.pause(); else replay.play(); $('rp-play').textContent = replay.playing ? '❚❚' : '▶'; };
$('rp-t').oninput = (e) => { if (replay) { replay.pause(); replay.seek((+e.target.value / 1000) * replay.T); } };
document.querySelectorAll('#rp-speed button').forEach((b) => (b.onclick = () => setSpeed(b.dataset.v)));
$('rp-close').onclick = () => { stopReplay(); motion.detach(); loadResultModel(); };


/* ================================================================== start */
async function init() {
  CFG = await api('/api/config');
  document.querySelector('.brand')?.setAttribute('title', `knapsack ${CFG.version || ''} · rule book ${CFG.rulebook?.version || ''}`.trim());
  if ($('app-ver')) $('app-ver').textContent = CFG.version ? `${CFG.version}${CFG.date ? ' · ' + CFG.date : ''}` : '';
  const rb = CFG.rulebook;
  const pre = $('preset');
  pre.innerHTML = Object.keys(CFG.presets).map((k) => `<option>${esc(k)}</option>`).join('') + '<option value="custom">Custom box</option>';
  pre.onchange = () => { const v = CFG.presets[pre.value]; if (v) { [$('bx').value, $('by').value, $('bz').value] = v; changed(); } };
  $('material').innerHTML = Object.entries(rb.materials).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('');
  $('profile').innerHTML = Object.entries(rb.profiles).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('');
  // short labels (the two buttons must fit the side panel); the description is the tooltip and the hint below
  $('runtime').innerHTML = Object.entries(CFG.run_times || { normal: 'Normal', quick: 'Quick' }).map(([k, v]) => `<button data-v="${k}" title="${esc(v)}">`
    + `${esc({ normal: 'Normal', quick: 'Quick' }[k] || k)}</button>`).join('');
  $('floormode').innerHTML = Object.keys(CFG.floor_modes).map((k) => `<button data-v="${k}" title="${esc(CFG.floor_modes[k])}">${{ auto: 'Auto (when scarce)', always: 'Always', off: 'Off' }[k] || k}</button>`).join('');
  const d = CFG.defaults;
  const def = { bx: d.box[0], by: d.box[1], bz: d.box[2], material: d.material, profile: d.print_profile, gap: d.gap, wxy: d.wall_xy, wz: d.wall_z,
    wtop: d.wall_top, 'dense-gap': d.dense_gap || 15, dense: d.dense_gap > 0, cage: d.cage_small, 'cage-vol': d.cage_volume, 'cage-bar': d.cage_bar,
    'cage-gap': d.cage_gap, 'dense-wall': d.dense_wall, 'big-part': d.big_part_mm, 'thin-wall': d.thin_wall_mm, orient: d.orient_level || 'normal',
    nest: d.nest_cavities ?? true, 'nest-min': d.nest_min_cavity_mm ?? 15,
    spread: (d.spread_density || [0.05, 0.08]).length === 2, 'spread-lo': Math.round(1000 * ((d.spread_density || [0.05])[0] || 0.05)) / 10,
    'spread-hi': Math.round(1000 * ((d.spread_density || [0, 0.08])[1] || 0.08)) / 10,
    opt: d.optimizer_time, attempts: d.attempts, workers: d.workers, compact: d.compact, 'compact-time': d.compact_time,
    cs: d.cross_section, csx: d.cs_extra_height, j1: Math.round(100 * (d.jump_1mm ?? 0.4)), j5: Math.round(100 * (d.jump_5mm ?? 0.25)),
    peakx: d.peak_x ?? 1.5, runtime: d.run_time || 'normal', meshstep: 'tessellated', floormode: d.floor_mode, gstag: d.group_stagger ?? 10,
    matcheck: 'warn' };
  const s = { ...def, ...(store.get(SETTINGS_KEY, null) || {}) };
  SETTINGS_IDS.forEach((id) => { if (s[id] !== undefined && s[id] !== null) $(id).value = s[id]; });
  CHECK_IDS.forEach((id) => ($(id).checked = !!s[id]));
  SEG_IDS.forEach((id) => setSegVal(id, s[id]));
  SEG_IDS.forEach((id) => document.querySelectorAll(`#${id} button`).forEach((b) => (b.onclick = () => {
    setSegVal(id, b.dataset.v); changed({ target: { id } });
  })));
  [...SETTINGS_IDS, ...CHECK_IDS].forEach((id) => $(id).addEventListener('input', changed));
  $('company').value = CFG.company || '';
  if (CFG.company_arg) { $('company').disabled = true; $('company').title = 'set with --company for this session'; }
  syncLogo();
  syncOutputs();
  initRules(rb, { shares: () => goalShares('balanced', null, CFG.emphasis_presets) });
  initIssues(rb);
  initPopup(CFG, { buildSettings: gatherSettings, badges, openRules, consumerChip: (p) => consumerChipOf(p)
    + (p.file?.volume ? ` <span class="chip vol">${esc(p.file.volume)}</span>` : ''), nextPart });
  syncOutputs(); syncPreset(); drawBox(); syncTools();
  view.setView('iso', true);
  parts = await api('/api/parts');
  await refreshConsumers();
  setStep(store.get('step', 'parts'));
  if (CFG.job) { startJob(CFG.job, CFG.frames); return; }                 // a job still runs (page reload)
  try {                                                                   // a page reload keeps the last finished result
    const r = await api('/api/jobs/latest');
    if (r.summary) { r.summary._frames = r.frames; pill('done', 'done'); await showResult(r.id, r.summary, false); }
  } catch { /* no result yet */ }
}

init();

/* ---------- read-only state for the UI check (tools/ui_check_v7.py imports this module in the page): the colour mode,
   and per mesh of the main view its name, consumer and colour */
export function debugView() {
  const meshes = [], r = view.renderer.domElement.getBoundingClientRect();
  view.content.traverse((o) => {
    if (!o.isMesh || !o.userData.part) return;
    const c = new THREE.Box3().setFromObject(o).getCenter(new THREE.Vector3()).project(view.camera);   // its centre on the page
    meshes.push({ name: o.name || o.parent?.name || '', consumer: o.userData.consumer ? (o.userData.consumer.key ?? null) : undefined,
      code: o.userData.consumer?.code, color: '#' + o.material.color.getHexString(), opacity: o.material.opacity,
      stripes: /stripe/.test(o.material.customProgramCacheKey?.() || ''),
      pt: [r.left + ((c.x + 1) / 2) * r.width, r.top + ((1 - c.y) / 2) * r.height] });
  });
  return { step, colorMode, kind: view.content.userData.kind, meshes, legend: consLegend.shown,
    parts: lastResult ? (lastResult.s.parts || []).map((r) => [r.part, r.consumer ?? null]) : [] };
}
