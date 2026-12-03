/* the training box (knapsack 5, feature 4: "also for the training box to optimize manually"): a logged build of the
   Learning view opened in the layout editor (web/editor.js). The user improves the layout by hand - every move checked
   on the server like the final check (knapsack_edit.training_layout) - and saves it as a learning label: the edited
   layout counts as better than the packed one (knapsack_learn.label_layout_edit, source 'training'; it stays local).
   knapsack 6.2: every adjustment is a lesson as it is made - each valid layout that differs from the step before is
   recorded (knapsack_learn kind 'adjustment', local too); a move kept teaches that it helped, a move taken back that it
   did not, saved or not. Entry: Learning > Print feedback > a build > "Open as training box". */
import { Viewer, VIEWS } from './viewer.js';
import { LayoutEditor } from './editor.js';
import { $, esc, fmt, api } from './util.js';
import { rateQuery, pairBars, termShort } from './rater.js';
import { openRules } from './rulesview.js';

const BUILD_TERM = { height: 'build height', quality: 'orientation quality', jumps: 'fused-area jumps', homog: 'homogeneous fill',
  center: 'sensitive parts centred', low: 'sensitive parts low', group: 'grouped copies', unplaced: 'unplaced copies' };

let view = null, editor = null, cur = null, base = null, onSaved = null, leaveArmed = null;

/* moves not stored as a learning example yet (the page asks before it is left: web/app.js) */
export const trainingDirty = () => !!(editor?.active && editor.dirty && editor.moves.length);
/* close / Escape with unsaved moves: the first one says so, a second one (the moves unchanged) closes. The adjustments
   are recorded as lessons already (the server says so in res.adjust); only the whole edit as an example needs Save */
function mayClose() {
  const sig = JSON.stringify(editor?.payload() || []);
  if (!trainingDirty() || leaveArmed === sig) return true;
  leaveArmed = sig;
  const n = editor.payload().length, s = n > 1 ? 's' : '', adj = editor.res?.adjust;
  $('train-msg').className = 'small warn';
  $('train-msg').textContent = adj
    ? `⚠ ${n} move${s} not saved as a learning example. Your adjustments are kept as lessons already (${adj.steps} recorded); Save as learning example also keeps the whole edit. Close (or Esc) again closes without it.`
    : `⚠ ${n} unsaved move${s}: Save as learning example keeps ${n > 1 ? 'them' : 'it'}; close (or Esc) again drops ${n > 1 ? 'them' : 'it'}.`;
  return false;
}

function ensure() {
  if (view) return;
  view = new Viewer($('train-viewer'), { ortho: true, edges: true, ao: false, frameMode: 'parts', axesSize: 72, toolbar: () => $('train-tools') });
  // the view tools of the Result step: views, fit, ortho, edges, X-ray (a part inside another), section; their keys
  // while the box is open (the app's keys stay off under a dialog; the editor's keys are not view keys)
  document.querySelectorAll('#train-tools [data-view]').forEach((b) => (b.onclick = () => viewKey(String(VIEWS.indexOf(b.dataset.view) + 1))));
  for (const [id, k] of [['train-fit', 'f'], ['train-ortho', 'o'], ['train-edges', 'e'], ['train-xray', 'x'], ['train-section', 's']]) $(id).onclick = () => viewKey(k);
  $('train-sec').oninput = (e) => { view.section.h = +e.target.value; view.applySection(); syncTools(); };
  document.addEventListener('keydown', (e) => {                      // the focus may be on <body> (a list row re-drawn)
    if (!$('train-dlg').open || (e.target.closest && e.target.closest('input, select, textarea')) || e.metaKey || e.ctrlKey || e.altKey) return;
    if (viewKey(e.key.toLowerCase())) e.preventDefault();
  });
  editor = new LayoutEditor({
    view, pad: $('train-pad'), panel: $('train-panel'), blockText: 'saving blocked', kind: 'training',
    // every valid adjustment becomes a lesson on the server (the session's trail); the answer says how many
    validate: (moves, meta) => api(`/api/learn/job/${encodeURIComponent(cur)}/edit/validate`, { body: { moves, ...meta } }),
    // v6: the live issue bar of the selected copy, on the template of the logged part (the stored mesh, the record)
    rateUrl: (part, R, full) => `/api/learn/rate?job=${encodeURIComponent(cur)}&part=${encodeURIComponent(part)}&${rateQuery(R, full)}`,
    legend: $('train-legend'), openRule: (rid) => openRules('catalogue', rid),
    onResult: (res) => figures(res.summary),
    onChange: () => sync(),
    keys: () => $('train-dlg').open,
  });
  $('train-close').onclick = () => { if (mayClose()) $('train-dlg').close(); };
  $('train-dlg').addEventListener('cancel', (e) => { if (!mayClose()) e.preventDefault(); });     // Escape
  $('train-dlg').addEventListener('close', () => { editor.close(); cur = null; leaveArmed = null; });
  $('train-save').onclick = save;
  $('train-reset').onclick = () => editor.reset();
}

