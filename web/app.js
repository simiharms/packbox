import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { toCreasedNormals } from 'three/addons/utils/BufferGeometryUtils.js';

const $ = (id) => document.getElementById(id);
const store = {
  get(k, d) { try { const v = localStorage.getItem('packbox.' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem('packbox.' + k, JSON.stringify(v)); } catch { /* storage unavailable */ } },
};
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const GOALS = ['look', 'accuracy', 'mechanical'];
let placeT0 = null;
let CFG = null, parts = [], job = null, logLen = 0, lastResult = null, currentPreview = null, pickFor = null, previewR = null;

/* ------------------------------------------------------------------ theme */
const applyTheme = (t) => { if (t) document.documentElement.dataset.theme = t; else delete document.documentElement.dataset.theme; };
applyTheme(store.get('theme', null));
$('theme').onclick = () => {
  const cur = document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  const nxt = cur === 'dark' ? 'light' : 'dark'; applyTheme(nxt); store.set('theme', nxt);
  if (lastResult) renderCS(lastResult.s.cross_section);
};

/* ================================================================== 3D viewer (Z up) */
THREE.Object3D.DEFAULT_UP.set(0, 0, 1);
const host = $('viewer');
const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
renderer.localClippingEnabled = true;
renderer.autoClear = false;
host.appendChild(renderer.domElement);
const scene = new THREE.Scene();
scene.background = new THREE.Color(0x1b1f27);
const persp = new THREE.PerspectiveCamera(30, 1, 1, 200000);
const ortho = new THREE.OrthographicCamera(-1, 1, 1, -1, -200000, 200000);   // frustum in px, zoom = px per mm
let camera = store.get('ortho', true) ? ortho : persp;
camera.position.set(600, -800, 600);
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true; controls.dampingFactor = 0.15;
controls.zoomToCursor = true; controls.screenSpacePanning = true;
controls.minZoom = 0.02; controls.maxZoom = 400; controls.minDistance = 2; controls.maxDistance = 60000;
scene.add(new THREE.HemisphereLight(0xffffff, 0x2a3140, 0.75));
const sun = new THREE.DirectionalLight(0xffffff, 1.25); sun.position.set(0.8, -1.4, 2.0); scene.add(sun);
const fill = new THREE.DirectionalLight(0xffffff, 0.35); fill.position.set(-1, 1, 0.4); scene.add(fill);
const head = new THREE.DirectionalLight(0xffffff, 0.95); scene.add(head); scene.add(head.target);   // follows the camera: lights cavities facing you
const edgeMat = new THREE.LineBasicMaterial({ color: 0x0d1015, transparent: true, opacity: 0.6 });
let showEdges = store.get('edges', true), xray = false;
const boxGroup = new THREE.Group(); scene.add(boxGroup);
const content = new THREE.Group(); scene.add(content);
const sectionGroup = new THREE.Group(); sectionGroup.visible = false; scene.add(sectionGroup);
const loader = new GLTFLoader();
let frameMode = store.get('frame', 'parts'), curView = 'iso', anim = null;

let W = 1, H = 1;
let TOP_PAD = 52, BOT_PAD = 10;              // px kept free for the toolbar (measured in resize)
function resize() {
  W = Math.max(host.clientWidth, 1); H = Math.max(host.clientHeight, 1);
  const tb = document.getElementById('view-tools');
  if (tb) TOP_PAD = Math.round(tb.getBoundingClientRect().bottom - host.getBoundingClientRect().top) + 6;
  renderer.setSize(W, H, false);
  persp.aspect = W / H; persp.updateProjectionMatrix();
  ortho.left = -W / 2; ortho.right = W / 2; ortho.top = H / 2; ortho.bottom = -H / 2; ortho.updateProjectionMatrix();
}
new ResizeObserver(resize).observe(host);
resize();

/* ---- axis triad (bottom left) */
const axScene = new THREE.Scene();
const axCam = new THREE.OrthographicCamera(-1.7, 1.7, 1.7, -1.7, 0.1, 20);
function axisLabel(text, color) {
  const c = document.createElement('canvas'); c.width = c.height = 64;
  const g = c.getContext('2d'); g.font = 'bold 40px system-ui, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
  g.fillStyle = color; g.fillText(text, 32, 34);
  const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(c), depthTest: false }));
  s.scale.set(0.62, 0.62, 1); return s;
}
[[1, 0, 0, 0xe5534b, '#ff7b72', 'X'], [0, 1, 0, 0x3fb950, '#56d364', 'Y'], [0, 0, 1, 0x4c8eda, '#79b8ff', 'Z']].forEach(([x, y, z, c, css, t]) => {
  const d = new THREE.Vector3(x, y, z);
  axScene.add(new THREE.ArrowHelper(d, new THREE.Vector3(), 1, c, 0.3, 0.17));
  const s = axisLabel(t, css); s.position.copy(d).multiplyScalar(1.38); axScene.add(s);
});
function renderAxes() {
  const s = 96;
  axCam.position.copy(camera.position).sub(controls.target).setLength(5);
  axCam.quaternion.copy(camera.quaternion);
  renderer.setScissorTest(true); renderer.setViewport(6, 6, s, s); renderer.setScissor(6, 6, s, s);
  renderer.clearDepth(); renderer.render(axScene, axCam);
  renderer.setScissorTest(false); renderer.setViewport(0, 0, W, H);
}

(function loop(now) {
  requestAnimationFrame(loop);
  stepAnim(now || performance.now());
  controls.update();
  head.position.copy(camera.position); head.target.position.copy(controls.target);
  renderer.clear();
  renderer.render(scene, camera);
  renderAxes();
})();

const boxDims = () => [+$('bx').value || 380, +$('by').value || 284, +$('bz').value || 380];

function drawBox() {
  boxGroup.clear();
  const [X, Y, Z] = boxDims(), wxy = +$('wxy').value, wz = +$('wz').value;
  const outer = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(X, Y, Z)), new THREE.LineBasicMaterial({ color: 0x8fb8e6 }));
  outer.position.set(X / 2, Y / 2, Z / 2); boxGroup.add(outer);
  if (wxy > 0 || wz > 0) {
    const ix = Math.max(X - 2 * wxy, 1), iy = Math.max(Y - 2 * wxy, 1), iz = Math.max(Z - 2 * wz, 1);
    const inner = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(ix, iy, iz)),
      new THREE.LineDashedMaterial({ color: 0x5b7088, dashSize: 6, gapSize: 5 }));
    inner.computeLineDistances(); inner.position.set(X / 2, Y / 2, Z / 2); boxGroup.add(inner);
  }
  const step = X > 200 ? 20 : 10, pts = [];
  for (let x = 0; x <= X + 1e-6; x += step) pts.push(new THREE.Vector3(x, 0, 0), new THREE.Vector3(x, Y, 0));
  for (let y = 0; y <= Y + 1e-6; y += step) pts.push(new THREE.Vector3(0, y, 0), new THREE.Vector3(X, y, 0));
  boxGroup.add(new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({ color: 0x2f3744 })));
  boxGroup.visible = $('toggle-box').classList.contains('on');
  // section plane visual
  sectionGroup.clear();
  const pg = new THREE.PlaneGeometry(X, Y);
  const pm = new THREE.Mesh(pg, new THREE.MeshBasicMaterial({ color: 0x3b9cf0, transparent: true, opacity: 0.08, side: THREE.DoubleSide, depthWrite: false }));
  pm.position.set(X / 2, Y / 2, 0); sectionGroup.add(pm);
  const pe = new THREE.LineSegments(new THREE.EdgesGeometry(pg), new THREE.LineBasicMaterial({ color: 0x6fb3f2 }));
  pe.position.set(X / 2, Y / 2, 0); sectionGroup.add(pe);
  $('section').max = Z;
}

/* ---- framing: exact fit of the parts (or the box) into the free part of the viewer */
const DIRS = { iso: [1, -1.3, 0.95], top: [0, -1e-4, 1], front: [0, -1, 0], side: [1, 0, 0] };

