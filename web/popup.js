/* the part popup: opens after each upload (one after the other) and on "Edit". 3D view of the part as imported and
   in its rule-book orientation (penalty + explanation), the part's settings and its face roles: pick a face -> the
   server grows the smooth region around it up to sharp edges (knapsack_rules.segment_region) -> choose its role.
   Issues (I): the issue map of the part as imported and in the rule-book orientation, live with settings and faces.
   Knapsack 6: in the rule-book view the part can be turned (±90° about X / Y / Z, keys T Y R with Shift the other
   way, the rings of the rotate gizmo, G) to see how another orientation rates: the issue bar compares the rule book's
   orientation with yours (GET /api/part/<uid>/rate - the packer's numbers for this part's settings), the faces show
   their issues. A try only: nothing is stored, the packer chooses its own orientation. */
import { Viewer, THREE, VIEWS, prepGeometry, fetchGLB, firstGeometry, viewerColor, partColor } from './viewer.js';
import { $, esc, api, store, GOALS, fmt, penaltyWord, goalPercents, rebalanceGoals, goalFactor, learnedTag } from './util.js';
import { IssueLegend, issueGeometry, paint, decodeMask, faceTip, rotation4 } from './issues.js';
import { Rater, Turner, issueBar, rateQuery, axisR, mul3, sameR, boxOf, outOfView, fitAround, wholePart, SNAP_DEG } from './rater.js';

let CFG = null, ctx = null, view = null, cur = null, legend = null;
let issuesOn = store.get('pdIssues', true);
let turner = null, rater = null, pRing = store.get('pdRing', false), pSnap = store.get('pdSnap', true);   // rings: off until asked (G)
const geoCache = new Map();          // uid -> promise of the prepared geometry of mesh.glb (part coordinates)
const AXES = { x: [1, 0, 0], y: [0, 1, 0], z: [0, 0, 1] };
const GROUPED_HINT = 'Copies side by side in one neighbourhood, bottoms in one plane or staggered a few mm (the run setting), same orientation up to a Z rotation, '
  + 'shuffled so they do not line up on the same XY coordinates (U-GROUP, HP56 p17).';
const SCATTERED_HINT = 'Copies go wherever they fit best and fill the gaps (default).';

/* creased geometry of a part in its own coordinates (shared with the card thumbnails) */
export function partGeometry(uid) {
  if (!geoCache.has(uid)) {
    const p = fetchGLB(`/api/part/${uid}/mesh.glb`).then(({ gltf }) => prepGeometry(firstGeometry(gltf)));
    p.catch(() => geoCache.delete(uid));
    geoCache.set(uid, p);
  }
  return geoCache.get(uid);
}
export function forgetGeometry(uid) { geoCache.delete(uid); }

