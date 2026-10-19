/* the Learning view (menu > Learning): learning data and learned weights for the orientation and packing rules,
   apart from the step flow (knapsack_learn, /api/learn/...). Three tabs:
   - Label orientations: two candidate orientations of one logged part side by side; A / B better, equal, both bad,
     optional defect tags and a note. Keys A B E X S, arrows, 1-4 views, F fit. "Label the current parts" records the
     parts of step 1 without packing.
   - Print feedback: the logged builds, newest first; per copy OK / defects and a note, per build a 1-5 rating.
   - Model: data counts, Train (log, agreement of the rule book vs the learned model), the learned multipliers
     (bounded 0.5-2x the rule-book weights), the switch "Use learned weights in packing" and the data export. */
import { Viewer, THREE } from './viewer.js';
import { $, store, esc, api, fmt, penaltyWord } from './util.js';
import { openTraining } from './training.js';

let CFG = null, ctx = null, tab = store.get('learnTab', 'label'), ST = null;
let views = null, curView = 'iso', queue = [], cur = null, focusJob = null, labelling = false, fetching = null;
const skipped = new Set(), picked = new Set();
let jobs = [], jobSel = null, job = null, edits = {}, buildEdit = null, lastTrain = null, actMsg = '';

export const DEFECT_LABEL = { stair: 'stair-stepping', rough_top: 'rough top surface', first_layer: 'first layers / down-skin',
  bleed: 'thermal bleed', warpage: 'warpage', sinks: 'sink marks', porosity: 'porosity', small_features: 'small features lost',
  holes: 'holes out of round', tiger: 'tiger stripes', surface_colour: 'surface colour', dimensions: 'dimensions off',
  elephant_skin: 'elephant skin', other: 'other' };
const BUILD_DEFECT_LABEL = { warpage: 'warpage', thermal_lines: 'thermal lines', rough_tops: 'rough tops', elephant_skin: 'elephant skin',
  colour: 'colour variation', porosity: 'porosity', other: 'other' };
const TERM_SHORT = { stair: 'stair-stepping', top: 'small top areas', last: 'small last layer', first: 'small first layer',
  xsec: 'cross-section changes', bleed: 'thermal bleed', height: 'height', warp: 'flat & thin (warpage)', long: 'thin & long',
  longy: 'long along Y', cyl: 'holes vertical', smallup: 'small features down', thinwall: 'thin walls', ribs: 'ribs face down',
  hollow: 'hollow parts', dense: 'dense parts', tiger: 'tiger stripes', matsurf: 'material faces',
  quality: 'orientation quality', jumps: 'fused-area jumps', homog: 'homogeneous fill', center: 'centre', low: 'low position', group: 'grouping' };
const BUILD_TERM_LABEL = { height: 'build height', quality: 'orientation quality', jumps: 'fused-area jumps', homog: 'homogeneous fill',
  center: 'sensitive parts centred', low: 'sensitive parts low', group: 'grouped copies' };
const WIN_TXT = { a: 'A is better', b: 'B is better', tie: 'equal', both_bad: 'both bad' };
const label = (map, k) => map[k] || String(k).replace(/_/g, ' ');
const ruleOf = (k) => CFG.rulebook.term_rule?.[k] || '';
const ruleTitle = (rid) => (CFG.rulebook.rules.find((r) => r.id === rid) || {}).title || '';
const pairKey = (p) => `${p.job}|${p.part}|${Math.min(p.ia, p.ib)}|${Math.max(p.ia, p.ib)}`;
const when = (t) => (t ? String(t).replace('T', ' ').slice(0, 16) : '');
const pct = (v) => (v === null || v === undefined ? '–' : `${Math.round(100 * v)} %`);

/* ctx: { buildSettings(), partsCount(), classLabel(c), openRules(tab, id), onStatus(status) } */
export function initLearn(cfg, context) {
  CFG = cfg; ctx = context;
  document.querySelectorAll('#learn-tabs button').forEach((b) => (b.onclick = () => show(b.dataset.tab)));
  $('learn-close').onclick = () => $('learn-dlg').close();
  $('lb-log').onclick = logParts;
  document.querySelectorAll('#lb-pair [data-win]').forEach((b) => (b.onclick = () => labelPair(b.dataset.win)));
  $('lb-skip').onclick = skip;
  document.querySelectorAll('#lb-views [data-view]').forEach((b) => (b.onclick = () => setViews(b.dataset.view)));
  $('lb-fit').onclick = () => views && Object.values(views).forEach((v) => v.fit());
  document.addEventListener('keydown', onKey);         // focus may sit on the dialog, a button or the page
  $('fb-job').addEventListener('click', onFeedbackClick);
  $('fb-job').addEventListener('input', onFeedbackInput);
  $('fb-job').addEventListener('mouseover', (e) => highlight(e.target.closest('[data-k], [data-part-card]')));
  $('fb-job').addEventListener('mouseleave', () => highlight(null));
  $('md-body').addEventListener('click', onModelClick);
  $('md-body').addEventListener('change', (e) => { if (e.target.id === 'md-active') activate(e.target.checked); });
  $('learn-dlg').addEventListener('close', hideTip);
  refreshStatus().catch(() => { /* the badge waits for the first opening */ });
}

export function openLearn(which) {
  if (which) tab = which;
  if (!$('learn-dlg').open) $('learn-dlg').showModal();
  show(tab);
  refreshStatus().catch((e) => ($('learn-meta').textContent = `⚠ ${e.message}`));
}

