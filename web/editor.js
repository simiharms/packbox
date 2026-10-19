/* the layout editor (knapsack 5, the owner's feature 4: "after packing / slicing and before exporting, I would like to
   be able to move parts within the box by x-, y-, z-arrows (also for the training box to optimize manually)").

   One component for the Result step (web/app.js) and the training box of the Learning view (web/training.js):
   - select a part: click it in the 3D view or in the list ([ / ] the previous / next part); the small-parts cage and
     its contents move as one part
   - move it: the X / Y / Z −/+ buttons of the pad or the keys ← → (X), ↑ ↓ (Y), PageUp / PageDown (Z); step 1 / 5 /
     10 mm or a custom one, Shift = 5x the step; R turns it 90° about Z (Shift+R the other way)
   - undo / redo (Ctrl+Z, Ctrl+Shift+Z or Ctrl+Y), reset to the packed layout
   The moves are a list from the packed layout. Every change is validated on the server with the checks of the final
   check (box clearances, gaps to the neighbours, nesting extraction - knapsack_edit): a part that breaks one is
   shown red with its reasons, and the host blocks export / save while any part is invalid. The view moves at once
   (a local prediction); the server's poses replace it when the validation answers (the newest request wins). */
import { THREE } from './viewer.js';
import { esc, fmt, store, wayText } from './util.js';

const STEPS = [1, 5, 10];
const SHIFT_X = 5;                                  // Shift: 5x the step
const KEY_AX = { ArrowLeft: [0, -1], ArrowRight: [0, 1], ArrowUp: [1, 1], ArrowDown: [1, -1], PageUp: [2, 1], PageDown: [2, -1] };
const AX = ['X', 'Y', 'Z'];
const RED = 0x9b1c10, OVER = 0xff1f1f, SEL = 0x3fb950;   // invalid: emissive + a red skin; selected: a green box
const HATCH = [16 * Math.min(window.devicePixelRatio || 1, 2), 6 * Math.min(window.devicePixelRatio || 1, 2)];   // stripe period, light part (device px)
const sanitize = (n) => THREE.PropertyBinding.sanitizeNodeName(String(n));
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const r4 = (x) => Math.round(x * 1e4) / 1e4;
const sgn = (x) => (x > 0 ? '+' : x < 0 ? '−' : '');

/* consecutive moves of one part merge into one; zero moves drop out (rotations stay as they are) */
export function compactMoves(moves) {
  const out = [];
  for (const m of moves) {
    const last = out[out.length - 1];
    if (m.op === 'move' && last && last.op === 'move' && last.part === m.part) {
      last.d = last.d.map((x, i) => r4(x + m.d[i]));
      if (last.d.every((x) => Math.abs(x) < 1e-9)) out.pop();
    } else if (m.op === 'move') {
      if (m.d.some((x) => Math.abs(x) >= 1e-9)) out.push({ op: 'move', part: m.part, d: m.d.map(r4) });
    } else out.push({ ...m });
  }
  return out;
}

