// New order and Design check.
//  - order mode (/orders/new): the parts as a list with their 3D view (turning; drag / zoom), material, finish with
//    its preview, quantity, critical dimensions, only the issues that could occur (warnings, short), live quote,
//    payment (TWINT or a Kostenstelle checked against ETH's list), place the order;
//  - check mode (/design-check): the full design feedback of the rule book (HP's recommendations), no prices - a playground.
// Every text from the server or the user goes through textContent (no HTML injection).
import { api, report, uploadWithProgress } from './portal.js';
import { finishBar, stillView } from './part_common.js';

// the 3D view is optional: the module (three.js) loads in the background; a card shows its part's picture when the
// browser cannot show 3D or the module fails - ordering never depends on it
const view3d = import('./part_view.js').catch((e) => { console.warn('3D view not loaded, showing pictures:', e); report('3d', e.message); return null; });
// a viewer that exists at once and forwards calls to the real one when it is mounted
function lazyViewer(promise) {
  let real = null; const queue = [];
  promise.then((v) => { real = v; for (const [k, a] of queue.splice(0)) v[k](...a); }).catch((e) => console.warn(e));
  const call = (k) => (...a) => { if (real) return real[k](...a); queue.push([k, a]); return undefined; };
  return { setFinish: call('setFinish'), setMaterial: call('setMaterial'), setRotation: call('setRotation'), turn: call('turn'),
    pickFace: call('pickFace'), fit: call('fit'), dispose: call('dispose'),
    getRotation: () => (real ? real.getRotation() : null), ready: promise,
    get supported() { return real ? real.supported !== false : null; } };
}

const data = JSON.parse(document.getElementById('order-data').textContent);
const MODE = data.mode || 'order';
const MATRIX = data.matrix, MATERIALS = data.materials, FINISHES = data.finishes;
const partsEl = document.getElementById('parts');
const sumEl = document.getElementById('sum');
const errEl = document.getElementById('err');
const placeBtn = document.getElementById('place');
const uploads = new Map();
const lines = new Map();
const viewers = new Map();
let quoteTimer = null, quoteSeq = 0;