function show(t) {
  tab = ['label', 'feedback', 'model'].includes(t) ? t : 'label';
  store.set('learnTab', tab);
  document.querySelectorAll('#learn-tabs button').forEach((b) => b.classList.toggle('on', b.dataset.tab === tab));
  document.querySelectorAll('#learn-dlg .ltab').forEach((s) => s.classList.toggle('hidden', s.dataset.ltab !== tab));
  hideTip();
  if (tab === 'label') {
    ensureViews();
    renderPartsHint();
    if (!cur) nextPair();
    else Object.values(views).forEach((v) => v.resize());
  } else if (tab === 'feedback') loadJobs();
  else renderModel();
}

async function refreshStatus() {
  ST = await api('/api/learn/status');
  const m = ST.model;
  $('learn-meta').innerHTML = `kept apart from packing · ${ST.active && m ? `<b class="ok">learned weights v${m.version} in use</b>` : 'packing uses the rule-book weights'}`
    + ` · data folder <span class="mono" title="${esc(ST.dir)}">${esc(ST.dir)}</span>`;
  renderCount();
  ctx.onStatus?.(ST);
  return ST;
}

/* ================================================================== a) orientation pairs */
function renderCount() {
  if (!ST) return;
  const n = ST.pairs_train, need = ST.min_pairs, all = ST.labels.orient_pair || 0;
  const left = Math.max(0, need - n);
  $('lb-count').innerHTML = `<div><b>${all}</b> orientation label${all === 1 ? '' : 's'} · <b>${n}</b> of ${need} decisive pairs for training`
    + `${left ? ` · <b>${left}</b> still needed` : ' · <span class="ok">enough to train (Model)</span>'}`
    + `<span class="muted"> (${ST.pairs_decisive} A / B labels${ST.pairs_print ? `, ${ST.pairs_print} from print feedback` : ''}; equal and both bad are kept but do not train)</span></div>`
    + `<div class="meter" role="meter" aria-label="pairs for training" aria-valuemin="0" aria-valuemax="${need}" aria-valuenow="${Math.min(n, need)}"><i style="width:${Math.min(100, (100 * n) / need).toFixed(1)}%"></i></div>`;
}

function renderPartsHint() {
  const n = ctx.partsCount();
  $('lb-parts-hint').textContent = n ? `${n} part${n === 1 ? '' : 's'} in step 1` : 'no parts in step 1';
  $('lb-log').disabled = !n;
}

function ensureViews() {
  if (views) return;
  const o = { ortho: store.get('ortho', true), edges: store.get('edges', true), ao: store.get('ao', true), axesSize: 64, topPad: 14, botPad: 10, hoverHighlight: false };
  views = { a: new Viewer($('lv-a'), { ...o }), b: new Viewer($('lv-b'), { ...o }) };
  /* the views turn together: a drag in one turns the other the same way (each keeps its own zoom) */
  const follow = { side: null, until: 0 };
  for (const [s, v] of Object.entries(views)) {
    v.controls.addEventListener('start', () => { follow.side = s; follow.until = Infinity; });
    v.controls.addEventListener('end', () => { follow.until = performance.now() + 700; });
    v.controls.addEventListener('change', () => {
      if (follow.side !== s || performance.now() > follow.until) return;
      const o2 = views[s === 'a' ? 'b' : 'a'];
      const dir = v.camera.position.clone().sub(v.controls.target).normalize();
      o2.anim = null;
      o2.camera.position.copy(o2.controls.target).addScaledVector(dir, o2.camera.position.distanceTo(o2.controls.target));
      o2.camera.lookAt(o2.controls.target); o2.moved();
    });
  }
}

function setViews(v) {
  curView = v;
  document.querySelectorAll('#lb-views [data-view]').forEach((b) => b.classList.toggle('on', b.dataset.view === v));
  if (views) Object.values(views).forEach((x) => x.setView(v));
}

async function fetchPairs() {
  if (fetching) return fetching;
  fetching = (async () => {
    const have = new Set([...queue.map(pairKey), ...skipped, ...(cur ? [pairKey(cur)] : [])]);
    let d = await api(`/api/learn/next?n=12${focusJob ? `&job=${encodeURIComponent(focusJob)}` : ''}`);
    if (focusJob && !d.pairs.some((p) => !have.has(pairKey(p)))) { focusJob = null; d = await api('/api/learn/next?n=12'); }
    d.pairs.forEach((p) => { if (!have.has(pairKey(p))) { queue.push(p); have.add(pairKey(p)); } });
  })();
  try { await fetching; } finally { fetching = null; }
}

async function nextPair() {
  if (cur) queue = queue.filter((q) => pairKey(q) !== pairKey(cur));
  queue = queue.filter((q) => !skipped.has(pairKey(q)));
  cur = null;
  if (queue.length < 3) {
    try { await fetchPairs(); } catch (e) { emptyState(`⚠ ${esc(e.message)}`); return; }
  }
  if (cur) return;                                   // a parallel call showed one meanwhile
  if (!queue.length) {
    emptyState(skipped.size
      ? `All remaining pairs were skipped. <button class="ghost small" id="lb-unskip">show the ${skipped.size} skipped pairs again</button>`
      : `Nothing to label yet. Press <b>Label the current parts</b> to record the candidate orientations of the parts of step 1
         (no packing needed) – or pack a build: every packing job is logged here as learning data.`);
    return;
  }
  showPair(queue[0]);
}

function emptyState(html) {
  $('lb-pair').classList.add('hidden');
  const el = $('lb-empty');
  el.innerHTML = `<p>${html}</p>`; el.classList.remove('hidden');
  const b = $('lb-unskip');
  if (b) b.onclick = () => { skipped.clear(); queue = []; nextPair(); };
}

