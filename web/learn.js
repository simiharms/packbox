/* the Learning view (menu > Learning): learning data and learned weights for the orientation and packing rules,
   apart from the step flow (knapsack_learn, /api/learn/...). Three tabs:
   - Label orientations: two candidate orientations of one logged part side by side; A / B better, equal, both bad,
     optional defect tags and a note. Keys A B E X S, arrows, 1-4 views, F fit. "Label the current parts" records the
     parts of step 1 without packing. Knapsack 6: either side can be turned (buttons, keys T Y R, the rings of the
     rotate gizmo, "lay a face on the plate" L, undo Ctrl+Z) to show a better orientation than the logged one: its
     issue bar compares the logged orientation with yours live, the faces show their issues, and "Save: this
     orientation is better" stores an orientation label (orient_edit; the server rates both orientations).
   - Print feedback: the logged builds, newest first; per copy OK / defects and a note, per build a 1-5 rating. The
     build in 3D (the logged layout, /api/learn/job/<id>/layout.glb): a copy or part card under the mouse lights up
     there (the others fade), a click on a copy jumps to its row; colour by part (as the thumbnails of the part
     cards) or by feedback (not checked grey, OK green, defects red). The copies' boxes (top and front) only when the 3D layout cannot be loaded.
   - Model: data counts, Train (log, agreement of the rule book vs the learned model), the learned multipliers
     (bounded 0.5-2x the rule-book weights), the switch "Use learned weights in packing" and the data export. */
import { Viewer, THREE, VIEWS, Thumbnailer, prepGeometry, fetchGLB, firstGeometry } from './viewer.js';
import { $, store, esc, api, fmt } from './util.js';
import { openTraining } from './training.js';
import { IssueLegend, issueGeometry, paint as paintIssues, decodeMask } from './issues.js';
import { TERM_SHORT, Rater, Turner, issueBar, rateQuery, axisR, mul3, tr3, sameR, rowsOf, m4, boxOf, turnObjects, outOfView, fitAround, SNAP_DEG } from './rater.js';

let CFG = null, ctx = null, tab = store.get('learnTab', 'label'), ST = null;
let views = null, curView = 'iso', queue = [], cur = null, focusJob = null, labelling = false, fetching = null;
const skipped = new Set(), picked = new Set();
let jobs = [], jobSel = null, job = null, edits = {}, buildEdit = null, lastTrain = null, actMsg = '';
/* v6: turning a side of the pair. side[s]: {i, R0 (the logged candidate, as rated), R (now), init / now (ratings), est0
   (the estimate of R0, for a drag), hist / fut (undo / redo of R), mesh, prep, mask}; turnSide: the side the turn
   controls act on */
const side = { a: null, b: null }, turners = {}, raters = {}, legends = {}, geoCache = new Map();
let turnSide = store.get('learnTurnSide', 'a'), lIssues = store.get('learnIssues', true), lRing = store.get('learnRing', true);
let lSnap = store.get('learnSnap', true), orientBusy = false;
/* the print feedback's 3D build: view, its host (kept across re-renders of the tab), the job shown, the meshes per copy
   row key, the highlighted copy / part, part thumbnails per job|part, the load error (then the boxes are drawn) */
const fb = { view: null, host: null, loaded: null, objs: new Map(), hot: null, thumbs: new Map(), err: null, tn: null,
  by: store.get('learnColourBy', 'part') };

export const DEFECT_LABEL = { stair: 'stair-stepping', rough_top: 'rough top surface', first_layer: 'first layers / down-skin',
  bleed: 'thermal bleed', warpage: 'warpage', sinks: 'sink marks', porosity: 'porosity', small_features: 'small features lost',
  holes: 'holes out of round', tiger: 'tiger stripes', surface_colour: 'surface colour', dimensions: 'dimensions off',
  elephant_skin: 'elephant skin', other: 'other' };
const BUILD_DEFECT_LABEL = { warpage: 'warpage', thermal_lines: 'thermal lines', rough_tops: 'rough tops', elephant_skin: 'elephant skin',
  colour: 'colour variation', porosity: 'porosity', other: 'other' };
const BUILD_TERM_LABEL = { height: 'build height', quality: 'orientation quality', jumps: 'fused-area jumps', homog: 'homogeneous fill',
  center: 'sensitive parts centred', low: 'sensitive parts low', group: 'grouped copies' };
const WIN_TXT = { a: 'A is better', b: 'B is better', tie: 'equal', both_bad: 'both bad' };
const label = (map, k) => map[k] || String(k).replace(/_/g, ' ');
const ruleOf = (k) => CFG.rulebook.term_rule?.[k] || '';
const pairKey = (p) => `${p.job}|${p.part}|${Math.min(p.ia, p.ib)}|${Math.max(p.ia, p.ib)}`;
const when = (t) => (t ? String(t).replace('T', ' ').slice(0, 16) : '');
const pct = (v) => (v === null || v === undefined ? '–' : `${Math.round(100 * v)} %`);

/* ctx: { buildSettings(), partsCount(), classLabel(c), openRules(tab, id), onStatus(status) } */
export function initLearn(cfg, context) {
  CFG = cfg; ctx = context;
  document.querySelectorAll('#learn-tabs button').forEach((b) => (b.onclick = () => show(b.dataset.tab)));
  $('learn-close').onclick = () => $('learn-dlg').close();
  $('lb-log').onclick = logParts;
  document.querySelectorAll('#lb-pair [data-win]').forEach((b) => (b.onclick = () => labelPair(b.dataset.win)));
  $('lb-skip').onclick = skip;
  document.querySelectorAll('#lb-views [data-view]').forEach((b) => (b.onclick = () => setViews(b.dataset.view)));
  $('lb-fit').onclick = () => views && Object.values(views).forEach((v) => v.fit());
  document.addEventListener('keydown', onKey);         // focus may sit on the dialog, a button or the page
  $('fb-job').addEventListener('click', onFeedbackClick);
  $('fb-job').addEventListener('input', onFeedbackInput);
  $('fb-job').addEventListener('mouseover', (e) => highlight(e.target.closest('[data-k], [data-part-card]')));
  $('fb-job').addEventListener('mouseleave', () => highlight(null));
  $('md-body').addEventListener('click', onModelClick);
  $('md-body').addEventListener('change', (e) => { if (e.target.id === 'md-active') activate(e.target.checked); });
  $('learn-dlg').addEventListener('close', hideTip);
  refreshStatus().catch(() => { /* the badge waits for the first opening */ });
}

export function openLearn(which) {
  if (which) tab = which;
  if (!$('learn-dlg').open) $('learn-dlg').showModal();
  show(tab);
  refreshStatus().catch((e) => ($('learn-meta').textContent = `⚠ ${e.message}`));
}

function show(t) {
  tab = ['label', 'feedback', 'model'].includes(t) ? t : 'label';
  store.set('learnTab', tab);
  document.querySelectorAll('#learn-tabs button').forEach((b) => b.classList.toggle('on', b.dataset.tab === tab));
  document.querySelectorAll('#learn-dlg .ltab').forEach((s) => s.classList.toggle('hidden', s.dataset.ltab !== tab));
  hideTip();
  if (tab === 'label') {
    ensureViews();
    renderPartsHint();
    if (!cur) nextPair();
    else Object.values(views).forEach((v) => v.resize());
  } else if (tab === 'feedback') loadJobs();
  else renderModel();
}

async function refreshStatus() {
  ST = await api('/api/learn/status');
  const m = ST.model;
  $('learn-meta').innerHTML = `kept apart from packing · ${ST.active && m ? `<b class="ok">learned weights v${m.version} in use</b>` : 'packing uses the rule-book weights'}`
    + ` · data folder <span class="mono" title="${esc(ST.dir)}">${esc(ST.dir)}</span>`;
  renderCount();
  ctx.onStatus?.(ST);
  return ST;
}

/* ================================================================== a) orientation pairs */
function renderCount() {
  if (!ST) return;
  const n = ST.pairs_train, need = ST.min_pairs, all = ST.labels.orient_pair || 0, oe = ST.orient_edits ?? ST.labels.orient_edit ?? 0;
  const left = Math.max(0, need - n);
  $('lb-count').innerHTML = `<div><b>${all}</b> orientation label${all === 1 ? '' : 's'}${oe ? ` · <b>${oe}</b> shown by turning` : ''} · <b>${n}</b> of ${need} decisive pairs for training`
    + `${left ? ` · <b>${left}</b> still needed` : ' · <span class="ok">enough to train (Model)</span>'}`
    + `<span class="muted"> (${ST.pairs_decisive} A / B labels${ST.pairs_orient_edit ? `, ${ST.pairs_orient_edit} turned by you` : ''}${ST.pairs_adjust_turn ? `, ${ST.pairs_adjust_turn} from turns in the editors` : ''}${ST.pairs_print ? `, ${ST.pairs_print} from print feedback` : ''}; equal and both bad are kept but do not train)</span></div>`
    + `<div class="meter" role="meter" aria-label="pairs for training" aria-valuemin="0" aria-valuemax="${need}" aria-valuenow="${Math.min(n, need)}"><i style="width:${Math.min(100, (100 * n) / need).toFixed(1)}%"></i></div>`;
}