/* ctx: { buildSettings(), badges(part), openRules(tab, id), roleLabel(role) } */
export function initPopup(cfg, context) {
  CFG = cfg; ctx = context;
  const dlg = $('part-dlg');
  dlg.addEventListener('cancel', (e) => { e.preventDefault(); if (cur?.pick) setPick(null); else close('cancel'); });
  $('pd-cancel').onclick = () => close('cancel');
  $('pd-confirm').onclick = () => close('confirm');
  $('pd-remove').onclick = () => close('remove');
  $('pd-rest').onclick = () => close('rest');
  document.querySelectorAll('#pd-tabs button').forEach((b) => (b.onclick = () => showTab(b.dataset.pv)));
  document.querySelectorAll('#pd-tools [data-view]').forEach((b) => (b.onclick = () => view.setView(b.dataset.view)));
  $('pd-fit').onclick = () => view.fit();
  $('pd-edges').onclick = () => { view.setEdges(!view.showEdges); syncTools(); };
  $('pd-xray').onclick = () => { view.setXray(!view.xray); syncTools(); };
  $('pd-ao').onclick = () => { view.setAO(!view.ao); syncTools(); };
  $('pd-issues').onclick = () => setIssues(!issuesOn);
  legend = new IssueLegend($('pd-legend'), (hidden) => {
    for (const d of Object.values(cur?.iss || {})) if (d?.prep) paint(d.prep.g.attributes.color, d.maskArr, hidden);
    const g = cur?.ruleObj?.geometry;                 // the turned part's own colours
    if (turnedP(cur) && g?.userData.mask && g.attributes.color) paint(g.attributes.color, g.userData.mask, hidden);
    view.invalidate();
  });
  $('pd-pick').onclick = () => setPick(cur?.pick === 'face' ? null : 'face');
  $('pd-axis-pick').onclick = () => setPick(cur?.pick === 'axis' ? null : 'axis');
  // form
  $('pd-qty').oninput = () => { cur.qty = Math.max(0, parseInt($('pd-qty').value || '0', 10)); };
  document.querySelectorAll('#pd-qtybox [data-d]').forEach((b) => (b.onclick = () => {
    cur.qty = Math.max(0, (parseInt($('pd-qty').value || '0', 10) || 0) + +b.dataset.d); $('pd-qty').value = cur.qty;
  }));
  $('pd-goal').innerHTML = '<option value="build">as build</option>' + Object.entries(CFG.priorities).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('');
  $('pd-goal').onchange = (e) => {
    const r = cur.rules, v = e.target.value;
    if (v === 'build') { delete r.priority; delete r.emphasis; } else r.priority = v;
    if (v === 'custom' && !r.emphasis) r.emphasis = goalPercents(ctx.buildSettings().emphasis || CFG.emphasis_presets.balanced);
    syncForm(); changed();
  };
  $('pd-emph').innerHTML = GOALS.map((g) => `<label class="mini"><span>${esc(CFG.goals[g])}</span><input type="range" min="0" max="100" step="1" data-g="${g}" aria-label="share of ${esc(CFG.goals[g])}"><output></output></label>`).join('')
    + '<p class="hint small">One mix: the three shares add up to 100 %; each is the factor of that goal\'s rule weights.</p>';
  // the three bars are one mix (shares add up to 100 %): moving one rebalances the other two
  const emphOf = () => Object.fromEntries([...$('pd-emph').querySelectorAll('input')].map((x) => [x.dataset.g, +x.value]));
  const showEmph = (p) => $('pd-emph').querySelectorAll('input').forEach((x) => { x.value = p[x.dataset.g]; x.nextElementSibling.textContent = goalFactor(p[x.dataset.g]); });
  let emphPrev = null;
  $('pd-emph').querySelectorAll('input').forEach((inp) => {
    inp.onpointerdown = inp.onfocus = () => { emphPrev = goalPercents(cur.rules.emphasis || emphOf()); };
    inp.oninput = () => showEmph(rebalanceGoals(emphPrev || emphOf(), inp.dataset.g, inp.value));
    inp.onchange = () => { cur.rules.emphasis = emphOf(); emphPrev = cur.rules.emphasis; changed(); };
  });
  segment('pd-qmode', (v) => { if (v === 'build') delete cur.rules.quality; else cur.rules.quality = +$('pd-q').value / 100; syncForm(); changed(); });
  $('pd-q').oninput = () => { cur.rules.quality = +$('pd-q').value / 100; $('pd-q-v').textContent = `${$('pd-q').value} %`; };
  $('pd-q').onchange = () => changed();
  $('pd-gap').onchange = (e) => { const v = parseFloat(e.target.value); if (v > 0) cur.rules.gap = v; else delete cur.rules.gap; };
  $('pd-orient').innerHTML = Object.entries(CFG.orient_rules).map(([k, v]) => `<button data-v="${k}" title="${esc(v)}">${esc(v.split(' (')[0].replace(' only', ''))}</button>`).join('');
  segment('pd-orient', (v) => {
    cur.rules.orientation = v;
    if (v === 'auto' || v === 'free') {           // the packer chooses: no orientation of the user's (rules R, a turn)
      delete cur.rules.R;
      if (cur.turn) { cur.turn = null; rater.reset(); }
    }
    syncForm(); changed();
  });
  // copies of this part: scattered (default, no key) or grouped (U-GROUP); v4 has no build-level default any more
  segment('pd-group', (v) => { if (v === 'grouped') cur.rules.grouping = v; else delete cur.rules.grouping; syncForm(); });
  $('pd-crit').onchange = (e) => { cur.rules.critical = e.target.checked; };
  $('pd-holes').onchange = (e) => { if (e.target.checked) cur.rules.holes_critical = true; else delete cur.rules.holes_critical; changed(); };
  $('pd-axis').onchange = (e) => {
    const v = e.target.value;
    if (v === 'none') delete cur.rules.load_axis; else if (AXES[v]) cur.rules.load_axis = AXES[v].slice();
    syncForm(); drawOverlays(); changed();
  };
  $('pd-role').innerHTML = Object.entries(CFG.rulebook.face_roles).map(([k, v]) => `<option value="${k}" title="${esc(v)}">${esc(ctx.roleLabel(k))}</option>`).join('');
  $('pd-role').value = CFG.rulebook.face_roles[store.get('faceRole', 'cosmetic')] ? store.get('faceRole', 'cosmetic') : 'cosmetic';
  $('pd-role').onchange = (e) => store.set('faceRole', e.target.value);
}

function segment(id, fn) {
  $(id).querySelectorAll('button').forEach((b) => (b.onclick = () => fn(b.dataset.v)));
}
const setSeg = (id, v) => $(id).querySelectorAll('button').forEach((b) => b.classList.toggle('on', b.dataset.v === v));

function ensureViewer() {
  if (view) return;
  view = new Viewer($('pd-viewer'), {
    ortho: store.get('ortho', true), edges: store.get('edges', true), ao: store.get('ao', true), axesSize: 76,
    toolbar: () => $('pd-tools'), topPad: 56, botPad: 8,
    onClick: (hit) => picked(hit),
    onHover: (hit, ev) => { $('pd-viewer').style.cursor = cur?.pick ? (hit ? 'crosshair' : 'not-allowed') : ''; issueTip(hit, ev); },
    hoverHighlight: false,
  });
  turner = new Turner(view, { onDrag: (R) => turnDrag(R), onRelease: (R) => turnTo(R, true),
    shown: () => cur?.tab === 'rule' && !!cur?.ruleObj, size: 1.2 });
  turner.setSnap(pSnap); turner.setOn(pRing);
  rater = new Rater((R, full, c) => `/api/part/${c.part.uid}/rate?${rateQuery(R, full)}&${previewQuery(c)}`, turnRated,
    (e, q) => { if (q.ctx === cur && cur.turn) { cur.turn.err = e.message; renderExplain(); } });
  $('pd-explain').addEventListener('click', onTurnClick);
}

function syncTools() {
  $('pd-edges').classList.toggle('on', view.showEdges);
  $('pd-xray').classList.toggle('on', view.xray);
  $('pd-ao').classList.toggle('on', view.ao);
  $('pd-issues').classList.toggle('on', issuesOn);
}

/* hover in the issue map: the problems of the face under the cursor */
function issueTip(hit, ev) {
  const tip = $('pd-tip'), mask = hit?.object.geometry.userData.mask;
  if (!mask || cur?.pick || hit.faceIndex == null) { tip.classList.add('hidden'); return; }
  const r = $('pd-viewer').getBoundingClientRect();
  tip.innerHTML = faceTip(mask[hit.faceIndex]);
  tip.style.left = `${Math.min(ev.clientX - r.left, r.width - 360)}px`; tip.style.top = `${Math.min(ev.clientY - r.top, r.height - 150)}px`;
  tip.classList.remove('hidden');
}

function setIssues(on) {
  issuesOn = on; store.set('pdIssues', on); syncTools();
  $('pd-tip').classList.add('hidden');
  if (cur) showTab(cur.tab, false, true);
}

