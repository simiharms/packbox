// New order: upload, analysis status, design suggestions per material / finish, live quote, place the order.
// Every text from the server or the user goes through textContent (no HTML injection).
import { api, csrf } from './portal.js';

const data = JSON.parse(document.getElementById('order-data').textContent);
const MATRIX = data.matrix, MATERIALS = data.materials, FINISHES = data.finishes;
const partsEl = document.getElementById('parts');
const sumEl = document.getElementById('sum');
const errEl = document.getElementById('err');
const placeBtn = document.getElementById('place');
const uploads = new Map();        // id -> upload json
const lines = new Map();          // `${upload}:${index}` -> settings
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

function combo(fin) { return fin.length === 2 ? 'both' : fin[0]; }
function finishOK(mat, fin) { if (!fin.length) return { ok: true, note: '' }; return MATRIX[mat]?.[combo(fin)] || { ok: false, note: 'not offered' }; }

// ---------------------------------------------------------------- upload
async function uploadFile(f) {
  const card = el('div', { class: 'part' }, el('div', { class: 'pic' }, el('span', { class: 'muted', text: 'uploading…' })),
    el('div', { class: 'body' }, el('h3', { text: f.name }), el('progress', {})));
  partsEl.append(card);
  const fd = new FormData(); fd.append('file', f);
  try {
    const r = await fetch('/api/uploads', { method: 'POST', body: fd, headers: { 'X-CSRF-Token': csrf(), Accept: 'application/json' }, credentials: 'same-origin' });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || r.statusText);
    card.remove();
    track(d);
  } catch (e) {
    card.querySelector('.body').replaceChildren(el('h3', { text: f.name }), el('div', { class: 'note bad', text: `Not uploaded: ${e.message}` }));
    setTimeout(() => card.remove(), 12000);
  }
}

function track(u) {
  uploads.set(u.id, u);
  render(u);
  if (u.status === 'pending' || u.status === 'analysing') setTimeout(() => poll(u.id), 1500);
}

async function poll(id) {
  try { const u = await api(`/api/uploads/${id}`); track(u); } catch (e) { setTimeout(() => poll(id), 4000); }
}

// ---------------------------------------------------------------- part cards
function render(u) {
  let box = document.getElementById(`up-${u.id}`);
  if (!box) { box = el('section', { id: `up-${u.id}` }); partsEl.append(box); }
  box.replaceChildren();
  if (u.status !== 'ready') {
    const msg = u.status === 'failed' ? el('div', { class: 'note bad', text: u.error || 'The file could not be read.' })
      : el('div', {}, el('p', { class: 'muted', text: 'Analysing with knapsack’s rule book (size, walls, holes, cavities, orientation)… this takes a few seconds per part.' }), el('progress', {}));
    box.append(el('div', { class: 'part' }, el('div', { class: 'pic' }, el('span', { class: 'muted', text: u.status === 'failed' ? '✕' : '…' })),
      el('div', { class: 'body' }, el('div', { class: 'head' }, el('h3', { text: u.name }), removeBtn(u)), msg)));
    return;
  }
  u.parts.forEach((p, i) => box.append(partCard(u, p, i)));
  scheduleQuote();
}

function removeBtn(u) {
  return el('button', { class: 'small link', type: 'button', text: 'Remove', onclick: async () => {
    try { await api(`/api/uploads/${u.id}`, { method: 'DELETE' }); } catch (e) { /* already gone */ }
    uploads.delete(u.id); [...lines.keys()].filter((k) => k.startsWith(`${u.id}:`)).forEach((k) => lines.delete(k));
    document.getElementById(`up-${u.id}`)?.remove(); scheduleQuote();
  } });
}

