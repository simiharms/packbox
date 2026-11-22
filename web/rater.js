/* turning a part and its live rating (knapsack 6, the owner: "better controls for the learning environment. I want to
   be able to move the parts such that I can show what orientation would be better than the initial orientation. The
   issue bar showing which factor contributes the most for a bad rating should also update if the user moves the
   part."). Shared by the layout editor (Result step, training box: web/editor.js) and the Label tab of the Learning
   view (web/learn.js):
   - Rater: the client of the rate endpoints (GET /api/part|job|learn/.../rate, knapsack_rules.rate_orientation on the
     server - the packer's numbers). One request in flight, the newest rotation wins (sequence numbers); while a part is
     dragged it asks for mask=0&xsec=0 (an estimate: bars only, O-XSEC left out), on release for the full rating with
     the face mask (issue colours, legend).
   - issueBar: the factors of the rating as bars, largest first, initial vs now, the total initial -> now and a word.
   - Turner: free rotation by drag (three r160 TransformControls, rotate mode, world axes; the orbit pauses while a
     ring is dragged; snap 15 deg), "lay a face on the plate" (a picked face's normal turned to -Z by the smallest
     rotation, so the heading stays), and the ghost of the initial pose. The turned part keeps the XY centre and the
     bottom of its box, as knapsack_edit does for a turn.
   R is a rotation as 3 rows (part -> build coordinates, v' = R v), as the server sends it. */
import { THREE, viewerColor } from './viewer.js';
import { TransformControls } from 'three/addons/controls/TransformControls.js';
import { esc, fmt, penaltyWord, api } from './util.js';

export const SNAP_DEG = 15;
export const BAR_MIN = 0.004;                    // contributions below this are not drawn (as the editor rows)
/* short names next to the rule ids of the bars (the narrow side panels: the full title is in the row's tooltip) */
export const TERM_SHORT = { stair: 'stair-stepping', top: 'small top areas', last: 'small last layer', first: 'small first layer',
  xsec: 'cross-section', bleed: 'thermal bleed', height: 'height', warp: 'warpage', long: 'thin & long',
  longy: 'long along Y', cyl: 'holes vertical', smallup: 'small features', thinwall: 'thin walls', ribs: 'ribs face down',
  hollow: 'hollow parts', dense: 'dense parts', tiger: 'tiger stripes', matsurf: 'material faces',
  faces: 'face roles', load: 'load axis', holes: 'critical holes',
  quality: 'orientation quality', jumps: 'fused-area jumps', homog: 'homogeneous fill', center: 'centre', low: 'low position',
  group: 'grouping', unplaced: 'unplaced copies' };
export const termShort = (k) => TERM_SHORT[k] || String(k).replace(/_/g, ' ');

/* ================================================================== rotations (3 rows) */
export const I3 = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
export const mul3 = (A, B) => A.map((r) => [0, 1, 2].map((j) => r[0] * B[0][j] + r[1] * B[1][j] + r[2] * B[2][j]));
export const tr3 = (A) => [0, 1, 2].map((i) => [A[0][i], A[1][i], A[2][i]]);
export const sameR = (A, B, tol = 1e-6) => !!A && !!B && A.every((r, i) => r.every((x, j) => Math.abs(x - B[i][j]) <= tol));
/* a turn of deg degrees about the build axis 'x' | 'y' | 'z' (right hand: +90 turns Y towards Z about X) */
export function axisR(ax, deg) {
  const a = THREE.MathUtils.degToRad(deg), c = Math.round(Math.cos(a) * 1e12) / 1e12, s = Math.round(Math.sin(a) * 1e12) / 1e12;
  if (ax === 'x') return [[1, 0, 0], [0, c, -s], [0, s, c]];
  if (ax === 'y') return [[c, 0, s], [0, 1, 0], [-s, 0, c]];
  return [[c, -s, 0], [s, c, 0], [0, 0, 1]];
}
export const m4 = (R) => new THREE.Matrix4().set(...R[0], 0, ...R[1], 0, ...R[2], 0, 0, 0, 0, 1);
/* the rotation rows of a world matrix (scale removed) */
export function rowsOf(M) {
  const q = new THREE.Quaternion(); M.decompose(new THREE.Vector3(), q, new THREE.Vector3());
  const e = new THREE.Matrix4().makeRotationFromQuaternion(q).elements;      // column-major
  return [[e[0], e[4], e[8]], [e[1], e[5], e[9]], [e[2], e[6], e[10]]];
}
/* the smallest rotation that turns the build-frame direction n to -Z (the face lies on the plate, the heading stays) */
export function layFlatR(n) {
  const v = new THREE.Vector3(...n).normalize();
  const q = new THREE.Quaternion().setFromUnitVectors(v, new THREE.Vector3(0, 0, -1));
  return rowsOf(new THREE.Matrix4().makeRotationFromQuaternion(q));
}
/* the R of a query: 9 numbers, row by row, at full precision */
export const rq = (R) => R.flat().map((x) => String(+x)).join(',');
export const round6 = (R) => R.map((r) => r.map((x) => Math.round(x * 1e6) / 1e6 + 0));