function renderPartsHint() {
  const n = ctx.partsCount();
  $('lb-parts-hint').textContent = n ? `${n} part${n === 1 ? '' : 's'} in step 1` : 'no parts in step 1';
  $('lb-log').disabled = !n;
}

function ensureViews() {
  if (views) return;
  const o = { ortho: store.get('ortho', true), edges: store.get('edges', true), ao: store.get('ao', true), axesSize: 64, topPad: 14, botPad: 10, hoverHighlight: false };
  views = {};
  for (const s of ['a', 'b']) {
    views[s] = new Viewer($(`lv-${s}`), { ...o, onClick: (hit) => clickSide(s, hit) });
    turners[s] = new Turner(views[s], { onDrag: (R) => dragged(s, R), onRelease: (R) => released(s, R), onPick: (R) => laid(s, R),
      shown: () => tab === 'label' && !!side[s]?.mesh, size: 1.4 });
    turners[s].setSnap(lSnap); turners[s].setOn(lRing);
    raters[s] = new Rater((R, full, p) => `/api/learn/rate?job=${encodeURIComponent(p.job)}&part=${encodeURIComponent(p.part)}&${rateQuery(R, full)}`,
      (d, q) => rated(s, d, q), (e, q) => { if (q.ctx === cur) $(`lb-ex-${s}`).insertAdjacentHTML('afterbegin', `<p class="bad small">⚠ ${esc(e.message)}</p>`); });
    legends[s] = new IssueLegend($(`lb-leg-${s}`), () => repaint(s));
  }
  /* the views turn together: a drag in one turns the other the same way (each keeps its own zoom) */
  const follow = { side: null, until: 0 };
  for (const [s, v] of Object.entries(views)) {
    v.controls.addEventListener('start', () => { follow.side = s; follow.until = Infinity; });
    v.controls.addEventListener('end', () => { follow.until = performance.now() + 700; });
    v.controls.addEventListener('change', () => {
      if (follow.side !== s || performance.now() > follow.until) return;
      const o2 = views[s === 'a' ? 'b' : 'a'];
      const dir = v.camera.position.clone().sub(v.controls.target).normalize();
      // the other camera keeps its distance (taken before it moves: a zero distance turned it into a top view)
      const dist = o2.camera.position.distanceTo(o2.controls.target);
      if (dir.lengthSq() < 0.5 || !(dist > 1e-6)) return;
      o2.anim = null;
      o2.camera.position.copy(o2.controls.target).addScaledVector(dir, dist);
      o2.camera.lookAt(o2.controls.target); o2.moved();
    });
  }
  $('lb-turn').addEventListener('click', onTurnBar);
  document.querySelectorAll('#lb-orient [data-oe]').forEach((b) => (b.onclick = () => saveOrient(b.dataset.oe)));
  $('lb-oe-back').onclick = () => { const t = turnedSide(); if (t) setR(t, side[t].R0); };
}

function setViews(v) {
  curView = v;
  document.querySelectorAll('#lb-views [data-view]').forEach((b) => b.classList.toggle('on', b.dataset.view === v));
  if (views) Object.values(views).forEach((x) => x.setView(v));
}

async function fetchPairs() {
  if (fetching) return fetching;
  fetching = (async () => {
    const have = new Set([...queue.map(pairKey), ...skipped, ...(cur ? [pairKey(cur)] : [])]);
    let d = await api(`/api/learn/next?n=12${focusJob ? `&job=${encodeURIComponent(focusJob)}` : ''}`);
    if (focusJob && !d.pairs.some((p) => !have.has(pairKey(p)))) { focusJob = null; d = await api('/api/learn/next?n=12'); }
    d.pairs.forEach((p) => { if (!have.has(pairKey(p))) { queue.push(p); have.add(pairKey(p)); } });
  })();
  try { await fetching; } finally { fetching = null; }
}

async function nextPair() {
  const last = cur?.mesh ?? null;                    // the part just shown: another part next, where one is queued
  if (cur) queue = queue.filter((q) => pairKey(q) !== pairKey(cur));
  queue = queue.filter((q) => !skipped.has(pairKey(q)));
  cur = null;
  if (queue.length < 3) {
    try { await fetchPairs(); } catch (e) { emptyState(`⚠ ${esc(e.message)}`); return; }
  }
  if (cur) return;                                   // a parallel call showed one meanwhile
  if (!queue.length) {
    emptyState(skipped.size
      ? `All remaining pairs were skipped. <button class="ghost small" id="lb-unskip">show the ${skipped.size} skipped pairs again</button>`
      : `Nothing to label yet. Press <b>Label the current parts</b> to record the candidate orientations of the parts of step 1
         (no packing needed) – or pack a build: every packing job is logged here as learning data.`);
    return;
  }
  showPair(queue[Math.max(0, queue.findIndex((q) => q.mesh !== last))]);
}

function emptyState(html) {
  $('lb-pair').classList.add('hidden');
  const el = $('lb-empty');
  el.innerHTML = `<p>${html}</p>`; el.classList.remove('hidden');
  const b = $('lb-unskip');
  if (b) b.onclick = () => { skipped.clear(); queue = []; nextPair(); };
}

function showPair(p) {
  cur = p;
  $('lb-empty').classList.add('hidden'); $('lb-pair').classList.remove('hidden');
  picked.clear(); $('lb-note').value = '';
  renderDefectChips();
  $('lb-name').textContent = p.name;
  Object.assign($('lb-pair').dataset, { job: p.job, part: p.part });
  const cls = (p.classes || []).map((c) => `<span class="badge ${esc(c)}">${esc(ctx.classLabel(c))}</span>`).join('');
  $('lb-meta').innerHTML = `${p.dims?.length ? `${p.dims.map((x) => fmt(x, 0)).join(' × ')} mm · ` : ''}from <b>${esc(p.job_name || 'job')}</b> ${esc(when(p.job_time))}`
    + `${cls ? ` <span class="badges inl">${cls}</span>` : ''}`;
  for (const s of ['a', 'b']) {
    side[s] = { i: p[s === 'a' ? 'ia' : 'ib'], R0: null, R: null, init: null, now: null, est0: null, hist: [], fut: [], mesh: null };
    raters[s].reset(); turners[s].dispose(); legends[s].hide();
    $(`lb-rej-${s}`).classList.toggle('hidden', !p[`rejected_${s}`]);
    $(`lb-ex-${s}`).innerHTML = '<p class="muted">rating …</p>';
    loadSide(p, s);
  }
  renderTurnBar(); syncAsk();
}

/* the stored mesh of a logged part in part coordinates (the face order of the rating's mask), once per part */
function partGeo(p) {
  const k = `${p.job}|${p.part}`;
  if (!geoCache.has(k)) {
    const pr = fetchGLB(`/api/learn/part.glb?job=${encodeURIComponent(p.job)}&part=${encodeURIComponent(p.part)}`)
      .then(({ gltf }) => prepGeometry(firstGeometry(gltf)));
    pr.catch(() => geoCache.delete(k));
    geoCache.set(k, pr);
    while (geoCache.size > 4) geoCache.delete(geoCache.keys().next().value);
  }
  return geoCache.get(k);
}

/* a side: the logged candidate rated on the server (the same function as every turn after it: no jump between
   logged and recomputed numbers - the record's own penalty is shown as 'logged'), the part turned to it */
async function loadSide(p, s) {
  const v = views[s], st = side[s];
  $(`lb-busy-${s}`).classList.remove('hidden');
  try {
    const [prep, d] = await Promise.all([partGeo(p),
      api(`/api/learn/rate?job=${encodeURIComponent(p.job)}&part=${encodeURIComponent(p.part)}&i=${st.i}&mask=1&xsec=1`)]);
    if (cur !== p || side[s] !== st) return;
    Object.assign(st, { R0: d.R, R: d.R, init: d, now: d, prep, mask: d.mask && prep.g.attributes.position.count === 3 * d.faces ? decodeMask(d.mask) : null });
    st.mesh = new THREE.Mesh(); st.mesh.name = p.name;
    dressSide(s);
    st.mesh.quaternion.setFromRotationMatrix(m4(st.R)); st.mesh.updateMatrixWorld(true);
    v.setContent(st.mesh, 'pair');
    seat(s);
    st.box0 = boxOf([st.mesh]);                      // the logged pose's box (the ghost's while turned)
    v.setView(curView, true);
    showIssues(s, d);
    syncTurn(s); renderSide(s);
  } catch (e) {
    if (cur === p) $(`lb-ex-${s}`).innerHTML = `<p class="warn">⚠ ${esc(e.message)}</p>`;
  } finally {
    if (cur === p) $(`lb-busy-${s}`).classList.add('hidden');
  }
}
/* the mesh's look: issue colours of its own (the mask of its exact rating) or the plain part */
function dressSide(s) {
  const st = side[s], v = views[s], old = st.mesh.geometry;
  const prep = lIssues && st.mask ? issueGeometry(st.prep, st.mask, legends[s].hidden) : st.prep;
  st.mesh.clear();                                 // the old feature edges
  st.mesh.material?.dispose?.();
  v.dress(st.mesh, prep, 0x8fa3bf);
  if (old && old !== st.prep.g && old !== prep.g && old.userData.mask) old.dispose();
  v.invalidate();
}
/* the part stands on the plate, centred: its box keeps the XY centre 0 and the bottom 0 */
function seat(s) {
  const st = side[s], v = views[s], b = boxOf([st.mesh]), c = b.getCenter(new THREE.Vector3());
  st.mesh.position.x -= c.x; st.mesh.position.y -= c.y; st.mesh.position.z -= b.min.z; st.mesh.updateMatrixWorld(true);
  v.drawPlate(boxOf([st.mesh]));
}
/* the legend of the face colours (the bars below list every factor): only while a face has a problem */
function showIssues(s, d) {
  const st = side[s];
  if (!lIssues || !st.mask || !(d.issues || []).some((r) => r.share > 0)) { legends[s].hide(); return; }
  legends[s].render(Object.fromEntries((d.issues || []).map((r) => [r.key, r.share])), [], { title: 'Printing issues' });
}
function repaint(s) {
  const st = side[s], g = st?.mesh?.geometry;
  if (g?.userData.mask) { paintIssues(g.attributes.color, g.userData.mask, legends[s].hidden); views[s].invalidate(); }
}
const turned = (s) => !!side[s]?.R0 && !sameR(side[s].R, side[s].R0, 1e-6);
/* the side whose turn the question is about: the active one when it is turned, else the other turned one */
function turnedSide() { return turned(turnSide) ? turnSide : ['a', 'b'].find(turned) || null; }