function showPair(p) {
  cur = p;
  $('lb-empty').classList.add('hidden'); $('lb-pair').classList.remove('hidden');
  picked.clear(); $('lb-note').value = '';
  renderDefectChips();
  $('lb-name').textContent = p.name;
  const cls = (p.classes || []).map((c) => `<span class="badge ${esc(c)}">${esc(ctx.classLabel(c))}</span>`).join('');
  $('lb-meta').innerHTML = `${p.dims?.length ? `${p.dims.map((x) => fmt(x, 0)).join(' × ')} mm · ` : ''}from <b>${esc(p.job_name || 'job')}</b> ${esc(when(p.job_time))}`
    + `${cls ? ` <span class="badges inl">${cls}</span>` : ''}`;
  for (const s of ['a', 'b']) {
    $(`lb-rej-${s}`).classList.toggle('hidden', !p[`rejected_${s}`]);
    renderExplain(s, null);
    loadSide(p, s);
  }
}

async function loadSide(p, s) {
  const v = views[s], i = p[s === 'a' ? 'ia' : 'ib'];
  $(`lb-busy-${s}`).classList.remove('hidden');
  try {
    const url = `/api/learn/view.glb?job=${encodeURIComponent(p.job)}&part=${encodeURIComponent(p.part)}&i=${i}`;
    const res = await v.loadModel(url, { kind: 'pair', isCurrent: () => cur === p });
    if (!res) return;
    let ext = null;
    try { ext = JSON.parse(res.r.headers.get('X-Extents') || 'null'); } catch { /* no header */ }
    v.content.updateMatrixWorld(true);
    v.drawPlate(new THREE.Box3().setFromObject(v.content));
    v.setView(curView, true);
    renderExplain(s, ext);
  } catch (e) {
    if (cur === p) $(`lb-ex-${s}`).innerHTML = `<p class="warn">⚠ ${esc(e.message)}</p>`;
  } finally {
    if (cur === p) $(`lb-busy-${s}`).classList.add('hidden');
  }
}

function renderExplain(s, ext) {
  const p = cur, pen = p[`pen_${s}`], rows = (p[`contrib_${s}`] || []).slice(0, 5);
  const max = Math.max(0.05, ...(p.contrib_a || []).concat(p.contrib_b || []).map((r) => r[1]));
  $(`lb-ex-${s}`).innerHTML = `<div class="pen"><b class="${pen < 0.3 ? 'good' : pen < 1 ? '' : 'bad'}">${fmt(pen, 2)}</b>
      <span>rule-book penalty · ${penaltyWord(pen)}<br><span class="muted">${ext ? `${ext.map((x) => fmt(x, 0)).join(' × ')} mm (X × Y × Z)` : '&nbsp;'}</span></span></div>
    ${rows.length ? `<div class="bars">${rows.map(([k, c, v, w]) => {
      const rid = ruleOf(k);
      return `<div class="brow" title="${esc(ruleTitle(rid) || k)}: term ${fmt(v, 3)} × weight ${fmt(w, 2)}">
        <span class="bl"><a href="#" data-rule="${esc(rid)}">${esc(rid || k)}</a> <span class="muted">${esc(label(TERM_SHORT, k))}</span></span>
        <span class="bt"><i style="width:${((100 * c) / max).toFixed(1)}%"></i></span><span class="bv">${c.toFixed(2)}</span></div>`;
    }).join('')}</div>` : '<p class="muted">no orientation term costs anything here</p>'}`;
  $(`lb-ex-${s}`).querySelectorAll('[data-rule]').forEach((a) => (a.onclick = (e) => { e.preventDefault(); if (a.dataset.rule) ctx.openRules('catalogue', a.dataset.rule); }));
}

function renderDefectChips() {
  $('lb-defects').innerHTML = (ST?.defects || Object.keys(DEFECT_LABEL)).map((k) =>
    `<button class="tagchip${picked.has(k) ? ' on' : ''}" data-d="${esc(k)}" aria-pressed="${picked.has(k)}">${esc(label(DEFECT_LABEL, k))}</button>`).join('');
  $('lb-defects').querySelectorAll('[data-d]').forEach((b) => (b.onclick = () => {
    const k = b.dataset.d; if (picked.has(k)) picked.delete(k); else picked.add(k);
    b.classList.toggle('on', picked.has(k)); b.setAttribute('aria-pressed', picked.has(k));
  }));
}

async function labelPair(winner) {
  if (!cur || labelling) return;
  labelling = true;
  const p = cur, btn = document.querySelector(`#lb-pair [data-win="${winner}"]`);
  btn?.classList.add('pressed');
  try {
    const d = await api('/api/learn/label', { body: { pair: { job: p.job, part: p.part, ia: p.ia, ib: p.ib }, winner,
      defects: [...picked], note: $('lb-note').value.trim() } });
    ST = d.status; renderCount(); ctx.onStatus?.(ST);
    $('lb-saved').innerHTML = `saved: <b>${WIN_TXT[winner]}</b> for ${esc(p.name)}`;
    await nextPair();
  } catch (e) {
    $('lb-saved').innerHTML = `<span class="bad">⚠ ${esc(e.message)}</span>`;
  } finally {
    labelling = false;
    setTimeout(() => btn?.classList.remove('pressed'), 180);
  }
}

function skip() {
  if (!cur || labelling) return;
  skipped.add(pairKey(cur));
  $('lb-saved').textContent = `skipped (${skipped.size} this session)`;
  nextPair();
}

async function logParts() {
  const b = $('lb-log'), txt = b.textContent;
  b.disabled = true; b.textContent = 'recording …';
  try {
    const d = await api('/api/learn/log-parts', { body: { settings: ctx.buildSettings(), name: 'parts' } });
    focusJob = d.job; queue = []; cur = null;
    $('lb-saved').textContent = `${d.parts} part${d.parts === 1 ? '' : 's'} recorded in ${fmt(d.seconds, 1)} s · ${d.pairs} orientation pairs to label`;
    await refreshStatus();
    await nextPair();
  } catch (e) {
    $('lb-saved').innerHTML = `<span class="bad">⚠ ${esc(e.message)}</span>`;
  } finally {
    b.textContent = txt; renderPartsHint();
  }
}

