/* live part motion of the build room and its replay. The engine sends frames (DESIGN 3.8):
   {seq, t, stage, kind: place | layout | remove, items: [{name, key, m}], best}; m = 4x4 row-major placement of the
   template with that key. Parts glide (position lerp, rotation slerp) from where they are to the new target. */
import { THREE, prepGeometry, fetchGLB, firstGeometry, partColor } from './viewer.js';

const DROP_MM = 60;                  // newly placed parts drop in from this height

function decompose(m) {
  const p = new THREE.Vector3(), q = new THREE.Quaternion(), s = new THREE.Vector3();
  m.decompose(p, q, s);
  return { p, q };
}

export class Motion {
  constructor(viewer, { geomUrl, colorOf }) {
    this.v = viewer; this.geomUrl = geomUrl; this.colorOf = colorOf;
    this.group = new THREE.Group(); this.group.name = 'build room';
    this.loading = new Map();        // key -> promise of its geometry
    this.prep = new Map();           // key -> prepared geometry (creased normals, edges)
    this.state = new Map();          // name -> {key, m}: the layout as the frames describe it
    this.inst = new Map();           // name -> {mesh, from, to, t0, dur}: what is drawn
    this.animate = true; this.dur = 450;
    this.best = null; this.stage = ''; this.t = 0;
  }

  attach() {
    this.v.setContent(this.group, 'motion');
    this.v.onFrame = (now) => this.step(now);
  }
  detach() { if (this.v.onFrame) this.v.onFrame = null; }
  reset() {
    this.group.clear(); this.state.clear(); this.inst.clear();
    this.best = null; this.stage = ''; this.t = 0; this.v.invalidate();
  }
  get count() { return this.state.size; }
  /* the colours of the drawn parts again (colorOf changed: the Consumers colour mode on or off) */
  recolor() {
    for (const inst of this.inst.values()) {
      const c = this.colorOf(inst.key);
      inst.mesh.material.color.set(partColor(c)); inst.mesh.userData.srcColor = c;
    }
    this.v.secSig = null; this.v.invalidate();
  }
  /* another job: its template meshes (the cage above all) are not those of the last one */
  forget() {
    this.reset();
    for (const c of this.prep.values()) { c.g.dispose(); c.e?.dispose(); }
    this.prep.clear(); this.loading.clear();
  }

  apply(f, animate = this.animate) {
    if (f.kind === 'layout') {
      const keep = new Set();
      for (const it of f.items || []) { keep.add(it.name); this._target(it, animate, false); }
      for (const name of [...this.state.keys()]) if (!keep.has(name)) this._remove(name);
    } else if (f.kind === 'remove') {
      for (const it of f.items || []) this._remove(it.name);
    } else {
      for (const it of f.items || []) this._target(it, animate, true);
    }
    this.stage = f.stage || this.stage; this.t = f.t ?? this.t;
    if (f.best) this.best = f.best;
    this.v.invalidate();
  }

  /* jump to a whole layout (replay seek) */
  load(state) {
    for (const name of [...this.inst.keys()]) if (!state.has(name)) this._remove(name);
    for (const [name, s] of state) this._target({ name, key: s.key, m: s.m }, false, false);
  }

  _target(it, animate, drop) {
    const m = it.m.isMatrix4 ? it.m : new THREE.Matrix4().set(...it.m);
    this.state.set(it.name, { key: it.key, m });
    const inst = this.inst.get(it.name);
    if (!inst) { this._spawn(it.name, it.key, m, animate && drop); return; }
    const to = decompose(m);
    if (animate) { inst.from = { p: inst.mesh.position.clone(), q: inst.mesh.quaternion.clone() }; inst.to = to; inst.t0 = performance.now(); inst.dur = this.dur; }
    else { inst.to = to; inst.dur = 0; this._pose(inst, 1); }
  }

  _spawn(name, key, m, drop) {
    const prep = this.prep.get(key);
    if (!prep) { this._load(key); return; }                  // drawn when the geometry has arrived (_sync)
    const mesh = this.v.dress(new THREE.Mesh(), prep, this.colorOf(key));
    mesh.name = name;
    const to = decompose(m), inst = { mesh, key, from: null, to, t0: 0, dur: 0 };
    if (drop) { inst.from = { p: to.p.clone().add(new THREE.Vector3(0, 0, DROP_MM)), q: to.q.clone() }; inst.t0 = performance.now(); inst.dur = this.dur; this._pose(inst, 0); }
    else this._pose(inst, 1);
    this.group.add(mesh); this.inst.set(name, inst);
  }