/* ---- turning a side */
function clickSide(s, hit) {
  if (turners[s].armed) {
    if (!turners[s].pick(hit)) { turners[s].arm(false); renderTurnBar(); }
    return;
  }
  if (turnSide !== s) setTurnSide(s);
}
function setTurnSide(s) {
  for (const x of ['a', 'b']) turners[x].arm(false);
  turnSide = s; store.set('learnTurnSide', s);
  syncTurn('a'); syncTurn('b'); renderTurnBar(); syncAsk();
}
/* the gizmo on the active side's part, the ghost of the logged orientation on every turned side */
function syncTurn(s) {
  const st = side[s];
  if (!st?.mesh) { turners[s].attach([]); turners[s].clearGhost(); return; }
  turners[s].attach(s === turnSide ? [st.mesh] : []);
  if (turned(s)) { if (!turners[s].dragging || !turners[s].ghostG.children.length) turners[s].ghost([st.R0]); } else turners[s].clearGhost();
  $(`lv-${s}`).closest('.lside').classList.toggle('active', s === turnSide);
  $(`lv-${s}`).closest('.lside').classList.toggle('turned', turned(s));
}
/* the part of side s to rotation R (part -> build): turned about its box centre, back on the plate; rated exactly */
function setR(s, R, push = true) {
  const st = side[s];
  if (!st?.mesh || !R) return;
  if (push) { st.hist.push(st.R); st.fut = []; }
  turnObjects([st.mesh], mul3(R, tr3(rowsOf(st.mesh.matrixWorld))));
  st.R = R;
  changed(s);
}
function changed(s) {
  seat(s); syncTurn(s); renderSide(s); renderTurnBar(); syncAsk();
  keepInView(s);
  raters[s].rate(side[s].R, true, cur);
}
/* a turn that takes the part (or the rings at its centre) out of its view - a long bar stood up - fits that view
   again: centred on the part (where the gizmo sits) and wide enough for the part and the ghost of its logged pose.
   A part that still fits keeps the view as it is (F fits each view to its own part) */
function keepInView(s) {
  const st = side[s];
  if (!st?.mesh || !views) return;
  const b = boxOf([st.mesh]);
  if (outOfView(views[s], b)) fitAround(views[s], b, turned(s) ? st.box0 : null);
}
function turnAx(ax, sg) { const st = side[turnSide]; if (st?.R) setR(turnSide, mul3(axisR(ax, sg > 0 ? 90 : -90), st.R)); }
function undoTurn() { const st = side[turnSide]; if (!st?.hist.length) return; st.fut.push(st.R); setR(turnSide, st.hist.pop(), false); }
function redoTurn() { const st = side[turnSide]; if (!st?.fut.length) return; st.hist.push(st.R); setR(turnSide, st.fut.pop(), false); }
function dragged(s, R) {
  const st = side[s];
  if (!st) return;
  if (!st.dragFrom) st.dragFrom = st.R;
  st.R = R;
  if (!st.est0 && !st.est0Asked) {                  // the logged orientation as an estimate too: the bars compare alike
    st.est0Asked = true;
    api(`/api/learn/rate?job=${encodeURIComponent(cur.job)}&part=${encodeURIComponent(cur.part)}&${rateQuery(st.R0, false)}`)
      .then((d) => { if (side[s] === st) { st.est0 = d; renderSide(s); } }).catch(() => { st.est0Asked = false; });
  }
  syncTurn(s); syncAsk();
  raters[s].rate(R, false, cur);
}
function released(s, R) {
  const st = side[s];
  if (!st) return;
  st.hist.push(st.dragFrom || st.R0); st.fut = []; st.dragFrom = null;     // one undo step per drag
  st.R = R;
  changed(s);
}
function laid(s, R) {
  renderTurnBar();
  if (!R) { $('lb-saved').textContent = 'this face lies on the plate already'; return; }
  setR(s, R);
}
function rated(s, d, q) {
  const st = side[s];
  if (q.ctx !== cur || !st) return;
  st.now = d; st.est = !q.full;
  if (q.full && q.latest && d.mask) {
    st.mask = decodeMask(d.mask);
    if (lIssues && st.mesh.geometry.userData.mask) { st.mesh.geometry.userData.mask = st.mask; repaint(s); } else dressSide(s);
    showIssues(s, d);
  }
  renderSide(s); syncAsk();
}

/* the issue bar of a side: the factors of its rating, largest first; turned: the logged orientation vs yours */
function renderSide(s) {
  const st = side[s], el = $(`lb-ex-${s}`);
  if (!st?.now) return;
  const L = s.toUpperCase(), t = turned(s), est = !!st.est;          // now: an estimate until the exact rating is in
  const b = st.mesh ? boxOf([st.mesh]).getSize(new THREE.Vector3()) : null;
  const dims = b ? `${fmt(b.x, 0)} × ${fmt(b.y, 0)} × ${fmt(b.z, 0)} mm (X × Y × Z)` : '';
  const init = est && st.est0 ? st.est0 : st.init, now = st.now;
  const notes = [now.allowed === false ? '<span class="warn-t">⚠ not allowed by the part\'s orientation rule (fixed / upright)</span>' : '',
    t && !est && now.in_lock === false ? `<span class="warn-t">⚠ outside the packer's orientation lock (penalty above ${fmt(now.lock, 2)})</span>` : ''];
  // a short card under the view: the key and the count of the smaller factors in the head, four bars when turned
  el.innerHTML = issueBar(t ? init : null, now, { estimate: est, link: true, max: t ? 4 : 5, names: [`${L} as logged`, 'yours'],
    logged: t ? null : st.init?.logged?.pen, sub: dims, notes, what: 'rule-book penalty', compact: true });
  // what the side shows, on its element (for the flows and tests): the candidate, the penalty, estimate or exact
  Object.assign(el.dataset, { i: String(st.i), pen: String(now.penalty), estimate: est ? '1' : '0', turned: t ? '1' : '0' });
  el.dataset.top = now.explain?.[0]?.term || '';
  el.querySelectorAll('[data-rule]').forEach((a) => (a.onclick = (e) => { e.preventDefault(); if (a.dataset.rule) ctx.openRules('catalogue', a.dataset.rule); }));
  $(`lb-turned-${s}`).classList.toggle('hidden', !t);
}