function partCard(u, p, i) {
  const key = `${u.id}:${i}`;
  if (!lines.has(key)) lines.set(key, { upload_id: u.id, part_index: i, material: 'PA12', finishes: [], qty: Math.max(1, p.qty || 1), goal: 'balanced', holes_critical: false, grouped: false, include: true });
  const s = lines.get(key);
  const card = el('article', { class: 'part' + (p.blocking && p.blocking.length ? ' blocked' : ''), 'data-part': key });
  const img = el('img', { alt: `${p.name} in the print orientation for ${s.material}, print risks coloured` });
  const pic = el('div', { class: 'pic' }, img);
  const setImg = () => { const m = p.materials[s.material] || {}; if (m.image) img.src = `/api/uploads/${u.id}/image/${m.image}`; };
  setImg();
  const dims = (p.dims || []).map((x) => Math.round(x)).join(' × ');
  const facts = `${dims} mm · ${p.volume_cm3 != null ? p.volume_cm3.toFixed(1) + ' cm³' : 'volume unknown'}${p.volume_estimated ? ' (estimated)' : ''}` +
    (p.classes.length ? ' · ' + p.classes.join(', ').replace(/_/g, ' ') : '') + (p.holes ? ` · ${p.holes} hole(s)` : '');
  const price = el('div', { class: 'price', text: '–', 'data-price': key });
  // options
  const matSel = el('select', { id: `m-${key}`, onchange: () => { s.material = matSel.value; fixFinishes(); setImg(); refreshSug(); scheduleQuote(); } },
    ...Object.keys(MATERIALS).map((m) => el('option', { value: m, text: `${m}`, selected: s.material === m })));
  const finBox = el('div', {});
  const finNote = el('small', { class: 'muted' });
  const finChecks = Object.entries(FINISHES).map(([f, d]) => {
    const cb = el('input', { type: 'checkbox', value: f, checked: s.finishes.includes(f), onchange: () => {
      s.finishes = finChecks.filter((c) => c.checked).map((c) => c.value); fixFinishes(); refreshSug(); scheduleQuote(); } });
    finBox.append(el('label', { class: 'check' }, cb, ` ${d.name}`));
    return cb;
  });
  function fixFinishes() {
    // a finish that does not go with the material is unticked and disabled, with the reason
    const notes = [];
    for (const cb of finChecks) {
      const alone = finishOK(s.material, [cb.value]);
      cb.disabled = !alone.ok;
      if (!alone.ok && cb.checked) { cb.checked = false; }
      if (!alone.ok) notes.push(alone.note);
    }
    s.finishes = finChecks.filter((c) => c.checked).map((c) => c.value);
    const both = finishOK(s.material, s.finishes);
    if (!both.ok) { finChecks[finChecks.length - 1].checked = false; s.finishes = finChecks.filter((c) => c.checked).map((c) => c.value); notes.push(both.note); }
    else if (s.finishes.length) notes.push(both.note);
    finNote.textContent = notes.join(' ');
  }
  const qty = el('input', { type: 'number', min: 1, max: 1000, value: s.qty, id: `q-${key}`, oninput: () => { s.qty = Math.max(1, Math.min(1000, parseInt(qty.value || '1', 10))); scheduleQuote(); } });
  const goal = el('select', { id: `g-${key}`, onchange: () => { s.goal = goal.value; } },
    ...[['balanced', 'Balanced'], ['look', 'Look & feel'], ['accuracy', 'Dimensional accuracy'], ['mechanical', 'Mechanical strength']]
      .map(([v, t]) => el('option', { value: v, text: t, selected: s.goal === v })));
  const holes = el('input', { type: 'checkbox', checked: s.holes_critical, onchange: () => { s.holes_critical = holes.checked; } });
  const grouped = el('input', { type: 'checkbox', checked: s.grouped, onchange: () => { s.grouped = grouped.checked; } });
  const sugBox = el('div', {});
  function refreshSug() {
    const sug = p.suggestions || {};
    const rows = [...(sug.general || []), ...((sug.material || {})[s.material] || []), ...s.finishes.flatMap((f) => (sug.finish || {})[f] || [])];
    const order = { block: 0, warn: 1, info: 2 };
    rows.sort((a, b) => order[a.severity] - order[b.severity]);
    const nw = rows.filter((r) => r.severity === 'warn').length, nb = rows.filter((r) => r.severity === 'block').length;
    const det = el('details', { class: 'sug', open: nb > 0 || nw > 0 ? true : false },
      el('summary', { text: `Design suggestions for ${s.material}${s.finishes.length ? ' + ' + s.finishes.map((f) => FINISHES[f].name.toLowerCase()).join(' + ') : ''}: ` +
        (nb ? `${nb} blocking, ` : '') + `${nw} warning${nw === 1 ? '' : 's'}, ${rows.length - nw - nb} note${rows.length - nw - nb === 1 ? '' : 's'}` }),
      el('ul', { class: 'sugs' }, ...rows.map((r) => el('li', { class: r.severity },
        el('span', { class: 't', text: r.title }), r.severity === 'block' ? el('span', { class: 'chip bad', text: ' needs a manual check' }) : null,
        ` — ${r.what}`, el('span', { class: 'fix', text: r.fix }),
        el('span', { class: 'src', text: [r.rule, r.source].filter(Boolean).join(' · ') + (r.basis !== 'HP' && !(r.source || '').includes(r.basis) ? ` (${r.basis})` : '') })))));
    const m = p.materials[s.material] || {};
    if (m.up) det.append(el('p', { class: 'legend-risk', text: `Print orientation from the rule book: ${m.up} faces up, ${m.height_mm} mm tall in the build. The picture colours faces with a print risk in that orientation.` }));
    sugBox.replaceChildren(det);
  }
  fixFinishes(); refreshSug();
  const inc = el('input', { type: 'checkbox', checked: s.include, onchange: () => { s.include = inc.checked; card.classList.toggle('dim', !inc.checked); scheduleQuote(); } });
  card.append(pic, el('div', { class: 'body' },
    el('div', { class: 'head' }, el('h3', { text: p.name }), el('div', {}, el('label', { class: 'check' }, inc, ' order this part'), i === 0 ? removeBtn(u) : null)),
    el('div', { class: 'facts', text: facts }),
    !p.fits ? el('div', { class: 'note bad', text: 'This part does not fit the build volume as it is - see below.' }) : null,
    el('div', { class: 'opts' },
      el('div', {}, el('label', { for: `m-${key}`, text: 'Material' }), matSel),
      el('div', {}, el('label', { text: 'Finish' }), finBox),
      el('div', {}, el('label', { for: `q-${key}`, text: 'Quantity' }), qty),
      el('div', {}, el('label', { for: `g-${key}`, text: 'What matters most' }), goal),
      el('div', {}, el('label', { class: 'check' }, holes, ' Holes / threads critical'), el('label', { class: 'check' }, grouped, ' Keep copies together')),
      el('div', {}, el('label', { text: 'Price' }), price)),
    finNote, sugBox));
  return card;
}