/* open the popup for a part; resolves with 'confirm' | 'cancel' | 'remove' | 'rest' */
export function editPart(part, { queued = 0, fresh = false } = {}) {
  ensureViewer();
  return new Promise((resolve) => {
    cur = { part, rules: JSON.parse(JSON.stringify(part.rules || {})), qty: part.qty, resolve, tab: 'part', pick: null,
      seq: 0, iseq: 0, rule: null, iss: null, obj: null, fresh, ruleObj: null, turn: null };
    rater.reset(); turner.attach([]); turner.clearGhost();
    legend.hidden.clear(); legend.hide(); $('pd-tip').classList.add('hidden');
    const i = part.info || {};
    $('pd-swatch').style.background = partColor(part.color);   // the part colour in the theme's step
    $('pd-name').textContent = part.name;
    $('pd-meta').textContent = `${part.source || ''} · ${(i.dims || []).join(' × ')} mm${i.volume_cm3 ? ` · ${i.volume_cm3} cm³` : ''}${i.wall_mm ? ` · wall ≈ ${i.wall_mm} mm` : ''} · ${i.triangles} triangles · ${i.brep ? 'B-rep' : 'mesh'}`;
    $('pd-badges').innerHTML = ctx.badges(part);
    setQueued(queued);
    $('pd-cancel').textContent = fresh ? 'Keep defaults' : 'Cancel';
    $('pd-cancel').title = fresh ? 'close without changes: the part keeps the default settings' : 'close without saving the changes';
    $('pd-explain').innerHTML = '<p class="muted">computing the rule-book orientation …</p>';
    syncForm(); renderFaces();
    $('part-dlg').showModal();
    document.querySelector('#part-dlg .pd-form').scrollTop = 0;     // every part opens at the top of its form
    syncTools();
    showTab('part', true);
    fillFaceIds().then(() => { renderFaces(); drawOverlays(); });
    refreshRule(); refreshIssues();
  });
}

/* parts waiting for their popup (also called when more uploads arrive while a popup is open) */
export function setQueued(queued) {
  $('pd-queue').textContent = queued ? `${queued} more part${queued > 1 ? 's' : ''} waiting` : '';
  $('pd-queue').classList.toggle('hidden', !queued);
  $('pd-rest').classList.toggle('hidden', !queued);
  $('pd-rest').textContent = `Defaults for the other ${queued}`;
  $('pd-rest').title = `confirm this part; the other ${queued} keep the default settings (edit them later on their cards)`;
}

function close(how) {
  if (!cur) return;
  const c = cur;
  setPick(null);
  $('part-dlg').close();
  if (how === 'confirm' || how === 'rest') {       // 'rest' confirms this part, the waiting ones keep their defaults
    if (turnedP(c)) {                              // the turned orientation is the part's from now on (rules R): kept
      const mode = c.rules.orientation || 'auto'; // ('fixed'), or the start of its turns about Z ('upright')
      c.rules = { ...c.rules, R: c.turn.R.map((r) => r.map((x) => Math.round(x * 1e9) / 1e9)),
        orientation: mode === 'upright' ? 'upright' : 'fixed' };
    }
    c.part.rules = c.rules; c.part.qty = c.qty;
  }
  cur = null;
  rater.reset(); turner.attach([]); turner.clearGhost();
  view.setContent(null);
  legend.hide(); $('pd-tip').classList.add('hidden');
  c.resolve(how);
}

/* ---------- views: as imported / rule-book orientation (keepView: live update, the camera stays) */
async function showTab(tab, first, keepView) {
  if (!cur) return;
  cur.tab = tab;
  document.querySelectorAll('#pd-tabs button').forEach((b) => b.classList.toggle('on', b.dataset.pv === tab));
  syncLegend();
  if (tab === 'part') {
    setPick(cur.pick);
    const c = cur, prep = await partGeometry(c.part.uid).catch((e) => { label(`⚠ ${esc(e.message)}`); return null; });
    if (!prep || cur !== c || c.tab !== 'part') return;
    c.prep = prep;
    const mesh = partMesh(c, null);
    view.setContent(mesh, 'part');
    c.obj = mesh;
    view.content.updateMatrixWorld(true);
    view.drawPlate(view.frameBox3());
    drawOverlays();
    if (!keepView) view.setView(first ? 'iso' : view.curView, first);
    label(c.pick ? pickHint() : issueOn(c, 'imported')
      ? `Issue map as imported · penalty ${fmt(c.iss.imported.penalty, 2)} · hover a face for its problems; face roles are outlined`
      : 'The part as imported (its own coordinates). Pick faces here; the rule-book view shows where they end up.');
  } else {
    setPick(null);
    cur.obj = null;
    if (turnedP(cur)) await showTurned(keepView);
    else if (issueOn(cur, 'best')) await showRuleIssues(keepView);
    else if (cur.rule) await showRule(keepView);
    else label('computing …');
  }
  syncTurner();
  renderExplain();
}

const issueOn = (c, orient) => issuesOn && !!c?.iss?.[orient];

/* the part's mesh in part coordinates (R = null) or turned by R, centred on the grid and standing on it; with the issue
   colours of that orientation when the issue map is on (the coloured geometry is kept with the map: legend toggles
   repaint it in place) */
function partMesh(c, R) {
  const d = issueOn(c, R ? 'best' : 'imported') ? c.iss[R ? 'best' : 'imported'] : null;
  const prep = d ? (d.prep ||= issueGeometry(c.prep, d.maskArr, legend.hidden)) : c.prep;
  const mesh = view.dress(new THREE.Mesh(), prep, c.part.color);
  if (R) mesh.quaternion.setFromRotationMatrix(rotation4(R));
  mesh.updateMatrixWorld(true);
  const b = new THREE.Box3().setFromBufferAttribute(prep.g.attributes.position);
  if (R) b.copy(new THREE.Box3().setFromObject(mesh, true));
  const ctr = b.getCenter(new THREE.Vector3());
  mesh.position.set(-ctr.x, -ctr.y, -b.min.z);
  mesh.name = c.part.name;
  return mesh;
}