const el = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') e.className = v; else if (k === 'text') e.textContent = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v); else if (v !== false && v != null) e.setAttribute(k, v === true ? '' : v);
  }
  for (const k of kids) if (k != null) e.append(k);
  return e;
};
const fmt = (x) => Number(x || 0).toLocaleString('de-CH', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const combo = (fin) => (fin.length === 2 ? 'both' : fin[0]);
const finishOK = (mat, fin) => (!fin.length ? { ok: true, note: '' } : MATRIX[mat]?.[combo(fin)] || { ok: false, note: 'not offered' });
const imgUrl = (u, name) => (MODE === 'tutorial' ? `/static/tutorial/${name}` : `/api/uploads/${u.id}/image/${name}`);
const previewKey = (fin) => (!fin.length ? 'raw' : fin.length === 2 ? 'both' : fin[0] === 'dyeing' ? 'dyed' : 'vapor_smoothing');

// ---------------------------------------------------------------- upload
async function uploadFile(f) {
  const bar = el('progress', { max: 1, value: 0 }), pct = el('small', { class: 'muted', text: 'uploading… 0 %' });
  const card = el('div', { class: 'part' }, el('div', { class: 'pic' }, el('span', { class: 'muted', text: 'uploading…' })),
    el('div', { class: 'body' }, el('h3', { text: f.name }), bar, pct));
  partsEl.append(card);
  try {
    const d = await uploadWithProgress(f, MODE === 'check' ? 'check' : 'order', (x) => {
      bar.value = x; pct.textContent = x < 1 ? `uploading… ${Math.round(x * 100)} %` : 'uploaded - the server checks the file…';
    });
    card.remove();
    track(d);
  } catch (e) {
    report('upload', e.message, { file: f.name.slice(-80), size: f.size, type: f.type });
    card.querySelector('.body').replaceChildren(el('h3', { text: f.name }), el('div', { class: 'note bad', text: `Not uploaded: ${e.message}` }));
    setTimeout(() => card.remove(), 12000);
  }
}
function track(u) {
  uploads.set(u.id, u);
  render(u);
  updateCount();
  if (u.status === 'pending' || u.status === 'analysing') setTimeout(() => poll(u.id), 1500);
}
const removed = new Set();
async function poll(id) {
  if (removed.has(id)) return;
  try { const u = await api(`/api/uploads/${id}`); if (!removed.has(id)) track(u); } catch (e) {
    if (/not found|404/i.test(e.message)) return;               // removed meanwhile
    setTimeout(() => poll(id), 4000);
  }
}

// ---------------------------------------------------------------- cards
function render(u) {
  let box = document.getElementById(`up-${u.id}`);
  if (!box) { box = el('section', { id: `up-${u.id}` }); partsEl.append(box); }
  if (u.status !== 'ready') {
    box.replaceChildren(el('div', { class: 'part' }, el('div', { class: 'pic' }, el('span', { class: 'muted', text: u.status === 'failed' ? '✕' : '…' })),
      el('div', { class: 'body' }, el('div', { class: 'head' }, el('h3', { text: u.name }), removeBtn(u)),
        u.status === 'failed' ? el('div', { class: 'note bad', text: u.error || 'The file could not be read.' })
          : el('div', {}, el('p', { class: 'muted', text: 'Reading the part…' }), el('progress', {})))));
    return;
  }
  if (box.dataset.done) return;
  box.dataset.done = '1';
  box.replaceChildren(...u.parts.map((p, i) => (MODE === 'check' ? checkCard(u, p, i) : orderCard(u, p, i))));
  updateCount();
  scheduleQuote();
}
function removeBtn(u) {
  if (MODE === 'tutorial') return null;
  return el('button', { class: 'small link', type: 'button', text: 'Remove', onclick: async () => {
    try { await api(`/api/uploads/${u.id}`, { method: 'DELETE' }); } catch (e) { /* already gone */ }
    removed.add(u.id); uploads.delete(u.id);
    [...lines.keys()].filter((k) => k.startsWith(`${u.id}:`)).forEach((k) => { lines.delete(k); viewers.get(k)?.dispose(); viewers.delete(k); });
    document.getElementById(`up-${u.id}`)?.remove(); updateCount(); scheduleQuote();
  } });
}
function updateCount() {
  const n = document.getElementById('part-count');
  if (n) { const k = [...uploads.values()].reduce((a, u) => a + (u.parts || []).length, 0); n.textContent = k ? `${k} part${k > 1 ? 's' : ''}` : ''; }
  const c = document.getElementById('clear-all');
  if (c) c.hidden = !uploads.size || MODE === 'tutorial';
}
function facts(p) {
  const dims = (p.dims || []).map((x) => Math.round(x)).join(' × ');
  return `${dims} mm · ${p.volume_cm3 != null ? p.volume_cm3.toFixed(1) + ' cm³' : 'volume unknown'}${p.volume_estimated ? ' (estimated)' : ''}`;
}
function viewerBox(u, p, i, key, s, orient = false, onRotate = null) {
  const pic = el('div', { class: 'pic view' });
  const stage = el('div', { class: 'stage', 'data-tour': 'view', 'aria-label': `3D view of ${p.name}: drag to turn, scroll to zoom` });
  pic.append(stage);
  const cap = el('small', { class: 'muted look' });
  const R0 = orient ? (s.orientation?.R || (p.materials[s.material] || {}).R || null) : null;
  const m0 = p.materials[s.material] || {};
  const o = { material: s.material, finish: previewKey(s.finishes), orient: !!R0, R: R0, onRotate, alt: p.name,
    img: m0.image ? imgUrl(u, m0.image) : null, onLook: (t) => { cap.textContent = `${t} - illustration`; } };
  const url = u.glb ? u.glb(i) : `/api/uploads/${u.id}/part/${i}.glb`;
  const v = lazyViewer(view3d.then((mod) => {
    try { return mod ? mod.mountPart(stage, url, o) : stillView(stage, o); } catch (e) { console.warn(e); return stillView(stage, o); }
  }));
  viewers.set(key, v);
  const hint = el('div', { class: 'viewtools' }, el('small', { class: 'muted', text: 'drag to turn · scroll to zoom · double-click: fit' }));
  v.ready.then((real) => { if (real && real.supported === false) hint.remove(); });
  pic.append(hint, cap);
  return pic;
}
function issueRows(p, material, finishes, full) {
  const sug = p.suggestions || {};
  let rows = [...(sug.general || []), ...((sug.material || {})[material] || []), ...finishes.flatMap((f) => (sug.finish || {})[f] || [])];
  if (!full) rows = rows.filter((r) => r.severity !== 'info');
  const order = { block: 0, warn: 1, info: 2 };
  return rows.sort((a, b) => order[a.severity] - order[b.severity]);
}
function sugList(rows, full) {
  return el('ul', { class: 'sugs' + (full ? '' : ' short') }, ...rows.map((r) => el('li', { class: r.severity },
    el('span', { class: 't', text: r.title }), r.severity === 'block' ? el('span', { class: 'chip bad', text: ' we check this by hand' }) : null,
    full ? ` — ${r.what}` : null, el('span', { class: 'fix', text: r.fix }),
    full ? el('span', { class: 'src', text: [r.rule, r.source].filter(Boolean).join(' · ') + (r.basis !== 'HP' && !(r.source || '').includes(r.basis) ? ` (${r.basis})` : '') }) : null)));
}

function lockIcon(closed) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg'); svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('width', '16'); svg.setAttribute('height', '16');
  svg.setAttribute('aria-hidden', 'true'); svg.classList.add('lock-ico');
  const body = document.createElementNS(ns, 'rect'); body.setAttribute('x', '5'); body.setAttribute('y', '11'); body.setAttribute('width', '14'); body.setAttribute('height', '10'); body.setAttribute('rx', '2');
  const shackle = document.createElementNS(ns, 'path');
  shackle.setAttribute('d', closed ? 'M8 11V8a4 4 0 0 1 8 0v3' : 'M8 11V8a4 4 0 0 1 7.6-1.7');
  for (const e of [body, shackle]) { e.setAttribute('fill', 'none'); e.setAttribute('stroke', 'currentColor'); e.setAttribute('stroke-width', '2'); e.setAttribute('stroke-linecap', 'round'); }
  svg.append(body, shackle);
  return svg;
}

