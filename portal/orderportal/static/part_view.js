// 3D view of an uploaded part: turns slowly by itself, drag to rotate, wheel / pinch to zoom, right drag to pan,
// double-click to fit. The finish preview shows the part as printed (raw MJF powder surface), dyed, vapor smoothed
// or both - an illustration from physically based materials, not a photograph of the real part.
//
//   import { mountPart } from './part_view.js';
//   const v = mountPart(el, '/api/uploads/3/part/0.glb', { material: 'PA12', finish: 'raw', img: '/fallback.png' });
//   v.setFinish('dyed'); v.setMaterial('TPU');
//
// Every view of the page shares ONE WebGL renderer and copies its picture into the view's own 2D canvas: browsers
// keep only about 16 WebGL contexts per page, so an order with many parts used to lose its first views. Without
// WebGL (old hardware, blocked drivers) mountPart shows the part's still picture instead (part_common.stillView).
import * as THREE from '/vendor/three.module.min.js';
import { OrbitControls } from '/vendor/jsm/controls/OrbitControls.js';
import { GLTFLoader } from '/vendor/jsm/loaders/GLTFLoader.js';
import { FINISH_LOOK, lookOf, stillView } from './part_common.js';

export { FINISH_LOOK, finishBar } from './part_common.js';

let GL;                                   // undefined: not tried yet; null: no WebGL; else the shared renderer
function shared() {
  if (GL !== undefined) return GL;
  try {
    const probe = document.createElement('canvas');
    const pg = probe.getContext('webgl2') || probe.getContext('webgl');
    if (!pg) throw new Error('no WebGL context');
    pg.getExtension('WEBGL_lose_context')?.loseContext();             // only a probe: free it at once
    const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setPixelRatio(1);                                  // the views count device pixels themselves
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.setScissorTest(true);
    renderer.setClearColor(0x000000, 0);
    // a soft studio environment for the gloss of smoothed parts
    const pmrem = new THREE.PMREMGenerator(renderer);
    const env = new THREE.Scene();
    env.add(new THREE.Mesh(new THREE.SphereGeometry(50, 16, 8), new THREE.MeshBasicMaterial({ color: 0x8c96a6, side: THREE.BackSide })));
    const panel = new THREE.Mesh(new THREE.PlaneGeometry(40, 20), new THREE.MeshBasicMaterial({ color: 0xffffff }));
    panel.position.set(0, -30, 30); panel.lookAt(0, 0, 0); env.add(panel);
    GL = { renderer, env: pmrem.fromScene(env, 0.03).texture, w: 0, h: 0, lost: false };
    renderer.domElement.addEventListener('webglcontextlost', (e) => { e.preventDefault(); GL.lost = true; });
    renderer.domElement.addEventListener('webglcontextrestored', () => { GL.lost = false; VIEWS.forEach((v) => { v.dirty = true; }); });
  } catch (e) {
    console.warn('3D view not available, showing pictures instead:', e.message || e);
    GL = null;
  }
  return GL;
}
export const webglAvailable = () => !!shared();

const VIEWS = new Set();
let looping = false;
function paint(v) {
  const g = GL, c = v.canvas, w = c.width, h = c.height;
  if (!g || g.lost || !w || !h) return;
  if (g.w < w || g.h < h) { g.w = Math.max(g.w, w); g.h = Math.max(g.h, h); g.renderer.setSize(g.w, g.h, false); }
  g.renderer.setViewport(0, 0, w, h); g.renderer.setScissor(0, 0, w, h);
  g.renderer.render(v.scene, v.cam);
  v.ctx.clearRect(0, 0, w, h);
  v.ctx.drawImage(g.renderer.domElement, 0, g.h - h, w, h, 0, 0, w, h);   // GL's viewport sits bottom-left
}
function loop() {
  requestAnimationFrame(loop);
  for (const v of VIEWS) {
    if (!v.ready || !v.visible) continue;
    const moved = v.ctl.update();
    if (moved || v.dirty) { v.dirty = false; paint(v); }
  }
}

let grainTex = null;
function grain() {
  // a fine noise map for the powder surface of raw MJF parts (made once, in the browser)
  if (grainTex) return grainTex;
  const c = document.createElement('canvas'); c.width = c.height = 256;
  const g = c.getContext('2d'), img = g.createImageData(256, 256);
  for (let i = 0; i < img.data.length; i += 4) { const v = 120 + Math.random() * 135; img.data[i] = img.data[i + 1] = img.data[i + 2] = v; img.data[i + 3] = 255; }
  g.putImageData(img, 0, 0);
  grainTex = new THREE.CanvasTexture(c);
  grainTex.wrapS = grainTex.wrapT = THREE.RepeatWrapping;
  grainTex.repeat.set(6, 6);
  return grainTex;
}