function onKey(e) {
  if (!$('learn-dlg').open || $('rules-dlg').open || tab !== 'label') return;
  if (e.target.closest?.('input, select, textarea') || e.metaKey || e.ctrlKey || e.altKey) return;
  const k = e.key.toLowerCase();
  const act = { a: () => labelPair('a'), arrowleft: () => labelPair('a'), b: () => labelPair('b'), arrowright: () => labelPair('b'),
    e: () => labelPair('tie'), '=': () => labelPair('tie'), x: () => labelPair('both_bad'), s: skip,
    1: () => setViews('iso'), 2: () => setViews('top'), 3: () => setViews('front'), 4: () => setViews('side'),
    f: () => views && Object.values(views).forEach((v) => v.fit()) }[k];
  if (act && !$('lb-pair').classList.contains('hidden')) { e.preventDefault(); act(); }
}

/* ================================================================== b) print feedback */
async function loadJobs() {
  try {
    const d = await api('/api/learn/jobs');
    jobs = d.jobs.filter((j) => (j.placed || 0) > 0);
    const hidden = d.jobs.length - jobs.length;
    $('fb-n').textContent = jobs.length ? `${jobs.length}` : '';
    $('fb-hidden').textContent = hidden ? `${hidden} parts-only record${hidden === 1 ? '' : 's'} (orientation labels, nothing printed) not listed` : '';
    renderJobs();
    if (!jobs.length) {
      $('fb-job').innerHTML = `<div class="lempty"><p>No packed build is logged yet. Every build packed in this app (or with knapsack.py) is logged
        here: pack one in the step flow, print it, then tell knapsack here how each copy came out.</p></div>`;
      return;
    }
    if (!jobs.some((j) => j.id === jobSel)) jobSel = jobs[0].id;
    if (!job || job.id !== jobSel) openJob(jobSel);
  } catch (e) {
    $('fb-jobs').innerHTML = `<p class="warn">⚠ ${esc(e.message)}</p>`;
  }
}

function renderJobs() {
  $('fb-jobs').innerHTML = jobs.map((j) => `<button class="ljrow${j.id === jobSel ? ' on' : ''}" data-id="${esc(j.id)}">
      <b>${esc(j.name || 'build')}</b><span class="muted">${esc(when(j.time))}</span>
      <span class="muted">${j.placed}${j.requested && j.requested !== j.placed ? ` / ${j.requested}` : ''} copies · ${j.parts} part type${j.parts === 1 ? '' : 's'}</span>
      <span class="ljfb">${j.feedback ? `<span class="ok">${j.feedback} copies checked</span>` : '<span class="muted">no print feedback yet</span>'}${j.rating ? ` · ${stars(j.rating)}` : ''}</span>
    </button>`).join('');
  $('fb-jobs').querySelectorAll('[data-id]').forEach((b) => (b.onclick = () => openJob(b.dataset.id)));
}

const stars = (n) => `<span class="stars" aria-label="${n} of 5">${'★'.repeat(n)}<span class="off">${'★'.repeat(5 - n)}</span></span>`;

async function openJob(id) {
  jobSel = id; renderJobs();
  $('fb-job').innerHTML = '<p class="muted">loading …</p>';
  try {
    const d = await api(`/api/learn/job/${encodeURIComponent(id)}`);
    if (jobSel !== id) return;
    job = d; edits = {};
    buildEdit = { rating: d.feedback_build?.rating || 0, defects: new Set(d.feedback_build?.defects || []), note: d.feedback_build?.note || '', dirty: false };
    renderJob();
  } catch (e) {
    $('fb-job').innerHTML = `<p class="warn">⚠ ${esc(e.message)}</p>`;
  }
}

function copyState(part, c) {
  const k = `${part.key}|${c.copy}`, e = edits[k];
  if (e) return e;
  const f = part.feedback?.[String(c.copy)];
  return { state: f ? (f.ok ? 'ok' : 'bad') : '', defects: new Set(f?.defects || []), note: f?.note || '', saved: f?.time || null, dirty: false };
}