/* the box of objects (exact: every vertex), world coordinates */
export function boxOf(objs) {
  const b = new THREE.Box3();
  objs.forEach((o) => { o.updateMatrixWorld(true); b.expandByObject(o, true); });
  return b;
}
export function setWorld(o, W) {
  const inv = new THREE.Matrix4().copy(o.parent.matrixWorld).invert();
  new THREE.Matrix4().multiplyMatrices(inv, W).decompose(o.position, o.quaternion, o.scale);
  o.updateMatrixWorld(true);
}
/* turn objects by the build-frame rotation Rr about the centre of their joint box, then shift them so the box keeps
   its XY centre and its bottom (what knapsack_edit does for a turn about X / Y / Z or an orient move) */
export function turnObjects(objs, Rr, start = null) {
  const b0 = start || boxOf(objs), c = b0.getCenter(new THREE.Vector3());
  const M = new THREE.Matrix4().makeTranslation(c.x, c.y, c.z).multiply(m4(Rr)).multiply(new THREE.Matrix4().makeTranslation(-c.x, -c.y, -c.z));
  objs.forEach((o) => setWorld(o, M.clone().multiply(o.matrixWorld)));
  reseat(objs, b0);
}
export function reseat(objs, b0) {
  const b1 = boxOf(objs), c0 = b0.getCenter(new THREE.Vector3()), c1 = b1.getCenter(new THREE.Vector3());
  const d = new THREE.Matrix4().makeTranslation(c0.x - c1.x, c0.y - c1.y, b0.min.z - b1.min.z);
  objs.forEach((o) => setWorld(o, d.clone().multiply(o.matrixWorld)));
}
/* the box b leaves the free part of the view (the canvas without the viewer's top and bottom bands), or its centre -
   where the rotate gizmo sits - is so far off the middle (more than centre x the half width / height) that the rings
   are cut: after a turn of a long part the view has to be fitted again */
export function outOfView(view, b, centre = 0.5) {
  const cam = view.camera;
  cam.updateMatrixWorld();
  const yt = 1 - (2 * (view.topPad || 0)) / view.H, yb = -1 + (2 * (view.botPad || 0)) / view.H, m = 0.02;
  for (const x of [b.min.x, b.max.x]) for (const y of [b.min.y, b.max.y]) for (const z of [b.min.z, b.max.z]) {
    const q = new THREE.Vector3(x, y, z).project(cam);
    if (q.x < -1 + m || q.x > 1 - m || q.y > yt - m || q.y < yb + m) return true;
  }
  const c = b.getCenter(new THREE.Vector3()).project(cam);
  return Math.abs(c.x) > centre || Math.abs(c.y - (yt + yb) / 2) > (centre * (yt - yb)) / 2;
}
/* fit the view again around the box b - centred on it (where the rotate gizmo sits) and wide enough for b0 too (the
   ghost of the initial pose) - from the direction it looks now */
export function fitAround(view, b, b0 = null) {
  const c = b.getCenter(new THREE.Vector3()), u = b.clone();
  if (b0) u.union(b0);
  const h = new THREE.Vector3().subVectors(u.max, c).max(new THREE.Vector3().subVectors(c, u.min));
  view.resize();
  const dir = view.camera.position.clone().sub(view.controls.target).normalize();
  view.animateTo(view.computeFit([dir.x, dir.y, dir.z], new THREE.Box3(c.clone().sub(h), c.clone().add(h)), view.camera));
}