// the customer's orientation: turn the part (90° steps or a face down) and lock it; that side stays up in the build
function orientTools(u, p, i, key, s, onChange) {
  const v = () => viewers.get(key);
  const note = el('small', { class: 'muted orient-note' });
  const lockBtn = el('button', { type: 'button', class: 'small lock', 'aria-pressed': 'false' });
  const ruleBtn = el('button', { type: 'button', class: 'small link', text: 'Use the rule book' });
  function paint() {
    const locked = !!s.orientation?.locked;
    lockBtn.replaceChildren(lockIcon(locked), document.createTextNode(locked ? ' Orientation locked' : ' Lock this orientation'));
    lockBtn.classList.toggle('primary', locked); lockBtn.setAttribute('aria-pressed', String(locked));
    note.textContent = locked ? 'This side stays up in the build.'
      : s.custom ? 'Lock it to keep this orientation.'
        : 'Our rule book picked this orientation. Turn and lock it to change it.';
  }
  const turn = (ax) => () => { if (s.orientation?.locked) return; v().turn(ax, 90); };
  const tools = el('div', { class: 'orient', role: 'group', 'aria-label': 'Print orientation', 'data-tour': 'orient' },
    el('button', { type: 'button', class: 'small', text: '⟲ X', title: 'turn 90° about X', onclick: turn('x') }),
    el('button', { type: 'button', class: 'small', text: '⟲ Y', title: 'turn 90° about Y', onclick: turn('y') }),
    el('button', { type: 'button', class: 'small', text: '⟲ Z', title: 'turn 90° about the vertical axis', onclick: turn('z') }),
    el('button', { type: 'button', class: 'small', text: 'Lay a face down', title: 'then click the face that should lie on the plate',
      onclick: () => { if (!s.orientation?.locked) { v().pickFace(true); note.textContent = 'Click the face that should lie on the build plate.'; } } }),
    lockBtn, ruleBtn, note);
  lockBtn.addEventListener('click', () => {
    const R = v().getRotation();
    if (!R) return;                                        // the view is still loading
    if (s.orientation?.locked) { s.orientation = null; s.custom = R; }
    else { s.orientation = { R, locked: true }; }
    paint(); onChange();
  });
  ruleBtn.addEventListener('click', () => {
    s.orientation = null; s.custom = null; v().setRotation((p.materials[s.material] || {}).R); paint(); onChange();
  });
  paint();
  v().ready.then((real) => {
    if (real && real.supported === false) {
      tools.replaceChildren(el('small', { class: 'muted orient-note', text: 'Turning the part needs the 3D view, which this browser cannot show. We print it in the orientation our rule book picks; tell us in the comment if one side must face up.' }));
    }
  });
  return { el: tools, rotated: (R) => { s.custom = R; if (s.orientation?.locked) s.orientation = null; paint(); onChange(); }, paint };
}

