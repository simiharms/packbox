/* the part popup: opens after each upload (one after the other) and on "Edit". 3D view of the part as imported and
   in its rule-book orientation (penalty + explanation), the part's settings and its face roles: pick a face -> the
   server grows the smooth region around it up to sharp edges (packbox_rules.segment_region) -> choose its role. */
import { Viewer, THREE, VIEWS, prepGeometry, fetchGLB, firstGeometry } from './viewer.js';
import { $, esc, api, store, GOALS, fmt, penaltyWord } from './util.js';

let CFG = null, ctx = null, view = null, cur = null;
const geoCache = new Map();          // uid -> promise of the prepared geometry of mesh.glb (part coordinates)
const AXES = { x: [1, 0, 0], y: [0, 1, 0], z: [0, 0, 1] };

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
    if (v === 'custom' && !r.emphasis) r.emphasis = { ...(ctx.buildSettings().emphasis || CFG.emphasis_presets.balanced) };
    syncForm(); changed();
  };
  $('pd-emph').innerHTML = GOALS.map((g) => `<label class="mini"><span>${esc(CFG.goals[g])}</span><input type="range" min="0" max="100" step="5" data-g="${g}"><output></output></label>`).join('');
  $('pd-emph').querySelectorAll('input').forEach((inp) => {
    inp.oninput = () => { inp.nextElementSibling.textContent = inp.value; };
    inp.onchange = () => { cur.rules.emphasis = Object.fromEntries([...$('pd-emph').querySelectorAll('input')].map((x) => [x.dataset.g, +x.value])); changed(); };
  });
  segment('pd-qmode', (v) => { if (v === 'build') delete cur.rules.quality; else cur.rules.quality = +$('pd-q').value / 100; syncForm(); changed(); });
  $('pd-q').oninput = () => { cur.rules.quality = +$('pd-q').value / 100; $('pd-q-v').textContent = `${$('pd-q').value} %`; };
  $('pd-q').onchange = () => changed();
  $('pd-gap').onchange = (e) => { const v = parseFloat(e.target.value); if (v > 0) cur.rules.gap = v; else delete cur.rules.gap; };
  $('pd-orient').innerHTML = Object.entries(CFG.orient_rules).map(([k, v]) => `<button data-v="${k}" title="${esc(v)}">${esc(v.split(' (')[0].replace(' only', ''))}</button>`).join('');
  segment('pd-orient', (v) => { cur.rules.orientation = v; syncForm(); changed(); });
  segment('pd-group', (v) => { if (v === 'build') delete cur.rules.grouping; else cur.rules.grouping = v; syncForm(); });
  $('pd-crit').onchange = (e) => { cur.rules.critical = e.target.checked; };
  $('pd-holes').onchange = (e) => { if (e.target.checked) cur.rules.holes_critical = true; else delete cur.rules.holes_critical; changed(); };
  $('pd-axis').onchange = (e) => {
    const v = e.target.value;
    if (v === 'none') delete cur.rules.load_axis; else if (AXES[v]) cur.rules.load_axis = AXES[v].slice();
    syncForm(); drawOverlays(); changed();
  };
  $('pd-role').innerHTML = Object.entries(CFG.rulebook.face_roles).map(([k, v]) => `<option value="${k}" title="${esc(v)}">${esc(ctx.roleLabel(k))}</option>`).join('');
  $('pd-role').value = store.get('faceRole', 'cosmetic');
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
    onHover: (hit) => { $('pd-viewer').style.cursor = cur?.pick ? (hit ? 'crosshair' : 'not-allowed') : ''; },
    hoverHighlight: false,
  });
}

function syncTools() {
  $('pd-edges').classList.toggle('on', view.showEdges);
  $('pd-xray').classList.toggle('on', view.xray);
  $('pd-ao').classList.toggle('on', view.ao);
}

/* open the popup for a part; resolves with 'confirm' | 'cancel' | 'remove' | 'rest' */
export function editPart(part, { queued = 0, fresh = false } = {}) {
  ensureViewer();
  return new Promise((resolve) => {
    cur = { part, rules: JSON.parse(JSON.stringify(part.rules || {})), qty: part.qty, resolve, tab: 'part', pick: null,
      seq: 0, rule: null, obj: null, fresh };
    const i = part.info || {};
    $('pd-swatch').style.background = part.color;
    $('pd-name').textContent = part.name;
    $('pd-meta').textContent = `${part.source || ''} · ${(i.dims || []).join(' × ')} mm${i.volume_cm3 ? ` · ${i.volume_cm3} cm³` : ''}${i.wall_mm ? ` · wall ≈ ${i.wall_mm} mm` : ''} · ${i.triangles} triangles · ${i.brep ? 'B-rep' : 'mesh'}`;
    $('pd-badges').innerHTML = ctx.badges(part);
    $('pd-queue').textContent = queued ? `${queued} more part${queued > 1 ? 's' : ''} waiting` : '';
    $('pd-queue').classList.toggle('hidden', !queued);
    $('pd-rest').classList.toggle('hidden', !queued);
    $('pd-rest').textContent = `Defaults for the other ${queued}`;
    $('pd-cancel').textContent = fresh ? 'Keep defaults' : 'Cancel';
    $('pd-cancel').title = fresh ? 'close without changes: the part keeps the default settings' : 'close without saving the changes';
    $('pd-explain').innerHTML = '<p class="muted">computing the rule-book orientation …</p>';
    syncForm(); renderFaces();
    $('part-dlg').showModal();
    syncTools();
    showTab('part', true);
    fillFaceIds().then(() => { renderFaces(); drawOverlays(); });
    refreshRule();
  });
}

