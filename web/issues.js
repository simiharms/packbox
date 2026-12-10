/* the issue map: areas of a part that may print badly, one colour per problem (knapsack_rules.ISSUES, issue_map).
   The server sends a bit mask per mesh face (base64 of uint16, bit i = ISSUES[i]) in the face order of mesh.glb;
   prepGeometry keeps the triangle order, so triangle k of a prepared geometry is face k of the mask. Colours come from
   ISSUES (light / dark theme); a face with several problems takes the first shown one of ISSUE_PRECEDENCE. Identity never by colour alone: the legend names every colour, the hover tip lists the problems. */
import { THREE } from './viewer.js';
import { esc, fmt } from './util.js';

let ISSUES = [], ORDER = [];
const NEUTRAL = { light: '#cccbc7', dark: '#8d929b' };     // faces without a (shown) problem

export function initIssues(rulebook) {
  ISSUES = rulebook.issues || [];
  ORDER = (rulebook.issue_precedence || []).map((k) => ISSUES.findIndex((d) => d.key === k)).filter((i) => i >= 0);
}
/* the dark colour set belongs to the navy theme (the default since v5; data-theme="light" is the light one) */
export const isDark = () => document.documentElement.dataset.theme !== 'light';
export const issueColor = (d, dark = isDark()) => (dark ? d.dark : d.color);
export const neutralColor = () => NEUTRAL[isDark() ? 'dark' : 'light'];

/* 4x4 matrix of a 3x3 rotation (rows) */
export const rotation4 = (R) => new THREE.Matrix4().set(...R[0], 0, ...R[1], 0, ...R[2], 0, 0, 0, 0, 1);

export function decodeMask(b64) {
  const bin = atob(b64), out = new Uint16Array(bin.length >> 1);
  for (let i = 0; i < out.length; i++) out[i] = bin.charCodeAt(2 * i) | (bin.charCodeAt(2 * i + 1) << 8);   // little endian
  return out;
}

/* the ISSUES rows of a face's bits */
export const faceIssues = (bits) => ISSUES.filter((_, i) => (bits >> i) & 1);

/* per-vertex colours (3 vertices per triangle) of a mask; hidden = keys that are not shown */
export function paint(attr, mask, hidden) {
  const dark = isDark(), rgb = ISSUES.map((d) => new THREE.Color(issueColor(d, dark)));
  const base = new THREE.Color(NEUTRAL[dark ? 'dark' : 'light']);
  const order = ORDER.filter((i) => !hidden.has(ISSUES[i].key));
  const a = attr.array, n = Math.min(mask.length, a.length / 9);
  for (let f = 0; f < n; f++) {
    const m = mask[f];
    let c = base;
    if (m) for (const i of order) if ((m >> i) & 1) { c = rgb[i]; break; }
    for (let k = 9 * f; k < 9 * f + 9; k += 3) { a[k] = c.r; a[k + 1] = c.g; a[k + 2] = c.b; }
  }
  attr.needsUpdate = true;
}

/* a prepared geometry (prepGeometry) with issue colours of its own; positions, normals and edges stay shared */
export function issueGeometry(prep, mask, hidden) {
  const src = prep.g, g = new THREE.BufferGeometry();
  g.setAttribute('position', src.attributes.position);
  g.setAttribute('normal', src.attributes.normal);
  g.setAttribute('color', new THREE.BufferAttribute(new Float32Array(src.attributes.position.count * 3), 3));
  if (!src.boundingSphere) src.computeBoundingSphere();
  if (!src.boundingBox) src.computeBoundingBox();
  g.boundingSphere = src.boundingSphere; g.boundingBox = src.boundingBox;
  g.userData.mask = mask;
  paint(g.attributes.color, mask, hidden);
  return { g, e: prep.e, plainCap: true };
}

/* ---- rule highlights of the rule-book panel (spec 3.4): a rule's faces in the accent colour, the others neutral */
/* the faces of a highlight: base64 of the bits packed per face, little bit order (face i = bit i % 8 of byte i >> 3),
   n = faces -> Uint8Array of 0 / 1 per face */
export function decodeBits(b64, n) {
  const bin = atob(b64 || ''), out = new Uint8Array(n);
  for (let i = 0; i < n; i++) { const b = i >> 3; out[i] = b < bin.length ? (bin.charCodeAt(b) >> (i & 7)) & 1 : 0; }
  return out;
}
/* the neutral of a highlight: the faces a rule does not concern (the x-ray colour mixed into the neutral grey) */
export function dimColor(xray) {
  return new THREE.Color(neutralColor()).lerp(new THREE.Color(xray), 0.35);
}
/* per-vertex colours of per-face flags: a flagged face in color, every other face in base (THREE.Color or css) */
export function paintBits(attr, bits, color, base) {
  const on = new THREE.Color(color), off = new THREE.Color(base);
  const a = attr.array, n = Math.min(bits.length, a.length / 9);
  for (let f = 0; f < a.length / 9; f++) {
    const c = f < n && bits[f] ? on : off;
    for (let k = 9 * f; k < 9 * f + 9; k += 3) { a[k] = c.r; a[k + 1] = c.g; a[k + 2] = c.b; }
  }
  attr.needsUpdate = true;
}
/* a prepared geometry with a colour buffer of its own (positions, normals and edges shared), for paint / paintBits */
export function colorGeometry(prep) {
  const src = prep.g, g = new THREE.BufferGeometry();
  g.setAttribute('position', src.attributes.position);
  g.setAttribute('normal', src.attributes.normal);
  g.setAttribute('color', new THREE.BufferAttribute(new Float32Array(src.attributes.position.count * 3), 3));
  if (!src.boundingSphere) src.computeBoundingSphere();
  if (!src.boundingBox) src.computeBoundingBox();
  g.boundingSphere = src.boundingSphere; g.boundingBox = src.boundingBox;
  return { g, e: prep.e, plainCap: true };
}
/* only the problem key of a mask shown (a 'mask' highlight): its faces in their issue colour, every other face neutral */
export const onlyKey = (key) => new Set(ISSUES.map((d) => d.key).filter((k) => k !== key));
export const issueOf = (key) => ISSUES.find((d) => d.key === key) || null;