function renderTurnBar() {
  const st = side[turnSide], ok = !!st?.mesh, dis = ok ? '' : 'disabled';
  const tb = (ax, key) => `<span class="lt-ax" role="group" aria-label="turn about ${ax}"><b>${ax}</b>`
    + `<button ${dis} data-turn="${ax.toLowerCase()}" data-s="-1" title="turn −90° about ${ax} (Shift+${key})">−90</button>`
    + `<button ${dis} data-turn="${ax.toLowerCase()}" data-s="1" title="turn +90° about ${ax} (${key})">+90</button></span>`;
  const armed = turners[turnSide]?.armed;
  $('lb-turn').innerHTML = `<span class="lt-lbl">Turn</span>
    <span class="seg small lt-side" role="group" aria-label="the side to turn">${['a', 'b'].map((x) => `<button data-side="${x}" class="${x === turnSide ? 'on' : ''}" aria-pressed="${x === turnSide}" title="turn ${x.toUpperCase()} (or click its view)">${x.toUpperCase()}${turned(x) ? ' ⟳' : ''}</button>`).join('')}</span>
    ${tb('X', 'T')}${tb('Y', 'Y')}${tb('Z', 'R')}
    <button class="lt-btn ${lRing ? 'on' : ''}" data-act="ring" aria-pressed="${lRing}" title="free rotation: drag a ring of the gizmo (G)">◎ drag rings</button>
    <button class="lt-btn ${lSnap ? 'on' : ''}" data-act="snap" aria-pressed="${lSnap}" title="the rings turn in steps of ${SNAP_DEG}°">snap ${SNAP_DEG}°</button>
    <button class="lt-btn ${armed ? 'on' : ''}" ${dis} data-act="lay" aria-pressed="${!!armed}" title="lay a face on the plate: then click the face (L)">⤓ lay a face down</button>
    <button class="lt-btn" ${turned(turnSide) ? '' : 'disabled'} data-act="initial" title="back to the logged orientation">↺ logged</button>
    <button class="lt-btn" ${st?.hist.length ? '' : 'disabled'} data-act="undo" title="undo the last turn (Ctrl+Z)">↶</button>
    <button class="lt-btn" ${st?.fut.length ? '' : 'disabled'} data-act="redo" title="redo (Ctrl+Shift+Z)">↷</button>
    <button class="lt-btn ${lIssues ? 'on' : ''}" data-act="issues" aria-pressed="${lIssues}" title="issue colours on the parts (I)">issues</button>
    <span class="lt-hint muted">${armed ? 'click the face that should lie on the plate · Esc cancels' : 'T Y R turn · L lay down · G rings · Ctrl+Z undo'}</span>`;
}
function onTurnBar(e) {
  const b = e.target.closest('button'); if (!b || b.disabled) return;
  if (b.dataset.side) setTurnSide(b.dataset.side);
  else if (b.dataset.turn) turnAx(b.dataset.turn, +b.dataset.s);
  else if (b.dataset.act === 'ring') setRing(!lRing);
  else if (b.dataset.act === 'snap') { lSnap = !lSnap; store.set('learnSnap', lSnap); Object.values(turners).forEach((t) => t.setSnap(lSnap)); renderTurnBar(); }
  else if (b.dataset.act === 'lay') layFace();
  else if (b.dataset.act === 'initial') setR(turnSide, side[turnSide].R0);
  else if (b.dataset.act === 'undo') undoTurn();
  else if (b.dataset.act === 'redo') redoTurn();
  else if (b.dataset.act === 'issues') setIssues(!lIssues);
}
function setRing(on) { lRing = on; store.set('learnRing', on); for (const s of ['a', 'b']) { turners[s].setOn(on); syncTurn(s); } renderTurnBar(); }
function setIssues(on) {
  lIssues = on; store.set('learnIssues', on);
  for (const s of ['a', 'b']) if (side[s]?.mesh) { dressSide(s); if (on && side[s].now?.mask) showIssues(s, side[s].now); else if (on && side[s].init) showIssues(s, side[s].init); else legends[s].hide(); }
  renderTurnBar();
}
function layFace() {
  if (!side[turnSide]?.mesh) return;
  turners[turnSide].arm();
  renderTurnBar();
}

/* the question below the views: A / B for the logged pair, or - a side turned - "is your orientation better?" */
function syncAsk() {
  const t = turnedSide();
  $('lb-ask-pair').classList.toggle('hidden', !!t);
  $('lb-orient').classList.toggle('hidden', !t);
  if (!t) return;
  // the numbers of the side's issue bar: while a ring is dragged both without O-XSEC (estimates), else exact
  const st = side[t], L = t.toUpperCase(), est = !!st.est && !!st.est0, init = est ? st.est0 : st.init;
  const d = st.now?.penalty - init?.penalty;
  $('lb-oe-q').innerHTML = `Is your orientation better than <b>${L}</b> as logged?`
    + ` <span class="muted">${fmt(init?.penalty, 2)} → ${fmt(st.now?.penalty, 2)} rule-book penalty${isFinite(d) ? ` (${d <= 0 ? '' : '+'}${fmt(d, 2)})` : ''}${est ? ' · estimate' : ''}</span>`;
  $('lb-oe-from').innerHTML = `No – ${L} was better`;
  $('lb-oe-back').innerHTML = `↺ back to ${L}`;
  document.querySelectorAll('#lb-orient [data-oe]').forEach((b) => (b.disabled = orientBusy || !!turners[t].dragging));
}
/* "Save: this orientation is better" (winner 'to'), "no - the logged one was better" ('from'), "equal" ('tie'): an
   orientation label; the server rates both orientations (the terms of the request are never used) */
async function saveOrient(winner) {
  const t = turnedSide();
  if (!t || !cur || orientBusy) return;
  const st = side[t], p = cur, L = t.toUpperCase();
  orientBusy = true; syncAsk();
  try {
    const d = await api('/api/learn/orient-edit', { body: { job: p.job, part: p.part, R_from: st.R0, R_to: st.R, winner,
      note: $('lb-note').value.trim(), defects: [...picked] } });
    ST = d.status; renderCount(); ctx.onStatus?.(ST);
    const lab = d.label, what = { to: `your orientation is better than ${L}`, from: `${L} is better than your orientation`, tie: `your orientation and ${L} are equal` }[winner];
    $('lb-saved').innerHTML = `saved for ${esc(p.name)}: <b>${what}</b> (penalty ${fmt(lab.pen_from, 2)} → ${fmt(lab.pen_to, 2)})`
      + (lab.learnable ? '' : ' · <span class="warn-t">this turn changes no learnable rule term: kept, but it does not train</span>');
    st.hist = []; st.fut = [];
    setR(t, st.R0, false);
  } catch (e) {
    $('lb-saved').innerHTML = `<span class="bad">⚠ ${esc(e.message)}</span>`;
  } finally { orientBusy = false; syncAsk(); }
}

function renderDefectChips() {
  $('lb-defects').innerHTML = (ST?.defects || Object.keys(DEFECT_LABEL)).map((k) =>
    `<button class="tagchip${picked.has(k) ? ' on' : ''}" data-d="${esc(k)}" aria-pressed="${picked.has(k)}">${esc(label(DEFECT_LABEL, k))}</button>`).join('');
  $('lb-defects').querySelectorAll('[data-d]').forEach((b) => (b.onclick = () => {
    const k = b.dataset.d; if (picked.has(k)) picked.delete(k); else picked.add(k);
    b.classList.toggle('on', picked.has(k)); b.setAttribute('aria-pressed', picked.has(k));
  }));
}

async function labelPair(winner) {
  if (!cur || labelling || turnedSide()) return;
  labelling = true;
  const p = cur, btn = document.querySelector(`#lb-pair [data-win="${winner}"]`);
  btn?.classList.add('pressed');
  try {
    const d = await api('/api/learn/label', { body: { pair: { job: p.job, part: p.part, ia: p.ia, ib: p.ib }, winner,
      defects: [...picked], note: $('lb-note').value.trim() } });
    ST = d.status; renderCount(); ctx.onStatus?.(ST);
    $('lb-saved').innerHTML = `saved: <b>${WIN_TXT[winner]}</b> for ${esc(p.name)}`;
    await nextPair();
  } catch (e) {
    $('lb-saved').innerHTML = `<span class="bad">⚠ ${esc(e.message)}</span>`;
  } finally {
    labelling = false;
    setTimeout(() => btn?.classList.remove('pressed'), 180);
  }
}

function skip() {
  if (!cur || labelling) return;
  skipped.add(pairKey(cur));
  $('lb-saved').textContent = `skipped (${skipped.size} this session)`;
  nextPair();
}

async function logParts() {
  const b = $('lb-log'), txt = b.textContent;
  b.disabled = true; b.textContent = 'recording …';
  try {
    const d = await api('/api/learn/log-parts', { body: { settings: ctx.buildSettings(), name: 'parts' } });
    focusJob = d.job; queue = []; cur = null;
    $('lb-saved').textContent = `${d.parts} part${d.parts === 1 ? '' : 's'} recorded in ${fmt(d.seconds, 1)} s · ${d.pairs} orientation pairs to label`;
    await refreshStatus();
    await nextPair();
  } catch (e) {
    $('lb-saved').innerHTML = `<span class="bad">⚠ ${esc(e.message)}</span>`;
  } finally {
    b.textContent = txt; renderPartsHint();
  }
}

function onKey(e) {
  if (!$('learn-dlg').open || $('rules-dlg').open || tab !== 'label') return;
  if (e.target.closest?.('input, select, textarea') || e.altKey) return;
  if ($('lb-pair').classList.contains('hidden')) return;
  const k = e.key.toLowerCase(), mod = e.ctrlKey || e.metaKey;
  if (mod) {                                         // undo / redo of the turns of the active side
    const act = k === 'z' ? (e.shiftKey ? redoTurn : undoTurn) : k === 'y' ? redoTurn : null;
    if (act) { e.preventDefault(); act(); }
    return;
  }
  if (k === 'escape' && turners[turnSide]?.armed) { e.preventDefault(); turners[turnSide].arm(false); renderTurnBar(); return; }
  const turn = { t: 'x', y: 'y', r: 'z' }[k];
  if (turn) { e.preventDefault(); turnAx(turn, e.shiftKey ? -1 : 1); return; }
  const tool = { g: () => setRing(!lRing), l: layFace, i: () => setIssues(!lIssues) }[k];
  if (tool) { e.preventDefault(); tool(); return; }
  const pair = turnedSide() ? null : { a: () => labelPair('a'), arrowleft: () => labelPair('a'), b: () => labelPair('b'), arrowright: () => labelPair('b'),
    e: () => labelPair('tie'), '=': () => labelPair('tie'), x: () => labelPair('both_bad') }[k];
  const act = pair || { s: skip, 1: () => setViews('iso'), 2: () => setViews('top'), 3: () => setViews('front'), 4: () => setViews('side'),
    f: () => views && Object.values(views).forEach((v) => v.fit()) }[k];
  if (act) { e.preventDefault(); act(); }
}