// the playground: the whole feedback, no prices
function checkCard(u, p, i) {
  const key = `${u.id}:${i}`;
  const s = { material: 'PA12', finishes: [] };
  const card = el('article', { class: 'part', 'data-part': key });
  const pic = viewerBox(u, p, i, key, s);
  const fb = el('div', {});
  const risk = el('div', { class: 'riskpic' });
  const matSel = el('select', { onchange: () => { s.material = matSel.value; s.finishes = []; viewers.get(key).setMaterial(s.material); bar(); refresh(); } },
    ...Object.keys(MATERIALS).map((m) => el('option', { value: m, text: m })));
  const barBox = el('div', {});
  function bar() { barBox.replaceChildren(finishBar(viewers.get(key), s.material, 'raw', (f) => { s.finishes = f === 'raw' ? [] : f === 'both' ? ['dyeing', 'vapor_smoothing'] : f === 'dyed' ? ['dyeing'] : ['vapor_smoothing']; refresh(); })); }
  function refresh() {
    const rows = issueRows(p, s.material, s.finishes, true);
    const m = p.materials[s.material] || {};
    fb.replaceChildren(el('p', { class: 'muted', text: `Print orientation from the rule book: ${m.up || '?'} faces up, ${m.height_mm || '?'} mm tall.` }), sugList(rows, true));
    risk.replaceChildren(m.image ? el('figure', {}, el('img', { src: imgUrl(u, m.image), alt: `${p.name}: print risks coloured` }),
      el('figcaption', { class: 'muted', text: 'Faces with a print risk in the print orientation are coloured.' })) : '');
  }
  card.append(pic, el('div', { class: 'body' },
    el('div', { class: 'head' }, el('h3', { text: p.name }), i === 0 ? removeBtn(u) : null),
    el('div', { class: 'facts', text: facts(p) + (p.classes.length ? ' · ' + p.classes.join(', ').replace(/_/g, ' ') : '') }),
    el('div', { class: 'opts' }, el('div', {}, el('label', { text: 'Material' }), matSel), el('div', {}, el('label', { text: 'Finish preview' }), barBox)),
    el('div', { class: 'check-cols' }, fb, risk)));
  setTimeout(() => { bar(); refresh(); }, 0);
  return card;
}