function frameBox3() {
  if (frameMode === 'parts') {
    content.updateMatrixWorld(true);
    const b = new THREE.Box3();
    content.traverse((o) => { if (o.isMesh && !o.userData.cap) b.expandByObject(o); });
    if (!b.isEmpty()) return b;
  }
  const [X, Y, Z] = boxDims();
  return new THREE.Box3(new THREE.Vector3(0, 0, 0), new THREE.Vector3(X, Y, Z));
}
function basis(dir) {
  const zc = new THREE.Vector3(...dir).normalize();
  const xc = new THREE.Vector3(0, 0, 1).cross(zc);
  if (xc.lengthSq() < 1e-12) xc.set(1, 0, 0);
  xc.normalize();
  return { xc, yc: new THREE.Vector3().crossVectors(zc, xc), zc };
}
function computeFit(dir, b3, cam) {
  const { xc, yc, zc } = basis(dir);
  const P = [];
  for (const x of [b3.min.x, b3.max.x]) for (const y of [b3.min.y, b3.max.y]) for (const z of [b3.min.z, b3.max.z]) {
    const v = new THREE.Vector3(x, y, z); P.push([v.dot(xc), v.dot(yc), v.dot(zc)]);
  }
  const mn = [0, 1, 2].map((j) => Math.min(...P.map((p) => p[j]))), mx = [0, 1, 2].map((j) => Math.max(...P.map((p) => p[j])));
  const c = [0, 1, 2].map((j) => (mn[j] + mx[j]) / 2);
  const m = 0.07, aw = W * (1 - 2 * m), ah = Math.max(H - TOP_PAD - BOT_PAD, 40) * (1 - 2 * m);
  const shiftPx = (TOP_PAD - BOT_PAD) / 2;     // centre of the free area sits this far below the canvas centre
  const target = new THREE.Vector3().addScaledVector(xc, c[0]).addScaledVector(yc, c[1]).addScaledVector(zc, c[2]);
  const diag = Math.max(b3.getSize(new THREE.Vector3()).length(), 10);
  if (cam.isOrthographicCamera) {
    const zoom = Math.min(aw / Math.max(mx[0] - mn[0], 1e-3), ah / Math.max(mx[1] - mn[1], 1e-3));
    target.addScaledVector(yc, shiftPx / zoom);
    return { target, pos: target.clone().addScaledVector(zc, 2 * diag + 500), zoom };
  }
  const tanV = Math.tan(THREE.MathUtils.degToRad(cam.fov / 2)), tanVa = tanV * ah / H, tanHa = tanV * aw / H;
  let d = 0;
  for (const p of P) {
    const x = p[0] - c[0], y = p[1] - c[1], z = p[2] - c[2];
    d = Math.max(d, z + Math.abs(x) / tanHa, z + Math.abs(y) / tanVa);
  }
  target.addScaledVector(yc, shiftPx * 2 * d * tanV / H);
  return { target, pos: target.clone().addScaledVector(zc, d), zoom: 1 };
}
function animateTo(to, dur = 380) {
  anim = { from: { pos: camera.position.clone(), target: controls.target.clone(), zoom: camera.zoom }, to, t0: performance.now(), dur };
}
function stepAnim(now) {
  if (!anim) return;
  const k = Math.min(1, (now - anim.t0) / anim.dur), e = 1 - Math.pow(1 - k, 3);
  const { from, to } = anim;
  const o0 = from.pos.clone().sub(from.target), o1 = to.pos.clone().sub(to.target);
  const l0 = o0.length(), l1 = o1.length(), d0 = o0.normalize(), d1 = o1.normalize();
  const q = new THREE.Quaternion().setFromUnitVectors(d0, d1);
  const dir = d0.clone().applyQuaternion(new THREE.Quaternion().slerp(q, e));
  const tg = from.target.clone().lerp(to.target, e);
  camera.position.copy(tg).addScaledVector(dir, l0 + (l1 - l0) * e);
  controls.target.copy(tg);
  if (camera.isOrthographicCamera && to.zoom) {
    camera.zoom = Math.exp(Math.log(from.zoom) + (Math.log(to.zoom) - Math.log(from.zoom)) * e);
    camera.updateProjectionMatrix();
  }
  if (k >= 1) anim = null;
}
function setView(v, instant) {
  resize();
  curView = v;
  document.querySelectorAll('#view-tools [data-view]').forEach((b) => b.classList.toggle('on', b.dataset.view === v));
  const f = computeFit(DIRS[v], frameBox3(), camera);
  if (instant) { camera.position.copy(f.pos); controls.target.copy(f.target); camera.zoom = f.zoom; camera.updateProjectionMatrix(); controls.update(); }
  else animateTo(f);
}
function fit() {
  resize();
  const dir = camera.position.clone().sub(controls.target).normalize();
  animateTo(computeFit([dir.x, dir.y, dir.z], frameBox3(), camera));
}
function setOrtho(on) {
  const target = controls.target.clone(), off = camera.position.clone().sub(target);
  const dist = off.length(), dir = off.normalize(), tanV = Math.tan(THREE.MathUtils.degToRad(persp.fov / 2));
  if (on && camera !== ortho) {
    ortho.zoom = H / (2 * dist * tanV); ortho.position.copy(target).addScaledVector(dir, dist); ortho.updateProjectionMatrix(); camera = ortho;
  } else if (!on && camera !== persp) {
    persp.position.copy(target).addScaledVector(dir, H / (2 * ortho.zoom * tanV)); camera = persp;
  }
  anim = null; controls.object = camera; controls.update();
  $('ortho').classList.toggle('on', camera === ortho); store.set('ortho', camera === ortho);
}
controls.addEventListener('start', () => { anim = null; hideTip(); document.querySelectorAll('#view-tools [data-view]').forEach((b) => b.classList.remove('on')); });

document.querySelectorAll('#view-tools [data-view]').forEach((b) => (b.onclick = () => setView(b.dataset.view)));
$('fit').onclick = fit;
$('ortho').onclick = () => setOrtho(camera !== ortho);
const toggleBox = () => { const b = $('toggle-box'); b.classList.toggle('on'); boxGroup.visible = b.classList.contains('on'); store.set('boxlines', boxGroup.visible); };
$('toggle-box').onclick = toggleBox;
function setEdges(on) {
  showEdges = on; store.set('edges', on); $('edges-btn').classList.toggle('on', on);
  content.traverse((o) => { if (o.userData.edge) o.visible = on; });
}
function setXray(on) {
  xray = on; $('xray-btn').classList.toggle('on', on);
  content.traverse((o) => {
    if (o.isMesh && !o.userData.cap) { o.material.transparent = on; o.material.opacity = on ? 0.28 : 1; o.material.depthWrite = !on; o.material.needsUpdate = true; }
    if (o.isMesh && o.userData.cap) o.visible = !on;
  });
}
$('edges-btn').onclick = () => setEdges(!showEdges);
$('xray-btn').onclick = () => setXray(!xray);
function setFrame(m) {
  frameMode = m; store.set('frame', m);
  document.querySelectorAll('#frame button').forEach((b) => b.classList.toggle('on', b.dataset.v === m));
}
document.querySelectorAll('#frame button').forEach((b) => (b.onclick = () => { setFrame(b.dataset.v); fit(); }));

