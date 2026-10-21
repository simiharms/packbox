// Plan print and knapsack: the ticked parts' copies and volume, and how close they come to a build worth printing
// (live), plus the tick helpers (all, the due ones, none, a whole order). The page works without it (the copies
// fields and the buttons are plain form fields).
document.querySelectorAll('form.planform').forEach((form) => {
  const worth = parseFloat(form.dataset.worth || '0') || 0;
  const rows = [...form.querySelectorAll('tbody tr[data-vol]')];
  const nOut = form.querySelector('[data-sel-n]'), vOut = form.querySelector('[data-sel-v]');
  const meter = form.querySelector('[data-sel-fill]');
  const btns = form.querySelectorAll('button[name=action]');
  function update() {
    let n = 0, v = 0;
    for (const r of rows) {
      const cb = r.querySelector('input[name=sel]'), k = parseInt(r.querySelector('input.ncopies').value || '0', 10) || 0;
      r.classList.toggle('picked', cb.checked && k > 0);
      if (cb.checked && k > 0) { n += k; v += k * parseFloat(r.dataset.vol || '0'); }
    }
    nOut.textContent = String(n); vOut.textContent = v.toFixed(0);
    const pct = worth ? Math.round((v / worth) * 100) : 0;
    meter.querySelector('.pct').textContent = `${pct} %`;
    const bar = meter.querySelector('i');
    bar.className = `w${Math.min(100, Math.floor(pct / 5) * 5)}`;
    meter.classList.toggle('full', pct >= 100);
    btns.forEach((b) => { b.disabled = n === 0; });
  }
  // an order's line ticks all its parts; it shows whether all / some of them are ticked
  const groups = [...form.querySelectorAll('tbody.og')];
  function syncOrders() {
    for (const g of groups) {
      const boxes = [...g.querySelectorAll('input[name=sel]')], on = boxes.filter((b) => b.checked).length;
      const t = g.querySelector('[data-order-tick]');
      t.checked = on === boxes.length && on > 0;
      t.indeterminate = on > 0 && on < boxes.length;
    }
  }
  groups.forEach((g) => g.querySelector('[data-order-tick]').addEventListener('change', (e) => {
    g.querySelectorAll('input[name=sel]').forEach((b) => { b.checked = e.target.checked; });
    update();
  }));
  form.addEventListener('change', () => { update(); syncOrders(); });
  form.addEventListener('input', update);
  form.querySelectorAll('[data-sel]').forEach((b) => b.addEventListener('click', () => {
    for (const r of rows) {
      const cb = r.querySelector('input[name=sel]');
      cb.checked = b.dataset.sel === 'all'
        || (b.dataset.sel === 'due' && parseFloat(r.dataset.due) <= parseFloat(b.dataset.days || '2'));
    }
    update();
    syncOrders();
  }));
  update();
});