// ordering: a compact list
function orderCard(u, p, i) {
  const key = `${u.id}:${i}`;
  if (!lines.has(key)) {
    // "Order again" (v0.5): the settings of the earlier order; its other parts are not ticked
    const pre = u.prefill ? u.prefill[String(i)] : null;
    lines.set(key, { upload_id: u.id, part_index: i, material: 'PA12', finishes: [], qty: Math.max(1, p.qty || 1), goal: 'balanced', holes_critical: false, grouped: false, include: !u.prefill || !!pre,
      ...(pre ? { material: MATERIALS[pre.material] ? pre.material : 'PA12', finishes: pre.finishes || [], qty: pre.qty || 1, goal: pre.goal || 'balanced', holes_critical: !!pre.holes_critical, grouped: !!pre.grouped,
        orientation: pre.orientation && pre.orientation.locked ? pre.orientation : null } : {}),
      critical_dims: [] });
    if (pre && pre.critical_dims) lines.get(key).preDims = pre.critical_dims;
  }
  const s = lines.get(key);
  const card = el('article', { class: 'part', 'data-part': key });
  let ot = null;
  const pic = viewerBox(u, p, i, key, s, true, (R) => { if (ot) { ot.rotated(R); foldSum(); } });
  // the orientation is optional: folded away (the rule book picks one); the tutorial shows it open
  const foldS = el('summary', {});
  const foldSum = () => { foldS.textContent = s.orientation?.locked ? 'Print orientation: locked by you - change' : 'Print orientation: picked by our rule book - change it (optional)'; };
  ot = orientTools(u, p, i, key, s, () => { foldSum(); refreshIssues(); });
  foldSum();
  pic.append(el('details', { class: 'orient-fold', open: MODE === 'tutorial' }, foldS, ot.el));
  const price = el('div', { class: 'price', text: '–', 'data-price': key });
  const matSel = el('select', { id: `m-${key}`, onchange: () => {
    s.material = matSel.value; fixFinishes(); viewers.get(key).setMaterial(s.material); preview();
    if (!s.orientation?.locked && !s.custom) viewers.get(key).setRotation((p.materials[s.material] || {}).R);
    refreshIssues(); scheduleQuote(); } },
    ...Object.keys(MATERIALS).map((m) => el('option', { value: m, text: MATERIALS[m].plain ? `${m} - ${MATERIALS[m].plain}` : m, selected: s.material === m })));
  const finBox = el('div', {}), finNote = el('small', { class: 'muted fin-note' });
  const finChecks = Object.entries(FINISHES).map(([f, d]) => {
    const cb = el('input', { type: 'checkbox', value: f, checked: s.finishes.includes(f), onchange: () => { fixFinishes(); preview(); refreshIssues(); scheduleQuote(); } });
    finBox.append(el('label', { class: 'check', title: d.blurb || '' }, cb, el('span', {}, ` ${d.name}`, d.plain ? el('small', { class: 'muted fin-plain', text: d.plain }) : null)));
    return cb;
  });
  function fixFinishes() {
    const notes = [];
    for (const cb of finChecks) { const a = finishOK(s.material, [cb.value]); cb.disabled = !a.ok; if (!a.ok) { cb.checked = false; notes.push(a.note); } }
    s.finishes = finChecks.filter((c) => c.checked).map((c) => c.value);
    const both = finishOK(s.material, s.finishes);
    if (!both.ok) { finChecks[finChecks.length - 1].checked = false; s.finishes = finChecks.filter((c) => c.checked).map((c) => c.value); notes.push(both.note); }
    finNote.textContent = notes.join(' ');
  }
  function preview() { viewers.get(key).setFinish(previewKey(s.finishes)); }
  const qty = el('input', { type: 'number', min: 1, max: 1000, value: s.qty, id: `q-${key}`, oninput: () => { s.qty = Math.max(1, Math.min(1000, parseInt(qty.value || '1', 10))); scheduleQuote(); } });
  const goal = el('select', { id: `g-${key}`, onchange: () => { s.goal = goal.value; } },
    ...[['balanced', 'Balanced'], ['look', 'Look & feel'], ['accuracy', 'Dimensional accuracy'], ['mechanical', 'Mechanical strength']].map(([v, t]) => el('option', { value: v, text: t, selected: s.goal === v })));
  const holes = el('input', { type: 'checkbox', checked: s.holes_critical, onchange: () => { s.holes_critical = holes.checked; } });
  const grouped = el('input', { type: 'checkbox', checked: s.grouped, onchange: () => { s.grouped = grouped.checked; } });
  // the customer's critical dimensions: measured in QM and part of the report
  const dimsBox = el('div', { class: 'dims' });
  function dimRow(d = { text: '', nominal: '', tol: '' }) {
    const r = { ...d }; s.critical_dims.push(r);
    const row = el('div', { class: 'dimrow' },
      el('input', { type: 'text', placeholder: 'e.g. bore Ø (left hole)', value: r.text, 'aria-label': 'dimension', oninput: (e) => { r.text = e.target.value; } }),
      el('input', { type: 'text', inputmode: 'decimal', placeholder: 'nominal mm', value: r.nominal, 'aria-label': 'nominal (mm)', oninput: (e) => { r.nominal = e.target.value.replace(',', '.'); } }),
      el('input', { type: 'text', inputmode: 'decimal', placeholder: '± tol mm', value: r.tol, 'aria-label': 'tolerance (mm)', oninput: (e) => { r.tol = e.target.value.replace(',', '.'); } }),
      el('button', { type: 'button', class: 'small link', text: 'remove', onclick: () => { s.critical_dims.splice(s.critical_dims.indexOf(r), 1); row.remove(); } }));
    dimsBox.append(row);
  }
  for (const d of (s.preDims || []).splice(0)) dimRow({ text: d.text || '', nominal: d.nominal ?? '', tol: d.tol ?? '' });
  const issues = el('div', { 'data-tour': 'issues' });
  let orientSeq = 0;
  async function refreshIssues() {
    let rows = issueRows(p, s.material, s.finishes, false);
    let verdict = null;
    if (s.orientation?.locked) {
      // the risks in the customer's orientation replace the rule book's orientation-specific ones
      const seq = ++orientSeq;
      try {
        const r = await orientCheck(u, i, s.material, s.orientation.R);
        if (seq !== orientSeq) return;
        const general = rows.filter((x) => !((p.suggestions.material || {})[s.material] || []).includes(x));
        rows = [...r.issues.filter((x) => x.severity !== 'info'), ...general];
        verdict = `${r.verdict} ${r.up.startsWith('tilted') ? 'The part stands tilted' : `Its ${r.up} side faces up`}, ${Math.round(r.height_mm)} mm tall in the build.`;
      } catch (e) { verdict = `Orientation not checked: ${e.message}`; }
    }
    // one tip at a glance (the most important one); the rest folded
    const tip = rows.length ? el('p', { class: 'tip-line' }, el('b', { text: 'Tip: ' }), rows[0].fix || rows[0].title) : null;
    issues.replaceChildren(...(verdict ? [el('p', { class: 'muted orient-verdict', text: `Your orientation: ${verdict}` })] : []), ...(tip ? [tip] : []), rows.length ? el('details', { class: 'sug issues' },
      el('summary', { text: `${rows.length} possible issue${rows.length > 1 ? 's' : ''}` }), sugList(rows, false),
      el('p', { class: 'muted' }, el('small', {}, 'We print the part as uploaded. Details: ', el('a', { href: '/design-check', text: 'Design check' }), '.')))
      : el('p', { class: 'ok-line', text: '✓ No issue expected for this material and finish.' }));
  }
  fixFinishes(); refreshIssues();
  const inc = el('input', { type: 'checkbox', checked: s.include, onchange: () => { s.include = inc.checked; card.classList.toggle('dim', !inc.checked); scheduleQuote(); } });
  if (!s.include) card.classList.add('dim');
  const fbar = el('div', {});
  card.append(pic, el('div', { class: 'body' },
    el('div', { class: 'head' }, el('h3', { text: p.name }), el('div', {}, el('label', { class: 'check' }, inc, ' order this part'), i === 0 ? removeBtn(u) : null)),
    el('div', { class: 'facts', text: facts(p) }),
    el('div', { class: 'opts' },
      el('div', { 'data-tour': 'material' }, el('label', { for: `m-${key}`, text: 'Material' }), matSel),
      el('div', { 'data-tour': 'finish' }, el('label', { text: 'Finish' }), finBox),
      el('div', { 'data-tour': 'qty' }, el('label', { for: `q-${key}`, text: 'Quantity' }), qty),
      el('div', { 'data-tour': 'price' }, el('label', { text: 'Price' }), price)),
    finNote,
    el('details', { class: 'more', 'data-tour': 'more' }, el('summary', { text: 'More options: what matters most, critical dimensions' }),
      el('div', { class: 'opts' },
        el('div', {}, el('label', { for: `g-${key}`, text: 'What matters most' }), goal),
        el('div', {}, el('label', { class: 'check' }, holes, ' Holes / threads critical'), el('label', { class: 'check' }, grouped, ' Keep copies together'))),
      el('p', { class: 'muted' }, el('small', { text: 'Critical dimensions are measured and go into your QM report.' })),
      dimsBox, el('button', { type: 'button', class: 'small', text: '+ critical dimension', onclick: () => dimRow() })),
    issues));
  return card;
}

