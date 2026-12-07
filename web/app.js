/* knapsack app: step flow Parts -> part popup -> Build -> Run (Execute) -> Build room (live part motion) -> Result */
import { Viewer, THREE, VIEWS, Thumbnailer, partColor } from './viewer.js';
import { Motion, Replay } from './motion.js';
import { LayoutEditor } from './editor.js';
import { rateQuery } from './rater.js';
import { fusedAreaChart, densityGauge, sparkline, barRows, violText } from './charts.js';
import { initPopup, editPart, partGeometry, forgetGeometry, popupKey, setQueued } from './popup.js';
import { initIssues, IssueLegend, issueGeometry, paint, decodeMask, faceTip, neutralColor, rotation4 } from './issues.js';
import { initRules, openRules } from './rulesview.js';
import { initLearn, openLearn } from './learn.js';
import { setFlagJob } from './feedback.js';
import { trainingDirty } from './training.js';
import { $, store, esc, GOALS, api, fmt, mmss, goalShares, penaltyWord, goalPercents, rebalanceGoals, goalFactor, learnedTag, wayText } from './util.js';

let CFG = null, parts = [], step = 'parts', job = null, starting = false, lastResult = null, currentPreview = null;
const STEPS = ['parts', 'build', 'run', 'room', 'result'];
const STAGES = [['placing', 'Placing'], ['optimizing', 'Global optimizer'], ['compaction', 'Compaction'],
  ['cross-section', 'Cross-section'], ['final', 'Final check & files']];
const STAGE_ALIAS = { cage: 'placing', orienting: 'placing', prepare: 'placing', scarcity: 'placing', writing: 'final' };

/* ------------------------------------------------------------------ theme
   v5: navy ("dark", the default) or light (v4's look), whatever the OS setting; the choice is remembered per browser
   under 'ui-theme' (a v4 choice under 'theme' is not taken over: v5 opens in navy) */
const curTheme = () => (document.documentElement.dataset.theme === 'light' ? 'light' : 'dark');
const applyTheme = (t) => { document.documentElement.dataset.theme = t === 'light' ? 'light' : 'dark'; };
applyTheme(store.get('ui-theme', 'dark'));
$('theme').onclick = () => {
  const nxt = curTheme() === 'dark' ? 'light' : 'dark'; applyTheme(nxt); store.set('ui-theme', nxt);
  recolorIssues();                                         // the issue colours have a light and a dark set
  parts.forEach((p) => { if (!p.loading) p.thumb = null; }); // part colours have a step per theme: new thumbnails
  if (parts.length) renderParts();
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
  colorOf: (key) => motionColors[key] || '#8fa3bf',
});
let motionJob = null, motionColors = {}, replay = null;
/* the main view shows what was asked for last: an asynchronous load takes a ticket and replaces the content only while
   no newer load was started and the step did not change (a slow preview must not cover a newer one or the result) */
let viewSeq = 0;
const viewTicket = () => { const n = ++viewSeq; return () => n === viewSeq; };
const thumbs = new Thumbnailer();
/* the layout editor of the Result step (web/editor.js, knapsack_edit): moves by hand after packing. While it is open
   the result panel shows the draft's figures (lastResult.view); export waits for a valid, saved layout */
let editJob = null;
const editor = new LayoutEditor({
  view, pad: $('edit-pad'), panel: $('edit-panel'), blockText: 'export and save blocked', kind: 'result',
  // every valid adjustment becomes a lesson on the server when the run is in the learning data (the answer's adjust)
  validate: (moves, meta) => api(`/api/job/${editJob}/edit/validate`, { body: { moves, ...meta } }),
  // v6: the live issue bar of the selected copy (the job's template and settings, knapsack_rules.rate_orientation)
  rateUrl: (part, R, full) => `/api/job/${editJob}/rate?part=${encodeURIComponent(part)}&${rateQuery(R, full)}`,
  legend: $('edit-legend'), openRule: (rid) => openRules('catalogue', rid),
  onResult: (res) => { if (lastResult && lastResult.id === editJob) { lastResult.view = res.summary; renderPanels(res.summary); } },
  onChange: () => syncEdit(),
  keys: () => step === 'result' && !document.querySelector('dialog[open]'),
});

function syncTools() {
  $('ortho').classList.toggle('on', view.isOrtho);
  $('edges-btn').classList.toggle('on', view.showEdges);
  $('xray-btn').classList.toggle('on', view.xray);
  $('ao-btn').classList.toggle('on', view.ao);
  $('toggle-box').classList.toggle('on', view.boxGroup.visible);
  document.querySelectorAll('#frame button').forEach((b) => b.classList.toggle('on', b.dataset.v === view.frameMode));
  document.querySelectorAll('#colormode button').forEach((b) => b.classList.toggle('on', b.dataset.v === colorMode));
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

/* ================================================================== issue map of the main view (Issues, key I)
   Parts step only: the selected part in its rule-book orientation (the popup shows it as imported too). The packer is
   meant to fix what the map shows, so the build room and the result show the parts in their own colours (v4).
   Neutral grey = no problem. */
let colorMode = store.get('colorMode', 'parts'), partIss = null;
const legend = new IssueLegend($('issue-legend'), () => recolorIssues(false));
document.querySelectorAll('#colormode button').forEach((b) => (b.onclick = () => setColorMode(b.dataset.v)));
/* the legend sits right, just below the view toolbar (which wraps on narrow windows) */
function placeLegend() {
  const st = $('stage').getBoundingClientRect(), tb = $('view-tools').getBoundingClientRect();
  $('issue-legend').style.top = `${Math.round(tb.bottom - st.top + 8)}px`;
}
window.addEventListener('resize', placeLegend);

function setColorMode(m) {
  colorMode = m; store.set('colorMode', m); syncTools(); hideTip();
  if (step !== 'parts') return;
  if (m === 'issues') {
    if (currentPreview && !currentPreview.loading) preview(currentPreview, true);
    else setLabel('<b>Issue map</b> — select a part to see where it may print badly in its rule-book orientation');
  } else {
    legend.hide();
    if (view.content.userData.kind === 'issues-part' && currentPreview) preview(currentPreview, true);
  }
}

/* repaint after a legend toggle (theme: false) or a theme change (new colour set, legend swatches too) */
function recolorIssues(theme = true) {
  if (partIss?.prep) paint(partIss.prep.g.attributes.color, partIss.maskArr, legend.hidden);
  if (theme && !$('issue-legend').classList.contains('hidden')) legend.render();
  view.invalidate();
}

/* parts step: the selected part in its rule-book orientation, centred in the box */
async function showPartIssues(p, keepView) {
  const [X, Y] = boxDims(), isCurrent = viewTicket();
  setLabel(`<b>${esc(p.name)}</b> — issue map of the rule-book orientation …`);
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
      { title: 'Printing issues', sub: `${p.name} · rule-book orientation${learnedTag(d.learned)} · penalty ${fmt(d.penalty, 2)}`, place: placeLegend });
    setLabel(`<b>${esc(p.name)}</b> — issue map of the rule-book orientation${learnedTag(d.learned)} · penalty <b>${fmt(d.penalty, 2)}</b> (${penaltyWord(d.penalty)}) · hover a face for details`);
    if (!keepView) view.setView(view.curView);
  } catch (e) { setLabel('⚠ issue map: ' + esc(e.message)); }
}

/* query of the part preview endpoints: build settings and the part's rules */
function previewQuery(p) {
  const rules = { ...p.rules, faces: (p.rules.faces || []).map(({ role, point, normal, crease_deg, drift_deg }) => ({ role, point, normal, crease_deg, drift_deg })) };
  return `settings=${encodeURIComponent(JSON.stringify(gatherSettings()))}&rules=${encodeURIComponent(JSON.stringify(rules))}`;
}

function setLabel(html) { const el = $('view-label'); if (!html) { el.classList.add('hidden'); return; } el.innerHTML = html; el.classList.remove('hidden'); }

