// Plan print: the ticked parts' copies and volume, and how full a worthwhile build they make (live), plus the tick
// helpers. The page works without it (the copies fields and the buttons are plain form fields).
document.querySelectorAll('form.planform').forEach((form) => {
  const worth = parseFloat(form.dataset.worth || '0') || 0;
  const rows = [...form.querySelectorAll('tbody tr')];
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
  form.addEventListener('change', update);
  form.addEventListener('input', update);
  form.querySelectorAll('[data-sel]').forEach((b) => b.addEventListener('click', () => {
    for (const r of rows) {
      const cb = r.querySelector('input[name=sel]');
      cb.checked = b.dataset.sel === 'all' || (b.dataset.sel === 'due' && parseInt(r.dataset.due, 10) <= 3);
    }
    update();
  }));
  update();
});
