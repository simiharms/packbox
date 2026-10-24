// the home page's drop zone (v0.5): the files go up here, then the order page shows them with their price
import { uploadWithProgress } from './portal.js';

const drop = document.getElementById('home-drop'), input = document.getElementById('home-file');
const box = document.getElementById('home-progress');

async function take(files) {
  if (!files.length) return;
  drop.classList.add('busy');
  let ok = 0;
  for (const f of files) {
    const line = document.createElement('div');
    const bar = document.createElement('progress'); bar.max = 1; bar.value = 0;
    const txt = document.createElement('span'); txt.textContent = ` ${f.name}`;
    line.append(bar, txt); box.append(line);
    try {
      await uploadWithProgress(f, 'order', (x) => { bar.value = x; });
      bar.value = 1; ok += 1;
    } catch (e) {
      line.className = 'bad-line'; txt.textContent = ` ${f.name}: ${e.message}`;
    }
  }
  drop.classList.remove('busy');
  if (ok) location.href = '/orders/new';
}

if (drop && input) {
  drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', (e) => { e.preventDefault(); drop.classList.remove('over'); take([...e.dataTransfer.files]); });
  drop.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); } });
  input.addEventListener('change', () => { take([...input.files]); input.value = ''; });
}
