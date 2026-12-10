/* consumer colours in the 3D view (knapsack 7, spec 3.8). A consumer is a name plus an order number read from the file
   names (knapsack_names); the server gives every consumer its code letter, colour and texture tier
   (knapsack_consumers.consumer_table: GET /api/consumers in the Parts step, summary.consumers in the Result) - the
   browser never computes them. Colour never carries the identity alone (the palette fails the all-pairs colour-blind
   check): the code letter stands next to every swatch, and consumers 9-24 get 45 / 135 degree stripes on top of the
   hue (texture tiers 1 and 2).
   - consumerColor(row): the consumer's colour in the theme's step (the light palette steps of the rows through
     partColor; Unassigned: its own neutral grey per theme).
   - ConsumerPainter: swaps the materials of the parts in a viewer for consumer materials (one per consumer, stripes
     in screen space for tiers 1 and 2), keeps the originals to switch back, lets the section caps follow, and dims
     all but one consumer (legend hover / pin).
   - ConsumerLegend: the legend overlay of the result view: swatch with texture, code, name, copies; hover dims the
     others to 15 %, a click pins that, a second click releases it.
   - swatchHtml / chipHtml: the swatch and the consumer chip of the cards, legends and lists. */
import { partColor } from './viewer.js';
import { esc } from './util.js';

const isDark = () => document.documentElement.dataset.theme !== 'light';
export const UNASSIGNED_CODE = '–';
export const isUnassigned = (row) => !row || row.key === null || row.key === undefined;
/* the consumer's colour as the current theme shows it (css hex) */
export function consumerColor(row) {
  if (!row) return isDark() ? '#aeb4bf' : '#9b9b9b';
  if (isUnassigned(row)) return isDark() ? (row.color_dark || '#aeb4bf') : (row.color || '#9b9b9b');
  return partColor(row.color);
}
/* the CSS background of a swatch: the colour, with the stripes of texture tier 1 (45 deg) or 2 (135 deg) */
export function swatchCss(row) {
  const c = consumerColor(row), t = +row?.texture || 0;
  if (!t || isUnassigned(row)) return c;
  const ang = t === 1 ? 45 : 135;
  return `repeating-linear-gradient(${ang}deg, rgba(0,0,0,.38) 0 2px, transparent 2px 5px), ${c}`;
}
export const swatchHtml = (row, cls = '') => `<i class="cswatch ${cls}" style="background:${swatchCss(row)}" aria-hidden="true"></i>`;
/* the chip of a consumer: [A ▨] Anna Muster; Unassigned: [–] Unassigned */
export function chipHtml(row, { title = '', extra = '' } = {}) {
  const name = isUnassigned(row) ? 'Unassigned' : row.display;
  return `<span class="cchip${isUnassigned(row) ? ' none' : ''}" title="${esc(title || (isUnassigned(row) ? 'no consumer in the file name: the shared report' : `consumer ${row.code}: ${row.display}`))}">`
    + `<b class="ccode">${esc(row?.code || UNASSIGNED_CODE)}</b>${swatchHtml(row)}<span class="cname">${esc(name)}</span>${extra}</span>`;
}

/* ================================================================== the painter */
export class ConsumerPainter {
  /* view: a Viewer */
  constructor(view) { this.view = view; this.mats = new Map(); this.on = false; this.focus = null; }
  /* the material of a consumer row (one per row and theme; the viewer's part material, so the section and x-ray looks
     apply, with screen-space stripes for texture tiers 1 and 2) */
  material(row) {
    const k = `${row?.key ?? '–'}|${row?.color}|${row?.texture}|${isDark() ? 'd' : 'l'}`;   // a key can change code and colour
    let m = this.mats.get(k);
    if (m) return m;
    const hex = consumerColor(row), tier = isUnassigned(row) ? 0 : +row?.texture || 0;
    m = this.view.partMaterial(hex, false);
    if (tier) {
      const base = m.onBeforeCompile, dpr = { value: this.view.renderer.getPixelRatio() };
      m.onBeforeCompile = (sh, r) => {
        base(sh, r);
        sh.uniforms.stripeDpr = dpr;
        sh.fragmentShader = 'uniform float stripeDpr;\n' + sh.fragmentShader.replace('#include <color_fragment>',
          `#include <color_fragment>\n\tfloat stripeS = mod(gl_FragCoord.x ${tier === 1 ? '+' : '-'} gl_FragCoord.y, 9.0 * stripeDpr);\n`
          + '\tif (stripeS < 3.0 * stripeDpr) diffuseColor.rgb *= 0.62;');
      };
      m.customProgramCacheKey = () => `knapsack-pale-stripe-${tier}`;
    }
    m.userData.consumerHex = hex;
    this.mats.set(k, m);
    return m;
  }
  /* the meshes of the view's content with their consumer row: rowOf(mesh) -> row (or null: Unassigned; false: the mesh
     keeps its own look, e.g. the small-parts cage) */
  apply(rowOf) {
    this.restore(false);
    this.on = true;
    this.view.content.traverse((o) => {
      if (!o.isMesh || !o.userData.part) return;
      const row = rowOf(o);
      if (row === false) return;
      o.userData.consumer = row || null;
      o.userData.origMat = o.material; o.userData.origSrc = o.userData.srcColor;
      o.material = this.material(row);
      o.userData.srcColor = o.material.userData.consumerHex;          // the section caps follow the consumer colour
      if (this.view.clipOn) o.material.clippingPlanes = [this.view.plane];
      this.view._lookOf(o);
    });
    this.setFocus(this.focus);
    this.view.secSig = null; this.view.applySection();
  }
  /* the parts' own materials back */
  restore(redraw = true) {
    this.on = false;
    this.view.content.traverse((o) => {
      if (!o.isMesh || !o.userData.origMat) return;
      o.material = o.userData.origMat; o.userData.srcColor = o.userData.origSrc;
      delete o.userData.origMat; delete o.userData.origSrc;
      if (this.view.clipOn) o.material.clippingPlanes = [this.view.plane];
      this.view._lookOf(o);
    });
    if (redraw) { this.view.secSig = null; this.view.applySection(); }
  }
  /* a new theme: new colours (the materials are made again on the next apply) */
  forget() { this.mats.forEach((m) => m.dispose()); this.mats.clear(); }
  /* only the consumer with this key as it is, the others at 15 % (null: all as they are) */
  setFocus(key) {
    this.focus = key === undefined ? null : key;
    if (!this.on) return;
    this.view.content.traverse((o) => {
      if (!o.isMesh || !o.userData.origMat) return;
      this.view._lookOf(o);
      const row = o.userData.consumer, k = row ? row.key ?? '–' : '–';
      if (this.focus !== null && k !== this.focus) {
        o.material.transparent = true; o.material.opacity = 0.15; o.material.depthWrite = false; o.material.needsUpdate = true;
      }
    });
    this.view.invalidate();
  }
}

