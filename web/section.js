/* the section of the 3D viewer (v5, owner 2026-10-19: "larger edges in the cross section ... a bright version of
   the cross section color of the specific part and a pale color equivalent for the lower body with edge lines").
   With the section on, every part below the cut is drawn pale and see-through with its feature edges, and its cut
   face (cap) is a real polygon in the cutting plane: opaque, in a bright, saturated version of the part colour, with a
   thick contour line (screen-space wide lines, three r160 LineSegments2). This module slices a mesh at a height
   (triangle / plane intersection, segments chained into loops, holes found by nesting depth, ear-cut fill) and holds
   the colour rules of the section look for both themes. */
import * as THREE from 'three';

/* ------------------------------------------------------------------ colour (OKLab / OKLCH, sRGB) */
const s2l = (c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const l2s = (c) => (c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055);
const hexRGB = (h) => { h = h.replace('#', ''); return [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16) / 255); };
const rgbHex = (rgb) => '#' + rgb.map((c) => Math.round(Math.max(0, Math.min(1, c)) * 255).toString(16).padStart(2, '0')).join('');

function oklab(rgbLin) {
  const [r, g, b] = rgbLin;
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  return [0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s, 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s];
}
function linFromLab(L, a, b) {
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3, m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s];
}
export function hexLCH(hex) {
  const [L, a, b] = oklab(hexRGB(hex).map(s2l));
  return [L, Math.hypot(a, b), ((Math.atan2(b, a) * 180) / Math.PI + 360) % 360];
}
/* OKLCH -> hex; the chroma is reduced until the colour lies in sRGB */
export function lchHex(L, C, H) {
  const h = (H * Math.PI) / 180;
  for (let k = 0; k <= 60; k++) {
    const c = C * (1 - k / 60), lin = linFromLab(L, c * Math.cos(h), c * Math.sin(h));
    if (lin.every((x) => x >= -1e-4 && x <= 1 + 1e-4)) return rgbHex(lin.map((x) => l2s(Math.max(0, Math.min(1, x)))));
  }
  return rgbHex(linFromLab(L, 0, 0).map((x) => l2s(Math.max(0, Math.min(1, x)))));
}
export const relLum = (hex) => { const [r, g, b] = hexRGB(hex).map(s2l); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
export const contrast = (a, b) => { const x = relLum(a), y = relLum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); };

/* the section look per theme (contrast against the viewer background --viewer, light #f7f7f7 / navy #0e1f39):
   cap   - opaque, unlit, the part's hue at its full chroma (at least capC), lightness set so that its relative
           luminance is capLum: light 0.20 -> cap 3.9:1 on the viewer and 4.0:1 under the dark contour; navy 0.295 ->
           5.4:1 on the viewer and 3.0:1 under the white contour (docs/notes_ui.md, v5)
   line  - the thick contour along the cut (linewidth px), one ink per theme: near-black on light, white on navy
   pale  - the body below the cut: the part colour mixed towards white (linear) by pale, alpha = its opacity
   edge  - its feature edges: the part's hue at lightness edgeL (light: darker, navy: lighter), opacity edgeA */
export const LOOK = {
  light: { capLum: 0.20, capC: 0.15, line: '#141c2b', linewidth: 3.2, pale: 0.62, alpha: 0.42, xalpha: 0.18, edgeL: 0.48, edgeC: 0.11, edgeA: 0.85 },
  dark: { capLum: 0.295, capC: 0.15, line: '#ffffff', linewidth: 3.2, pale: 0.5, alpha: 0.2, xalpha: 0.09, edgeL: 0.84, edgeC: 0.07, edgeA: 0.7 },
};
const CACHE = new Map();
/* {cap, line, edge, pale} hex colours of a part colour (sRGB hex as the theme shows it) in a theme; a neutral (grey)
   part keeps its grey for the cap (the issue map: a cap must not look like a problem) */