function close(how) {
  if (!cur) return;
  const c = cur;
  setPick(null);
  $('part-dlg').close();
  if (how === 'confirm') {
    c.part.rules = c.rules; c.part.qty = c.qty;
  }
  cur = null;
  view.setContent(null);
  c.resolve(how);
}

/* ---------- views: as imported / rule-book orientation */
async function showTab(tab, first) {
  if (!cur) return;
  cur.tab = tab;
  document.querySelectorAll('#pd-tabs button').forEach((b) => b.classList.toggle('on', b.dataset.pv === tab));
  if (tab === 'part') {
    setPick(cur.pick);
    const c = cur, prep = await partGeometry(c.part.uid).catch((e) => { label(`⚠ ${esc(e.message)}`); return null; });
    if (!prep || cur !== c || c.tab !== 'part') return;
    const mesh = view.dress(new THREE.Mesh(), prep, c.part.color);
    prep.g.computeBoundingBox();
    const b = prep.g.boundingBox, ctr = b.getCenter(new THREE.Vector3());
    mesh.position.set(-ctr.x, -ctr.y, -b.min.z);                      // part coordinates, standing on the grid at the origin
    mesh.name = c.part.name;
    view.setContent(mesh, 'part');
    c.obj = mesh; c.prep = prep;
    view.content.updateMatrixWorld(true);
    view.drawPlate(view.frameBox3());
    drawOverlays();
    view.setView(first ? 'iso' : view.curView, first);
    label(c.pick ? pickHint() : 'The part as imported (its own coordinates). Pick faces here; the rule-book view shows where they end up.');
  } else {
    setPick(null);
    cur.obj = null;
    if (cur.rule) await showRule();
    else label('computing …');
  }
}

async function showRule() {
  const c = cur;
  if (!c?.rule || c.tab !== 'rule') return;
  await view.loadModel(c.rule.buf.slice(0), { kind: 'rule' });
  view.content.updateMatrixWorld(true);
  view.drawPlate(view.frameBox3());
  drawAxisArrow(c.rule.R);
  view.setView(view.curView || 'iso', false);
  label(`Rule-book orientation · ${c.rule.ext.join(' × ')} mm · penalty ${fmt(c.rule.pen, 2)}`);
}

function label(html) { const el = $('pd-label'); el.innerHTML = html; el.classList.toggle('hidden', !html); }

/* ---------- rule-book orientation: penalty and explanation (X-Explain of /api/part/<uid>/glb) */
let ruleTimer = null;
function changed() { clearTimeout(ruleTimer); ruleTimer = setTimeout(refreshRule, 350); }

async function refreshRule() {
  if (!cur) return;
  const c = cur, seq = ++c.seq;
  $('pd-busy').classList.remove('hidden');
  const rules = { ...c.rules, faces: (c.rules.faces || []).map(({ role, point, normal, crease_deg, drift_deg }) => ({ role, point, normal, crease_deg, drift_deg })) };
  const url = `/api/part/${c.part.uid}/glb?settings=${encodeURIComponent(JSON.stringify(ctx.buildSettings()))}&rules=${encodeURIComponent(JSON.stringify(rules))}`;
  try {
    const r = await fetch(url);
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || 'preview failed');
    const buf = await r.arrayBuffer();
    if (cur !== c || seq !== c.seq) return;
    const hj = (k, d) => { try { return JSON.parse(r.headers.get(k) || '') ?? d; } catch { return d; } };
    c.rule = { buf, pen: +r.headers.get('X-HP-Penalty'), explain: hj('X-Explain', []), R: hj('X-Rotation', null), ext: hj('X-Extents', []) };
    renderExplain();
    if (c.tab === 'rule') await showRule();
  } catch (e) {
    if (cur === c) $('pd-explain').innerHTML = `<p class="warn">⚠ ${esc(e.message)}</p>`;
  } finally {
    if (cur === c && seq === c.seq) $('pd-busy').classList.add('hidden');
  }
}