async function showRuleIssues(keepView) {
  const c = cur, d = c.iss.best;
  c.prep = c.prep || await partGeometry(c.part.uid).catch(() => null);
  if (!c.prep || cur !== c || c.tab !== 'rule') return;
  c.ruleObj = partMesh(c, d.R);
  view.setContent(c.ruleObj, 'rule');
  view.content.updateMatrixWorld(true);
  view.drawPlate(view.frameBox3());
  drawAxisArrow(d.R);
  if (!keepView) view.setView(view.curView || 'iso', false);
  label(`Issue map in the rule-book orientation${learnedTag(d.learned)} · penalty ${fmt(d.penalty, 2)} · hover a face for its problems`);
}

/* the legend of the shown orientation */
function syncLegend() {
  const c = cur, orient = c?.tab === 'rule' ? 'best' : 'imported';
  if (c?.tab === 'rule' && turnedP(c)) {                // turned: the issues of the exact rating of the turn
    const d = c.turn.full;
    if (!issuesOn || !c.turn.mask || !d) { legend.hide(); $('pd-tip').classList.add('hidden'); return; }
    legend.render(Object.fromEntries((d.issues || []).map((r) => [r.key, r.share])), wholePart(d),
      { title: 'Printing issues', sub: `turned by you · penalty ${fmt(d.penalty, 2)}` });
    return;
  }
  if (!issueOn(c, orient)) { legend.hide(); $('pd-tip').classList.add('hidden'); return; }
  const d = c.iss[orient];
  legend.render(Object.fromEntries(d.issues.map((r) => [r.key, r.share])), d.part,
    { title: 'Printing issues', sub: `${orient === 'best' ? `rule-book orientation${learnedTag(d.learned)}` : 'as imported'} · penalty ${fmt(d.penalty, 2)}` });
}

/* issue maps of both orientations for the popup's current settings and faces (GET /api/part/<uid>/issues) */
async function refreshIssues() {
  if (!cur) return;
  const c = cur, seq = ++c.iseq, q = previewQuery(c);
  try {
    const [imported, best] = await Promise.all(['imported', 'best'].map((o) => api(`/api/part/${c.part.uid}/issues?orient=${o}&${q}`)));
    if (cur !== c || seq !== c.iseq) return;
    for (const d of [imported, best]) d.maskArr = decodeMask(d.mask);
    for (const d of Object.values(c.iss || {})) d?.prep?.g.dispose();      // the colour buffers of the old maps
    c.iss = { imported, best };
    if (issuesOn) showTab(c.tab, false, view.content.userData.kind === (c.tab === 'rule' ? 'rule' : 'part'));
  } catch (e) {
    if (cur === c) label(`⚠ issue map: ${esc(e.message)}`);
  }
}

/* the query of the preview endpoints: build settings and the popup's (unconfirmed) part rules */
function previewQuery(c) {
  const rules = { ...c.rules, faces: (c.rules.faces || []).map(({ role, point, normal, crease_deg, drift_deg }) => ({ role, point, normal, crease_deg, drift_deg })) };
  return `settings=${encodeURIComponent(JSON.stringify(ctx.buildSettings()))}&rules=${encodeURIComponent(JSON.stringify(rules))}`;
}

async function showRule(keepView) {
  const c = cur;
  if (!c?.rule || c.tab !== 'rule') return;
  c.prep = c.prep || await partGeometry(c.part.uid).catch(() => null);
  if (cur !== c || c.tab !== 'rule') return;
  if (c.prep && c.rule.R) {                           // the part's own geometry turned by R: the gizmo turns it from there
    c.ruleObj = partMesh(c, c.rule.R);
    view.setContent(c.ruleObj, 'rule');
  } else {
    c.ruleObj = null;
    await view.loadModel(c.rule.buf.slice(0), { kind: 'rule' });
  }
  view.content.updateMatrixWorld(true);
  view.drawPlate(view.frameBox3());
  drawAxisArrow(c.rule.R);
  if (!keepView) view.setView(view.curView || 'iso', false);
  label(`Rule-book orientation · ${c.rule.ext.join(' × ')} mm · penalty ${fmt(c.rule.pen, 2)}`);
}

function label(html) { const el = $('pd-label'); el.innerHTML = html; el.classList.toggle('hidden', !html); }

/* ---------- rule-book orientation: penalty and explanation (X-Explain of /api/part/<uid>/glb) */
let ruleTimer = null;
function changed() { clearTimeout(ruleTimer); ruleTimer = setTimeout(() => { refreshRule(); refreshIssues(); }, 350); }

async function refreshRule() {
  if (!cur) return;
  const c = cur, seq = ++c.seq;
  $('pd-busy').classList.remove('hidden');
  const url = `/api/part/${c.part.uid}/glb?${previewQuery(c)}`;
  try {
    const r = await fetch(url);
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'preview failed');
    const buf = await r.arrayBuffer();
    if (cur !== c || seq !== c.seq) return;
    const hj = (k, d) => { try { return JSON.parse(r.headers.get(k) || '') ?? d; } catch { return d; } };
    c.rule = { buf, pen: +r.headers.get('X-HP-Penalty'), explain: hj('X-Explain', []), R: hj('X-Rotation', null), ext: hj('X-Extents', []),
      learned: r.headers.get('X-Learned') || '' };
    if (c.turn) {                                   // the settings changed: both sides rated again with them
      c.turn.R0 = c.rule.R || c.turn.R0; c.turn.init = c.turn.init0 = null; c.turn.init0Asked = false;
      rateInit(c); rater.rate(c.turn.R, true, c);
    }
    renderExplain();
    if (c.tab === 'rule' && !issueOn(c, 'best') && !turnedP(c)) await showRule(view.content.userData.kind === 'rule');
  } catch (e) {
    if (cur === c) $('pd-explain').innerHTML = `<p class="warn">⚠ ${esc(e.message)}</p>`;
  } finally {
    if (cur === c && seq === c.seq) $('pd-busy').classList.add('hidden');
  }
}

