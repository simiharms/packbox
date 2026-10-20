// What the part views share without three.js: the look of each finish, the bar of finish buttons, and the still
// picture shown instead of the 3D view when a browser cannot start it (no WebGL, or the 3D module failed to load).
// The order pages import only this module directly, so ordering never depends on the 3D view.

// the look of each surface (PLACEHOLDER values tuned by eye; a photo-trained model can replace them later)
export const FINISH_LOOK = {
  PA12: {
    raw: { color: 0x8e9196, roughness: 0.92, clearcoat: 0, grain: 1.0, label: 'As printed (grey, matte, slightly grainy)' },
    dyed: { color: 0x26272a, roughness: 0.86, clearcoat: 0, grain: 0.8, label: 'Dyed black (deep matte black)' },
    vapor_smoothing: { color: 0x9a9da2, roughness: 0.42, clearcoat: 0.55, grain: 0.12, label: 'Vapor smoothed (sealed, satin gloss)' },
    both: { color: 0x1d1e21, roughness: 0.32, clearcoat: 0.8, grain: 0.08, label: 'Dyed + vapor smoothed (glossy black)' },
  },
  TPU: {
    raw: { color: 0xc9c6bd, roughness: 0.95, clearcoat: 0, grain: 1.1, label: 'As printed (light grey, matte, grainy)' },
    vapor_smoothing: { color: 0xc4c1b8, roughness: 0.4, clearcoat: 0.6, grain: 0.1, label: 'Vapor smoothed (sealed, smooth gloss)' },
  },
};

export const lookOf = (material, finish) => (FINISH_LOOK[material] || FINISH_LOOK.PA12)[finish] || (FINISH_LOOK[material] || FINISH_LOOK.PA12).raw;

// a finish preview bar under a viewer: buttons for the finishes of the material
export function finishBar(viewer, material, current, onPick) {
  const bar = document.createElement('div'); bar.className = 'finishbar'; bar.setAttribute('role', 'group');
  bar.setAttribute('aria-label', 'Preview the finish');
  const names = { raw: 'As printed', dyed: 'Dyed', vapor_smoothing: 'Smoothed', both: 'Dyed + smoothed' };
  const cap = document.createElement('small'); cap.className = 'muted look';
  for (const f of Object.keys(FINISH_LOOK[material] || FINISH_LOOK.PA12)) {
    const b = document.createElement('button'); b.type = 'button'; b.className = 'small' + (f === current ? ' primary' : '');
    b.textContent = names[f]; b.dataset.finish = f;
    b.addEventListener('click', () => {
      viewer.setFinish(f); bar.querySelectorAll('button').forEach((x) => x.classList.toggle('primary', x === b));
      if (onPick) onPick(f);
    });
    bar.append(b);
  }
  bar.append(cap);
  return bar;
}

// the picture instead of the 3D view: the part's preview image (from the analysis) or a short note; the same
// methods as a 3D view, so callers need no special case
export function stillView(host, opts = {}) {
  host.classList.add('pv', 'still', 'ready');
  const R0 = opts.R || null;
  if (opts.img) {
    const img = document.createElement('img'); img.src = opts.img; img.alt = opts.alt || 'part preview'; img.loading = 'lazy';
    host.replaceChildren(img);
  } else {
    const n = document.createElement('span'); n.className = 'muted'; n.textContent = 'no preview';
    host.replaceChildren(n);
  }
  const note = document.createElement('small'); note.className = 'still-note';
  note.textContent = opts.note || '3D view not available in this browser - picture of the part';
  host.append(note);
  const L = lookOf(opts.material || 'PA12', opts.finish || 'raw');
  if (opts.onLook) opts.onLook(L.label);
  const noop = () => {};
  return {
    supported: false, setRotation: noop, getRotation: () => R0, turn: noop, pickFace: noop, fit: noop, dispose: noop,
    setFinish(f) { if (opts.onLook) opts.onLook(lookOf(opts.material || 'PA12', f).label); },
    setMaterial(m) { opts.material = m; },
  };
}
