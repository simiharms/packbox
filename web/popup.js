/* the part dialog (knapsack 7, spec 3.1): the operator orients the part, the packer only turns it about Z.
   - One view: the part in its current orientation, from the pose it had when the dialog opened (rules R, or as
     imported). The rings (X and Y only, on by default, G) turn it; while a ring is dragged a label at the pointer
     shows the ring and the angle ("X +27°"); keys T / Y turn ±90° about X / Y (Shift: the other way), F lays a picked
     face on the floor ("Face down"), Ctrl+Z undoes, 0 goes back to the imported orientation.
   - The fixed tilt readout (top left, web/rater.js tiltOf): the angle between the part's CAD +Z and the build's up
     axis, live with every ring move; turns about Z never change it.
   - The rule-book panel (right, web/rulepanel.js): every rule for this part judged in this orientation, live while
     a ring is dragged (GET /api/part/<uid>/rulebook?full=0) and in full on release (full=1); click a rule to see its
     faces (and its axis) in the view; faces inside the part (O-HOLLOW) are shown through the X-ray mode. A banner
     says when the part fits the box in no turn about Z, or only just (the packer's grid may leave it unplaced).
   - Per part only the quantity and the copies (scattered / grouped). Apply stores {orientation: 'upright', R,
     grouping} and the quantity; "Apply & next part" goes on with the next part. */
import { Viewer, THREE, VIEWS, prepGeometry, fetchGLB, firstGeometry, viewerColor, partColor } from './viewer.js';
import { $, esc, api, store, fmt } from './util.js';
import { IssueLegend, paint, decodeMask, faceTip, rotation4, colorGeometry, paintBits, decodeBits, dimColor, onlyKey, issueOf,
  issueColor } from './issues.js';
import { Rater, Turner, axisR, mul3, sameR, boxOf, outOfView, fitAround, rq, rateQuery, wholePart, I3, tiltOf,
  TILT_HELP } from './rater.js';
import { RulePanel } from './rulepanel.js';

let CFG = null, ctx = null, view = null, cur = null, legend = null, turner = null, rater = null, panel = null;
let issuesOn = store.get('pdIssues', false), pRing = true, pSnap = store.get('pdSnap', true);
let xrayAuto = null;                 // {id, before}: the highlight shown through the X-ray mode, and the mode before it
const geoCache = new Map();          // uid -> promise of the prepared geometry of mesh.glb (part coordinates)
const MINUS = '−';
const LABEL_MS = 1200, FADE_MS = 200;
const GROUPED_HINT = 'Copies side by side in one neighbourhood, bottoms in one plane or staggered a few mm (the run setting), '
  + 'the same tilt and one family turn about Z, not lined up on the same XY coordinates (U-GROUP, HP56 p17).';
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

const round9 = (R) => R.map((r) => r.map((x) => Math.round(x * 1e9) / 1e9 + 0));
const accent = () => getComputedStyle(document.documentElement).getPropertyValue('--accent').trim() || '#3fb950';