/* ================================================================== b) print feedback */
async function loadJobs() {
  try {
    const d = await api('/api/learn/jobs');
    jobs = d.jobs.filter((j) => (j.placed || 0) > 0);
    const hidden = d.jobs.length - jobs.length;
    $('fb-n').textContent = jobs.length ? `${jobs.length}` : '';
    $('fb-hidden').textContent = hidden ? `${hidden} parts-only record${hidden === 1 ? '' : 's'} (orientation labels, nothing printed) not listed` : '';
    renderJobs();
    if (!jobs.length) {
      $('fb-job').innerHTML = `<div class="lempty"><p>No packed build is logged yet. Every build packed in this app (or with knapsack.py) is logged
        here: pack one in the step flow, print it, then tell knapsack here how each copy came out.</p></div>`;
      return;
    }
    if (!jobs.some((j) => j.id === jobSel)) jobSel = jobs[0].id;
    if (!job || job.id !== jobSel) openJob(jobSel);
  } catch (e) {
    $('fb-jobs').innerHTML = `<p class="warn">⚠ ${esc(e.message)}</p>`;
  }
}

function renderJobs() {
  $('fb-jobs').innerHTML = jobs.map((j) => `<button class="ljrow${j.id === jobSel ? ' on' : ''}" data-id="${esc(j.id)}">
      <b>${esc(j.name || 'build')}</b><span class="muted">${esc(when(j.time))}</span>
      <span class="muted">${j.placed}${j.requested && j.requested !== j.placed ? ` / ${j.requested}` : ''} copies · ${j.parts} part type${j.parts === 1 ? '' : 's'}</span>
      <span class="ljfb">${j.feedback ? `<span class="ok">${j.feedback} copies checked</span>` : '<span class="muted">no print feedback yet</span>'}${j.rating ? ` · ${stars(j.rating)}` : ''}</span>
    </button>`).join('');
  $('fb-jobs').querySelectorAll('[data-id]').forEach((b) => (b.onclick = () => openJob(b.dataset.id)));
}

const stars = (n) => `<span class="stars" aria-label="${n} of 5">${'★'.repeat(n)}<span class="off">${'★'.repeat(5 - n)}</span></span>`;

async function openJob(id) {
  jobSel = id; renderJobs();
  $('fb-job').innerHTML = '<p class="muted">loading …</p>';
  try {
    const d = await api(`/api/learn/job/${encodeURIComponent(id)}`);
    if (jobSel !== id) return;
    job = d; edits = {};
    buildEdit = { rating: d.feedback_build?.rating || 0, defects: new Set(d.feedback_build?.defects || []), note: d.feedback_build?.note || '', dirty: false };
    renderJob();
  } catch (e) {
    $('fb-job').innerHTML = `<p class="warn">⚠ ${esc(e.message)}</p>`;
  }
}

function copyState(part, c) {
  const k = `${part.key}|${c.copy}`, e = edits[k];
  if (e) return e;
  const f = part.feedback?.[String(c.copy)];
  return { state: f ? (f.ok ? 'ok' : 'bad') : '', defects: new Set(f?.defects || []), note: f?.note || '', saved: f?.time || null, dirty: false };
}

function renderJob() {
  const d = job, b = d.build || {}, box = d.settings.box || [];
  const dens = b.density && typeof b.density === 'object' ? b.density.used : b.density;   // share of the used height
  const nCopies = d.parts.reduce((a, p) => a + p.copies.length, 0);
  const be = buildEdit, saved = d.feedback_build;
  $('fb-job').innerHTML = `
    <div class="ljhead"><div><h2>${esc(d.name || 'build')}</h2>
      <span class="muted">${esc(when(d.time))} · box ${box.map((x) => fmt(x, 0)).join(' × ')} mm · ${b.placed ?? '–'} copies placed${b.requested && b.requested !== b.placed ? ` of ${b.requested}` : ''}
      · height ${fmt(b.height_mm, 0)} mm · density ${dens === null || dens === undefined ? '–' : fmt(100 * dens, 1)} %${d.learned ? ` · learned weights v${esc(d.learned.version)}` : ''}</span></div>
      <button class="accent-btn" data-act="training" title="arrange this build by hand in the layout editor and save it as a learning example (web/training.js)">Open as training box</button></div>
    <div class="ljtop">
      <div class="lslot"></div>
      <section class="card lbuild"><h3>The build</h3>
        <div class="row"><span class="lstars" role="radiogroup" aria-label="build rating">${[1, 2, 3, 4, 5].map((n) =>
          `<button data-act="rate" data-n="${n}" class="${n <= be.rating ? 'on' : ''}" role="radio" aria-checked="${n === be.rating}" title="${['', 'poor', 'below expectations', 'acceptable', 'good', 'excellent'][n]}">★</button>`).join('')}</span>
          <span class="muted">${be.rating ? ['', 'poor', 'below expectations', 'acceptable', 'good', 'excellent'][be.rating] : 'rate the printed build 1–5'}</span></div>
        <div class="chips">${(ST?.build_defects || Object.keys(BUILD_DEFECT_LABEL)).map((k) =>
          `<button class="tagchip${be.defects.has(k) ? ' on' : ''}" data-act="bdef" data-d="${esc(k)}" aria-pressed="${be.defects.has(k)}">${esc(label(BUILD_DEFECT_LABEL, k))}</button>`).join('')}</div>
        <div class="row"><input id="fb-bnote" type="text" maxlength="500" placeholder="note on the build (optional)" value="${esc(be.note)}" aria-label="note on the build">
          <button class="primary" data-act="savebuild" ${be.rating && be.dirty ? '' : 'disabled'}>Save rating</button></div>
        <p class="muted small">${saved ? `rated ${stars(saved.rating)} on ${esc(when(saved.time))}` : 'not rated yet'} · rated builds teach the build-score weights (${ST?.rated_builds ?? 0} of ${ST?.min_builds ?? 8} needed)</p>
      </section>
    </div>
    <div class="row between lparts-head"><h3>Copies <span class="muted">${nCopies} · names as in the 3MF / STEP files</span></h3>
      <span class="row"><span id="fb-dirty" class="muted"></span><button class="primary" data-act="saveprints" id="fb-save" disabled>Save feedback</button></span></div>
    <div class="lparts">${d.parts.filter((p) => p.copies.length).map((p) => partCard(p)).join('')}</div>`;
  syncDirty();
  mountBuild(d);
}

function partCard(p) {
  const cls = (p.classes || []).map((c) => `<span class="badge ${esc(c)}">${esc(ctx.classLabel(c))}</span>`).join('');
  const th = fb.thumbs.get(`${job.id}|${p.key}`);
  return `<section class="lpcard" data-part-card="${esc(p.key)}">
    <div class="row between"><div class="lphead"><span class="lpthumb" data-thumb="${esc(p.key)}">${th ? `<img src="${th}" alt="">` : ''}</span><b>${esc(p.name)}</b> <span class="muted">${p.copies.length} cop${p.copies.length === 1 ? 'y' : 'ies'}${p.dims?.length ? ` · ${p.dims.map((x) => fmt(x, 0)).join(' × ')} mm` : ''}</span>
      ${cls ? `<span class="badges inl">${cls}</span>` : ''}</div>
      <button class="ghost small" data-act="allok" data-part="${esc(p.key)}">all OK</button></div>
    ${p.copies.map((c) => copyRow(p, c)).join('')}</section>`;
}

function copyRow(p, c) {
  const s = copyState(p, c), k = `${p.key}|${c.copy}`;
  return `<div class="lcopy${s.dirty ? ' dirty' : ''}" data-k="${esc(k)}">
    <span class="cn" title="orientation ${c.i >= 1000 ? 'relaxed' : '#' + c.i} · rule-book penalty ${fmt(c.pen, 2)}">${esc(p.name)}_${c.copy}</span>
    <span class="cpos muted">z ${fmt(c.lo?.[2], 0)}–${fmt(c.hi?.[2], 0)} mm</span>
    <span class="seg small cstate">${[['', '–', 'not checked'], ['ok', 'OK', 'printed well'], ['bad', 'defects', 'printed with defects']].map(([v, t, ti]) =>
      `<button data-act="state" data-v="${v}" class="${s.state === v ? 'on' : ''}" title="${ti}">${t}</button>`).join('')}</span>
    <input class="cnote" type="text" maxlength="500" placeholder="note" value="${esc(s.note)}" aria-label="note for ${esc(p.name)}_${c.copy}">
    ${s.state === 'bad' ? `<div class="chips cdef">${(ST?.defects || Object.keys(DEFECT_LABEL)).map((d) =>
      `<button class="tagchip${s.defects.has(d) ? ' on' : ''}" data-act="cdef" data-d="${esc(d)}" aria-pressed="${s.defects.has(d)}">${esc(label(DEFECT_LABEL, d))}</button>`).join('')}</div>` : ''}
    ${s.saved && !s.dirty ? '<span class="csaved ok" title="feedback saved">✓</span>' : ''}
  </div>`;
}

function findCopy(k) {
  const i = k.lastIndexOf('|'), key = k.slice(0, i), copy = +k.slice(i + 1);
  const p = job.parts.find((x) => x.key === key);
  return [p, p?.copies.find((c) => c.copy === copy)];
}

