# knapsack — UI notes (theme, colours, section view)

These are the notes on the parts of the browser interface that knapsack 7 kept from knapsack 5 and 6: the two themes,
the part colours per theme, the section view and the contrast checks. `web/style.css` and `web/section.js` refer to
them. The progress logs of the features knapsack 7 removed (the Learning view, the layout editor, the training box,
Rate / flag, sharing, face roles and the goal mix) were removed with them; they are in the history of branch `v6`.
What the interface of knapsack 7 does is described in the README (Browser flow); the consumer colours are described
at the top of `web/consumers.js`.

## Design

Quiet chrome after Medium: content first, near-monochrome with one green accent, serif headings (Charter stack) over
the system sans, hairlines instead of grey cards and shadows, pill buttons, text tabs with an underline for the steps
and the viewer toolbar, app-drawn sliders. System fonts only, so the app stays offline. The contrast of every text /
background token pair passes WCAG AA in both themes.

## Themes, colours and the section view (measured for knapsack 5, 2026-10-19)

* **Navy theme, the default** (`web/style.css`): one token block per theme, `:root` = navy, `:root[data-theme="light"]`
  = v4's light look; the OS setting no longer picks the theme. Page / panels `--bg` #0a1930, 3D viewer `--viewer`
  #0e1f39, dialogs `--sheet` #11233d, ink #e8edf5, muted #9aacc8, hairlines #182840 / #263854, green accent #3fb950
  (text #4cc35e), white pill buttons with navy ink. Structure unchanged (quiet chrome, hairlines, pill buttons, serif
  headings, text tabs). The theme toggle switches navy <-> light; the choice is stored per browser under
  `knapsack.ui-theme` (a v4 choice under `theme` is not taken over, so v5 opens in navy); an inline script in
  `index.html` applies a stored light theme before the first paint, `<html data-theme="dark">` is the default.
  `data-theme="dark"` means navy; v4's grey dark theme is gone.
* **Part colours per theme**: the engine's palette (`knapsack_core.PALETTE`, the dataviz light steps) fails the
  dark lightness band on navy (orange 0.671, yellow 0.764, magenta 0.716 > 0.67), so on navy every part is shown in
  the dark step of its slot (`--parts`, `viewer.partColor`; cards, thumbnails, popup swatch, preview, build room,
  result). Exports, the PDF and the PNG keep the light steps. The GLB vertex colours of the result / preview files
  (8-bit sRGB from trimesh, read as linear by GLTFLoader, so v4 showed them lighter than the cards) are now shown as
  the part colours of the cards and the build room.
* **Section look** (`web/section.js`, `web/viewer.js`): with the section on (S, the section bar, the chart hover /
  pin) every part is sliced at the cut on the CPU (triangle / plane intersection in world coordinates, segments
  chained into loops, holes by nesting depth, ear-cut fill): the cap is a real polygon in the cutting plane, opaque
  and unlit, in a bright, saturated version of the part colour (OKLCH: the part's hue at full chroma, lightness set
  to relative luminance 0.20 light / 0.295 navy), outlined by a 3.2 px screen-space contour (three r160
  `LineSegments2` / `LineMaterial`, vendored under `web/vendor/jsm/lines/`) in near-black #141c2b (light) or white
  (navy). The bodies below the cut turn pale (mixed 62 % / 50 % towards white in the part shader) and see-through
  (opacity 0.42 light / 0.2 navy; with X-ray 0.18 / 0.09), with their feature edges always drawn, in a darker
  (light) or lighter (navy) shade of the part's hue. Above the cut stays hidden. Issue maps keep a neutral cap
  (`--viewer-cap`). Depth shading pauses while the section is on (see-through bodies, as in X-ray). The caps follow
  every height change at once (one rebuild per frame at most) and moving parts (build room, replay) at most every
  90 ms. The v4 back-face caps are gone. The chart <-> section link, the section slider, the cursor-following chart
  tip and the pinned section are unchanged. The viewer element carries `data-section-h / -caps / -segments` (what
  the section shows; used by the flows).
* Contrast (flows/contrast5.py of the run, every pair of v4's list plus the neutral cap): 0 FAIL in both themes; navy
  body text 14.95:1, captions 7.62:1 (5.93:1 on chips), accent text 6.32-7.76:1, bad text 4.52:1 on bad-soft,
  input underline 4.10:1, switch off 4.20:1, build box outline 5.52:1, section plane outline 7.70:1. Section look
  (computed by section.js): cap on the viewer 3.9:1 light / 5.4:1 navy, contour on the cap 4.0:1 / 3.0:1, contour on
  the viewer 15.9:1 / 16.5:1, edges on the pale body 5.2-6.0:1 / 3.3-3.7:1, cap on the pale body 3.5-3.7:1 light,
  1.8-2.0:1 navy (there the cap is told apart by its full chroma, opacity and the white contour).
* Palettes (dataviz validate_palette.js): part / issue colours, dark steps on the navy viewer #0e1f39 and page
  #0a1930: ALL PASS (worst adjacent CVD ΔE 8.4, normal-vision 19.3, all >= 3:1); light steps on #f7f7f7: PASS with the
  v4 contrast WARN (labelled); chart
  jump + limit on navy #4b93ea / #e8644e: PASS (ΔE 22.7 / 29.6), the first navy picks #6fb6ff / #f17264 failed the
  band.
* Slicing cost (Chromium, swiftshader, shared CPU): a 1.2 M-triangle torus knot 22-46 ms per height, a 4 k-triangle
  tube 31 ms on the first call (JIT); fill areas exact (tube 2199.1 = π(40² - 30²); a plate with 9 holes 6291.2 vs
  6290.4 of the true circles).