/* ctx: { buildSettings(), badges(part), openRules(tab, id), consumerChip(part) (html), nextPart(part) } */
export function initPopup(cfg, context) {
  CFG = cfg; ctx = context;
  const dlg = $('part-dlg');
  dlg.addEventListener('cancel', (e) => {             // Esc: a highlight first, then Face down, then the dialog
    e.preventDefault();
    if (panel?.escape()) return;
    if (turner?.armed) { setFaceDown(false); return; }
    close('cancel');
  });
  $('pd-cancel').onclick = () => close('cancel');
  $('pd-apply').onclick = () => close('apply');
  $('pd-next').onclick = () => close('next');
  document.querySelectorAll('#pd-tools [data-view]').forEach((b) => (b.onclick = () => view.setView(b.dataset.view)));
  $('pd-fit').onclick = () => view.fit();
  $('pd-edges').onclick = () => { view.setEdges(!view.showEdges); syncTools(); };
  $('pd-xray').onclick = () => toggleXray();
  $('pd-ao').onclick = () => { view.setAO(!view.ao); syncTools(); };
  $('pd-issues').onclick = () => setIssues(!issuesOn);
  $('pd-facedown').onclick = () => setFaceDown(!turner?.armed);
  $('pd-rings').onclick = () => setRing(!pRing);
  $('pd-snap').onclick = () => { pSnap = !pSnap; store.set('pdSnap', pSnap); turner?.setSnap(pSnap); syncTools(); };
  $('pd-undo').onclick = () => undoTurn();
  $('pd-reset').onclick = () => resetTurn();
  $('pd-tilt').title = TILT_HELP;
  legend = new IssueLegend($('pd-legend'), () => repaint(cur));
  $('pd-qty').oninput = () => { if (cur) cur.qty = Math.max(0, parseInt($('pd-qty').value || '0', 10) || 0); };
  document.querySelectorAll('#pd-qtybox [data-d]').forEach((b) => (b.onclick = () => {
    if (!cur) return;
    cur.qty = Math.max(0, (parseInt($('pd-qty').value || '0', 10) || 0) + +b.dataset.d); $('pd-qty').value = cur.qty;
  }));
  document.querySelectorAll('#pd-group input').forEach((r) => (r.onchange = () => {
    if (!cur || !r.checked) return;
    cur.grouping = r.value; $('pd-group-hint').textContent = r.value === 'grouped' ? GROUPED_HINT : SCATTERED_HINT;
  }));
  panel = new RulePanel($('pd-rb'), $('pd-rb-counts'), {
    onHighlight: (r) => { if (cur) { cur.hl = r; repaint(cur); } },
    openRule: (id) => ctx.openRules('catalogue', id),
  });
  $('pd-rb').addEventListener('keydown', (e) => {
    if ((e.key === 'Enter' || e.key === ' ') && e.target.classList.contains('rb-main')) { e.preventDefault(); e.target.click(); }
  });
}

function ensureViewer() {
  if (view) return;
  view = new Viewer($('pd-viewer'), {
    ortho: store.get('ortho', true), edges: store.get('edges', true), ao: store.get('ao', true), axesSize: 76,
    toolbar: () => null, topPad: 64, botPad: 8,
    onClick: (hit) => { turner.pick(hit); },
    onHover: (hit, ev) => issueTip(hit, ev),
    hoverHighlight: false,
  });
  turner = new Turner(view, {
    onDrag: (R, ring) => turnDrag(R, ring), onRelease: (R, ring) => turnTo(R, { release: true, ring }),
    onPick: (R) => { setFaceDown(false); if (R) turnTo(R); }, shown: () => !!cur?.obj, size: 1.2,
  });
  turner.setSnap(pSnap); turner.setOn(pRing);
  rater = new Rater((R, full, c) => `/api/part/${c.part.uid}/rulebook?R=${rq(R)}&full=${full ? 1 : 0}&settings=${encodeURIComponent(JSON.stringify(ctx.buildSettings()))}`,
    rated, (e, q) => {
      if (q.ctx !== cur) return;
      if (e.status === 501) { cur.noPanel = true; panel.message(`The rule-book panel is not available in this installation (${esc(e.message)}). The rings and the tilt readout work; the Issues view uses the issue map.`); refreshIssueMask(cur); }
      else panel.message(`⚠ rule book: ${esc(e.message)}`);
    });
  // the ring label follows the pointer (client position minus the view's box)
  $('pd-viewer').addEventListener('pointermove', (e) => {
    const r = $('pd-view').getBoundingClientRect();
    if (cur) cur.ptr = [e.clientX - r.left, e.clientY - r.top];
  });
}

/* the operator's own X-ray switch: it stands, also after a highlight that had switched the mode on */
function toggleXray() { if (xrayAuto) xrayAuto.before = null; view.setXray(!view.xray); syncTools(); }
/* a highlight of faces inside the part (highlight.xray: O-HOLLOW's inner shells) cannot be seen from outside: the
   X-ray mode goes on when it is shown, and back to what it was when the highlight ends */
function syncHighlightXray(c) {
  if (!view) return;
  const id = c?.hl?.highlight?.xray ? c.hl.id : null;
  if ((xrayAuto?.id || null) === id) return;
  if (xrayAuto && xrayAuto.before !== null && view.xray !== xrayAuto.before) view.setXray(xrayAuto.before);
  xrayAuto = id ? { id, before: view.xray } : null;
  if (id && !view.xray) view.setXray(true);
  syncTools();
}

