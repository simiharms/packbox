// shared: theme toggle, popup messages, fetch with the CSRF token
export const csrf = () => document.querySelector('meta[name="csrf-token"]')?.content || '';

export async function api(url, opts = {}) {
  const o = { method: 'GET', credentials: 'same-origin', ...opts, headers: { 'X-CSRF-Token': csrf(), Accept: 'application/json', ...(opts.headers || {}) } };
  if (opts.json !== undefined) { o.body = JSON.stringify(opts.json); o.headers['Content-Type'] = 'application/json'; o.method = opts.method || 'POST'; }
  const r = await fetch(url, o);
  let data = null;
  try { data = await r.json(); } catch (e) { data = null; }
  if (!r.ok) throw new Error((data && data.error) || `${r.status} ${r.statusText}`);
  return data;
}

const tgl = document.getElementById('theme-toggle');
if (tgl) tgl.addEventListener('click', () => {
  const light = document.documentElement.dataset.theme !== 'light';
  if (light) document.documentElement.dataset.theme = 'light'; else delete document.documentElement.dataset.theme;
  try { localStorage.setItem('portal.theme', light ? 'light' : 'navy'); } catch (e) { /* no storage */ }
  document.dispatchEvent(new CustomEvent('themechange'));
});

const pop = document.getElementById('popup');
if (pop) {
  const ok = document.getElementById('popup-ok');
  ok.focus();
  const close = async () => {
    try { await api(`/popups/${pop.dataset.id}/seen`, { method: 'POST' }); } catch (e) { /* shown again next time */ }
    pop.hidden = true;
    if (/more$/.test(pop.querySelector('.foot span').textContent)) location.reload();
  };
  ok.addEventListener('click', close);
  pop.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(); });
}

document.querySelectorAll('form[data-confirm]').forEach((f) => f.addEventListener('submit', (e) => {
  if (!confirm(f.dataset.confirm)) e.preventDefault();
}));
