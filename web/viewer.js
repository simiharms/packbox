/* 3D viewer of the knapsack app (Z up, mm): used by the stage (preview, build room, result) and the part popup.
   Rendering: smooth shading with creased normals, crisp feature edges, a headlight that follows the camera and
   ambient occlusion ("depth shading", three r160 GTAOPass) so cavities and fine edges stay readable. Frames are drawn
   on demand; the AO pass runs once the camera rests, so orbiting stays fast on big builds.
   Section (v5): the parts below the cut turn pale and see-through with their feature edges, every cut face is a real
   cap in a bright version of its part colour with a thick contour (web/section.js). */
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { toCreasedNormals } from 'three/addons/utils/BufferGeometryUtils.js';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { GTAOPass } from 'three/addons/postprocessing/GTAOPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js';
import { LineSegmentsGeometry } from 'three/addons/lines/LineSegmentsGeometry.js';
import { LineMaterial } from 'three/addons/lines/LineMaterial.js';
import { sliceMesh, sectionColors, LOOK } from './section.js';

THREE.Object3D.DEFAULT_UP.set(0, 0, 1);
export { THREE };
export const DIRS = { iso: [1, -1.3, 0.95], top: [0, -1e-4, 1], front: [0, -1, 0], side: [1, 0, 0] };
export const VIEWS = ['iso', 'top', 'front', 'side'];
export const CREASE_DEG = 28;                // smooth curves, sharp real edges
const STILL_MS = 180;                        // depth shading is drawn once the camera has rested this long
const loader = new GLTFLoader();

/* colours of the viewer follow the page theme: the --viewer* tokens of style.css (navy: #0e1f39, light: #f7f7f7 with
   a light grid); every viewer is re-coloured when the theme changes (theme toggle: data-theme on <html>) */
const VIEWERS = new Set();
let PAL = null;
/* the part colours of the engine (knapsack_core.PALETTE, the dataviz categorical palette, light steps): the app, the
   viewer files, STEP / 3MF and the report use them; on screen every slot is shown in the step of the theme
   (--parts: the light steps on the light theme, the dark steps on navy - validated against the navy viewer) */
export const PALETTE_REF = ['#2a78d6', '#eb6834', '#1baf7a', '#eda100', '#e87ba4', '#008300', '#6250d6', '#e34948'];
function palette() {
  const cs = getComputedStyle(document.documentElement), v = (k, d) => cs.getPropertyValue(k).trim() || d;
  const parts = v('--parts', PALETTE_REF.join(',')).split(',').map((c) => c.trim().toLowerCase());
  return { bg: v('--viewer', '#0e1f39'), grid: v('--viewer-grid', '#1c2f4c'), plate: v('--viewer-plate', '#2b3e5a'),
    box: v('--viewer-box', '#8297b4'), box2: v('--viewer-box-2', '#506483'), section: v('--viewer-section', '#6fb6ff'),
    xray: v('--viewer-xray', '#a9c8ee'), load: v('--viewer-load', '#facc15'), cap: v('--viewer-cap', '#8f99aa'),
    axis: v('--viewer-axis', '#ff7b72, #56d364, #79b8ff').split(',').map((c) => c.trim()),
    mode: document.documentElement.dataset.theme === 'light' ? 'light' : 'dark',
    parts: new Map(PALETTE_REF.map((h, i) => [h, parts[i] || h])) };
}
export const viewerColor = (k) => (PAL || (PAL = palette()))[k];
/* a part colour (hex string or number, a light step of PALETTE_REF) as the current theme shows it */
const normHex = (c) => (typeof c === 'number' ? '#' + c.toString(16).padStart(6, '0') : c?.isColor ? '#' + c.getHexString() : String(c).toLowerCase());
/* the palette entry of a colour: the server and the GLB writer turn the 3-decimal floats of knapsack_core.PALETTE into
   8 bits by truncation (#2a78d5 for #2a78d6, 6 of the 8 slots), so a colour within 2 per channel of a PALETTE_REF
   entry is that entry; any other colour is not a part colour (null) */
