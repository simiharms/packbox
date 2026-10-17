/* the "Rules" view: the rule book of knapsack_rules (config.rulebook) - hierarchy, goal weights of the orientation and
   placement terms, the conflicts (what HP56 says, what other HP / HP-partner documents say, what knapsack does) and
   the rule catalogue. Rule book 4: HP documents and HP partners only, so there is no rule priority to choose. */
import { $, esc, GOALS } from './util.js';

let RB = null, ctx = null, tab = 'hierarchy', query = '';

const LEVEL_SHORT = { 0: 'hard constraint', 1: 'part requirement', 2: 'HP guide (HP56)', 3: 'other HP / partner docs', 4: 'thermal / fused area', 5: 'productivity' };

/* ctx: { shares(): {look, accuracy, mechanical} } */
export function initRules(rulebook, context) {
  RB = rulebook; ctx = context;
  document.querySelectorAll('#rules-tabs button').forEach((b) => (b.onclick = () => show(b.dataset.tab)));
  $('rules-close').onclick = () => $('rules-dlg').close();
  $('rules-q').oninput = (e) => { query = e.target.value.trim().toLowerCase(); render(); };
}

export function openRules(which, focus) {
  if (which) tab = which;
  if (focus) { query = ''; $('rules-q').value = ''; }
  if (!$('rules-dlg').open) $('rules-dlg').showModal();
  render();
  if (focus) {
    const el = document.querySelector(`#rules-body [data-id="${CSS.escape(focus)}"]`);
    if (el) { el.classList.add('flash'); el.scrollIntoView({ block: 'center' }); }
  }
}

function show(t) { tab = t; render(); }

function render() {
  document.querySelectorAll('#rules-tabs button').forEach((b) => b.classList.toggle('on', b.dataset.tab === tab));
  $('rules-q').classList.toggle('hidden', tab !== 'catalogue' && tab !== 'conflicts');
  $('rules-meta').textContent = `rule book ${RB.version} · ${RB.rules.length} rules · ${RB.conflicts.length} conflicts · sources: HP documents and HP partners`;
  const body = $('rules-body');
  body.innerHTML = tab === 'hierarchy' ? hierarchy() : tab === 'weights' ? weights() : tab === 'conflicts' ? conflicts() : catalogue();
  body.querySelectorAll('[data-goto]').forEach((a) => (a.onclick = (e) => { e.preventDefault(); openRules('catalogue', a.dataset.goto); }));
}

const ruleChip = (r) => `<a href="#" class="rchip lvl${r.level}" data-goto="${esc(r.id)}" title="${esc(r.title)}">${esc(r.id)}</a>`;

function hierarchy() {
  const lv = Object.entries(RB.levels).sort((a, b) => +a[0] - +b[0]);
  return `<p class="muted">What wins when two rules pull a part in different directions: a lower level always wins over a higher one. Within the
    HP guide (L2) and the other HP / HP-partner documents (L3, only where HP56 is silent) the terms are weighted by the part's goal mix (see Weights);
    explicit part requirements (L1) carry a fixed weight of ${RB.l1_weight}.</p>
    <ol class="levels">${lv.map(([k, text]) => {
      const rs = RB.rules.filter((r) => String(r.level) === k);
      return `<li class="lvl lvl${k}" style="--w:${100 - 7 * +k}%"><div class="lvh"><b>L${k}</b><span>${esc(text)}</span><em>${rs.length} rules</em></div>
        <div class="chips">${rs.map(ruleChip).join('')}</div></li>`;
    }).join('')}</ol>
    <h4>Sources</h4><dl class="srcs">${Object.entries(RB.sources).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('')}</dl>`;
}