// ---------------------------------------------------------------- quote and order
function activeLines() { return [...lines.values()].filter((s) => s.include && uploads.get(s.upload_id)?.status === 'ready'); }
function scheduleQuote() { clearTimeout(quoteTimer); quoteTimer = setTimeout(quote, 250); }

async function quote() {
  const ls = activeLines();
  sumEl.hidden = !ls.length && !uploads.size;
  placeBtn.disabled = true;
  if (!ls.length) { document.getElementById('sum-total').textContent = '–'; document.getElementById('sum-lines').textContent = 'No part selected.'; return; }
  const seq = ++quoteSeq;
  try {
    const q = await api('/api/quote', { json: { lines: ls } });
    if (seq !== quoteSeq) return;
    errEl.hidden = true;
    ls.forEach((s, k) => { const e = document.querySelector(`[data-price="${s.upload_id}:${s.part_index}"]`); if (e) e.textContent = `CHF ${fmt(q.lines[k].total)} (${fmt(q.lines[k].unit)} each)`; });
    document.getElementById('sum-lines').textContent = `${ls.length} part${ls.length > 1 ? 's' : ''} · order fee CHF ${fmt(q.order_fee)} · net CHF ${fmt(q.net)}`;
    document.getElementById('sum-total').textContent = `CHF ${fmt(q.gross)}`;
    document.getElementById('sum-vat').textContent = q.vat ? `incl. VAT ${(q.vat_rate * 100).toFixed(1)} % (CHF ${fmt(q.vat)})` : 'no VAT (internal Kostenstelle)';
    placeBtn.disabled = false;
  } catch (e) {
    if (seq !== quoteSeq) return;
    errEl.textContent = e.message; errEl.hidden = false;
  }
}

placeBtn.addEventListener('click', async () => {
  placeBtn.disabled = true;
  try {
    const r = await api('/api/orders', { json: { lines: activeLines(), desired_date: document.getElementById('desired').value || null, comment: document.getElementById('comment').value } });
    location.href = r.url;
  } catch (e) { errEl.textContent = e.message; errEl.hidden = false; placeBtn.disabled = false; }
});

// ---------------------------------------------------------------- drop zone
const drop = document.getElementById('drop'), input = document.getElementById('file');
const take = (files) => { sumEl.hidden = false; [...files].forEach(uploadFile); };
drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('over'); });
drop.addEventListener('dragleave', () => drop.classList.remove('over'));
drop.addEventListener('drop', (e) => { e.preventDefault(); drop.classList.remove('over'); take(e.dataTransfer.files); });
drop.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); } });
input.addEventListener('change', () => { take(input.files); input.value = ''; });
for (const id of data.uploads) poll(id);
if (data.uploads.length) sumEl.hidden = false;
