// The interactive tutorial: coach marks over the sandbox of the order page (a sample part, nothing is saved).
// Each step highlights a control, explains what it is for and, where useful, does the action for the user.
// Keys: → / Enter next, ← back, Esc close.
import { createTour } from './tour.js';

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

// the coach marks of the tour tool (tour.js); the tutorial's elements appear on the way, so every step stays
const tour = createTour(STEPS.map((s) => ({ ...s, always: true })), {
  kicker: 'Tutorial',
  before: (s) => {
    if (s.action === 'load') { document.dispatchEvent(new CustomEvent('tutorial:load')); return 450; }
    return 60;
  },
  onNext: (s) => {
    if (s.action !== 'place') return true;
    document.dispatchEvent(new CustomEvent('tutorial:place'));           // 'tutorial:placed' moves on
    return false;
  },
});
document.addEventListener('tutorial:placed', () => {
  if (tour.index >= 0 && STEPS[tour.index].action === 'place') tour.show(tour.index + 1);
});
document.getElementById('tut-start')?.addEventListener('click', () => tour.show(0));
tour.show(0);