/* a view key (1-4, f, o, e, x, s) on the training box's viewer; false: not a view key */
function viewKey(k) {
  if (!view) return false;
  if (['1', '2', '3', '4'].includes(k)) view.setView(VIEWS[+k - 1]);
  else if (k === 'f') view.fit();
  else if (k === 'o') view.setOrtho(!view.isOrtho);
  else if (k === 'e') view.setEdges(!view.showEdges);
  else if (k === 'x') view.setXray(!view.xray);
  else if (k === 's') {
    const s = view.section;
    s.pinned = !s.pinned;
    if (s.pinned && !s.h) { const b = view.frameBox3(); s.h = b.isEmpty() ? 0 : Math.round((b.min.z + b.max.z)) / 2; }
    view.applySection();
  } else return false;
  syncTools();
  return true;
}
function syncTools() {
  for (const [id, on] of [['train-ortho', view.isOrtho], ['train-edges', view.showEdges], ['train-xray', view.xray], ['train-section', view.section.pinned]]) $(id).classList.toggle('on', on);
  $('train-secbar').classList.toggle('hidden', !view.section.pinned);
  $('train-sec').value = view.section.h; $('train-sec-v').textContent = `${fmt(view.section.h, 1)} mm`;
}

/* jid: the logged job; saved(): called after a label was stored (the Learning view refreshes its counts) */
export async function openTraining(jid, saved) {
  ensure();
  onSaved = saved || null;
  if (!$('train-dlg').open) $('train-dlg').showModal();
  if (editor.active) editor.close();
  cur = jid; base = null; leaveArmed = null;
  $('train-msg').textContent = ''; $('train-note').value = ''; $('train-figs').innerHTML = '';
  $('train-busy').classList.remove('hidden');
  $('train-label').textContent = 'loading …';
  try {
    const d = await api(`/api/learn/job/${encodeURIComponent(jid)}/layout`);
    if (cur !== jid) return;
    base = d.summary;
    $('train-meta').innerHTML = `${esc(d.name || 'build')} · ${esc(String(d.time || '').replace('T', ' ').slice(0, 16))} · box ${d.box.map((x) => fmt(x, 0)).join(' × ')} mm`
      + (d.label_available ? '' : ' · <span class="bad">saving a label needs the learning module of knapsack 5</span>');
    view.drawBox(d.box, { xy: d.walls.xy, floor: d.walls.floor, top: d.walls.top });
    $('train-sec').max = d.box[2];
    await view.loadModel(d.glb, { kind: 'training' });
    view.setView('iso', true);
    $('train-label').innerHTML = `<b>${esc(d.name || 'build')}</b> — ${d.parts.length} parts · height ${fmt(base.used_height_mm, 0)} mm · J ${fmt(base.objective?.J, 1)}`;
    editor.open([]);
    figures(base); syncTools();
  } catch (e) {
    $('train-label').textContent = '';
    $('train-msg').className = 'small bad'; $('train-msg').textContent = `⚠ ${e.message}`;
  } finally { $('train-busy').classList.add('hidden'); }
  sync();
}

