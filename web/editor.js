/* the layout editor (knapsack 5, the owner's feature 4: "after packing / slicing and before exporting, I would like to
   be able to move parts within the box by x-, y-, z-arrows (also for the training box to optimize manually)"; knapsack
   6: "I want to be able to move the parts such that I can show what orientation would be better than the initial
   orientation. The issue bar showing which factor contributes the most for a bad rating should also update if the
   user moves the part").

   One component for the Result step (web/app.js) and the training box of the Learning view (web/training.js):
   - select a part: click it in the 3D view or in the list ([ / ] the previous / next part); the small-parts cage and
     its contents move as one part
   - move it: the X / Y / Z −/+ buttons of the pad or the keys ← → (X), ↑ ↓ (Y), PageUp / PageDown (Z); step 1 / 5 /
     10 mm or a custom one, Shift = 5x the step
   - turn it (v6): ±90° about X / Y / Z (buttons; keys T, Y, R, Shift the other way), free rotation by dragging a ring
     of the rotate gizmo (G shows / hides it; snap 15° on / off), "lay a face on the plate" (L, then click the face),
     back to the initial orientation. The cage only turns about Z. A drag is one move ({op:'orient', R}), so undo takes
     it back in one step. While the orientation differs from the packed one, a ghost shows the initial pose.
   - the issue bar of the selected part (v6): the factors of its rating, largest first, initial (packed) vs now, live
     while a ring is dragged (an estimate without O-XSEC, web/rater.js) and exact on release; the face issue colours
     of the part (I) with their legend follow the exact rating
   - undo / redo (Ctrl+Z, Ctrl+Shift+Z or Ctrl+Y), reset to the packed layout
   The moves are a list from the packed layout. Every change is validated on the server with the checks of the final
   check (box clearances, gaps to the neighbours, nesting extraction - knapsack_edit): a part that breaks one is
   shown red with its reasons, and the host blocks export / save while any part is invalid. The view moves at once
   (a local prediction); the server's poses replace it when the validation answers (the newest request wins). While a
   ring is dragged only the rating is asked (light); the layout is checked on release.
   knapsack 6.2 (the owner: "learn from every adjustment made in the sand box"): every validation carries the editor
   session (one per opening), its request number and the count of resets so far; the server records each valid layout
   that differs from the step before as an adjustment the model learns from (knapsack_learn, kind 'adjustment') and
   answers with the count. */
import { THREE } from './viewer.js';
import { esc, fmt, store, wayText, api } from './util.js';
import { IssueLegend, issueGeometry, paint as paintIssues, decodeMask } from './issues.js';
import { Rater, Turner, issueBar, axisR, mul3, tr3, sameR, rowsOf, turnObjects, round6, wholePart, SNAP_DEG } from './rater.js';

const STEPS = [1, 5, 10];
const SHIFT_X = 5;                                  // Shift: 5x the step
const KEY_AX = { ArrowLeft: [0, -1], ArrowRight: [0, 1], ArrowUp: [1, 1], ArrowDown: [1, -1], PageUp: [2, 1], PageDown: [2, -1] };
const KEY_TURN = { t: 'x', y: 'y', r: 'z' };       // free keys (not the view keys 1-4 f o e x s b a i of the app / training box)
const AX = ['X', 'Y', 'Z'];
const RED = 0x9b1c10, OVER = 0xff1f1f, SEL = 0x3fb950;   // invalid: emissive + a red skin; selected: a green box
const HATCH = [16 * Math.min(window.devicePixelRatio || 1, 2), 6 * Math.min(window.devicePixelRatio || 1, 2)];   // stripe period, light part (device px)
const sanitize = (n) => THREE.PropertyBinding.sanitizeNodeName(String(n));
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const r4 = (x) => Math.round(x * 1e4) / 1e4;
const sgn = (x) => (x > 0 ? '+' : x < 0 ? '−' : '');
const isTurn = (m) => m.op === 'rotate' || m.op === 'orient';
/* an editor session: one per opening, so the server keeps the adjustments of one opening together */
const newSession = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

/* consecutive moves of one part merge into one; zero moves drop out. An orientation (absolute) replaces the turns of the
   same part right before it: every turn keeps the part's XY centre and bottom, so only the last one counts */
export function compactMoves(moves) {
  const out = [];
  for (const m of moves) {
    const last = out[out.length - 1];
    if (m.op === 'move' && last && last.op === 'move' && last.part === m.part) {
      last.d = last.d.map((x, i) => r4(x + m.d[i]));
      if (last.d.every((x) => Math.abs(x) < 1e-9)) out.pop();
    } else if (m.op === 'move') {
      if (m.d.some((x) => Math.abs(x) >= 1e-9)) out.push({ op: 'move', part: m.part, d: m.d.map(r4) });
    } else if (m.op === 'orient') {
      while (out.length && out[out.length - 1].part === m.part && isTurn(out[out.length - 1])) out.pop();
      out.push({ op: 'orient', part: m.part, R: round6(m.R) });
    } else out.push({ ...m });
  }
  return out;
}