/* ================================================================== the rate client */
/* url(R, full, ctx) -> the GET url; onResult(rating, {R, full, ctx, latest}); onError(error, {R, full, ctx}); ctx: what
   the caller needs to place the answer (the part). One request in flight;
   asks made meanwhile collapse into the newest one, which is sent when the answer arrives; an answer older than the
   one shown is dropped */
export class Rater {
  constructor(url, onResult, onError) {
    this.url = url; this.onResult = onResult; this.onError = onError;
    this.seq = 0; this.shown = 0; this.next = null; this.busy = false;
  }
  rate(R, full = false, ctx = null) {
    this.next = { R, full, ctx, n: ++this.seq };
    if (!this.busy) this._pump();
  }
  /* forget what is asked and in flight (another part, closed) */
  reset() { this.next = null; this.shown = ++this.seq; }
  async _pump() {
    this.busy = true;
    while (this.next) {
      const q = this.next; this.next = null;
      try {
        const d = await api(this.url(q.R, q.full, q.ctx));
        if (q.n > this.shown) { this.shown = q.n; this.onResult(d, { ...q, latest: q.n === this.seq }); }
      } catch (e) {
        if (q.n > this.shown) this.onError?.(e, q);
      }
    }
    this.busy = false;
  }
}
export const rateQuery = (R, full) => `${R ? `R=${rq(R)}&` : ''}mask=${full ? 1 : 0}&xsec=${full ? 1 : 0}`;

/* the problems of the whole part for the IssueLegend: its explain rows without a face (the 'part' rows of
   /api/part/<uid>/rate; the job and learning endpoints use 'part' for the part's name) */
export const wholePart = (d) => (Array.isArray(d?.part) ? d.part : (d?.explain || []).filter((e) => !e.face && e.contribution > BAR_MIN)
  .map((e) => ({ term: e.term, rule: e.rule, title: e.title, contribution: e.contribution, what: '' })));

/* ================================================================== the issue bar */
/* rows of a rating (rate endpoint: explain, all terms; editor: explain_now / explain_packed, the largest few) */
const rowsOfRating = (r) => (r?.explain || r?.rows || []).filter((x) => x.contribution > BAR_MIN);
const penOf = (r) => (r ? +(r.penalty ?? r.pen) : NaN);
const penClass = (p) => (p < 0.3 ? 'good' : p < 1 ? '' : 'bad');

/* the key of the two series (initial: the light thin bar, now: the full bar) */
export const barKey = (names = ['initial', 'now'], cls = 'iblegend') => `<span class="${cls} muted"><span><i class="i0"></i>${esc(names[0])}</span><span><i class="i1"></i>${esc(names[1])}</span></span>`;

/* paired bars: rows [{label (html), title, a, b}] (a: the initial / packed value or null, b: now), sorted by the
   caller; one scale for both series. Initial: the light thin bar, now: the full bar (one hue, two steps); key: false
   leaves out the key line (the caller shows it) */
export function pairBars(rows, { names = ['initial', 'now'], max = null, dec = 2, empty = '', key = true } = {}) {
  if (!rows.length) return empty ? `<p class="muted small">${empty}</p>` : '';
  const two = rows.some((r) => r.a !== null && r.a !== undefined);
  const top = max ?? Math.max(0.05, ...rows.map((r) => Math.max(r.a || 0, r.b || 0)));
  const w = (v) => `${Math.max(0, Math.min(100, (100 * (v || 0)) / top)).toFixed(1)}%`;
  const delta = (r) => {
    if (!two || r.a === null || r.a === undefined) return '';
    const d = (r.b || 0) - (r.a || 0);
    return Math.abs(d) < 10 ** -dec / 2 ? '' : `<span class="ibd">${d > 0 ? '+' : '−'}${fmt(Math.abs(d), dec)}</span>`;
  };
  return `<div class="ibars${two ? ' two' : ''}">${rows.map((r) => `<div class="ibrow" title="${esc(r.title || '')}">
      <span class="bl">${r.label}</span>
      <span class="ibt">${two ? `<i class="i0" style="width:${w(r.a)}"></i>` : ''}<i class="i1" style="width:${w(r.b)}"></i></span>
      <span class="bv">${fmt(r.b || 0, dec)}${delta(r)}</span></div>`).join('')}</div>
    ${two && key ? `<div>${barKey(names)}</div>` : ''}`;
}