function editOf(k) {
  if (!edits[k]) { const [p, c] = findCopy(k); const s = copyState(p, c); edits[k] = { ...s, defects: new Set(s.defects) }; }
  edits[k].dirty = true;
  return edits[k];
}

function rerenderRow(k) {
  const el = $('fb-job').querySelector(`.lcopy[data-k="${CSS.escape(k)}"]`), [p, c] = findCopy(k);
  if (el && p) el.outerHTML = copyRow(p, c);
  syncDirty(); paintBuild();
}

function syncDirty() {
  const n = Object.values(edits).filter((e) => e.dirty && e.state).length;
  if ($('fb-save')) $('fb-save').disabled = !n;
  if ($('fb-dirty')) $('fb-dirty').textContent = n ? `${n} cop${n === 1 ? 'y' : 'ies'} changed` : '';
}

function onFeedbackClick(e) {
  const b = e.target.closest('[data-act]');
  if (!b) {
    const r = e.target.closest('rect[data-k]');
    if (r) jumpToRow(r.dataset.k);
    return;
  }
  const act = b.dataset.act, row = b.closest('.lcopy'), k = row?.dataset.k;
  if (act === 'state') { editOf(k).state = b.dataset.v; rerenderRow(k); }
  else if (act === 'cdef') { const s = editOf(k); if (s.defects.has(b.dataset.d)) s.defects.delete(b.dataset.d); else s.defects.add(b.dataset.d); rerenderRow(k); }
  else if (act === 'allok') {
    const p = job.parts.find((x) => x.key === b.dataset.part);
    p.copies.forEach((c) => { const kk = `${p.key}|${c.copy}`, s = copyState(p, c); if (!s.state || s.dirty) { editOf(kk).state = 'ok'; rerenderRow(kk); } });
  } else if (act === 'rate') { buildEdit.rating = +b.dataset.n; buildEdit.dirty = true; renderJob(); }
  else if (act === 'bdef') { const d = b.dataset.d; if (buildEdit.defects.has(d)) buildEdit.defects.delete(d); else buildEdit.defects.add(d); buildEdit.dirty = true; renderJob(); }
  else if (act === 'savebuild') saveBuild(b);
  else if (act === 'saveprints') savePrints(b);
  else if (act === 'training') openTraining(job.id, () => refreshStatus().catch(() => {}));   // web/training.js
}

function onFeedbackInput(e) {
  if (e.target.id === 'fb-bnote') {
    buildEdit.note = e.target.value; buildEdit.dirty = true;
    const sb = $('fb-job').querySelector('[data-act="savebuild"]'); if (sb) sb.disabled = !buildEdit.rating;
  } else if (e.target.classList.contains('cnote')) {
    const k = e.target.closest('.lcopy').dataset.k, s = editOf(k);
    s.note = e.target.value;
    e.target.closest('.lcopy').classList.add('dirty');
    syncDirty();
  }
}

async function savePrints(btn) {
  const items = Object.entries(edits).filter(([, e]) => e.dirty && e.state).map(([k, e]) => {
    const i = k.lastIndexOf('|');
    return { part: k.slice(0, i), copy: +k.slice(i + 1), ok: e.state === 'ok', defects: e.state === 'bad' ? [...e.defects] : [], note: e.note.trim() };
  });
  if (!items.length) return;
  btn.disabled = true;
  try {
    await api('/api/learn/print', { body: { job: job.id, items } });
    await refreshStatus();
    const id = job.id; job = null; await openJob(id); loadJobs();
  } catch (e) {
    btn.disabled = false; $('fb-dirty').innerHTML = `<span class="bad">⚠ ${esc(e.message)}</span>`;
  }
}

async function saveBuild(btn) {
  btn.disabled = true;
  try {
    await api('/api/learn/build', { body: { job: job.id, rating: buildEdit.rating, defects: [...buildEdit.defects], note: buildEdit.note.trim() } });
    await refreshStatus();
    const id = job.id; job = null; await openJob(id); loadJobs();
  } catch (e) {
    btn.disabled = false; alertIn(btn, e.message);
  }
}

const alertIn = (el, msg) => el.insertAdjacentHTML('afterend', `<span class="bad small"> ⚠ ${esc(msg)}</span>`);

/* top (XY) and front (XZ) view of the build: one rectangle per copy (its bounding box); hovering a copy row or part
   card highlights it here, a click on a rectangle scrolls to its row */
function layoutSvg(d) {
  const [X, Y, Z] = d.settings.box || [380, 284, 380];
  const used = Math.max(10, Math.min(Z, (d.build?.height_mm || Z) + 10));
  const W = 220, sx = W / X, hTop = Y * sx, hFront = used * sx, gap = 26;
  const rects = (view) => d.parts.flatMap((p) => p.copies.map((c) => {
    const [x0, y0, z0] = c.lo || [0, 0, 0], [x1, y1, z1] = c.hi || [0, 0, 0], k = `${p.key}|${c.copy}`;
    const [ry, rh] = view === 'top' ? [hTop - y1 * sx, (y1 - y0) * sx] : [hTop + gap + hFront - z1 * sx, (z1 - z0) * sx];
    return `<rect data-k="${esc(k)}" data-p="${esc(p.key)}" x="${(x0 * sx).toFixed(1)}" y="${ry.toFixed(1)}" width="${Math.max(1, (x1 - x0) * sx).toFixed(1)}"
      height="${Math.max(1, rh).toFixed(1)}" rx="1.5"><title>${esc(p.name)}_${c.copy}</title></rect>`;
  })).join('');
  return `<svg viewBox="-1 -16 ${W + 2} ${hTop + gap + hFront + 18}" width="${W + 2}" role="img">
    <text x="0" y="-5" class="lcap">top (X → , Y ↑)</text>
    <rect class="lbox" x="0" y="0" width="${W}" height="${hTop.toFixed(1)}"/>
    <text x="0" y="${(hTop + gap - 5).toFixed(1)}" class="lcap">front (X → , Z ↑) · ${fmt(used, 0)} mm shown</text>
    <rect class="lbox" x="0" y="${(hTop + gap).toFixed(1)}" width="${W}" height="${hFront.toFixed(1)}"/>
    <g class="lcopies">${rects('top')}${rects('front')}</g></svg>`;
}

function highlight(el) {
  const k = el?.dataset.k, p = el?.dataset.partCard;
  const hot = k || p ? { k: k || null, p: k ? null : p, dim: true } : null;
  if (JSON.stringify(hot) !== JSON.stringify(fb.hot)) { fb.hot = hot; paintBuild(); }
  const svg = $('fb-job').querySelector('.llayout svg');
  if (!svg) return;
  svg.querySelectorAll('rect[data-k]').forEach((r) => r.classList.toggle('hot', (k && r.dataset.k === k) || (!!p && r.dataset.p === p)));
  svg.classList.toggle('hl', !!(k || p));
}

function jumpToRow(k) {
  const row = $('fb-job').querySelector(`.lcopy[data-k="${CSS.escape(k)}"]`);
  if (row) { row.scrollIntoView({ block: 'center', behavior: 'smooth' }); row.classList.remove('flash'); void row.offsetWidth; row.classList.add('flash'); }
}

/* ---- the build in 3D (print feedback) */
function buildHost() {
  if (fb.host) return fb.host;
  const h = fb.host = document.createElement('div');
  h.className = 'lbview';
  h.setAttribute('aria-label', 'the build in 3D: hover a copy to see its name, click it to jump to its row');
  h.innerHTML = `<div class="lvcan"></div>
    <div class="ttl"><div class="toolbar lvtools"><div class="group">${VIEWS.map((v, i) =>
      `<button data-view="${v}" title="${v} view">${v[0].toUpperCase() + v.slice(1)}</button>`).join('')}<button data-fit title="fit the build into the view">⤢ Fit</button></div>
      <div class="group" role="radiogroup" aria-label="colour the copies by"><button data-by="part" role="radio" title="every part in its own colour (as its thumbnail)">Parts</button><button data-by="feedback" role="radio" title="not checked grey, OK green, defects red">Feedback</button></div></div></div>
    <div class="lvlegend" aria-hidden="true"></div>
    <div class="busy hidden"><i></i>loading the build …</div>`;
  h.querySelectorAll('[data-view]').forEach((b) => (b.onclick = () => { fb.view?.setView(b.dataset.view); viewBtns(b.dataset.view); }));
  h.querySelector('[data-fit]').onclick = () => fb.view?.fit();
  h.querySelectorAll('[data-by]').forEach((b) => (b.onclick = () => { fb.by = b.dataset.by; store.set('learnColourBy', fb.by); paintBuild(); }));
  return h;
}

function syncColourBy() {
  const h = fb.host;
  if (!h) return;
  h.querySelectorAll('[data-by]').forEach((b) => { b.classList.toggle('on', b.dataset.by === fb.by); b.setAttribute('aria-checked', String(b.dataset.by === fb.by)); });
  h.querySelector('.lvlegend').innerHTML = fb.by === 'feedback'
    ? '<span><i class="sw"></i>not checked</span><span><i class="sw ok"></i>OK</span><span><i class="sw bad"></i>defects</span><span class="muted">click a copy to find its row</span>'
    : '<span class="muted">each part in its own colour · hover a part card to find its copies · click a copy to find its row</span>';
}

function viewBtns(v) { fb.host?.querySelectorAll('[data-view]').forEach((b) => b.classList.toggle('on', b.dataset.view === v)); }