/* ---- models */
async function showGLB(url, offset, label) {
  const r = await fetch(url);
  if (!r.ok) throw new Error('could not load model');
  const gltf = await loader.parseAsync(await r.arrayBuffer(), '');
  content.clear(); hoverObj = null;
  const caps = [], edges = [];
  let tris = 0;
  gltf.scene.traverse((o) => { if (o.isMesh) tris += (o.geometry.index ? o.geometry.index.count : o.geometry.attributes.position.count) / 3; });
  const fine = tris < 2.5e6;                   // smooth shading + feature edges unless the scene is huge
  const gcache = new Map();                    // copies of a part share one geometry in the file -> process it once
  gltf.scene.traverse((o) => {
    if (!o.isMesh) return;
    const vc = !!o.geometry.attributes.color;
    if (fine) {
      let c = gcache.get(o.geometry.uuid);
      if (!c) {
        const g = toCreasedNormals(o.geometry, THREE.MathUtils.degToRad(28));      // smooth curves, sharp real edges
        c = { g, e: new THREE.EdgesGeometry(g, 28) }; gcache.set(o.geometry.uuid, c);
      }
      o.geometry = c.g;
      const ln = new THREE.LineSegments(c.e, edgeMat);
      ln.userData.edge = true; ln.visible = showEdges; edges.push([o, ln]);
    }
    o.material = new THREE.MeshStandardMaterial({ vertexColors: vc, color: vc ? 0xffffff : 0x8fa3bf, roughness: 0.55, metalness: 0,
      flatShading: !fine, side: THREE.FrontSide, transparent: xray, opacity: xray ? 0.28 : 1, depthWrite: !xray,
      polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 });         // edges win the depth test
    // section caps: back faces drawn unlit in the part colour, visible only where the section plane cuts
    const cap = new THREE.Mesh(o.geometry, new THREE.MeshBasicMaterial({ vertexColors: vc, color: vc ? 0xd8d8d8 : 0x8fa3bf, side: THREE.BackSide }));
    cap.userData.cap = true; caps.push([o, cap]);
  });
  caps.forEach(([o, cap]) => o.add(cap));
  edges.forEach(([o, ln]) => o.add(ln));
  if (offset) gltf.scene.position.set(...offset);
  content.add(gltf.scene);
  clipOn = null; applySection();
  setLabel(label);
  return r;
}
function setLabel(html) { const el = $('view-label'); if (!html) { el.classList.add('hidden'); return; } el.innerHTML = html; el.classList.remove('hidden'); }

/* ---- picking: hover info, double-click focus */
const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
let hoverObj = null, lastMove = 0, dragging = false;
function pick(ev) {
  const r = renderer.domElement.getBoundingClientRect();
  ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
  ray.setFromCamera(ndc, camera);
  const meshes = [];
  content.traverse((o) => { if (o.isMesh && !o.userData.cap) meshes.push(o); });
  const cut = sectionActive() ? sectionHeight() : Infinity;
  return ray.intersectObjects(meshes, false).find((h) => h.point.z <= cut + 1e-6) || null;
}
function hideTip() { $('tip').classList.add('hidden'); setHover(null); }
function partOf(name) { return parts.find((p) => name === p.name || name.startsWith(p.name + '_')); }
function setHover(obj, ev, hit) {
  if (hoverObj && hoverObj !== obj) { hoverObj.material.emissive.setHex(0x000000); }
  document.querySelectorAll('.part.hot').forEach((e) => e.classList.remove('hot'));
  hoverObj = obj;
  const tip = $('tip');
  if (!obj) { tip.classList.add('hidden'); return; }
  obj.material.emissive.setHex(0x1d3a5c);
  const name = obj.name || obj.parent?.name || 'part';
  const p = partOf(name); if (p?._el) p._el.classList.add('hot');
  const row = lastResult && content.userData.kind === 'result' ? (lastResult.s.parts || []).find((x) => x.part === name) : null;
  let html = `<b>${esc(name)}</b>`;
  if (row) html += `<br><span class="k">HP penalty</span> ${row.hp_penalty} · <span class="k">nearest part</span> ${row.nearest_part_mm} mm`;
  html += `<br><span class="k">height at cursor</span> ${hit.point.z.toFixed(1)} mm`;
  tip.innerHTML = html;
  const sr = $('stage').getBoundingClientRect();
  tip.style.left = `${Math.min(ev.clientX - sr.left, sr.width - 260)}px`; tip.style.top = `${ev.clientY - sr.top}px`;
  tip.classList.remove('hidden');
}
let downAt = null;
renderer.domElement.addEventListener('pointerdown', (ev) => { dragging = true; downAt = [ev.clientX, ev.clientY]; hideTip(); });
renderer.domElement.addEventListener('pointerup', (ev) => {
  if (!pickFor || !downAt || Math.hypot(ev.clientX - downAt[0], ev.clientY - downAt[1]) > 4 || !previewR) return;
  const h = pick(ev);
  if (!h || !h.face) return;
  const nw = h.face.normal.clone().transformDirection(h.object.matrixWorld);       // world = R · local
  const R = previewR, n = [0, 1, 2].map((j) => R[0][j] * nw.x + R[1][j] * nw.y + R[2][j] * nw.z);   // local = Rᵀ · world
  const p = pickFor; pickFor = null;
  p.rules.cosmetic = [...(p.rules.cosmetic || []), n.map((x) => +x.toFixed(5))].slice(-6);
  renderParts(); saveRules(p); preview(p, true);
});
window.addEventListener('pointerup', () => { dragging = false; });
renderer.domElement.addEventListener('pointermove', (ev) => {
  if (dragging || anim) return;
  const now = performance.now(); if (now - lastMove < 45) return; lastMove = now;
  const h = pick(ev);
  setHover(h ? h.object : null, ev, h);
});
renderer.domElement.addEventListener('pointerleave', () => hideTip());
renderer.domElement.addEventListener('dblclick', (ev) => {
  const h = pick(ev);
  if (!h) { fit(); return; }
  const off = camera.position.clone().sub(controls.target);
  const to = { target: h.point.clone(), pos: h.point.clone().add(off), zoom: camera.zoom };
  if (camera.isOrthographicCamera) to.zoom = camera.zoom * 1.6;
  else to.pos = h.point.clone().addScaledVector(off.clone().normalize(), off.length() / 1.6);
  animateTo(to);
});

/* ---- section plane */
const plane = new THREE.Plane(new THREE.Vector3(0, 0, -1), 0);
let sectionPinned = false, sectionTemp = null, sectionH = 0, clipOn = null;
const sectionActive = () => sectionPinned || sectionTemp !== null;
const sectionHeight = () => (sectionTemp !== null ? sectionTemp : sectionH);
function areaAt(z) {
  const cs = lastResult?.s?.cross_section; if (!cs || content.userData.kind !== 'result') return null;
  const k = Math.floor(z / cs.dz_mm); return k >= 0 && k < cs.after.length ? cs.after[k] : null;
}
function applySection() {
  const on = sectionActive(), h = sectionHeight();
  plane.constant = h;
  if (clipOn !== on) {
    content.traverse((o) => { if (o.isMesh) { o.material.clippingPlanes = on ? [plane] : null; o.material.needsUpdate = true; } });
    edgeMat.clippingPlanes = on ? [plane] : null; edgeMat.needsUpdate = true;
    clipOn = on;
  }
  sectionGroup.visible = on; sectionGroup.position.z = h;
  $('section-btn').classList.toggle('on', sectionPinned);
  $('section-bar').classList.toggle('hidden', !sectionPinned);
  if (sectionPinned) $('section').value = sectionH;
  const a = areaAt(h);
  $('section-v').textContent = `${h.toFixed(1)} mm${a !== null ? ` · ${a.toFixed(1)} cm² fused` : ''}`;
  if (lastResult) drawPin();
}
function toggleSection(force) {
  sectionPinned = force !== undefined ? force : !sectionPinned;
  if (sectionPinned && !sectionH) {
    const cs = lastResult?.s?.cross_section;
    const b = frameBox3();
    sectionH = cs && content.userData.kind === 'result' ? cs.metrics_after.critical_height_mm + 0.5 : (b.min.z + b.max.z) / 2;
  }
  applySection();
}
$('section-btn').onclick = () => toggleSection();
$('section-off').onclick = () => toggleSection(false);
$('section').oninput = (e) => { sectionH = +e.target.value; applySection(); };

document.addEventListener('keydown', (e) => {
  if (e.target.closest && e.target.closest('input, select, textarea')) return;
  if (e.metaKey || e.ctrlKey || e.altKey || document.querySelector('dialog[open]')) return;
  const k = e.key.toLowerCase();
  if (['1', '2', '3', '4'].includes(k)) setView(['iso', 'top', 'front', 'side'][+k - 1]);
  else if (k === 'f') fit();
  else if (k === 'o') setOrtho(camera !== ortho);
  else if (k === 'b') toggleBox();
  else if (k === 'e') setEdges(!showEdges);
  else if (k === 'x') setXray(!xray);
  else if (k === 's') toggleSection();
  else if (k === 'escape') { if (pickFor) { pickFor = null; renderParts(); setLabel(''); } else toggleSection(false); }
  else if (sectionPinned && (k === 'arrowup' || k === 'arrowdown')) {
    sectionH = Math.max(0, Math.min(boxDims()[2], sectionH + (k === 'arrowup' ? 1 : -1) * (e.shiftKey ? 10 : 1)));
    applySection(); e.preventDefault();
  }
});