export function sectionColors(base, mode) {
  const k = `${mode}|${base}`;
  if (CACHE.has(k)) return CACHE.get(k);
  const T = LOOK[mode] || LOOK.dark, [L0, C0, H] = hexLCH(base);
  let cap = base;
  if (C0 >= 0.03) {
    const C = Math.max(C0, T.capC) * 1.25;
    let lo = 0.3, hi = 0.92;
    for (let i = 0; i < 32; i++) { const m = (lo + hi) / 2; if (relLum(lchHex(m, C, H)) < T.capLum) lo = m; else hi = m; }
    cap = lchHex((lo + hi) / 2, C, H);
  }
  const p = hexRGB(base).map(s2l).map((x) => l2s(x + (1 - x) * T.pale));
  const out = { cap, line: T.line, pale: rgbHex(p), edge: lchHex(T.edgeL, Math.min(C0, T.edgeC), H), L0 };
  CACHE.set(k, out);
  return out;
}

/* ------------------------------------------------------------------ slicing */
const KQ = 2000;                                   // endpoint keys: 0.5 µm grid (exact for shared mesh edges)
const key = (x, y) => Math.round(x * KQ) * 1e7 + Math.round(y * KQ);

/* segments of the cut of a mesh (world coordinates) with the plane z = h: Float64Array [x0, y0, x1, y1, ...]. A
   vertex on the plane counts as below, so a shared edge gives the same point in both of its triangles. */
export function sliceSegments(mesh, h) {
  const g = mesh.geometry, pa = g.attributes.position, idx = g.index, e = mesh.matrixWorld.elements;
  const arr = pa.isInterleavedBufferAttribute ? null : pa.array, n = idx ? idx.count : pa.count;
  let out = new Float64Array(4096), ns = 0;
  const X = [0, 0, 0], Y = [0, 0, 0], Z = [0, 0, 0], lx = [0, 0, 0], ly = [0, 0, 0], lz = [0, 0, 0];
  const e0 = e[0], e1 = e[1], e2 = e[2], e4 = e[4], e5 = e[5], e6 = e[6], e8 = e[8], e9 = e[9], e10 = e[10];
  const e12 = e[12], e13 = e[13], e14 = e[14] - h;
  for (let t = 0; t + 2 < n; t += 3) {
    let up = 0;
    for (let k = 0; k < 3; k++) {
      const v = idx ? idx.getX(t + k) : t + k;
      let x, y, z;
      if (arr) { x = arr[3 * v]; y = arr[3 * v + 1]; z = arr[3 * v + 2]; } else { x = pa.getX(v); y = pa.getY(v); z = pa.getZ(v); }
      lx[k] = x; ly[k] = y; lz[k] = z;
      const zw = e2 * x + e6 * y + e10 * z + e14;
      Z[k] = zw; if (zw > 0) up++;
    }
    if (up === 0 || up === 3) continue;
    for (let k = 0; k < 3; k++) { X[k] = e0 * lx[k] + e4 * ly[k] + e8 * lz[k] + e12; Y[k] = e1 * lx[k] + e5 * ly[k] + e9 * lz[k] + e13; }
    // the lone vertex (alone on its side) and the two edges from it
    const lone = up === 1 ? (Z[0] > 0 ? 0 : Z[1] > 0 ? 1 : 2) : (Z[0] <= 0 ? 0 : Z[1] <= 0 ? 1 : 2);
    const a = (lone + 1) % 3, b = (lone + 2) % 3;
    if (ns + 4 > out.length) { const o2 = new Float64Array(out.length * 2); o2.set(out); out = o2; }
    for (const o of [a, b]) {
      const u = Z[lone] <= 0 ? lone : o, w = u === lone ? o : lone;       // u below, w above: the same order in both triangles
      const s = Z[u] / (Z[u] - Z[w]);
      out[ns++] = X[u] + s * (X[w] - X[u]); out[ns++] = Y[u] + s * (Y[w] - Y[u]);
    }
    if (out[ns - 4] === out[ns - 2] && out[ns - 3] === out[ns - 1]) ns -= 4;   // degenerate (a vertex on the plane)
  }
  return out.subarray(0, ns);
}