function triplanarUV(geo) {
  // box-projected UVs so the grain map has a sensible scale on meshes without UVs
  geo.computeBoundingBox();
  const bb = geo.boundingBox, size = new THREE.Vector3(); bb.getSize(size);
  const s = Math.max(size.x, size.y, size.z) || 1;
  const p = geo.attributes.position, n = geo.attributes.normal, uv = new Float32Array(p.count * 2);
  for (let i = 0; i < p.count; i++) {
    const ax = Math.abs(n.getX(i)), ay = Math.abs(n.getY(i)), az = Math.abs(n.getZ(i));
    let u, v;
    if (az >= ax && az >= ay) { u = p.getX(i); v = p.getY(i); } else if (ay >= ax) { u = p.getX(i); v = p.getZ(i); } else { u = p.getY(i); v = p.getZ(i); }
    uv[2 * i] = u / s * 4; uv[2 * i + 1] = v / s * 4;
  }
  geo.setAttribute('uv', new THREE.BufferAttribute(uv, 2));
}

export function mountPart(host, url, opts = {}) {
  if (!shared()) return stillView(host, opts);
  try {
    return mount3d(host, url, opts);
  } catch (e) {
    console.warn('3D view failed, showing the picture:', e);
    return stillView(host, opts);
  }
}