/* ================================================================== settings */
const SETTINGS_IDS = ['bx', 'by', 'bz', 'gap', 'wxy', 'wz', 'quality', 'priority', 'orient', 'attempts', 'meshstep', 'dense-gap',
  'g-look', 'g-accuracy', 'g-mechanical', 'csx', 'search', 'cage-vol', 'cage-bar', 'cage-gap', 'diag-min', 'diag-max'];
const CHECK_IDS = ['dense', 'cs', 'cage', 'floor', 'compact', 'diag'];

const HP_PENALTY_HELP = 'HP penalty = how far a part orientation is from the HP guide ideal (0 = ideal). It is the weighted sum of the rule terms '
  + '(stair-stepping, top / last / first area, height, plate, thin & long, cylinders / holes, diagonal finish, cosmetic faces), weighted by the part goal. '
  + 'Typical: < 0.3 very good, 0.3–1 compromise, > 1 rules clearly violated (often because the box is too small).';
const DENSITY_HELP = 'Packing density = part volume / (box floor area × used build height). In brackets: the same against the full box. '
  + 'Lower third = share of the part volume in the lowest third of the box height. Typical MJF builds: 8–15 % of the used height.';
function showDensity(s) {
  const el = $('density-label'), d = s.density;
  if (!d || !s.placed) { el.classList.add('hidden'); return; }
  const lt = d.thirds_share ? `<span>lower third <b>${Math.round(100 * d.thirds_share[0])} %</b> of the part volume</span>` : '';
  const c = s.compaction;
  const cm = c && c.height_before_mm > c.height_after_mm + 0.05 ? `<span>compaction ${c.height_before_mm.toFixed(0)} → ${c.height_after_mm.toFixed(0)} mm</span>` : '';
  el.innerHTML = `<div class="dl-main"><small>Packing density</small><b>${(100 * d.used).toFixed(1)} %</b></div>`
    + `<div class="dl-sub"><span>${(100 * d.box).toFixed(1)} % of the full box</span><span>height <b>${s.used_height_mm.toFixed(0)} mm</b> of ${s.settings.box[2].toFixed(0)}</span>${lt}${cm}</div>`;
  el.title = DENSITY_HELP;
  el.classList.remove('hidden');
}
const QUALITY_HINT = (q) => q < 0.15
  ? 'Pure packing: orientations are chosen only for fit, parts go corner-first and as dense as the gap allows.'
  : q < 0.6
    ? 'Blend: HP orientation rules weigh in, orientations far from the HP optimum are dropped, parts drift away from the walls, dense parts get extra spacing.'
    : 'HP rules dominate: only near-optimal orientations, parts centred, thin & long parts at the bottom. Fewer parts per build.';
const PRIORITY_HINT = {
  balanced: 'Preset: equal weight on the three goals; HP recommends the Balanced print mode.',
  look: 'Preset: avoid stair-stepping (surfaces 0–20° to horizontal) and big last-fused areas; tilt rather than lay flat.',
  accuracy: 'Preset: holes and cylinders vertical (round in XY), plates flat, long parts by the 10:1 / 200 mm rule, critical parts centred.',
  mechanical: 'Preset: low parts, short build, low packing density; use the Mechanical print mode.',
  custom: 'Custom mix: the rule weights of the three goals are blended by these shares. Each goal still contains all HP rules, weighted differently.',
};

function syncGoals() {
  const pr = $('priority').value, locked = pr !== 'custom';
  if (locked) { const e = CFG.emphasis_presets[pr]; GOALS.forEach((g) => ($(`g-${g}`).value = e[g])); }
  GOALS.forEach((g) => ($(`g-${g}`).disabled = locked));
  $('goals').classList.toggle('locked', locked);
  $('unlock').classList.toggle('hidden', !locked);
  $('lock-state').textContent = locked ? '🔒 locked by preset' : 'custom';
  const v = GOALS.map((g) => +$(`g-${g}`).value), tot = v.reduce((a, b) => a + b, 0) || 1;
  GOALS.forEach((g, i) => ($(`g-${g}-v`).textContent = `${v[i]} · ${Math.round((100 * v[i]) / tot)} %`));
  $('priority-hint').textContent = PRIORITY_HINT[pr] || '';
}
function syncOutputs() {
  $('gap-v').textContent = `${(+$('gap').value).toFixed(1)} mm`;
  $('wxy-v').textContent = `${$('wxy').value} mm`;
  $('wz-v').textContent = `${$('wz').value} mm`;
  const q = +$('quality').value / 100;
  $('quality-v').textContent = `${Math.round(q * 100)} %`;
  $('quality-hint').textContent = QUALITY_HINT(q);
  $('csx-v').textContent = +$('csx').value ? `+${$('csx').value} mm` : 'none (keep height)';
  $('csx').disabled = !$('cs').checked; $('csx-wrap').classList.toggle('off', !$('cs').checked);
  ['diag-min', 'diag-max'].forEach((id) => ($(id).disabled = !$('diag').checked));
  syncGoals();
}
function saveSettings() {
  const s = {};
  SETTINGS_IDS.forEach((id) => (s[id] = $(id).value));
  CHECK_IDS.forEach((id) => (s[id] = $(id).checked));
  s.grouping = document.querySelector('#grouping .on')?.dataset.v || 'mixed';
  s.v24 = true;
  store.set('settings', s);
}
const emphasis = () => Object.fromEntries(GOALS.map((g) => [g, +$(`g-${g}`).value]));
function gatherSettings() {
  return {
    box: boxDims(), gap: +$('gap').value, wall_xy: +$('wxy').value, wall_z: +$('wz').value,
    quality: +$('quality').value / 100, priority: $('priority').value, emphasis: emphasis(),
    grouping: document.querySelector('#grouping .on')?.dataset.v || 'mixed',
    orient_level: $('orient').value, attempts: Math.max(1, +$('attempts').value || 1),
    dense_gap: $('dense').checked ? +$('dense-gap').value : 0,
    cross_section: $('cs').checked, cs_extra_height: +$('csx').value, search: $('search').value,
    cage_small: $('cage').checked, cage_volume: +$('cage-vol').value, cage_bar: +$('cage-bar').value, cage_gap: +$('cage-gap').value,
    floor_first: $('floor').checked, compact: $('compact').checked,
    diag_finish: $('diag').checked, diag_min: Math.min(+$('diag-min').value, +$('diag-max').value), diag_max: Math.max(+$('diag-min').value, +$('diag-max').value),
  };
}
let prevTimer = null;
function changed(e) {
  const id = e?.target?.id || '';
  if (id === 'priority' && $('priority').value === 'custom') {
    const c = store.get('customEmph', null);
    if (c) GOALS.forEach((g) => ($(`g-${g}`).value = c[g]));
  }
  if (id.startsWith('g-')) store.set('customEmph', emphasis());
  syncOutputs(); syncPreset(); drawBox(); saveSettings();
  if ((id === 'priority' || id.startsWith('g-')) && currentPreview && content.userData.kind === 'preview') {
    clearTimeout(prevTimer); prevTimer = setTimeout(() => preview(currentPreview, true), 250);
  }
}
$('unlock').onclick = () => {
  store.set('customEmph', emphasis());
  $('priority').value = 'custom'; changed({ target: $('priority') });
};
function syncPreset() {
  const b = boxDims(), pre = $('preset');
  if (CFG.presets[pre.value] && CFG.presets[pre.value].every((v, i) => Math.abs(v - b[i]) < 0.01)) return;
  const hit = Object.entries(CFG.presets).find(([, v]) => v.every((x, i) => Math.abs(x - b[i]) < 0.01));
  pre.value = hit ? hit[0] : 'custom';
}

