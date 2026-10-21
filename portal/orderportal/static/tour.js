// The guided tours: coach marks that highlight one part of the page at a time and say what it is for - the
// customer's tutorial (a sandbox order, tutorial.js) and a tour of every backend page and of the customer's main
// pages (v0.4). A page lists its tour as JSON in <script type="application/json" id="page-tour">
//   {name, title, steps: [{sel, title, text}], next: {href, label}}
// Buttons with data-tour-start open it; ?tour=1 opens it when the page loads, so the backend's tours lead from one
// page to the next. A step whose element is not on the page (nothing planned yet, an empty list) is left out.
// Keys: → / Enter next, ← back, Esc close.

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

function visible(e) {
  return !!e && e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
}

export function findTarget(sel, any = false) {
  for (const x of String(sel || '').split(',')) {
    let e = null;
    try { e = document.querySelector(x.trim()); } catch { e = null; }
    if (e && (any || visible(e))) return e;
  }
  return null;
}

// steps [{sel, title, text, always?}]; opts {kicker, next: {href, label}, before(step) -> delay ms,
// onNext(step) -> false to stay (the step goes on by itself), onEnd()}
export function createTour(steps, opts = {}) {
  const back = el('div', 'tour-back'), ring = el('div', 'tour-ring'), tip = el('div', 'tour-tip');
  back.hidden = ring.hidden = tip.hidden = true;
  tip.setAttribute('role', 'dialog');
  tip.setAttribute('aria-live', 'polite');
  tip.setAttribute('aria-label', opts.kicker || 'Tour');
  document.body.append(back, ring, tip);
  let list = steps, k = -1, target = null, timer = 0;

  function place() {
    if (!target || tip.hidden) return;
    const r = target.getBoundingClientRect(), pad = 6;
    ring.style.left = `${r.left - pad}px`; ring.style.top = `${r.top - pad}px`;
    ring.style.width = `${r.width + 2 * pad}px`; ring.style.height = `${r.height + 2 * pad}px`;
    const tw = Math.min(380, window.innerWidth - 24), th = tip.offsetHeight;
    const x = Math.min(Math.max(12, r.left), window.innerWidth - tw - 12);
    let y = r.bottom + 14;
    if (y + th > window.innerHeight - 8) y = r.top - th - 14;
    if (y < 8) y = Math.max(8, window.innerHeight - th - 8);          // a tall element: the tip at the bottom
    tip.style.left = `${x}px`; tip.style.top = `${y}px`; tip.style.width = `${tw}px`;
  }

  function button(cls, text, fn) {
    const b = el('button', cls, text);
    b.type = 'button';
    b.onclick = fn;
    return b;
  }

  function show(i, dir = 1) {
    clearTimeout(timer);
    if (i < 0) i = 0;
    if (i >= list.length) { finish(); return; }
    const s = list[i];
    const wait = (opts.before && opts.before(s, i)) || 0;
    timer = setTimeout(() => {
      const t = findTarget(s.sel, s.always);
      if (!t && !s.always) { show(i + dir, dir); return; }          // not on the page (any more): the next one
      k = i;
      target = t || document.body;
      if (target.tagName === 'DETAILS') target.open = true;
      target.scrollIntoView({ behavior: 'smooth', block: 'center' });
      const last = k === list.length - 1;
      tip.replaceChildren(el('div', 'kicker', `${opts.kicker || 'Tour'} · step ${k + 1} of ${list.length}`),
        el('h3', '', s.title), el('p', '', s.text));
      const row = el('div', 'tour-btns');
      const prev = button('small', 'Back', () => show(k - 1, -1));
      prev.disabled = k === 0;
      const nextLabel = last ? (opts.next ? `Next: ${opts.next.label} ›` : 'Finish') : 'Next';
      const next = button('small primary', nextLabel, () => {
        if (opts.onNext && opts.onNext(s, k) === false) return;
        if (!last) { show(k + 1); return; }
        finish();
        if (opts.next) location.href = opts.next.href + (opts.next.href.includes('?') ? '&' : '?') + 'tour=1';
      });
      row.append(prev, next);
      if (last && opts.next) row.append(button('small', 'Finish here', finish));
      row.append(button('small link', 'Close the tour', close));
      tip.append(row);
      back.hidden = ring.hidden = tip.hidden = false;
      document.body.classList.add('touring');
      setTimeout(place, 350);
      place();
      next.focus({ preventScroll: true });
    }, wait);
  }

  function close() {
    clearTimeout(timer);
    back.hidden = ring.hidden = tip.hidden = true;
    document.body.classList.remove('touring');
    k = -1;
  }

  function finish() {
    close();
    if (opts.onEnd) opts.onEnd();
  }

  function start() {
    // the steps on the page now (a tour with actions, like the tutorial, keeps all: its elements appear on the way)
    list = steps.filter((s) => s.always || findTarget(s.sel));
    if (!list.length) list = steps.filter((s) => findTarget(s.sel, true));
    if (list.length) show(0);
  }

  window.addEventListener('resize', place);
  window.addEventListener('scroll', place, { passive: true });
  document.addEventListener('keydown', (e) => {
    if (tip.hidden) return;
    if (e.key === 'Escape') close();
    else if (e.key === 'ArrowRight') tip.querySelector('button.primary')?.click();
    else if (e.key === 'ArrowLeft' && k > 0) show(k - 1, -1);
  });
  return { start, show, close, get index() { return k; }, get open() { return !tip.hidden; } };
}

// the page's own tour (#page-tour)
const data = document.getElementById('page-tour');
if (data) {
  let cfg = null;
  try { cfg = JSON.parse(data.textContent); } catch { cfg = null; }
  if (cfg && Array.isArray(cfg.steps) && cfg.steps.length) {
    const key = `portal.tour.${cfg.name || location.pathname}`;
    let seen = '1';
    try { seen = localStorage.getItem(key); } catch { /* storage off: no hint */ }
    const tour = createTour(cfg.steps, {
      kicker: cfg.title ? `Tour · ${cfg.title}` : 'Tour', next: cfg.next,
      onEnd: () => { try { localStorage.setItem(key, '1'); } catch { /* storage off */ } },
    });
    const btns = document.querySelectorAll('[data-tour-start]');
    btns.forEach((b) => {
      b.hidden = false;
      if (!seen) b.classList.add('pulse');
      b.addEventListener('click', () => { b.classList.remove('pulse'); tour.start(); });
    });
    window.portalTour = tour;
    if (new URLSearchParams(location.search).get('tour') === '1') setTimeout(() => tour.start(), 500);
  }
}