/* packed -> edited: the figures a learning label compares, and the build score J by term (largest first) */
function figures(s) {
  if (!s || !base) return;
  const row = (k, a, b, dec, unit = '', lowerBetter = true) => {
    const d = b - a, cls = Math.abs(d) < 10 ** -dec / 2 ? '' : (d < 0) === lowerBetter ? 'ok-t' : 'bad';
    return `<tr><td>${k}</td><td>${fmt(a, dec)}${unit}</td><td>${fmt(b, dec)}${unit}</td><td class="${cls}">${d > 0 ? '+' : ''}${fmt(d, dec)}${unit}</td></tr>`;
  };
  const o0 = base.objective || {}, o1 = s.objective || {};
  $('train-figs').innerHTML = `<table class="tbl tfig"><tr><th></th><th>packed</th><th>edited</th><th>change</th></tr>
    ${row('objective J', o0.J, o1.J, 1)}${row('J soft (Js)', o0.tiers?.Js, o1.tiers?.Js, 1)}
    ${row('build height', base.used_height_mm, s.used_height_mm, 0, ' mm')}${row('density', 100 * (base.density?.used || 0), 100 * (s.density?.used || 0), 1, ' %', false)}
    ${row('fused-area jumps', base.jumps?.cost, s.jumps?.cost, 2)}</table>${jBars(o0.terms || {}, o1.terms || {})}`;
}
/* the terms of J (contributions) as bars: packed vs edited */
function jBars(t0, t1) {
  const keys = [...new Set([...Object.keys(t0), ...Object.keys(t1)])].filter((k) => Math.max(+t0[k] || 0, +t1[k] || 0) > 0.05)
    .sort((a, b) => (+t1[b] || 0) - (+t1[a] || 0) || (+t0[b] || 0) - (+t0[a] || 0));
  if (!keys.length) return '';
  const rows = keys.map((k) => ({ label: `<span class="rid">${esc(BUILD_TERM[k] || termShort(k))}</span>`,
    title: `${BUILD_TERM[k] || k}: packed ${fmt(+t0[k] || 0, 2)} → edited ${fmt(+t1[k] || 0, 2)} (contribution to J)`, a: +t0[k] || 0, b: +t1[k] || 0 }));
  return `<div class="tjbars" id="train-jbars"><div class="ed-ih">Build score J by term <span class="muted">largest first · lower is better</span></div>
    ${pairBars(rows, { names: ['packed', 'edited'], dec: 1 })}</div>`;
}

function sync() {
  if (leaveArmed && leaveArmed !== JSON.stringify(editor.payload())) {        // moved on after the warning: it is void
    leaveArmed = null; $('train-msg').className = 'small'; $('train-msg').textContent = '';
  }
  const ok = editor?.active && editor.valid && editor.moves.length > 0;
  $('train-save').disabled = !ok;
  $('train-save').title = !editor?.moves.length ? 'move a part first' : ok ? 'store the edited layout as a learning example' : 'a part is invalid: move it back or reset';
  $('train-reset').disabled = !editor?.moves.length;
}

async function save() {
  if (!editor.valid || !editor.moves.length) return;
  const moves = editor.payload();
  $('train-save').disabled = true; $('train-msg').className = 'small muted'; $('train-msg').textContent = 'saving …';
  try {
    const d = await api(`/api/learn/job/${encodeURIComponent(cur)}/edit`, { body: { moves, note: $('train-note').value } });
    editor.markSaved(moves);
    $('train-msg').className = 'small ok-t';
    $('train-msg').textContent = `✓ saved as a learning example (label ${d.id}): ${moves.length} move${moves.length > 1 ? 's' : ''}, J ${fmt(base.objective?.J, 1)} → ${fmt(d.summary?.objective?.J, 1)}.`
      + (d.orient_note ? ` Orientation: ${d.orient_note}.` : '');
    onSaved?.(d);
  } catch (e) { $('train-msg').className = 'small bad'; $('train-msg').textContent = `⚠ not saved: ${e.message}`; }
  sync();
}
