// "Our workflow": the 3D tour of the production site loads only where the browser can show 3D (WebGL); otherwise,
// or when the 3D module fails, the sketch of the room below stays (nothing breaks).
function webgl() {
  try {
    const c = document.createElement('canvas');
    const gl = c.getContext('webgl2') || c.getContext('webgl');
    if (gl) gl.getExtension('WEBGL_lose_context')?.loseContext();      // only a probe: free it at once
    return !!gl;
  } catch (e) { return false; }
}
const tour = document.querySelector('.tour');
if (webgl()) {
  import('./workflow3d.js').catch((e) => { console.warn('3D tour not loaded, showing the sketch:', e); tour?.setAttribute('hidden', ''); });
} else {
  tour?.setAttribute('hidden', '');
}