export class LayoutEditor {
  /* o: { view, pad (element in the viewer), panel (element of the side panel), validate(moves) -> Promise<result>,
          onResult(result), onChange(), keys() -> whether the keyboard belongs to this editor now, kind (the view
          content kind of the edited layout: clicks on other content are ignored), blockText } */
  constructor(o) {
    this.o = o; this.view = o.view;
    this.active = false; this.moves = []; this.saved = []; this.undoS = []; this.redoS = [];
    this.sel = null; this.res = null; this.seq = 0; this.timer = null; this.waiting = false; this.err = '';
    this.step = store.get('edit-step', 5); this.custom = store.get('edit-custom', 2);
    this.objs = new Map();                          // member name (sanitised) -> its mesh in the view
    this.unitOf = new Map();                        // member name -> the unit (part or cage) it moves with
    this.helpers = new THREE.Group(); this.helpers.name = 'edit-helpers';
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
    this.active = true; this.saved = compactMoves(saved); this.moves = this.saved.map((m) => ({ ...m }));
    this.undoS = []; this.redoS = []; this.sel = null; this.res = null; this.err = '';
    this._opt = { onClick: this.view.opt.onClick, hoverHighlight: this.view.opt.hoverHighlight };
    this.view.opt.onClick = (hit) => this.pick(hit);
    // no hover tint on the edited layout (it would clear the red of an invalid part); other content keeps it
    const prev = this._opt.hoverHighlight;
    Object.defineProperty(this.view.opt, 'hoverHighlight', { configurable: true, enumerable: true,
      get: () => (this.onLayout() ? false : prev) });
    this.view.setHover(null);
    document.addEventListener('keydown', this._key, true);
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
    this.paint(true); this.helpers.removeFromParent();
    this.o.pad.classList.add('hidden'); this.o.panel.innerHTML = '';
    for (const k of ['invalid', 'moves', 'ms']) delete this.o.panel.dataset[k];
    this.view.invalidate();
  }
  /* after the view's content was (re)loaded: find the copies again and show the current draft on them */
  attach() {
    this.objs.clear();
    this.view.content.updateMatrixWorld(true);
    this.view.content.traverse((o) => { if (o.isMesh && o.userData.part && o.name) this.objs.set(o.name, o); });
    if (!this.helpers.parent) this.view.overlay.add(this.helpers);
    if (this.res) this.applyPoses(this.res);
    this.paint(); this.view.invalidate();
  }
  markSaved(moves) { this.saved = compactMoves(moves ?? this.moves); this.renderPanel(); this.o.onChange?.(); }
  objOf(name) { return this.objs.get(sanitize(name)); }
  members(unit) { return (this.res?.parts.find((p) => p.name === unit)?.members) || [unit]; }

  /* ---- the moves */
  push(m) {
    if (!this.active) return;
    this.undoS.push(this.moves.map((x) => ({ ...x }))); this.redoS = [];
    this.moves = compactMoves([...this.moves, m]);
    this.predict(m);
    this.request();
  }
  nudge(ax, s, big) {
    if (!this.sel) { this.flash('select a part first: click it in the view or in the list'); return; }
    const d = [0, 0, 0]; d[ax] = s * this.stepMM() * (big ? SHIFT_X : 1);
    this.push({ op: 'move', part: this.sel, d });
  }
  turn(s) {
    if (!this.sel) { this.flash('select a part first: click it in the view or in the list'); return; }
    this.push({ op: 'rotate', part: this.sel, deg: s > 0 ? 90 : 270 });
  }
  undo() { if (!this.undoS.length) return; this.redoS.push(this.moves); this.moves = this.undoS.pop(); this.request(); }
  redo() { if (!this.redoS.length) return; this.undoS.push(this.moves); this.moves = this.redoS.pop(); this.request(); }
  reset() {
    if (!this.moves.length) return;
    this.undoS.push(this.moves); this.redoS = []; this.moves = []; this.request();
  }
  discard() {
    if (!this.dirty) return;
    this.undoS.push(this.moves); this.redoS = []; this.moves = this.saved.map((m) => ({ ...m })); this.request();
  }
  stepMM() { return this.step === 'c' ? Math.max(0.01, +this.custom || 1) : +this.step; }

