/* knapsack: "Rate / flag this run" in the Result step. A small dialog stores a rating 1-5, reasons and a comment as
   learning data on this computer at once (POST /api/job/<id>/flag -> knapsack_learn.flag_run; no network). When a
   collection server is set up for this install (GET /api/share/status: configured) the dialog also offers to send
   the run to the knapsack team: it says plainly what is sent, and only a ticked consent box sends it (knapsack_share;
   offline the submission waits in the outbox and is retried). The hook into the step flow is setFlagJob(id, summary)
   from app.js showResult (and after a saved layout edit) and the #flag-btn button of the Result step's review card,
   next to Edit layout; the dialog builds its own markup. */
import { $, esc, api, fmt } from './util.js';

const REASONS = {
  orientation: 'Bad orientation', density: 'Bad packing density', too_close: 'Parts too close',
  thermal: 'Thermal / fused-area problem', grouping: 'Grouping wrong', slow: 'Run too slow', other: 'Other',
};
const WORD = ['', 'poor', 'below expectations', 'acceptable', 'good', 'excellent'];
let cur = null;                 // { id, s }: the result shown in the Result step
const saved = new Map();        // app job id -> { rating, reasons, shared }: what this session saved
let dlg = null, SH = null, form = null, pollT = null;

/* the Result step shows job id with summary s (app.js showResult) */
export function setFlagJob(id, s) {
  cur = id ? { id, s } : null;
  syncButton();
  if (id && !saved.has(id)) {                           // after a page reload: the rating the server kept for this run
    api(`/api/job/${encodeURIComponent(id)}/flag`).then((d) => {
      const f = d && d.flag;
      if (!f || saved.has(id)) return;
      saved.set(id, { rating: f.rating || 0, reasons: Array.isArray(f.reasons) ? f.reasons : [], shared: !!f.shared });
      if (cur && cur.id === id) syncButton();
    }).catch(() => {});
  }
}

function syncButton() {
  const b = $('flag-btn');
  if (!b) return;
  b.hidden = !cur;
  const d = cur && saved.get(cur.id);
  b.textContent = d ? `Rated${d.rating ? ` ${'★'.repeat(d.rating)}` : ''}${d.reasons.length ? ' · flagged' : ''} – change` : 'Rate / flag this run';
  b.title = d ? 'saved as learning data – open to change your rating' : 'rate this packing and flag what is wrong: it is saved as learning data on this computer';
}

