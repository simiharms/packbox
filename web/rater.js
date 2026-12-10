/* turning a part in the part dialog and its live rule-book rating (knapsack 7: the operator orients every part with the
   rings; the packer only turns parts about Z). Used by the part dialog (web/popup.js):
   - Rater: the client of a rating endpoint (GET /api/part/<uid>/rulebook, knapsack_rulepanel on the server). One
     request in flight, the newest rotation wins (sequence numbers); while a part is dragged it asks for the quick
     rating (full=0), on release for the full one (with the issue mask).
   - Turner: free rotation by drag about the build's X and Y axes only (three r160 TransformControls, rotate mode,
     world axes, with RingControls below so the ring follows the pointer; the Z ring, the screen ring E and the
     trackball XYZE are hidden: the packer chooses the turn about Z).
     The orbit pauses while a ring is dragged; snap 15 deg. onDrag / onRelease get the ring and the angle of the drag
     ({axis: 'X' | 'Y', angle: radians from the start of the drag}) for the label at the pointer. "Face down" lays a
     picked face on the plate (its normal turned to -Z by the smallest rotation, so the heading stays). The turned
     part keeps the XY centre and the bottom of its box; the ghost shows the pose the dialog opened with.
   - tiltOf / tiltText: the fixed tilt readout (spec 3.3), the same numbers as knapsack_v7.tilt_of (test vectors:
     test/data/tilt_cases.json).
   R is a rotation as 3 rows (part -> build coordinates, v' = R v), as the server sends it. */
import { THREE, viewerColor } from './viewer.js';
import { TransformControls } from 'three/addons/controls/TransformControls.js';
import { api } from './util.js';

export const SNAP_DEG = 15;
export const BAR_MIN = 0.004;                    // contributions below this count as none (the whole-part rows)

/* ================================================================== rotations (3 rows) */
export const I3 = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
export const mul3 = (A, B) => A.map((r) => [0, 1, 2].map((j) => r[0] * B[0][j] + r[1] * B[1][j] + r[2] * B[2][j]));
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

/* ================================================================== the fixed tilt readout (spec 3.3) */
/* the tilt of rotation R (part (CAD) frame -> build frame, as rules R; the imported orientation is the identity):
   tilt_deg  = degrees(arccos(R[2][2])), the angle between the part's CAD +Z and the build's up axis;
   up_part   = R[2], the build's up direction in CAD coordinates;
   axis_up   = the CAD axis closest to up_part (the side that points up), lean_deg its angle to up_part;
   lean_to   = the CAD axis (not +-axis_up) up_part leans towards, null below 0.05 deg.
   Ties (dot products equal when rounded to 9 decimals): Z before Y before X, + before - (as knapsack_v7.tilt_of).
   Turns about Z (by the operator or the packer) never change it. Minus signs are U+2212. */