const rgb8 = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
const REF_RGB = PALETTE_REF.map(rgb8);
export function paletteRef(c) {
  const h = normHex(c);
  if (!/^#[0-9a-f]{6}$/.test(h)) return null;
  const v = rgb8(h), i = REF_RGB.findIndex((r) => r.every((x, k) => Math.abs(x - v[k]) <= 2));
  return i < 0 ? null : PALETTE_REF[i];
}
const themeStep = (c) => { const r = paletteRef(c); return r ? viewerColor('parts').get(r) : null; };
export const partColor = (c) => themeStep(c) || normHex(c);
function retheme() { PAL = null; VIEWERS.forEach((v) => v.applyTheme()); }
new MutationObserver(retheme).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

/* vertex colours of a glTF file are the 8-bit sRGB part colours of the engine (trimesh face colours), which the
   loader reads as linear values (they showed lighter than the part cards in v4): keep them as the source and write
   a part colour of the palette in the working colour space, in the theme's step (as the build room shows it). Other
   colours (face roles of the preview, the neutral part of the Learning view) are left as v4 showed them. */
function themeVertexColors(g) {
  const a = g.attributes.color;
  if (!a || !a.count) return;
  if (!g.userData.srcVC) {
    const n = a.count, src = new Float32Array(n * 3), hist = new Map();
    for (let i = 0; i < n; i++) { src[3 * i] = a.getX(i); src[3 * i + 1] = a.getY(i); src[3 * i + 2] = a.getZ(i); }
    for (let i = 0; i < n; i += Math.max(1, Math.floor(n / 4000))) {   // the dominant colour: the part colour
      const h = new THREE.Color().setRGB(src[3 * i], src[3 * i + 1], src[3 * i + 2], THREE.SRGBColorSpace).getHexString();
      hist.set(h, (hist.get(h) || 0) + 1);
    }
    g.userData.srcVC = src;
    g.userData.baseHex = '#' + [...hist.entries()].sort((x, y) => y[1] - x[1])[0][0];
    g.setAttribute('color', new THREE.BufferAttribute(new Float32Array(n * 3), 3));
  }
  const src = g.userData.srcVC, out = g.attributes.color.array, c = new THREE.Color(), memo = new Map();
  for (let i = 0; i < src.length; i += 3) {
    const k = Math.round(src[i] * 255) * 65536 + Math.round(src[i + 1] * 255) * 256 + Math.round(src[i + 2] * 255);
    let m = memo.get(k);
    if (!m) {
      c.setRGB(src[i], src[i + 1], src[i + 2], THREE.SRGBColorSpace);
      const t = themeStep('#' + c.getHexString());
      // THREE.Color(hex): sRGB in, linear working values; a colour outside the palette keeps its raw values
      m = t ? new THREE.Color(t) : new THREE.Color().setRGB(src[i], src[i + 1], src[i + 2], THREE.LinearSRGBColorSpace);
      memo.set(k, m);
    }
    out[i] = m.r; out[i + 1] = m.g; out[i + 2] = m.b;
  }
  g.attributes.color.needsUpdate = true;
}

/* creased normals + feature edges of a geometry (triangle order is kept: face ids of the server stay valid) */
export function prepGeometry(src, edges = true) {
  const g = toCreasedNormals(src, THREE.MathUtils.degToRad(CREASE_DEG));
  return { g, e: edges ? new THREE.EdgesGeometry(g, CREASE_DEG) : null };
}

export async function fetchGLB(url) {
  const r = await fetch(url);
  if (!r.ok) {
    let msg = 'could not load model';
    try { msg = (await r.json()).error || msg; } catch { /* binary or empty */ }
    throw new Error(msg);
  }
  const gltf = await loader.parseAsync(await r.arrayBuffer(), '');
  return { gltf, r };
}

/* the first mesh geometry of a glTF scene with its node transform applied */
export function firstGeometry(gltf) {
  let geo = null;
  gltf.scene.updateMatrixWorld(true);
  gltf.scene.traverse((o) => { if (!geo && o.isMesh) geo = o.geometry.clone().applyMatrix4(o.matrixWorld); });
  return geo;
}

/* camera basis for a view direction: x right, y up on the screen, z towards the viewer (Z stays up) */
export function basis(dir) {
  const zc = new THREE.Vector3(...dir).normalize();
  const xc = new THREE.Vector3(0, 0, 1).cross(zc);
  if (xc.lengthSq() < 1e-12) xc.set(1, 0, 0);
  xc.normalize();
  return { xc, yc: new THREE.Vector3().crossVectors(zc, xc), zc };
}

/* GTAO for the parts only: helpers (section plane, section caps, highlights) stay out of its depth / normal pass */
class PartAOPass extends GTAOPass {
  overrideVisibility() {
    super.overrideVisibility();
    this.scene.traverse((o) => { if (o.userData.noAO) o.visible = false; });
  }
}

export class Viewer {
  constructor(host, opt = {}) {
    this.host = host; this.opt = opt;
    this.W = 1; this.H = 1; this.topPad = opt.topPad ?? 52; this.botPad = opt.botPad ?? 10;
    const renderer = this.renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.localClippingEnabled = true;
    renderer.autoClear = false;
    host.appendChild(renderer.domElement);
    const scene = this.scene = new THREE.Scene();
    scene.background = new THREE.Color(viewerColor('bg'));
    this.M = {                                                      // build box, floor grid, section plane (theme colours)
      box: new THREE.LineBasicMaterial(), box2: new THREE.LineDashedMaterial({ dashSize: 6, gapSize: 5 }),
      grid: new THREE.LineBasicMaterial(), plate: new THREE.LineBasicMaterial(), secEdge: new THREE.LineBasicMaterial(),
      // the plane's tint stays behind the caps that lie in it (polygon offset)
      secFill: new THREE.MeshBasicMaterial({ transparent: true, opacity: 0.08, side: THREE.DoubleSide, depthWrite: false,
        polygonOffset: true, polygonOffsetFactor: 2, polygonOffsetUnits: 4 }) };
    // section look (v5): pale see-through bodies (a mix towards white in the part shader), caps and contours per colour
    this.U = { paleAmt: { value: 0 }, paleTo: { value: new THREE.Color(1, 1, 1) } };
    this.capGroup = new THREE.Group(); this.capGroup.visible = false;
    this.capMats = new Map(); this.lineMats = new Map(); this.edgeMats = new Map();
    this.secSig = null; this.secAt = 0; this.secPending = false;
    this.persp = new THREE.PerspectiveCamera(30, 1, 1, 200000);
    this.ortho = new THREE.OrthographicCamera(-1, 1, 1, -1, -50000, 50000);   // frustum in px, zoom = px per mm
    this.camera = opt.ortho ? this.ortho : this.persp;
    this.camera.position.set(600, -800, 600);
    const controls = this.controls = new OrbitControls(this.camera, renderer.domElement);
    controls.enableDamping = true; controls.dampingFactor = 0.15;
    controls.zoomToCursor = true; controls.screenSpacePanning = true;
    controls.minZoom = 0.02; controls.maxZoom = 400; controls.minDistance = 2; controls.maxDistance = 60000;
    controls.addEventListener('start', () => { this.anim = null; this.dragging = true; this.opt.onUserMove?.(); });
    controls.addEventListener('end', () => { this.dragging = false; });
    scene.add(new THREE.HemisphereLight(0xffffff, 0x2a3140, 0.75));
    const sun = new THREE.DirectionalLight(0xffffff, 1.25); sun.position.set(0.8, -1.4, 2.0); scene.add(sun);
    const fill = new THREE.DirectionalLight(0xffffff, 0.35); fill.position.set(-1, 1, 0.4); scene.add(fill);
    this.head = new THREE.DirectionalLight(0xffffff, 0.95); scene.add(this.head); scene.add(this.head.target);   // lights cavities facing you
    this.edgeMat = new THREE.LineBasicMaterial({ color: 0x0d1015, transparent: true, opacity: 0.6 });
    this.showEdges = opt.edges ?? true; this.xray = false; this.ao = opt.ao ?? true;
    this.boxGroup = new THREE.Group(); scene.add(this.boxGroup);
    this.content = new THREE.Group(); scene.add(this.content);
    this.overlay = new THREE.Group(); scene.add(this.overlay);         // highlights, axis arrows (not framed, not picked)
    this.sectionGroup = new THREE.Group(); this.sectionGroup.visible = false; scene.add(this.sectionGroup);
    scene.add(this.capGroup);                                        // caps and contours, world coordinates (not framed, not picked)
    this.plane = new THREE.Plane(new THREE.Vector3(0, 0, -1), 0);
    this.section = { pinned: false, temp: null, h: 0 }; this.clipOn = null;
    this.frameMode = opt.frameMode || 'parts'; this.curView = 'iso'; this.anim = null;
    this.dirty = true; this.lastChange = 0; this.aoShown = false; this.composer = null;
    this.hoverObj = null; this.dragging = false;
    this.tc = null; this.tcTick = null; this.clickGuard = null;   // a rotate gizmo, its frame hook, its click guard (web/rater.js Turner)
    this.ray = new THREE.Raycaster(); this.ndc = new THREE.Vector2();
    if (opt.axes !== false) this._axes();
    this._events();
    VIEWERS.add(this); this.applyTheme();
    const ro = new ResizeObserver(() => this.resize());
    ro.observe(host);
    const tb0 = opt.toolbar?.();
    if (tb0) ro.observe(tb0);                                       // a toolbar that wraps moves the overlays below it
    this.resize();
    this._loop = this._loop.bind(this);
    requestAnimationFrame(this._loop);
  }

  invalidate() { this.dirty = true; }
  applyTheme() {
    const c = (k) => viewerColor(k), M = this.M;
    this.scene.background.set(c('bg'));
    M.box.color.set(c('box')); M.box2.color.set(c('box2')); M.grid.color.set(c('grid')); M.plate.color.set(c('plate'));
    M.secEdge.color.set(c('section')); M.secFill.color.set(c('section'));
    if (this.xray) this.edgeMat.color.set(c('xray'));
    if (this.axScene) this._axes();
    // part colours in the theme's step: material colours and the vertex colours of the loaded files
    const seen = new Set();
    this.content.traverse((o) => {
      if (!o.isMesh || !o.userData.part) return;
      if (o.userData.srcColor != null && !o.material.vertexColors) o.material.color.set(partColor(o.userData.srcColor));
      if (o.geometry.userData.srcVC && !seen.has(o.geometry.uuid)) { seen.add(o.geometry.uuid); themeVertexColors(o.geometry); }
    });
    this.secSig = null; this._applyLook();
    this.invalidate();
  }
  moved() { this.lastChange = performance.now(); this.dirty = true; }

  resize() {
    this.W = Math.max(this.host.clientWidth, 1); this.H = Math.max(this.host.clientHeight, 1);
    const tb = this.opt.toolbar?.();
    if (tb && tb.offsetParent) {
      const b = Math.round(tb.getBoundingClientRect().bottom - this.host.getBoundingClientRect().top);
      this.topPad = b + 6;
      this.host.parentElement?.style.setProperty('--tools-b', `${b}px`);   // style.css places the overlays below the toolbar
    }
    this.renderer.setSize(this.W, this.H, false);
    this.persp.aspect = this.W / this.H; this.persp.updateProjectionMatrix();
    Object.assign(this.ortho, { left: -this.W / 2, right: this.W / 2, top: this.H / 2, bottom: -this.H / 2 }); this.ortho.updateProjectionMatrix();
    if (this.composer) { this.composer.setSize(this.W, this.H); this.aoPass.setSize(this.W, this.H); }
    this.lineMats.forEach((m) => m.resolution.set(this.W, this.H));   // the contour width is in screen pixels
    this.moved();
  }

  /* ---- render loop: on demand; AO once the camera rests */
  _loop(now) {
    requestAnimationFrame(this._loop);
    if (!this.host.offsetParent) return;                 // hidden (closed popup, collapsed panel)
    let moving = this._stepAnim(now);
    if (this.tc) {                                   // the rotate gizmo (web/rater.js): shown only with its part, our camera
      this.tcTick?.();
      if (this.tc.camera !== this.camera) { this.tc.camera = this.camera; this.dirty = true; }
    }
    if (this.controls.update()) moving = true;
    if (this.onFrame && this.onFrame(now)) moving = true;   // part motion of the build room
    if (moving) { this.lastChange = now; this.dirty = true; }
    if (this.sectionActive() && (this.dirty || this.secPending)) this._syncSection(now);
    // no depth shading while the section is on: the bodies are see-through there (as in X-ray)
    const wantAO = this.ao && !this.xray && !this.sectionActive() && now - this.lastChange > STILL_MS;
    if (!this.dirty && !(wantAO && !this.aoShown)) return;
    this.head.position.copy(this.camera.position); this.head.target.position.copy(this.controls.target);
    this._render(wantAO);
    this.aoShown = wantAO; this.dirty = false;
  }

  _render(withAO) {
    const r = this.renderer;
    if (withAO && this._ensureComposer()) {
      this._syncAOCamera();
      this.composer.render();
    } else {
      r.setRenderTarget(null); r.clear(); r.render(this.scene, this.camera);
    }
    if (this.axScene) this._renderAxes();
  }

  _ensureComposer() {
    if (this.composer) return true;
    if (this.composerFailed) return false;
    try {
      const pr = this.renderer.getPixelRatio();
      const rt = new THREE.WebGLRenderTarget(this.W * pr, this.H * pr, { type: THREE.HalfFloatType, samples: 4 });
      this.composer = new EffectComposer(this.renderer, rt);
      this.renderPass = new RenderPass(this.scene, this.camera);
      this.aoPass = new PartAOPass(this.scene, this.camera, this.W, this.H);
      this.aoPass.updatePdMaterial({ lumaPhi: 10, depthPhi: 2, normalPhi: 3, radius: 6, rings: 2, samples: 16 });
      this.aoPass.blendIntensity = 0.9;
      this.composer.addPass(this.renderPass); this.composer.addPass(this.aoPass); this.composer.addPass(new OutputPass());
      this.composer.setSize(this.W, this.H); this.aoPass.setSize(this.W, this.H);
      this._aoScale();
      return true;
    } catch (e) {
      console.warn('depth shading unavailable:', e);
      this.composerFailed = true; this.composer = null;
      return false;
    }
  }

  /* the occlusion radius follows the size of what is shown: a few mm on a part, ~1 cm on a full build */
  _aoScale() {
    if (!this.aoPass) return;
    const b = this.frameBox3(), d = b.isEmpty() ? 300 : b.getSize(new THREE.Vector3()).length();
    const r = THREE.MathUtils.clamp(d * 0.018, 1.2, 12);
    this.aoPass.updateGtaoMaterial({ radius: r, thickness: r, distanceExponent: 1.5, scale: 1.1, samples: 16, distanceFallOff: 1 });
  }

  _syncAOCamera() {
    // GTAOPass r160 sets its PERSPECTIVE_CAMERA define only through a typo (definesPERSPECTIVE_CAMERA): set it here
    const cam = this.camera, p = cam.isPerspectiveCamera ? 1 : 0;
    this.renderPass.camera = cam; this.aoPass.camera = cam;
    for (const m of [this.aoPass.gtaoMaterial, this.aoPass.depthRenderMaterial]) {
      if (m.defines.PERSPECTIVE_CAMERA !== p) { m.defines.PERSPECTIVE_CAMERA = p; m.needsUpdate = true; }
    }
    // the normal / depth pass honours the section cut; its back faces stand in for the section caps
    const nm = this.aoPass.normalMaterial, on = this.sectionActive();
    if ((nm.clippingPlanes?.length ? 1 : 0) !== (on ? 1 : 0)) {
      nm.clippingPlanes = on ? [this.plane] : null; nm.side = on ? THREE.DoubleSide : THREE.FrontSide; nm.needsUpdate = true;
    }
  }

  setAO(on) { this.ao = on; this.aoShown = false; this.invalidate(); }

  /* ---- axis triad (bottom left) */
  _axes() {
    this.axScene = new THREE.Scene();
    this.axCam = new THREE.OrthographicCamera(-1.7, 1.7, 1.7, -1.7, 0.1, 20);
    const label = (text, color) => {
      const c = document.createElement('canvas'); c.width = c.height = 64;
      const g = c.getContext('2d'); g.font = 'bold 40px system-ui, sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
      g.fillStyle = color; g.fillText(text, 32, 34);
      const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(c), depthTest: false }));
      s.scale.set(0.62, 0.62, 1); return s;
    };
    const ax = viewerColor('axis');
    [[1, 0, 0, 0xe5534b, ax[0], 'X'], [0, 1, 0, 0x3fb950, ax[1], 'Y'], [0, 0, 1, 0x4c8eda, ax[2], 'Z']].forEach(([x, y, z, c, css, t]) => {
      const d = new THREE.Vector3(x, y, z);
      this.axScene.add(new THREE.ArrowHelper(d, new THREE.Vector3(), 1, c, 0.3, 0.17));
      const s = label(t, css); s.position.copy(d).multiplyScalar(1.38); this.axScene.add(s);
    });
  }
  _renderAxes() {
    const r = this.renderer, s = this.opt.axesSize || 96;
    this.axCam.position.copy(this.camera.position).sub(this.controls.target).setLength(5);
    this.axCam.quaternion.copy(this.camera.quaternion);
    r.setRenderTarget(null);
    r.setScissorTest(true); r.setViewport(6, 6, s, s); r.setScissor(6, 6, s, s);
    r.clearDepth(); r.render(this.axScene, this.axCam);
    r.setScissorTest(false); r.setViewport(0, 0, this.W, this.H);
  }

  /* ---- build box (outline, clearances, floor grid) and the section plane visual */
  drawBox([X, Y, Z], wall = {}) {
    const g = this.boxGroup; g.clear();
    const wxy = wall.xy || 0, wz = wall.floor || 0, wt = wall.top ?? wz;
    const outer = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(X, Y, Z)), this.M.box);
    outer.position.set(X / 2, Y / 2, Z / 2); g.add(outer);
    if (wxy > 0 || wz > 0 || wt > 0) {
      const ix = Math.max(X - 2 * wxy, 1), iy = Math.max(Y - 2 * wxy, 1), iz = Math.max(Z - wz - wt, 1);
      const inner = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(ix, iy, iz)), this.M.box2);
      inner.computeLineDistances(); inner.position.set(X / 2, Y / 2, wz + iz / 2); g.add(inner);
    }
    const step = X > 200 ? 20 : 10, pts = [];
    for (let x = 0; x <= X + 1e-6; x += step) pts.push(new THREE.Vector3(x, 0, 0), new THREE.Vector3(x, Y, 0));
    for (let y = 0; y <= Y + 1e-6; y += step) pts.push(new THREE.Vector3(0, y, 0), new THREE.Vector3(X, y, 0));
    g.add(new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(pts), this.M.grid));
    this.box = [X, Y, Z];
    this._sectionVisual(X, Y, X / 2, Y / 2);
    this.invalidate();
  }

  /* a floor grid under a single part (part popup) */
  drawPlate(b3) {
    const g = this.boxGroup; g.clear();
    const s = b3.getSize(new THREE.Vector3()), c = b3.getCenter(new THREE.Vector3());
    const step = Math.max(s.x, s.y) > 150 ? 20 : Math.max(s.x, s.y) > 40 ? 10 : 5;
    const hx = Math.ceil((s.x * 0.8 + step) / step) * step, hy = Math.ceil((s.y * 0.8 + step) / step) * step, pts = [];
    const x0 = Math.round(c.x / step) * step, y0 = Math.round(c.y / step) * step, z = b3.min.z;
    for (let x = -hx; x <= hx + 1e-6; x += step) pts.push(new THREE.Vector3(x0 + x, y0 - hy, z), new THREE.Vector3(x0 + x, y0 + hy, z));
    for (let y = -hy; y <= hy + 1e-6; y += step) pts.push(new THREE.Vector3(x0 - hx, y0 + y, z), new THREE.Vector3(x0 + hx, y0 + y, z));
    g.add(new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(pts), this.M.plate));
    this._sectionVisual(2 * hx, 2 * hy, x0, y0);
    this.invalidate();
  }

  _sectionVisual(sx, sy, cx, cy) {
    this.sectionGroup.clear();
    const pg = new THREE.PlaneGeometry(sx, sy);
    const pm = new THREE.Mesh(pg, this.M.secFill);
    pm.position.set(cx, cy, 0); pm.userData.noAO = true; this.sectionGroup.add(pm);
    const pe = new THREE.LineSegments(new THREE.EdgesGeometry(pg), this.M.secEdge);
    pe.position.set(cx, cy, 0); this.sectionGroup.add(pe);
  }

  /* ---- parts: material, feature edges (the section caps are built by _syncSection) */
  partMaterial(color, vertexColors) {
    const m = new THREE.MeshStandardMaterial({ vertexColors, color: vertexColors ? 0xffffff : color, roughness: 0.55, metalness: 0,
      side: THREE.FrontSide, transparent: this.xray, opacity: this.xray ? 0.28 : 1, depthWrite: !this.xray,
      clippingPlanes: this.clipOn ? [this.plane] : null,
      polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 });   // edges win the depth test
    // the pale body of the section look: the colour mixed towards paleTo by paleAmt (0 = the part colour itself)
    const U = this.U;
    m.onBeforeCompile = (sh) => {
      sh.uniforms.paleAmt = U.paleAmt; sh.uniforms.paleTo = U.paleTo;
      sh.fragmentShader = 'uniform float paleAmt;\nuniform vec3 paleTo;\n' + sh.fragmentShader.replace('#include <color_fragment>',
        '#include <color_fragment>\n\tdiffuseColor.rgb = mix(diffuseColor.rgb, paleTo, paleAmt);');
    };
    m.customProgramCacheKey = () => 'knapsack-pale';
    return m;
  }

  /* o: a mesh; prep: {g, e, plainCap} of prepGeometry; color: the part colour (hex string or number, a light step of
     PALETTE_REF, shown in the theme's step) unless the geometry has vertex colours. plainCap: a neutral section cap
     (the issue map, where a cap must not look like a problem) */
  dress(o, prep, color = 0x8fa3bf) {
    o.geometry = prep.g;
    const vc = !!prep.g.attributes.color;
    o.material = this.partMaterial(vc ? 0xffffff : partColor(color), vc);
    o.userData.part = true; o.userData.srcColor = vc ? null : color; o.userData.plainCap = !!prep.plainCap;
    if (prep.e) {
      const ln = new THREE.LineSegments(prep.e, this.edgeMat);
      ln.userData.edge = true; ln.visible = this.showEdges || this.xray; ln.raycast = () => {};
      o.add(ln);
    }
    if (this.clipOn) this._lookOf(o);                // a part added while the section is on (build room)
    return o;
  }

  /* replace the content by a glTF model (preview, result): src = URL or the GLB as an ArrayBuffer. isCurrent() false
     once the model has arrived (a newer request was made meanwhile): the content stays, the result is null */
  async loadModel(src, { offset = null, kind = null, isCurrent = null } = {}) {
    const { gltf, r } = typeof src === 'string' ? await fetchGLB(src) : { gltf: await loader.parseAsync(src, ''), r: null };
    if (isCurrent && !isCurrent()) return null;
    let tris = 0;
    gltf.scene.traverse((o) => { if (o.isMesh) tris += (o.geometry.index ? o.geometry.index.count : o.geometry.attributes.position.count) / 3; });
    const fine = tris < 2.5e6;                   // smooth shading + feature edges unless the scene is huge
    const cache = new Map();                     // copies of a part share one geometry in the file -> process it once
    const meshes = [];
    gltf.scene.traverse((o) => { if (o.isMesh) meshes.push(o); });
    for (const o of meshes) {
      let c = cache.get(o.geometry.uuid);
      if (!c) {
        c = fine ? prepGeometry(o.geometry) : { g: o.geometry, e: null };
        themeVertexColors(c.g);                  // the file's sRGB part colours, in the theme's step
        cache.set(o.geometry.uuid, c);
      }
      this.dress(o, c);
      if (!fine) o.material.flatShading = true;
    }
    if (offset) gltf.scene.position.set(...offset);
    this.setContent(gltf.scene, kind);
    return { gltf, r };
  }

  setContent(obj, kind = null) {
    this.content.clear(); this.overlay.clear(); this.setHover(null);
    if (obj) this.content.add(obj);
    this.content.userData.kind = kind;
    this.clipOn = null; this.secSig = null; this.applySection();
    this._aoScale(); this.invalidate();
  }

  /* ---- views and framing: exact fit of the parts (or the box) into the free part of the viewer */
  frameBox3() {
    if (this.frameMode === 'parts' || !this.box) {
      this.content.updateMatrixWorld(true);
      const b = new THREE.Box3();
      this.content.traverse((o) => { if (o.isMesh && !o.userData.cap) b.expandByObject(o); });
      if (!b.isEmpty()) return b;
    }
    const [X, Y, Z] = this.box || [100, 100, 100];
    return new THREE.Box3(new THREE.Vector3(0, 0, 0), new THREE.Vector3(X, Y, Z));
  }
  computeFit(dir, b3, cam) {
    const { xc, yc, zc } = basis(dir), W = this.W, H = this.H;
    const P = [];
    for (const x of [b3.min.x, b3.max.x]) for (const y of [b3.min.y, b3.max.y]) for (const z of [b3.min.z, b3.max.z]) {
      const v = new THREE.Vector3(x, y, z); P.push([v.dot(xc), v.dot(yc), v.dot(zc)]);
    }
    const mn = [0, 1, 2].map((j) => Math.min(...P.map((p) => p[j]))), mx = [0, 1, 2].map((j) => Math.max(...P.map((p) => p[j])));
    const c = [0, 1, 2].map((j) => (mn[j] + mx[j]) / 2);
    const m = 0.07, aw = W * (1 - 2 * m), ah = Math.max(H - this.topPad - this.botPad, 40) * (1 - 2 * m);
    const shiftPx = (this.topPad - this.botPad) / 2;     // centre of the free area sits this far below the canvas centre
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
  animateTo(to, dur = 380) {
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) dur = 1;     // reduced motion: jump, no camera flight
    this.anim = { from: { pos: this.camera.position.clone(), target: this.controls.target.clone(), zoom: this.camera.zoom }, to, t0: performance.now(), dur };
    this.invalidate();
  }
  _stepAnim(now) {
    if (!this.anim) return false;
    const k = Math.min(1, (now - this.anim.t0) / this.anim.dur), e = 1 - Math.pow(1 - k, 3);
    const { from, to } = this.anim, camera = this.camera;
    const o0 = from.pos.clone().sub(from.target), o1 = to.pos.clone().sub(to.target);
    const l0 = o0.length(), l1 = o1.length(), d0 = o0.normalize(), d1 = o1.normalize();
    const q = new THREE.Quaternion().setFromUnitVectors(d0, d1);
    const dir = d0.clone().applyQuaternion(new THREE.Quaternion().slerp(q, e));
    const tg = from.target.clone().lerp(to.target, e);
    camera.position.copy(tg).addScaledVector(dir, l0 + (l1 - l0) * e);
    this.controls.target.copy(tg);
    if (camera.isOrthographicCamera && to.zoom) {
      camera.zoom = Math.exp(Math.log(from.zoom) + (Math.log(to.zoom) - Math.log(from.zoom)) * e);
      camera.updateProjectionMatrix();
    }
    if (k >= 1) this.anim = null;
    return true;
  }
  setView(v, instant) {
    this.resize();
    this.curView = v;
    const f = this.computeFit(DIRS[v], this.frameBox3(), this.camera);
    if (instant) {
      this.camera.position.copy(f.pos); this.controls.target.copy(f.target); this.camera.zoom = f.zoom;
      this.camera.updateProjectionMatrix(); this.controls.update(); this.moved();
    } else this.animateTo(f);
    this.opt.onView?.(v);
  }
  fit() {
    this.resize();
    const dir = this.camera.position.clone().sub(this.controls.target).normalize();
    this.animateTo(this.computeFit([dir.x, dir.y, dir.z], this.frameBox3(), this.camera));
  }
  focus(point) {
    const off = this.camera.position.clone().sub(this.controls.target);
    const to = { target: point.clone(), pos: point.clone().add(off), zoom: this.camera.zoom };
    if (this.camera.isOrthographicCamera) to.zoom = this.camera.zoom * 1.6;
    else to.pos = point.clone().addScaledVector(off.clone().normalize(), off.length() / 1.6);
    this.animateTo(to);
  }
  setOrtho(on) {
    const persp = this.persp, ortho = this.ortho, H = this.H;
    const target = this.controls.target.clone(), off = this.camera.position.clone().sub(target);
    const dist = off.length(), dir = off.normalize(), tanV = Math.tan(THREE.MathUtils.degToRad(persp.fov / 2));
    if (on && this.camera !== ortho) {
      ortho.zoom = H / (2 * dist * tanV); ortho.position.copy(target).addScaledVector(dir, dist); ortho.updateProjectionMatrix(); this.camera = ortho;
    } else if (!on && this.camera !== persp) {
      persp.position.copy(target).addScaledVector(dir, H / (2 * ortho.zoom * tanV)); this.camera = persp;
    }
    this.anim = null; this.controls.object = this.camera; this.controls.update(); this.moved();
  }
  get isOrtho() { return this.camera === this.ortho; }

  /* ---- display modes */
  setEdges(on) { this.showEdges = on; this._applyLook(); }
  /* X-ray: see-through parts; their feature edges stay visible (light, through all parts) to show cavities and inner features */
  setXray(on) {
    this.xray = on;
    if (on) this.edgeMat.color.set(viewerColor('xray')); else this.edgeMat.color.setHex(0x0d1015); this.edgeMat.opacity = on ? 0.55 : 0.6;
    this._applyLook();
  }
  /* the look of the parts: plain; X-ray (see-through, edges through all parts); section (below the cut pale and
     see-through, its feature edges in the part's hue; X-ray on top makes the bodies fainter still). The caps of the
     section are built by _syncSection. */
  _applyLook() {
    this.U.paleAmt.value = this.clipOn ? LOOK[viewerColor('mode')].pale : 0;
    this.content.traverse((o) => { if (o.isMesh && o.userData.part) this._lookOf(o); });
    this.invalidate();
  }
  _lookOf(o) {
    const sec = !!this.clipOn, T = LOOK[viewerColor('mode')], m = o.material, see = sec || this.xray;
    if (m.transparent !== see) { m.transparent = see; m.needsUpdate = true; }
    m.opacity = sec ? (this.xray ? T.xalpha : T.alpha) : this.xray ? 0.28 : 1; m.depthWrite = !see;
    for (const ln of o.children) {
      if (!ln.userData.edge) continue;
      ln.visible = see || this.showEdges;
      ln.material = sec ? this._edgeMat(sectionColors(this._baseOf(o), viewerColor('mode')).edge) : this.edgeMat;
    }
  }
  /* the part colour of a mesh as the theme shows it (sRGB hex): its material colour, the dominant colour of its file's
     vertex colours, or the neutral cap colour (issue map) */
  _baseOf(o) {
    if (o.userData.plainCap) return viewerColor('cap');
    if (o.userData.srcColor != null) return partColor(o.userData.srcColor);
    if (o.geometry.userData.baseHex) return partColor(o.geometry.userData.baseHex);
    return viewerColor('cap');
  }
  _edgeMat(hex) {
    let m = this.edgeMats.get(hex);
    if (!m) {
      m = new THREE.LineBasicMaterial({ color: hex, transparent: true, opacity: LOOK[viewerColor('mode')].edgeA, clippingPlanes: [this.plane] });
      this.edgeMats.set(hex, m);
    }
    m.opacity = LOOK[viewerColor('mode')].edgeA;
    return m;
  }
  _capMat(hex) {
    let m = this.capMats.get(hex);
    if (!m) { m = new THREE.MeshBasicMaterial({ color: hex, side: THREE.DoubleSide }); this.capMats.set(hex, m); }
    return m;
  }
  _lineMat(hex, w) {
    const k = `${hex}|${w}`;
    let m = this.lineMats.get(k);
    if (!m) {
      // screen-space wide lines, drawn in front of the cap they outline (polygon offset)
      m = new LineMaterial({ color: hex, linewidth: w, worldUnits: false, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -6 });
      m.resolution.set(this.W, this.H); this.lineMats.set(k, m);
    }
    return m;
  }

  /* ---- section plane (cut at a height; the parts below pale, caps in the cut) */
  sectionActive() { return this.section.pinned || this.section.temp !== null; }
  sectionHeight() { return this.section.temp !== null ? this.section.temp : this.section.h; }
  applySection() {
    const on = this.sectionActive(), h = this.sectionHeight();
    this.plane.constant = h;
    if (this.clipOn !== on) {
      this.content.traverse((o) => { if (o.isMesh) { o.material.clippingPlanes = on ? [this.plane] : null; o.material.needsUpdate = true; } });
      this.edgeMat.clippingPlanes = on ? [this.plane] : null; this.edgeMat.needsUpdate = true;
      this.clipOn = on;
      this._applyLook();
      if (!on) this._clearCaps();
    }
    this.sectionGroup.visible = on; this.sectionGroup.position.z = h; this.capGroup.visible = on;
    if (on) this.secPending = true;                  // the caps follow on the next frame (one rebuild per frame at most)
    this.opt.onSection?.(on, h);
    this.invalidate();
  }
  /* rebuild the caps when the height, the theme or a part's place changed. While parts move (build room, replay) at
     most every 90 ms; a new height is followed at once. force: now (snapshot). */
  _syncSection(now, force = false) {
    const h = this.sectionHeight();
    this.content.updateMatrixWorld();
    let acc = 0, n = 0;
    this.content.traverse((o) => {
      if (!o.isMesh || !o.userData.part || !o.visible) return;
      const e = o.matrixWorld.elements;
      acc += (e[12] * 1.31 + e[13] * 1.73 + e[14] * 2.17 + e[0] * 3 + e[1] * 5 + e[2] * 7 + e[4] * 11 + e[5] * 13 + e[6] * 17) * (n % 7 + 1); n++;
    });
    const sig = `${h}|${viewerColor('mode')}|${n}|${acc}`;
    if (sig === this.secSig) { this.secPending = false; return; }
    if (!force && h === this.secH && now - this.secAt < 90) { this.secPending = true; return; }
    this.secSig = sig; this.secAt = now; this.secH = h; this.secPending = false;
    this._buildCaps(h);
  }
  _clearCaps() {
    for (const o of this.capGroup.children) o.geometry.dispose();
    this.capGroup.clear(); this.secSig = null;
    for (const k of ['sectionH', 'sectionCaps', 'sectionSegments']) delete this.host.dataset[k];
  }
  /* every part cut at h: its cap (the fill of the cut) in the bright colour of its part, one mesh per colour, and the
     contours of all parts as one set of wide lines */
  _buildCaps(h) {
    for (const o of this.capGroup.children) o.geometry.dispose();
    this.capGroup.clear();
    const mode = viewerColor('mode'), T = LOOK[mode], fills = new Map(), segs = [];
    let nseg = 0;
    this.content.traverse((o) => {
      if (!o.isMesh || !o.userData.part || !o.visible) return;
      const s = sliceMesh(o, h);
      if (!s) return;
      const col = sectionColors(this._baseOf(o), mode).cap;
      if (s.fill.length) { if (!fills.has(col)) fills.set(col, []); fills.get(col).push(s.fill); }
      segs.push(s.segs); nseg += s.segs.length / 4;
    });
    for (const [col, list] of fills) {
      const pos = new Float32Array(list.reduce((a, f) => a + f.length, 0) * 1.5);
      let k = 0;
      for (const f of list) for (let i = 0; i < f.length; i += 2) { pos[k++] = f[i]; pos[k++] = f[i + 1]; pos[k++] = h; }
      const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(pos, 3));
      const m = new THREE.Mesh(g, this._capMat(col)); m.userData.noAO = true; m.userData.sectionCap = true; m.raycast = () => {};
      this.capGroup.add(m);
    }
    if (nseg) {
      const p = new Float32Array(nseg * 6);
      let k = 0;
      for (const s of segs) for (let i = 0; i < s.length; i += 4) { p[k++] = s[i]; p[k++] = s[i + 1]; p[k++] = h; p[k++] = s[i + 2]; p[k++] = s[i + 3]; p[k++] = h; }
      const g = new LineSegmentsGeometry(); g.setPositions(p);
      const ln = new LineSegments2(g, this._lineMat(T.line, T.linewidth)); ln.userData.noAO = true; ln.userData.sectionLine = true; ln.raycast = () => {};
      this.capGroup.add(ln);
    }
    // what the section shows, on the viewer element (for the flows and tests): cap colours and contour segments
    Object.assign(this.host.dataset, { sectionH: h.toFixed(2), sectionCaps: String(fills.size), sectionSegments: String(nseg) });
    this.dirty = true;
  }

  /* ---- picking, hover, double-click focus */
  pick(ev) {
    const r = this.renderer.domElement.getBoundingClientRect();
    this.ndc.set(((ev.clientX - r.left) / r.width) * 2 - 1, -((ev.clientY - r.top) / r.height) * 2 + 1);
    this.ray.setFromCamera(this.ndc, this.camera);
    const meshes = [];
    this.content.traverse((o) => { if (o.isMesh && !o.userData.cap && o.visible) meshes.push(o); });
    const cut = this.sectionActive() ? this.sectionHeight() : Infinity;
    return this.ray.intersectObjects(meshes, false).find((h) => h.point.z <= cut + 1e-6) || null;
  }
  setHover(obj) {
    if (this.hoverObj && this.hoverObj !== obj && this.hoverObj.material?.emissive) this.hoverObj.material.emissive.setHex(0x000000);
    this.hoverObj = obj;
    if (obj?.material?.emissive) obj.material.emissive.setHex(0x1d3a5c);
    this.invalidate();
  }
  _events() {
    const el = this.renderer.domElement;
    let downAt = null, lastMove = 0;
    el.addEventListener('pointerdown', (ev) => { downAt = [ev.clientX, ev.clientY]; this.setHover(null); this.opt.onHover?.(null, ev); });
    el.addEventListener('pointerup', (ev) => {
      if (!downAt || Math.hypot(ev.clientX - downAt[0], ev.clientY - downAt[1]) > 4) { downAt = null; return; }
      downAt = null;
      if (this.clickGuard?.()) return;              // the press turned a part with the rotate gizmo (web/rater.js)
      if (ev.button === 0) this.opt.onClick?.(this.pick(ev), ev);
    });
    el.addEventListener('pointermove', (ev) => {
      if (this.dragging || this.anim || ev.buttons) return;
      const now = performance.now(); if (now - lastMove < 45) return; lastMove = now;
      const h = this.pick(ev);
      this.setHover(this.opt.hoverHighlight === false ? null : h ? h.object : null);
      this.opt.onHover?.(h, ev);
    });
    el.addEventListener('pointerleave', (ev) => { this.setHover(null); this.opt.onHover?.(null, ev); });
    el.addEventListener('dblclick', (ev) => {
      const h = this.pick(ev);
      if (!h) this.fit(); else this.focus(h.point);
    });
  }

  /* world point / normal of a hit in the coordinates of the object it belongs to (e.g. part coordinates) */
  static localHit(hit, obj) {
    const inv = new THREE.Matrix4().copy(obj.matrixWorld).invert();
    const p = hit.point.clone().applyMatrix4(inv);
    const n = hit.face.normal.clone().transformDirection(hit.object.matrixWorld).transformDirection(inv);
    return { p, n };
  }

  snapshot(type = 'image/png') {
    if (this.sectionActive()) this._syncSection(performance.now(), true);
    this._render(this.ao && !this.xray && !this.sectionActive()); return this.renderer.domElement.toDataURL(type);
  }
}