// ---------------------------------------------------------------- quote, payment and order
const payBox = document.getElementById('pay');
const ksIn = document.getElementById('ks'), ksMsg = document.getElementById('ks-msg');
let ksTimer = null, ksOk = false;
function payment() { const r = document.querySelector('input[name=pm]:checked'); return r ? r.value : 'twint'; }
function syncPay() {
  if (!payBox) return;
  const k = payment() === 'kostenstelle';
  const f = document.getElementById('ks-field');
  if (f) f.hidden = !k;
  scheduleQuote();
}
// the project group (v0.6, when the customer has more than one): its payment and its Kostenstelle
const projectSel = document.getElementById('project');
if (projectSel) projectSel.addEventListener('change', () => {
  const o = projectSel.selectedOptions[0];
  const r = document.querySelector(`input[name=pm][value="${o.dataset.pm === 'kostenstelle' ? 'kostenstelle' : 'twint'}"]`);
  if (r) r.checked = true;
  if (ksIn && o.dataset.ks) ksIn.value = o.dataset.ks;
  syncPay(); if (payment() === 'kostenstelle' && ksIn && ksIn.value.trim()) ksIn.dispatchEvent(new Event('input'));
});
document.querySelectorAll('input[name=pm]').forEach((r) => r.addEventListener('change', () => {
  syncPay(); if (payment() === 'kostenstelle' && ksIn && ksIn.value.trim()) ksIn.dispatchEvent(new Event('input'));
}));
if (ksIn) ksIn.addEventListener('input', () => {
  clearTimeout(ksTimer); ksOk = false; ksMsg.textContent = ''; ksTimer = setTimeout(async () => {
    if (!ksIn.value.trim()) return;
    if (MODE === 'tutorial') {             // the sandbox: no lookup, every number is accepted
      ksOk = true; ksMsg.textContent = `✓ ${ksIn.value.trim()} · (in the tutorial every number is accepted; the real page checks it against ETH's list)`;
      ksMsg.className = 'ok-line'; scheduleQuote(); return;
    }
    try {
      const r = await api(`/api/costcenter?number=${encodeURIComponent(ksIn.value)}`);
      ksOk = r.ok; ksMsg.textContent = r.ok ? `✓ ${r.number} · ${r.name}${r.unit ? ' · ' + r.unit : ''}` : r.error;
      ksMsg.className = r.ok ? 'ok-line' : 'bad-line';
      scheduleQuote();
    } catch (e) { ksMsg.textContent = e.message; }
  }, 400);
});