function syncTools() {
  if (!view) return;
  $('pd-edges').classList.toggle('on', view.showEdges);
  $('pd-xray').classList.toggle('on', view.xray);
  $('pd-ao').classList.toggle('on', view.ao);
  $('pd-issues').classList.toggle('on', issuesOn);
  $('pd-rings').classList.toggle('on', pRing);
  $('pd-snap').classList.toggle('on', pSnap);
  $('pd-facedown').classList.toggle('on', !!turner?.armed);
  $('pd-undo').disabled = !cur?.hist.length;
  $('pd-reset').disabled = !cur || sameR(cur.R, I3, 1e-9);
}

/* hover in the issue map: the problems of the face under the cursor */
function issueTip(hit, ev) {
  const tip = $('pd-tip'), mask = hit?.object.geometry.userData.mask;
  if (!mask || turner?.armed || hit.faceIndex == null) { tip.classList.add('hidden'); return; }
  const r = $('pd-view').getBoundingClientRect();
  tip.innerHTML = faceTip(mask[hit.faceIndex]);
  tip.style.left = `${Math.min(ev.clientX - r.left, r.width - 360)}px`; tip.style.top = `${Math.min(ev.clientY - r.top, r.height - 150)}px`;
  tip.classList.remove('hidden');
}

function setIssues(on) {
  issuesOn = on; store.set('pdIssues', on); syncTools();
  $('pd-tip').classList.add('hidden');
  if (cur && on && !cur.mask) refreshIssueMask(cur);
  repaint(cur);
}
function setRing(on) { pRing = on; turner.setOn(on); syncTurner(); syncTools(); }
function setFaceDown(on) {
  if (!turner) return;
  turner.arm(!!on && !!cur?.obj);
  label(turner.armed ? '<b>Face down</b>: click a face of the part to lay it on the floor · Esc cancels' : '');
  syncTools();
}

/* open the dialog for a part; resolves with 'apply' | 'next' | 'cancel'. queue: [position, count] of the parts that
   are opened one after the other (new uploads), or null */
export function editPart(part, { queue = null } = {}) {
  ensureViewer();
  return new Promise((resolve) => {
    const R0 = part.rules?.R ? part.rules.R.map((r) => r.slice()) : I3.map((r) => r.slice());
    cur = { part, qty: part.qty, grouping: part.rules?.grouping === 'grouped' ? 'grouped' : 'scattered', resolve,
      R0, R: R0, hist: [], dragFrom: null, prep: null, obj: null, cg: null, data: null, full: null, mask: null, hl: null,
      bits: new Map(), borders: new Map(), ptr: null, box0: null, noPanel: false };
    rater.reset(); turner.attach([]); turner.clearGhost(); setFaceDown(false);
    legend.hidden.clear(); legend.hide(); $('pd-tip').classList.add('hidden');
    panel.clear('rating this orientation …');
    const i = part.info || {}, f = part.file || {};
    $('pd-swatch').style.background = partColor(part.color);
    $('pd-name').textContent = f.recognised ? f.part : part.name;
    $('pd-consumer').innerHTML = ctx.consumerChip(part);
    $('pd-meta').textContent = `${part.source || ''} · ${(i.dims || []).join(' × ')} mm${i.volume_cm3 ? ` · ${i.volume_cm3} cm³` : ''}`
      + `${i.triangles ? ` · ${i.triangles} triangles` : ''}`;
    $('pd-badges').innerHTML = ctx.badges(part);
    $('pd-queue').textContent = queue ? `part ${queue[0]} of ${queue[1]}` : '';
    $('pd-queue').classList.toggle('hidden', !queue);
    const nxt = ctx.nextPart(part, queue);
    $('pd-next').disabled = !nxt;
    $('pd-next').title = nxt ? `apply and open ${nxt.name}` : 'no other part';
    $('pd-qty').value = cur.qty;
    document.querySelectorAll('#pd-group input').forEach((r) => (r.checked = r.value === cur.grouping));
    $('pd-group-hint').textContent = cur.grouping === 'grouped' ? GROUPED_HINT : SCATTERED_HINT;
    $('pd-fitwarn').classList.add('hidden'); $('pd-hl').innerHTML = ''; $('pd-hl').classList.add('hidden');
    hideRingLabel(true);
    showTilt(cur.R);
    $('part-dlg').showModal();
    $('pd-side').scrollTop = 0;
    syncTools();
    const c = cur;
    label('loading the part …');
    partGeometry(part.uid).then((prep) => {
      if (cur !== c) return;
      c.prep = prep;
      c.obj = view.dress(new THREE.Mesh(), prep, part.color);
      c.obj.name = part.name;
      view.setContent(c.obj, 'part');
      placeTurned(c);
      view.setView('iso', true);
      label('');
      syncTurner();
      repaint(c);
    }).catch((e) => label(`⚠ ${esc(e.message)}`));
    rater.rate(c.R, true, c);
  });
}