function build() {
  dlg = document.createElement('dialog');
  dlg.id = 'flag-dlg';
  dlg.setAttribute('aria-labelledby', 'flag-title');
  dlg.innerHTML = `
    <div class="row between"><h2 id="flag-title">Rate this run</h2><button type="button" id="flag-close" class="ghost">close</button></div>
    <p id="flag-meta" class="muted small"></p>
    <div id="flag-form">
      <section><h3 id="flag-q">How good is this packing?</h3>
        <p id="flag-edited" class="muted small hidden">You rate the layout the packer made, before your edits by hand: the learning data keeps the run as it was packed.</p>
        <div class="row"><span class="lstars" role="radiogroup" aria-label="rating" id="flag-stars">${[1, 2, 3, 4, 5].map((n) =>
          `<button type="button" data-n="${n}" role="radio" aria-checked="false" title="${n} – ${WORD[n]} (key ${n})">★</button>`).join('')}</span>
          <span id="flag-word" class="muted small"></span></div></section>
      <section><h3>What is wrong? <span class="muted small">optional</span></h3>
        <div class="chips" id="flag-reasons">${Object.entries(REASONS).map(([k, t]) =>
          `<button type="button" class="tagchip" data-r="${k}" aria-pressed="false">${esc(t)}</button>`).join('')}</div></section>
      <section><label for="flag-comment">Comment <span class="muted">(optional)</span></label>
        <textarea id="flag-comment" maxlength="1000" rows="3" placeholder="what should the packer have done differently?"></textarea></section>
      <section id="flag-share" class="flag-share hidden">
        <p class="small"><b>Share with the knapsack team?</b> If you tick the box, this is sent to the knapsack team to improve the packing algorithm:</p>
        <ul id="flag-what" class="small"></ul>
        <label class="check top"><input type="checkbox" id="flag-consent"><span><b>Yes, send this run to the knapsack team</b><br>
          <span class="muted" id="flag-server"></span></span></label>
      </section>
      <p id="flag-local" class="muted small">Save stores it on this computer as learning data. Nothing is sent.</p>
      <div class="row end flag-btns flag-foot"><p id="flag-err" class="bad small" role="alert"></p><button type="button" class="ghost" id="flag-cancel">Cancel</button>
        <button type="button" class="primary" id="flag-save">Save</button></div>
    </div>
    <div id="flag-done" class="hidden"><p id="flag-msg"></p><p id="flag-share-msg" class="small"></p>
      <div class="row end flag-btns"><button type="button" class="primary" id="flag-ok">Close</button></div></div>`;
  document.body.appendChild(dlg);
  const close = () => dlg.close();
  $('flag-close').onclick = close; $('flag-cancel').onclick = close; $('flag-ok').onclick = close;
  dlg.addEventListener('close', () => { clearTimeout(pollT); syncButton(); });
  $('flag-stars').addEventListener('click', (e) => { const b = e.target.closest('[data-n]'); if (b) setRating(+b.dataset.n); });
  $('flag-reasons').addEventListener('click', (e) => {
    const b = e.target.closest('[data-r]');
    if (!b) return;
    form.reasons.has(b.dataset.r) ? form.reasons.delete(b.dataset.r) : form.reasons.add(b.dataset.r);
    paint();
  });
  $('flag-consent').onchange = paint;
  $('flag-comment').addEventListener('input', () => { if ($('flag-comment').value.trim()) $('flag-err').textContent = ''; });
  $('flag-save').onclick = save;
  dlg.addEventListener('keydown', (e) => {               // 1-5 rate, outside the comment field
    if (e.target.tagName === 'TEXTAREA' || e.target.tagName === 'INPUT' || e.ctrlKey || e.metaKey || e.altKey) return;
    if (/^[1-5]$/.test(e.key) && !$('flag-form').classList.contains('hidden')) { setRating(+e.key); e.preventDefault(); }
  });
}

function setRating(n) { form.rating = form.rating === n ? 0 : n; paint(); }

function paint() {
  document.querySelectorAll('#flag-stars [data-n]').forEach((b) => {
    const n = +b.dataset.n;
    b.classList.toggle('on', n <= form.rating);
    b.setAttribute('aria-checked', String(n === form.rating));
  });
  $('flag-word').textContent = form.rating ? `${form.rating} of 5 – ${WORD[form.rating]}` : 'no rating';
  document.querySelectorAll('#flag-reasons [data-r]').forEach((b) => {
    b.classList.toggle('on', form.reasons.has(b.dataset.r));
    b.setAttribute('aria-pressed', String(form.reasons.has(b.dataset.r)));
  });
  const send = !!(SH?.configured && $('flag-consent').checked);
  $('flag-local').textContent = send ? 'Save stores it on this computer as learning data and sends it to the knapsack team.'
    : 'Save stores it on this computer as learning data. Nothing is sent.';
  if (form.rating || form.reasons.size || $('flag-comment').value.trim()) $('flag-err').textContent = '';
  $('flag-save').textContent = send ? 'Save and send' : 'Save';
}