function activeLines() {
  return [...lines.values()].filter((s) => s.include && uploads.get(s.upload_id)?.status === 'ready')
    .map((s) => ({ ...s, custom: undefined, orientation: s.orientation?.locked ? s.orientation : null,
      critical_dims: s.critical_dims.filter((d) => d.nominal !== '' && d.nominal != null) }));
}
async function orientCheck(u, i, material, R) {
  if (MODE === 'tutorial') return api('/api/tutorial/orient', { json: { material, R } });
  return api(`/api/uploads/${u.id}/part/${i}/orient`, { json: { material, R } });
}
function scheduleQuote() { if (MODE === 'check') return; clearTimeout(quoteTimer); quoteTimer = setTimeout(quote, 250); }
let quoted = false;
async function quote() {
  quoted = false;
  const ls = activeLines();
  sumEl.hidden = !ls.length && !uploads.size;
  placeBtn.disabled = true;
  if (!ls.length) { document.getElementById('sum-total').textContent = '–'; document.getElementById('sum-lines').textContent = 'No part selected.'; return; }
  const seq = ++quoteSeq;
  try {
    const q = await api(MODE === 'tutorial' ? '/api/tutorial/quote' : '/api/quote', { json: { lines: ls, payment_method: payment() } });
    if (seq !== quoteSeq) return;
    errEl.hidden = true;
    ls.forEach((s, k) => { const e = document.querySelector(`[data-price="${s.upload_id}:${s.part_index}"]`); if (e) e.textContent = `CHF ${fmt(q.lines[k].total)}` + (s.qty > 1 ? ` (${fmt(q.lines[k].unit)} each)` : ''); });
    document.getElementById('sum-lines').textContent = `${ls.length} part${ls.length > 1 ? 's' : ''} · order fee CHF ${fmt(q.order_fee)} · net CHF ${fmt(q.net)}`;
    document.getElementById('sum-total').textContent = `CHF ${fmt(q.gross)}`;
    document.getElementById('sum-vat').textContent = q.vat ? `incl. VAT ${(q.vat_rate * 100).toFixed(1)} % (CHF ${fmt(q.vat)})` : 'no VAT (internal Kostenstelle)';
    quoted = true;
    mailQuote(ls, q);
    placeBtn.disabled = (payment() === 'kostenstelle' && !ksOk) || (GUEST && !guestReady());
  } catch (e) {
    if (seq !== quoteSeq) return;
    errEl.textContent = e.message; errEl.hidden = false;
  }
}
// "Email this quote" (v0.5): the quote as a ready email to forward (a supervisor, a colleague)
function mailQuote(ls, q) {
  const a = document.getElementById('mail-quote');
  if (!a || MODE !== 'order') return;
  const rows = ls.map((s, k) => {
    const p = uploads.get(s.upload_id)?.parts?.[s.part_index];
    const fin = s.finishes.length ? `, ${s.finishes.map((f) => FINISHES[f]?.name || f).join(' + ')}` : '';
    return `${s.qty} × ${p ? p.name : 'part'} (${s.material}${fin}): CHF ${fmt(q.lines[k].total)}`;
  });
  const body = `Quote of the 3D print service (HP Multi Jet Fusion), ${new Date().toLocaleDateString('de-CH')}\n\n${rows.join('\n')}\n`
    + `Order fee: CHF ${fmt(q.order_fee)}\nTotal: CHF ${fmt(q.gross)} ${q.vat ? `incl. VAT ${(q.vat_rate * 100).toFixed(1)} %` : '(no VAT: internal Kostenstelle)'}\n`
    + `${q.placeholder ? '(placeholder prices)\n' : ''}\nOrder: ${location.origin}/orders/new\n`;
  a.href = `mailto:?subject=${encodeURIComponent(`3D print quote: CHF ${fmt(q.gross)}`)}&body=${encodeURIComponent(body)}`;
  a.hidden = false;
}
if (placeBtn) placeBtn.addEventListener('click', async () => {
  if (MODE === 'tutorial') { simulateOrder(); return; }
  placeBtn.disabled = true;
  try {
    const r = await api('/api/orders', { json: { lines: activeLines(), payment_method: payment(), cost_center: ksIn ? ksIn.value : '',
      desired_date: document.getElementById('desired').value || null, comment: document.getElementById('comment').value,
      guest: GUEST ? { email: gEmail.value, name: gName.value, code: gCode.value } : undefined,
      group_id: projectSel ? projectSel.value : null } });
    location.href = r.url;
  } catch (e) { errEl.textContent = e.message; errEl.hidden = false; placeBtn.disabled = false; }
});

// ---------------------------------------------------------------- a guest's checkout (v0.5): ETH address + code, TWINT
const GUEST = !!data.guest && MODE === 'order';
const gName = document.getElementById('g-name'), gEmail = document.getElementById('g-email'), gCode = document.getElementById('g-code');
const gSend = document.getElementById('g-send'), gMsg = document.getElementById('g-msg');
function guestReady() { return !!gCode && /^\d{6}$/.test(gCode.value.replace(/\s/g, '')); }
function syncPlace() { if (placeBtn && quoted) placeBtn.disabled = GUEST && !guestReady(); }
if (GUEST && gSend) {
  gSend.addEventListener('click', async () => {
    gMsg.textContent = '';
    if (!gEmail.value.trim() || !gEmail.checkValidity()) { gMsg.textContent = 'Please enter your ETH email address.'; gEmail.focus(); return; }
    gSend.disabled = true;
    try {
      const r = await api('/api/guest/code', { json: { email: gEmail.value, name: gName.value } });
      document.getElementById('g-code-row').hidden = false;
      document.getElementById('g-sent').textContent = `Sent to ${r.shown} - valid ${r.minutes} minutes. Then press Place order.`;
      gSend.textContent = 'Send a new code';
      gCode.focus();
    } catch (e) { gMsg.textContent = e.message; }
    setTimeout(() => { gSend.disabled = false; }, 4000);
  });
  gCode.addEventListener('input', syncPlace);
  gEmail.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); gSend.click(); } });
}