function close(how) {
  if (!cur) return;
  const c = cur;
  setFaceDown(false);
  $('part-dlg').close();
  if (how === 'apply' || how === 'next') {
    const rules = { orientation: 'upright', grouping: c.grouping };
    if (!sameR(c.R, I3, 1e-9)) rules.R = round9(c.R);
    c.part.rules = rules; c.part.qty = c.qty;
  }
  cur = null;
  rater.reset(); turner.attach([]); turner.clearGhost();
  syncHighlightXray(null);
  view.setContent(null);
  legend.hide(); $('pd-tip').classList.add('hidden'); panel.clear(); hideRingLabel(true);
  c.cg?.g.dispose();
  c.resolve(how);
}

function label(html) { const el = $('pd-label'); el.innerHTML = html; el.classList.toggle('hidden', !html); }

/* ---------- the tilt readout and the ring label */
function showTilt(R) {
  const t = tiltOf(R);
  $('pd-tilt').innerHTML = `<b>${esc(t.text[0])}</b><span>${esc(t.text[1])}</span>`;
  $('pd-tilt').dataset.tilt = String(t.tilt_deg);
}
let labelTimer = null;
function ringText(ring) {
  const d = (ring.angle * 180) / Math.PI, a = Math.abs(d);
  return `${ring.axis} ${d >= 0 ? '+' : MINUS}${pSnap ? Math.round(a) : a.toFixed(1)}°`;
}
/* the label at the pointer (14 px right of and below it, inside the view), or where the gizmo is (keyboard turns) */
function showRingLabel(ring) {
  const el = $('pd-ring-label'), box = $('pd-view').getBoundingClientRect();
  if (!ring?.axis) return;
  clearTimeout(labelTimer);
  el.textContent = ringText(ring);
  el.dataset.axis = ring.axis;
  el.style.borderLeftColor = viewerColor('axis')[ring.axis === 'X' ? 0 : ring.axis === 'Y' ? 1 : 2];
  el.classList.remove('hidden', 'fade');
  let [x, y] = cur?.ptr || [];
  if (x === undefined) {
    const g = (view.host.dataset.gizmo || '').split(',').map(Number);
    [x, y] = g.length === 3 ? [g[0] + g[2], g[1]] : [box.width / 2, box.height / 2];
  }
  const w = el.offsetWidth || 70, h = el.offsetHeight || 24;
  el.style.left = `${Math.max(4, Math.min(box.width - w - 4, x + 14))}px`;
  el.style.top = `${Math.max(4, Math.min(box.height - h - 4, y + 14))}px`;
}
/* after a release (or a keyboard turn) the label stays 1.2 s, then fades out in 200 ms */
function holdRingLabel() {
  clearTimeout(labelTimer);
  labelTimer = setTimeout(() => {
    $('pd-ring-label').classList.add('fade');
    labelTimer = setTimeout(() => $('pd-ring-label').classList.add('hidden'), FADE_MS);
  }, LABEL_MS);
}
function hideRingLabel(now) { clearTimeout(labelTimer); if (now) $('pd-ring-label').classList.add('hidden'); }

