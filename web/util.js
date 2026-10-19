/* small helpers shared by the modules of the knapsack app */
export const $ = (id) => document.getElementById(id);
/* localStorage under 'knapsack.<key>'; a key the app saved before the rename (v3: 'packbox.<key>', same key names) is
   taken over on its first read, so an update keeps the saved settings */
export const store = {
  get(k, d) {
    try {
      let v = localStorage.getItem('knapsack.' + k);
      if (v === null && (v = localStorage.getItem('packbox.' + k)) !== null) localStorage.setItem('knapsack.' + k, v);
      return v === null ? d : JSON.parse(v);
    } catch { return d; }
  },
  set(k, v) { try { localStorage.setItem('knapsack.' + k, JSON.stringify(v)); } catch { /* storage unavailable */ } },
};
export const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
export const GOALS = ['look', 'accuracy', 'mechanical'];
export const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
export const fmt = (v, d = 1, unit = '') => (v === null || v === undefined || !isFinite(v) ? '–' : `${(+v).toFixed(d)}${unit}`);
export const mmss = (x) => `${Math.floor(x / 60)}:${String(Math.round(x % 60)).padStart(2, '0')}`;

/* every request of the app carries X-Knapsack: the server refuses a POST / DELETE without it (a cross-site page
   cannot send it without a CORS preflight); a JSON body is sent as application/json */
export async function api(path, opt = {}) {
  const init = { method: opt.method || (opt.body !== undefined ? 'POST' : 'GET'), headers: { 'X-Knapsack': '1' } };
  if (opt.body !== undefined) {
    const raw = opt.body instanceof Blob || opt.body instanceof ArrayBuffer;
    init.body = raw ? opt.body : JSON.stringify(opt.body);
    if (!raw) init.headers['Content-Type'] = 'application/json';
  }
  const r = await fetch(path, init);
  let d = null;
  try { d = await r.json(); } catch { /* empty or non-JSON body */ }
  if (!r.ok) throw Object.assign(new Error((d && d.error) || `${r.status} ${r.statusText}`), { status: r.status });
  return d;
}

/* goal shares (sum 1) as knapsack_rules.goal_shares: a preset or a custom mix */
export function goalShares(priority, emphasis, presets) {
  const e = (priority !== 'custom' && presets[priority]) || emphasis || presets.balanced;
  const v = GOALS.map((g) => Math.max(0, +e[g] || 0)), tot = v.reduce((a, b) => a + b, 0);
  return tot > 0 ? Object.fromEntries(GOALS.map((g, i) => [g, v[i] / tot])) : { look: 1 / 3, accuracy: 1 / 3, mechanical: 1 / 3 };
}

/* The three goal bars are one mix: each shows its share in percent, and the three always add up to 100. The share
   is the factor the goal's weight column is multiplied with (knapsack_rules.mix_weights: weight of a term = sum over
   the goals of share x the goal's weight). */
export function goalPercents(e) {
  const v = GOALS.map((g) => Math.max(0, +(e || {})[g] || 0)), tot = v.reduce((a, b) => a + b, 0);
  const raw = tot > 0 ? v.map((x) => (100 * x) / tot) : [100 / 3, 100 / 3, 100 / 3];
  const out = raw.map(Math.floor);                       // largest remainder: integers that add up to exactly 100
  const order = raw.map((x, i) => [x - out[i], i]).sort((a, b) => b[0] - a[0]);
  for (let k = 0; k < 100 - out.reduce((a, b) => a + b, 0); k++) out[order[k][1]] += 1;
  return Object.fromEntries(GOALS.map((g, i) => [g, out[i]]));
}
/* goal g set to v percent: the rest goes to the other two goals in proportion to their previous shares (equally if
   both were 0) */
export function rebalanceGoals(prev, g, v) {
  const p = goalPercents(prev), others = GOALS.filter((x) => x !== g);
  v = Math.max(0, Math.min(100, Math.round(+v || 0)));
  const rest = 100 - v, base = others.reduce((a, x) => a + p[x], 0);
  const out = { [g]: v };
  others.forEach((x) => (out[x] = base > 0 ? (rest * p[x]) / base : rest / 2));
  return goalPercents(out);
}
export const goalFactor = (pct) => `${pct} % · ×${(pct / 100).toFixed(2)}`;

/* a penalty in words, the scale used in the part popup and the hover tips */
export const penaltyWord = (p) => (p < 0.3 ? 'very good' : p < 1 ? 'compromise' : 'rules clearly violated');
/* the Parts step scores with the learned multipliers the packer uses (X-Learned of the preview, 'learned' of the
   issue map: the model version, empty = the rule book's weights): the labels say so */
/* an extraction direction (P-NEST) as text: +Z, -X+Y, or the unit vector when it is not a lattice direction (as the PDF
   report and knapsack_edit.dir_text write it) */
export function wayText(d) {
  if (!Array.isArray(d) || d.length !== 3) return '–';
  const v = d.map(Number), n = Math.max(...v.map(Math.abs)) || 1, u = v.map((x) => x / n);
  if (u.every((x) => Math.abs(Math.abs(x) - Math.round(Math.abs(x))) < 1e-3)) {
    return u.map((x, i) => (Math.abs(x) > 0.5 ? `${x > 0 ? '+' : '−'}${'XYZ'[i]}` : '')).join('') || '–';
  }
  return `(${v.map((x) => x.toFixed(2)).join(', ')})`;
}
export const learnedTag = (v) => (v ? ` · learned weights v${esc(v)}` : '');

/* sliders: the filled part of the track (style.css draws it from --pct). User drags update at once; values set by
   code (presets, settings, the coupled goal bars) are picked up by a light periodic pass. */
export function paintRanges(root = document) {
  root.querySelectorAll('input[type=range]').forEach((el) => {
    const mn = el.min === '' ? 0 : +el.min, mx = el.max === '' ? 100 : +el.max;
    const p = `${Math.max(0, Math.min(100, (100 * (+el.value - mn)) / ((mx - mn) || 1)))}%`;
    if (el.style.getPropertyValue('--pct') !== p) el.style.setProperty('--pct', p);
  });
}
document.addEventListener('input', (e) => { if (e.target?.type === 'range') paintRanges(e.target.closest('div, label, form') || document); }, true);
setInterval(() => paintRanges(), 250);