export class LayoutEditor {
  /* o: { view, pad (element in the viewer), panel (element of the side panel), validate(moves) -> Promise<result>,
          onResult(result), onChange(), keys() -> whether the keyboard belongs to this editor now, kind (the view
          content kind of the edited layout: clicks on other content are ignored), blockText,
          rateUrl(part, R, full) -> the rate endpoint of a copy (v6: live issue bar; none: the validation's rows only),
          legend (element for the issue legend of the selected part), openRule(rule id) } */
  /* o.validate(moves, meta) -> Promise<result>: meta = { session, seq, resets } of the request, for the body (the
     server records the adjustments of a session, the newest request first; a step after a reset starts a new segment) */
  constructor(o) {
    this.o = o; this.view = o.view; this.session = ''; this.resets = 0;
    this.active = false; this.moves = []; this.saved = []; this.undoS = []; this.redoS = [];
    this.sel = null; this.res = null; this.seq = 0; this.timer = null; this.waiting = false; this.err = '';
    this.step = store.get('edit-step', 5); this.custom = store.get('edit-custom', 2);
    this.ringOn = store.get('edit-ring', true); this.issuesOn = store.get('edit-issues', true);
    this.objs = new Map();                          // member name (sanitised) -> its mesh in the view
    this.unitOf = new Map();                        // member name -> the unit (part or cage) it moves with
    this.helpers = new THREE.Group(); this.helpers.name = 'edit-helpers';
    // v6: turning, the live rating and the issue colours of the selected part
    this.live = null;                               // {unit, R, rating, estimate} - the newest rating of the selection
    this.initEst = new Map();                       // unit -> the estimate (no O-XSEC) of its packed orientation
    this.issueObj = null;                           // the mesh shown with its issue colours
    this.turner = new Turner(this.view, {
      onDrag: (R) => this.dragged(R), onRelease: (R) => this.released(R), onPick: (R) => this.laid(R),
      zOnly: () => !!this.selPart()?.cage, shown: () => this.onLayout() });
    this.turner.setSnap(store.get('edit-snap', true));
    this.turner.live = false;
    this.rater = new Rater((R, full, unit) => o.rateUrl(unit, R, full), (d, q) => this.rated(d, q), (e, q) => this.rateFailed(e, q));
    this.legend = o.legend ? new IssueLegend(o.legend, () => this.repaintIssues()) : null;
    this._key = (e) => this.onKey(e);
    o.pad.addEventListener('click', (e) => this.onPad(e));
    o.pad.addEventListener('change', (e) => this.onPadInput(e));
    o.panel.addEventListener('click', (e) => this.onPanel(e));
  }

  get dirty() { return !same(compactMoves(this.moves), compactMoves(this.saved)); }
  get valid() { return !!this.res && this.res.ok && !this.waiting; }
  get invalid() { return this.res ? this.res.invalid : []; }
  payload() { return compactMoves(this.moves); }

  /* ---- life cycle */
  open(saved = []) {
    this.active = true; this.session = newSession(); this.resets = 0;
    this.saved = compactMoves(saved); this.moves = this.saved.map((m) => ({ ...m }));
    this.undoS = []; this.redoS = []; this.sel = null; this.res = null; this.err = '';
    this.live = null; this.initEst.clear(); this.rater.reset();
    this._opt = { onClick: this.view.opt.onClick, hoverHighlight: this.view.opt.hoverHighlight };
    this.view.opt.onClick = (hit) => this.pick(hit);
    // no hover tint on the edited layout (it would clear the red of an invalid part); other content keeps it
    const prev = this._opt.hoverHighlight;
    Object.defineProperty(this.view.opt, 'hoverHighlight', { configurable: true, enumerable: true,
      get: () => (this.onLayout() ? false : prev) });
    this.view.setHover(null);
    document.addEventListener('keydown', this._key, true);
    this.turner.live = true;
    this.attach();
    this.o.pad.classList.remove('hidden');
    this.renderPad(); this.renderPanel();
    this.request(0);
  }
  close() {
    if (!this.active) return;
    this.active = false; clearTimeout(this.timer); this.seq++;
    document.removeEventListener('keydown', this._key, true);
    delete this.view.opt.hoverHighlight;            // the accessor of open()
    this.view.opt.onClick = this._opt?.onClick;
    if (this._opt?.hoverHighlight !== undefined) this.view.opt.hoverHighlight = this._opt.hoverHighlight;
    this.clearIssues(); this.turner.dispose(); this.turner.live = false; this.rater.reset(); this.live = null;
    this.legend?.hide();
    this.paint(true); this.helpers.removeFromParent();
    this.o.pad.classList.add('hidden'); this.o.panel.innerHTML = '';
    for (const k of ['invalid', 'moves', 'ms']) delete this.o.panel.dataset[k];
    this.view.invalidate();
  }
  /* after the view's content was (re)loaded: find the copies again and show the current draft on them */
  attach() {
    this.objs.clear(); this.issueObj = null;
    this.view.content.updateMatrixWorld(true);
    this.view.content.traverse((o) => { if (o.isMesh && o.userData.part && o.name) this.objs.set(o.name, o); });
    if (!this.helpers.parent) this.view.overlay.add(this.helpers);
    if (this.res) this.applyPoses(this.res);
    this.paint(); this.syncTurn(); this.view.invalidate();
    if (this.sel) this.rateNow();
  }
  markSaved(moves) { this.saved = compactMoves(moves ?? this.moves); this.renderPanel(); this.o.onChange?.(); }
  objOf(name) { return this.objs.get(sanitize(name)); }
  members(unit) { return (this.res?.parts.find((p) => p.name === unit)?.members) || [unit]; }
  selPart() { return this.sel ? this.res?.parts.find((p) => p.name === this.sel) || null : null; }
  unitObjs(unit) { return this.members(unit).map((n) => this.objOf(n)).filter(Boolean); }