function renderJob() {
  const d = job, b = d.build || {}, box = d.settings.box || [];
  const dens = b.density && typeof b.density === 'object' ? b.density.used : b.density;   // share of the used height
  const nCopies = d.parts.reduce((a, p) => a + p.copies.length, 0);
  const be = buildEdit, saved = d.feedback_build;
  $('fb-job').innerHTML = `
    <div class="ljhead"><div><h2>${esc(d.name || 'build')}</h2>
      <span class="muted">${esc(when(d.time))} · box ${box.map((x) => fmt(x, 0)).join(' × ')} mm · ${b.placed ?? '–'} copies placed${b.requested && b.requested !== b.placed ? ` of ${b.requested}` : ''}
      · height ${fmt(b.height_mm, 0)} mm · density ${dens === null || dens === undefined ? '–' : fmt(100 * dens, 1)} %${d.learned ? ` · learned weights v${esc(d.learned.version)}` : ''}</span></div>
      <button class="accent-btn" data-act="training" title="arrange this build by hand in the layout editor and save it as a learning example (web/training.js)">Open as training box</button></div>
    <div class="ljtop">
      <div class="llayout" aria-label="layout: top and front view; hover a copy to find it">${layoutSvg(d)}</div>
      <section class="card lbuild"><h3>The build</h3>
        <div class="row"><span class="lstars" role="radiogroup" aria-label="build rating">${[1, 2, 3, 4, 5].map((n) =>
          `<button data-act="rate" data-n="${n}" class="${n <= be.rating ? 'on' : ''}" role="radio" aria-checked="${n === be.rating}" title="${['', 'poor', 'below expectations', 'acceptable', 'good', 'excellent'][n]}">★</button>`).join('')}</span>
          <span class="muted">${be.rating ? ['', 'poor', 'below expectations', 'acceptable', 'good', 'excellent'][be.rating] : 'rate the printed build 1–5'}</span></div>
        <div class="chips">${(ST?.build_defects || Object.keys(BUILD_DEFECT_LABEL)).map((k) =>
          `<button class="tagchip${be.defects.has(k) ? ' on' : ''}" data-act="bdef" data-d="${esc(k)}" aria-pressed="${be.defects.has(k)}">${esc(label(BUILD_DEFECT_LABEL, k))}</button>`).join('')}</div>
        <div class="row"><input id="fb-bnote" type="text" maxlength="500" placeholder="note on the build (optional)" value="${esc(be.note)}" aria-label="note on the build">
          <button class="primary" data-act="savebuild" ${be.rating && be.dirty ? '' : 'disabled'}>Save rating</button></div>
        <p class="muted small">${saved ? `rated ${stars(saved.rating)} on ${esc(when(saved.time))}` : 'not rated yet'} · rated builds teach the build-score weights (${ST?.rated_builds ?? 0} of ${ST?.min_builds ?? 8} needed)</p>
      </section>
    </div>
    <div class="row between lparts-head"><h3>Copies <span class="muted">${nCopies} · names as in the 3MF / STEP files</span></h3>
      <span class="row"><span id="fb-dirty" class="muted"></span><button class="primary" data-act="saveprints" id="fb-save" disabled>Save feedback</button></span></div>
    <div class="lparts">${d.parts.filter((p) => p.copies.length).map((p) => partCard(p)).join('')}</div>`;
  syncDirty();
}

function partCard(p) {
  const cls = (p.classes || []).map((c) => `<span class="badge ${esc(c)}">${esc(ctx.classLabel(c))}</span>`).join('');
  return `<section class="lpcard" data-part-card="${esc(p.key)}">
    <div class="row between"><div><b>${esc(p.name)}</b> <span class="muted">${p.copies.length} cop${p.copies.length === 1 ? 'y' : 'ies'}${p.dims?.length ? ` · ${p.dims.map((x) => fmt(x, 0)).join(' × ')} mm` : ''}</span>
      ${cls ? `<span class="badges inl">${cls}</span>` : ''}</div>
      <button class="ghost small" data-act="allok" data-part="${esc(p.key)}">all OK</button></div>
    ${p.copies.map((c) => copyRow(p, c)).join('')}</section>`;
}

function copyRow(p, c) {
  const s = copyState(p, c), k = `${p.key}|${c.copy}`;
  return `<div class="lcopy${s.dirty ? ' dirty' : ''}" data-k="${esc(k)}">
    <span class="cn" title="orientation ${c.i >= 1000 ? 'relaxed' : '#' + c.i} · rule-book penalty ${fmt(c.pen, 2)}">${esc(p.name)}_${c.copy}</span>
    <span class="cpos muted">z ${fmt(c.lo?.[2], 0)}–${fmt(c.hi?.[2], 0)} mm</span>
    <span class="seg small cstate">${[['', '–', 'not checked'], ['ok', 'OK', 'printed well'], ['bad', 'defects', 'printed with defects']].map(([v, t, ti]) =>
      `<button data-act="state" data-v="${v}" class="${s.state === v ? 'on' : ''}" title="${ti}">${t}</button>`).join('')}</span>
    <input class="cnote" type="text" maxlength="500" placeholder="note" value="${esc(s.note)}" aria-label="note for ${esc(p.name)}_${c.copy}">
    ${s.state === 'bad' ? `<div class="chips cdef">${(ST?.defects || Object.keys(DEFECT_LABEL)).map((d) =>
      `<button class="tagchip${s.defects.has(d) ? ' on' : ''}" data-act="cdef" data-d="${esc(d)}" aria-pressed="${s.defects.has(d)}">${esc(label(DEFECT_LABEL, d))}</button>`).join('')}</div>` : ''}
    ${s.saved && !s.dirty ? '<span class="csaved ok" title="feedback saved">✓</span>' : ''}
  </div>`;
}

function findCopy(k) {
  const i = k.lastIndexOf('|'), key = k.slice(0, i), copy = +k.slice(i + 1);
  const p = job.parts.find((x) => x.key === key);
  return [p, p?.copies.find((c) => c.copy === copy)];
}

function editOf(k) {
  if (!edits[k]) { const [p, c] = findCopy(k); const s = copyState(p, c); edits[k] = { ...s, defects: new Set(s.defects) }; }
  edits[k].dirty = true;
  return edits[k];
}

function rerenderRow(k) {
  const el = $('fb-job').querySelector(`.lcopy[data-k="${CSS.escape(k)}"]`), [p, c] = findCopy(k);
  if (el && p) el.outerHTML = copyRow(p, c);
  syncDirty();
}

function syncDirty() {
  const n = Object.values(edits).filter((e) => e.dirty && e.state).length;
  if ($('fb-save')) $('fb-save').disabled = !n;
  if ($('fb-dirty')) $('fb-dirty').textContent = n ? `${n} cop${n === 1 ? 'y' : 'ies'} changed` : '';
}