function renderExplain() {
  const c = cur, ex = c.rule.explain.filter((e) => e[4] > 0.004).slice(0, 7);
  const max = Math.max(0.05, ...ex.map((e) => e[4]));
  const mode = c.rules.orientation || 'auto';
  $('pd-explain').innerHTML = `<div class="pen"><b class="${c.rule.pen < 0.3 ? 'good' : c.rule.pen < 1 ? '' : 'bad'}">${fmt(c.rule.pen, 2)}</b>
      <span>penalty of the ${mode === 'auto' || mode === 'upright' ? 'rule-book' : 'imported'} orientation · ${penaltyWord(c.rule.pen)}<br>
      <span class="muted">0 = ideal · weighted sum of the rule terms for this part's goal</span></span>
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
  $('pd-emph').querySelectorAll('input').forEach((x) => { x.value = (r.emphasis || CFG.emphasis_presets.balanced)[x.dataset.g]; x.nextElementSibling.textContent = x.value; });
  setSeg('pd-qmode', r.quality != null ? 'own' : 'build');
  $('pd-q').classList.toggle('hidden', r.quality == null); $('pd-q-v').classList.toggle('hidden', r.quality == null);
  $('pd-q').value = Math.round(100 * (r.quality ?? ctx.buildSettings().quality ?? 0.5));
  $('pd-q-v').textContent = `${$('pd-q').value} %`;
  const bs = ctx.buildSettings();
  $('pd-gap').value = r.gap ?? ''; $('pd-gap').placeholder = `as build (${bs.gap} mm)`;
  setSeg('pd-orient', r.orientation || 'auto');
  setSeg('pd-group', r.grouping || 'build');
  $('pd-group-hint').textContent = `as build = ${bs.grouping === 'grouped' ? 'grouped' : 'scattered'}`;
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
      <i class="sw" style="background:${colors[f.role] || '#ec4899'}"></i>
      <select class="frole" aria-label="face role">${Object.keys(CFG.rulebook.face_roles).map((k) => `<option value="${k}" ${k === f.role ? 'selected' : ''}>${esc(ctx.roleLabel(k))}</option>`).join('')}</select>
      <span class="finfo">${f.face_ids ? `${f.face_ids.length} tri.` : '–'}${f._info ? ` · ${fmt(f._info.area_mm2 / 100, 1)} cm²${f._info.planar ? ' · planar' : ''}` : ''}</span>
      <label class="fcrease" title="edges sharper than this bound the region (dihedral angle)">edge ≥ <input type="number" min="1" max="89" step="1" value="${Math.round(f.crease_deg ?? 25)}">°</label>
      <button class="icon fdel" title="remove this face">×</button></div>`).join('')
    : '<p class="muted small">No face roles. Visible, datum and sealing faces face down; debossed text and O-ring grooves face up (rule U-FACE, weight 3).</p>';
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
  const pos = c.prep.g.attributes.position.array;
  for (const f of c.rules.faces || []) {
    if (!f.face_ids?.length) continue;
    const arr = new Float32Array(f.face_ids.length * 9);
    f.face_ids.forEach((id, k) => arr.set(pos.subarray(9 * id, 9 * id + 9), 9 * k));
    const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(arr, 3));
    const m = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color: CFG.face_role_colors[f.role] || 0xec4899, transparent: true, opacity: 0.78,
      depthWrite: false, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 }));
    m.userData.overlay = true; m.userData.noAO = true; m.raycast = () => {};
    c.obj.add(m);
  }
  if (c.rules.load_axis) {
    c.prep.g.computeBoundingBox();
    const b = c.prep.g.boundingBox, ctr = b.getCenter(new THREE.Vector3()), len = b.getSize(new THREE.Vector3()).length() * 0.62;
    const d = new THREE.Vector3(...c.rules.load_axis).normalize();
    for (const s of [1, -1]) {
      const a = new THREE.ArrowHelper(d.clone().multiplyScalar(s), ctr, len, 0xfacc15, len * 0.14, len * 0.07);
      a.userData.overlay = true;
      a.traverse((o) => { o.raycast = () => {}; o.userData.noAO = true; });
      c.obj.add(a);
    }
  }
  view.invalidate();
}

function drawAxisArrow(R) {
  const la = cur?.rules.load_axis;
  view.overlay.clear();
  if (!la || !R) return;
  const v = new THREE.Vector3(...la), d = new THREE.Vector3(
    R[0][0] * v.x + R[0][1] * v.y + R[0][2] * v.z, R[1][0] * v.x + R[1][1] * v.y + R[1][2] * v.z, R[2][0] * v.x + R[2][1] * v.y + R[2][2] * v.z).normalize();
  const b = view.frameBox3(), ctr = b.getCenter(new THREE.Vector3()), len = b.getSize(new THREE.Vector3()).length() * 0.62;
  for (const s of [1, -1]) view.overlay.add(new THREE.ArrowHelper(d.clone().multiplyScalar(s), ctr, len, 0xfacc15, len * 0.14, len * 0.07));
  view.invalidate();
}

/* keys while the popup is open: views, fit, edges, x-ray, depth shading */
export function popupKey(k) {
  if (!view || !cur) return false;
  if (['1', '2', '3', '4'].includes(k)) view.setView(VIEWS[+k - 1]);
  else if (k === 'f') view.fit();
  else if (k === 'e') view.setEdges(!view.showEdges);
  else if (k === 'x') view.setXray(!view.xray);
  else if (k === 'a') view.setAO(!view.ao);
  else if (k === 'o') view.setOrtho(!view.isOrtho);
  else return false;
  syncTools();
  return true;
}
