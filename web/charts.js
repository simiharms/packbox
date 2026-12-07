/* small SVG / HTML charts of the knapsack app: fused area per height with the jump limits (knapsack defaults, K24),
   density against the HP56 targets, convergence sparkline and bar rows. Colours come from CSS custom properties
   (light / dark theme). */
import { esc, fmt } from './util.js';

export function nice(v) {
  if (v <= 0) return 1;
  const e = Math.pow(10, Math.floor(Math.log10(v))), f = v / e;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * e;
}

/* relative change of the fused area over k mm (DESIGN 3.4): |A(z+k) - A(z)| / max(A(z), A(z+k), 0.25 mean(A)) */
export function relJumps(A, dz, top) {
  const n = Math.max(1, Math.min(A.length, Math.ceil(top / dz) + 1));
  const used = A.slice(0, n), mean = used.reduce((a, b) => a + b, 0) / n || 1;
  const rel = (k) => {
    const out = [];
    for (let j = 0; j + k < n; j++) out.push(Math.abs(A[j + k] - A[j]) / Math.max(A[j], A[j + k], 0.25 * mean));
    return out;
  };
  const k1 = Math.max(1, Math.round(1 / dz)), k5 = Math.max(1, Math.round(5 / dz));
  // near-zero gaps between parts: > 5 mm below 2 % of the mean area, inside the build
  const gaps = [];
  let first = used.findIndex((a) => a > 0.02 * mean), last = n - 1;
  while (last > 0 && used[last] <= 0.02 * mean) last--;
  for (let j = Math.max(first, 0), s = -1; j <= last; j++) {
    const low = used[j] < 0.02 * mean;
    if (low && s < 0) s = j;
    if (!low && s >= 0) { if ((j - s) * dz > 5) gaps.push([s * dz, j * dz]); s = -1; }
  }
  return { r1: rel(k1), r5: rel(k5), k1, k5, mean, gaps };
}

/* the fused-area limits (P-JUMPS, K24: knapsack defaults, Settings jump_1mm / jump_5mm / peak_x) and the violations:
   from the engine summary when it has them, else computed here */
export function jumpCheck(cs, summ) {
  const st = summ.settings || {}, prof = (st.print_profile || 'balanced').toLowerCase();
  const j = summ.jumps || {};
  const L1 = j.limit_1mm ?? (st.jump_1mm ?? 0.4) + (prof === 'fast' ? 0.1 : 0), L5 = j.limit_5mm ?? st.jump_5mm ?? 0.25;
  const rj = relJumps(cs.after, cs.dz_mm, summ.used_height_mm || cs.after.length * cs.dz_mm);
  let viol = j.violations, taper = [];
  if (Array.isArray(viol)) {
    // windows reaching into the empty powder below / above the build are no jump (kind 'taper'): the onset and
    // finish runs judge the first and last 3 mm (kinds 'onset' / 'finish', K25)
    taper = viol.filter((v) => v.kind === 'taper');
    viol = viol.filter((v) => v.kind !== 'taper');
  } else {
    viol = [];
    const scan = (r, k, L, kind) => {
      let run = null;
      r.forEach((v, i) => {
        if (v > L && (!run || v > run.value)) run = { z_mm: (i + k / 2) * cs.dz_mm, kind, value: v, limit: L };
        if (v <= L && run) { viol.push(run); run = null; }
      });
      if (run) viol.push(run);
    };
    scan(rj.r1, rj.k1, L1, '1mm'); scan(rj.r5, rj.k5, L5, '5mm');
    rj.gaps.forEach(([a, b]) => viol.push({ z_mm: (a + b) / 2, kind: 'gap', value: b - a, limit: 5 }));
  }
  const max1 = j.max_rel_1mm_interior ?? j.max_rel_1mm ?? Math.max(0, ...rj.r1);
  const max5 = j.max_rel_5mm_interior ?? j.max_rel_5mm ?? Math.max(0, ...rj.r5);
  // reference of peaks, start and finish (cm²): peaks above PX x it, the first / last 3 mm above 1 x it - the larger of
  // the reference area and the density target's middle per layer (area_peak_cm2, knapsack 6.2; older jobs: the reference)
  const ref = j.area_peak_cm2 ?? j.area_ref_cm2 ?? null, PX = j.limit_peak ?? st.peak_x ?? 1.5;
  return { L1, L5, rj, viol, taper, max1, max5, ref, PX, ok: j.ok ?? viol.length === 0 };
}
const AREA_KINDS = ['peak', 'onset', 'finish'];      // violations measured on the fused area itself (x the reference area)

