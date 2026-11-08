// order pages: the 3D view of every item (customer: the finished look; staff: with the finish buttons). When the
// browser cannot show 3D (no WebGL) or the 3D module does not load, every item shows its picture instead.
import { finishBar, stillView } from './part_common.js';

const hosts = [...document.querySelectorAll('[data-part-view]')];
const onLook = (el) => (t) => { const c = el.parentElement.querySelector('.look'); if (c) c.textContent = `${t} - illustration`; };
function still(el) {
  return stillView(el, { img: el.dataset.img || null, material: el.dataset.material, finish: el.dataset.finish || 'raw', alt: 'part', onLook: onLook(el) });
}
if (hosts.length) {
  import('./part_view.js').then((m) => m, (e) => { console.warn('3D view not loaded, showing pictures:', e); return null; }).then((m) => {
    for (const el of hosts) {
      let v;
      try { v = m ? m.mountOne(el, m.mountPart) : still(el); } catch (e) { console.warn(e); v = still(el); }
      if (el.dataset.bar) el.after(finishBar(v, el.dataset.material, el.dataset.finish || 'raw'));
    }
  });
}

// the messages (v0.6): a panel that opens from the order's head - by itself when the print service wrote something new
const panel = document.getElementById('msgs-panel'), openBtn = document.getElementById('open-msgs');
if (panel && openBtn) {
  const open = () => { if (typeof panel.showModal === 'function') panel.showModal(); else panel.setAttribute('open', ''); };
  const close = () => { if (typeof panel.close === 'function') panel.close(); else panel.removeAttribute('open'); };
  openBtn.addEventListener('click', open);
  panel.querySelector('[data-close]').addEventListener('click', close);
  panel.addEventListener('click', (e) => { if (e.target === panel) close(); });       // a click beside the panel
  if (Number(openBtn.dataset.unread) > 0) { open(); openBtn.querySelector('.dot')?.remove(); }
}