async function init() {
  CFG = await (await fetch('/api/config')).json();
  const pre = $('preset');
  pre.innerHTML = Object.keys(CFG.presets).map((k) => `<option>${esc(k)}</option>`).join('') + '<option value="custom">custom size</option>';
  pre.onchange = () => { const v = CFG.presets[pre.value]; if (v) { [$('bx').value, $('by').value, $('bz').value] = v; changed(); } };
  $('priority').innerHTML = Object.entries(CFG.priorities).map(([k, v]) => `<option value="${k}">${esc(v)}</option>`).join('');
  const d = CFG.defaults, e0 = CFG.emphasis_presets.balanced;
  const def = { bx: d.box[0], by: d.box[1], bz: d.box[2], gap: d.gap, wxy: d.wall_xy, wz: d.wall_z, quality: Math.round(d.quality * 100),
    priority: d.priority, orient: d.orient_level, attempts: d.attempts, meshstep: 'tessellated', 'dense-gap': d.dense_gap, dense: true,
    'g-look': e0.look, 'g-accuracy': e0.accuracy, 'g-mechanical': e0.mechanical, cs: d.cross_section, csx: d.cs_extra_height, search: d.search, grouping: d.grouping,
    cage: d.cage_small, 'cage-vol': d.cage_volume, 'cage-bar': d.cage_bar, 'cage-gap': d.cage_gap,
    floor: d.floor_first, compact: d.compact, diag: d.diag_finish, 'diag-min': d.diag_min, 'diag-max': d.diag_max };
  const stored = store.get('settings', null) || {};
  if (!stored.v24) { delete stored.attempts; stored.v24 = true; }        // 2.4: 4 Monte Carlo attempts by default
  const s = { ...def, ...stored };
  if (!CFG.priorities[s.priority]) s.priority = 'balanced';
  SETTINGS_IDS.forEach((id) => { if (s[id] !== undefined) $(id).value = s[id]; });
  CHECK_IDS.forEach((id) => ($(id).checked = !!s[id]));
  document.querySelectorAll('#grouping button').forEach((b) => b.classList.toggle('on', b.dataset.v === s.grouping));
  document.querySelectorAll('#grouping button').forEach((b) => (b.onclick = () => {
    document.querySelectorAll('#grouping button').forEach((x) => x.classList.toggle('on', x === b)); saveSettings();
  }));
  [...SETTINGS_IDS, ...CHECK_IDS].forEach((id) => $(id).addEventListener('input', changed));
  $('toggle-box').classList.toggle('on', store.get('boxlines', true));
  $('ortho').classList.toggle('on', camera === ortho);
  $('edges-btn').classList.toggle('on', showEdges);
  setFrame(frameMode);
  syncOutputs(); syncPreset(); drawBox(); resize(); setView('iso', true);
  parts = await (await fetch('/api/parts')).json();
  renderParts();
  // a page reload keeps the last finished result
  try {
    const r = await fetch('/api/jobs/latest');
    if (r.ok) { const d = await r.json(); if (d.summary) { pill('done', 'done'); showResult(d.id, d.summary); } }
  } catch { /* no result yet */ }
}

/* ================================================================== parts */
const CLASS_LABEL = { long_thin: 'thin & long', plate: 'plate', cylindrical: 'cylindrical', dense: 'dense' };

function renderParts() {
  const box = $('parts');
  box.innerHTML = '';
  $('parts-head').classList.toggle('hidden', parts.length === 0);
  for (const p of parts) {
    const el = document.createElement('div');
    p._el = el;
    el.className = 'part' + (p.loading ? ' loading' : '');
    if (p.loading) {
      el.innerHTML = `<span class="swatch" style="background:#888"></span><div><div class="pname">${esc(p.name)}</div><div class="pmeta">${p.error ? '⚠ ' + esc(p.error) : 'loading & analysing …'}</div></div>
        <div class="pbtns">${p.error ? '<button class="icon" title="dismiss">×</button>' : ''}</div>`;
      if (p.error) el.querySelector('.icon').onclick = () => { parts = parts.filter((x) => x !== p); renderParts(); };
      box.appendChild(el); continue;
    }
    const i = p.info;
    const badges = [...(i.classes || []).map((c) => `<span class="badge ${c}">${CLASS_LABEL[c] || c}</span>`),
      i.holes ? `<span class="badge holes">${i.holes} hole${i.holes > 1 ? 's' : ''}</span>` : ''].join('');
    el.innerHTML = `
      <span class="swatch" style="background:${p.color}"></span>
      <div>
        <div class="pname">${esc(p.name)}</div>
        <div class="pmeta">${i.dims.join(' × ')} mm${i.volume_cm3 ? ` · ${i.volume_cm3} cm³` : ''}${i.wall_mm ? ` · wall ≈ ${i.wall_mm} mm` : ''} · ${i.brep ? 'B-rep' : 'mesh'}</div>
        <div class="badges">${badges}</div>
      </div>
      <div class="pbtns">
        <button class="icon pcfg ${ownSettings(p) ? 'on' : ''}" title="part-specific settings">⚙</button>
        <button class="icon prev" title="preview in HP orientation">👁</button>
        <button class="icon crit ${p.rules.critical ? 'on' : ''}" title="critical part: centre of the build (HP p10)">★</button>
        <button class="icon del" title="remove">×</button>
      </div>
      <div class="pctl">
        <span class="muted">Qty</span><input class="qty" type="number" min="0" max="999" value="${p.qty}" aria-label="quantity">
        <span class="muted">Orient.</span><select class="orient" aria-label="orientation rule">${Object.entries(CFG.orient_rules).map(([k, v]) => `<option value="${k}" ${p.rules.orientation === k ? 'selected' : ''}>${esc(v)}</option>`).join('')}</select>
      </div>
      <div class="pset ${p._open ? '' : 'hidden'}">
        <div class="pgrid">
          <span class="muted">Goal</span>
          <select class="pgoal" aria-label="part goal"><option value="build">as build</option>${Object.entries(CFG.priorities).map(([k, v]) => `<option value="${k}" ${p.rules.priority === k ? 'selected' : ''}>${esc(v)}</option>`).join('')}</select>
          <span class="muted">Quality</span>
          <div class="row"><select class="pqm" aria-label="part quality mode"><option value="build">as build</option><option value="own" ${p.rules.quality != null ? 'selected' : ''}>own</option></select>
            <input class="pq ${p.rules.quality != null ? '' : 'hidden'}" type="range" min="0" max="100" step="5" value="${Math.round(100 * (p.rules.quality ?? 0.5))}" aria-label="part quality"><output class="pqv">${p.rules.quality != null ? Math.round(100 * p.rules.quality) + ' %' : ''}</output></div>
          <span class="muted">Gap</span>
          <div class="row"><input class="pgap" type="number" min="0" max="50" step="0.5" placeholder="as build" value="${p.rules.gap ?? ''}" aria-label="part gap"><span class="muted">mm</span></div>
        </div>
        <div class="pemph ${p.rules.priority === 'custom' ? '' : 'hidden'}">${GOALS.map((g) => `<label class="mini"><span>${esc(CFG.goals[g])}</span><input type="range" min="0" max="100" step="5" data-g="${g}" value="${(p.rules.emphasis || CFG.emphasis_presets.balanced)[g]}"></label>`).join('')}</div>
        <label class="check"><input class="phole" type="checkbox" ${p.rules.holes_critical ? 'checked' : ''}> holes / threads critical <span class="muted">(hole axes vertical ×3, HP p13)</span></label>
        <div class="row cosrow"><button class="ghost small ppick">${pickFor === p ? 'click the face …' : 'Pick cosmetic face'}</button>
          <span class="muted">${(p.rules.cosmetic || []).length ? `${p.rules.cosmetic.length} marked → faces down (HP p6)` : 'visible surface faces down'}</span>
          ${(p.rules.cosmetic || []).length ? '<button class="ghost small pclear">clear</button>' : ''}</div>
      </div>`;
    el.querySelector('.qty').oninput = (e) => { p.qty = Math.max(0, parseInt(e.target.value || '0', 10)); renderCount(); };
    el.querySelector('.orient').onchange = (e) => { p.rules.orientation = e.target.value; preview(p); };
    el.querySelector('.crit').onclick = (e) => { p.rules.critical = !p.rules.critical; e.target.classList.toggle('on', p.rules.critical); };
    el.querySelector('.prev').onclick = () => preview(p);
    el.querySelector('.pcfg').onclick = () => { p._open = !p._open; renderParts(); };
    const upd = () => { saveRules(p); preview(p, true); el.querySelector('.pcfg').classList.toggle('on', ownSettings(p)); };
    el.querySelector('.pgoal').onchange = (e) => {
      const v = e.target.value;
      if (v === 'build') delete p.rules.priority; else p.rules.priority = v;
      if (v === 'custom' && !p.rules.emphasis) p.rules.emphasis = { ...emphasis() };
      el.querySelector('.pemph').classList.toggle('hidden', v !== 'custom'); upd();
    };
    el.querySelectorAll('.pemph input').forEach((inp) => (inp.onchange = () => {
      p.rules.emphasis = Object.fromEntries([...el.querySelectorAll('.pemph input')].map((x) => [x.dataset.g, +x.value])); upd();
    }));
    el.querySelector('.pqm').onchange = (e) => {
      if (e.target.value === 'build') delete p.rules.quality; else p.rules.quality = +el.querySelector('.pq').value / 100;
      el.querySelector('.pq').classList.toggle('hidden', e.target.value === 'build');
      el.querySelector('.pqv').textContent = p.rules.quality != null ? `${Math.round(100 * p.rules.quality)} %` : ''; upd();
    };
    el.querySelector('.pq').oninput = (e) => { p.rules.quality = +e.target.value / 100; el.querySelector('.pqv').textContent = `${e.target.value} %`; };
    el.querySelector('.pq').onchange = upd;
    el.querySelector('.pgap').onchange = (e) => { const v = parseFloat(e.target.value); if (v > 0) p.rules.gap = v; else delete p.rules.gap; upd(); };
    el.querySelector('.phole').onchange = (e) => { if (e.target.checked) p.rules.holes_critical = true; else delete p.rules.holes_critical; upd(); };
    el.querySelector('.ppick').onclick = async () => {
      if (pickFor === p) { pickFor = null; renderParts(); return; }
      if (currentPreview !== p || content.userData.kind !== 'preview') await preview(p);
      pickFor = p; p._open = true; renderParts();
      setLabel('<b>Pick the cosmetic face</b>: click the visible surface on the part · Esc cancels');
    };
    const pc_ = el.querySelector('.pclear');
    if (pc_) pc_.onclick = () => { delete p.rules.cosmetic; renderParts(); upd(); };
    el.querySelector('.del').onclick = async () => { await fetch(`/api/part/${p.uid}`, { method: 'DELETE' }); parts = parts.filter((x) => x !== p); renderParts(); };
    box.appendChild(el);
  }
  renderCount();
}
function ownSettings(p) {
  const r = p.rules || {};
  return !!(r.priority || r.quality != null || r.gap || r.holes_critical || (r.cosmetic || []).length);
}
async function saveRules(p) {
  try { await fetch(`/api/part/${p.uid}/rules`, { method: 'POST', body: JSON.stringify(p.rules) }); } catch { /* offline */ }
}
function renderCount() {
  const total = parts.reduce((a, p) => a + (p.loading ? 0 : +p.qty || 0), 0);
  $('parts-count').textContent = parts.length ? `· ${parts.length} types, ${total} pcs` : '';
  $('pack').disabled = !parts.some((p) => !p.loading && p.qty > 0) || !!job;
}