/* the 3D view in the job's slot: the same view for every job (one WebGL context), its model loaded once per job; the
   copies' boxes instead when the layout could not be loaded */
function mountBuild(d) {
  const slot = $('fb-job').querySelector('.lslot');
  if (!slot) return;
  if (fb.err && fb.loaded === d.id) { slot.replaceWith(boxesView(d)); return; }
  const h = buildHost();
  slot.replaceWith(h);
  if (!fb.view) {
    fb.view = new Viewer(h.querySelector('.lvcan'), { edges: true, ao: false, frameMode: 'parts', axesSize: 56, hoverHighlight: false,
      toolbar: () => h.querySelector('.lvtools'), onHover: onBuildHover, onClick: (hit) => { const k = hit?.object?.userData.copyKey; if (k) jumpToRow(k); } });
  } else fb.view.resize();
  if (fb.loaded !== d.id) loadBuild(d); else paintBuild();
}

function boxesView(d) {
  const el = document.createElement('div');
  el.className = 'llayout';
  el.setAttribute('aria-label', 'layout: top and front view; hover a copy to find it');
  el.innerHTML = `${layoutSvg(d)}<p class="muted small">no 3D view (${esc(fb.err || 'the layout could not be loaded')}): the copies' boxes</p>`;
  return el;
}

async function loadBuild(d) {
  const id = d.id, busy = fb.host.querySelector('.busy');
  Object.assign(fb, { loaded: id, err: null, hot: null }); fb.objs.clear();
  busy.classList.remove('hidden');
  try {
    const s = d.settings || {};
    fb.view.drawBox(s.box || [380, 284, 380], { xy: s.wall_xy ?? 0, floor: s.wall_z ?? 0, top: s.wall_top ?? s.wall_z ?? 0 });
    const res = await fb.view.loadModel(`/api/learn/job/${encodeURIComponent(id)}/layout.glb`, { kind: 'feedback', isCurrent: () => fb.loaded === id });
    if (!res || fb.loaded !== id) return;
    // the file names every copy as in the 3MF / STEP (name_copy); the loader sanitises node names
    const byName = new Map();
    for (const p of d.parts) for (const c of p.copies) byName.set(THREE.PropertyBinding.sanitizeNodeName(`${p.name}_${c.copy}`), `${p.key}|${c.copy}`);
    res.gltf.scene.traverse((o) => {
      if (!o.isMesh) return;
      let n = o;
      while (n && !byName.has(n.name)) n = n.parent;
      const k = n ? byName.get(n.name) : null;
      if (!k) return;
      o.userData.copyKey = k;
      if (!fb.objs.has(k)) fb.objs.set(k, []);
      fb.objs.get(k).push(o);
    });
    fb.view.setView('iso', true); viewBtns('iso');
    paintBuild();
    thumbnails(d);
  } catch (e) {
    if (fb.loaded !== id) return;
    fb.err = e.message || String(e);
    $('fb-job').querySelector('.lbview')?.replaceWith(boxesView(d));
  } finally {
    if (fb.loaded === id) busy.classList.add('hidden');
  }
}

/* the copies' look: by part, their part colours; by feedback, not checked grey, OK green, defects red. The highlighted
   copy (or part) lights up and, from the list, the others fade so it can be found in a full build */
function paintBuild() {
  syncColourBy();
  if (!fb.view || !job || fb.loaded !== job.id || fb.err) return;
  const css = getComputedStyle(document.documentElement), cv = (k, d) => new THREE.Color(css.getPropertyValue(k).trim() || d);
  const col = { ok: cv('--ok', '#4cc35e'), bad: cv('--bad', '#e8644e'), '': cv('--series-base', '#8b96a8') }, byFb = fb.by === 'feedback';
  const hot = fb.hot;
  for (const [k, objs] of fb.objs) {
    const [p, c] = findCopy(k);
    if (!p || !c) continue;
    const st = copyState(p, c).state, on = !!hot && (hot.k === k || hot.p === p.key), fade = !!hot?.dim && !on;
    for (const o of objs) {
      const m = o.material;
      if (!m) continue;
      const vc = !byFb;
      if (m.vertexColors !== vc || m.transparent !== fade) { m.vertexColors = vc; m.transparent = fade; m.needsUpdate = true; }
      m.color.set(byFb ? col[st] : 0xffffff);
      m.opacity = fade ? 0.18 : 1; m.depthWrite = !fade;
      m.emissive?.setHex(on ? 0x3a3a3a : 0x000000);                // brighter in its own colour
      o.children.forEach((x) => { if (x.userData.edge) x.visible = !fade; });
    }
  }
  fb.view.invalidate();
}

function onBuildHover(hit, ev) {
  const k = hit?.object?.userData.copyKey || null;
  $('fb-job').querySelectorAll('.lcopy.hot').forEach((r) => r.classList.remove('hot'));
  if (!k) {
    hideTip();
    if (fb.hot && !fb.hot.dim) { fb.hot = null; paintBuild(); }
    return;
  }
  const [p, c] = findCopy(k);
  if (!p || !c) return;
  const st = copyState(p, c).state;
  showTip(ev, `<b>${esc(p.name)}_${c.copy}</b><br><span class="k">${st === 'ok' ? 'printed well' : st === 'bad' ? 'printed with defects' : 'not checked yet'}
    · z ${fmt(c.lo?.[2], 0)}–${fmt(c.hi?.[2], 0)} mm · click: its row</span>`);
  $('fb-job').querySelector(`.lcopy[data-k="${CSS.escape(k)}"]`)?.classList.add('hot');
  if (fb.hot?.k !== k || fb.hot?.dim) { fb.hot = { k, p: null, dim: false }; paintBuild(); }
}

/* a thumbnail per part card, from the part's first copy in the loaded build (as imported, in its colour) */
async function thumbnails(d) {
  fb.tn = fb.tn || new Thumbnailer(96, 72);
  for (const p of d.parts) {
    const ck = `${d.id}|${p.key}`, o = fb.objs.get(`${p.key}|${p.copies[0]?.copy}`)?.[0];
    if (fb.thumbs.has(ck) || !o) continue;
    const ca = o.geometry.attributes.color;
    const color = ca ? `#${new THREE.Color(ca.getX(0), ca.getY(0), ca.getZ(0)).getHexString()}` : '#8fa3bf';
    const edge = o.children.find((x) => x.userData.edge);
    try {
      const url = await fb.tn.render({ g: o.geometry, e: edge?.geometry || null }, color);
      if (!url) continue;
      fb.thumbs.set(ck, url);
      while (fb.thumbs.size > 120) fb.thumbs.delete(fb.thumbs.keys().next().value);
      if (job?.id !== d.id) return;
      const slot = $('fb-job').querySelector(`[data-thumb="${CSS.escape(p.key)}"]`);
      if (slot) slot.innerHTML = `<img src="${url}" alt="">`;
    } catch { /* a thumbnail is optional */ }
  }
}