  /* the view follows at once: translate the copies, or turn them about the vertical axis through their box centre */
  predict(m) {
    const objs = this.members(m.part).map((n) => this.objOf(n)).filter(Boolean);
    if (!objs.length) return;
    let M;
    if (m.op === 'move') M = new THREE.Matrix4().makeTranslation(m.d[0], m.d[1], m.d[2]);
    else {
      const b = new THREE.Box3(); objs.forEach((o) => b.expandByObject(o, true));
      const c = b.getCenter(new THREE.Vector3());
      M = new THREE.Matrix4().makeTranslation(c.x, c.y, 0).multiply(new THREE.Matrix4().makeRotationZ(THREE.MathUtils.degToRad(m.deg)))
        .multiply(new THREE.Matrix4().makeTranslation(-c.x, -c.y, 0));
    }
    for (const o of objs) this.setWorld(o, M.clone().multiply(o.matrixWorld));
    this.paint(); this.view.invalidate();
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
        const res = await this.o.validate(this.payload());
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
    if (this.sel && !res.parts.some((p) => p.name === this.sel)) this.sel = null;
    this.applyPoses(res);
    this.paint(); this.renderPad(); this.renderPanel();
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
      const on = bad.has(name);
      o.material?.emissive?.setHex(on ? RED : 0x000000);
      let ov = o.userData.editSkin;
      if (on && !ov) {
        ov = new THREE.Mesh(o.geometry, this.ovMat);
        Object.assign(ov.userData, { noAO: true, editSkin: true }); ov.raycast = () => {}; ov.renderOrder = 2;
        o.add(ov); o.userData.editSkin = ov;
      } else if (!on && ov) { o.remove(ov); delete o.userData.editSkin; }
      red += on ? 1 : 0;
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
    let o = hit?.object;
    while (o && !this.unitOf.has(o.name) && o.parent) o = o.parent;
    this.select(o ? this.unitOf.get(o.name) : null);
  }
  select(unit) {
    this.sel = unit || null;
    this.paint(); this.renderPad(); this.renderPanel();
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
    const k = e.key, mod = e.ctrlKey || e.metaKey;
    let done = true;
    if (mod && (k === 'z' || k === 'Z')) { if (e.shiftKey) this.redo(); else this.undo(); }
    else if (mod && (k === 'y' || k === 'Y')) this.redo();
    else if (mod || e.altKey) done = false;
    else if (KEY_AX[k]) { if (this.sel) this.nudge(KEY_AX[k][0], KEY_AX[k][1], e.shiftKey); else done = false; }
    else if (k === 'r' || k === 'R') { if (this.sel) this.turn(e.shiftKey ? -1 : 1); else done = false; }
    else if (k === ']') this.cycle(1);
    else if (k === '[') this.cycle(-1);
    else if (k === 'Escape' && this.sel) this.select(null);
    else done = false;
    if (done) { e.preventDefault(); e.stopImmediatePropagation(); }
  }

  /* ---- pad (in the viewer): selected part, X / Y / Z −/+, step, turn, undo / redo / reset */
  onPad(e) {
    const b = e.target.closest('button'); if (!b || b.disabled) return;
    if (b.dataset.ax) this.nudge(+b.dataset.ax, +b.dataset.s, e.shiftKey);
    else if (b.dataset.step) { this.step = b.dataset.step === 'c' ? 'c' : +b.dataset.step; store.set('edit-step', this.step); this.renderPad(); }
    else if (b.dataset.act === 'rot') this.turn(e.shiftKey ? -1 : 1);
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
    const p = this.sel ? this.res?.parts.find((x) => x.name === this.sel) : null, dis = this.sel ? '' : 'disabled';
    const st = this.step, cur = this.stepMM();
    this.o.pad.innerHTML = `
      <div class="ep-row">
        <span class="ep-sel ${p && !p.ok ? 'bad' : ''}" title="${esc(this.sel || '')}">${this.sel ? `<b>${esc(this.sel)}</b>` : '<span class="muted">click a part to select it</span>'}</span>
        ${AX.map((a, i) => `<span class="ep-ax" role="group" aria-label="move along ${a}"><b>${a}</b><button ${dis} data-ax="${i}" data-s="-1" title="${a} − ${fmt(cur, 2)} mm (Shift: ×${SHIFT_X})" aria-label="${a} minus">−</button><button ${dis} data-ax="${i}" data-s="1" title="${a} + ${fmt(cur, 2)} mm (Shift: ×${SHIFT_X})" aria-label="${a} plus">+</button></span>`).join('')}
        <button class="ep-btn" ${dis} data-act="rot" title="turn 90° about Z (R; Shift+R the other way)">⟳ 90°</button>
      </div>
      <div class="ep-row">
        <span class="muted">step</span>
        <span class="seg-mini ep-step">${STEPS.map((s) => `<button data-step="${s}" class="${st === s ? 'on' : ''}">${s} mm</button>`).join('')}<button data-step="c" class="${st === 'c' ? 'on' : ''}">custom</button></span>
        <input class="ep-custom" type="number" min="0.01" max="500" step="0.1" value="${esc(this.custom)}" aria-label="custom step in mm" ${st === 'c' ? '' : 'tabindex="-1"'}><span class="muted">mm</span>
        <span class="grow"></span>
        <button class="ep-btn" data-act="undo" ${this.undoS.length ? '' : 'disabled'} title="undo (Ctrl+Z)">↶ undo</button>
        <button class="ep-btn" data-act="redo" ${this.redoS.length ? '' : 'disabled'} title="redo (Ctrl+Shift+Z)">↷ redo</button>
        <button class="ep-btn" data-act="reset" ${this.moves.length ? '' : 'disabled'} title="back to the packed layout">reset</button>
        <span class="ep-busy ${this.waiting ? '' : 'hidden'}" aria-live="polite">checking …</span>
      </div>
      <div class="ep-keys muted">← → X · ↑ ↓ Y · PgUp / PgDn Z · Shift ×${SHIFT_X} · R turn · Ctrl+Z undo · [ ] previous / next part · Esc deselect</div>`;
  }