async function preview(p, keepView) {
  $('density-label').classList.add('hidden');
  const [X, Y] = boxDims();
  if (currentPreview !== p || content.userData.kind !== 'preview') keepView = false;   // a new part is always framed
  currentPreview = p;
  const e = emphasis(), pr = $('priority').value;
  const url = `/api/part/${p.uid}/glb?priority=${pr}&look=${e.look}&accuracy=${e.accuracy}&mechanical=${e.mechanical}&rules=${encodeURIComponent(JSON.stringify(p.rules || {}))}`;
  try {
    const r = await showGLB(url, [X / 2, Y / 2, 0], '');
    content.userData.kind = 'preview';
    previewR = JSON.parse(r.headers.get('X-Rotation') || 'null');
    const terms = JSON.parse(r.headers.get('X-HP-Terms') || '{}');
    const ext = JSON.parse(r.headers.get('X-Extents') || '[]');
    const t = Object.entries(terms).filter(([, v]) => v > 0.005).map(([k, v]) => `${k} ${v}`).join(' · ') || 'no penalties';
    setLabel(`<b>${esc(p.name)}</b> — ${p.rules.orientation === 'auto' ? 'HP-best orientation' : esc(CFG.orient_rules[p.rules.orientation])} for “${esc(p.rules.priority ? CFG.priorities[p.rules.priority] + ' (part)' : CFG.priorities[pr])}”<br>
      ${ext.join(' × ')} mm · HP penalty ${(+r.headers.get('X-HP-Penalty')).toFixed(2)} <span style="opacity:.75">(${t})</span>`);
    if (!keepView) setView(curView);
  } catch (err) { setLabel('⚠ ' + esc(err.message)); }
}

async function uploadFiles(files) {
  for (const f of files) {
    const ph = { name: f.name, loading: true };
    parts.push(ph); renderParts();
    try {
      const r = await fetch('/api/upload?name=' + encodeURIComponent(f.name), { method: 'POST', body: f });
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || 'upload failed');
      parts.splice(parts.indexOf(ph), 1, ...data);
      renderParts();
      if (data[0]) preview(data[0]);
    } catch (e) { ph.error = e.message; renderParts(); }
  }
}
const drop = $('drop');
drop.onclick = () => $('file').click();
drop.onkeydown = (e) => { if (e.key === 'Enter' || e.key === ' ') $('file').click(); };
$('file').onchange = (e) => { uploadFiles([...e.target.files]); e.target.value = ''; };
['dragenter', 'dragover'].forEach((ev) => document.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add('over'); }));
['dragleave', 'drop'].forEach((ev) => document.addEventListener(ev, (e) => { e.preventDefault(); if (ev === 'drop' || e.target === drop) drop.classList.remove('over'); }));
document.addEventListener('drop', (e) => { if (e.dataTransfer?.files?.length) uploadFiles([...e.dataTransfer.files]); });
$('clear-parts').onclick = async () => {
  for (const p of parts) if (p.uid) await fetch(`/api/part/${p.uid}`, { method: 'DELETE' });
  parts = []; renderParts(); content.clear(); content.userData.kind = null; setLabel(''); currentPreview = null;
};

/* ================================================================== packing job */
function pill(text, cls) { const el = $('status-pill'); el.textContent = text; el.title = text; el.className = 'pill ' + (cls || ''); }
function showResults(on) {
  $('results').classList.toggle('hidden', !on);
  $('main').classList.toggle('has-results', on);
  $('show-res').classList.toggle('hidden', on || !lastResult);
}
$('close-res').onclick = () => showResults(false);
$('show-res').onclick = () => showResults(true);