/* ---------- turning: cur.R is the part's rotation (part -> build), cur.hist the poses before (Undo) */
function turnDrag(R, ring) {
  const c = cur;
  if (!c) return;
  if (!c.dragFrom) c.dragFrom = c.R;
  c.R = R;
  showTilt(R);
  showRingLabel(ring);
  if (['axis', 'part'].includes(c.hl?.highlight?.kind) || c.hl?.highlight?.outline) drawHighlightOverlay(c);   // follow the part
  if (!c.noPanel) rater.rate(R, false, c);
}
/* to rotation R: the end of a drag (the mesh is there already), a keyboard turn, Face down, Undo, Reset */
function turnTo(R, { release = false, ring = null, push = true } = {}) {
  const c = cur;
  if (!c || !c.obj) return;
  if (push) c.hist.push(release ? (c.dragFrom || c.R) : c.R);
  c.dragFrom = null; c.R = R;
  placeTurned(c);
  showTilt(R);
  if (ring) { showRingLabel(ring); holdRingLabel(); }
  if (c.noPanel) refreshIssueMask(c); else rater.rate(R, true, c);
  const b = boxOf([c.obj]);
  if (outOfView(view, b)) fitAround(view, b, c.box0);
  syncTools();
}
function turnBy(ax, sg) {
  const c = cur;
  if (!c?.obj) return;
  turnTo(mul3(axisR(ax, sg > 0 ? 90 : -90), c.R), { ring: { axis: ax.toUpperCase(), angle: (sg > 0 ? 1 : -1) * Math.PI / 2 } });
}
function undoTurn() {
  const c = cur;
  if (!c?.hist.length) return;
  turnTo(c.hist.pop(), { push: false });
}
function resetTurn() {
  const c = cur;
  if (!c || sameR(c.R, I3, 1e-9)) return;
  turnTo(I3.map((r) => r.slice()));
}
/* the mesh to the rotation, standing centred on the plate; the gizmo, the ghost and the overlays follow */
function placeTurned(c) {
  const m = c.obj;
  m.position.set(0, 0, 0); m.quaternion.setFromRotationMatrix(rotation4(c.R)); m.updateMatrixWorld(true);
  const b = boxOf([m]), ctr = b.getCenter(new THREE.Vector3());
  m.position.set(-ctr.x, -ctr.y, -b.min.z); m.updateMatrixWorld(true);
  view.drawPlate(view.frameBox3());
  syncTurner();
  drawHighlightOverlay(c);
  view.invalidate();
}
/* the gizmo on the part, the ghost of the pose the dialog opened with while the part is turned from it */
function syncTurner() {
  const c = cur;
  if (!turner) return;
  if (!c?.obj) { turner.attach([]); turner.clearGhost(); return; }
  turner.attach([c.obj]);
  if (!sameR(c.R, c.R0, 1e-6)) {
    if (!turner.dragging || !turner.ghostG.children.length) turner.ghost([c.R0]);
    if (!c.box0 && !turner.dragging) c.box0 = boxOf(turner.ghostG.children);
  } else { turner.clearGhost(); c.box0 = null; }
}