function weights() {
  const sh = ctx.shares(), w = RB.weights;
  const scope = (term) => (RB.rules.find((r) => r.id === RB.term_rule[term]) || {}).scope || 'orientation';
  const terms = Object.keys(w);
  const max = Math.max(...terms.flatMap((k) => GOALS.map((g) => w[k][g])), RB.l1_weight);
  const row = (k) => {
    const mix = GOALS.reduce((a, g) => a + sh[g] * w[k][g], 0), rid = RB.term_rule[k];
    return `<div class="wrow"><span class="wl"><b>${esc(k)}</b> <a href="#" data-goto="${esc(rid)}">${esc(rid)}</a></span>
      <span class="wb">${GOALS.map((g) => `<i class="g-${g}" style="width:${(100 * w[k][g]) / max}%" title="${esc(RB.goals[g])}: ${w[k][g]}"></i>`).join('')}
        <s style="left:${(100 * mix) / max}%" title="this build's goal mix: ${mix.toFixed(2)}"></s></span><span class="wv">${mix.toFixed(2)}</span></div>`;
  };
  const orient = terms.filter((k) => scope(k) === 'orientation'), place = terms.filter((k) => scope(k) !== 'orientation');
  return `<p class="muted">Weight of every penalty term per goal (knapsack_rules.TERM_WEIGHTS). A part mixes the three columns by its goal shares;
      the line marks this build's mix (${GOALS.map((g) => `${esc(RB.goals[g])} ${Math.round(100 * sh[g])} %`).join(' · ')}), the number is the mixed weight.</p>
    <div class="legend">${GOALS.map((g) => `<span><i class="g-${g}"></i>${esc(RB.goals[g])}</span>`).join('')}<span><s></s>this build</span></div>
    <div class="wcols"><section><h4>Orientation terms</h4>${orient.map(row).join('')}
      <div class="wrow fixed"><span class="wl"><b>faces, load</b> <a href="#" data-goto="U-FACE">U-FACE</a> <a href="#" data-goto="U-LOAD">U-LOAD</a></span>
        <span class="wb"><i class="l1" style="width:${(100 * RB.l1_weight) / max}%"></i></span><span class="wv">${RB.l1_weight}</span></div>
      <p class="muted small">Explicit part requirements (L1) weigh ${RB.l1_weight} whatever the goal; "holes / threads critical" multiplies the hole term by ${RB.holes_critical_x}.</p></section>
      <section><h4>Placement and build terms</h4>${place.map(row).join('')}</section></div>`;
}

/* a conflict: what HP56 says, what the other HP / HP-partner documents say ('-': nothing), what knapsack does */
function conflicts() {
  const list = RB.conflicts.filter((c) => !query || JSON.stringify(c).toLowerCase().includes(query));
  const user = (c) => /\bUSER\b/.test(c.resolution?.hp || '');
  return `<p class="muted prio-row">Where the rules pull in different directions or a document is unclear, and how knapsack resolves it.
      HP56 is the 5600 guide; the other HP and HP-partner documents count only where HP56 is silent (L3). "USER" marks the owner's decisions.</p>
    <div class="conflicts">${list.map((c) => `<article class="conf ${user(c) ? 'user' : ''}" data-id="${esc(c.id)}"><header><b>${esc(c.id)}</b> ${esc(c.title)}${user(c) ? '<span class="tag">owner\'s decision</span>' : ''}</header>
        <div class="sides"><div><small>HP guide (HP56)</small>${esc(c.hp)}</div><div><small>Other HP / partner documents</small>${c.other && c.other !== '-' ? esc(c.other) : '<span class="muted">–</span>'}</div></div>
        <div class="res"><div class="active"><small>knapsack</small>${esc(c.resolution?.hp || '')}</div></div></article>`).join('')
      || '<p class="muted">no conflict matches</p>'}</div>`;
}

function catalogue() {
  const list = RB.rules.filter((r) => !query || JSON.stringify(r).toLowerCase().includes(query));
  return `<table class="rtable"><thead><tr><th>rule</th><th>level</th><th>what the guides say</th><th>what knapsack does</th><th>sources</th></tr></thead><tbody>
    ${list.map((r) => `<tr data-id="${esc(r.id)}"><td><b>${esc(r.id)}</b><br>${esc(r.title)}${r.terms.length ? `<br><span class="muted">terms: ${r.terms.map(esc).join(', ')}</span>` : ''}</td>
      <td><span class="rchip lvl${r.level}">L${r.level}</span><br><span class="muted">${esc(LEVEL_SHORT[r.level] || '')}</span></td>
      <td>${esc(r.rule)}</td><td>${esc(r.impl)}${r.conflicts.length ? `<br><span class="muted">conflicts: ${r.conflicts.map(esc).join(', ')}</span>` : ''}</td>
      <td class="muted">${r.sources.map(esc).join('<br>')}</td></tr>`).join('')}</tbody></table>
    ${list.length ? '' : '<p class="muted">no rule matches</p>'}
    <h4>Terms the guides do not define</h4><dl class="srcs">${Object.entries(RB.undefined).map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join('')}</dl>`;
}
