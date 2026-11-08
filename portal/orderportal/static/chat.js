// the order chat: customer <-> print service, internal notes for staff; polls every 15 s while the page is visible.
// v0.6: on the customer's order page the chat sits in a panel (a <dialog>): messages count as read only while it is
// open; a new message from the print service while it is closed asks the page to open it ('chat:new')
import { api } from './portal.js';

const box = document.getElementById('chat');
if (box) {
  const oid = box.dataset.order, staff = !!box.dataset.staff;
  const list = document.getElementById('msgs'), form = document.getElementById('chat-form');
  const text = document.getElementById('chat-text'), err = document.getElementById('chat-err');
  const dlg = box.closest('dialog');
  const shown = () => !dlg || dlg.open;
  let last = '', seen = null;
  async function load() {
    try {
      const d = await api(`/api/orders/${oid}/messages${shown() ? '?read=1' : ''}`);
      const fresh = seen ? d.messages.filter((m) => !seen.has(m.id) && m.side === 'staff' && !m.mine) : [];
      seen = new Set(d.messages.map((m) => m.id));
      if (fresh.length && !shown()) document.dispatchEvent(new CustomEvent('chat:new'));
      const sig = JSON.stringify(d.messages.map((m) => m.id));
      if (sig === last) return;
      last = sig;
      list.replaceChildren(...(d.messages.length ? d.messages.map((m) => {
        const e = document.createElement('div');
        e.className = `msg ${m.side}${m.internal ? ' internal' : ''}${m.mine ? ' mine' : ''}`;
        const h = document.createElement('div'); h.className = 'meta';
        h.textContent = `${m.author}${m.internal ? ' · internal note' : ''} · ${m.time}`;
        const b = document.createElement('div'); b.className = 'body'; b.textContent = m.body;
        e.append(h, b);
        return e;
      }) : [Object.assign(document.createElement('p'), { className: 'muted', textContent: 'No messages yet.' })]));
      list.scrollTop = list.scrollHeight;
    } catch (e) { /* next poll */ }
  }
  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const internal = staff && document.getElementById('chat-internal').checked;
    try {
      await api(`/api/orders/${oid}/messages`, { json: { body: text.value, internal } });
      text.value = ''; err.hidden = true; last = ''; load();
    } catch (ex) { err.textContent = ex.message; err.hidden = false; }
  });
  load();
  setInterval(() => { if (!document.hidden) load(); }, 15000);
  document.addEventListener('chat:shown', () => { last = ''; load(); });       // the panel opened: read, newest in view
}
