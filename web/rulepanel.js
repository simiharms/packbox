/* the rule-book panel of the part dialog (knapsack 7, spec 3.4): every rule that applies to the part, judged for the
   orientation the operator set with the rings - live while a ring is dragged (GET /api/part/<uid>/rulebook?full=0,
   the quick rating) and in full on release (full=1). The response is the server's (knapsack_rulepanel.panel); this
   module only draws it.
   - Rows are updated in place, keyed by rule id: a row is never rebuilt, so its open / closed state and the focus
     survive a rating. They re-sort (red, yellow, green; then by contribution) only on release (sort()): rows that jump
     while the part turns cannot be read.
   - Status is never colour alone: each status has its own icon (✕ red, ▲ yellow, ✓ green, … while a rule waits for
     the full rating); the word is the icon's tooltip and aria-label. The red limits are knapsack defaults (PB), not HP numbers; the tooltip says so.
   - Click a row: its faces are highlighted in the 3D view (onHighlight(row) / onHighlight(null)); click again or Esc
     clears it (the hover of that row stays off until the pointer leaves it); hover shows it until the pointer leaves
     (only when the pointer moves: a row re-sorted under a resting pointer does not take it). A row shows a "faces",
     "axis" or "part" glyph when it has a highlight, and "no faces" when the rule has no face to show at this tilt
     (such a row does not highlight: it would only grey the part).
   - Expand ▸ for the guide text, what knapsack measures with the green and red limits, the fix and all sources. */
import { esc, fmt } from './util.js';

const STATUS = { red: ['✕', 'red', 'st-bad'], yellow: ['▲', 'yellow', 'st-warn'], green: ['✓', 'green', 'st-ok'] };
const ORDER = { red: 0, yellow: 1, green: 2 };
const LIMIT_NOTE = 'Green = the audit\'s PASS limit (HP or knapsack default; O-HEIGHT instead: close to the lowest the part can lie); '
  + 'red limits are knapsack defaults (PB), not HP numbers.';