  /* ---- the moves */
  push(m, predicted = false) {
    if (!this.active) return;
    this.undoS.push(this.moves.map((x) => ({ ...x }))); this.redoS = [];
    this.moves = compactMoves([...this.moves, m]);
    if (!predicted) this.predict(m);
    this.request();
  }
  need() { if (this.sel) return true; this.flash('select a part first: click it in the view or in the list'); return false; }
  nudge(ax, s, big) {
    if (!this.need()) return;
    const d = [0, 0, 0]; d[ax] = s * this.stepMM() * (big ? SHIFT_X : 1);
    this.push({ op: 'move', part: this.sel, d });
  }
  turn(s) { this.turnAx('z', s); }
  /* ±90° about the build axis ax (a Z turn is sent as before knapsack 6: without its axis) */
  turnAx(ax, s) {
    if (!this.need()) return;
    if (ax !== 'z' && this.selPart()?.cage) { this.flash('the small-parts cage only turns about Z'); return; }
    const deg = s > 0 ? 90 : 270;
    this.push(ax === 'z' ? { op: 'rotate', part: this.sel, deg } : { op: 'rotate', part: this.sel, axis: ax, deg });
  }
  /* the part's orientation set to R (lay flat, a drag, back to the initial one) */
  orient(R, predicted = false) {
    if (!this.need() || !R) return;
    this.push({ op: 'orient', part: this.sel, R }, predicted);
  }
  /* back to the packed orientation: without moves of its own the part's turns just drop out, else it is turned back
     where it stands */
  resetOrient() {
    const p = this.selPart();
    if (!this.need() || !p?.orient) return;
    if (sameR(this.curR(p.name), p.orient.R_packed, 1e-5)) { this.flash('the part has its initial orientation'); return; }
    const mine = this.moves.filter((m) => m.part === p.name || p.members.includes(m.part));
    if (mine.every(isTurn)) {
      this.undoS.push(this.moves.map((x) => ({ ...x }))); this.redoS = [];
      this.moves = this.moves.filter((m) => !mine.includes(m));
      this.request();
    } else this.orient(p.orient.R_packed);
  }
  layFace() {
    if (!this.need()) return;
    if (this.selPart()?.cage) { this.flash('the small-parts cage only turns about Z'); return; }
    const on = this.turner.arm();
    this.flash(on ? 'click the face of the selected part that should lie on the plate (Esc: cancel)' : '', on ? 8000 : 1);
    this.renderPad();
  }
  laid(R) {
    this.renderPad();
    if (!R) { this.flash('this face lies on the plate already'); return; }
    this.orient(R);
  }
  undo() { if (!this.undoS.length) return; this.redoS.push(this.moves); this.moves = this.undoS.pop(); this.request(); }
  redo() { if (!this.redoS.length) return; this.undoS.push(this.moves); this.moves = this.redoS.pop(); this.request(); }
  /* a reset / discard counts up this.resets: the server tells it from the moves going back (an undo across an invalid
     layout looks the same), even when its request merges with the next one or is answered late */
  reset() {
    if (!this.moves.length) return;
    this.undoS.push(this.moves); this.redoS = []; this.moves = []; this.resets++; this.request();
  }
  discard() {
    if (!this.dirty) return;
    this.undoS.push(this.moves); this.redoS = []; this.moves = this.saved.map((m) => ({ ...m })); this.resets++; this.request();
  }
  stepMM() { return this.step === 'c' ? Math.max(0.01, +this.custom || 1) : +this.step; }
  /* the rotation of a unit as the view shows it (its first member, part -> build) */
  curR(unit) { const o = this.unitObjs(unit)[0]; return o ? rowsOf(o.matrixWorld) : null; }

  /* the view follows at once: translate the copies, or turn them (about the vertical axis through their box centre, or
     about the box centre with the bottom kept - what the server does) */
  predict(m) {
    const objs = this.unitObjs(m.part);
    if (!objs.length) return;
    if (m.op === 'move') {
      const M = new THREE.Matrix4().makeTranslation(m.d[0], m.d[1], m.d[2]);
      for (const o of objs) this.setWorld(o, M.clone().multiply(o.matrixWorld));
    } else {
      const Rr = m.op === 'orient' ? mul3(m.R, tr3(rowsOf(objs[0].matrixWorld))) : axisR(m.axis || 'z', m.deg);
      turnObjects(objs, Rr);
    }
    this.paint(); this.syncTurn(); this.view.invalidate();
    if (isTurn(m) && m.part === this.sel) this.rateNow();
  }
  setWorld(o, W) {
    const inv = new THREE.Matrix4().copy(o.parent.matrixWorld).invert();
    new THREE.Matrix4().multiplyMatrices(inv, W).decompose(o.position, o.quaternion, o.scale);
    o.updateMatrixWorld(true);
  }

  /* ---- validation on the server (the newest request wins) */
  request(delay = 25) {
    clearTimeout(this.timer);
    const n = ++this.seq;
    this.waiting = true; this.renderPad(); this.o.onChange?.();
    this.timer = setTimeout(async () => {
      try {
        const res = await this.o.validate(this.payload(), { session: this.session, seq: n, resets: this.resets });
        if (n !== this.seq || !this.active) return;
        this.waiting = false; this.err = ''; this.apply(res);
      } catch (e) {
        if (n !== this.seq || !this.active) return;
        this.waiting = false; this.err = e.message; this.renderPanel(); this.renderPad(); this.o.onChange?.();
      }
    }, delay);
  }
  apply(res) {
    this.res = res;
    this.unitOf.clear();
    for (const p of res.parts) for (const m of p.members) this.unitOf.set(sanitize(m), p.name);
    if (this.sel && !res.parts.some((p) => p.name === this.sel)) this.select(null, true);
    if (!this.turner.dragging) this.applyPoses(res);
    this.paint(); this.renderPad(); this.renderPanel(); this.syncTurn();
    // the server's rotation of the selection: its exact rating (face colours) when the view has not asked for it yet
    const sp = this.selPart();
    if (sp?.orient && !this.turner.dragging && !(this.live && this.live.unit === sp.name && sameR(this.live.R, sp.orient.R, 1e-5) && !this.live.estimate)) this.rateNow();
    this.o.onResult?.(res); this.o.onChange?.();
    this.view.invalidate();
  }
  applyPoses(res) {
    for (const p of res.parts) {
      for (const [name, m] of Object.entries(p.poses || {})) {
        const o = this.objOf(name);
        if (o) this.setWorld(o, new THREE.Matrix4().fromArray(m).transpose());     // row-major from the server
      }
    }
  }