/* ---- hover tooltip */
function partOf(name) { return parts.find((p) => p.name && (name === p.name || name.startsWith(p.name + '_'))); }
function hideTip() { $('tip').classList.add('hidden'); document.querySelectorAll('.pcard.hot').forEach((e) => e.classList.remove('hot')); }
function showTip(hit, ev) {
  hideTip();
  if (!hit) return;
  const obj = hit.object, name = obj.name || obj.parent?.name || 'part', kind = view.content.userData.kind;
  const p = partOf(name); if (p?._el) p._el.classList.add('hot');
  const row = lastResult && kind === 'result' ? ((lastResult.view || lastResult.s).parts || []).find((x) => x.part === name) : null;
  let html = `<b>${esc(name)}</b>`;
  const near = row && (row.nearest_part_mm >= 1e5 ? 'none' : `${row.nearest_part_mm} mm`);   // 1e6: the part has no neighbour
  if (row) html += `<br><span class="k">HP penalty</span> ${row.hp_penalty} · <span class="k">nearest part</span> ${near}`
    + (row.classes ? `<br><span class="k">classes</span> ${esc(row.classes)}` : '');
  if (kind === 'motion') html += `<br><span class="k">stage</span> ${esc(motion.stage || '–')}`;
  html += `<br><span class="k">height at cursor</span> ${hit.point.z.toFixed(1)} mm`;
  const mask = obj.geometry?.userData.mask;                 // issue map: the problems of the face under the cursor
  if (mask && hit.faceIndex != null) html += faceTip(mask[hit.faceIndex]);
  const tip = $('tip'), sr = $('stage').getBoundingClientRect();
  tip.innerHTML = html;
  tip.style.left = `${Math.min(ev.clientX - sr.left, sr.width - (mask ? 370 : 260))}px`;
  tip.style.top = `${Math.min(ev.clientY - sr.top, sr.height - (mask ? 220 : 90))}px`;
  tip.classList.remove('hidden');
}

/* ---- section plane */
let chartCtl = null;
function areaAt(z) {
  const cs = (lastResult?.view || lastResult?.s)?.cross_section; if (!cs || view.content.userData.kind !== 'result') return null;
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
    const cs = (lastResult?.view || lastResult?.s)?.cross_section, b = view.frameBox3();
    s.h = cs && view.content.userData.kind === 'result' && cs.metrics_after ? cs.metrics_after.critical_height_mm + 0.5 : (b.min.z + b.max.z) / 2;
  }
  view.applySection();
}
$('section-btn').onclick = () => toggleSection();
$('section-off').onclick = () => toggleSection(false);
$('section').oninput = (e) => { view.section.h = +e.target.value; view.applySection(); };