function onFeedbackClick(e) {
  const b = e.target.closest('[data-act]');
  if (!b) {
    const r = e.target.closest('rect[data-k]');
    if (r) {
      const row = $('fb-job').querySelector(`.lcopy[data-k="${CSS.escape(r.dataset.k)}"]`);
      if (row) { row.scrollIntoView({ block: 'center', behavior: 'smooth' }); row.classList.remove('flash'); void row.offsetWidth; row.classList.add('flash'); }
    }
    return;
  }
  const act = b.dataset.act, row = b.closest('.lcopy'), k = row?.dataset.k;
  if (act === 'state') { editOf(k).state = b.dataset.v; rerenderRow(k); }
  else if (act === 'cdef') { const s = editOf(k); if (s.defects.has(b.dataset.d)) s.defects.delete(b.dataset.d); else s.defects.add(b.dataset.d); rerenderRow(k); }
  else if (act === 'allok') {
    const p = job.parts.find((x) => x.key === b.dataset.part);
    p.copies.forEach((c) => { const kk = `${p.key}|${c.copy}`, s = copyState(p, c); if (!s.state || s.dirty) { editOf(kk).state = 'ok'; rerenderRow(kk); } });
  } else if (act === 'rate') { buildEdit.rating = +b.dataset.n; buildEdit.dirty = true; renderJob(); }
  else if (act === 'bdef') { const d = b.dataset.d; if (buildEdit.defects.has(d)) buildEdit.defects.delete(d); else buildEdit.defects.add(d); buildEdit.dirty = true; renderJob(); }
  else if (act === 'savebuild') saveBuild(b);
  else if (act === 'saveprints') savePrints(b);
  else if (act === 'training') openTraining(job.id, () => refreshStatus().catch(() => {}));   // web/training.js
}

function onFeedbackInput(e) {
  if (e.target.id === 'fb-bnote') {
    buildEdit.note = e.target.value; buildEdit.dirty = true;
    const sb = $('fb-job').querySelector('[data-act="savebuild"]'); if (sb) sb.disabled = !buildEdit.rating;
  } else if (e.target.classList.contains('cnote')) {
    const k = e.target.closest('.lcopy').dataset.k, s = editOf(k);
    s.note = e.target.value;
    e.target.closest('.lcopy').classList.add('dirty');
    syncDirty();
  }
}

async function savePrints(btn) {
  const items = Object.entries(edits).filter(([, e]) => e.dirty && e.state).map(([k, e]) => {
    const i = k.lastIndexOf('|');
    return { part: k.slice(0, i), copy: +k.slice(i + 1), ok: e.state === 'ok', defects: e.state === 'bad' ? [...e.defects] : [], note: e.note.trim() };
  });
  if (!items.length) return;
  btn.disabled = true;
  try {
    await api('/api/learn/print', { body: { job: job.id, items } });
    await refreshStatus();
    const id = job.id; job = null; await openJob(id); loadJobs();
  } catch (e) {
    btn.disabled = false; $('fb-dirty').innerHTML = `<span class="bad">⚠ ${esc(e.message)}</span>`;
  }
}

async function saveBuild(btn) {
  btn.disabled = true;
  try {
    await api('/api/learn/build', { body: { job: job.id, rating: buildEdit.rating, defects: [...buildEdit.defects], note: buildEdit.note.trim() } });
    await refreshStatus();
    const id = job.id; job = null; await openJob(id); loadJobs();
  } catch (e) {
    btn.disabled = false; alertIn(btn, e.message);
  }
}

const alertIn = (el, msg) => el.insertAdjacentHTML('afterend', `<span class="bad small"> ⚠ ${esc(msg)}</span>`);

/* top (XY) and front (XZ) view of the build: one rectangle per copy (its bounding box); hovering a copy row or part
   card highlights it here, a click on a rectangle scrolls to its row */
function layoutSvg(d) {
  const [X, Y, Z] = d.settings.box || [380, 284, 380];
  const used = Math.max(10, Math.min(Z, (d.build?.height_mm || Z) + 10));
  const W = 220, sx = W / X, hTop = Y * sx, hFront = used * sx, gap = 26;
  const rects = (view) => d.parts.flatMap((p) => p.copies.map((c) => {
    const [x0, y0, z0] = c.lo || [0, 0, 0], [x1, y1, z1] = c.hi || [0, 0, 0], k = `${p.key}|${c.copy}`;
    const [ry, rh] = view === 'top' ? [hTop - y1 * sx, (y1 - y0) * sx] : [hTop + gap + hFront - z1 * sx, (z1 - z0) * sx];
    return `<rect data-k="${esc(k)}" data-p="${esc(p.key)}" x="${(x0 * sx).toFixed(1)}" y="${ry.toFixed(1)}" width="${Math.max(1, (x1 - x0) * sx).toFixed(1)}"
      height="${Math.max(1, rh).toFixed(1)}" rx="1.5"><title>${esc(p.name)}_${c.copy}</title></rect>`;
  })).join('');
  return `<svg viewBox="-1 -16 ${W + 2} ${hTop + gap + hFront + 18}" width="${W + 2}" role="img">
    <text x="0" y="-5" class="lcap">top (X → , Y ↑)</text>
    <rect class="lbox" x="0" y="0" width="${W}" height="${hTop.toFixed(1)}"/>
    <text x="0" y="${(hTop + gap - 5).toFixed(1)}" class="lcap">front (X → , Z ↑) · ${fmt(used, 0)} mm shown</text>
    <rect class="lbox" x="0" y="${(hTop + gap).toFixed(1)}" width="${W}" height="${hFront.toFixed(1)}"/>
    <g class="lcopies">${rects('top')}${rects('front')}</g></svg>`;
}

function highlight(el) {
  const svg = $('fb-job').querySelector('.llayout svg');
  if (!svg) return;
  const k = el?.dataset.k, p = el?.dataset.partCard;
  svg.querySelectorAll('rect[data-k]').forEach((r) => r.classList.toggle('hot', (k && r.dataset.k === k) || (!!p && r.dataset.p === p)));
  svg.classList.toggle('hl', !!(k || p));
}

