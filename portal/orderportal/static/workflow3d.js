// "Our workflow": the production site as a simplified 3D line drawing. Bird's-eye view first; the steps fly the
// camera to each station with a small animation of what happens there (printhead sweep, build unit rolling to the
// cooling bay, unpacking, the part on the QM desk). Drag to look around, scroll to zoom.
// A real 3D model of the site (GLB, uploaded in the backend: Settings > Workflow model) replaces the built-in
// drawing; the camera views of the steps are the "workflow" setting. Loaded by workflow.js where WebGL works.
import * as THREE from '/vendor/three.module.min.js';
import { OrbitControls } from '/vendor/jsm/controls/OrbitControls.js';
import { GLTFLoader } from '/vendor/jsm/loaders/GLTFLoader.js';

const host = document.getElementById('site3d');
const cfg = JSON.parse(document.getElementById('site-data').textContent);
const STEPS = cfg.steps;
const stepList = document.getElementById('steps3d');
const caption = document.getElementById('step-caption');

const css = () => getComputedStyle(document.documentElement);
const light = () => document.documentElement.dataset.theme === 'light';
const INK = () => (light() ? 0x2b2b2b : 0xdfe7f3), PA12 = () => (light() ? 0x1f5fb4 : 0x6fb6ff), TPU = () => (light() ? 0xb55410 : 0xf0a35e);

const renderer = new THREE.WebGLRenderer({ antialias: true });
renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
host.prepend(renderer.domElement);
const scene = new THREE.Scene();
const cam = new THREE.PerspectiveCamera(40, 1, 1, 50000);
cam.up.set(0, 0, 1);
const ctl = new OrbitControls(cam, renderer.domElement);
ctl.enableDamping = true; ctl.maxPolarAngle = Math.PI * 0.49;
scene.add(new THREE.HemisphereLight(0xffffff, 0x404858, 1.2));
const lines = [];       // every drawn line, recoloured with the theme

function lineMat(color, opacity = 1) {
  const m = new THREE.LineBasicMaterial({ color, transparent: opacity < 1, opacity });
  lines.push([m, color]);
  return m;
}
function sketchBox(w, d, h, x, y, z, color, fill = 0) {
  // a box drawn as its edges (+ a faint fill so it occludes a little), base at z
  const g = new THREE.BoxGeometry(w, d, h);
  const grp = new THREE.Group();
  const e = new THREE.LineSegments(new THREE.EdgesGeometry(g), lineMat(color ?? INK()));
  grp.add(e);
  if (fill) {
    const m = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ color: color ?? INK(), transparent: true, opacity: fill, depthWrite: false }));
    grp.add(m);
  }
  grp.position.set(x, y, z + h / 2);
  scene.add(grp);
  return grp;
}
function label(text, x, y, z, size = 190) {
  const c = document.createElement('canvas'); c.width = 1024; c.height = 160;
  const g = c.getContext('2d');
  let px = 92;
  const font = () => `700 ${px}px "Segoe Print", "Bradley Hand", "Comic Sans MS", cursive`;
  g.font = font();
  while (g.measureText(text).width > 990 && px > 30) { px -= 4; g.font = font(); }   // long labels fit the canvas
  g.fillStyle = light() ? '#2b2b2b' : '#dfe7f3'; g.textAlign = 'center'; g.textBaseline = 'middle';
  g.fillText(text, 512, 84);
  const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(c), transparent: true, depthTest: false }));
  s.scale.set(size * 6.4, size, 1); s.position.set(x, y, z);
  scene.add(s);
  return s;
}