  /* ---- turning: the gizmo on the selection, the ghost of its initial pose */
  syncTurn() {
    if (!this.active) return;
    const objs = this.sel && this.onLayout() ? this.unitObjs(this.sel) : [];
    if (!this.turner.dragging) {
      if (this.turner.objs.length !== objs.length || objs.some((o, i) => o !== this.turner.objs[i])) this.turner.attach(objs);
      else this.turner.place();
    }
    const p = this.selPart();
    if (p?.orient && objs.length === 1 && !sameR(rowsOf(objs[0].matrixWorld), p.orient.R_packed, 1e-4)) {
      if (!this.turner.dragging || !this.turner.ghostG.children.length) this.turner.ghost([p.orient.R_packed]);
    } else this.turner.clearGhost();
  }
  dragged(R) {
    if (!this.sel) return;
    this.syncTurn();
    if (this.o.rateUrl && this.selPart()?.orient) {
      this.ensureInitEst(this.sel);
      this.rater.rate(R, false, this.sel);
    }
    this.paint();
  }
  released(R) {
    if (!this.sel) return;
    this.orient(R, true);                                       // one move per drag (undo: one step)
    this.syncTurn(); this.rateNow();
  }
  /* the exact rating (with the face mask) of the selection as the view shows it */
  rateNow() {
    const p = this.selPart();
    if (!this.o.rateUrl || !p?.orient) { this.renderBar(); return; }
    const R = this.curR(p.name);
    if (R) this.rater.rate(R, true, p.name);
  }
  ensureInitEst(unit) {
    const p = this.selPart();
    if (this.initEst.has(unit) || !p?.orient) return;
    this.initEst.set(unit, null);
    api(this.o.rateUrl(unit, p.orient.R_packed, false))
      .then((d) => { this.initEst.set(unit, d); this.renderBar(); })
      .catch(() => this.initEst.delete(unit));
  }
  rated(d, q) {
    if (!this.active || q.ctx !== this.sel) return;
    this.live = { unit: q.ctx, R: q.R, rating: d, estimate: !q.full };
    this.renderBar();
    if (q.full && q.latest) this.showIssues(q.ctx, d);
  }
  rateFailed(e, q) {
    if (!this.active || q.ctx !== this.sel) return;
    this.live = { unit: q.ctx, R: q.R, rating: null, error: e.message };
    this.renderBar();
  }

  /* ---- issue colours of the selected part (the mask of its exact rating, in the face order of the layout file) */
  showIssues(unit, d) {
    const o = this.unitObjs(unit)[0];
    if (!this.issuesOn || !d?.mask || !o || o.geometry.index || o.geometry.attributes.position.count !== 3 * d.faces) {
      this.clearIssues(); this.legend?.hide(); return;
    }
    if (this.issueObj && this.issueObj !== o) this.clearIssues();
    const mask = decodeMask(d.mask), hidden = this.legend?.hidden || new Set();
    if (!o.userData.issueSwap) {
      const ig = issueGeometry({ g: o.geometry, e: null }, mask, hidden).g;
      o.userData.issueSwap = { geometry: o.geometry, material: o.material };
      o.geometry = ig; o.material = this.view.partMaterial(0xffffff, true); o.userData.plainCap = true;
      this.issueObj = o;
    } else {
      o.geometry.userData.mask = mask;
      paintIssues(o.geometry.attributes.color, mask, hidden);
    }
    this.legend?.render(Object.fromEntries(d.issues.map((r) => [r.key, r.share])), wholePart(d),
      { title: 'Printing issues', sub: `${unit} · penalty ${fmt(d.penalty, 2)}` });
    this.paint();
  }
  repaintIssues() {
    const o = this.issueObj;
    if (o?.geometry.userData.mask) paintIssues(o.geometry.attributes.color, o.geometry.userData.mask, this.legend.hidden);
    this.view.invalidate();
  }
  clearIssues() {
    const o = this.issueObj;
    this.issueObj = null;
    if (!o?.userData.issueSwap) return;
    const s = o.userData.issueSwap;
    o.geometry.dispose(); o.material.dispose();
    o.geometry = s.geometry; o.material = s.material; delete o.userData.issueSwap; o.userData.plainCap = false;
    this.view.invalidate();
  }
  setIssues(on) {
    this.issuesOn = on; store.set('edit-issues', on);
    if (!on) { this.clearIssues(); this.legend?.hide(); this.paint(); } else this.rateNow();
    this.renderPad();
  }
  setRing(on) { this.ringOn = on; store.set('edit-ring', on); this.turner.setOn(on); this.syncTurn(); this.renderPad(); }
  setSnap(on) { store.set('edit-snap', on); this.turner.setSnap(on); this.renderPad(); }