/* small offscreen renderer for the part thumbnails (part cards) */
export class Thumbnailer {
  constructor(w = 192, h = 144) {
    this.w = w; this.h = h;
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    this.renderer.setSize(w, h, false);
    this.scene = new THREE.Scene();
    this.scene.add(new THREE.HemisphereLight(0xffffff, 0x2a3140, 0.9));
    const sun = new THREE.DirectionalLight(0xffffff, 1.4); sun.position.set(0.8, -1.4, 2.0); this.scene.add(sun);
    const fill = new THREE.DirectionalLight(0xffffff, 0.45); fill.position.set(-1, 1, 0.4); this.scene.add(fill);
    this.cam = new THREE.OrthographicCamera(-1, 1, 1, -1, -1e5, 1e5);
    this.edgeMat = new THREE.LineBasicMaterial({ color: 0x0d1015, transparent: true, opacity: 0.55 });
    this.queue = Promise.resolve();
  }
  /* a thumbnail of a part in its colour as the current theme shows it, turned by R (rows, part -> build) if given */
  render(prep, color, R = null) {
    const job = this.queue.then(() => {
      const mesh = new THREE.Mesh(prep.g, new THREE.MeshStandardMaterial({ color: partColor(color), roughness: 0.55, metalness: 0, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 }));
      if (prep.e) mesh.add(new THREE.LineSegments(prep.e, this.edgeMat));
      if (R) { mesh.quaternion.setFromRotationMatrix(new THREE.Matrix4().set(...R[0], 0, ...R[1], 0, ...R[2], 0, 0, 0, 0, 1)); mesh.updateMatrixWorld(true); }
      this.scene.add(mesh);
      const b = new THREE.Box3().setFromObject(mesh), c = b.getCenter(new THREE.Vector3());
      const v = basis(DIRS.iso), dir = v.zc;
      const P = [];
      for (const x of [b.min.x, b.max.x]) for (const y of [b.min.y, b.max.y]) for (const z of [b.min.z, b.max.z]) {
        const q = new THREE.Vector3(x, y, z).sub(c); P.push([q.dot(v.xc), q.dot(v.yc)]);
      }
      const ex = Math.max(...P.map((p) => Math.abs(p[0]))), ey = Math.max(...P.map((p) => Math.abs(p[1])));
      const s = Math.max(ex / (this.w / 2), ey / (this.h / 2)) * 1.12 || 1;
      Object.assign(this.cam, { left: -this.w / 2 * s, right: this.w / 2 * s, top: this.h / 2 * s, bottom: -this.h / 2 * s });
      this.cam.position.copy(c).addScaledVector(dir, 1000); this.cam.up.set(0, 0, 1); this.cam.lookAt(c); this.cam.updateProjectionMatrix();
      this.renderer.setClearColor(0x000000, 0); this.renderer.clear();
      this.renderer.render(this.scene, this.cam);
      const url = this.renderer.domElement.toDataURL('image/png');
      this.scene.remove(mesh); mesh.material.dispose();
      return url;
    });
    this.queue = job.catch(() => null);
    return job;
  }
}