/* ================================================================== c) model */
async function renderModel() {
  const body = $('md-body');
  if (!ST) body.innerHTML = '<p class="muted">loading …</p>';
  try { await refreshStatus(); } catch (e) { body.innerHTML = `<p class="warn">⚠ ${esc(e.message)}</p>`; return; }
  const s = ST, m = s.model, lb = s.labels || {};
  const tile = (v, t, sub) => `<div class="stat"><b>${v}</b><span>${t}</span>${sub ? `<em>${sub}</em>` : ''}</div>`;
  const met = (k, name) => {
    const x = m?.metrics?.[k];
    if (!x) return '';
    return `<tr><td>${name}</td><td>${x.n}${k === 'build' ? ` (${x.builds} builds)` : ''}</td><td>${pct(x.agreement_rulebook)}</td><td><b>${pct(x.agreement_fit)}</b></td>
      <td>${x.agreement_cv === null || x.agreement_cv === undefined ? '<span class="muted">– (from 30 pairs)</span>' : `<b>${pct(x.agreement_cv)}</b>`}</td></tr>`;
  };
  const enough = s.pairs_train >= s.min_pairs || (s.build_units ?? s.rated_builds) >= s.min_builds;
  const sh = s.share, pl = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
  body.innerHTML = `
    <div class="lstats">
      ${tile(s.jobs, 'jobs logged', 'packed builds and parts-only records')}
      ${tile(lb.orient_pair || 0, 'orientation labels', `${s.pairs_decisive} A / B · ${s.pairs_other} equal or both bad${s.orient_edits ? ` · ${s.orient_edits} shown by turning, ${s.pairs_orient_edit ?? 0} of them training pairs` : ''}`)}
      ${tile(s.prints, 'copies with print feedback', `${s.pairs_print} training pairs`)}
      ${tile(s.rated_builds, `rated build${s.rated_builds === 1 ? '' : 's'}`, `${s.min_builds} needed for build weights`)}
    </div>
    ${s.flags != null ? `<p class="muted small" id="md-runs">Runs rated or flagged in the Result step: <b>${s.flagged_jobs}</b> (${s.rated_runs} rated${s.flags > s.flagged_jobs ? `; ${s.flags} ratings and flags` : ''}) ·
      layout edits: <b>${s.edits}</b> (${pl(s.pairs_edit, 'training pair')})${s.adjustments != null ? ` ·
      <span id="md-adj">adjustments in the editors: <b>${s.adjustments}</b> (${pl(s.adjustment_pairs, 'training pair')}${s.pairs_adjust_turn ? `, ${s.pairs_adjust_turn} of them turns` : ''})</span>` : ''}
      · build weights from ${s.build_units} of ${s.min_builds} rated builds, runs, edits and editor sessions${
      sh && (sh.configured || sh.sent) ? ` · shared with the knapsack team: ${pl(sh.sent, 'submission')}${sh.waiting ? `, ${sh.waiting} waiting` : ''}` : ''}</p>` : ''}
    <div class="lmcols">
      <section class="card"><h3>Training</h3>
        <p class="small">A model needs <b>${s.min_pairs}</b> decisive orientation pairs (A or B better; a copy that printed well also beats a copy of
          the same part in another orientation that showed defects) or <b>${s.min_builds}</b> rated builds. Now: <b>${s.pairs_train}</b> pair${s.pairs_train === 1 ? '' : 's'},
          <b>${s.rated_builds}</b> rated build${s.rated_builds === 1 ? '' : 's'}.</p>
        <div class="row"><button class="primary" data-act="train" id="md-train">Train</button>
          <span class="muted small">${enough ? 'enough data for a model' : `${Math.max(0, s.min_pairs - s.pairs_train)} more pairs or ${Math.max(0, s.min_builds - (s.build_units ?? s.rated_builds))} more rated builds`}</span></div>
        ${lastTrain ? `<div class="${lastTrain.ok ? 'ltrain ok-box' : 'warn'}" id="md-msg">${lastTrain.ok ? `model v${esc(lastTrain.model.version)} trained` : 'Not enough data yet – no model trained.'}</div>
          <pre class="llog" id="md-log">${lastTrain.log.map(esc).join('\n')}</pre>` : ''}
        ${m ? `<table class="tbl lmet"><thead><tr><th>agreement with the labels</th><th>pairs</th><th>rule book</th><th>learned</th><th>cross-validated</th></tr></thead>
          <tbody>${met('orient', 'orientation')}${met('build', 'build score')}</tbody></table>
          <p class="muted small">share of labelled pairs in which the better one also scores better – with the rule-book weights and with the learned multipliers;
          cross-validated = on pairs left out of the fit (5 folds).</p>` : ''}
      </section>
      <section class="card"><h3>Use in packing</h3>
        <label class="check top"><span class="switch"><input id="md-active" type="checkbox" ${s.active ? 'checked' : ''} ${m ? '' : 'disabled'}><span></span></span>
          <span><b>Use learned weights in packing</b><br><span class="muted">${m ? `${s.active ? 'on: the next Execute uses' : 'off: packing uses the rule book; switch on to use'} model v${esc(m.version)} (${esc(when(m.time))})`
            : 'train a model first'}</span></span></label>
        ${actMsg ? `<p class="warn">⚠ ${esc(actMsg)}</p>` : ''}
        <p class="muted small">The learned multipliers stay within ${s.bounds[0]}–${s.bounds[1]}× the rule-book weights. Hard constraints (L0), explicit part
          requirements (L1: face roles, load axis, holes critical, grouping) and unplaced copies are never learned; the L1 terms still decide
          labelled pairs with their fixed weight. The Parts step shows the orientation with the weights in use.</p>
        <h3 class="sp">Data</h3>
        <p class="small">Folder <span class="mono">${esc(s.dir)}</span><br><span class="muted">${s.app_dir ? 'set with --learn-dir' : 'KNAPSACK_LEARN_DIR or ~/.knapsack/learning; knapsack_app.py --learn-dir DIR sets another'}</span></p>
        <a class="ghost lbtn" href="/api/learn/export.zip" download id="md-export">Export data (zip)</a>
        <span class="muted small">job records, part meshes, labels and every trained model</span>
      </section>
    </div>
    <section class="card"><h3>Learned weight multipliers ${m ? `<span class="muted">model v${esc(m.version)} · ${esc(when(m.time))}</span>` : ''}</h3>
      ${m && Object.keys(m.orient || {}).length ? `<h4>Orientation terms</h4>${multChart(m.orient, s.orient_terms, TERM_SHORT, s.bounds)}` : ''}
      ${m && Object.keys(m.build || {}).length ? `<h4>Build-score terms</h4>${multChart(m.build, s.build_terms, BUILD_TERM_LABEL, s.bounds)}` : ''}
      ${!m ? '<p class="muted">No model trained yet: packing uses the rule-book weights (every multiplier 1×).</p>'
        : !Object.keys(m.orient || {}).length && !Object.keys(m.build || {}).length ? '<p class="muted">The model has no multipliers.</p>' : ''}
      ${m ? '<p class="muted small">Bars start at 1× (the rule-book weight): right = the term counts more than the rule book says, left = less. Terms without labelled differences stay 1× and are not listed.</p>' : ''}
    </section>`;
  body.querySelectorAll('.lmult [data-t]').forEach((g) => {
    g.addEventListener('mousemove', (e) => showTip(e, g.dataset.tip));
    g.addEventListener('mouseleave', hideTip);
  });
}

/* one series, one axis: log scale 0.5x .. 2x around the rule-book weight (1x); bars from 1x with a rounded data end */
function multChart(mult, order, names, bounds) {
  const keys = order.filter((k) => k in mult).concat(Object.keys(mult).filter((k) => !order.includes(k)));
  const [lo, hi] = bounds, L = 190, W = 300, R = 64, rowH = 22, bh = 9, top = 4;
  const span = Math.log2(hi / lo), x = (v) => L + (W * Math.log2(Math.max(lo, Math.min(hi, v)) / lo)) / span, x1 = x(1);
  const H = top + keys.length * rowH + 22;
  const ticks = [lo, Math.SQRT1_2, 1, Math.SQRT2, hi].filter((t) => t >= lo && t <= hi);
  const bar = (a, b, y) => {
    const r = Math.min(4, Math.abs(b - a), bh / 2), d = b >= a ? 1 : -1;
    if (Math.abs(b - a) < 0.5) return `<rect x="${(a - 1).toFixed(1)}" y="${y}" width="2" height="${bh}" class="b0"/>`;
    return `<path d="M${a.toFixed(1)},${y} H${(b - d * r).toFixed(1)} Q${b.toFixed(1)},${y} ${b.toFixed(1)},${y + r} V${y + bh - r} Q${b.toFixed(1)},${y + bh} ${(b - d * r).toFixed(1)},${y + bh} H${a.toFixed(1)} Z"/>`;
  };
  const rows = keys.map((k, i) => {
    const v = mult[k], y = top + i * rowH, rid = ruleOf(k), name = label(names, k);
    const tip = `<b>${esc(name)}</b>${rid ? ` <span class="k">${esc(rid)}</span>` : ''}<br>weight × ${fmt(v, 2)} · ${v > 1.005 ? 'counts more than' : v < 0.995 ? 'counts less than' : 'as'} the rule book`;
    return `<g data-t="${esc(k)}" data-tip="${esc(tip)}"><rect class="hit" x="0" y="${y - 3}" width="${L + W + R}" height="${rowH}"/>
      <text x="${L - 10}" y="${y + bh - 1}" class="tl">${esc(name)}<tspan class="tm"> ${esc(rid)}</tspan></text>
      <g class="bar">${bar(x1, x(v), y)}</g>
      <text x="${L + W + 8}" y="${y + bh - 1}" class="tv">×${fmt(v, 2)}</text></g>`;
  }).join('');
  const yb = top + keys.length * rowH - 4;
  const axis = ticks.map((t) => `<line class="${t === 1 ? 'base' : t === lo || t === hi ? 'bound' : 'gridl'}" x1="${x(t).toFixed(1)}" x2="${x(t).toFixed(1)}" y1="0" y2="${yb}"/>
      ${[lo, 1, hi].includes(t) ? `<text x="${x(t).toFixed(1)}" y="${yb + 14}" class="ta">${t === 1 ? '1× rule book' : `${fmt(t, 1)}× bound`}</text>` : ''}`).join('');
  return `<div class="lmult"><svg viewBox="0 0 ${L + W + R} ${H}" width="${L + W + R}" role="img" aria-label="learned multipliers per term">${axis}${rows}</svg></div>`;
}

function showTip(e, html) {
  const t = $('lt-tip'), r = $('learn-dlg').getBoundingClientRect();
  t.innerHTML = html; t.classList.remove('hidden');
  t.style.left = `${Math.min(e.clientX - r.left + 14, r.width - 280)}px`; t.style.top = `${e.clientY - r.top + 12}px`;
}
function hideTip() { $('lt-tip').classList.add('hidden'); }

function onModelClick(e) {
  const b = e.target.closest('[data-act]');
  if (b?.dataset.act === 'train') train(b);
}

async function train(btn) {
  btn.disabled = true; btn.textContent = 'training …';
  try {
    lastTrain = await api('/api/learn/train', { body: {} });
    ST = lastTrain.status;
  } catch (e) {
    lastTrain = { ok: false, log: [`⚠ ${e.message}`] };
  }
  await renderModel();
}

async function activate(on) {
  try {
    const d = await api('/api/learn/activate', { body: { on } });
    ST = d.status; actMsg = '';
  } catch (e) {
    actMsg = e.message;
  }
  await renderModel();
}