// ---------------------------------------------------------------- the built-in drawing (mm, the room ~12 x 7 m)
const anim = {};
function drawSite() {
  const R = cfg.room;
  // floor outline and a light grid
  const grid = new THREE.GridHelper(Math.max(R.w, R.d), 24, 0x3a4a64, 0x22324c);
  grid.rotation.x = Math.PI / 2; grid.position.set(R.w / 2, R.d / 2, 0); grid.material.opacity = 0.35; grid.material.transparent = true;
  scene.add(grid);
  // floor outline and the two back walls (a cut-away: the front stays open)
  const wall = (pts) => {
    const g = new THREE.BufferGeometry().setFromPoints(pts.map((p) => new THREE.Vector3(...p)));
    scene.add(new THREE.Line(g, lineMat(INK(), 0.8)));
  };
  wall([[0, 0, 0], [R.w, 0, 0], [R.w, R.d, 0], [0, R.d, 0], [0, 0, 0]]);
  wall([[0, 0, 0], [0, 0, 2600], [0, R.d, 2600], [R.w, R.d, 2600], [R.w, R.d, 0]]);
  wall([[0, R.d, 0], [0, R.d, 2600]]);
  // 1-3 office desk with the PC
  sketchBox(1600, 800, 750, 1200, 1000, 0);
  sketchBox(560, 40, 380, 1100, 850, 750);
  label('office · knapsack / netfabb', 1200, 1000, 1700);
  // 4-5 the printer with its carriage and the build unit inside
  const P = sketchBox(2200, 1300, 1900, 4600, 1300, 0, INK(), 0.05);
  sketchBox(700, 900, 900, 4300, 1300, 300, PA12(), 0.12);
  anim.carriage = sketchBox(80, 1100, 60, 4300, 1300, 1450, INK());
  label('HP Jet Fusion 5600', 4600, 1300, 2400);
  // 6 cooling bay with three build units (2 PA12, 1 TPU)
  sketchBox(3600, 1400, 10, 4600, 4200, 0, INK(), 0);
  anim.units = [
    sketchBox(800, 1000, 1100, 3500, 4200, 0, PA12(), 0.12),
    sketchBox(800, 1000, 1100, 4600, 4200, 0, PA12(), 0.12),
    sketchBox(800, 1000, 1100, 5700, 4200, 0, TPU(), 0.12),
  ];
  label('build units PA12 · PA12 · TPU', 4600, 4200, 1700);
  // 7 the two processing stations
  sketchBox(2000, 1100, 1000, 8600, 1200, 0, PA12(), 0.1);
  sketchBox(800, 700, 700, 8200, 1200, 1000, PA12());
  label('processing PA12', 8600, 1200, 2300);
  sketchBox(2000, 1100, 1000, 8600, 3300, 0, TPU(), 0.1);
  sketchBox(800, 700, 700, 8200, 3300, 1000, TPU());
  label('processing TPU', 8600, 3300, 2300);
  // 8 QM desk, 9 shelf for pickup
  sketchBox(1400, 800, 750, 8300, 5600, 0);
  label('QM desk', 8300, 5600, 1500);
  const sh = sketchBox(600, 1600, 1900, 10700, 5300, 0);
  for (const z of [500, 1000, 1500]) sketchBox(600, 1600, 20, 10700, 5300, z);
  label('ready / pickup', 10700, 5300, 2300);
  // the order: a small part that travels with the steps
  anim.part = sketchBox(160, 160, 120, 1200, 1000, 760, light() ? 0x167a13 : 0x4cc35e, 0.5);
  return P;
}

// ---------------------------------------------------------------- an uploaded model of the real site
async function loadSite(url) {
  const g = await new GLTFLoader().loadAsync(url);
  g.scene.traverse((o) => {
    if (o.isMesh) {
      const e = new THREE.LineSegments(new THREE.EdgesGeometry(o.geometry, 25), lineMat(INK()));
      e.position.copy(o.position); e.quaternion.copy(o.quaternion); e.scale.copy(o.scale);
      o.parent.add(e);
      o.material = new THREE.MeshBasicMaterial({ color: INK(), transparent: true, opacity: 0.05, depthWrite: false });
    }
  });
  scene.add(g.scene);
}