/* hover text of one face: every problem with what it means, the fix and the rule id */
export function faceTip(bits) {
  const rows = faceIssues(bits);
  if (!rows.length) return '<div class="iss"><span class="k">no printing problem on this face</span></div>';
  return rows.map((d) => `<div class="iss"><i class="isw" style="background:${issueColor(d)}"></i><b>${esc(d.label)}</b> <span class="k">${esc(d.rule)}</span>
    <div>${esc(d.what)}</div><div><span class="k">fix:</span> ${esc(d.fix)}</div></div>`).join('');
}

/* the legend: colour, label and area share per problem; click toggles a problem, double-click isolates it. Problems of
   the whole part (no face to colour: warpage, long & thin, dense, cross-section jumps, height ...) are listed next to
   it. onChange(hidden) recolours the parts. */
export class IssueLegend {
  constructor(host, onChange) {
    this.host = host; this.onChange = onChange; this.hidden = new Set();
    this.shares = {}; this.part = []; this.opt = {};
  }
  /* shares: {key: area share}; part: [{title, rule, contribution, what, who?}] */
  render(shares = this.shares, part = this.part, opt = this.opt) {
    this.shares = shares; this.part = part; this.opt = opt;
    const present = ISSUES.filter((d) => (shares[d.key] || 0) > 0);
    const absent = ISSUES.filter((d) => !((shares[d.key] || 0) > 0));
    const row = (d) => {
      const s = shares[d.key] || 0, off = this.hidden.has(d.key);
      return `<button class="irow ${off ? 'off' : ''} ${s > 0 ? '' : 'none'}" data-k="${d.key}" aria-pressed="${!off}"
        title="${esc(d.label)} (${esc(d.rule)}): ${esc(d.what)} · fix: ${esc(d.fix)}\nclick: show / hide · double-click: only this one">
        <i class="isw" style="background:${issueColor(d)}"></i><span class="il">${esc(d.label)}</span>
        <span class="ir">${esc(d.rule)}</span><span class="is">${s > 0 ? `${s >= 0.001 ? fmt(100 * s, 1) : '<0.1'} %` : '–'}</span></button>`;
    };
    const pp = part.length ? `<div class="ipart"><div class="ih">Whole part</div>${part.map((p) => `<div class="iprow" title="${esc(p.what || '')}">
        <div>${esc(p.title)}</div><div class="ipm"><span class="ir">${esc(p.rule || p.term)}</span><span class="muted">${esc(p.who || '')}</span>
        <span class="is" title="contribution to the penalty">${fmt(p.contribution, 2)}</span></div></div>`).join('')}</div>` : '';
    this.host.innerHTML = `<div class="ih"><button class="ifold icon" title="fold / unfold the legend" aria-label="fold the legend">▾</button>
      <b>${esc(opt.title || 'Printing issues')}</b>${opt.sub ? ` <span class="muted">${esc(opt.sub)}</span>` : ''}</div><div class="ibody">
      ${present.map(row).join('') || '<p class="muted small">no face-level problem in this orientation</p>'}
      <div class="irow neutral"><i class="isw" style="background:${neutralColor()}"></i><span class="il">no problem</span></div>
      ${absent.length ? `<details class="iabsent"><summary>${absent.length} other checks: none</summary>${absent.map(row).join('')}</details>` : ''}
      ${pp}<div class="ihint muted">click: show / hide · double-click: only this one · hover a face for details</div></div>`;
    this.host.querySelector('.ifold').onclick = () => this.host.classList.toggle('folded');
    this.host.querySelectorAll('.irow[data-k]').forEach((b) => {
      b.onclick = () => this.toggle(b.dataset.k);
      b.ondblclick = (e) => { e.preventDefault(); this.isolate(b.dataset.k); };
    });
    this.host.classList.remove('hidden'); this.host.parentElement?.classList.add('has-legend'); this.opt.place?.();
  }
  toggle(k) {
    if (this.hidden.has(k)) this.hidden.delete(k); else this.hidden.add(k);
    this.changed();
  }
  /* only k shown; a second double-click on it shows all again (its two clicks have toggled k twice before) */
  isolate(k) {
    const only = ISSUES.every((d) => this.hidden.has(d.key) === (d.key !== k));
    this.hidden = only ? new Set() : new Set(ISSUES.map((d) => d.key).filter((x) => x !== k));
    this.changed();
  }
  /* classes only: the buttons stay in place, so a double-click reaches the button its two clicks toggled */
  changed() {
    this.host.querySelectorAll('.irow[data-k]').forEach((b) => {
      const off = this.hidden.has(b.dataset.k);
      b.classList.toggle('off', off); b.setAttribute('aria-pressed', String(!off));
    });
    this.onChange?.(this.hidden);
  }
  hide() { this.host.classList.add('hidden'); this.host.parentElement?.classList.remove('has-legend'); }
}