/* the issue bar of a part: init / now = a rating ({penalty|pen, explain|rows}); init null (or the same rotation):
   only the current factors. o: {estimate (now without O-XSEC), logged (the record's penalty), notes [html],
   names [initial, now], max rows, link (rule ids as links: data-rule), what (the line under the number), sub (a
   second line), compact (a short card - the Label tab: the key of the two series and the count of the factors not
   drawn go into the head's second line)} */
export function issueBar(init, now, o = {}) {
  if (!now) return '';
  const p1 = penOf(now), p0 = init ? penOf(init) : NaN, two = !!init && !o.same;
  const map = new Map();
  for (const [k, r] of [['b', now], ...(two ? [['a', init]] : [])]) {
    for (const x of rowsOfRating(r)) {
      const e = map.get(x.term) || { term: x.term, rule: x.rule, title: x.title, a: two ? 0 : null, b: 0, v: {}, w: x.weight };
      e[k] = x.contribution; e.v[k] = x.value; e.rule ||= x.rule; e.title ||= x.title;
      map.set(x.term, e);
    }
  }
  // largest first on either side, so a factor the turn removed (initial 0.27 -> now 0) stays in view
  const big = (e) => Math.max(e.b, e.a || 0);
  const all = [...map.values()].sort((x, y) => (big(y) - big(x)) || (y.b - x.b));
  const n = o.max || 7, shown = all.slice(0, n);
  const rows = shown.map((e) => ({
    label: `${o.link ? `<a href="#" data-rule="${esc(e.rule)}">${esc(e.rule || e.term)}</a>` : `<span class="rid">${esc(e.rule || e.term)}</span>`} <span class="muted">${esc(termShort(e.term))}</span>`,
    title: `${e.rule ? `${e.rule}: ` : ''}${e.title || e.term}\nnow: term ${fmt(e.v.b ?? 0, 3)} × weight ${fmt(e.w, 2)} = ${fmt(e.b, 3)}${two ? `\n${(o.names || ['initial'])[0]}: ${fmt(e.a, 3)}` : ''}`,
    a: two ? e.a : null, b: e.b }));
  let word = '';
  if (two && isFinite(p0) && isFinite(p1)) {
    const d = p1 - p0;
    word = Math.abs(d) < 0.005 ? '<span class="ibw same">= as good as the initial</span>'
      : d < 0 ? `<span class="ibw better">▼ better by ${fmt(-d, 2)}</span>` : `<span class="ibw worse">▲ worse by ${fmt(d, 2)}</span>`;
  }
  const tag = o.estimate ? `<span class="ibtag" title="while the part is turned the rating leaves out O-XSEC (the slow cross-section term)${two ? ', on both sides' : ''}; the exact rating follows on release">estimate</span>` : '';
  const names = o.names || ['initial', 'now'], nm = all.length - n;
  const moreTxt = nm > 0 ? `+${nm} smaller factor${nm > 1 ? 's' : ''}` : '';
  const logged = o.logged !== undefined && o.logged !== null ? `logged when packed: ${fmt(o.logged, 2)}` : '';
  const line2 = o.compact ? [logged && esc(logged), o.sub, two ? barKey(names, 'iblegend inl') : '', moreTxt].filter(Boolean).join(' · ')
    : [logged && esc(logged), o.sub].filter(Boolean).join('<br>');
  const head = `<div class="ibhead"><b class="ibpen ${penClass(p1)}">${fmt(p1, 2)}</b>
    <span class="ibsub">${two ? `<span class="muted">${esc(names[0])} ${fmt(p0, 2)} → ${esc(names[1])}</span> ${word}` : esc(o.what || 'rule-book penalty')} · ${penaltyWord(p1)}${tag}
      ${line2 ? `<br><span class="muted">${line2}</span>` : ''}</span></div>`;
  const notes = (o.notes || []).filter(Boolean).map((t) => `<div class="ibnote">${t}</div>`).join('');
  const more = moreTxt && !o.compact ? `<div class="muted small">${moreTxt}</div>` : '';
  return `<div class="ibar${o.estimate ? ' est' : ''}${o.compact ? ' compact' : ''}">${head}${notes}${pairBars(rows, { names, key: !o.compact, empty: 'no orientation term costs anything here' })}${more}</div>`;
}