function mount3d(host, url, opts) {
  const state = { material: opts.material || 'PA12', finish: opts.finish || 'raw', spin: opts.spin !== false };
  host.classList.add('pv');
  const canvas = document.createElement('canvas');
  canvas.className = 'pv-canvas';
  host.prepend(canvas);
  const v = { canvas, ctx: canvas.getContext('2d'), scene: new THREE.Scene(), cam: new THREE.PerspectiveCamera(32, 1, 0.1, 20000),
    ctl: null, ready: false, visible: true, dirty: true };
  const { scene, cam } = v;
  cam.up.set(0, 0, 1);
  scene.environment = GL.env;
  scene.add(new THREE.HemisphereLight(0xffffff, 0x3a4250, 1.6));
  const key = new THREE.DirectionalLight(0xffffff, 2.4); key.position.set(1, -1.4, 2); scene.add(key);
  const rim = new THREE.DirectionalLight(0xbfd4ff, 1.2); rim.position.set(-1.5, 1.2, 0.6); scene.add(rim);
  const mat = new THREE.MeshPhysicalMaterial({ color: 0x8e9196, roughness: 0.9, metalness: 0 });
  const ctl = v.ctl = new OrbitControls(cam, canvas);
  ctl.enableDamping = true; ctl.enabled = opts.controls !== false; ctl.enableZoom = opts.controls !== false;
  ctl.autoRotate = state.spin; ctl.autoRotateSpeed = 1.6;
  ctl.addEventListener('start', () => { ctl.autoRotate = false; });
  let part = null, radius = 50;
  // the print orientation: the part turned by R (knapsack's convention, world = R x part) and set on a build plate
  const holder = new THREE.Group(); scene.add(holder);
  let R = new THREE.Matrix4(), plate = null, picking = false;
  function seat() {
    if (!part) return;
    holder.setRotationFromMatrix(R); holder.position.set(0, 0, 0); holder.updateMatrixWorld(true);
    const bb = new THREE.Box3().setFromObject(holder), c = new THREE.Vector3(); bb.getCenter(c);
    if (opts.orient) { holder.position.set(-c.x, -c.y, -bb.min.z); ctl.target.set(0, 0, (bb.max.z - bb.min.z) / 2); }
    else holder.position.set(-c.x, -c.y, -c.z);
    holder.updateMatrixWorld(true);
    v.dirty = true;
  }
  function toMatrix4(R3) {
    const m = new THREE.Matrix4();
    m.set(R3[0][0], R3[0][1], R3[0][2], 0, R3[1][0], R3[1][1], R3[1][2], 0, R3[2][0], R3[2][1], R3[2][2], 0, 0, 0, 0, 1);
    return m;
  }
  function toArray3(m) {
    const e = m.elements;                                     // column-major
    const snap = (x) => (Math.abs(x) < 1e-6 ? 0 : Math.abs(Math.abs(x) - 1) < 1e-6 ? Math.sign(x) : Math.round(x * 1e6) / 1e6);
    return [[snap(e[0]), snap(e[4]), snap(e[8])], [snap(e[1]), snap(e[5]), snap(e[9])], [snap(e[2]), snap(e[6]), snap(e[10])]];
  }
  if (opts.orient) {
    plate = new THREE.GridHelper(1, 10, 0x4cc35e, 0x506483);
    plate.rotation.x = Math.PI / 2; plate.material.transparent = true; plate.material.opacity = 0.55;
    scene.add(plate);
  }
  if (opts.R) R = toMatrix4(opts.R);

  function look() {
    const L = lookOf(state.material, state.finish);
    mat.color.set(L.color); mat.roughness = L.roughness; mat.clearcoat = L.clearcoat; mat.clearcoatRoughness = 0.25;
    mat.bumpMap = L.grain > 0.3 ? grain() : null; mat.bumpScale = L.grain * 0.6;
    mat.roughnessMap = L.grain > 0.3 ? grain() : null;
    mat.needsUpdate = true;
    host.dataset.look = L.label;
    v.dirty = true;
    if (opts.onLook) opts.onLook(L.label);
  }
  function fit() {
    const k = opts.orient ? 1.25 : 1;
    cam.position.set(radius * 2.1 * k, -radius * 2.6 * k, radius * 1.7 * k + (opts.orient ? radius * 0.6 : 0));
    if (!opts.orient) ctl.target.set(0, 0, 0);
    seat(); ctl.update(); v.dirty = true;
  }
  function resize() {
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const w = Math.max(1, Math.round((host.clientWidth || 300) * dpr)), h = Math.max(1, Math.round((host.clientHeight || 220) * dpr));
    if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
    cam.aspect = w / h; cam.updateProjectionMatrix(); v.dirty = true;
  }
  // the observers start once the element is in the page (cards are built before they are attached)
  const observe = () => {
    if (!host.isConnected) { requestAnimationFrame(observe); return; }
    new ResizeObserver(resize).observe(host); resize();
    new IntersectionObserver((es) => { v.visible = es[es.length - 1].isIntersecting; if (v.visible) v.dirty = true; }).observe(host);
  };
  observe();
  canvas.addEventListener('dblclick', () => { fit(); });
  // "lay a face down": the next click on the part turns that face onto the plate
  const ray = new THREE.Raycaster(), ptr = new THREE.Vector2(); let down = null;
  canvas.addEventListener('pointerdown', (e) => { down = [e.clientX, e.clientY]; });
  canvas.addEventListener('pointerup', (e) => {
    if (!picking || !part || !down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 4) return;
    const r = canvas.getBoundingClientRect();
    ptr.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    ray.setFromCamera(ptr, cam);
    const hit = ray.intersectObject(part, true)[0];
    if (!hit || !hit.face) return;
    const n = hit.face.normal.clone().transformDirection(hit.object.matrixWorld).normalize();
    const q = new THREE.Quaternion().setFromUnitVectors(n, new THREE.Vector3(0, 0, -1));
    R = new THREE.Matrix4().makeRotationFromQuaternion(q).multiply(R);
    picking = false; host.classList.remove('picking');
    seat(); if (opts.onRotate) opts.onRotate(toArray3(R));
  });
  let failed = false;
  new GLTFLoader().load(url, (g) => {
    g.scene.traverse((o) => {
      if (o.isMesh) {
        o.geometry.computeVertexNormals();
        if (!o.geometry.attributes.uv) triplanarUV(o.geometry);
        o.material = mat;
      }
    });
    part = g.scene; holder.add(part);
    const bb = new THREE.Box3().setFromObject(part), s = new THREE.Vector3(); bb.getSize(s);
    radius = Math.max(s.x, s.y, s.z) * 0.6 || 50;
    cam.near = radius / 100; cam.far = radius * 100; cam.updateProjectionMatrix();
    if (plate) plate.scale.setScalar(radius * 3.2);
    seat(); fit(); look(); resize();
    v.ready = true; ctl.update(); paint(v); v.dirty = false;  // one frame at once, also when off screen
    host.classList.add('ready');
  }, undefined, () => {
    failed = true; VIEWS.delete(v);
    host.classList.add('failed');
    if (opts.img) { stillView(host, { ...opts, note: 'the 3D file could not be loaded - picture of the part' }); }
    if (opts.onError) opts.onError();
  });
  VIEWS.add(v);
  if (!looping) { looping = true; requestAnimationFrame(loop); }
  look();
  return {
    supported: true,
    setRotation(R3) { if (R3) { R = toMatrix4(R3); seat(); } },
    getRotation() { return toArray3(R); },
    turn(axis, deg) {
      const a = new THREE.Vector3(axis === 'x' ? 1 : 0, axis === 'y' ? 1 : 0, axis === 'z' ? 1 : 0);
      R = new THREE.Matrix4().makeRotationAxis(a, (deg * Math.PI) / 180).multiply(R);
      seat(); if (opts.onRotate) opts.onRotate(toArray3(R));
    },
    pickFace(on = true) { picking = on; host.classList.toggle('picking', on); },
    setFinish(f) { state.finish = f || 'raw'; look(); },
    setMaterial(m) { state.material = m; if (!FINISH_LOOK[m][state.finish]) state.finish = 'raw'; look(); },
    fit,
    get failed() { return failed; },
    dispose() {
      VIEWS.delete(v); ctl.dispose(); mat.dispose();
      if (part) part.traverse((o) => { if (o.isMesh) o.geometry.dispose(); });
    },
  };
}

// mount every [data-part-view] element of the page (order pages)
export function mountAll() {
  document.querySelectorAll('[data-part-view]').forEach((el) => mountOne(el, mountPart));
}

export function mountOne(el, mount) {
  const R = el.dataset.r ? JSON.parse(el.dataset.r) : null;
  const v = mount(el, el.dataset.partView, { material: el.dataset.material, finish: el.dataset.finish || 'raw',
    controls: true, orient: !!R, R, img: el.dataset.img || null, alt: el.dataset.alt || 'part',
    onLook: (t) => { const c = el.parentElement.querySelector('.look'); if (c) c.textContent = t + ' - illustration'; } });
  return v;
}