/* the kind of a source by its prefix: HP documents, HP partners, the owner (USER), knapsack defaults (PB) */
export function sourceKind(s) {
  const t = String(s || '').trim();
  if (/^HP/.test(t)) return 'HP';
  if (/^USER/.test(t)) return 'owner';
  if (/^PB/.test(t)) return 'knapsack default';
  return t ? 'HP partner' : '';
}
/* the first source shortened to the document and the page: "HP56 p14 (...)" -> "HP56 p14" */
export const shortSource = (s) => String(s || '').replace(/\s*\(.*$/, '').split(/[;,]/)[0].trim();
/* the value of a row, short: the number the limits judge, as value_text writes it (with its unit). The server sends
   that number as r.value (a share as 0..1, written as a percentage), so it is found in the text by its value and never
   by its place: "1 hole(s) axis 49° from vertical" -> "49°" (not the count of holes), "height 72 mm, 0.85 of its
   length" -> "0.85" (the limits are shares of the length), "12.1 % of ..." -> "12.1 %". When no number of the text is
   the value: the first number with a unit, else r.value itself. */
const NUMBER = /[-−+]?\d+(?:\.\d+)?(?:\s?(%|°|mm|×))?/g;
export function shortValue(r) {
  if (r.pending) return '…';
  const t = String(r.value_text || ''), v = r.value === null || r.value === undefined ? NaN : +r.value;
  const nums = [...t.matchAll(NUMBER)];
  if (Number.isFinite(v)) {
    for (const m of nums) {
      const n = parseFloat(m[0].replace('−', '-')), decimals = (/\.(\d+)/.exec(m[0]) || ['', ''])[1].length;
      if (Math.abs(n - (m[1] === '%' ? 100 * v : v)) <= 0.5 * 10 ** -decimals + 1e-6) return m[0];
    }
  }
  const unit = nums.find((m) => m[1]);
  if (unit) return unit[0];
  return Number.isFinite(v) ? fmt(v, Math.abs(v) < 10 ? 2 : 0) : '–';
}
const glyph = (h) => (!h ? '' : h.kind === 'axis' ? 'axis' : h.kind === 'part' ? 'part' : 'faces');
/* a highlight with nothing to paint: the full rating found no face for it at this tilt (n = 0). An axis or the whole
   part is still drawn (the arrow, the box) */
const empty = (h) => !!h && h.n === 0 && h.kind !== 'axis' && h.kind !== 'part';
const PENDING_NOTE = 'waiting for the full rating (on release)';

export class RulePanel {
  /* host: the panel body; head: the element of the counts; o: {onHighlight(row|null), openRule(id)} */
  constructor(host, head, o = {}) {
    this.host = host; this.head = head; this.o = o;
    this.rows = new Map(); this.data = null; this.active = null; this.hover = null; this.muted = null; this.order = [];
    host.addEventListener('click', (e) => this._click(e));
    // hover follows the pointer's own moves only: rows re-sorted under a resting pointer do not take the highlight
    host.addEventListener('pointermove', (e) => this._hover(e.target.closest?.('.rb-row') || null));
    host.addEventListener('pointerleave', () => this._hover(null));
  }
  clear(msg = '') {
    this.rows.clear(); this.data = null; this.active = null; this.hover = null; this.muted = null; this.order = [];
    this.host.innerHTML = msg ? `<p class="muted small rb-msg">${msg}</p>` : '';
    this.head.innerHTML = '';
  }
  message(msg) { this.clear(msg); }
  get highlighted() { return this.hover || this.active; }
  /* a rating of the server; sort: re-sort the rows (release, open, undo / reset) */
  update(d, { sort = false } = {}) {
    this.data = d;
    const c = d.counts || {};
    this.head.innerHTML = ['red', 'yellow', 'green'].map((k) => `<span class="rb-count ${STATUS[k][2]}" aria-label="${c[k] || 0} ${k}">`
      + `${STATUS[k][0]} ${c[k] || 0}</span>`).join('')
      // the rules that wait for the full rating (while a ring is dragged) have their own count: the others do not
      // seem to drop and come back
      + (c.pending ? `<span class="rb-count pending" title="${esc(PENDING_NOTE)}" aria-label="${c.pending} ${esc(PENDING_NOTE)}">… ${c.pending}</span>` : '');
    const list = d.rules || [];
    let ul = this.host.querySelector('ul.rb-list');
    if (!ul) {
      this.host.innerHTML = '<ul class="rb-list"></ul><details class="rb-na"><summary></summary><ul></ul></details>'
        + `<p class="rb-note muted small">${esc(LIMIT_NOTE)}</p>`;
      ul = this.host.querySelector('ul.rb-list');
    }
    const seen = new Set();
    for (const r of list) {
      seen.add(r.id);
      let li = this.rows.get(r.id);
      if (!li) { li = this._row(r); this.rows.set(r.id, li); ul.appendChild(li); }
      this._fill(li, r);
    }
    for (const [id, li] of this.rows) if (!seen.has(id)) { li.remove(); this.rows.delete(id); }
    if (sort || !this.order.length) this.sort();
    const na = d.na || [], det = this.host.querySelector('.rb-na');
    det.classList.toggle('hidden', !na.length);
    det.querySelector('summary').textContent = `Not applicable for this part (${na.length})`;
    det.querySelector('ul').innerHTML = na.map((x) => `<li><b>${esc(x.id)}</b> ${esc(x.title || '')} <span class="muted">${esc(x.reason || '')}</span></li>`).join('');
    // the highlight follows the newest rating of its rule (its faces may depend on R: O-XSEC, O-HEIGHT)
    if (this.active && !this.rows.has(this.active.id)) this.setActive(null);
    else if (this.active) { this.active = list.find((x) => x.id === this.active.id) || this.active; }
  }
  /* red, yellow, green; then by contribution (largest first) */
  sort() {
    const ul = this.host.querySelector('ul.rb-list');
    if (!ul) return;
    const rows = [...this.rows.values()].sort((a, b) => (ORDER[a._r.status] ?? 3) - (ORDER[b._r.status] ?? 3)
      || (+b._r.contribution || 0) - (+a._r.contribution || 0) || a._r.id.localeCompare(b._r.id));
    rows.forEach((li) => ul.appendChild(li));
    this.order = rows.map((li) => li._r.id);
  }
  _row(r) {
    const li = document.createElement('li');
    li.className = 'rb-row'; li.dataset.id = r.id;
    li.innerHTML = `<div class="rb-main" role="button" tabindex="0">
        <span class="rb-status"></span><span class="rb-id"></span><span class="rb-title"></span>
        <span class="rb-val"></span><button type="button" class="rb-exp icon" aria-expanded="false" title="details">▸</button>
      </div>
      <div class="rb-sub"><span class="rb-lim"></span><span class="rb-src"></span><span class="rb-kind"></span><span class="rb-glyph"></span><span class="rb-turn"></span></div>
      <div class="rb-more hidden"></div>`;
    return li;
  }
  _fill(li, r) {
    li._r = r;
    const st = STATUS[r.status] || ['·', r.status || '', ''];
    const s = li.querySelector('.rb-status');
    s.className = `rb-status ${r.pending ? 'pending' : st[2]}`;
    s.textContent = r.pending ? '…' : st[0];
    s.setAttribute('aria-label', r.pending ? 'waiting for the full rating' : st[1]);
    s.title = r.pending ? 'kept from the last full rating; updated on release' : `${st[1]}`;
    li.querySelector('.rb-id').textContent = r.id;
    li.querySelector('.rb-title').textContent = r.title || '';
    li.querySelector('.rb-val').textContent = shortValue(r);
    li.querySelector('.rb-val').title = r.value_text || '';
    const lim = [r.green ? `green ${r.green}` : '', r.red ? `red ${r.red}` : ''].filter(Boolean).join(' · ');
    li.querySelector('.rb-lim').textContent = lim;
    li.querySelector('.rb-lim').title = LIMIT_NOTE;
    const src = (r.sources || [])[0] || '';
    li.querySelector('.rb-src').textContent = r.source || shortSource(src);
    const kind = r.source_kind ? ({ USER: 'owner', PB: 'knapsack default', other: '' }[r.source_kind] ?? r.source_kind) : sourceKind(src);
    const k = li.querySelector('.rb-kind');
    k.textContent = kind; k.className = `rb-kind kind-${kind.replace(/\s+/g, '-').toLowerCase()}`; k.classList.toggle('hidden', !kind);
    // nothing to paint at this tilt: known from a full rating (n), kept through the quick ratings of a drag
    const h = r.highlight || null;
    li._empty = h && h.n !== undefined ? empty(h) : !!(h && li._empty);
    const g = li._empty ? '' : glyph(h), gl = li.querySelector('.rb-glyph');
    gl.textContent = g ? `[${g}]` : li._empty ? '[no faces]' : '';
    gl.title = g ? 'click the row to show this in the 3D view' : li._empty ? (h.note || 'no faces to show at this tilt') : '';
    gl.classList.toggle('none', li._empty);
    const tn = li.querySelector('.rb-turn');
    tn.textContent = r.spin === 'turn' ? '≈ turn' : '';
    tn.title = r.spin === 'turn' ? (r.turn_note || 'the packer may choose another turn about Z; the reports show the final one') : '';
    li.classList.toggle('has-hl', !!g);
    li.classList.toggle('on', this.active?.id === r.id);
    const more = li.querySelector('.rb-more');
    if (!more.classList.contains('hidden')) more.innerHTML = this._more(r);
  }
  _more(r) {
    const lim = [r.green ? `green ${esc(r.green)}` : '', r.red ? `red ${esc(r.red)} (knapsack default)` : ''].filter(Boolean).join(' · ');
    return `${r.what ? `<p><b>Guide</b> ${esc(r.what)}</p>` : ''}`
      + `<p><b>knapsack measures</b> ${esc(r.value_text || shortValue(r))}${lim ? ` <span class="muted">(${lim})</span>` : ''}</p>`
      + `${r.fix ? `<p><b>Fix</b> ${esc(r.fix)}</p>` : ''}`
      + `${(r.sources || []).length ? `<p><b>Sources</b></p><ul class="rb-srcs">${r.sources.map((x) => `<li>${esc(x)} <span class="muted">${esc(sourceKind(x))}</span></li>`).join('')}</ul>` : ''}`
      + `<p><a href="#" class="muted" data-rule="${esc(r.id)}">in the rule book ▸</a></p>`;
  }
  _click(e) {
    const a = e.target.closest('[data-rule]');
    if (a) { e.preventDefault(); this.o.openRule?.(a.dataset.rule); return; }
    const li = e.target.closest('.rb-row');
    if (!li) return;
    if (e.target.closest('.rb-exp')) {
      const more = li.querySelector('.rb-more'), open = more.classList.contains('hidden');
      more.classList.toggle('hidden', !open);
      li.querySelector('.rb-exp').setAttribute('aria-expanded', String(open));
      li.querySelector('.rb-exp').textContent = open ? '▾' : '▸';
      if (open) more.innerHTML = this._more(li._r);
      return;
    }
    if (!e.target.closest('.rb-main')) return;
    if (this.active?.id === li._r.id) {
      // released by a second click: the pointer still rests on the row, and its hover must not keep the highlight
      this.hover = null; this.muted = li._r.id; this.setActive(null);
    } else { this.muted = null; this.setActive(li._r); }
  }
  /* a row with something to show in the 3D view */
  _shows(r) { return !!r?.highlight && !this.rows.get(r.id)?._empty; }
  _hover(li) {
    const id = li?._r?.id || null;
    if (this.muted && id !== this.muted) this.muted = null;         // the pointer left the row a click had cleared
    const r = id && id !== this.muted && this._shows(li._r) ? li._r : null;
    if ((this.hover?.id || null) === (r?.id || null)) return;
    this.hover = r;
    this.o.onHighlight?.(this.highlighted);
  }
  /* the clicked rule (null: none) */
  setActive(r) {
    this.active = r && this._shows(r) ? r : null;
    this.rows.forEach((li, id) => li.classList.toggle('on', this.active?.id === id));
    this.o.onHighlight?.(this.highlighted);
  }
  /* Esc: true when it cleared a highlight */
  escape() { if (!this.active) return false; this.hover = null; this.setActive(null); return true; }
  rowOf(id) { return this.rows.get(id)?._r || null; }
}