  /* ---- look: invalid parts red (emissive + a box), the selected part in a green box */
  paint(clear = false) {
    const bad = new Set(), sel = new Set();
    if (!clear && this.res) for (const p of this.res.parts) if (!p.ok) p.members.forEach((m) => bad.add(sanitize(m)));
    if (!clear && this.sel) this.members(this.sel).forEach((m) => sel.add(sanitize(m)));
    // an invalid part: a translucent red skin over it (a child mesh on its geometry: it moves with the part, the section
    // clips it like the parts, it is not picked) and a red emissive; the part's own material colour stays as it is.
    // The skin is hatched with light diagonal stripes in screen space: red alone is close to the orange and red part
    // colours of the palette, the stripes do not depend on the hue
    if (!this.ovMat) {
      this.ovMat = new THREE.MeshBasicMaterial({ color: OVER, transparent: true, opacity: 0.62, depthWrite: false,
        polygonOffset: true, polygonOffsetFactor: -1, polygonOffsetUnits: -1 });
      this.ovMat.onBeforeCompile = (sh) => {
        sh.fragmentShader = sh.fragmentShader.replace('#include <color_fragment>', `#include <color_fragment>
          if (mod(gl_FragCoord.x + gl_FragCoord.y, ${HATCH[0].toFixed(1)}) < ${HATCH[1].toFixed(1)}) diffuseColor = vec4(1.0, 0.96, 0.94, 0.86);`);
      };
      this.ovMat.customProgramCacheKey = () => 'knapsack-invalid-hatch';
    }
    this.ovMat.clippingPlanes = this.view.clipOn ? [this.view.plane] : null; this.ovMat.needsUpdate = true;
    let red = 0;
    for (const [name, o] of this.objs) {
      // the part shown with its issue colours keeps them visible (its reasons, the panel and the pad say it is invalid)
      const on = bad.has(name) && !o.userData.issueSwap;
      o.material?.emissive?.setHex(on ? RED : 0x000000);
      let ov = o.userData.editSkin;
      if (on && !ov) {
        ov = new THREE.Mesh(o.geometry, this.ovMat);
        Object.assign(ov.userData, { noAO: true, editSkin: true }); ov.raycast = () => {}; ov.renderOrder = 2;
        o.add(ov); o.userData.editSkin = ov;
      } else if (!on && ov) { o.remove(ov); delete o.userData.editSkin; }
      red += bad.has(name) ? 1 : 0;
    }
    // what the editor shows, on the viewer element (for the flows and tests, as data-section-*)
    Object.assign(this.view.host.dataset, { editRed: String(red), editSel: clear ? '' : this.sel || '' });
    this.helpers.children.forEach((h) => { h.geometry.dispose(); h.material.dispose(); });
    this.helpers.clear();
    if (clear) { delete this.view.host.dataset.editRed; delete this.view.host.dataset.editSel; return; }
    const box = (names, color, opacity) => {
      const b = new THREE.Box3();
      names.forEach((n) => { const o = this.objs.get(n); if (o) b.expandByObject(o, true); });
      if (b.isEmpty()) return;
      const h = new THREE.Box3Helper(b, color);
      h.material.transparent = true; h.material.opacity = opacity; h.material.depthTest = false; h.renderOrder = 10;
      h.userData.noAO = true; h.raycast = () => {};
      this.helpers.add(h);
    };
    if (this.res) for (const p of this.res.parts) if (!p.ok) box(p.members.map(sanitize), 0xe8644e, 0.85);
    if (this.sel) box([...sel], SEL, 1);
    this.view.invalidate();
  }

  /* ---- selection */
  /* the view shows the layout being edited (the main view may show a part preview meanwhile) */
  onLayout() { return this.active && (!this.o.kind || this.view.content.userData.kind === this.o.kind); }
  pick(hit) {
    if (!this.onLayout()) return;
    if (this.turner.armed) {                              // lay a face on the plate: a face of the selected part
      if (!this.turner.pick(hit)) { this.turner.arm(false); this.flash('lay a face on the plate: click a face of the selected part'); this.renderPad(); }
      return;
    }
    let o = hit?.object;
    while (o && !this.unitOf.has(o.name) && o.parent) o = o.parent;
    this.select(o ? this.unitOf.get(o.name) : null);
  }
  select(unit, quiet = false) {
    const prev = this.sel;
    this.sel = unit || null;
    if (prev !== this.sel) {
      this.clearIssues(); this.legend?.hide(); this.rater.reset(); this.live = null; this.turner.arm(false); this.barSeen = null;
    }
    if (quiet) return;
    this.paint(); this.renderPad(); this.renderPanel(); this.syncTurn();
    if (prev !== this.sel && this.sel) this.rateNow();
    const row = this.o.panel.querySelector(`.ed-row[data-u="${CSS.escape(this.sel || '')}"]`);
    row?.scrollIntoView({ block: 'nearest' });
  }
  cycle(s) {
    const names = (this.res?.parts || []).map((p) => p.name);
    if (!names.length) return;
    const i = names.indexOf(this.sel);
    this.select(names[(i + s + names.length) % names.length] ?? names[0]);
  }