function renderExplain() {
  const c = cur;
  if (!c) return;
  if (turnedP(c)) { renderTurnExplain(); return; }
  if (!c.rule) return;
  const ex = c.rule.explain.filter((e) => e[4] > 0.004).slice(0, 7);
  const max = Math.max(0.05, ...ex.map((e) => e[4]));
  const mode = c.rules.orientation || 'auto';
  $('pd-explain').innerHTML = `${turnBar(c)}<div class="pen"><b class="${c.rule.pen < 0.3 ? 'good' : c.rule.pen < 1 ? '' : 'bad'}">${fmt(c.rule.pen, 2)}</b>
      <span>penalty of the ${mode === 'auto' || mode === 'upright' ? 'rule-book' : c.rules.R ? 'kept (turned by you)' : 'imported'} orientation · ${penaltyWord(c.rule.pen)}<br>
      <span class="muted">0 = ideal · weighted sum of the rule terms for this part's goal${learnedTag(c.rule.learned)}</span></span>
      <button class="ghost small" id="pd-seerule">show ▸</button></div>
    ${ex.length ? `<div class="bars">${ex.map(([k, rid, v, w, cn]) => `<div class="brow" title="${esc(k)} = ${v} × weight ${w}">
        <span class="bl"><a href="#" data-rule="${esc(rid)}">${esc(rid || k)}</a> <span class="muted">${esc(k)}</span></span>
        <span class="bt"><i style="width:${((100 * cn) / max).toFixed(1)}%"></i></span><span class="bv">${cn.toFixed(2)}</span></div>`).join('')}</div>`
      : '<p class="muted">no rule term costs anything in this orientation</p>'}`;
  $('pd-seerule').onclick = () => showTab('rule');
  $('pd-explain').querySelectorAll('[data-rule]').forEach((a) => (a.onclick = (e) => { e.preventDefault(); ctx.openRules('catalogue', a.dataset.rule); }));
}

/* ---------- form */
function syncForm() {
  const r = cur.rules;
  $('pd-qty').value = cur.qty;
  $('pd-goal').value = r.priority || 'build';
  $('pd-emph').classList.toggle('hidden', r.priority !== 'custom');
  const ep = goalPercents(r.emphasis || CFG.emphasis_presets.balanced);
  $('pd-emph').querySelectorAll('input').forEach((x) => { x.value = ep[x.dataset.g]; x.nextElementSibling.textContent = goalFactor(ep[x.dataset.g]); });
  setSeg('pd-qmode', r.quality != null ? 'own' : 'build');
  $('pd-q').classList.toggle('hidden', r.quality == null); $('pd-q-v').classList.toggle('hidden', r.quality == null);
  $('pd-q').value = Math.round(100 * (r.quality ?? ctx.buildSettings().quality ?? 0.5));
  $('pd-q-v').textContent = `${$('pd-q').value} %`;
  const bs = ctx.buildSettings();
  $('pd-gap').value = r.gap ?? ''; $('pd-gap').placeholder = `as build (${bs.gap} mm)`;
  setSeg('pd-orient', r.orientation || 'auto');
  setSeg('pd-group', r.grouping === 'grouped' ? 'grouped' : 'scattered');
  $('pd-group-hint').textContent = r.grouping === 'grouped' ? GROUPED_HINT : SCATTERED_HINT;
  $('pd-crit').checked = !!r.critical; $('pd-holes').checked = !!r.holes_critical;
  const la = r.load_axis, key = !la ? 'none' : Object.keys(AXES).find((k) => AXES[k].every((x, i) => Math.abs(x - la[i]) < 1e-6)) || 'custom';
  $('pd-axis').querySelector('option[value="custom"]').hidden = key !== 'custom';
  $('pd-axis').value = key;
  $('pd-axis-v').textContent = key === 'custom' ? `[${la.map((x) => x.toFixed(2)).join(', ')}]` : '';
}

/* ---------- face roles */
function pickHint() {
  return cur.pick === 'axis' ? '<b>Pick the load axis</b>: click a face, its normal becomes the axis · Esc cancels'
    : `<b>Pick a face</b> (${esc(ctx.roleLabel($('pd-role').value))}): click the surface · the region grows to the sharp edges · Esc cancels`;
}
function setPick(mode) {
  if (!cur) return;
  cur.pick = mode;
  $('pd-pick').classList.toggle('on', mode === 'face'); $('pd-axis-pick').classList.toggle('on', mode === 'axis');
  $('pd-pick').textContent = mode === 'face' ? 'Click the face … (Esc)' : '＋ Pick a face';
  if (mode && cur.tab !== 'part') { showTab('part'); return; }
  $('pd-viewer').classList.toggle('picking', !!mode);
  if (cur.tab === 'part') label(mode ? pickHint() : '');
}

async function picked(hit) {
  if (!cur?.pick || !hit || !cur.obj || hit.object !== cur.obj) return;
  const c = cur, { p, n } = Viewer.localHit(hit, c.obj), mode = c.pick;
  setPick(null);
  if (mode === 'axis') {
    c.rules.load_axis = [n.x, n.y, n.z].map((x) => +x.toFixed(5));
    syncForm(); drawOverlays(); changed(); return;
  }
  const f = { role: $('pd-role').value, point: [p.x, p.y, p.z].map((x) => +x.toFixed(4)), normal: [n.x, n.y, n.z].map((x) => +x.toFixed(5)), crease_deg: 25, drift_deg: 70 };
  label('growing the region …');
  try {
    await grow(c, f);
    (c.rules.faces = c.rules.faces || []).push(f);
    renderFaces(); drawOverlays(); changed();
    label(`${esc(ctx.roleLabel(f.role))}: ${f.face_ids.length} triangles, ${fmt(f._info.area_mm2 / 100, 1)} cm²${f._info.planar ? ', planar' : ''}`);
  } catch (e) { label(`⚠ ${esc(e.message)}`); }
}

