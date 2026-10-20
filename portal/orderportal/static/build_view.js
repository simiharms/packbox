// Build layout: 3D view of knapsack's GLB (one node per part copy, named as the copy) and the layout editor - moves
// and 90° turns about Z, each checked on the server by knapsack_edit (box, gaps, detangling) before it is drawn.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { api } from './portal.js';

const root = document.getElementById('editor');
const bid = root.dataset.build;
const host = document.getElementById('viewer');
const list = document.getElementById('plist');
const stateEl = document.getElementById('ed-state');
const saveBtn = document.getElementById('ed-save');
const meta = await api(`/admin/builds/${bid}/layout.json`);
let moves = [...(meta.moves || [])];
const saved = JSON.stringify(moves);
let selected = null, invalid = new Set(), busy = false;

// ---------------------------------------------------------------- scene (Z up, as knapsack's box)
const css = getComputedStyle(document.documentElement);
const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
host.prepend(renderer.domElement);
const scene = new THREE.Scene();
const cam = new THREE.PerspectiveCamera(35, 1, 1, 10000);
cam.up.set(0, 0, 1);
const [BX, BY, BZ] = meta.box;
cam.position.set(BX * 1.6, -BY * 1.9, BZ * 1.5);
const ctl = new OrbitControls(cam, renderer.domElement);
ctl.target.set(BX / 2, BY / 2, BZ / 3);
scene.add(new THREE.HemisphereLight(0xffffff, 0x445566, 2.2));
const sun = new THREE.DirectionalLight(0xffffff, 1.6); sun.position.set(400, -300, 800); scene.add(sun);
const boxGeo = new THREE.EdgesGeometry(new THREE.BoxGeometry(BX, BY, BZ));
const boxLines = new THREE.LineSegments(boxGeo, new THREE.LineBasicMaterial({ color: 0x8297b4 }));
boxLines.position.set(BX / 2, BY / 2, BZ / 2); scene.add(boxLines);
const plate = new THREE.Mesh(new THREE.PlaneGeometry(BX, BY), new THREE.MeshBasicMaterial({ color: 0x2b3e5a, transparent: true, opacity: .5 }));
plate.position.set(BX / 2, BY / 2, 0); scene.add(plate);
function theme() {
  const light = document.documentElement.dataset.theme === 'light';
  scene.background = new THREE.Color(light ? 0xf7f7f7 : 0x0e1f39);
  plate.material.color.set(light ? 0xd6d6d6 : 0x2b3e5a);
}
theme(); document.addEventListener('themechange', theme);

const nodes = new Map();        // copy name -> { obj, base: {pos, quat}, mats }
const gltf = await new GLTFLoader().loadAsync(meta.glb);
const layout = gltf.scene;
layout.traverse((o) => {
  if (o.isMesh) {
    o.material = o.material.clone();
    let n = o; while (n.parent && n.parent !== layout) n = n.parent;
    const name = n.name || o.name;
    if (!nodes.has(name)) nodes.set(name, { obj: n, mats: [], base: { pos: n.position.clone(), quat: n.quaternion.clone() } });
    nodes.get(name).mats.push(o.material);
  }
});
scene.add(layout);

function resize() { const w = host.clientWidth, h = host.clientHeight; renderer.setSize(w, h, false); cam.aspect = w / h; cam.updateProjectionMatrix(); }
new ResizeObserver(resize).observe(host); resize();
renderer.setAnimationLoop(() => { ctl.update(); renderer.render(scene, cam); });