/* closed loops (and open chains) of a segment soup */
function chain(seg) {
  const n = seg.length / 4, adj = new Map(), used = new Uint8Array(n);
  const add = (k, i) => { const l = adj.get(k); if (l) l.push(i); else adj.set(k, [i]); };
  for (let i = 0; i < n; i++) { add(key(seg[4 * i], seg[4 * i + 1]), i); add(key(seg[4 * i + 2], seg[4 * i + 3]), i); }
  const loops = [];
  for (let s = 0; s < n; s++) {
    if (used[s]) continue;
    used[s] = 1;
    const pts = [seg[4 * s], seg[4 * s + 1], seg[4 * s + 2], seg[4 * s + 3]];
    const k0 = key(seg[4 * s], seg[4 * s + 1]);
    let cur = key(seg[4 * s + 2], seg[4 * s + 3]), closed = false;
    for (let guard = 0; guard < n; guard++) {
      if (cur === k0) { closed = true; pts.length -= 2; break; }
      const c = (adj.get(cur) || []).find((i) => !used[i]);
      if (c === undefined) break;
      used[c] = 1;
      const first = key(seg[4 * c], seg[4 * c + 1]) === cur;
      pts.push(first ? seg[4 * c + 2] : seg[4 * c], first ? seg[4 * c + 3] : seg[4 * c + 1]);
      cur = first ? key(seg[4 * c + 2], seg[4 * c + 3]) : key(seg[4 * c], seg[4 * c + 1]);
    }
    if (closed && pts.length >= 6) loops.push(pts);
  }
  return loops;
}

function inside(px, py, p) {                         // even-odd point in polygon
  let c = false;
  for (let i = 0, j = p.length - 2; i < p.length; j = i, i += 2) {
    const yi = p[i + 1], yj = p[j + 1];
    if ((yi > py) !== (yj > py) && px < ((p[j] - p[i]) * (py - yi)) / (yj - yi) + p[i]) c = !c;
  }
  return c;
}

/* fill triangles (Float32Array x, y pairs) of the closed loops: a loop inside an even number of loops is an outline,
   one inside an odd number a hole of its innermost container (no reliance on the mesh's face winding) */
function fill(loops) {
  const L = loops.map((p) => {
    let a = 0, x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (let i = 0, j = p.length - 2; i < p.length; j = i, i += 2) {
      a += p[j] * p[i + 1] - p[i] * p[j + 1];
      x0 = Math.min(x0, p[i]); x1 = Math.max(x1, p[i]); y0 = Math.min(y0, p[i + 1]); y1 = Math.max(y1, p[i + 1]);
    }
    return { p, area: Math.abs(a) / 2, x0, y0, x1, y1, depth: 0, parent: -1 };
  });
  // containers have a larger area: walking them from the largest down, the last one that contains a loop is its
  // innermost container (its parent)
  const order = L.map((_, i) => i).sort((i, j) => L[j].area - L[i].area);
  for (let oi = 0; oi < order.length; oi++) {
    const a = L[order[oi]], px = (a.p[0] + a.p[2]) / 2, py = (a.p[1] + a.p[3]) / 2;
    for (let oj = 0; oj < oi; oj++) {
      const b = L[order[oj]];
      if (b.area <= a.area || a.x0 < b.x0 || a.x1 > b.x1 || a.y0 < b.y0 || a.y1 > b.y1) continue;
      if (inside(px, py, b.p)) { a.depth++; a.parent = order[oj]; }
    }
  }
  const tri = [];
  L.forEach((o, i) => {
    if (o.depth % 2) return;
    const v2 = (p) => { const r = []; for (let k = 0; k < p.length; k += 2) r.push(new THREE.Vector2(p[k], p[k + 1])); return r; };
    const contour = v2(o.p), holes = L.filter((x) => x.parent === i && x.depth === o.depth + 1).map((x) => v2(x.p));
    const faces = THREE.ShapeUtils.triangulateShape(contour, holes);   // (drops a repeated end point first)
    const all = contour.concat(...holes);
    for (const f of faces) for (const k of f) tri.push(all[k].x, all[k].y);
  });
  return new Float32Array(tri);
}

/* the section of one mesh at height h: {fill: Float32Array (x, y per vertex, 3 per triangle), segs: Float64Array} or
   null when the plane does not cut it */
export function sliceMesh(mesh, h) {
  const g = mesh.geometry;
  if (!g.boundingBox) g.computeBoundingBox();
  const bb = new THREE.Box3().copy(g.boundingBox).applyMatrix4(mesh.matrixWorld);
  if (h <= bb.min.z || h >= bb.max.z) return null;
  const segs = sliceSegments(mesh, h);
  if (!segs.length) return null;
  return { segs, fill: fill(chain(segs)) };
}