async function grow(c, f) {
  const d = await api(`/api/part/${c.part.uid}/region`, { body: { point: f.point, normal: f.normal, crease_deg: f.crease_deg, drift_deg: f.drift_deg } });
  f.face_ids = d.face_ids; f._info = d.info;
}

async function fillFaceIds() {
  const c = cur;
  for (const f of c.rules.faces || []) if (!f.face_ids?.length) { try { await grow(c, f); } catch { /* shown without highlight */ } }
}

function renderFaces() {
  const faces = cur.rules.faces || [], colors = CFG.face_role_colors;
  $('pd-faces').innerHTML = faces.length ? faces.map((f, i) => `<div class="face" data-i="${i}">
      <i class="sw" style="background:${colors[f.role] || '#d55181'}"></i>
      <select class="frole" aria-label="face role">${Object.keys(CFG.rulebook.face_roles).map((k) => `<option value="${k}" ${k === f.role ? 'selected' : ''}>${esc(ctx.roleLabel(k))}</option>`).join('')}</select>
      <span class="finfo">${f.face_ids ? `${f.face_ids.length} tri.` : '–'}${f._info ? ` · ${fmt(f._info.area_mm2 / 100, 1)} cm²${f._info.planar ? ' · planar' : ''}` : ''}</span>
      <label class="fcrease" title="edges sharper than this bound the region (dihedral angle)">edge ≥ <input type="number" min="1" max="89" step="1" value="${Math.round(f.crease_deg ?? 25)}">°</label>
      <button class="icon fdel" title="remove this face">×</button></div>`).join('')
    : '<p class="muted small">No face roles. Visible, datum and sealing faces and embossed text face down; debossed text faces up (rule U-FACE, weight 3).</p>';
  $('pd-faces').querySelectorAll('.face').forEach((el) => {
    const f = faces[+el.dataset.i];
    el.querySelector('.frole').onchange = (e) => { f.role = e.target.value; renderFaces(); drawOverlays(); changed(); };
    el.querySelector('.fdel').onclick = () => { faces.splice(+el.dataset.i, 1); if (!faces.length) delete cur.rules.faces; renderFaces(); drawOverlays(); changed(); };
    el.querySelector('.fcrease input').onchange = async (e) => {
      f.crease_deg = Math.max(1, Math.min(89, +e.target.value || 25));
      try { await grow(cur, f); } catch (err) { label(`⚠ ${esc(err.message)}`); }
      renderFaces(); drawOverlays(); changed();
    };
  });
  $('pd-faces-n').textContent = faces.length ? `(${faces.length})` : '';
}

/* highlighted regions (triangles of the creased geometry keep the server's face order) and the load axis */
function drawOverlays() {
  const c = cur;
  if (!c?.obj || !c.prep) return;
  c.obj.children.filter((o) => o.userData.overlay).forEach((o) => { c.obj.remove(o); o.geometry?.dispose(); });
  const pos = c.prep.g.attributes.position.array, outline = !!c.obj.geometry.userData.mask;
  for (const f of c.rules.faces || []) {
    if (!f.face_ids?.length) continue;
    if (outline) {                                   // issue map: the region's border only, its faces keep the issue colours
      const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(regionBorder(pos, f.face_ids), 3));
      const ln = new THREE.LineSegments(g, new THREE.LineBasicMaterial({ color: CFG.face_role_colors[f.role] || 0xd55181, depthTest: false, transparent: true }));
      ln.renderOrder = 10; ln.userData.overlay = true; ln.userData.noAO = true; ln.raycast = () => {};
      c.obj.add(ln);
      continue;
    }
    const arr = new Float32Array(f.face_ids.length * 9);
    f.face_ids.forEach((id, k) => arr.set(pos.subarray(9 * id, 9 * id + 9), 9 * k));
    const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(arr, 3));
    const m = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color: CFG.face_role_colors[f.role] || 0xd55181, transparent: true, opacity: 0.78,
      depthWrite: false, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 }));
    m.userData.overlay = true; m.userData.noAO = true; m.raycast = () => {};
    c.obj.add(m);
  }
  if (c.rules.load_axis) {
    c.prep.g.computeBoundingBox();
    const b = c.prep.g.boundingBox, ctr = b.getCenter(new THREE.Vector3()), len = b.getSize(new THREE.Vector3()).length() * 0.62;
    const d = new THREE.Vector3(...c.rules.load_axis).normalize();
    for (const s of [1, -1]) {
      const a = new THREE.ArrowHelper(d.clone().multiplyScalar(s), ctr, len, viewerColor('load'), len * 0.14, len * 0.07);
      a.userData.overlay = true;
      a.traverse((o) => { o.raycast = () => {}; o.userData.noAO = true; });
      c.obj.add(a);
    }
  }
  view.invalidate();
}

/* the border edges of a set of triangles (edges used by one of them only) as line-segment positions */
function regionBorder(pos, ids) {
  const key = (k) => `${pos[k].toFixed(4)},${pos[k + 1].toFixed(4)},${pos[k + 2].toFixed(4)}`;
  const seen = new Map();
  for (const id of ids) {
    for (let e = 0; e < 3; e++) {
      const a = 9 * id + 3 * e, b = 9 * id + 3 * ((e + 1) % 3), ka = key(a), kb = key(b), k = ka < kb ? `${ka}|${kb}` : `${kb}|${ka}`;
      const s = seen.get(k);
      if (s) s.n++; else seen.set(k, { n: 1, a, b });
    }
  }
  const out = [];
  for (const { n, a, b } of seen.values()) if (n === 1) out.push(pos[a], pos[a + 1], pos[a + 2], pos[b], pos[b + 1], pos[b + 2]);
  return new Float32Array(out);
}

