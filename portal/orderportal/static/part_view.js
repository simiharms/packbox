// 3D view of an uploaded part: turns slowly by itself, drag to rotate, wheel / pinch to zoom, right drag to pan,
// double-click to fit. The finish preview shows the part as printed (raw MJF powder surface), dyed, vapor smoothed
// or both - an illustration from physically based materials, not a photograph of the real part.
//
//   import { mountPart } from './part_view.js';
//   const v = mountPart(el, '/api/uploads/3/part/0.glb', { material: 'PA12', finish: 'raw', controls: true });
//   v.setFinish('dyed'); v.setMaterial('TPU');
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';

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
  const state = { material: opts.material || 'PA12', finish: opts.finish || 'raw', spin: opts.spin !== false };
  host.classList.add('pv');
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  host.prepend(renderer.domElement);
  const scene = new THREE.Scene();
  const cam = new THREE.PerspectiveCamera(32, 1, 0.1, 20000);
  cam.up.set(0, 0, 1);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x3a4250, 1.6));
  const key = new THREE.DirectionalLight(0xffffff, 2.4); key.position.set(1, -1.4, 2); scene.add(key);
  const rim = new THREE.DirectionalLight(0xbfd4ff, 1.2); rim.position.set(-1.5, 1.2, 0.6); scene.add(rim);
  // a soft studio environment for the gloss of smoothed parts
  const pmrem = new THREE.PMREMGenerator(renderer);
  const env = new THREE.Scene();
  env.add(new THREE.Mesh(new THREE.SphereGeometry(50, 16, 8), new THREE.MeshBasicMaterial({ color: 0x8c96a6, side: THREE.BackSide })));
  const panel = new THREE.Mesh(new THREE.PlaneGeometry(40, 20), new THREE.MeshBasicMaterial({ color: 0xffffff }));
  panel.position.set(0, -30, 30); panel.lookAt(0, 0, 0); env.add(panel);
  scene.environment = pmrem.fromScene(env, 0.03).texture;
  const mat = new THREE.MeshPhysicalMaterial({ color: 0x8e9196, roughness: 0.9, metalness: 0 });
  const ctl = new OrbitControls(cam, renderer.domElement);
  ctl.enableDamping = true; ctl.enabled = opts.controls !== false; ctl.enableZoom = opts.controls !== false;
  ctl.autoRotate = state.spin; ctl.autoRotateSpeed = 1.6;
  ctl.addEventListener('start', () => { ctl.autoRotate = false; });
  let part = null, radius = 50, alive = true, visible = true;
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

  function look() {
    const L = (FINISH_LOOK[state.material] || FINISH_LOOK.PA12)[state.finish] || FINISH_LOOK[state.material].raw;
    mat.color.set(L.color); mat.roughness = L.roughness; mat.clearcoat = L.clearcoat; mat.clearcoatRoughness = 0.25;
    mat.bumpMap = L.grain > 0.3 ? grain() : null; mat.bumpScale = L.grain * 0.6;
    mat.roughnessMap = L.grain > 0.3 ? grain() : null;
    mat.needsUpdate = true;
    host.dataset.look = L.label;
    if (opts.onLook) opts.onLook(L.label);
  }
  function fit() {
    const k = opts.orient ? 1.25 : 1;
    cam.position.set(radius * 2.1 * k, -radius * 2.6 * k, radius * 1.7 * k + (opts.orient ? radius * 0.6 : 0));
    if (!opts.orient) ctl.target.set(0, 0, 0);
    seat(); ctl.update();
  }
  function resize() {
    const w = host.clientWidth || 300, h = host.clientHeight || 220;
    renderer.setSize(w, h, false); cam.aspect = w / h; cam.updateProjectionMatrix();
  }
  // the observers start once the element is in the page (cards are built before they are attached)
  const observe = () => {
    if (!host.isConnected) { requestAnimationFrame(observe); return; }
    new ResizeObserver(resize).observe(host); resize();
    new IntersectionObserver((es) => { visible = es[es.length - 1].isIntersecting; }).observe(host);
  };
  observe();
  renderer.domElement.addEventListener('dblclick', () => { fit(); });
  // "lay a face down": the next click on the part turns that face onto the plate
  const ray = new THREE.Raycaster(), ptr = new THREE.Vector2(); let down = null;
  renderer.domElement.addEventListener('pointerdown', (e) => { down = [e.clientX, e.clientY]; });
  renderer.domElement.addEventListener('pointerup', (e) => {
    if (!picking || !part || !down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 4) return;
    const r = renderer.domElement.getBoundingClientRect();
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
    if (opts.R) R = toMatrix4(opts.R);
    seat(); fit(); look();
    resize(); ctl.update(); renderer.render(scene, cam);       // one frame at once, also when off screen
    host.classList.add('ready');
  }, undefined, () => { host.classList.add('failed'); if (opts.onError) opts.onError(); });
  renderer.setAnimationLoop(() => { if (alive && visible) { ctl.update(); renderer.render(scene, cam); } });
  look();
  return {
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
    dispose() { alive = false; renderer.setAnimationLoop(null); renderer.dispose(); },
  };
}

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

// mount every [data-part-view] element of the page (order pages)
export function mountAll() {
  document.querySelectorAll('[data-part-view]').forEach((el) => {
    const R = el.dataset.r ? JSON.parse(el.dataset.r) : null;
    const v = mountPart(el, el.dataset.partView, { material: el.dataset.material, finish: el.dataset.finish || 'raw',
      controls: true, orient: !!R, R, onLook: (t) => { const c = el.parentElement.querySelector('.look'); if (c) c.textContent = t + ' - illustration'; } });
    if (el.dataset.bar) el.after(finishBar(v, el.dataset.material, el.dataset.finish || 'raw'));
  });
}