// ---------------------------------------------------------------- list and selection
const names = [...nodes.keys()].sort();
function label(n) { const c = meta.copies[n]; return c ? `${n}  ·  ${c.customer}` : `${n}  (cage)`; }
function paint() {
  list.replaceChildren(...names.map((n) => {
    const b = document.createElement('button');
    b.type = 'button'; b.textContent = label(n);
    b.className = (n === selected ? 'sel ' : '') + (invalid.has(n) ? 'inv' : '');
    b.addEventListener('click', () => select(n));
    return b;
  }));
  for (const [n, d] of nodes) for (const m of d.mats) {
    m.emissive = new THREE.Color(invalid.has(n) ? 0xb3331f : n === selected ? 0x3fb950 : 0x000000);
    m.emissiveIntensity = invalid.has(n) || n === selected ? 0.55 : 0;
  }
}
function select(n) { selected = n; paint(); status(); }
function status(extra) {
  if (!stateEl) return;
  const c = selected && meta.copies[selected];
  stateEl.textContent = (selected ? `${selected}${c ? ` - order ${c.order}, item ${c.item}, copy ${c.copy}` : ''}. ` : 'Select a part. ') +
    `${moves.length} move${moves.length === 1 ? '' : 's'}` + (extra ? ` - ${extra}` : '');
  if (saveBtn) saveBtn.disabled = busy || invalid.size > 0 || JSON.stringify(moves) === saved;
}
const ray = new THREE.Raycaster(), ptr = new THREE.Vector2();
let down = null;
renderer.domElement.addEventListener('pointerdown', (e) => { down = [e.clientX, e.clientY]; });
renderer.domElement.addEventListener('pointerup', (e) => {
  if (!down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 4) return;
  const r = renderer.domElement.getBoundingClientRect();
  ptr.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(ptr, cam);
  const hit = ray.intersectObject(layout, true)[0];
  if (!hit) return;
  for (const [n, d] of nodes) { let o = hit.object; while (o) { if (o === d.obj) return select(n); o = o.parent; } }
});

// ---------------------------------------------------------------- editing (server-validated)
async function check() {
  busy = true; status('checking…');
  try {
    const r = await api(`/admin/builds/${bid}/validate`, { json: { moves } });
    invalid = new Set(r.invalid);
    for (const p of r.parts) for (const [n, M] of Object.entries(p.poses || {})) { const d = nodes.get(n); if (d) place(d, M); }
    const bad = r.parts.filter((p) => !p.ok).map((p) => `${p.name}: ${p.reasons.join('; ')}`);
    busy = false; paint(); status(bad.length ? 'INVALID: ' + bad.join(' | ') : `valid · height ${Math.round(r.summary.used_height_mm || 0)} mm`);
  } catch (e) { busy = false; status(`not checked: ${e.message}`); }
}
function place(d, M) {
  // M: the copy's 4x4 transform in box coordinates, row-major (the GLB node's own transform)
  if (!M || M.length !== 16) return;
  const m = new THREE.Matrix4().set(...M);
  m.decompose(d.obj.position, d.obj.quaternion, d.obj.scale);
}
if (meta.editable) {
  document.querySelectorAll('[data-mv]').forEach((b) => b.addEventListener('click', () => {
    if (!selected || busy) return;
    const s = parseFloat(document.getElementById('step').value);
    const d = b.dataset.mv.split(',').map((x) => parseFloat(x) * s);
    moves.push({ op: 'move', part: selected, d }); check();
  }));
  document.querySelector('[data-rot]').addEventListener('click', () => { if (selected && !busy) { moves.push({ op: 'rotate', part: selected, deg: 90 }); check(); } });
  document.querySelector('[data-undo]').addEventListener('click', () => { if (moves.length && !busy) { moves.pop(); check(); } });
  document.querySelector('[data-reset]').addEventListener('click', () => { if (!busy) { moves = []; check(); } });
  saveBtn.addEventListener('click', async () => {
    busy = true; status('saving…');
    try { await api(`/admin/builds/${bid}/save`, { json: { moves } }); location.reload(); }
    catch (e) { busy = false; status(`not saved: ${e.message}`); }
  });
  window.addEventListener('beforeunload', (e) => { if (JSON.stringify(moves) !== saved) { e.preventDefault(); e.returnValue = ''; } });
}
paint(); status();
if (moves.length) check();