/* ---------- the rule-book panel */
function rated(d, q) {
  const c = cur;
  if (q.ctx !== c) return;
  c.data = d;
  if (q.full) {
    c.full = d;
    const n = c.prep ? c.prep.g.attributes.position.count / 3 : d.faces;
    c.mask = d.mask && d.faces === n ? decodeMask(d.mask) : c.mask;
    c.issues = d.issues || c.issues;
    c.bits.clear(); c.borders.clear();
  }
  panel.update(d, { sort: q.full });
  // a full rating brings the face bits of the highlighted rule in this pose (O-XSEC and O-HEIGHT change with R)
  if (q.full && c.hl) c.hl = (d.rules || []).find((r) => r.id === c.hl.id) || null;
  // the banner: the part fits the box in no turn about Z, or only just (fits.tight: the packer may leave it unplaced)
  const f = d.fits, el = $('pd-fitwarn');
  const warn = !!f && f.any_turn === false, tight = !!f && !warn && f.tight === true;
  el.classList.toggle('hidden', !warn && !tight);
  el.classList.toggle('tight', tight);
  if (warn) el.textContent = `⚠ ${f.text && /^does not fit/.test(f.text) ? f.text : `does not fit the box in any turn about Z${fitText(f)}`}`;
  else if (tight) el.textContent = `⚠ ${f.text || 'fits the box only just in every turn about Z: the packer may leave it unplaced'}`;
  if (q.full && q.latest) repaint(c);
}
function fitText(f) {
  if (f.text) return ` (${f.text})`;
  const n = f.need_mm || [], r = f.room_mm || [];
  const k = n.findIndex((x, i) => x > (r[i] ?? Infinity));
  return k >= 0 ? ` (${fmt(n[k], 0)} > ${fmt(r[k], 0)} mm)` : '';
}
/* the issue mask without the panel (knapsack_rulepanel missing): the issue map of /api/part/<uid>/rate */
async function refreshIssueMask(c) {
  if (!c || !c.noPanel || !issuesOn) return;
  try {
    const R = c.R, s = encodeURIComponent(JSON.stringify(ctx.buildSettings()));
    const d = await api(`/api/part/${c.part.uid}/rate?${rateQuery(R, true)}&settings=${s}`);
    if (cur !== c || !sameR(R, c.R)) return;
    c.mask = decodeMask(d.mask); c.issues = d.issues; c.part_rows = wholePart(d);
    repaint(c);
  } catch { /* the plain colours stay */ }
}

/* ---------- colours of the part: a rule's highlight (its faces, or its problem in the issue mask), the issue map, or
   the part colour. The mesh stays (the gizmo holds it): its geometry and material change */