const MINUS = '\u2212';
const TILT_AXES = [['Z', 2], ['Y', 1], ['X', 0]].flatMap(([n, k]) => [1, -1].map((sg) => {
  const v = [0, 0, 0]; v[k] = sg; return [`${sg > 0 ? '+' : MINUS}${n}`, v];
}));
const dot3 = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const r9 = (x) => Math.round(x * 1e9) / 1e9;
const deg = (x) => (Math.acos(Math.max(-1, Math.min(1, x))) * 180) / Math.PI;
const argmax = (xs) => xs.reduce((best, x, i) => (x > xs[best] ? i : best), 0);     // the first of equal values wins
export function tiltOf(R) {
  const n = Math.hypot(...R[2]) || 1e-12, u = R[2].map((x) => x / n);
  const tau = deg(R[2][2]);
  const i = argmax(TILT_AXES.map(([, a]) => r9(dot3(u, a))));
  const [name, a] = TILT_AXES[i];
  const delta = deg(dot3(u, a));
  let leanTo = null;
  if (delta >= 0.05) {
    const ua = dot3(u, a), v = u.map((x, k) => x - ua * a[k]);
    const others = TILT_AXES.filter(([, b]) => Math.abs(dot3(b, a)) < 0.5);
    leanTo = others[argmax(others.map(([, b]) => r9(dot3(v, b))))][0];
  }
  let text;
  if (tau < 0.05) text = ['Tilt from imported 0.0°', 'As imported (CAD +Z up)'];
  else if (tau > 179.95) text = ['Tilt from imported 180.0°', `Upside down (CAD ${MINUS}Z up)`];
  else if (leanTo === null) text = [`Tilt from imported ${tau.toFixed(1)}°`, `Up: CAD ${name}`];
  else text = [`Tilt from imported ${tau.toFixed(1)}°`, `Up: CAD ${name}, ${delta.toFixed(1)}° towards CAD ${leanTo}`];
  return { tilt_deg: Math.round(tau * 1e4) / 1e4, up_part: u.map((x) => Math.round(x * 1e6) / 1e6), axis_up: name,
    lean_deg: Math.round(delta * 1e4) / 1e4, lean_to: leanTo, text };
}
export const tiltText = (R) => tiltOf(R).text;
export const TILT_HELP = 'Angle between the part\'s CAD +Z axis and the build\'s up axis. Turns about Z (by you or the packer) never change it.';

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
   /api/part/<uid>/rate) */
export const wholePart = (d) => (Array.isArray(d?.part) ? d.part : (d?.explain || []).filter((e) => !e.face && e.contribution > BAR_MIN)
  .map((e) => ({ term: e.term, rule: e.rule, title: e.title, contribution: e.contribution, what: '' })));

/* ================================================================== turning in a viewer */
/* The rings of three's TransformControls turn by the pointer's travel across the ring times 20 / (camera distance).
   The viewer's orthographic camera stands at a fixed distance, so there a small part turned far less than the pointer
   moved, and with snap 15 deg a short drag did not turn it at all. RingControls lets the grabbed point of an X / Y / Z
   ring follow the pointer instead, in both cameras and at any zoom:
   - the ring seen at an angle: the angle of the pointer about the ring's centre, in the ring's plane;
   - the ring seen nearly edge-on (its plane within ~20 deg of the line of sight): the pointer's travel along the ring
     divided by the ring's radius (the near side of the ring follows the pointer).
   Other modes and handles keep three's behaviour. rotationAxis / rotationAngle are set as three sets them. */