// ---------------------------------------------------------------- the tutorial's simulated order
function simulateOrder() {
  const sim = document.getElementById('sim-order');
  if (!sim) return;
  sim.hidden = false;
  const steps = [...sim.querySelectorAll('ol.steps li')];
  const pm = payment();
  document.getElementById('sim-pay').textContent = pm === 'twint'
    ? 'TWINT: you would now be taken to the TWINT payment page; after paying, the order is accepted and you get an email.'
    : 'Kostenstelle: the number is in ETH\'s list, so the order is accepted at once (and the responsible person gets an information email).';
  let k = 0;
  steps.forEach((li) => li.classList.remove('done', 'now'));
  const t = setInterval(() => {
    steps.forEach((li, j) => { li.classList.toggle('done', j < k); li.classList.toggle('now', j === k); });
    if (++k > steps.length - 1) clearInterval(t);
  }, 700);
  sim.scrollIntoView({ behavior: 'smooth', block: 'start' });
  document.dispatchEvent(new CustomEvent('tutorial:placed'));
}

// ---------------------------------------------------------------- drop zone
const drop = document.getElementById('drop'), input = document.getElementById('file');
if (MODE === 'tutorial') {
  const load = () => {
    if (uploads.has('sample')) return;
    track({ id: 'sample', name: 'sample_bracket.stl', status: 'ready', parts: [data.sample], glb: () => '/static/tutorial/sample.glb' });
    if (sumEl) sumEl.hidden = false;
    document.dispatchEvent(new CustomEvent('tutorial:loaded'));
  };
  document.getElementById('load-sample').addEventListener('click', load);
  document.addEventListener('tutorial:load', load);
  document.addEventListener('tutorial:place', simulateOrder);
  input.disabled = true;
}
const take = (files) => { if (sumEl) sumEl.hidden = false; [...files].forEach(uploadFile); };
// Remove all: the page's uploads that are not in an order
const clearBtn = document.getElementById('clear-all');
if (clearBtn) clearBtn.addEventListener('click', async () => {
  if (!uploads.size || !confirm('Remove all parts from this page?')) return;
  try { await api('/api/uploads/clear', { json: { purpose: MODE === 'check' ? 'check' : 'order' } }); } catch (e) { errEl && (errEl.textContent = e.message, errEl.hidden = false); return; }
  for (const k of [...viewers.keys()]) { viewers.get(k)?.dispose(); viewers.delete(k); }
  for (const id of uploads.keys()) removed.add(id);
  uploads.clear(); lines.clear(); partsEl.replaceChildren(); updateCount(); scheduleQuote();
});
// Design check -> order: the checked parts move to the order page
const toOrder = document.getElementById('to-order');
if (toOrder) toOrder.addEventListener('click', async () => {
  try { await api('/api/uploads/to-order', { method: 'POST' }); } catch (e) { /* the order page is empty then */ }
  location.href = '/orders/new';
});
// files dropped anywhere on the page count (a drop beside the zone would make the browser open the file instead)
const hasFiles = (e) => e.dataTransfer && [...(e.dataTransfer.types || [])].includes('Files');
for (const t of ['dragenter', 'dragover']) window.addEventListener(t, (e) => { if (hasFiles(e)) { e.preventDefault(); drop.classList.add('over'); } });
window.addEventListener('dragleave', (e) => { if (!e.relatedTarget) drop.classList.remove('over'); });
window.addEventListener('drop', (e) => { if (!hasFiles(e)) return; e.preventDefault(); drop.classList.remove('over'); if (MODE !== 'tutorial') take(e.dataTransfer.files); });
drop.addEventListener('keydown', (e) => { if (MODE !== 'tutorial' && (e.key === 'Enter' || e.key === ' ')) { e.preventDefault(); input.click(); } });
input.addEventListener('change', () => { take(input.files); input.value = ''; });
for (const id of data.uploads || []) poll(id);
if ((data.uploads || []).length && sumEl) sumEl.hidden = false;
syncPay();
if (ksIn && ksIn.value.trim() && payment() === 'kostenstelle') ksIn.dispatchEvent(new Event('input'));   // a prefilled number