/* fused area per height (vertical like the build) + a strip with the relative change and the jump limits; the
   dashed line on the area plot is the peak limit (PX x the reference area). hover -> onHover(z | null), click -> onPin(z) */
export function fusedAreaChart(host, cs, summ, { onHover, onPin } = {}) {
  const jc = jumpCheck(cs, summ), dz = cs.dz_mm, top = summ.used_height_mm || 0;
  const yraw = Math.max(top, cs.height_limit_mm || 0) * 1.03 + 1, ys = nice(yraw / 5), ymax = Math.ceil(yraw / ys) * ys;
  const n = Math.min(cs.after.length, Math.ceil(ymax / dz));
  const vals = cs.after.slice(0, n).concat(cs.before ? cs.before.slice(0, n) : []);
  const peakLim = jc.ref ? jc.ref * jc.PX : null;
  const xraw = Math.max(...vals, peakLim || 0, 1) * 1.04, xs = nice(xraw / 3), xmax = Math.ceil(xraw / xs) * xs;
  const Wv = 380, Hv = 320, ml = 38, gap = 16, pwA = 210, pwR = Wv - ml - pwA - gap - 8, mt = 10, mb = 32, ph = Hv - mt - mb;
  const x0R = ml + pwA + gap, rmax = Math.max(1, Math.ceil(Math.max(jc.max1, jc.max5, jc.L1) * 1.15 * 4) / 4);
  const sx = (v) => ml + (v / xmax) * pwA, sy = (z) => mt + ph - (z / ymax) * ph, sr = (v) => x0R + (Math.min(v, rmax) / rmax) * pwR;
  const line = (arr) => arr.slice(0, n).map((v, k) => `${k ? 'L' : 'M'}${sx(v).toFixed(1)},${sy((k + 0.5) * dz).toFixed(1)}`).join('');
  const rline = (arr, k) => arr.map((v, i) => `${i ? 'L' : 'M'}${sr(v).toFixed(1)},${sy((i + k / 2 + 0.5) * dz).toFixed(1)}`).join('');
  const xt = [], yt = [];
  for (let v = 0; v <= xmax + 1e-9; v += xs) xt.push(v);
  for (let v = 0; v <= ymax + 1e-9; v += ys) yt.push(v);
  const area = `M${sx(0)},${sy(0.5 * dz)}` + cs.after.slice(0, n).map((v, k) => `L${sx(v).toFixed(1)},${sy((k + 0.5) * dz).toFixed(1)}`).join('') + `L${sx(0)},${sy((n - 0.5) * dz)}Z`;
  const viol = jc.viol.filter((v) => v.z_mm <= ymax);
  host.innerHTML = `
    <svg viewBox="0 0 ${Wv} ${Hv}" role="img" aria-label="fused area per height and its relative change against the jump limits">
      <g class="axis">
        ${xt.map((v) => `<line class="gridl" x1="${sx(v)}" x2="${sx(v)}" y1="${mt}" y2="${mt + ph}"/><text x="${sx(v)}" y="${mt + ph + 13}" text-anchor="${v >= xmax - 1e-9 ? 'end' : 'middle'}">${+v.toFixed(1)}</text>`).join('')}
        ${yt.map((v) => `<line class="gridl" x1="${ml}" x2="${ml + pwA}" y1="${sy(v)}" y2="${sy(v)}"/><line class="gridl" x1="${x0R}" x2="${x0R + pwR}" y1="${sy(v)}" y2="${sy(v)}"/><text x="${ml - 5}" y="${sy(v) + 3.5}" text-anchor="end">${+v.toFixed(0)}</text>`).join('')}
        ${[0, rmax / 2, rmax].map((v) => `<text x="${sr(v)}" y="${mt + ph + 13}" text-anchor="${!v ? 'start' : v === rmax ? 'end' : 'middle'}">${Math.round(100 * v)}%</text>`).join('')}
        <text x="${ml + pwA / 2}" y="${Hv - 3}" text-anchor="middle">fused area [cm²]</text>
        <text x="${x0R + pwR / 2}" y="${Hv - 3}" text-anchor="middle">change</text>
        <text x="10" y="${mt + ph / 2}" text-anchor="middle" transform="rotate(-90 10 ${mt + ph / 2})">height [mm]</text>
      </g>
      <path class="a-now" d="${area}"/>
      ${cs.before ? `<path class="l-base" d="${line(cs.before)}"/>` : ''}
      <path class="l-now" d="${line(cs.after)}"/>
      ${peakLim ? `<line class="lim lim-peak" x1="${sx(peakLim)}" x2="${sx(peakLim)}" y1="${mt}" y2="${mt + ph}"/>` : ''}
      <rect class="strip" x="${x0R}" y="${mt}" width="${pwR}" height="${ph}"/>
      <line class="lim" x1="${sr(jc.L1)}" x2="${sr(jc.L1)}" y1="${mt}" y2="${mt + ph}"/>
      <line class="lim lim5" x1="${sr(jc.L5)}" x2="${sr(jc.L5)}" y1="${mt}" y2="${mt + ph}"/>
      <path class="r1" d="${rline(jc.rj.r1, jc.rj.k1)}"/>
      <path class="r5" d="${rline(jc.rj.r5, jc.rj.k5)}"/>
      ${viol.map((v) => `<g class="viol"><line x1="${ml}" x2="${x0R + pwR}" y1="${sy(v.z_mm)}" y2="${sy(v.z_mm)}"/><circle cx="${v.kind === 'gap' ? ml + 4
        : AREA_KINDS.includes(v.kind) ? (jc.ref ? sx(Math.min(v.value * jc.ref, xmax)) : ml + 4) : sr(v.value)}" cy="${sy(v.z_mm)}" r="4"/></g>`).join('')}
      <line class="xh hidden" x1="${ml}" x2="${x0R + pwR}" y1="0" y2="0"/>
      <line class="pin hidden" x1="${ml}" x2="${x0R + pwR}" y1="0" y2="0"/>
      <rect class="hit" x="${ml}" y="${mt}" width="${x0R + pwR - ml}" height="${ph}" fill="transparent"/>
    </svg><div class="ctip hidden"></div>`;
  const svg = host.querySelector('svg'), hit = host.querySelector('.hit'), tip = host.querySelector('.ctip'), xh = host.querySelector('.xh');
  const zOf = (ev) => {
    const r = svg.getBoundingClientRect(), y = ((ev.clientY - r.top) / r.height) * Hv;
    return Math.max(0, Math.min(ymax, ((mt + ph - y) / ph) * ymax));
  };
  const at = (arr, z, k = 0) => { const i = Math.floor(z / dz - k / 2); return i >= 0 && i < arr.length ? arr[i] : null; };
  hit.onmousemove = (ev) => {
    const z = zOf(ev), k = Math.min(Math.floor(z / dz), n - 1);
    xh.setAttribute('y1', sy(z)); xh.setAttribute('y2', sy(z)); xh.classList.remove('hidden');
    const r1 = at(jc.rj.r1, z, jc.rj.k1), r5 = at(jc.rj.r5, z, jc.rj.k5);
    const near = viol.filter((v) => Math.abs(v.z_mm - z) < 2.5 * dz + 1);
    // an edited layout (knapsack_edit) compares the packed layout with the edited one: cs.before_label / after_label
    tip.innerHTML = `<b>${z.toFixed(1)} mm</b><br>${cs.before ? `<i class="sw base"></i>${cs.before_label || 'after packing'} ${fmt(cs.before[k], 1)} cm²<br>` : ''}`
      + `<i class="sw now"></i>${cs.before ? cs.after_label || 'after optimizer' : 'fused area'} ${fmt(cs.after[k], 1)} cm²`
      + `<br><i class="sw r1"></i>change per 1 mm ${r1 === null ? '–' : Math.round(100 * r1) + ' %'} <span class="k">(limit ${Math.round(100 * jc.L1)} %)</span>`
      + `<br><i class="sw r5"></i>per 5 mm ${r5 === null ? '–' : Math.round(100 * r5) + ' %'} <span class="k">(limit ${Math.round(100 * jc.L5)} %)</span>`
      + near.map((v) => `<br><span class="bad">⚠ ${violText(v)}</span>`).join('');
    tip.classList.remove('hidden');
    // below right of the cursor; above it near the bottom of the window, left of it near the right edge of the chart
    const cr = host.getBoundingClientRect(), tw = tip.offsetWidth, th = tip.offsetHeight;
    let x = ev.clientX - cr.left + 12, y = ev.clientY - cr.top + 12;
    if (x + tw > cr.width) { x = ev.clientX - cr.left - 12 - tw; if (cr.left + x < 8) x = Math.max(cr.width - tw, 8 - cr.left); }
    if (ev.clientY + 12 + th > innerHeight - 8) y = Math.max(ev.clientY - cr.top - 12 - th, 8 - cr.top);
    tip.style.left = `${x}px`; tip.style.top = `${y}px`;
    onHover?.(z);
  };
  hit.onmouseleave = () => { xh.classList.add('hidden'); tip.classList.add('hidden'); onHover?.(null); };
  hit.onclick = (ev) => onPin?.(zOf(ev));
  return { jc, pin(z) {
    const p = host.querySelector('.pin'); if (!p) return;
    if (z === null || z === undefined || z < 0 || z > ymax) { p.classList.add('hidden'); return; }   // outside the height axis
    p.setAttribute('y1', sy(z)); p.setAttribute('y2', sy(z)); p.classList.remove('hidden');
  } };
}

export function violText(v) {
  if (v.kind === 'gap') return `near-zero fused area over ${fmt(v.value, 0)} mm at ${fmt(v.z_mm, 0)} mm`;
  const x = (a) => `${fmt(a, 2)}×`;
  if (v.kind === 'peak') return `peak of ${x(v.value)} the reference area at ${fmt(v.z_mm, 0)} mm (limit ${x(v.limit)})`;
  if (v.kind === 'onset') return `start of the build: ${x(v.value)} the reference area at ${fmt(v.z_mm, 0)} mm (first 3 mm, limit ${x(v.limit)})`;
  if (v.kind === 'finish') return `end of the build: ${x(v.value)} the reference area at ${fmt(v.z_mm, 0)} mm (last 3 mm, limit ${x(v.limit)})`;
  const k = v.window || v.kind;
  const w = k === '5mm' || k === 'rel5' ? 'per 5 mm' : 'within 1 mm';
  return `${Math.round(100 * v.value)} % ${w} at ${fmt(v.z_mm, 0)} mm (limit ${Math.round(100 * v.limit)} %)`;
}

/* packing density against the HP56 targets (8-12 %, dense / mechanical 8-10 %; > 20 % strongly discouraged), K5 */
export function densityGauge(d, strict) {
  const hp = strict ? [8, 10] : [8, 12], max = Math.max(30, Math.ceil(d * 100 / 5) * 5 + 5);
  const x = (v) => `${(100 * v) / max}%`;
  const band = (r, cls, label, on, title = label) => `<div class="band ${cls} ${on ? 'on' : ''}" style="left:${x(r[0])};width:${x(r[1] - r[0])}" title="${esc(title)}"><span>${esc(label)}</span></div>`;
  const ticks = [0, 10, 20, 30, 40, 50].filter((t) => t <= max).map((t) => `<span style="left:${x(t)}"${t === max ? ' class="end"' : ''}>${t}</span>`).join('');
  return `<div class="dgauge">
      <div class="track">${band(hp, 'hp', `HP56 ${hp[0]}–${hp[1]} %`, true, `HP56 target: ${hp[0]}–${hp[1]} %`)}${band([20, max], 'over', '> 20 %', false, 'HP56 p16: > 20 % strongly discouraged')}
        <div class="mark" style="left:${x(100 * d)}"><b>${(100 * d).toFixed(1)} %</b></div></div>
      <div class="ticks">${ticks}</div></div>`;
}

/* best objective over time (optimizer trace or the frames' best J) */
export function sparkline(pts, { w = 300, h = 64, label = '' } = {}) {
  if (!pts || pts.length < 2) return '';
  const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs) || 1, y0 = Math.min(...ys), y1 = Math.max(...ys);
  const sx = (v) => 4 + ((v - x0) / Math.max(x1 - x0, 1e-9)) * (w - 8), sy = (v) => 6 + (1 - (v - y0) / Math.max(y1 - y0, 1e-9)) * (h - 24);
  const d = pts.map((p, i) => `${i ? 'L' : 'M'}${sx(p[0]).toFixed(1)},${sy(p[1]).toFixed(1)}`).join('');
  const last = pts[pts.length - 1];
  return `<svg class="spark" viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(label)}"><path d="${d}"/>
    <circle cx="${sx(last[0])}" cy="${sy(last[1])}" r="3.5"/>
    <text x="4" y="${h - 2}">${fmt(x0, 0)} s</text><text x="${w - 4}" y="${h - 2}" text-anchor="end">${fmt(x1, 0)} s</text></svg>`;
}

/* rows of horizontal bars: [{label, value, title, cls}] */
export function barRows(rows, { max = null, unit = '', dec = 2 } = {}) {
  const m = max ?? Math.max(1e-9, ...rows.map((r) => r.value));
  return `<div class="bars">${rows.map((r) => `<div class="brow" title="${esc(r.title || '')}"><span class="bl">${r.label}</span>`
    + `<span class="bt"><i class="${r.cls || ''}" style="width:${Math.max(0, Math.min(100, (100 * r.value) / m)).toFixed(1)}%"></i></span>`
    + `<span class="bv">${fmt(r.value, dec, unit)}</span></div>`).join('')}</div>`;
}