  /* ---- panel (side): status, the selected part, the parts with their state */
  onPanel(e) {
    const r = e.target.closest('.ed-row'); if (r) this.select(r.dataset.u);
  }
  flash(msg) { this.err = msg; this.renderPanel(); setTimeout(() => { if (this.err === msg) { this.err = ''; this.renderPanel(); } }, 2500); }
  renderPanel() {
    if (!this.active) return;
    const res = this.res;
    if (!res) { this.o.panel.innerHTML = `<p class="muted">${this.err ? `<span class="bad">⚠ ${esc(this.err)}</span>` : 'checking the layout …'}</p>`; return; }
    const bad = res.parts.filter((p) => !p.ok), moved = res.parts.filter((p) => p.moved);
    const nest = res.checks?.nesting ? ', detangling' : '';
    const status = bad.length
      ? `<div class="ed-status bad" role="status">⚠ ${bad.length} part${bad.length > 1 ? 's' : ''} invalid – ${esc(this.o.blockText || 'export blocked')} until ${bad.length > 1 ? 'they pass' : 'it passes'} the final check</div>`
      : `<div class="ed-status ok" role="status">✓ every part passes the final check (box, gaps${nest})${moved.length ? ` · ${moved.length} moved` : ''}</div>`;
    const sp = this.sel ? res.parts.find((p) => p.name === this.sel) : null;
    const pos = (p) => `x ${fmt(p.lo[0], 1)} · y ${fmt(p.lo[1], 1)} · z ${fmt(p.lo[2], 1)}`;
    const shift = (p) => [...p.shift_mm.map((v, i) => (Math.abs(v) > 1e-9 ? `${AX[i]} ${sgn(v)}${fmt(Math.abs(v), Math.abs(v) % 1 ? 1 : 0)}` : '')).filter(Boolean),
      p.turn_deg ? `⟳ ${p.turn_deg}°` : ''].filter(Boolean).join(' · ');
    const selHtml = sp ? `<div class="ed-sel${sp.ok ? '' : ' bad'}"><b>${esc(sp.name)}</b>${sp.cage ? ` <span class="muted">(cage with ${sp.members.length - 1} small parts)</span>` : ''}
        <div class="muted small">lowest corner ${pos(sp)} mm${sp.moved ? ` · moved ${shift(sp)}` : ''}${sp.min_gap_mm != null ? ` · nearest part ${fmt(sp.min_gap_mm, 1)} mm${sp.nearest ? ` (${esc(sp.nearest)})` : ''}` : ''}</div>
        ${sp.reasons.length ? `<ul class="ed-why">${sp.reasons.map((r) => `<li>${esc(r)}</li>`).join('')}</ul>` : ''}
        ${sp.nested_in ? `<div class="small ed-nest">lies in <b>${esc(sp.nested_in.host)}</b>${sp.nested_in.direction ? ` · comes out towards <b>${esc(wayText(sp.nested_in.direction))}</b>` : ''} <span class="muted">(P-NEST)</span></div>` : ''}
        ${sp.holds?.length ? `<div class="small ed-nest">holds ${sp.holds.map(esc).join(', ')} in its cavity <span class="muted">(P-NEST)</span></div>` : ''}
        ${sp.notes.length ? `<ul class="ed-note">${sp.notes.map((r) => `<li>${esc(r)}</li>`).join('')}</ul>` : ''}</div>`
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
    Object.assign(this.o.panel.dataset, { invalid: res.invalid.join(','), moves: String(res.n_moves), ms: String(res.timing?.total_ms ?? '') });
    this.o.panel.innerHTML = `${status}${this.err ? `<p class="bad small">⚠ ${esc(this.err)}</p>` : ''}${selHtml}
      <ul class="ed-list" aria-label="parts">${rows}</ul>${note}
      <p class="muted small">${res.n_moves} move${res.n_moves === 1 ? '' : 's'} from the packed layout · checked in ${fmt(res.timing?.total_ms, 0)} ms</p>`;
  }
}