export async function openFlag() {
  if (!cur) return;
  if (!dlg) build();
  const s = cur.s || {}, prev = saved.get(cur.id);
  form = { rating: prev?.rating || 0, reasons: new Set(prev?.reasons || []) };
  $('flag-comment').value = '';
  $('flag-consent').checked = false;                    // consent is asked every time, never remembered
  $('flag-err').textContent = '';
  $('flag-form').classList.remove('hidden'); $('flag-done').classList.add('hidden');
  $('flag-meta').textContent = `${s.placed ?? '–'}/${s.requested ?? '–'} parts placed · height ${fmt(s.used_height_mm, 0)} mm`
    + ` · density ${fmt(100 * (s.density?.used ?? s.fill_ratio ?? NaN), 1)} %${s.manual_edits?.n_moves ? ' · layout edited by hand' : ''} · job ${cur.id}`;
  // a saved edit: the rating is stored for the packer's layout (knapsack_learn.flag_run on the logged run), say so
  const edited = !!s.manual_edits?.n_moves;
  $('flag-q').textContent = edited ? 'How good is the packer\'s layout?' : 'How good is this packing?';
  $('flag-edited').classList.toggle('hidden', !edited);
  $('flag-share').classList.add('hidden');
  paint();
  dlg.showModal();
  try { SH = await api('/api/share/status'); } catch { SH = null; }
  if (SH?.configured) {
    $('flag-what').innerHTML = (SH.what_is_sent || []).map((w) => `<li>${esc(w)}</li>`).join('');
    $('flag-server').textContent = `to ${SH.server || 'the collection server'}${SH.waiting ? ` · ${SH.waiting} earlier submission${SH.waiting > 1 ? 's' : ''} waiting to be sent` : ''}`;
    $('flag-share').classList.remove('hidden');
  }
  paint();
}

async function save() {
  const comment = $('flag-comment').value.trim();
  const send = !!(SH?.configured && $('flag-consent').checked);
  if (!form.rating && !form.reasons.size && !comment) {
    $('flag-err').textContent = 'Pick a rating, a reason or write a comment.';
    return;
  }
  $('flag-err').textContent = '';
  const btn = $('flag-save');
  btn.disabled = true;
  try {
    const d = await api(`/api/job/${encodeURIComponent(cur.id)}/flag`, {
      body: { rating: form.rating || null, reasons: [...form.reasons], comment, share: send, consent: send },
    });
    saved.set(cur.id, { rating: form.rating, reasons: [...form.reasons], shared: send });
    $('flag-form').classList.add('hidden'); $('flag-done').classList.remove('hidden');
    $('flag-msg').innerHTML = `<b class="ok">✓ Saved</b> on this computer as learning data${form.rating ? ` (${form.rating} of 5)` : ''}. Thank you.`;
    shareMsg(d.share);
    if (d.share?.state === 'queued') watch(d.share.submission, 0);
    $('flag-ok').focus();
  } catch (e) {
    $('flag-err').textContent = `⚠ ${e.message}`;
  }
  btn.disabled = false;
}

function shareMsg(sh, extra = '') {
  const el = $('flag-share-msg');
  const t = {
    local: '', off: '', no_consent: 'Not sent: the consent box was not ticked.',
    queued: 'Sending to the knapsack team …', sent: '<b class="ok">✓ Sent</b> to the knapsack team.',
    nothing: 'Already sent earlier – nothing new to send.',
    retry: `Not sent yet${extra ? ` (${esc(extra)})` : ''}. knapsack keeps it in its outbox and tries again automatically.`,
    rejected: `The collection server refused it${extra ? `: ${esc(extra)}` : ''}.`,
    error: `Not sent: ${esc(sh?.error || extra || 'unknown error')}`,
  };
  el.innerHTML = t[sh?.state] ?? '';
}

/* follow a queued submission until it is sent, waits for a retry, or was refused (about 20 s) */
async function watch(sid, n) {
  clearTimeout(pollT);
  if (!dlg.open || n > 14) return;
  let st = null;
  try { st = await api('/api/share/status'); } catch { /* the next look */ }
  const box = (st?.outbox || []).find((m) => m.id === sid);
  if (st && !box) return shareMsg({ state: 'sent' });
  if (box?.state === 'rejected') return shareMsg({ state: 'rejected' }, box.last_error);
  if (box?.attempts > 0 && box?.last_error) return shareMsg({ state: 'retry' }, box.last_error);
  pollT = setTimeout(() => watch(sid, n + 1), 1500);
}

document.addEventListener('click', (e) => { if (e.target.closest('#flag-btn')) openFlag(); });