$('pack').onclick = async () => {
  const payload = {
    settings: gatherSettings(), mesh_in_step: $('meshstep').value,
    name: 'build_' + new Date().toISOString().slice(0, 16).replace(/[-:T]/g, ''),
    parts: parts.filter((p) => !p.loading).map((p) => ({ ...p.rules, uid: p.uid, qty: p.qty, orientation: p.rules.orientation, critical: !!p.rules.critical })),
  };
  const r = await fetch('/api/pack', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
  const d = await r.json();
  if (!r.ok) { pill(d.error || 'error', 'err'); return; }
  job = d.id; logLen = 0; $('log').textContent = ''; placeT0 = null; $('density-label').classList.add('hidden');
  $('pack').disabled = true; $('cancel').classList.remove('hidden'); $('progress').classList.remove('hidden');
  pill('packing …', 'run');
  poll();
};
$('cancel').onclick = () => job && fetch(`/api/job/${job}/cancel`, { method: 'POST' });

async function poll() {
  if (!job) return;
  let d;
  try { d = await (await fetch(`/api/job/${job}?since=${logLen}`)).json(); }
  catch { setTimeout(poll, 1500); return; }                                // one failed request must not stop the polling
  if (d.log?.length) { $('log').textContent += d.log.join('\n') + '\n'; logLen = d.log_len; $('log').scrollTop = 1e9; }
  const pr = d.progress || {};
  const el = d.elapsed, mmss = (x) => `${Math.floor(x / 60)}:${String(Math.round(x % 60)).padStart(2, '0')}`;
  let frac = 0, txt = '', left = null;
  if (pr.stage === 'cage') { txt = `building the small-parts cage (${pr.part})`; }
  else if (pr.stage === 'placing') {
    const done = pr.done ?? pr.index, total = pr.total_all ?? pr.total;
    frac = total ? done / total : 0;
    if (!placeT0 && done > 0) placeT0 = { t: el, n: done };
    if (placeT0 && done - placeT0.n >= 2) {                               // measured rate after a few parts
      const rate = (el - placeT0.t) / (done - placeT0.n);
      left = (total - done) * rate + (pr.estimate_s ? Math.max(0, pr.estimate_s * 0.15) : 10);
    } else if (pr.estimate_s) left = Math.max(5, pr.estimate_s - el);
    txt = `placing · ${done}/${total} parts packed${pr.part ? ` · ${pr.part}` : ''}`;
  } else if (pr.stage === 'compaction') {
    frac = 0.86 + 0.04 * Math.min(1, (pr.elapsed_s || 0) / (pr.budget_s || 30));
    left = Math.max(2, (pr.budget_s || 30) - (pr.elapsed_s || 0)) + 20;
    txt = `Monte Carlo compaction · build height ${pr.height0_mm?.toFixed(0)} → ${pr.height_mm?.toFixed(0)} mm`;
  } else if (pr.stage === 'cross-section') {
    frac = 0.9 + 0.08 * Math.min(1, (pr.elapsed_s || 0) / (pr.budget_s || 30));
    left = Math.max(2, (pr.budget_s || 30) - (pr.elapsed_s || 0)) + 3;
    txt = `cross-section optimizer · pass ${pr.pass_} · ${pr.index + 1}/${pr.total}`;
  } else if (pr.stage === 'writing') { frac = 0.99; left = 3; txt = 'writing the 3D view and report'; }
  if (pr.stage === 'placing') frac *= 0.86;
  if (left !== null) frac = Math.max(frac, el / (el + left));
  $('progress').querySelector('.bar div').style.width = `${Math.round(Math.min(frac, 0.995) * 100)}%`;
  $('progress-t').textContent = `${txt} · ${mmss(el)} elapsed${left !== null ? ` · ≈ ${mmss(left)} left` : ''}`;
  pill(`packing ${Math.round(frac * 100)} %`, 'run');
  if (d.status === 'running') { setTimeout(poll, 700); return; }
  const id = job; job = null;
  $('cancel').classList.add('hidden'); $('progress').classList.add('hidden'); renderCount();
  if (d.status === 'done') { pill('done', 'done'); showResult(id, d.summary); }
  else if (d.status === 'cancelled') pill('cancelled', '');
  else { pill('error', 'err'); lastResult = null; showResults(true); $('stats').innerHTML = `<div class="warn">${esc(d.error || 'error')}</div>`; }
}

async function exportFile(id, kind, btn) {
  const label = btn.textContent;
  btn.disabled = true; btn.textContent = `generating ${kind.toUpperCase()} …`;
  try {
    const r = await fetch(`/api/job/${id}/export/${kind}`, { method: 'POST' });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'export failed');
    if (lastResult?.s?.files) lastResult.s.files[kind] = d.url;
    const a = document.createElement('a'); a.href = d.url; a.download = ''; document.body.appendChild(a); a.click(); a.remove();
    btn.textContent = label.replace(' ⇣', '') + (d.seconds ? ` ✓ ${d.seconds}s` : ' ✓');
  } catch (e) { btn.textContent = label; pill(e.message, 'err'); }
  btn.disabled = false;
}
function fmtGap(v) { return v === null || v === undefined || !isFinite(v) ? '–' : v.toFixed(1); }
async function showResult(id, s) {
  lastResult = { id, s };
  const st = [
    [`${s.placed}/${s.requested}`, 'parts placed'], [`${fmtGap(s.min_gap_mm)} mm`, 'smallest gap'],
    [`${s.used_height_mm.toFixed(0)} mm`, 'used height'],
    [`${((s.density?.used ?? s.fill_ratio) * 100).toFixed(1)} %`, 'packing density ⓘ'],
    [`${s.mean_hp_penalty != null ? s.mean_hp_penalty.toFixed(2) : '–'}`, 'mean HP penalty ⓘ'], [`${s.runtime_s}s`, 'run time']];
  const tipOf = (t) => t.startsWith('mean HP') ? HP_PENALTY_HELP : t.startsWith('packing density') ? DENSITY_HELP : '';
  $('stats').innerHTML = st.map(([b, t]) => `<div class="stat" ${tipOf(t) ? `title="${esc(tipOf(t))}"` : ''}><b>${b}</b><span>${t}</span></div>`).join('');
  showDensity(s);
  const f = s.files || {};
  // STEP / 3MF / image are generated only when pressed (fast packing); reports are ready
  const links = [['step', 'STEP assembly', true, 1], ['3mf', '3MF', false, 1], ['png', 'preview PNG', false, 1], ['csv', 'report CSV'], ['json', 'report JSON']];
  $('downloads').innerHTML = links.map(([k, t, main, lazy]) => lazy
    ? `<button class="dl ${main ? 'main' : ''}" data-k="${k}" title="${f[k] ? 'download' : 'generated when pressed'}">${t}${f[k] ? '' : ' ⇣'}</button>`
    : (f[k] ? `<a href="/api/job/${id}/file/${k}">${t}</a>` : '')).join('');
  $('downloads').querySelectorAll('button.dl').forEach((b) => (b.onclick = () => exportFile(id, b.dataset.k, b)));
  const un = $('unplaced');
  if (s.unplaced?.length) {
    const pp = (s.per_part || []).map((x) => `<li class="${x.placed < x.requested ? 'short' : ''}"><b>${esc(x.name)}</b> ${x.placed} / ${x.requested}</li>`).join('');
    un.innerHTML = `<b>Not everything fits:</b> ${s.placed} of ${s.requested} parts are in the box (shown), ${s.unplaced.length} did not fit.<ul class="fitlist">${pp}</ul>`;
    un.classList.remove('hidden');
  } else un.classList.add('hidden');
  $('advice').innerHTML = (s.advice || []).map((a) => `<li>${esc(a)}</li>`).join('');
  showResults(true);
  try {
    await showGLB(`/api/job/${id}/file/glb`, null, `<b>Result</b> — ${s.placed}/${s.requested} parts · min gap ${fmtGap(s.min_gap_mm)} mm · height ${s.used_height_mm.toFixed(0)} mm · ${esc(s.priority_text || '')}`);
    content.userData.kind = 'result';
  } catch { /* viewer optional */ }
  currentPreview = null;
  renderCS(s.cross_section);
  requestAnimationFrame(() => setView(curView === 'top' || curView === 'front' || curView === 'side' ? curView : 'iso'));
}