const EDGE_ON = 0.35;                            // |axis . eye| below this: the ring is seen nearly edge-on
const _ray = new THREE.Raycaster();
class RingControls extends TransformControls {
  /* the rings' radius in world units: the gizmo scales its handles by factor * size / 4, and a ring has radius 0.5 */
  ringRadius(c) {
    const cam = this.camera;
    const f = cam.isOrthographicCamera ? (cam.top - cam.bottom) / cam.zoom
      : c.distanceTo(this.cameraPosition) * Math.min(1.9 * Math.tan(Math.PI * cam.fov / 360) / cam.zoom, 7);
    return 0.5 * f * this.size / 4;
  }
  _hit(pointer, plane) {
    _ray.setFromCamera(pointer, this.camera);
    return _ray.ray.intersectPlane(plane, new THREE.Vector3());
  }
  pointerDown(pointer) {
    super.pointerDown(pointer);
    this._ring = null;
    if (!this.dragging || this.mode !== 'rotate' || !['X', 'Y', 'Z'].includes(this.axis)) return;
    const a = new THREE.Vector3(+(this.axis === 'X'), +(this.axis === 'Y'), +(this.axis === 'Z'));
    if (this.space === 'local') a.applyQuaternion(this.worldQuaternion);
    const c = this.worldPositionStart.clone(), eye = this.eye.clone(), r = { a, c, rw: this.ringRadius(c), acc: 0 };
    if (Math.abs(a.dot(eye)) >= EDGE_ON) {
      r.plane = new THREE.Plane().setFromNormalAndCoplanarPoint(a, c);
      const v = this._hit(pointer, r.plane)?.sub(c);
      if (!v || v.lengthSq() < 1e-12) { r.plane = null; } else {
        r.u = v.normalize(); r.w = a.clone().cross(r.u); r.th = 0;
      }
    }
    if (!r.plane) {
      // edge-on: travel in the screen plane through the centre, along a x eye (the near side moves that way for +angle)
      r.t = a.clone().cross(eye);
      if (r.t.lengthSq() < 1e-12) return;              // cannot happen with the threshold above; three's way then
      r.t.normalize();
      r.screen = new THREE.Plane().setFromNormalAndCoplanarPoint(eye, c);
      r.p0 = this._hit(pointer, r.screen);
      if (!r.p0) return;
    }
    this._ring = r;
  }
  pointerMove(pointer) {
    const r = this._ring;
    if (!r || !this.dragging || this.object === undefined || this.axis === null || pointer.button !== -1) {
      if (!r) super.pointerMove(pointer);
      return;
    }
    let ang;
    if (r.plane) {
      const v = this._hit(pointer, r.plane)?.sub(r.c);
      if (!v || v.lengthSq() < (1e-3 * r.rw) ** 2) return;          // on the centre: no direction
      const th = Math.atan2(v.dot(r.w), v.dot(r.u));
      let d = th - r.th;
      d -= Math.round(d / (2 * Math.PI)) * 2 * Math.PI;             // unwrapped: a turn past 180 deg keeps counting
      r.th = th; r.acc += d; ang = r.acc;
    } else {
      const p = this._hit(pointer, r.screen);
      if (!p) return;
      ang = p.sub(r.p0).dot(r.t) / r.rw;
    }
    if (this.rotationSnap) ang = Math.round(ang / this.rotationSnap) * this.rotationSnap;
    this.rotationAxis.copy(r.a).applyQuaternion(this._parentQuaternionInv);
    this.rotationAngle = ang;
    this.object.quaternion.setFromAxisAngle(this.rotationAxis, ang).multiply(this._quaternionStart).normalize();
    this.dispatchEvent({ type: 'change' });
    this.dispatchEvent({ type: 'objectChange' });
  }
  pointerUp(pointer) {
    super.pointerUp(pointer);
    if (!this.dragging) this._ring = null;
  }
}

/* view: the Viewer; o: { onDrag(R, {axis, angle}) (every change while a ring is dragged: the ring 'X' | 'Y' and the
   angle in radians from the start of the drag, snapped; sign: right hand about the world axis), onRelease(R, {axis,
   angle}) (once per drag), onPick(R, hit) (face down: the new R), shown() (the view shows the objects now: else gizmo
   and ghost hide), size (of the gizmo, 1 = a ring of 1/8 of the view height) }. The objects keep their place in the
   view (their parent); the gizmo and the ghost live in the scene, outside the view's content (never picked, framed or
   cut). live: the owner is open. */
export class Turner {
  constructor(view, o = {}) {
    this.view = view; this.o = o; this.objs = []; this.snap = true; this.on = true; this.armed = false; this.live = true;
    this.pivot = new THREE.Object3D(); this.pivot.name = 'turn-pivot'; view.scene.add(this.pivot);
    const tc = this.tc = new RingControls(view.camera, view.renderer.domElement);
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
      // the UI check (tools/ui_check_v7.py)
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
    // only the X and Y rings: the packer chooses the turn about Z. The gizmo hides every handle whose name holds 'E'
    // (the screen ring E, the trackball XYZE) unless all three axes are shown, and the picker skips hidden handles
    this.tc.showX = true; this.tc.showY = true; this.tc.showZ = false;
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
    d.ring = { axis: this.tc.axis, angle: this.tc.rotationAngle };
    this.o.onDrag?.(this.R(), d.ring);
  }
  _end() {
    const d = this.drag;
    this.drag = null;
    if (!d) return;
    this.place();
    if (d.changed) this.o.onRelease?.(this.R(), d.ring || { axis: this.tc.axis, angle: this.tc.rotationAngle });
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