/* ================================================================== turning in a viewer */
/* view: the Viewer; o: { onDrag(R) (every change while a ring is dragged), onRelease(R) (once per drag), onPick(R, hit)
   (lay a face on the plate: the new R), zOnly() (only the Z ring: the small-parts cage), shown() (the view shows the
   objects now: else gizmo and ghost hide), size (of the gizmo, 1 = a ring of 1/8 of the view height) }. The objects keep their place in the view (their parent); the gizmo and
   the ghost live in the scene, outside the view's content (never picked, framed or cut). live: the owner is open. */
export class Turner {
  constructor(view, o = {}) {
    this.view = view; this.o = o; this.objs = []; this.snap = true; this.on = true; this.armed = false; this.live = true;
    this.pivot = new THREE.Object3D(); this.pivot.name = 'turn-pivot'; view.scene.add(this.pivot);
    const tc = this.tc = new TransformControls(view.camera, view.renderer.domElement);
    tc.setMode('rotate'); tc.setSpace('world'); tc.setSize(o.size || 0.85);
    tc.setRotationSnap(THREE.MathUtils.degToRad(SNAP_DEG));
    tc.userData.noAO = true; tc.traverse((x) => { x.userData.noAO = true; });
    view.scene.add(tc);
    view.tc = tc;                                   // the viewer gives it its camera (ortho / perspective) every frame
    this.ghostG = new THREE.Group(); this.ghostG.name = 'turn-ghost'; this.ghostG.userData.noAO = true; view.scene.add(this.ghostG);
    tc.addEventListener('change', () => view.invalidate());
    tc.addEventListener('dragging-changed', (e) => {
      view.controls.enabled = !e.value;
      view.dragging = e.value;
    });
    tc.addEventListener('mouseDown', () => this._start());
    tc.addEventListener('objectChange', () => this._move());
    tc.addEventListener('mouseUp', () => this._end());
    // a click (no travel) on the gizmo still selects; a drag that turned the part is no click
    view.clickGuard = () => !!(this.drag && this.drag.changed);
    view.tcTick = () => {
      const show = this.live && !!this.tc.object && (this.o.shown?.() ?? true), ghost = this.live && (this.o.shown?.() ?? true);
      if (this.tc.visible !== show || this.tc.enabled !== show) { this.tc.visible = show; this.tc.enabled = show; view.dirty = true; }
      if (this.ghostG.visible !== ghost) { this.ghostG.visible = ghost; view.dirty = true; }
      // where the gizmo is on the screen (centre x, y and ring radius in px of the canvas), on the viewer element for
      // the flows and tests (as the editor's data-edit-*)
      const g = show ? this.screen() : '';
      if ((view.host.dataset.gizmo || '') !== g) { if (g) view.host.dataset.gizmo = g; else delete view.host.dataset.gizmo; }
    };
  }
  screen() {
    const v = this.view, cam = v.camera, c = this.pivot.getWorldPosition(new THREE.Vector3());
    const f = cam.isOrthographicCamera ? (cam.top - cam.bottom) / cam.zoom
      : c.distanceTo(cam.position) * Math.min(1.9 * Math.tan(Math.PI * cam.fov / 360) / cam.zoom, 7);
    const rw = 0.5 * f * this.tc.size / 4, right = new THREE.Vector3().setFromMatrixColumn(cam.matrixWorld, 0).normalize();
    const px = (w) => { const q = w.clone().project(cam); return [((q.x + 1) / 2) * v.W, ((1 - q.y) / 2) * v.H]; };
    const [x, y] = px(c), [x2, y2] = px(c.clone().addScaledVector(right, rw));
    return `${x.toFixed(1)},${y.toFixed(1)},${Math.hypot(x2 - x, y2 - y).toFixed(1)}`;
  }
  get dragging() { return !!this.drag; }
  setSnap(on) { this.snap = on; this.tc.setRotationSnap(on ? THREE.MathUtils.degToRad(SNAP_DEG) : null); }
  setOn(on) { this.on = on; this.attach(this.objs); }
  /* the objects turned together (a unit of the layout, the part of a Label view); [] detaches */
  attach(objs) {
    this.objs = objs || [];
    if (!this.on || !this.objs.length) { this.tc.detach(); this.view.invalidate(); return; }
    this.place();
    this.tc.attach(this.pivot);
    const z = !!this.o.zOnly?.();
    this.tc.showX = !z; this.tc.showY = !z; this.tc.showE = !z;
    this.view.invalidate();
  }
  /* the gizmo to the centre of the objects' box (after a move, a turn or a server pose) */
  place() {
    if (this.drag || !this.objs.length) return;
    const c = boxOf(this.objs).getCenter(new THREE.Vector3());
    this.pivot.position.copy(c); this.pivot.quaternion.identity(); this.pivot.updateMatrixWorld(true);
    this.view.invalidate();
  }
  R() { return this.objs.length ? rowsOf(this.objs[0].matrixWorld) : null; }
  _start() {
    if (!this.objs.length) return;
    this.drag = { q0: this.pivot.quaternion.clone(), W0: this.objs.map((o) => o.matrixWorld.clone()), b0: boxOf(this.objs),
      c: this.pivot.position.clone(), changed: false };
  }
  _move() {
    const d = this.drag;
    if (!d) return;
    const dq = this.pivot.quaternion.clone().multiply(d.q0.clone().invert());
    if (dq.angleTo(new THREE.Quaternion()) < 1e-7) {
      if (!d.changed) return;
    }
    d.changed = true;
    const c = d.c, M = new THREE.Matrix4().makeTranslation(c.x, c.y, c.z).multiply(new THREE.Matrix4().makeRotationFromQuaternion(dq))
      .multiply(new THREE.Matrix4().makeTranslation(-c.x, -c.y, -c.z));
    this.objs.forEach((o, i) => setWorld(o, M.clone().multiply(d.W0[i])));
    reseat(this.objs, d.b0);
    this.view.invalidate();
    this.o.onDrag?.(this.R());
  }
  _end() {
    const d = this.drag;
    this.drag = null;
    if (!d) return;
    this.place();
    if (d.changed) this.o.onRelease?.(this.R());
    // the click guard of the viewer runs before this: it saw the drag
  }
  /* "lay a face on the plate": the next click on one of the objects picks the face */
  arm(on = !this.armed) { this.armed = on; this.view.host.classList.toggle('picking', on); return on; }
  /* a click of the viewer while armed: true when it was taken (a face of the turned objects) */
  pick(hit) {
    if (!this.armed) return false;
    let o = hit?.object;
    while (o && !this.objs.includes(o) && o.parent) o = o.parent;
    if (!o || !this.objs.includes(o) || !hit.face) return false;
    const n = hit.face.normal.clone().transformDirection(hit.object.matrixWorld);
    this.arm(false);
    if (n.z < -0.99999) { this.o.onPick?.(null, hit); return true; }       // it lies on the plate already
    const Rn = mul3(layFlatR([n.x, n.y, n.z]), this.R());
    this.o.onPick?.(Rn, hit);
    return true;
  }
  /* the ghost of the initial pose: clones of the objects' geometry turned to the rotations Rs (one per object; null:
     no ghost), standing where the objects stand (their box keeps its XY centre and bottom) */
  ghost(Rs) {
    this.clearGhost();
    if (!Rs || !this.objs.length) return;
    const col = viewerColor('xray'), mat = new THREE.MeshBasicMaterial({ color: col, transparent: true, opacity: 0.16, depthWrite: false, side: THREE.DoubleSide });
    const lmat = new THREE.LineBasicMaterial({ color: col, transparent: true, opacity: 0.7, depthWrite: false });
    const clones = this.objs.map((o, i) => {
      const g = new THREE.Mesh(o.geometry, mat); g.raycast = () => {}; g.userData.noAO = true; g.renderOrder = 3;
      const e = o.children.find((x) => x.userData.edge);
      if (e) { const l = new THREE.LineSegments(e.geometry, lmat); l.raycast = () => {}; l.userData.noAO = true; g.add(l); }
      g.matrixAutoUpdate = true;
      const p = new THREE.Vector3().setFromMatrixPosition(o.matrixWorld);
      g.quaternion.setFromRotationMatrix(m4(Rs[i] || Rs[0])); g.position.copy(p);
      this.ghostG.add(g); g.updateMatrixWorld(true);
      return g;
    });
    reseat(clones, boxOf(this.objs));
    this.ghostG.userData.mats = [mat, lmat];
    this.view.invalidate();
  }
  clearGhost() {
    (this.ghostG.userData.mats || []).forEach((m) => m.dispose());
    this.ghostG.clear(); this.ghostG.userData.mats = null;
    this.view.invalidate();
  }
  dispose() { this.attach([]); this.clearGhost(); this.arm(false); }
}