function setLook(c, prep, vertexColors) {
  const m = c.obj;
  m.geometry = prep.g;
  m.material.dispose();
  m.material = view.partMaterial(vertexColors ? 0xffffff : partColor(c.part.color), vertexColors);
  m.userData.srcColor = vertexColors ? null : c.part.color; m.userData.plainCap = vertexColors;
  view._lookOf(m); view.invalidate();
}
function repaint(c) {
  if (!c?.obj || !c.prep) return;
  syncHighlightXray(c);
  const h = c.hl?.highlight;
  $('pd-tip').classList.add('hidden');
  c.cg ||= colorGeometry(c.prep);
  const n = c.prep.g.attributes.position.count / 3;
  c.cg.g.userData.mask = null;
  if (h && h.kind === 'mask' && c.mask) {
    paint(c.cg.g.attributes.color, c.mask, onlyKey(h.key));
    c.cg.g.userData.mask = c.mask;
    setLook(c, c.cg, true);
  } else if (h && h.bits) {
    let bits = c.bits.get(c.hl.id);
    if (!bits) { bits = decodeBits(h.bits, n); c.bits.set(c.hl.id, bits); }
    paintBits(c.cg.g.attributes.color, bits, accent(), dimColor(viewerColor('xray')));
    setLook(c, c.cg, true);
  } else if (issuesOn && c.mask) {
    paint(c.cg.g.attributes.color, c.mask, legend.hidden);
    c.cg.g.userData.mask = c.mask;
    setLook(c, c.cg, true);
  } else setLook(c, c.prep, false);
  // the issue legend in the Issues view; the strip under the view names what a highlight shows
  if (issuesOn && c.mask && !h) {
    legend.render(Object.fromEntries((c.issues || []).map((r) => [r.key, r.share])), c.part_rows || [],
      { title: 'Printing issues', sub: c.part.name });
  } else legend.hide();
  drawHighlightOverlay(c);
  const strip = $('pd-hl');
  if (h) {
    const iss = h.kind === 'mask' ? issueOf(h.key) : null;
    const sw = iss ? issueColor(iss) : accent();
    // the issue's own label only when it says more than the rule title (O-STAIR's "Stair-stepping" repeats it)
    const what = h.kind === 'mask' ? String(iss?.label || h.key) : 'the faces this rule judges';
    const said = h.kind === 'mask' && (c.hl.title || '').toLowerCase().startsWith(what.toLowerCase());
    strip.innerHTML = `<i class="isw" style="background:${sw}"></i><b>${esc(c.hl.id)}</b> ${esc(c.hl.title || '')}: `
      + `${said ? 'the faces with this issue' : esc(what)}`
      + `${h.kind === 'axis' ? ` · arrow: ${esc(h.label || 'axis')}` : ''}${h.kind === 'part' || h.outline ? ' · box: the whole part' : ''}`
      + `${h.xray ? ' · inside the part, seen in the X-ray mode' : ''}`
      + `${h.dimension?.height_mm != null ? ` · height ${fmt(h.dimension.height_mm, 1)} mm` : ''}${h.note ? ` · ${esc(h.note)}` : ''}`
      + `${h.kind === 'mask' && !c.mask ? ' <span class="muted">(after the full rating)</span>' : ''}`
      + ' <span class="muted">· other faces grey · click the rule again or Esc to clear</span>';
    strip.classList.remove('hidden');
  } else { strip.innerHTML = ''; strip.classList.add('hidden'); }
}
/* the arrow of an 'axis' highlight (the axis of the part turned by R) and the box of a 'part' one */
function drawHighlightOverlay(c) {
  if (!view) return;
  view.overlay.children.forEach((o) => {           // what the last overlay made (an arrow's geometries are shared by three)
    if (o.userData.own) { o.geometry.dispose(); o.material.dispose(); } else if (o.type === 'ArrowHelper') { o.line.material.dispose(); o.cone.material.dispose(); }
  });
  view.overlay.clear();
  const h = c?.hl?.highlight;
  if (!h || !c.obj) { view.invalidate(); return; }
  const b = boxOf([c.obj]), ctr = b.getCenter(new THREE.Vector3()), len = b.getSize(new THREE.Vector3()).length() * 0.62;
  const col = new THREE.Color(accent());
  if (h.kind === 'axis' && Array.isArray(h.axis)) {
    const v = new THREE.Vector3(...h.axis), R = c.R;
    const d = new THREE.Vector3(R[0][0] * v.x + R[0][1] * v.y + R[0][2] * v.z, R[1][0] * v.x + R[1][1] * v.y + R[1][2] * v.z,
      R[2][0] * v.x + R[2][1] * v.y + R[2][2] * v.z).normalize();
    for (const s of [1, -1]) {
      const a = new THREE.ArrowHelper(d.clone().multiplyScalar(s), ctr, len, col, len * 0.14, len * 0.07);
      a.traverse((o) => { o.raycast = () => {}; o.userData.noAO = true; if (o.material) { o.material.depthTest = false; o.renderOrder = 10; } });
      view.overlay.add(a);
    }
  }
  if (h.kind === 'part' || h.outline) {
    const bh = new THREE.Box3Helper(b, col);
    bh.raycast = () => {}; bh.userData.noAO = true; bh.userData.own = true;
    view.overlay.add(bh);
    // the border of the highlighted faces (O-XSEC: the outline of the part at its largest fused area), drawn on top
    const border = h.bits && c.prep ? borderOf(c) : null;
    if (border?.length) {
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(border, 3));
      const l = new THREE.LineSegments(g, new THREE.LineBasicMaterial({ color: col, depthTest: false }));
      l.matrixAutoUpdate = false; l.matrix.copy(c.obj.matrixWorld); l.renderOrder = 11;
      l.raycast = () => {}; l.userData.noAO = true; l.userData.own = true;
      view.overlay.add(l);
    }
  }
  view.invalidate();
}
/* the border edges of the highlighted faces of c.hl (edges used by one of them only), part coordinates; cached until
   the next full rating (the faces of O-XSEC change with R) */