document.addEventListener('keydown', (e) => {
  if (e.target.closest && e.target.closest('input, select, textarea')) return;
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const k = e.key.toLowerCase();
  if ($('part-dlg').open) { if (popupKey(k, e.shiftKey)) e.preventDefault(); return; }
  if (document.querySelector('dialog[open]')) return;
  if (['1', '2', '3', '4'].includes(k)) view.setView(VIEWS[+k - 1]);
  else if (k === 'f') view.fit();
  else if (k === 'o') { view.setOrtho(!view.isOrtho); store.set('ortho', view.isOrtho); syncTools(); }
  else if (k === 'b') toggleBox();
  else if (k === 'e') toggleEdges();
  else if (k === 'x') toggleXray();
  else if (k === 'a') toggleAO();
  else if (k === 's') toggleSection();
  else if (k === 'i' && step === 'parts') setColorMode(colorMode === 'issues' ? 'parts' : 'issues');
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
  $('edit-pad').classList.toggle('hidden', !(s === 'result' && editor.active));     // the editor's pad: Result only
  if (s !== 'result') $('edit-legend').classList.add('hidden');                     // its issue legend too (back: re-rated)
  else if (prev !== s && editor.active) editor.rateNow();
  // issue colours belong to the Parts step: the other steps show the parts in their own colours
  $('colormode-group').classList.toggle('hidden', s !== 'parts'); $('hint-i').classList.toggle('hidden', s !== 'parts');
  if (s !== 'parts') { legend.hide(); hideTip(); }
  if (s !== prev && currentPreview && !currentPreview.loading && colorMode === 'issues') {   // the part preview follows
    const kind = view.content.userData.kind;
    if (s === 'parts' ? kind === 'preview' : (s === 'build' || s === 'run') && kind === 'issues-part') preview(currentPreview, true);
  }
  if (s === 'run') renderJobSummary();
  if (s === 'room' && prev !== 'room') { stopReplay(); motion.attach(); view.setView(view.curView, false); }
  if (s === 'result' && lastResult && (view.content.userData.kind !== 'result' || loadedResult !== lastResult.id)) loadResultModel();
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

/* ================================================================== settings: build and run */
const SETTINGS_IDS = ['bx', 'by', 'bz', 'material', 'profile', 'gap', 'wxy', 'wz', 'wtop', 'dense-gap', 'priority', 'g-look', 'g-accuracy',
  'g-mechanical', 'quality', 'cage-vol', 'cage-bar', 'cage-gap', 'dense-wall', 'big-part', 'thin-wall', 'nest-min',
  'orient', 'search', 'opt', 'attempts', 'workers', 'compact-time', 'csx', 'j1', 'j5', 'peakx', 'meshstep', 'loosen', 'spread-lo', 'spread-hi',
  'gstag'];
const CHECK_IDS = ['dense', 'cage', 'relax', 'compact', 'cs', 'nest', 'spread'];
const SEG_IDS = ['floormode', 'runtime'];
const segVal = (id) => document.querySelector(`#${id} .on`)?.dataset.v;
const setSegVal = (id, v) => document.querySelectorAll(`#${id} button`).forEach((b) => b.classList.toggle('on', b.dataset.v === v));
const boxDims = () => [+$('bx').value || 380, +$('by').value || 284, +$('bz').value || 380];
const emphasis = () => Object.fromEntries(GOALS.map((g) => [g, +$(`g-${g}`).value]));

const QUALITY_HINT = (q) => (q < 0.15
  ? 'Pure packing: orientations only for fit, parts as dense as the gap allows.'
  : q < 0.6
    ? 'Blend: rule-book orientations weigh in, orientations far from a part\'s optimum are dropped, sensitive parts move to the centre.'
    : 'Rules dominate: only near-optimal orientations, sensitive parts centred and low. Fewer parts per build.');
const PRIORITY_HINT = {
  balanced: 'Equal weight on the three goals.',
  look: 'Stair-stepping, capillarity and the last fused area count most; tilt rather than lay flat (HP56 p7, p24).',
  accuracy: 'Holes and cylinders vertical, plates flat, warpage-prone parts low and centred (HP56 p11-18).',
  mechanical: 'Short parts (HP56 p18-20), gradual cross-sections (HP56 p6, p13); a load axis you set lies in XY (U-LOAD).',
  custom: 'Custom mix: the weight tables of the three goals are blended by these shares (see Rules ▸ Weights).',
};
const MATERIAL_HINT = {
  TPU: 'TPU is not covered by HP56: large horizontal cross-sections are avoided (O-MATSURF, Forward AM TPU01, K31).',
  PA12S: 'PA12 S: few planes facing front or rear against tiger stripes (O-TIGER, HP56 p31).',
  PA12W: 'PA12 W: no down-facing faces parallel to the bed, few planes facing front or rear (O-MATSURF, O-TIGER, HP56 p30-31).',
  PA12FR: 'PA12 FR: no horizontal top surfaces, no massive parts in the centre (O-MATSURF, K11, HP56 p30-31).',
};
const PROFILE_HINT = { fast: 'Fast: the jump limit within 1 mm is 10 % higher (knapsack default, K24).', standard: 'Standard: less porosity on thin walls, bubbles more likely (HP56 p33).',
  balanced: 'Balanced: tall parts centred (HP56 p14-15); stair-stepping below 25° up / 15° down for PA12.' };
const FLOOR_HINT = {
  auto: 'The floor-first rule and the build height count only when the build volume is scarce (a quick compact pre-pack decides); with free volume parts may use a bit more height for quality (P\u2011FLOOR, USER 2026\u201110\u201117, K7).',
  always: 'Always fill the floor first and keep the build as low as possible (HP56 p18: minimise Z; p15 / p19: short buckets). Every part is pressed down at the end (settle), also in a roomy box: no spreading over the height. Auto spreads a roomy build towards your density target and keeps the floor first for a full one.',
  off: 'No floor preference: placement follows the part rules only (sensitive parts still low, P-LOW).',
};
const RUNTIME_HINT = {
  normal: 'Automatic budgets: the global optimizer gets about twice the time of the first placement (60–240 s), compaction half of it (20–90 s); a few parts in a roomy box get a fraction of them. Up to about 5 min in total.',
  quick: 'The shorter budgets: the global optimizer gets about the time of the first placement (20–180 s), compaction a third of it (10–60 s); a few parts in a roomy box get a fraction of them.',
};

/* the three goal bars are one mix (shares add up to 100 %): moving one rebalances the other two (util.rebalanceGoals) */
function setGoals(p) { GOALS.forEach((g) => ($(`g-${g}`).value = p[g])); }
let goalStart = null;                                    // the mix when a drag began: the other two keep its ratio
function syncGoals() {
  const pr = $('priority').value, locked = pr !== 'custom';
  if (locked) setGoals(goalPercents(CFG.emphasis_presets[pr]));
  GOALS.forEach((g) => ($(`g-${g}`).disabled = locked));
  $('goals').classList.toggle('locked', locked);
  $('unlock').classList.toggle('hidden', !locked);
  $('lock-state').textContent = locked ? 'locked preset' : 'custom';
  GOALS.forEach((g) => ($(`g-${g}-v`).textContent = goalFactor(+$(`g-${g}`).value)));
  $('priority-hint').textContent = PRIORITY_HINT[pr] || '';
}
function syncOutputs() {
  $('gap-v').textContent = `${(+$('gap').value).toFixed(1)} mm`;
  $('wxy-v').textContent = `${$('wxy').value} mm`;
  $('wz-v').textContent = `${$('wz').value} mm`;
  $('wtop-v').textContent = `${$('wtop').value} mm`;
  const q = +$('quality').value / 100;
  $('quality-v').textContent = `${Math.round(q * 100)} %`;
  $('quality-hint').textContent = QUALITY_HINT(q);
  $('csx-v').textContent = +$('csx').value ? `+${$('csx').value} mm` : 'only the allowance of a relaxed build';
  $('csx').disabled = !$('cs').checked; $('csx-wrap').classList.toggle('off', !$('cs').checked);
  const rt = segVal('runtime') || 'normal';
  $('opt-v').textContent = +$('opt').value ? `${$('opt').value} s` : `auto (${rt === 'quick' ? '20–180' : '60–240'} s)`;
  $('runtime-hint').textContent = RUNTIME_HINT[rt] || '';
  $('compact-time').disabled = !$('compact').checked; $('ct-wrap').classList.toggle('off', !$('compact').checked);
  $('cs-hint').textContent = `Its only goal: no large jumps of the fused area per layer (P-JUMPS, HP56 p6): ≤ ${+$('j1').value || 40} % within 1 mm, `
    + `≤ ${+$('j5').value || 25} % within 5 mm, peaks ≤ ${+$('peakx').value || 1.5}× the reference area (knapsack defaults, see Advanced run settings).`;
  $('dense-gap').disabled = !$('dense').checked;
  $('material-hint').textContent = [MATERIAL_HINT[$('material').value], PROFILE_HINT[$('profile').value]].filter(Boolean).join(' ');
  $('floor-hint').textContent = FLOOR_HINT[segVal('floormode')] || '';
  syncGoals();
}
function saveSettings() {
  const s = {};
  SETTINGS_IDS.forEach((id) => (s[id] = $(id).value));
  CHECK_IDS.forEach((id) => (s[id] = $(id).checked));
  SEG_IDS.forEach((id) => (s[id] = segVal(id)));
  store.set('settings3', s);
}
function gatherSettings() {
  const fm = segVal('floormode') || 'auto';
  return {
    box: boxDims(), gap: +$('gap').value, wall_xy: +$('wxy').value, wall_z: +$('wz').value, wall_top: +$('wtop').value,
    material: $('material').value, print_profile: $('profile').value,
    quality: +$('quality').value / 100, priority: $('priority').value, emphasis: emphasis(),
    floor_mode: fm, floor_first: fm !== 'off',
    dense_gap: $('dense').checked ? +$('dense-gap').value : 0, dense_wall: +$('dense-wall').value,
    big_part_mm: +$('big-part').value, thin_wall_mm: +$('thin-wall').value,
    cage_small: $('cage').checked, cage_volume: +$('cage-vol').value, cage_bar: +$('cage-bar').value, cage_gap: +$('cage-gap').value,
    nest_cavities: $('nest').checked, nest_min_cavity_mm: Math.max(0, +$('nest-min').value || 0),
    spread_density: $('spread').checked ? [Math.max(1, +$('spread-lo').value || 5) / 100, Math.max(1, +$('spread-hi').value || 8) / 100] : [],
    run_time: segVal('runtime') || 'normal', relax_orientation: $('relax').checked, loosen: $('loosen').value || 'auto',
    orient_level: $('orient').value, search: $('search').value, optimizer_time: +$('opt').value,
    attempts: Math.max(1, +$('attempts').value || 1), workers: Math.max(0, +$('workers').value || 0),
    compact: $('compact').checked, compact_time: Math.max(0, +$('compact-time').value || 0),
    cross_section: $('cs').checked, cs_extra_height: +$('csx').value,
    jump_1mm: (+$('j1').value || 40) / 100, jump_5mm: (+$('j5').value || 25) / 100, peak_x: +$('peakx').value || 1.5,
    group_stagger: Math.max(0, +$('gstag').value || 0),
  };
}
let prevTimer = null;
function changed(e) {
  const id = e?.target?.id || '';
  if (id === 'priority' && $('priority').value === 'custom') {
    const c = store.get('customEmph', null);
    if (c) setGoals(goalPercents(c));
  }
  if (id.startsWith('g-') && GOALS.includes(id.slice(2))) setGoals(rebalanceGoals(goalStart || emphasis(), id.slice(2), $(id).value));
  if (id.startsWith('g-')) store.set('customEmph', emphasis());
  syncOutputs(); syncPreset(); drawBox(); saveSettings();
  if (['priority', 'material', 'profile', 'big-part', 'thin-wall', 'dense-wall'].includes(id) || id.startsWith('g-')) {
    if (currentPreview && view.content.userData.kind === 'preview') { clearTimeout(prevTimer); prevTimer = setTimeout(() => preview(currentPreview, true), 300); }
  }
  if (step === 'run') renderJobSummary();
}
$('unlock').onclick = () => { store.set('customEmph', emphasis()); $('priority').value = 'custom'; changed({ target: $('priority') }); };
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

/* ------------------------------------------------------------------ menu (☰): the views apart from the step flow -
   the rule book and the Learning view (labels, print feedback, learned weights; web/learn.js) */
function menuOpen(on) {
  $('menu').classList.toggle('hidden', !on);
  $('menu-btn').setAttribute('aria-expanded', String(on));
  if (on) $('menu').querySelector('button:not(.hidden)')?.focus();
}
$('menu-btn').onclick = (e) => { e.stopPropagation(); menuOpen($('menu').classList.contains('hidden')); };
document.addEventListener('click', (e) => { if (!e.target.closest('.menu-wrap')) menuOpen(false); });
$('menu').addEventListener('keydown', (e) => {
  const items = [...$('menu').querySelectorAll('button:not(.hidden)')], i = items.indexOf(document.activeElement);
  if (e.key === 'Escape') { e.stopPropagation(); menuOpen(false); $('menu-btn').focus(); }
  else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); items[(i + (e.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length]?.focus(); }
});
$('rules-btn').onclick = () => { menuOpen(false); openRules(); };
$('learn-btn').onclick = () => { menuOpen(false); openLearn(); };
/* learned weights in use: the menu says so (the packer uses them only when switched on in Learning > Model). The
   Parts step scores with the same weights, so a model switched on / off or retrained renders the part preview again */
let learnedInUse;
function learnBadge(s) {
  const on = !!(s?.active && s.model), v = on ? s.model.version : 0;
  $('learn-badge').textContent = on ? `weights v${s.model.version} on` : '';
  $('menu-btn').classList.toggle('dot', on);
  $('menu-btn').title = `menu: rule book, learning${on ? ' (learned weights in use)' : ''}`;
  if (learnedInUse !== undefined && v !== learnedInUse && step === 'parts' && currentPreview && !currentPreview.loading) preview(currentPreview, true);
  learnedInUse = v;
}

function renderJobSummary() {
  const s = gatherSettings(), used = parts.filter((p) => !p.loading && p.qty > 0);
  const pcs = used.reduce((a, p) => a + p.qty, 0), sh = goalShares(s.priority, s.emphasis, CFG.emphasis_presets);
  const own = used.filter((p) => ownSettings(p)).length, grouped = used.filter((p) => p.rules?.grouping === 'grouped').length;
  const rows = [
    ['Parts', used.length ? `${used.length} types, <b>${pcs}</b> pieces${own ? ` · ${own} with own settings` : ''}` : '<span class="bad">no parts with a quantity &gt; 0</span>'],
    ['Box', `${s.box.join(' × ')} mm · ${esc(CFG.rulebook.materials[s.material] || s.material)} · ${esc(s.print_profile)}`],
    ['Distances', `gap ${s.gap} mm · walls ${s.wall_xy} / floor ${s.wall_z} / ceiling ${s.wall_top} mm${s.dense_gap ? ` · dense ${s.dense_gap} mm` : ''}`],
    ['Goals', `${esc(CFG.priorities[s.priority])}: ${GOALS.map((g) => `${Math.round(100 * sh[g])} %`).join(' / ')} · quality ${Math.round(100 * s.quality)} %`],
    ['Rules', `floor ${s.floor_mode} · copies ${grouped ? `grouped for ${grouped} part type${grouped > 1 ? 's' : ''}, the others scattered` : 'scattered'}`
      + ` · ${s.nest_cavities ? `parts inside cavities (openings from ${fmt(s.nest_min_cavity_mm, 0)} mm)` : 'no parts inside cavities'}`],
    ['Run', `${esc(CFG.run_times?.[s.run_time] || s.run_time)} · relaxed orientation ${s.relax_orientation ? 'when a part does not fit' : 'off'}`
      + ` · loosen orientations for the build ${({ auto: 'when it gains clearly', more: 'more freely', off: 'off' })[s.loosen] || s.loosen}`
      + ` · fused-area limits ${Math.round(100 * s.jump_1mm)} % / 1 mm, ${Math.round(100 * s.jump_5mm)} % / 5 mm, peak ${s.peak_x}×`],
  ];
  $('job-summary').innerHTML = `<dl class="kv">${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl>`;
}

/* ================================================================== parts */
const CLASS_LABEL = { long_thin: 'thin & long', plate: 'flat & thin', flat_panel: 'flat panel', cylindrical: 'cylindrical', dense: 'dense',
  hollow: 'hollow', ribbed: 'ribbed', thin_walls: 'thin walls' };
// face-role labels: the rule book's (GET /api/config face_role_labels); these only for an older server
const ROLE_LABEL = { cosmetic: 'Cosmetic face (down)', datum: 'Datum / sealing face (down)', text_embossed: 'Embossed text (down)', text_debossed: 'Debossed text (up)' };
const roleLabel = (k) => CFG.face_role_labels?.[k] || ROLE_LABEL[k] || k;
const badges = (p) => {
  const i = p.info || {};
  return [...(i.classes || []).map((c) => `<span class="badge ${c}">${CLASS_LABEL[c] || c}</span>`),
    i.holes ? `<span class="badge holes">${i.holes} hole${i.holes > 1 ? 's' : ''}</span>` : '',
    i.big ? '<span class="badge big">big</span>' : '', i.watertight === false ? '<span class="badge warnb" title="open mesh: volume and wall analysis are approximate">open mesh</span>' : ''].join('');
};
function ownSettings(p) {
  const r = p.rules || {};
  return !!(r.priority || r.quality != null || r.gap || r.holes_critical || r.critical || r.grouping === 'grouped' || r.load_axis || (r.faces || []).length
    || (r.orientation && r.orientation !== 'auto') || (r.cosmetic || []).length);
}
function ruleSummary(p) {
  const r = p.rules || {}, out = [];
  out.push(r.orientation && r.orientation !== 'auto' ? (r.R ? 'your orientation' + (r.orientation === 'upright' ? ' (upright)' : '')
    : esc(CFG.orient_rules[r.orientation]?.split(' (')[0] || r.orientation)) : 'auto orientation');
  if (r.priority) out.push(esc(CFG.priorities[r.priority] || r.priority));
  if (r.quality != null) out.push(`quality ${Math.round(100 * r.quality)} %`);
  if (r.gap) out.push(`gap ${r.gap} mm`);
  if (r.grouping === 'grouped') out.push('copies grouped');
  if ((r.faces || []).length) out.push(`${r.faces.length} face role${r.faces.length > 1 ? 's' : ''}`);
  if (r.load_axis) out.push('load axis');
  if (r.holes_critical) out.push('holes critical');
  if (r.critical) out.push('★ critical');
  return out.join(' · ');
}

function renderParts() {
  const box = $('parts');
  box.innerHTML = '';
  $('parts-head').classList.toggle('hidden', parts.length === 0);
  $('parts-empty').classList.toggle('hidden', parts.length > 0);
  for (const p of parts) {
    const el = document.createElement('div');
    p._el = el;
    el.className = 'pcard' + (p.loading ? ' loading' : '') + (currentPreview === p ? ' sel' : '');
    if (p.loading) {
      el.innerHTML = `<div class="thumb">${p.error ? '⚠' : '<i class="spin"></i>'}</div><div class="pbody"><div class="pname">${esc(p.name)}</div>
        <div class="pmeta">${p.error ? esc(p.error) : 'loading &amp; analysing …'}</div></div>
        <div class="pside">${p.error ? '<button class="icon del" title="dismiss">×</button>' : ''}</div>`;
      if (p.error) el.querySelector('.del').onclick = () => { parts = parts.filter((x) => x !== p); renderParts(); };
      box.appendChild(el); continue;
    }
    const i = p.info;
    el.innerHTML = `
      <div class="thumb" title="show in the build view">${p.thumb ? `<img src="${p.thumb}" alt="">` : '<i class="spin"></i>'}</div>
      <div class="pbody">
        <div class="pname"><i class="swatch" style="background:${partColor(p.color)}"></i>${esc(p.name)}</div>
        <div class="pmeta"><span class="nowrap">${i.dims.join(' × ')} mm</span>${i.volume_cm3 ? ` · <span class="nowrap">${i.volume_cm3} cm³</span>` : ''}</div>
        <div class="badges">${badges(p)}</div>
        <div class="psum ${ownSettings(p) ? 'own' : ''}">${ruleSummary(p)}</div>
      </div>
      <div class="pside">
        <span class="stepper small"><button data-d="-1" aria-label="one less">−</button><input class="qty" type="number" min="0" max="999" value="${p.qty}" aria-label="quantity"><button data-d="1" aria-label="one more">+</button></span>
        <div class="row"><button class="ghost small edit">Edit</button><button class="icon del" title="remove">×</button></div>
      </div>`;
    const setQty = (v) => { p.qty = Math.max(0, v | 0); el.querySelector('.qty').value = p.qty; renderCount(); saveRules(p); };
    el.querySelector('.qty').oninput = (e) => { p.qty = Math.max(0, parseInt(e.target.value || '0', 10)); renderCount(); };
    el.querySelector('.qty').onchange = () => saveRules(p);
    el.querySelectorAll('.stepper button').forEach((b) => (b.onclick = () => setQty(p.qty + +b.dataset.d)));
    el.querySelector('.edit').onclick = () => queueEdit(p, false);
    el.querySelector('.del').onclick = () => removePart(p);
    el.querySelector('.thumb').onclick = () => preview(p);
    el.querySelector('.pbody').onclick = () => preview(p);
    el.ondblclick = (e) => { if (!e.target.closest('button, input')) queueEdit(p, false); };
    box.appendChild(el);
    if (!p.thumb && !p._thumbing) makeThumb(p);
  }
  renderCount();
}
async function makeThumb(p) {
  p._thumbing = true;
  try {
    p.thumb = await thumbs.render(await partGeometry(p.uid), p.color);
    const img = p._el?.querySelector('.thumb');
    if (img) img.innerHTML = `<img src="${p.thumb}" alt="">`;
  } catch { /* thumbnail is optional */ }
  p._thumbing = false;
}
function renderCount() {
  const total = parts.reduce((a, p) => a + (p.loading ? 0 : +p.qty || 0), 0), n = parts.filter((p) => !p.loading).length;
  $('parts-count').textContent = n ? `· ${n} types, ${total} pcs` : '';
  $('step-parts-n').textContent = n ? total : '';
  syncNav();
}
async function saveRules(p) {
  try { await api(`/api/part/${p.uid}/rules`, { body: { ...p.rules, qty: p.qty } }); } catch { /* offline */ }
}
async function removePart(p) {
  try { await api(`/api/part/${p.uid}`, { method: 'DELETE' }); } catch { /* already gone */ }
  parts = parts.filter((x) => x !== p); forgetGeometry(p.uid);
  if (currentPreview === p) { currentPreview = null; viewSeq++; if (view.content.userData.kind === 'preview') { view.setContent(null); setLabel(''); } }
  renderParts();
}
$('clear-parts').onclick = async () => {
  for (const p of [...parts]) if (p.uid) await removePart(p);
  parts = []; renderParts();
};

/* the popup queue: one popup after the other for every new part */
const editQueue = [];
let editing = false;
function queueEdit(p, fresh) {
  if (!editQueue.some((q) => q.p === p)) editQueue.push({ p, fresh });
  if (editing) setQueued(editQueue.length);
  runQueue();
}
async function runQueue() {
  if (editing) return;
  editing = true;
  while (editQueue.length) {
    const { p, fresh } = editQueue.shift();
    if (!parts.includes(p)) continue;
    const how = await editPart(p, { queued: editQueue.length, fresh });
    if (how === 'confirm' || how === 'rest') { await saveRules(p); renderParts(); preview(p); }
    else if (how === 'remove') await removePart(p);
    if (how === 'rest') editQueue.length = 0;
  }
  editing = false;
}

/* a part in its rule-book orientation in the middle of the box (the 'eye' of v2) */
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
  setLabel(`<b>${esc(p.name)}</b> — computing the rule-book orientation …`);
  try {
    const res = await view.loadModel(url, { offset: [X / 2, Y / 2, 0], kind: 'preview', isCurrent: viewTicket() });
    if (!res || currentPreview !== p) return;
    const { r } = res;
    const ex = JSON.parse(r.headers.get('X-Explain') || '[]').filter((e) => e[4] > 0.004).slice(0, 4);
    const ext = JSON.parse(r.headers.get('X-Extents') || '[]'), pen = +r.headers.get('X-HP-Penalty');
    const mode = p.rules.orientation || 'auto';
    setLabel(`<b>${esc(p.name)}</b> — ${mode === 'auto' ? 'rule-book orientation' : p.rules.R ? (mode === 'upright' ? 'your orientation, turned about Z by the packer' : 'your orientation (kept)') : esc(CFG.orient_rules[mode])}${learnedTag(r.headers.get('X-Learned'))} · ${ext.join(' × ')} mm<br>
      penalty <b>${pen.toFixed(2)}</b> (${penaltyWord(pen)})${ex.length ? ` · ${ex.map((e) => `<span class="nowrap">${esc(e[1] || e[0])} ${e[4].toFixed(2)}</span>`).join(' · ')}` : ''}`);
    if (!keepView) view.setView(view.curView);
  } catch (err) { setLabel('⚠ ' + esc(err.message)); }
}

async function uploadFiles(files) {
  if (step !== 'parts') setStep('parts');
  for (const f of files) {
    const ph = { name: f.name, loading: true };
    parts.push(ph); renderParts();
    try {
      if (CFG.upload_cap && f.size > CFG.upload_cap) throw new Error(`${f.name}: too large (${(f.size / 1e6).toFixed(0)} MB, at most ${(CFG.upload_cap / 1e6).toFixed(0)} MB)`);
      const data = await api('/api/upload?name=' + encodeURIComponent(f.name), { body: f });
      parts.splice(parts.indexOf(ph), 1, ...data);
      renderParts();
      data.forEach((p) => queueEdit(p, true));
    } catch (e) { ph.error = e.message; renderParts(); }
  }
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
let logLen = 0, placeT0 = null, placeRun = null, frameTimer = null, jobTemplates = [];

async function execute() {
  if (job || starting) return;
  if (editor.active && editor.dirty) {               // a new result would close the editor and drop the unsaved draft
    setStep('result');
    $('edit-msg').className = 'small bad';
    $('edit-msg').textContent = '⚠ the edited layout is not saved: Save layout or Discard changes before you pack again (a new result replaces this one).';
    return;
  }
  const payload = {
    settings: gatherSettings(), mesh_in_step: $('meshstep').value,
    name: 'build_' + new Date().toISOString().slice(0, 16).replace(/[-:T]/g, ''),
    parts: parts.filter((p) => !p.loading && p.qty > 0).map((p) => ({ ...p.rules, uid: p.uid, qty: p.qty })),
  };
  let d;
  starting = true; syncNav();                         // the request is on its way: a double click sends no second one
  try { d = await api('/api/pack', { body: payload }); } catch (e) { pill(e.message, 'err'); return; }
  finally { starting = false; syncNav(); }
  startJob(d.id, d.frames_supported);
}
function startJob(id, framesSupported) {
  job = { id, frames: [], fnext: 0, supported: framesSupported, t0: performance.now(), last: null, fails: 0 };
  logLen = 0; placeT0 = null; placeRun = null; $('log').textContent = '';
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
/* a relaxed orientation search (copies that fit in no allowed orientation) runs the placement and the optimizer
   again: progress.relaxed = {step, steps, delta, copies, parts} while it runs */
const relaxTag = (rx) => (rx ? ` · relaxed ${rx.step}/${rx.steps}` : '');
function renderStages(d) {
  const cur = d ? stageOf(d) : 'placing', idx = STAGES.findIndex(([k]) => k === cur), rx = d?.progress?.relaxed;
  $('stages').innerHTML = STAGES.map(([k, t], i) => `<li class="${i < idx ? 'done' : i === idx ? 'on' : ''}">${esc(t)}${i === idx ? esc(relaxTag(rx)) : ''}</li>`).join('');
  $('hud-stage').textContent = (STAGES.find(([k]) => k === cur) || [0, cur])[1] + relaxTag(rx);
}
function progressText(d) {
  const pr = d?.progress || {}, el = d?.elapsed || 0, rx = pr.relaxed;
  let frac = 0, txt = '', left = null;
  const run = rx ? `relaxed ${rx.step}` : 'first';           // the time estimate of a placement run starts with it
  if (pr.stage === 'placing' && placeRun !== run) { placeRun = run; placeT0 = null; }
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
  if (rx && (pr.stage === 'placing' || pr.stage === 'optimizing')) {
    // the bar stays between the optimizer and compaction; the text says why the parts are placed again
    frac = 0.6 + 0.2 * (pr.stage === 'placing' ? 0.5 * (frac / 0.6) : 0.5 + 2.5 * (frac - 0.6));
    txt = `relaxed orientation search ${rx.step}/${rx.steps} (tolerance ${rx.delta}): ${rx.copies} cop${rx.copies === 1 ? 'y' : 'ies'} did not fit`
      + `${rx.parts?.length ? ` – ${esc([].concat(rx.parts).join(', '))}` : ''} · ${txt}`;
  }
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
const REPORTS = { pdf: 'PDF report', parts: 'part reports', measure: 'measurement sheet' };
async function exportFile(id, kind, btn) {
  const label = btn.textContent;
  $('dl-err').textContent = '';
  if (editBlock()) { $('dl-err').textContent = `⚠ ${editBlock()}`; return; }
  if (REPORTS[kind] && !(kind === 'pdf' ? CFG.pdf : CFG.parts_report)) {   // the server answers 501: say it without the request
    $('dl-err').textContent = `⚠ ${REPORTS[kind]} not available: the report module (knapsack_report.py) is not installed next to knapsack.`;
    return;
  }
  btn.disabled = true; btn.textContent = `generating ${REPORTS[kind] || kind.toUpperCase()} …`;
  try {
    const d = await api(`/api/job/${id}/export/${kind}`, { method: 'POST' });
    if (lastResult?.s?.files) lastResult.s.files[kind] = d.url;
    if (lastResult?.s?.files && (kind === 'parts' || kind === 'measure')) {     // written together
      lastResult.s.files.parts = `/api/job/${id}/file/parts`; lastResult.s.files.measure = `/api/job/${id}/file/measure`;
    }
    const a = document.createElement('a'); a.href = d.url; a.download = ''; document.body.appendChild(a); a.click(); a.remove();
    btn.textContent = label.replace(' ⇣', '') + (d.seconds ? ` ✓ ${d.seconds}s` : ' ✓');
  } catch (e) { btn.textContent = label; $('dl-err').textContent = `⚠ ${e.message}`; }
  btn.disabled = false;
}
const HP_PENALTY_HELP = 'HP penalty = how far a part orientation is from the rule-book ideal (0 = ideal): the weighted sum of the rule terms for the part\'s goal. '
  + '< 0.3 very good, 0.3–1 compromise, > 1 rules clearly violated.';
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
  setFlagJob(id, s);                                       // "Rate / flag this run" (web/feedback.js)
  $('result-empty').classList.add('hidden'); $('result-body').classList.remove('hidden');
  $('res-name').textContent = id;
  if (editor.active && editJob !== id) closeEditor(true);           // another result: the editor of the old one closes
  if (!editor.active) editClosed(id);         // no editor of this page edits it: a draft left by a reload / closed tab no longer blocks
  lastResult.view = null;
  renderPanels(s);
  renderDownloads(id, s);
  $('res-log').textContent = $('log').textContent;
  replayFrames = lastFrames?.id === id ? lastFrames.frames.length : s._frames || 0;
  $('replay-note').textContent = replayFrames ? `${replayFrames} frames recorded: replay how the engine placed and moved the parts.` : 'No part motion was recorded for this job (the engine sends no frames).';
  syncEdit();
  syncNav();
  if (go) setStep('result');
  else if (step === 'result') await loadResultModel();
}
let replayFrames = 0;
/* the figures of the result panel (a packed result, a saved edit or the editor's draft) */
function renderPanels(s) {
  const J = s.objective?.J;
  const st = [[`${s.placed}/${s.requested}`, 'parts placed'], [`${fmt(s.used_height_mm, 0)} mm`, 'used height'],
    [`${((s.density?.used ?? s.fill_ratio) * 100).toFixed(1)} %`, 'packing density', DENSITY_HELP],
    [`${fmt(s.min_gap_mm, 1)} mm`, 'smallest gap'], [fmt(s.mean_hp_penalty, 2), 'mean HP penalty', HP_PENALTY_HELP],
    J != null ? [fmt(J, 1), 'objective J', 'holistic objective of the layout (DESIGN 3.4), lower is better: J = J0 (1000 per part that did not fit) '
      + '+ J1 (your part requirements in units of 200 / 500) + Js (every soft term, compressed below 150)'] : [`${s.runtime_s}s`, 'run time']];
  if (J != null) st.push([`${s.runtime_s}s`, 'run time']);
  $('stats').innerHTML = st.map(([b, t, tip]) => `<div class="stat" ${tip ? `title="${esc(tip)}"` : ''}><b>${b}</b><span>${t}${tip ? '\u00a0ⓘ' : ''}</span></div>`).join('');
  const un = $('unplaced');
  if (s.unplaced?.length) {
    const pp = (s.per_part || []).map((x) => `<li class="${x.placed < x.requested ? 'short' : ''}"><b>${esc(x.name)}</b> ${x.placed} / ${x.requested}</li>`).join('');
    un.innerHTML = `<b>Not everything fits:</b> ${s.placed} of ${s.requested} parts are in the box, ${s.unplaced.length} did not fit.<ul class="fitlist">${pp}</ul>`;
    un.classList.remove('hidden');
  } else un.classList.add('hidden');
  const rel = s.relaxed_orientation || [];
  $('relaxed-note').classList.toggle('hidden', !rel.length);
  $('relaxed-note').innerHTML = rel.length ? `<b>Relaxed orientation:</b> ${rel.map(esc).join(', ')} – some copies fit in no rule-book orientation, `
    + 'a search with a larger orientation tolerance placed them (fit before orientation rules, L0). Their HP penalty is in the hover tip and the PDF report.' : '';
  // LOOSEN (knapsack 6.2): copies the packer took slightly out of their orientation lock because the whole build gained
  const lz = s.loosened || {}, lzc = lz.copies || [];
  $('loosened-note').classList.toggle('hidden', !lzc.length);
  if (lzc.length) {
    const g = lz.gain || {}, got = [];
    if ((g.height_mm || 0) > 0.05) got.push(`the build ${fmt(g.height_mm, 1)} mm lower`);
    if ((g.jumps_raw || 0) > 1e-4) got.push('a smoother fused area per layer');
    $('loosened-note').innerHTML = `<b>Loosened for the build:</b> ${lzc.map((c) => `${esc(c.copy)} (+${fmt(c.excess, 2)})`).join(', ')}`
      + ` – ${lzc.length === 1 ? 'this copy is' : 'these copies are'} a little worse than ${lzc.length === 1 ? 'its' : 'their'} rule-book best orientation`
      + `${got.length ? `, for ${got.join(' and ')}` : ''}; the objective charged the price and the build still gained.`
      + `${(lz.risks || []).length ? ` Watch for ${lz.risks.map(esc).join(', ')}.` : ''}`;
  }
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
  showDensityLabel(s);
  if (view.content.userData.kind === 'result') setLabel(resultLabel(s, !!lastResult?.view));
}
/* the label of the result view: a saved edit says so; the editor's draft is not saved yet */
const resultLabel = (s, draft = false) => `<b>Result${draft ? ' — layout editor (not saved)' : s.manual_edits?.n_moves ? ' (edited by hand)' : ''}</b> — ${s.placed}/${s.requested} parts · min gap ${fmt(s.min_gap_mm, 1)} mm · height ${fmt(s.used_height_mm, 0)} mm · ${esc(s.priority_text || '')}`;
/* downloads: STEP / 3MF / PNG / PDF are generated when pressed (from the saved layout); the reports are ready */
function renderDownloads(id, s) {
  const f = s.files || {};
  const links = [['step', 'STEP assembly', true, 1], ['3mf', '3MF', false, 1], ['pdf', 'PDF report', true, 1],
    ['parts', 'Part reports (PDF)', false, 1], ['measure', 'Measurement sheet (CSV)', false, 1],
    ['png', 'preview PNG', false, 1], ['csv', 'report CSV'], ['json', 'report JSON']];
  $('downloads').innerHTML = `<div class="dls">${links.map(([k, t, main, lazy]) => (lazy
    ? `<button class="dl ${main ? 'main' : ''}" data-k="${k}" title="${f[k] ? 'download' : 'generated when pressed'}">${t}${f[k] ? '' : ' ⇣'}</button>`
    : (f[k] ? `<a class="dl" href="/api/job/${id}/file/${k}">${t}</a>` : ''))).join('')}</div><div id="dl-block" class="small hidden" role="status"></div><div id="dl-err" class="bad small"></div>`;
  $('downloads').querySelectorAll('button.dl').forEach((b) => (b.onclick = () => exportFile(id, b.dataset.k, b)));
}
let loadedResult = null;
async function loadResultModel() {
  if (!lastResult) return;
  legend.hide();
  const { id } = lastResult;
  motion.detach(); loadedResult = id;
  try {
    if (!await view.loadModel(`/api/job/${id}/file/glb`, { kind: 'result', isCurrent: viewTicket() })) return;
    const s = lastResult.view || lastResult.s;
    setLabel(resultLabel(s, !!lastResult.view));
    showDensityLabel(s);
    if (editor.active && editJob === id) editor.attach();          // the editor's draft on the reloaded copies
    requestAnimationFrame(() => view.setView(['top', 'front', 'side'].includes(view.curView) ? view.curView : 'iso'));
  } catch (e) { setLabel('⚠ ' + esc(e.message)); }
}

/* ---- the layout editor (Result step): Edit layout -> moves -> Save layout (or Discard); while the draft differs from
   the saved layout or a part is invalid, the downloads wait */
function editBlock() {
  if (!editor.active) return '';
  if (editor.invalid.length) return `export blocked: ${editor.invalid.length} part${editor.invalid.length > 1 ? 's are' : ' is'} invalid (${editor.invalid.slice(0, 3).join(', ')}) – move ${editor.invalid.length > 1 ? 'them' : 'it'} back or reset`;
  if (editor.dirty) return 'the edited layout is not saved yet – press Save layout (or Discard changes) before you download';
  if (editor.waiting) return 'checking the layout …';
  return '';
}
function syncEdit() {
  const on = editor.active, d = on && editor.dirty, ok = on && editor.valid;
  $('edit-btn').classList.toggle('hidden', on);
  $('edit-btn').disabled = !lastResult || !lastResult.s.placed;
  $('edit-intro').classList.toggle('hidden', on);
  for (const [k, show] of [['edit-save', on], ['edit-discard', on], ['edit-close', on]]) $(k).classList.toggle('hidden', !show);
  $('edit-save').disabled = !d || !ok;
  $('edit-save').title = !d ? 'nothing changed since the last save' : ok ? 'write the edited layout: 3D view, CSV / JSON now, STEP / 3MF / PDF when downloaded' : 'a part is invalid: move it back or reset';
  $('edit-discard').disabled = !d;
  $('edit-close').disabled = d;
  $('edit-close').title = d ? 'save or discard the changes first' : 'close the editor';
  // the parts turned beyond a Z spin become orientation labels on save ('this orientation prints better'): the user
  // sees how many and where the rating disagrees, and can untick it (a part turned only to make it fit)
  const tilted = on ? (editor.res?.parts || []).filter((p) => p.tilted && !p.cage) : [];
  const worse = tilted.filter((p) => p.orient && p.orient.pen > p.orient.pen_packed + 0.005).length;
  $('edit-olab-row').classList.toggle('hidden', !tilted.length);
  if (tilted.length) {
    const n = tilted.length;
    $('edit-olab-txt').innerHTML = `store the ${n > 1 ? `${n} turned parts as orientation labels` : 'turned part as an orientation label'}: “this orientation prints better”`
      + (worse ? ` <span class="warn-t">· the rule book rates ${n === 1 ? 'it' : `${worse} of them`} worse than packed</span>` : '');
  }
  $('edit-pad').classList.toggle('hidden', !(on && step === 'result'));
  $('edit-card').classList.toggle('editing', on);
  $('replay-btn').disabled = on || !replayFrames;
  $('replay-btn').title = on ? 'close the layout editor first' : '';
  const b = editBlock(), el = $('dl-block');
  if (el) { el.textContent = b ? `⚠ ${b}` : ''; el.classList.toggle('hidden', !b); el.className = `small${b ? ' warn' : ' hidden'}`; }
  $('downloads').querySelectorAll('.dl').forEach((x) => {
    x.classList.toggle('off', !!b); x.setAttribute('aria-disabled', String(!!b));
    if (x.tagName === 'BUTTON') x.disabled = !!b;
    else if (b && x.hasAttribute('href')) { x.dataset.href = x.getAttribute('href'); x.removeAttribute('href'); x.tabIndex = -1; }
    else if (!b && x.dataset.href) { x.setAttribute('href', x.dataset.href); delete x.dataset.href; x.removeAttribute('tabindex'); }
  });                                        // a link without href: neither a click nor Enter downloads while blocked
}
/* the server blocks the exports while the editor's draft is invalid (edit_validate). The editor closed, so its draft
   is gone and the saved layout may be exported again: Close, another result, the page left or loaded again */
function editClosed(id, leaving = false) {
  if (!id) return;
  if (leaving) fetch(`/api/job/${id}/edit/close`, { method: 'POST', keepalive: true, headers: { 'X-Knapsack': '1', 'Content-Type': 'application/json' }, body: '{}' }).catch(() => {});
  else api(`/api/job/${id}/edit/close`, { body: {} }).catch(() => {});
}
window.addEventListener('pagehide', () => { if (editor.active) editClosed(editJob, true); });
/* unsaved layout edits (the Result step's editor, the training box): the browser asks before the page is left */
window.addEventListener('beforeunload', (e) => { if ((editor.active && editor.dirty) || trainingDirty()) { e.preventDefault(); e.returnValue = ''; } });
window.addEventListener('pageshow', (e) => { if (e.persisted && editor.active) editor.request(0); });   // back from the page cache: checked again
function openEditor() {
  if (!lastResult || editor.active) return;
  if (step !== 'result') setStep('result');
  stopReplay();
  if (view.content.userData.kind !== 'result') loadResultModel();
  editJob = lastResult.id; $('edit-msg').textContent = '';
  editor.open(lastResult.s.manual_edits?.moves || []);
  syncEdit();
}
function closeEditor(force) {
  if (!editor.active || (editor.dirty && !force)) return;
  editor.close(); editClosed(editJob); editJob = null;
  if (lastResult) { lastResult.view = null; renderPanels(lastResult.s); }
  $('edit-msg').textContent = '';
  syncEdit();
}
async function saveEdit() {
  if (!editor.active || !editor.valid || !editor.dirty) return;
  const id = editJob, moves = editor.payload(), btn = $('edit-save');
  btn.disabled = true; $('edit-msg').className = 'small muted'; $('edit-msg').textContent = 'saving …';
  try {
    const olab = !$('edit-olab-row').classList.contains('hidden') ? $('edit-olab').checked : true;
    const d = await api(`/api/job/${id}/edit/save`, { body: { moves, orient_labels: olab } });
    if (lastResult?.id !== id) return;
    lastResult.s = d.summary; lastResult.view = null;
    setFlagJob(id, d.summary);                                     // the rating now refers to the saved layout
    editor.markSaved(moves);
    renderPanels(d.summary); renderDownloads(id, d.summary);
    $('edit-msg').className = 'small ok-t';
    $('edit-msg').textContent = moves.length ? `✓ saved: ${moves.length} move${moves.length > 1 ? 's' : ''} from the packed layout. The 3D view file and the CSV / JSON reports are written; `
      + `STEP, 3MF, preview and PDF are made from this layout when you download them${d.label ? ' · also stored as a learning example (edited better than packed)' : ''}`
      + `${d.orient_note ? ` · ${d.orient_note}` : ''}.`
      : '✓ the packed layout is restored (no moves).';
  } catch (e) { $('edit-msg').className = 'small bad'; $('edit-msg').textContent = `⚠ not saved: ${e.message}`; }
  syncEdit();
}
$('edit-btn').onclick = openEditor;
$('edit-save').onclick = saveEdit;
$('edit-discard').onclick = () => { editor.discard(); $('edit-msg').textContent = ''; };
$('edit-close').onclick = () => closeEditor(false);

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
      : '<span class="ok">✓ within the fused-area limits</span>'}<div class="muted small">limits: knapsack defaults, HP gives no number (K24)${jc.taper.length ? '; jumps against the empty powder below and above the build are judged by the first / last 3 mm instead (K25)' : ''}</div>${mb ? (cs.edited ? `<div class="muted small">edited by hand: largest jump ${fmt(mb.max_jump_cm2, 0)} → ${fmt(ma.max_jump_cm2, 0)} cm², peak ${fmt(mb.peak_cm2, 0)} → ${fmt(ma.peak_cm2, 0)} cm² (packed → edited)</div>`
      : `<div class="muted small">optimizer: largest jump ${fmt(mb.max_jump_cm2, 0)} → ${fmt(ma.max_jump_cm2, 0)} cm² in ${cs.runtime_s ?? '–'} s · height limit ${fmt(cs.height_limit_mm, 0)} mm</div>`) : ''}</div>`;
  const lb = esc(cs.before_label || 'after packing'), la = esc(cs.after_label || 'after optimizer');   // an edit: packed / edited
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
   share of Js. objective.terms_raw are the same terms uncompressed and without learned multipliers (what enters r). */
const OBJ_UNPLACED = 1000;                     // knapsack_core.OBJ_W unplaced (J0 per part)
function objectiveTiers(o) {
  const tr = o.tiers, j1 = tr.J1_terms || {}, raw = o.terms_raw || {}, cap = tr.soft_cap ?? 150;
  const soft = Object.entries(o.terms).filter(([k]) => k !== 'unplaced')
    .map(([k, v]) => [k, Math.max(0, (+v || 0) - (+j1[k] || 0)), raw[k] != null ? Math.max(0, +raw[k] - (+j1[k] || 0)) : null])
    .sort((a, b) => b[1] - a[1]);
  const tile = (b, t, tip) => `<div class="stat" title="${esc(tip)}"><b>${b}</b><span>${t}\u00a0ⓘ</span></div>`;
  return `<div class="bigstats">${tile(fmt(tr.J0, 0), 'J0 fit', `L0: ${fmt(OBJ_UNPLACED, 0)} per part that did not fit`)}`
    + tile(fmt(tr.J1, 0), 'J1 requirements', 'L1 in whole units: 500 per base level of a grouped family beyond the levels it needs, '
      + '200 per grouped copy outside the family\'s up axis, 200 + 10 per unit of penalty above the lock for each copy in a relaxed orientation'
      + (tr.J1 > 0 ? ` – here: grouped families ${fmt(j1.group, 0)}, relaxed copies ${fmt(j1.quality, 0)}` : ''))
    + tile(fmt(tr.Js, 1), `Js soft (< ${fmt(cap, 0)})`, `L2–L5: the continuous terms add up to r = ${fmt(tr.r, 1)}, compressed to `
      + `${fmt(cap, 0)} r / (${fmt(cap, 0)} + r): no soft term can pay for a J1 unit or a part`) + '</div>'
    + (tr.Js > 0 ? `<p class="muted small">Soft block by term: contribution to J (they add up to Js) · raw = the term in r, before the soft cap</p>`
      + barRows(soft.map(([k, v, r]) => ({ label: `${esc(k)}${r != null ? ` <span class="muted small">raw ${fmt(r, 1)}</span>` : ''}`, value: v,
        title: `${k}: ${fmt(v, 2)} of J${r != null ? `, ${fmt(r, 2)} in r (uncompressed, without learned multipliers)` : ''}` })), { dec: 1 }) : '')
    + '<p class="muted small">Layouts are compared by (copies not placed, J): fitting every part comes first.</p>';
}
function renderObjective(s) {
  const o = s.objective, opt = s.optimizer, sc = s.scarcity;
  $('obj-card').classList.toggle('hidden', !o && !opt && !sc);
  $('obj-j').textContent = o?.J != null ? `J = ${fmt(o.J, 1)}${o.tiers ? ' = J0 + J1 + Js' : ''}` : '';
  $('obj-terms').innerHTML = (o?.terms && o.tiers ? objectiveTiers(o)
    : o?.terms ? barRows(Object.entries(o.terms).sort((a, b) => b[1] - a[1]).map(([k, v]) => ({ label: esc(k), value: +v || 0 })), { dec: 1 }) : '')
    // the stages and their J; a relaxed orientation search shows as "previous best (relaxed 0.35)" (its start: the
    // best solution so far, decoded again), "optimizer (relaxed 0.35)"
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
/* P-NEST: the copies in the open cavity of a larger part (summary.nesting: host, way out, distance kept on the way) -
   the packed layout, the editor's draft or a saved edit */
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
  const chk = nc ? `<p class="muted small">${nc.edited ? 'Edited by hand: ' : ''}${nc.pairs ?? 0} pair${nc.pairs === 1 ? '' : 's'} of parts with overlapping boxes checked exactly (a sampled FCL sweep along straight paths); `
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
  pre.innerHTML = Object.keys(CFG.presets).map((k) => `<option>${esc(k)}</option>`).join('') + '<option value="custom">custom size</option>';
  pre.onchange = () => { const v = CFG.presets[pre.value]; if (v) { [$('bx').value, $('by').value, $('bz').value] = v; changed(); } };
  $('priority').innerHTML = Object.entries(CFG.priorities).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('');
  $('material').innerHTML = Object.entries(rb.materials).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('');
  $('profile').innerHTML = Object.entries(rb.profiles).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('');
  $('runtime').innerHTML = Object.entries(CFG.run_times || { normal: 'Normal', quick: 'Quick' }).map(([k, v]) => `<button data-v="${k}">${esc(v)}</button>`).join('');
  $('floormode').innerHTML = Object.keys(CFG.floor_modes).map((k) => `<button data-v="${k}" title="${esc(CFG.floor_modes[k])}">${{ auto: 'Auto (when scarce)', always: 'Always', off: 'Off' }[k] || k}</button>`).join('');
  const d = CFG.defaults, e0 = CFG.emphasis_presets.balanced;
  const def = { bx: d.box[0], by: d.box[1], bz: d.box[2], material: d.material, profile: d.print_profile, gap: d.gap, wxy: d.wall_xy, wz: d.wall_z,
    wtop: d.wall_top, 'dense-gap': d.dense_gap || 15, dense: d.dense_gap > 0, priority: d.priority, 'g-look': e0.look, 'g-accuracy': e0.accuracy,
    'g-mechanical': e0.mechanical, quality: Math.round(d.quality * 100), cage: d.cage_small, 'cage-vol': d.cage_volume, 'cage-bar': d.cage_bar,
    'cage-gap': d.cage_gap, 'dense-wall': d.dense_wall, 'big-part': d.big_part_mm, 'thin-wall': d.thin_wall_mm, orient: d.orient_level,
    nest: d.nest_cavities ?? true, 'nest-min': d.nest_min_cavity_mm ?? 15,
    spread: (d.spread_density || [0.05, 0.08]).length === 2, 'spread-lo': Math.round(1000 * ((d.spread_density || [0.05])[0] || 0.05)) / 10,
    'spread-hi': Math.round(1000 * ((d.spread_density || [0, 0.08])[1] || 0.08)) / 10,
    search: d.search, opt: d.optimizer_time, attempts: d.attempts, workers: d.workers, compact: d.compact, 'compact-time': d.compact_time,
    cs: d.cross_section, csx: d.cs_extra_height, j1: Math.round(100 * (d.jump_1mm ?? 0.4)), j5: Math.round(100 * (d.jump_5mm ?? 0.25)),
    peakx: d.peak_x ?? 1.5, relax: d.relax_orientation ?? true, runtime: d.run_time || 'normal', meshstep: 'tessellated', floormode: d.floor_mode,
    loosen: d.loosen || 'auto', gstag: d.group_stagger ?? 10 };
  const s = { ...def, ...(store.get('settings3', null) || {}) };
  if (!CFG.priorities[s.priority]) s.priority = 'balanced';
  SETTINGS_IDS.forEach((id) => { if (s[id] !== undefined && s[id] !== null) $(id).value = s[id]; });
  setGoals(goalPercents(Object.fromEntries(GOALS.map((g) => [g, s[`g-${g}`]]))));   // older settings: free 0-100 bars
  GOALS.forEach((g) => {
    const el = $(`g-${g}`);
    el.addEventListener('pointerdown', () => (goalStart = emphasis()));
    el.addEventListener('focus', () => (goalStart = emphasis()));
    el.addEventListener('change', () => (goalStart = emphasis()));
  });
  CHECK_IDS.forEach((id) => ($(id).checked = !!s[id]));
  SEG_IDS.forEach((id) => setSegVal(id, s[id]));
  SEG_IDS.forEach((id) => document.querySelectorAll(`#${id} button`).forEach((b) => (b.onclick = () => {
    setSegVal(id, b.dataset.v); changed({ target: { id } });
  })));
  [...SETTINGS_IDS, ...CHECK_IDS].forEach((id) => $(id).addEventListener('input', changed));
  initRules(rb, { shares: () => goalShares($('priority').value, emphasis(), CFG.emphasis_presets) });
  initIssues(rb);
  initPopup(CFG, { buildSettings: gatherSettings, badges, roleLabel, openRules });
  if (CFG.learn === false) $('learn-btn').classList.add('hidden');
  else initLearn(CFG, { buildSettings: gatherSettings, partsCount: () => parts.filter((p) => !p.loading).length,
    classLabel: (c) => CLASS_LABEL[c] || c, openRules, onStatus: learnBadge });
  syncOutputs(); syncPreset(); drawBox(); syncTools();
  view.setView('iso', true);
  parts = await api('/api/parts');
  renderParts();
  setStep(store.get('step', 'parts'));
  if (location.hash === '#learning' && CFG.learn !== false) openLearn();
  if (CFG.job) { startJob(CFG.job, CFG.frames); return; }                 // a job still runs (page reload)
  try {                                                                   // a page reload keeps the last finished result
    const r = await api('/api/jobs/latest');
    if (r.summary) { r.summary._frames = r.frames; pill('done', 'done'); await showResult(r.id, r.summary, false); }
  } catch { /* no result yet */ }
}

init();