/* ================================================================== c) model */
async function renderModel() {
  const body = $('md-body');
  if (!ST) body.innerHTML = '<p class="muted">loading …</p>';
  try { await refreshStatus(); } catch (e) { body.innerHTML = `<p class="warn">⚠ ${esc(e.message)}</p>`; return; }
  const s = ST, m = s.model, lb = s.labels || {};
  const tile = (v, t, sub) => `<div class="stat"><b>${v}</b><span>${t}</span>${sub ? `<em>${sub}</em>` : ''}</div>`;
  const met = (k, name) => {
    const x = m?.metrics?.[k];
    if (!x) return '';
    return `<tr><td>${name}</td><td>${x.n}${k === 'build' ? ` (${x.builds} builds)` : ''}</td><td>${pct(x.agreement_rulebook)}</td><td><b>${pct(x.agreement_fit)}</b></td>
      <td>${x.agreement_cv === null || x.agreement_cv === undefined ? '<span class="muted">– (from 30 pairs)</span>' : `<b>${pct(x.agreement_cv)}</b>`}</td></tr>`;
  };
  const enough = s.pairs_train >= s.min_pairs || (s.build_units ?? s.rated_builds) >= s.min_builds;
  const sh = s.share, pl = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
  body.innerHTML = `
    <div class="lstats">
      ${tile(s.jobs, 'jobs logged', 'packed builds and parts-only records')}
      ${tile(lb.orient_pair || 0, 'orientation labels', `${s.pairs_decisive} A / B · ${s.pairs_other} equal or both bad`)}
      ${tile(s.prints, 'copies with print feedback', `${s.pairs_print} training pairs`)}
      ${tile(s.rated_builds, `rated build${s.rated_builds === 1 ? '' : 's'}`, `${s.min_builds} needed for build weights`)}
    </div>
    ${s.flags != null ? `<p class="muted small" id="md-runs">Runs rated or flagged in the Result step: <b>${s.flagged_jobs}</b> (${s.rated_runs} rated${s.flags > s.flagged_jobs ? `; ${s.flags} ratings and flags` : ''}) ·
      layout edits: <b>${s.edits}</b> (${pl(s.pairs_edit, 'training pair')}) · build weights from ${s.build_units} of ${s.min_builds} rated builds, runs and edits${
      sh && (sh.configured || sh.sent) ? ` · shared with the knapsack team: ${pl(sh.sent, 'submission')}${sh.waiting ? `, ${sh.waiting} waiting` : ''}` : ''}</p>` : ''}
    <div class="lmcols">
      <section class="card"><h3>Training</h3>
        <p class="small">A model needs <b>${s.min_pairs}</b> decisive orientation pairs (A or B better; a copy that printed well also beats a copy of
          the same part in another orientation that showed defects) or <b>${s.min_builds}</b> rated builds. Now: <b>${s.pairs_train}</b> pair${s.pairs_train === 1 ? '' : 's'},
          <b>${s.rated_builds}</b> rated build${s.rated_builds === 1 ? '' : 's'}.</p>
        <div class="row"><button class="primary" data-act="train" id="md-train">Train</button>
          <span class="muted small">${enough ? 'enough data for a model' : `${Math.max(0, s.min_pairs - s.pairs_train)} more pairs or ${Math.max(0, s.min_builds - (s.build_units ?? s.rated_builds))} more rated builds`}</span></div>
        ${lastTrain ? `<div class="${lastTrain.ok ? 'ltrain ok-box' : 'warn'}" id="md-msg">${lastTrain.ok ? `model v${esc(lastTrain.model.version)} trained` : 'Not enough data yet – no model trained.'}</div>
          <pre class="llog" id="md-log">${lastTrain.log.map(esc).join('\n')}</pre>` : ''}
        ${m ? `<table class="tbl lmet"><thead><tr><th>agreement with the labels</th><th>pairs</th><th>rule book</th><th>learned</th><th>cross-validated</th></tr></thead>
          <tbody>${met('orient', 'orientation')}${met('build', 'build score')}</tbody></table>
          <p class="muted small">share of labelled pairs in which the better one also scores better – with the rule-book weights and with the learned multipliers;
          cross-validated = on pairs left out of the fit (5 folds).</p>` : ''}
      </section>
      <section class="card"><h3>Use in packing</h3>
        <label class="check top"><span class="switch"><input id="md-active" type="checkbox" ${s.active ? 'checked' : ''} ${m ? '' : 'disabled'}><span></span></span>
          <span><b>Use learned weights in packing</b><br><span class="muted">${m ? `${s.active ? 'on: the next Execute uses' : 'off: packing uses the rule book; switch on to use'} model v${esc(m.version)} (${esc(when(m.time))})`
            : 'train a model first'}</span></span></label>
        ${actMsg ? `<p class="warn">⚠ ${esc(actMsg)}</p>` : ''}
        <p class="muted small">The learned multipliers stay within ${s.bounds[0]}–${s.bounds[1]}× the rule-book weights. Hard constraints (L0), explicit part
          requirements (L1: face roles, load axis, holes critical, grouping) and unplaced copies are never learned; the L1 terms still decide
          labelled pairs with their fixed weight. The Parts step shows the orientation with the weights in use.</p>
        <h3 class="sp">Data</h3>
        <p class="small">Folder <span class="mono">${esc(s.dir)}</span><br><span class="muted">${s.app_dir ? 'set with --learn-dir' : 'KNAPSACK_LEARN_DIR or ~/.knapsack/learning; knapsack_app.py --learn-dir DIR sets another'}</span></p>
        <a class="ghost lbtn" href="/api/learn/export.zip" download id="md-export">Export data (zip)</a>
        <span class="muted small">job records, part meshes, labels and every trained model</span>
      </section>
    </div>
    <section class="card"><h3>Learned weight multipliers ${m ? `<span class="muted">model v${esc(m.version)} · ${esc(when(m.time))}</span>` : ''}</h3>
      ${m && Object.keys(m.orient || {}).length ? `<h4>Orientation terms</h4>${multChart(m.orient, s.orient_terms, TERM_SHORT, s.bounds)}` : ''}
      ${m && Object.keys(m.build || {}).length ? `<h4>Build-score terms</h4>${multChart(m.build, s.build_terms, BUILD_TERM_LABEL, s.bounds)}` : ''}
      ${!m ? '<p class="muted">No model trained yet: packing uses the rule-book weights (every multiplier 1×).</p>'
        : !Object.keys(m.orient || {}).length && !Object.keys(m.build || {}).length ? '<p class="muted">The model has no multipliers.</p>' : ''}
      ${m ? '<p class="muted small">Bars start at 1× (the rule-book weight): right = the term counts more than the rule book says, left = less. Terms without labelled differences stay 1× and are not listed.</p>' : ''}
    </section>`;
  body.querySelectorAll('.lmult [data-t]').forEach((g) => {
    g.addEventListener('mousemove', (e) => showTip(e, g.dataset.tip));
    g.addEventListener('mouseleave', hideTip);
  });
}