function borderOf(c) {
  const id = c.hl.id, pos = c.prep.g.attributes.position.array, n = pos.length / 9;
  if (c.borders.has(id)) return c.borders.get(id);
  let bits = c.bits.get(id);
  if (!bits) { bits = decodeBits(c.hl.highlight.bits, n); c.bits.set(id, bits); }
  const key = (k) => `${pos[k].toFixed(4)},${pos[k + 1].toFixed(4)},${pos[k + 2].toFixed(4)}`;
  const seen = new Map();
  for (let f = 0; f < n; f++) {
    if (!bits[f]) continue;
    for (let e = 0; e < 3; e++) {
      const a = 9 * f + 3 * e, b = 9 * f + 3 * ((e + 1) % 3), ka = key(a), kb = key(b), k = ka < kb ? `${ka}|${kb}` : `${kb}|${ka}`;
      const x = seen.get(k);
      if (x) x.n++; else seen.set(k, { n: 1, a, b });
    }
  }
  const out = [];
  for (const { n: m, a, b } of seen.values()) if (m === 1) out.push(pos[a], pos[a + 1], pos[a + 2], pos[b], pos[b + 1], pos[b + 2]);
  const arr = new Float32Array(out);
  c.borders.set(id, arr);
  return arr;
}

/* keys while the dialog is open: T / Y turn ±90° about X / Y (Shift: the other way), G rings, F face down, Ctrl+Z
   undo, 0 back to the imported orientation; 1-4 views, E edges, X x-ray, A depth shading, O ortho, I issues */
export function popupKey(k, shift = false, ctrl = false) {
  if (!view || !cur) return false;
  if (ctrl) { if (k === 'z') { undoTurn(); return true; } return false; }
  const ax = { t: 'x', y: 'y' }[k];
  if (ax) { turnBy(ax, shift ? -1 : 1); return true; }
  if (k === 'g') { setRing(!pRing); return true; }
  if (k === 'f') { setFaceDown(!turner.armed); return true; }
  if (k === '0') { resetTurn(); return true; }
  if (['1', '2', '3', '4'].includes(k)) view.setView(VIEWS[+k - 1]);
  else if (k === 'e') view.setEdges(!view.showEdges);
  else if (k === 'x') toggleXray();
  else if (k === 'a') view.setAO(!view.ao);
  else if (k === 'o') view.setOrtho(!view.isOrtho);
  else if (k === 'i') setIssues(!issuesOn);
  else return false;
  syncTools();
  return true;
}

/* ---------- read-only state for the UI check (tools/ui_check_v7.py imports this module in the page): the rotation,
   which gizmo and picker handles are visible, the screen point of a ring, the highlight in the view */
export function debugState() {
  if (!view || !cur) return { open: false };
  const tc = turner.tc, g = tc._gizmo;
  tc.updateMatrixWorld(true);
  const handles = {};
  for (const h of [...g.gizmo.rotate.children, ...g.picker.rotate.children]) handles[h.name] = (handles[h.name] || false) || h.visible;
  const c = cur, attr = c.obj?.geometry.attributes.color;
  let painted = 0;
  if (attr && c.obj.material.vertexColors) {
    const acc = new THREE.Color(accent());
    for (let f = 0; f < attr.count / 3; f++) if (Math.abs(attr.getX(3 * f) - acc.r) + Math.abs(attr.getY(3 * f) - acc.g) + Math.abs(attr.getZ(3 * f) - acc.b) < 1e-3) painted++;
  }
  return { open: true, R: c.R, rings: pRing, snap: pSnap, handles, highlight: c.hl ? c.hl.id : null, overlay: view.overlay.children.length, xray: view.xray,
    vertexColors: !!c.obj?.material.vertexColors, accentFaces: painted, gizmo: view.host.dataset.gizmo || '' };
}
/* the client point (page coordinates) of the X or Y ring at angle t (radians) */
export function ringPoint(axis, t) {
  const tc = turner.tc, cam = view.camera, c = turner.pivot.getWorldPosition(new THREE.Vector3());
  const f = cam.isOrthographicCamera ? (cam.top - cam.bottom) / cam.zoom : c.distanceTo(cam.position) * Math.min(1.9 * Math.tan(Math.PI * cam.fov / 360) / cam.zoom, 7);
  const rw = 0.5 * f * tc.size / 4;
  const p = axis === 'X' ? new THREE.Vector3(0, Math.cos(t), Math.sin(t)) : new THREE.Vector3(Math.cos(t), 0, Math.sin(t));
  const q = c.clone().addScaledVector(p, rw).project(cam), r = view.renderer.domElement.getBoundingClientRect();
  return [r.left + ((q.x + 1) / 2) * r.width, r.top + ((1 - q.y) / 2) * r.height];
}
