// shared: theme toggle, popup messages, fetch with the CSRF token
export const csrf = () => document.querySelector('meta[name="csrf-token"]')?.content || '';

// an upload with its progress (fetch reports none): resolves with the server's JSON
export function uploadWithProgress(file, purpose, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    const fd = new FormData(); fd.append('file', file); fd.append('purpose', purpose);
    x.open('POST', '/api/uploads');
    x.setRequestHeader('X-CSRF-Token', csrf()); x.setRequestHeader('Accept', 'application/json');
    x.upload.onprogress = (e) => { if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total); };
    x.onload = () => {
      let d = {};
      try { d = JSON.parse(x.responseText); } catch (e) { /* not JSON */ }
      if (x.status >= 200 && x.status < 300) resolve(d); else reject(new Error(d.error || `${x.status} ${x.statusText}`));
    };
    x.onerror = () => reject(new Error('the connection failed - please try again'));
    x.send(fd);
  });
}

// a problem in a visitor's browser leaves a trace (v0.6): script errors and failed uploads go to the portal's audit log
// (Admin ▸ Audit log, "browser.error"), at most 5 per page
let reported = 0;
export function report(kind, message, extra = {}) {
  if (reported >= 5) return;
  reported += 1;
  try {
    fetch('/api/client-error', { method: 'POST', keepalive: true, credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf() },
      body: JSON.stringify({ kind, message: String(message || '').slice(0, 500), page: location.pathname, ...extra }) }).catch(() => {});
  } catch (e) { /* reporting never breaks the page */ }
}
window.addEventListener('error', (e) => report('script', e.message, { source: `${e.filename || ''}:${e.lineno || ''}:${e.colno || ''}` }));
window.addEventListener('unhandledrejection', (e) => report('promise', (e.reason && (e.reason.stack || e.reason.message)) || e.reason));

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
  if (!pop.classList.contains('popup-banner')) ok.focus();       // the banner (new customers) does not take the focus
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

// the countdown to the next print (header): ticks every second, refreshed from the server every 5 minutes
const cd = document.getElementById('countdown');
if (cd) {
  const out = document.getElementById('cd-time');
  let at = cd.dataset.at ? Date.parse(cd.dataset.at) : NaN;
  const two = (n) => String(n).padStart(2, '0');
  const tick = () => {
    if (Number.isNaN(at)) return;
    let s = Math.max(0, Math.floor((at - Date.now()) / 1000));
    const d = Math.floor(s / 86400); s -= d * 86400;
    const h = Math.floor(s / 3600); s -= h * 3600;
    const m = Math.floor(s / 60); s -= m * 60;
    out.textContent = at <= Date.now() ? 'any minute' : (d ? `${d} d ` : '') + `${two(h)}:${two(m)}:${two(s)}`;
  };
  tick(); setInterval(tick, 1000);
  setInterval(async () => {
    try { const r = await api('/api/next-print'); if (r.at) at = Date.parse(r.at); } catch (e) { /* keep the last */ }
  }, 300000);
}

// dropdown menus (Our workflow ▾, Admin ▾): they open on hover and keyboard focus; on touch screens the first tap
// opens the menu instead of following the link
const touch = () => window.matchMedia && window.matchMedia('(hover: none)').matches;
document.querySelectorAll('.navmenu > a[aria-haspopup]').forEach((a) => {
  a.setAttribute('aria-expanded', 'false');
  a.addEventListener('click', (e) => {
    const m = a.parentElement;
    if (touch() && !m.classList.contains('open')) {
      e.preventDefault();
      document.querySelectorAll('.navmenu.open').forEach((x) => { x.classList.remove('open'); x.firstElementChild.setAttribute('aria-expanded', 'false'); });
      m.classList.add('open'); a.setAttribute('aria-expanded', 'true');
    }
  });
});
document.addEventListener('click', (e) => {
  if (!e.target.closest('.navmenu')) document.querySelectorAll('.navmenu.open').forEach((x) => { x.classList.remove('open'); x.firstElementChild.setAttribute('aria-expanded', 'false'); });
});

// the tutorial offer for first-time users
const ft = document.getElementById('first-tut-no');
if (ft) ft.addEventListener('click', async () => {
  try { await api('/tutorial/done', { method: 'POST' }); } catch (e) { /* shown again next time */ }
  document.getElementById('first-tut').remove();
});