/* ================================================================== the legend */
export class ConsumerLegend {
  /* host: the overlay element; onFocus(key | null): the consumer to keep as it is (hover or pin), null = all */
  constructor(host, onFocus) { this.host = host; this.onFocus = onFocus; this.pinned = null; this.rows = []; }
  render(rows, { note = '', title = 'Consumers' } = {}) {
    this.rows = rows || [];
    if (!this.rows.length) { this.hide(); return; }
    const key = (r) => (isUnassigned(r) ? '–' : r.key);
    const copies = (r) => (r.copies_placed !== undefined ? `${r.copies_placed}${r.copies_requested !== undefined && r.copies_requested !== r.copies_placed ? ` / ${r.copies_requested}` : ''}` : '');
    this.host.innerHTML = `<div class="clh"><b>${esc(title)}</b><span class="muted">code · name · copies</span></div>`
      + `<div class="clrows">${this.rows.map((r) => `<button type="button" class="clrow${this.pinned === key(r) ? ' on' : ''}" data-k="${esc(key(r))}"
        aria-pressed="${this.pinned === key(r)}" title="${esc(isUnassigned(r) ? (r.legend || 'Unassigned (no consumer in the file name)') : r.display)}: hover to show only these parts, click to keep it">
        <b class="ccode">${esc(r.code)}</b>${swatchHtml(r)}<span class="cname">${esc(isUnassigned(r) ? (r.legend || 'Unassigned (no consumer in the file name)') : r.display)}</span>
        <span class="ccopies">${copies(r)}</span></button>`).join('')}</div>${note ? `<p class="clnote">${esc(note)}</p>` : ''}`;
    this.host.querySelectorAll('.clrow').forEach((b) => {
      b.onmouseenter = () => { if (this.pinned === null) this.onFocus?.(b.dataset.k); };
      b.onmouseleave = () => { if (this.pinned === null) this.onFocus?.(null); };
      b.onfocus = b.onmouseenter; b.onblur = b.onmouseleave;
      b.onclick = () => {
        this.pinned = this.pinned === b.dataset.k ? null : b.dataset.k;
        this.host.querySelectorAll('.clrow').forEach((x) => { x.classList.toggle('on', x.dataset.k === this.pinned); x.setAttribute('aria-pressed', String(x.dataset.k === this.pinned)); });
        this.onFocus?.(this.pinned ?? b.dataset.k);
      };
    });
    this.host.classList.remove('hidden');
  }
  hide() { this.host.classList.add('hidden'); this.host.innerHTML = ''; if (this.pinned !== null) { this.pinned = null; this.onFocus?.(null); } }
  get shown() { return !this.host.classList.contains('hidden'); }
}

/* the consumer of every copy of a result: summary.parts rows map the copy name (the node name of the result view,
   <template>_<n>) to the consumer key; never a match of the copy name against template names (an unassigned
   'pa12.stl' would catch the copies of 'pa12_hp-...', and pack renames duplicate templates <name>_2) */
export function copyConsumerMap(summary) {
  return Object.fromEntries((summary?.parts || []).map((r) => [r.part, r.consumer ?? null]));
}
export const rowByKey = (rows) => new Map((rows || []).map((r) => [isUnassigned(r) ? null : r.key, r]));
/* default colour mode: Consumers when at least one named consumer exists */
export const hasNamed = (rows) => (rows || []).some((r) => !isUnassigned(r));