// ---------------------------------------------------------------- camera tour
let cur = -1, fly = null;
const v3 = (a) => new THREE.Vector3(a[0], a[1], a[2]);
function go(k) {
  cur = Math.max(-1, Math.min(STEPS.length - 1, k));
  const s = cur < 0 ? cfg.overview : STEPS[cur];
  fly = { t0: performance.now(), dur: 1600, p0: cam.position.clone(), q0: ctl.target.clone(), p1: v3(s.cam), q1: v3(s.target) };
  stepList.querySelectorAll('button').forEach((b, i) => b.classList.toggle('primary', i === cur));
  caption.replaceChildren();
  const h = document.createElement('b'); h.textContent = cur < 0 ? 'Our production site' : `${cur + 1}. ${s.title}`;
  const p = document.createElement('p'); p.textContent = s.text;
  caption.append(h, p);
  if (anim.part && s.part) partTo = v3(s.part);
}
let partTo = null;
const ease = (x) => (x < 0.5 ? 4 * x * x * x : 1 - Math.pow(-2 * x + 2, 3) / 2);
function tick(now) {
  if (fly) {
    const x = Math.min(1, (now - fly.t0) / fly.dur), e = ease(x);
    cam.position.lerpVectors(fly.p0, fly.p1, e);
    ctl.target.lerpVectors(fly.q0, fly.q1, e);
    if (x >= 1) fly = null;
  }
  // what happens at the station of the current step
  const t = now / 1000;
  if (anim.carriage) anim.carriage.position.x = 4300 + (cur === 4 ? Math.sin(t * 2.2) * 330 : 0);
  if (anim.units) anim.units[0].position.y = 4200 + (cur === 5 ? -Math.max(0, Math.sin(t * 0.8)) * 1900 : 0);
  if (anim.part && partTo) anim.part.position.lerp(partTo, 0.04);
  if (anim.part) anim.part.rotation.z = cur === 7 ? t : 0;
  ctl.update();
  renderer.render(scene, cam);
}
function theme() {
  scene.background = new THREE.Color(light() ? 0xfbfaf5 : 0x0e1f39);
}

function resize() { const w = host.clientWidth, h = host.clientHeight; renderer.setSize(w, h, false); cam.aspect = w / h; cam.updateProjectionMatrix(); }
new ResizeObserver(resize).observe(host); resize();
theme(); document.addEventListener('themechange', theme);
if (cfg.model) { try { await loadSite(cfg.model); } catch (e) { drawSite(); } } else { drawSite(); }
STEPS.forEach((s, i) => {
  const b = document.createElement('button'); b.type = 'button'; b.className = 'small'; b.textContent = `${i + 1} ${s.short}`;
  b.addEventListener('click', () => { stop(); go(i); });
  stepList.append(b);
});
let timer = null;
const playBtn = document.getElementById('tour-play');
function stop() { clearInterval(timer); timer = null; playBtn.textContent = '▶ Play the tour'; }
playBtn.addEventListener('click', () => {
  if (timer) return stop();
  playBtn.textContent = '❚❚ Pause';
  go(cur + 1 >= STEPS.length ? 0 : cur + 1);
  timer = setInterval(() => { if (cur + 1 >= STEPS.length) { stop(); go(-1); } else go(cur + 1); }, 5200);
});
document.getElementById('tour-over').addEventListener('click', () => { stop(); go(-1); });
document.getElementById('tour-prev').addEventListener('click', () => { stop(); go(cur - 1); });
document.getElementById('tour-next').addEventListener('click', () => { stop(); go(cur + 1); });
host.addEventListener('keydown', (e) => { if (e.key === 'ArrowRight') go(cur + 1); if (e.key === 'ArrowLeft') go(cur - 1); });
cam.position.copy(v3(cfg.overview.cam)); ctl.target.copy(v3(cfg.overview.target));
go(-1);
document.getElementById('site-fallback').hidden = true;
renderer.setAnimationLoop(tick);