/* one series, one axis: log scale 0.5x .. 2x around the rule-book weight (1x); bars from 1x with a rounded data end */
function multChart(mult, order, names, bounds) {
  const keys = order.filter((k) => k in mult).concat(Object.keys(mult).filter((k) => !order.includes(k)));
  const [lo, hi] = bounds, L = 190, W = 300, R = 64, rowH = 22, bh = 9, top = 4;
  const span = Math.log2(hi / lo), x = (v) => L + (W * Math.log2(Math.max(lo, Math.min(hi, v)) / lo)) / span, x1 = x(1);
  const H = top + keys.length * rowH + 22;
  const ticks = [lo, Math.SQRT1_2, 1, Math.SQRT2, hi].filter((t) => t >= lo && t <= hi);
  const bar = (a, b, y) => {
    const r = Math.min(4, Math.abs(b - a), bh / 2), d = b >= a ? 1 : -1;
    if (Math.abs(b - a) < 0.5) return `<rect x="${(a - 1).toFixed(1)}" y="${y}" width="2" height="${bh}" class="b0"/>`;
    return `<path d="M${a.toFixed(1)},${y} H${(b - d * r).toFixed(1)} Q${b.toFixed(1)},${y} ${b.toFixed(1)},${y + r} V${y + bh - r} Q${b.toFixed(1)},${y + bh} ${(b - d * r).toFixed(1)},${y + bh} H${a.toFixed(1)} Z"/>`;
  };
  const rows = keys.map((k, i) => {
    const v = mult[k], y = top + i * rowH, rid = ruleOf(k), name = label(names, k);
    const tip = `<b>${esc(name)}</b>${rid ? ` <span class="k">${esc(rid)}</span>` : ''}<br>weight × ${fmt(v, 2)} · ${v > 1.005 ? 'counts more than' : v < 0.995 ? 'counts less than' : 'as'} the rule book`;
    return `<g data-t="${esc(k)}" data-tip="${esc(tip)}"><rect class="hit" x="0" y="${y - 3}" width="${L + W + R}" height="${rowH}"/>
      <text x="${L - 10}" y="${y + bh - 1}" class="tl">${esc(name)}<tspan class="tm"> ${esc(rid)}</tspan></text>
      <g class="bar">${bar(x1, x(v), y)}</g>
      <text x="${L + W + 8}" y="${y + bh - 1}" class="tv">×${fmt(v, 2)}</text></g>`;
  }).join('');
  const yb = top + keys.length * rowH - 4;
  const axis = ticks.map((t) => `<line class="${t === 1 ? 'base' : t === lo || t === hi ? 'bound' : 'gridl'}" x1="${x(t).toFixed(1)}" x2="${x(t).toFixed(1)}" y1="0" y2="${yb}"/>
      ${[lo, 1, hi].includes(t) ? `<text x="${x(t).toFixed(1)}" y="${yb + 14}" class="ta">${t === 1 ? '1× rule book' : `${fmt(t, 1)}× bound`}</text>` : ''}`).join('');
  return `<div class="lmult"><svg viewBox="0 0 ${L + W + R} ${H}" width="${L + W + R}" role="img" aria-label="learned multipliers per term">${axis}${rows}</svg></div>`;
}

function showTip(e, html) {
  const t = $('lt-tip'), r = $('learn-dlg').getBoundingClientRect();
  t.innerHTML = html; t.classList.remove('hidden');
  t.style.left = `${Math.min(e.clientX - r.left + 14, r.width - 280)}px`; t.style.top = `${e.clientY - r.top + 12}px`;
}
function hideTip() { $('lt-tip').classList.add('hidden'); }

function onModelClick(e) {
  const b = e.target.closest('[data-act]');
  if (b?.dataset.act === 'train') train(b);
}

async function train(btn) {
  btn.disabled = true; btn.textContent = 'training …';
  try {
    lastTrain = await api('/api/learn/train', { body: {} });
    ST = lastTrain.status;
  } catch (e) {
    lastTrain = { ok: false, log: [`⚠ ${e.message}`] };
  }
  await renderModel();
}

async function activate(on) {
  try {
    const d = await api('/api/learn/activate', { body: { on } });
    ST = d.status; actMsg = '';
  } catch (e) {
    actMsg = e.message;
  }
  await renderModel();
}