  /* ---- keyboard (capture phase: the arrow keys of the section bar, the view keys stay with the app otherwise) */
  onKey(e) {
    if (!this.active || (this.o.keys && !this.o.keys())) return;
    if (e.target.closest && e.target.closest('input, select, textarea')) return;
    const k = e.key, mod = e.ctrlKey || e.metaKey, lk = k.length === 1 ? k.toLowerCase() : k;
    let done = true;
    if (mod && (k === 'z' || k === 'Z')) { if (e.shiftKey) this.redo(); else this.undo(); }
    else if (mod && (k === 'y' || k === 'Y')) this.redo();
    else if (mod || e.altKey) done = false;
    else if (KEY_AX[k]) { if (this.sel) this.nudge(KEY_AX[k][0], KEY_AX[k][1], e.shiftKey); else done = false; }
    else if (KEY_TURN[lk]) { if (this.sel) this.turnAx(KEY_TURN[lk], e.shiftKey ? -1 : 1); else done = false; }
    else if (lk === 'l') { if (this.sel) this.layFace(); else done = false; }
    else if (lk === 'g') this.setRing(!this.ringOn);
    else if (lk === 'i') this.setIssues(!this.issuesOn);
    else if (k === ']') this.cycle(1);
    else if (k === '[') this.cycle(-1);
    else if (k === 'Escape' && this.turner.armed) { this.turner.arm(false); this.flash('', 1); this.renderPad(); }
    else if (k === 'Escape' && this.sel) this.select(null);
    else done = false;
    if (done) { e.preventDefault(); e.stopImmediatePropagation(); }
  }

  /* ---- pad (in the viewer): selected part, X / Y / Z −/+, step, turns, undo / redo / reset */
  onPad(e) {
    const b = e.target.closest('button'); if (!b || b.disabled) return;
    if (b.dataset.ax) this.nudge(+b.dataset.ax, +b.dataset.s, e.shiftKey);
    else if (b.dataset.turn) this.turnAx(b.dataset.turn, +b.dataset.s);
    else if (b.dataset.step) { this.step = b.dataset.step === 'c' ? 'c' : +b.dataset.step; store.set('edit-step', this.step); this.renderPad(); }
    else if (b.dataset.act === 'rot') this.turn(e.shiftKey ? -1 : 1);
    else if (b.dataset.act === 'ring') this.setRing(!this.ringOn);
    else if (b.dataset.act === 'snap') this.setSnap(!this.turner.snap);
    else if (b.dataset.act === 'lay') this.layFace();
    else if (b.dataset.act === 'initial') this.resetOrient();
    else if (b.dataset.act === 'issues') this.setIssues(!this.issuesOn);
    else if (b.dataset.act === 'undo') this.undo();
    else if (b.dataset.act === 'redo') this.redo();
    else if (b.dataset.act === 'reset') this.reset();
  }
  onPadInput(e) {
    if (!e.target.classList.contains('ep-custom')) return;
    this.custom = Math.max(0.01, +e.target.value || 1); this.step = 'c';
    store.set('edit-custom', this.custom); store.set('edit-step', 'c'); this.renderPad();
  }
  renderPad() {
    if (!this.active) return;
    this.o.pad.dataset.busy = this.waiting ? '1' : '0';
    const p = this.selPart(), dis = this.sel ? '' : 'disabled', tilt = this.sel && !p?.cage ? '' : 'disabled';
    const st = this.step, cur = this.stepMM();
    const turned = p?.orient && !sameR(this.curR(p.name), p.orient.R_packed, 1e-5);
    const tb = (ax, key) => `<span class="ep-ax ep-turn" role="group" aria-label="turn about ${ax}"><b>${ax}</b>`
      + `<button ${ax === 'Z' ? dis : tilt} data-turn="${ax.toLowerCase()}" data-s="-1" title="turn −90° about ${ax} (Shift+${key})" aria-label="turn ${ax} minus 90 degrees">−90</button>`
      + `<button ${ax === 'Z' ? dis : tilt} data-turn="${ax.toLowerCase()}" data-s="1" title="turn +90° about ${ax} (${key})" aria-label="turn ${ax} plus 90 degrees">+90</button></span>`;
    this.o.pad.innerHTML = `
      <div class="ep-row">
        <span class="ep-sel ${p && !p.ok ? 'bad' : ''}" title="${esc(this.sel || '')}">${this.sel ? `<b>${esc(this.sel)}</b>` : '<span class="muted">click a part to select it</span>'}</span>
        ${AX.map((a, i) => `<span class="ep-ax" role="group" aria-label="move along ${a}"><b>${a}</b><button ${dis} data-ax="${i}" data-s="-1" title="${a} − ${fmt(cur, 2)} mm (Shift: ×${SHIFT_X})" aria-label="${a} minus">−</button><button ${dis} data-ax="${i}" data-s="1" title="${a} + ${fmt(cur, 2)} mm (Shift: ×${SHIFT_X})" aria-label="${a} plus">+</button></span>`).join('')}
        <span class="grow"></span>
        <span class="ep-busy ${this.waiting ? '' : 'hidden'}" aria-live="polite">checking …</span>
        <button class="ep-btn" data-act="undo" ${this.undoS.length ? '' : 'disabled'} title="undo (Ctrl+Z)">↶ undo</button>
        <button class="ep-btn" data-act="redo" ${this.redoS.length ? '' : 'disabled'} title="redo (Ctrl+Shift+Z)">↷ redo</button>
        <button class="ep-btn" data-act="reset" ${this.moves.length ? '' : 'disabled'} title="back to the packed layout">reset</button>
      </div>
      <div class="ep-row ep-turns">
        <span class="muted ep-lbl">turn</span>${tb('X', 'T')}${tb('Y', 'Y')}${tb('Z', 'R')}
        <button class="ep-btn ${this.turner.armed ? 'on' : ''}" ${tilt} data-act="lay" aria-pressed="${this.turner.armed}" title="lay a face on the plate: then click the face (L)">⤓ lay a face down</button>
        <button class="ep-btn" ${turned ? '' : 'disabled'} data-act="initial" title="back to the packed orientation (the part stays where it is)">↺ initial</button>
      </div>
      <div class="ep-row">
        <span class="muted ep-lbl">step</span>
        <span class="seg-mini ep-step">${STEPS.map((s) => `<button data-step="${s}" class="${st === s ? 'on' : ''}">${s} mm</button>`).join('')}<button data-step="c" class="${st === 'c' ? 'on' : ''}">custom</button></span>
        <input class="ep-custom" type="number" min="0.01" max="500" step="0.1" value="${esc(this.custom)}" aria-label="custom step in mm" ${st === 'c' ? '' : 'tabindex="-1"'}><span class="muted">mm</span>
        <span class="grow"></span>
        <button class="ep-btn ${this.ringOn ? 'on' : ''}" data-act="ring" aria-pressed="${this.ringOn}" title="free rotation: drag a ring of the gizmo on the selected part (G shows / hides it)">◎ drag rings</button>
        <button class="ep-btn ${this.turner.snap ? 'on' : ''}" data-act="snap" aria-pressed="${this.turner.snap}" title="the rings turn in steps of ${SNAP_DEG}°">snap ${SNAP_DEG}°</button>
        <button class="ep-btn ${this.issuesOn ? 'on' : ''}" data-act="issues" aria-pressed="${this.issuesOn}" title="issue colours of the selected part (I)">issues</button>
      </div>
      <div class="ep-keys muted">← → X · ↑ ↓ Y · PgUp / PgDn Z · Shift ×${SHIFT_X} · T Y R turn (Shift: back) · L lay down · G rings · I issues · Ctrl+Z undo · [ ] part · Esc</div>`;
  }