function drawAxisArrow(R) {
  const la = cur?.rules.load_axis;
  view.overlay.clear();
  if (!la || !R) return;
  const v = new THREE.Vector3(...la), d = new THREE.Vector3(
    R[0][0] * v.x + R[0][1] * v.y + R[0][2] * v.z, R[1][0] * v.x + R[1][1] * v.y + R[1][2] * v.z, R[2][0] * v.x + R[2][1] * v.y + R[2][2] * v.z).normalize();
  const b = view.frameBox3(), ctr = b.getCenter(new THREE.Vector3()), len = b.getSize(new THREE.Vector3()).length() * 0.62;
  for (const s of [1, -1]) view.overlay.add(new THREE.ArrowHelper(d.clone().multiplyScalar(s), ctr, len, viewerColor('load'), len * 0.14, len * 0.07));
  view.invalidate();
}

/* keys while the popup is open: views, fit, edges, x-ray, depth shading */
export function popupKey(k, shift = false) {
  if (!view || !cur) return false;
  const ax = { t: 'x', y: 'y', r: 'z' }[k];
  if (ax) { turnBy(ax, shift ? -1 : 1); return true; }
  if (k === 'g') { setRing(!pRing); return true; }
  if (['1', '2', '3', '4'].includes(k)) view.setView(VIEWS[+k - 1]);
  else if (k === 'f') view.fit();
  else if (k === 'e') view.setEdges(!view.showEdges);
  else if (k === 'x') view.setXray(!view.xray);
  else if (k === 'a') view.setAO(!view.ao);
  else if (k === 'o') view.setOrtho(!view.isOrtho);
  else if (k === 'i') setIssues(!issuesOn);
  else return false;
  syncTools();
  return true;
}

/* ---------- turning the part in the rule-book view (Confirm keeps the turn: rules R, orientation 'fixed' or 'upright';
   Auto / Free drop it). cur.turn: {R0 (the rule book's), R
   (now), hist (undo), init / init0 (the rating of R0: exact / estimate), now (the newest rating), full (the newest exact
   one), est, mask, err}; the ratings come from GET /api/part/<uid>/rate with the popup's settings and rules */
const turnedP = (c) => !!c?.turn && !!c.turn.R0 && !sameR(c.turn.R, c.turn.R0, 1e-6);
const ruleR = (c) => c?.rule?.R || c?.iss?.best?.R || null;

function beginTurn(c) {
  if (c.turn || !ruleR(c)) return c.turn;
  const R0 = ruleR(c);
  c.turn = { R0, R: R0, hist: [], init: null, init0: null, init0Asked: false, now: null, full: null, est: false, mask: null, err: '', dragFrom: null };
  rateInit(c);
  return c.turn;
}
/* the rule book's orientation, rated by the same endpoint as every turn (no jump between the two numbers) */
function rateInit(c) {
  const t = c.turn, R0 = t.R0;
  api(`/api/part/${c.part.uid}/rate?${rateQuery(R0, true)}&${previewQuery(c)}`)
    .then((d) => { if (cur === c && c.turn === t && sameR(t.R0, R0)) { t.init = d; renderExplain(); } })
    .catch((e) => { if (cur === c && c.turn === t) { t.err = e.message; renderExplain(); } });
}
async function turnBy(ax, sg) {
  const c = cur;
  if (!c) return;
  if (c.tab !== 'rule') await showTab('rule');
  if (cur !== c || !c.ruleObj || !beginTurn(c)) return;
  turnTo(mul3(axisR(ax, sg > 0 ? 90 : -90), c.turn.R));
}
/* to rotation R (part -> build): a button, undo or the end of a drag (release: the mesh is there already) */
function turnTo(R, release = false, push = true) {
  const c = cur, t = c && beginTurn(c);
  if (!t || !c.ruleObj) return;
  if (push) t.hist.push(release ? (t.dragFrom || t.R) : t.R);
  t.dragFrom = null; t.R = R;
  placeTurned(c);
  rater.rate(R, true, c);
  const b = boxOf([c.ruleObj]);
  if (outOfView(view, b)) fitAround(view, b, c.box0);
  renderExplain();
}
function turnDrag(R) {
  const c = cur, t = c && beginTurn(c);
  if (!t) return;
  if (!t.dragFrom) t.dragFrom = t.R;
  t.R = R;
  if (!t.init0 && !t.init0Asked) {                  // the rule book's orientation as an estimate too: alike while turning
    t.init0Asked = true;
    api(`/api/part/${c.part.uid}/rate?${rateQuery(t.R0, false)}&${previewQuery(c)}`)
      .then((d) => { if (cur === c && c.turn === t) { t.init0 = d; renderExplain(); } }).catch(() => { t.init0Asked = false; });
  }
  syncTurner();
  rater.rate(R, false, c);
}
/* the shown mesh to the turn's rotation, standing centred on the plate; the gizmo, the ghost and the load axis follow */
function placeTurned(c) {
  const m = c.ruleObj;
  m.position.set(0, 0, 0); m.quaternion.setFromRotationMatrix(rotation4(c.turn.R)); m.updateMatrixWorld(true);
  const b = boxOf([m]), ctr = b.getCenter(new THREE.Vector3());
  m.position.set(-ctr.x, -ctr.y, -b.min.z); m.updateMatrixWorld(true);
  view.drawPlate(view.frameBox3());
  drawAxisArrow(c.turn.R);
  syncTurner();
  view.invalidate();
}
function turnRated(d, q) {
  const c = cur, t = c?.turn;
  if (q.ctx !== c || !t) return;
  t.now = d; t.est = !q.full; t.err = '';
  if (q.full) {
    t.full = d;
    if (q.latest) {
      t.mask = d.mask && c.prep && c.prep.g.attributes.position.count === 3 * d.faces ? decodeMask(d.mask) : null;
      if (c.tab === 'rule' && turnedP(c)) showTurned(true);
    }
  }
  renderExplain();
}
/* the rule tab while turned: the part in the turn's rotation with the issue colours of its exact rating */
async function showTurned(keepView) {
  const c = cur, t = c?.turn;
  c.prep = c.prep || await partGeometry(c.part.uid).catch(() => null);
  if (!c.prep || cur !== c || c.tab !== 'rule' || !turnedP(c)) return;
  const old = c.ruleObj?.geometry;
  const prep = issuesOn && t.mask ? issueGeometry(c.prep, t.mask, legend.hidden) : c.prep;
  const mesh = view.dress(new THREE.Mesh(), prep, c.part.color);
  mesh.name = c.part.name;
  c.ruleObj = mesh;
  view.setContent(mesh, 'rule');
  if (old && old.userData.mask && !Object.values(c.iss || {}).some((d) => d?.prep?.g === old)) old.dispose();
  placeTurned(c);
  syncLegend();
  if (!keepView) view.setView(view.curView || 'iso', false);
  label(`Turned by you · penalty ${fmt(t.now?.penalty ?? NaN, 2)} (initial ${fmt(t.init?.penalty ?? c.rule?.pen ?? NaN, 2)}) · Confirm keeps this orientation`
    + ((c.rules.orientation || 'auto') === 'upright' ? ' (the packer may turn it about Z)' : ''));
}
/* the gizmo on the rule tab's part, the ghost of the rule book's orientation while turned */
function syncTurner() {
  const c = cur;
  if (!turner) return;
  if (!c || c.tab !== 'rule' || !c.ruleObj) { turner.attach([]); turner.clearGhost(); return; }
  turner.attach([c.ruleObj]);
  if (turnedP(c)) {
    if (!turner.dragging || !turner.ghostG.children.length) turner.ghost([c.turn.R0]);
    if (!c.box0 && !turner.dragging) c.box0 = boxOf(turner.ghostG.children);
  } else { turner.clearGhost(); c.box0 = null; }
}
/* back at the rule book's orientation (the button, or an undo that arrives there): its own view and explanation */
function atRule(c) {
  const t = c.turn;
  t.R = t.R0; t.now = t.full = t.mask = null; t.est = false;
  rater.reset();
  placeTurned(c);
  if (c.tab === 'rule') showTab('rule', false, true); else renderExplain();
}
function backToRule() {
  const c = cur, t = c?.turn;
  if (!t || !turnedP(c)) return;
  t.hist.push(t.R);
  atRule(c);
}
function undoTurn() {
  const c = cur, t = c?.turn;
  if (!t?.hist.length) return;
  const R = t.hist.pop();
  if (sameR(R, t.R0, 1e-6)) atRule(c); else turnTo(R, false, false);
}
function setRing(on) { pRing = on; store.set('pdRing', on); turner.setOn(on); syncTurner(); renderExplain(); }

