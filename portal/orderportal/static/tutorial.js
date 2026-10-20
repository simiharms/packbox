// The interactive tutorial: coach marks over the sandbox of the order page (a sample part, nothing is saved).
// Each step highlights a control, explains what it is for and, where useful, does the action for the user.
// Keys: → / Enter next, ← back, Esc close.
const STEPS = [
  { sel: '#tut-intro', title: 'Welcome', text: 'This is a safe copy of the order page with a sample part. Click around as you like: nothing is saved, ordered or paid. The tour shows each setting and what it does.' },
  { sel: '#drop', title: '1 · Upload', text: 'On the real page you drop STEP, STL or 3MF files here (several at once). In the tutorial we load a sample part for you.', action: 'load' },
  { sel: '[data-tour=view]', title: '2 · Your part in 3D', text: 'It turns slowly by itself. Drag to rotate, scroll or pinch to zoom, double-click to fit. It sits on the build plate in the orientation it will be printed.' },
  { sel: '[data-tour=orient]', title: '3 · Orientation and the lock', text: 'Our rule book (HP\'s process recommendations) picks the best print orientation. Need another one - e.g. a visible face down? Turn the part (90° steps, or "Lay a face down" and click a face) and press the lock. Locked parts keep that side up.' },
  { sel: '[data-tour=material]', title: '4 · Material', text: 'PA12: strong, stiff, grey nylon - the standard. TPU: flexible, rubber-like. Prices and possible finishes depend on it.' },
  { sel: '[data-tour=finish]', title: '5 · Finish', text: 'Dyeing makes PA12 deep black; vapor smoothing seals and smooths the surface (PA12 and TPU). Combinations that we do not offer are greyed out with the reason. The 3D view previews the look.' },
  { sel: '[data-tour=qty]', title: '6 · Quantity and price', text: 'The price updates at once. From 10 copies there is a quantity discount. (Prices are placeholders until the service goes live.)' },
  { sel: '[data-tour=more]', title: '7 · More options', text: 'What matters most (look, accuracy, strength) steers the orientation. Critical dimensions: tell us which dimensions must be right - we measure them after printing and put the values in your QM report.', action: 'open-more' },
  { sel: '[data-tour=issues]', title: '8 · Possible issues', text: 'If something could go wrong in print (e.g. thin walls, flat panels warping) you see it here, with a tip. It is optional reading - for a full analysis use the Design check page.' },
  { sel: '#pay', title: '9 · Payment', text: 'TWINT for everyone with an ETH address. Or your ETH Kostenstelle: we check the number against ETH\'s list - a valid one is accepted at once, no waiting for an approval.' },
  { sel: '#place', title: '10 · Place the order', text: 'Press it - in the tutorial nothing is ordered, you see what happens next.', action: 'place' },
  { sel: '#sim-order', title: '11 · After ordering', text: 'Your order page shows the status from received to ready for pickup. You get an email when the order is accepted, when its print date is planned and when it is ready, and you can chat with the print service on the order page.' },
  { sel: '#countdown, .brand', title: '12 · The next print', text: 'The countdown in the menu shows when the next build starts printing. Under "QM reports" you find the report of every finished order. That\'s it - enjoy printing!' },
];

const back = document.createElement('div'); back.className = 'tour-back'; back.hidden = true;
const ring = document.createElement('div'); ring.className = 'tour-ring'; ring.hidden = true;
const tip = document.createElement('div'); tip.className = 'tour-tip'; tip.hidden = true;
tip.setAttribute('role', 'dialog'); tip.setAttribute('aria-live', 'polite');
document.body.append(back, ring, tip);
let k = -1, target = null;

function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text) e.textContent = text; return e; }
function place() {
  if (!target || tip.hidden) return;
  const r = target.getBoundingClientRect(), pad = 6;
  ring.style.left = `${r.left - pad}px`; ring.style.top = `${r.top - pad}px`;
  ring.style.width = `${r.width + 2 * pad}px`; ring.style.height = `${r.height + 2 * pad}px`;
  const tw = Math.min(380, window.innerWidth - 24), th = tip.offsetHeight;
  let x = Math.min(Math.max(12, r.left), window.innerWidth - tw - 12);
  let y = r.bottom + 14;
  if (y + th > window.innerHeight - 8) y = Math.max(8, r.top - th - 14);
  tip.style.left = `${x}px`; tip.style.top = `${y}px`; tip.style.width = `${tw}px`;
}
function show(i) {
  k = Math.max(0, Math.min(STEPS.length - 1, i));
  const s = STEPS[k];
  if (s.action === 'load') document.dispatchEvent(new CustomEvent('tutorial:load'));
  setTimeout(() => {
    target = s.sel.split(',').map((x) => document.querySelector(x.trim())).find(Boolean) || document.body;
    if (s.action === 'open-more' && target.tagName === 'DETAILS') target.open = true;
    if (s.action === 'place') { /* the user presses it, or Next does */ }
    target.scrollIntoView({ behavior: 'smooth', block: 'center' });
    tip.replaceChildren(el('div', 'kicker', `Tutorial · step ${k + 1} of ${STEPS.length}`), el('h3', '', s.title), el('p', '', s.text));
    const row = el('div', 'tour-btns');
    const prev = el('button', 'small', 'Back'); prev.type = 'button'; prev.disabled = k === 0; prev.onclick = () => show(k - 1);
    const next = el('button', 'small primary', k === STEPS.length - 1 ? 'Finish' : 'Next'); next.type = 'button';
    next.onclick = () => {
      if (s.action === 'place') { document.dispatchEvent(new CustomEvent('tutorial:place')); return; }   // 'placed' moves on
      if (k === STEPS.length - 1) close(); else show(k + 1);
    };
    const skip = el('button', 'small link', 'Close the tutorial'); skip.type = 'button'; skip.onclick = close;
    row.append(prev, next, skip); tip.append(row);
    back.hidden = ring.hidden = tip.hidden = false;
    setTimeout(place, 350); place();
    next.focus({ preventScroll: true });
  }, s.action === 'load' ? 450 : 60);
}
function close() { back.hidden = ring.hidden = tip.hidden = true; k = -1; }
window.addEventListener('resize', place); window.addEventListener('scroll', place, { passive: true });
document.addEventListener('keydown', (e) => {
  if (tip.hidden) return;
  if (e.key === 'Escape') close();
  else if (e.key === 'ArrowRight') show(k + 1);
  else if (e.key === 'ArrowLeft') show(k - 1);
});
document.addEventListener('tutorial:placed', () => { if (k >= 0 && STEPS[k].action === 'place') show(k + 1); });
document.getElementById('tut-start')?.addEventListener('click', () => show(0));
show(0);
