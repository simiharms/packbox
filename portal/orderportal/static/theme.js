// theme before first paint: navy by default, light when chosen (remembered per browser)
try { if (localStorage.getItem('portal.theme') === 'light') document.documentElement.dataset.theme = 'light'; } catch (e) { /* no storage */ }