function turnBar(c) {
  const t = c.turn, on = turnedP(c);
  const tb = (ax, key) => `<span class="lt-ax" role="group" aria-label="turn about ${ax}"><b>${ax}</b>`
    + `<button data-pturn="${ax.toLowerCase()}" data-s="-1" title="turn −90° about ${ax} (Shift+${key})">−90</button>`
    + `<button data-pturn="${ax.toLowerCase()}" data-s="1" title="turn +90° about ${ax} (${key})">+90</button></span>`;
  return `<div class="lturn pd-turn" role="toolbar" aria-label="turn the part: Confirm keeps the orientation"><span class="lt-lbl">Turn</span>
    ${tb('X', 'T')}${tb('Y', 'Y')}${tb('Z', 'R')}
    <button class="lt-btn ${pRing ? 'on' : ''}" data-pact="ring" aria-pressed="${pRing}" title="free rotation in the rule-book view: drag a ring of the gizmo (G)">◎ rings</button>
    <button class="lt-btn ${pSnap ? 'on' : ''}" data-pact="snap" aria-pressed="${pSnap}" title="the rings turn in steps of ${SNAP_DEG}°">snap ${SNAP_DEG}°</button>
    <button class="lt-btn" ${on ? '' : 'disabled'} data-pact="initial" title="back to the initial orientation (the rule book's, or the one the part keeps)">↺ initial</button>
    <button class="lt-btn" ${t?.hist.length ? '' : 'disabled'} data-pact="undo" title="undo the last turn">↶</button>
    <span class="lt-hint muted">${on ? ((c.rules.orientation || 'auto') === 'upright'
    ? 'Confirm keeps this orientation; the packer may still turn it about Z (Upright only)'
    : 'Confirm keeps this orientation: the packer will not turn the part (orientation: Keep)')
    : 'turn the part to see how another orientation rates; Confirm keeps it'}</span></div>`;
}
/* the explanation while turned: the rule book's orientation vs yours, factor by factor (estimates while a ring is
   dragged: both without O-XSEC) */
function renderTurnExplain() {
  const c = cur, t = c.turn, est = t.est && !!t.init0;
  const init = est ? t.init0 : t.init, now = t.now;
  const notes = [now && now.allowed === false ? '<span class="warn-t">⚠ the part\'s orientation rule (fixed / upright) does not allow this orientation</span>' : '',
    t.err ? `<span class="bad">⚠ ${esc(t.err)}</span>` : ''];
  $('pd-explain').innerHTML = turnBar(c) + (now ? issueBar(init, now, { estimate: t.est, notes, names: ['rule book', 'now'], link: true,
    max: 6, what: 'penalty of this orientation' }) : '<p class="muted">rating the turned orientation …</p>');
  $('pd-explain').querySelectorAll('[data-rule]').forEach((a) => (a.onclick = (e) => { e.preventDefault(); ctx.openRules('catalogue', a.dataset.rule); }));
}
function onTurnClick(e) {
  const b = e.target.closest('button');
  if (!b || b.disabled || !cur) return;
  if (b.dataset.pturn) turnBy(b.dataset.pturn, +b.dataset.s);
  else if (b.dataset.pact === 'ring') setRing(!pRing);
  else if (b.dataset.pact === 'snap') { pSnap = !pSnap; store.set('pdSnap', pSnap); turner.setSnap(pSnap); renderExplain(); }
  else if (b.dataset.pact === 'initial') backToRule();
  else if (b.dataset.pact === 'undo') undoTurn();
}