  /* ---- panel (side): status, the selected part with its issue bar, the parts with their state */
  onPanel(e) {
    const a = e.target.closest('[data-rule]');
    if (a) { e.preventDefault(); if (a.dataset.rule) this.o.openRule?.(a.dataset.rule); return; }
    const r = e.target.closest('.ed-row'); if (r) this.select(r.dataset.u);
  }
  flash(msg, ms = 2500) { this.err = msg; this.renderPanel(); setTimeout(() => { if (this.err === msg) { this.err = ''; this.renderPanel(); } }, ms); }
  renderPanel() {
    if (!this.active) return;
    const res = this.res;
    if (!res) { this.o.panel.innerHTML = `<p class="muted">${this.err ? `<span class="bad">⚠ ${esc(this.err)}</span>` : 'checking the layout …'}</p>`; return; }
    const bad = res.parts.filter((p) => !p.ok), moved = res.parts.filter((p) => p.moved);
    const nest = res.checks?.nesting ? ', detangling' : '';
    const status = bad.length
      ? `<div class="ed-status bad" role="status">⚠ ${bad.length} part${bad.length > 1 ? 's' : ''} invalid – ${esc(this.o.blockText || 'export blocked')} until ${bad.length > 1 ? 'they pass' : 'it passes'} the final check</div>`
      : `<div class="ed-status ok" role="status">✓ every part passes the final check (box, gaps${nest})${moved.length ? ` · ${moved.length} moved` : ''}</div>`;
    const sp = this.selPart();
    const pos = (p) => `x ${fmt(p.lo[0], 1)} · y ${fmt(p.lo[1], 1)} · z ${fmt(p.lo[2], 1)}`;
    const shift = (p) => [...p.shift_mm.map((v, i) => (Math.abs(v) > 1e-9 ? `${AX[i]} ${sgn(v)}${fmt(Math.abs(v), Math.abs(v) % 1 ? 1 : 0)}` : '')).filter(Boolean),
      p.tilted ? '⟳ tilted' : p.turn_deg ? `⟳ ${p.turn_deg}°` : p.turned ? '⟳ turned' : ''].filter(Boolean).join(' · ');
    const selHtml = sp ? `<div class="ed-sel${sp.ok ? '' : ' bad'}"><b>${esc(sp.name)}</b>${sp.cage ? ` <span class="muted">(cage with ${sp.members.length - 1} small parts)</span>` : ''}
        <div class="muted small">lowest corner ${pos(sp)} mm${sp.moved ? ` · moved ${shift(sp)}` : ''}${sp.min_gap_mm != null ? ` · nearest part ${fmt(sp.min_gap_mm, 1)} mm${sp.nearest ? ` (${esc(sp.nearest)})` : ''}` : ''}</div>
        ${sp.reasons.length ? `<ul class="ed-why">${sp.reasons.map((r) => `<li>${esc(r)}</li>`).join('')}</ul>` : ''}
        ${sp.nested_in ? `<div class="small ed-nest">lies in <b>${esc(sp.nested_in.host)}</b>${sp.nested_in.direction ? ` · comes out towards <b>${esc(wayText(sp.nested_in.direction))}</b>` : ''} <span class="muted">(P-NEST)</span></div>` : ''}
        ${sp.holds?.length ? `<div class="small ed-nest">holds ${sp.holds.map(esc).join(', ')} in its cavity <span class="muted">(P-NEST)</span></div>` : ''}
        ${sp.notes.length ? `<ul class="ed-note">${sp.notes.map((r) => `<li>${esc(r)}</li>`).join('')}</ul>` : ''}
        ${sp.orient ? '<div class="ed-ibar" aria-live="polite"></div>' : sp.cage ? '<p class="muted small">the cage has no orientation rating; it turns about Z only</p>' : ''}</div>`
      : '<p class="muted small ed-hint">Select a part: click it in the 3D view or in the list below.</p>';
    const inside = new Map((res.nested || []).map((r) => [r.copy, r]));           // P-NEST: the parts in a cavity
    const nestBadge = (p) => {
      const r = inside.get(p.name);
      return r ? ` <span class="badge nestb" title="lies in ${esc(r.host)}${r.direction ? `: comes out towards ${esc(wayText(r.direction))}` : ''} (P-NEST)">in ${esc(r.host)}</span>` : '';
    };
    const rows = res.parts.map((p) => `<li class="ed-row${p.ok ? '' : ' bad'}${p.name === this.sel ? ' on' : ''}" data-u="${esc(p.name)}" tabindex="-1">
        <span class="ed-st" aria-label="${p.ok ? 'valid' : 'invalid'}">${p.ok ? '✓' : '⚠'}</span><span class="ed-n">${esc(p.name)}${p.out_of_lock ? ' <span class="badge warnb" title="turned out of the orientation lock">lock</span>' : ''}${nestBadge(p)}</span>
        <span class="ed-m muted">${p.moved ? esc(shift(p)) : ''}</span>
        ${p.ok ? '' : `<span class="ed-r">${esc(p.reasons[0] || '')}${p.reasons.length > 1 ? ` (+${p.reasons.length - 1})` : ''}</span>`}</li>`).join('');
    const note = res.checks?.nesting === false && res.checks?.nesting_note ? `<p class="muted small">${esc(res.checks.nesting_note)}</p>` : '';
    // every valid adjustment is a lesson for the model (recorded by the server; none when the run is not in the learning data)
    const adj = res.adjust, na = adj?.steps ?? 0;
    const lesson = adj ? `<p class="small ed-adj" data-steps="${na}">${na} adjustment${na === 1 ? '' : 's'} recorded – each one teaches the model${adj.capped ? ' (this session records no more)' : ''}; Save also keeps the whole edit as an example</p>` : '';
    Object.assign(this.o.panel.dataset, { invalid: res.invalid.join(','), moves: String(res.n_moves), ms: String(res.timing?.total_ms ?? '') });
    this.o.panel.innerHTML = `${status}${this.err ? `<p class="${this.err.startsWith('click') || this.err.startsWith('lay') ? 'warn' : 'bad'} small">${this.err.startsWith('click') ? '' : '⚠ '}${esc(this.err)}</p>` : ''}${selHtml}
      <ul class="ed-list" aria-label="parts">${rows}</ul>${note}
      <p class="muted small">${res.n_moves} move${res.n_moves === 1 ? '' : 's'} from the packed layout · checked in ${fmt(res.timing?.total_ms, 0)} ms</p>${lesson}`;
    this.renderBar();
  }
  /* the issue bar of the selected part: initial (packed) vs now; while a ring is dragged both as estimates (no O-XSEC),
     else exact - the newest rating of the view's rotation, or the validation's rows */
  renderBar() {
    const el = this.o.panel.querySelector('.ed-ibar'), p = this.selPart();
    if (!el || !p?.orient) return;
    const o = p.orient, lv = this.live && this.live.unit === p.name ? this.live : null;
    const R = this.curR(p.name) || o.R;
    let now = { pen: o.pen, rows: o.explain_now }, init = { pen: o.pen_packed, rows: o.explain_packed }, est = false;
    if (lv?.rating && (this.turner.dragging || sameR(lv.R, R, 1e-5))) { now = lv.rating; est = !!lv.estimate; }
    if (est && this.initEst.get(p.name)) init = this.initEst.get(p.name);   // both as estimates while turning
    const turned = !sameR(R, o.R_packed, 1e-5);
    const lock = now.in_lock ?? o.in_lock, allowed = now.allowed ?? o.allowed;
    const notes = [
      !allowed ? '<span class="warn-t">⚠ not allowed by the part\'s orientation rule (fixed / upright)</span>' : '',
      turned && o.lock != null && (est ? false : lock === false) ? `<span class="warn-t">⚠ outside the packer's orientation lock (penalty above ${fmt(o.lock, 2)}): counts as a relaxed copy in J</span>` : '',
      lv?.error ? `<span class="bad">⚠ rating: ${esc(lv.error)}</span>` : '',
    ];
    el.innerHTML = `<div class="ed-ih">Orientation <span class="muted">${turned ? 'initial (packed) vs now' : 'as packed'}${est ? ' · turning …' : ''}</span></div>`
      + issueBar(turned ? init : null, now, { estimate: est, notes, names: ['initial', 'now'], link: !!this.o.openRule, max: 6,
        what: 'penalty of the packed orientation' });
    el.dataset.pen = String(now.penalty ?? now.pen); el.dataset.estimate = est ? '1' : '0';
    el.dataset.top = (now.explain || now.rows || [])[0]?.term || '';
    // a turned selection brings its bar into the panel's view (it sits below the part's reasons and notes; the Result
    // card has the run's figures above it): on its first turn and when a new check adds or drops reasons above it -
    // not on every rating while a ring is dragged. After the frame: the host redraws its own figures above the
    // panel after a check (onResult)
    if (turned && (this.barSeen !== p.name || this.barRes !== this.res)) {
      this.barSeen = p.name; this.barRes = this.res;
      requestAnimationFrame(() => this.o.panel.querySelector('.ed-ibar')?.scrollIntoView({ block: 'nearest' }));
    } else if (!turned && this.barSeen === p.name) this.barSeen = null;
  }
}