  _remove(name) {
    this.state.delete(name);
    const inst = this.inst.get(name);
    if (inst) { this.group.remove(inst.mesh); inst.mesh.material.dispose(); this.inst.delete(name); }
  }

  _load(key) {
    if (this.loading.has(key)) return;
    const p = fetchGLB(this.geomUrl(key))
      .then(({ gltf }) => { this.prep.set(key, prepGeometry(firstGeometry(gltf))); this._sync(); })
      .catch(() => setTimeout(() => this.loading.delete(key), 3000));   // e.g. the cage while the job runs: try again later
    this.loading.set(key, p);
  }

  _sync() {
    for (const [name, s] of this.state) if (!this.inst.has(name) && this.prep.has(s.key)) this._spawn(name, s.key, s.m, false);
    this.v.content.updateMatrixWorld(true);
    this.v.invalidate();
  }

  _pose(inst, k) {
    const { mesh, from, to } = inst;
    if (k >= 1 || !from) { mesh.position.copy(to.p); mesh.quaternion.copy(to.q); return; }
    mesh.position.lerpVectors(from.p, to.p, k);
    mesh.quaternion.slerpQuaternions(from.q, to.q, k);
  }

  step(now) {
    let moving = false;
    for (const inst of this.inst.values()) {
      if (!inst.dur) continue;
      const k = (now - inst.t0) / inst.dur;
      if (k >= 1) { this._pose(inst, 1); inst.dur = 0; } else { this._pose(inst, 1 - Math.pow(1 - Math.max(k, 0), 3)); moving = true; }
    }
    return moving || !!this.replay?.tick(now);
  }
}

/* replay of a finished job's frames: play / pause, seek, speed */
export class Replay {
  constructor(motion, frames, onTime) {
    this.m = motion; this.frames = frames; this.onTime = onTime;
    this.T = frames.length ? Math.max(frames[frames.length - 1].t, 0.01) : 0;
    this.layouts = frames.map((f, i) => (f.kind === 'layout' ? i : -1)).filter((i) => i >= 0);
    this.t = 0; this.i = 0; this.playing = false; this.speed = Math.max(1, this.T / 20); this.last = 0;
    motion.replay = this;
  }
  /* layout at time t: the last full layout frame before t, then the place / remove frames after it */
  stateAt(t) {
    const fr = this.frames;
    let lo = 0, hi = this.layouts.length - 1, start = 0;
    while (lo <= hi) { const mid = (lo + hi) >> 1; if (fr[this.layouts[mid]].t <= t) { start = this.layouts[mid]; lo = mid + 1; } else hi = mid - 1; }
    const st = new Map();
    let i = fr[start] && fr[start].t <= t ? start : 0;
    for (; i < fr.length && fr[i].t <= t; i++) {
      const f = fr[i];
      if (f.kind === 'layout') { st.clear(); f.items.forEach((it) => st.set(it.name, { key: it.key, m: new THREE.Matrix4().set(...it.m) })); }
      else if (f.kind === 'remove') f.items.forEach((it) => st.delete(it.name));
      else f.items.forEach((it) => st.set(it.name, { key: it.key, m: new THREE.Matrix4().set(...it.m) }));
    }
    return { st, i, f: fr[i - 1] };
  }
  seek(t) {
    this.t = Math.max(0, Math.min(this.T, t));
    const { st, i, f } = this.stateAt(this.t);
    this.i = i; this.m.load(st);
    if (f) { this.m.stage = f.stage; this.m.best = f.best || this.m.best; }
    this.onTime?.(this.t, f);
    this.m.v.invalidate();
  }
  play() {
    if (this.t >= this.T) this.seek(0);
    this.playing = true; this.last = performance.now(); this.m.v.invalidate();
  }
  pause() { this.playing = false; }
  tick(now) {
    if (!this.playing) return false;
    const dt = (now - this.last) / 1000; this.last = now;
    this.t = Math.min(this.T, this.t + dt * this.speed);
    this.m.dur = Math.max(120, Math.min(450, 900 / Math.sqrt(this.speed)));
    let f = null;
    while (this.i < this.frames.length && this.frames[this.i].t <= this.t) { f = this.frames[this.i++]; this.m.apply(f, true); }
    this.onTime?.(this.t, f);
    if (this.t >= this.T) this.playing = false;
    return true;
  }
  stop() { this.playing = false; if (this.m.replay === this) this.m.replay = null; }
}