/* ---- cross-section chart (vertical: height up, fused area to the right) */
function nice(v) {
  if (v <= 0) return 1;
  const e = Math.pow(10, Math.floor(Math.log10(v))), f = v / e;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * e;
}
let csGeom = null;
function renderCS(cs) {
  const panel = $('cs-panel');
  if (!cs || !cs.after) { panel.classList.add('hidden'); return; }
  panel.classList.remove('hidden');
  const mb = cs.metrics_before, ma = cs.metrics_after, dz = cs.dz_mm;
  const delta = (a, b) => { const p = b ? (100 * (a - b)) / b : 0; return Math.abs(p) < 0.5 ? '<span class="delta flat">no change</span>' : `<span class="delta ${p < 0 ? 'good' : ''}">${p > 0 ? '+' : '−'}${Math.abs(p).toFixed(0)} %</span>`; };
  const tile = (label, a, b, unit, dec) => `<div class="stat"><b>${b !== undefined ? `${b.toFixed(dec)} → ` : ''}${a.toFixed(dec)}${unit}</b><span>${label}</span>${b !== undefined ? delta(a, b) : ''}</div>`;
  const T = (m) => [m.max_jump_cm2, m.peak_cm2, m.rss_jumps_cm2];
  const lab = ['largest jump between layers', 'peak fused area', 'all jumps (root-sum-square)'];
  $('cs-metrics').innerHTML = (mb
    ? T(ma).map((a, i) => tile(lab[i], a, T(mb)[i], ' cm²', 0)).join('')
      + `<div class="muted small" style="grid-column:1/-1">optimizer: ${cs.moves.vertical + cs.moves.relocate} moves (${cs.moves.vertical} vertical, ${cs.moves.relocate} relocated) in ${cs.runtime_s} s · height limit ${cs.height_limit_mm.toFixed(0)} mm · a single flat part starts with its full area, only tilting it would reduce that jump</div>`
    : T(ma).map((a, i) => tile(lab[i], a, undefined, ' cm²', 0)).join('')
      + '<div class="muted small" style="grid-column:1/-1">optimizer off · values per 1 mm of height</div>');
  $('cs-legend').innerHTML = mb ? '<span><i class="base"></i>after packing</span><span><i class="now"></i>after optimizer</span>' : '';

  const top = lastResult.s.used_height_mm;
  const yraw = Math.max(top, cs.height_limit_mm || 0) * 1.03 + 1, ys = nice(yraw / 5), ymax = Math.ceil(yraw / ys) * ys;
  const n = Math.min(cs.after.length, Math.ceil(ymax / dz));
  const vals = cs.after.slice(0, n).concat(cs.before ? cs.before.slice(0, n) : []);
  const xraw = Math.max(...vals, 1) * 1.04, xs = nice(xraw / 4), xmax = Math.ceil(xraw / xs) * xs;
  const Wv = 330, Hv = 300, ml = 36, mr = 10, mt = 8, mb2 = 30, pw = Wv - ml - mr, ph = Hv - mt - mb2;
  const sx = (v) => ml + (v / xmax) * pw, sy = (z) => mt + ph - (z / ymax) * ph;
  const line = (arr) => arr.slice(0, n).map((v, k) => `${k ? 'L' : 'M'}${sx(v).toFixed(1)},${sy((k + 0.5) * dz).toFixed(1)}`).join('');
  const xt = [], yt = [];
  for (let v = 0; v <= xmax + 1e-9; v += xs) xt.push(v);
  for (let v = 0; v <= ymax + 1e-9; v += ys) yt.push(v);
  const crit = (arr, m, cls) => { const k = Math.min(Math.round(m.critical_height_mm / dz), n - 1); return `<circle class="crit ${cls}" cx="${sx(arr[Math.max(k, 0)])}" cy="${sy(m.critical_height_mm)}" r="4.5"/>`; };
  const area = `M${sx(0)},${sy(0.5 * dz)}` + cs.after.slice(0, n).map((v, k) => `L${sx(v).toFixed(1)},${sy((k + 0.5) * dz).toFixed(1)}`).join('') + `L${sx(0)},${sy((n - 0.5) * dz)}Z`;
  $('cs-chart').innerHTML = `
    <svg viewBox="0 0 ${Wv} ${Hv}" role="img" aria-label="fused area per height">
      <g class="axis">
        ${xt.map((v) => `<line class="gridl" x1="${sx(v)}" x2="${sx(v)}" y1="${mt}" y2="${mt + ph}"/><text x="${sx(v)}" y="${mt + ph + 13}" text-anchor="middle">${+v.toFixed(1)}</text>`).join('')}
        ${yt.map((v) => `<line class="gridl" x1="${ml}" x2="${ml + pw}" y1="${sy(v)}" y2="${sy(v)}"/><text x="${ml - 5}" y="${sy(v) + 3.5}" text-anchor="end">${+v.toFixed(0)}</text>`).join('')}
        <text x="${ml + pw / 2}" y="${Hv - 2}" text-anchor="middle">fused area [cm²]</text>
        <text x="10" y="${mt + ph / 2}" text-anchor="middle" transform="rotate(-90 10 ${mt + ph / 2})">height [mm]</text>
      </g>
      <path class="a-now" d="${area}"/>
      ${cs.before ? `<path class="l-base" d="${line(cs.before)}"/>` : ''}
      <path class="l-now" d="${line(cs.after)}"/>
      ${cs.before ? crit(cs.before, mb, 'c-base') : ''}${crit(cs.after, ma, 'c-now')}
      <line id="cs-pin" class="pin" x1="${ml}" x2="${ml + pw}" y1="0" y2="0" visibility="hidden"/>
      <line id="cs-xh" class="xh" x1="${ml}" x2="${ml + pw}" y1="0" y2="0" visibility="hidden"/>
      <rect id="cs-hit" x="${ml}" y="${mt}" width="${pw}" height="${ph}" fill="transparent"/>
    </svg><div id="cs-tip" class="hidden"></div>`;
  const css = getComputedStyle(document.documentElement);
  $('cs-chart').querySelectorAll('.c-base').forEach((c) => c.setAttribute('fill', css.getPropertyValue('--series-base').trim()));
  $('cs-chart').querySelectorAll('.c-now').forEach((c) => c.setAttribute('fill', css.getPropertyValue('--accent').trim()));
  csGeom = { sy, ymax, mt, ph, dz, n, cs };
  const svg = $('cs-chart').querySelector('svg'), hit = $('cs-hit'), tip = $('cs-tip'), xh = $('cs-xh');
  const zOf = (ev) => {
    const r = svg.getBoundingClientRect(), y = ((ev.clientY - r.top) / r.height) * Hv;
    return Math.max(0, Math.min(ymax, ((mt + ph - y) / ph) * ymax));
  };
  hit.onmousemove = (ev) => {
    const z = zOf(ev), k = Math.min(Math.floor(z / dz), n - 1);
    xh.setAttribute('y1', sy(z)); xh.setAttribute('y2', sy(z)); xh.setAttribute('visibility', 'visible');
    const r = svg.getBoundingClientRect(), cr = $('cs-chart').getBoundingClientRect();
    tip.innerHTML = `<b>${z.toFixed(1)} mm</b><br>${cs.before ? `<i style="border-color:var(--series-base);border-top-style:dashed"></i>after packing ${cs.before[k].toFixed(1)} cm²<br>` : ''}<i style="border-color:var(--accent)"></i>${cs.before ? 'after optimizer ' : 'fused area '}${cs.after[k].toFixed(1)} cm²`;
    tip.style.left = `${Math.min(ev.clientX - cr.left + 12, cr.width - 170)}px`; tip.style.top = `${ev.clientY - r.top - 10}px`;
    tip.classList.remove('hidden');
    if (content.userData.kind === 'result') { sectionTemp = z; applySection(); }
  };
  hit.onmouseleave = () => { xh.setAttribute('visibility', 'hidden'); tip.classList.add('hidden'); sectionTemp = null; applySection(); };
  hit.onclick = (ev) => { if (content.userData.kind !== 'result') return; sectionH = zOf(ev); sectionTemp = null; toggleSection(true); };
  // data table every 5 mm
  const rows = [];
  for (let z = 0; z < Math.min(top + 5, n * dz); z += 5) {
    const k = Math.min(Math.floor((z + 2.5) / dz), n - 1);
    rows.push(`<tr><td>${z.toFixed(0)}–${(z + 5).toFixed(0)}</td>${cs.before ? `<td>${cs.before[k].toFixed(1)}</td>` : ''}<td>${cs.after[k].toFixed(1)}</td></tr>`);
  }
  $('cs-table').innerHTML = `<table><tr><th>height mm</th>${cs.before ? '<th>after packing cm²</th>' : ''}<th>${cs.before ? 'after optimizer' : 'fused area'} cm²</th></tr>${rows.join('')}</table>`;
  drawPin();
}
function drawPin() {
  const pin = $('cs-pin'); if (!pin || !csGeom) return;
  if (sectionPinned && content.userData.kind === 'result') {
    pin.setAttribute('y1', csGeom.sy(sectionH)); pin.setAttribute('y2', csGeom.sy(sectionH)); pin.setAttribute('visibility', 'visible');
  } else pin.setAttribute('visibility', 'hidden');
}

/* ---- HP rules dialog */
$('rules-btn').onclick = () => {
  $('rules-body').innerHTML = '<table><tr><th>HP recommendation</th><th>page</th><th>what packbox does</th></tr>' +
    (CFG.rules || []).map((r) => `<tr><td>${esc(r.guide)}</td><td>${esc(r.page)}</td><td>${esc(r.rule)}</td></tr>`).join('') + '</table>';
  $('rules-dlg').showModal();
};
$('rules-close').onclick = () => $('rules-dlg').close();

init();
