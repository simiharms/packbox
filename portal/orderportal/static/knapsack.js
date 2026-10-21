// The knapsack page: knapsack's state every few seconds (running, packing, a pull's progress), knapsack's newest
// result swapped in when it appears, and a button that reloads knapsack's own page after a pull. The page works
// without it (reload the page).
import { api } from './portal.js';

const box = document.getElementById('ks-status');
const frame = document.getElementById('ks-frame');
const reload = document.getElementById('ks-reload');
if (reload && frame) reload.addEventListener('click', () => { frame.src = frame.src; });

const progress = document.getElementById('pull-progress');
let latest = document.getElementById('result-panel')?.dataset.job || '';
let running = null, pulling = progress && progress.dataset.status === 'running';

async function result() {
  const holder = document.getElementById('result-box');
  try {
    const r = await fetch('/admin/knapsack/result', { credentials: 'same-origin' });
    if (!r.ok) return;
    const t = document.createElement('template');
    t.innerHTML = await r.text();                       // the portal's own template (escaped by the server)
    const panel = t.content.getElementById('result-panel');
    if (panel && holder) {
      holder.replaceChildren(panel);
      panel.querySelectorAll('form[data-confirm]').forEach((f) => f.addEventListener('submit', (e) => {
        if (!confirm(f.dataset.confirm)) e.preventDefault();
      }));
    }
  } catch { /* the next round */ }
}

async function poll() {
  if (document.hidden || !box) return;
  let s;
  try { s = await api(box.dataset.stateUrl); } catch { return; }
  if (running !== null && s.running !== running) { location.reload(); return; }   // started / stopped
  running = s.running;
  const busy = document.getElementById('ks-busy');
  if (busy) busy.hidden = !s.busy;
  if (s.pull && progress) {
    if (s.pull.status === 'running') {
      progress.textContent = `Pulling ${s.pull.done} of ${s.pull.total} part(s)${s.pull.current ? ': ' + s.pull.current : ''} …`;
    } else if (pulling) {                               // just finished: the page again, with knapsack's new parts
      pulling = false;
      location.hash = 'pack';
      location.reload();
      return;
    }
  }
  if ((s.latest || '') !== latest) {
    latest = s.latest || '';
    await result();
  }
}

if (box && (box.dataset.stateUrl)) {
  setInterval(poll, 3000);
  setTimeout(poll, 800);
}
