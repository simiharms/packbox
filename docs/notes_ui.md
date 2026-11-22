# knapsack — UI workstream notes

## Progress log (newest first)

* **v6 learning environment, review fixes (v6-learn, 2026-11-22)**
  * Part popup (`web/popup.js`): *Try* - the rule-book view turns the part ±90° about X / Y / Z (buttons in the
    explanation, keys T Y R with Shift the other way; free in `popupKey`), the rings of the rotate gizmo (G; off by
    default in the popup, snap 15°), *rule book* (back) and undo. The bars compare the rule book's orientation with
    yours (`GET /api/part/<uid>/rate` with the popup's unconfirmed settings and rules: the packer's numbers; an estimate
    while a ring is dragged), the faces take the issue colours of the exact rating with the legend, a ghost shows the
    rule book's pose. A try only: nothing is stored. The rule-book view now draws the part's own geometry turned by R
    (the same mesh as the server's preview) so the gizmo starts from the shown orientation; a settings change rates
    both sides again.
  * Label tab: a turn that takes the part (or the gizmo at its centre) out of its view - a 120 mm bar stood up - fits
    that view again, centred on the part and wide enough for the ghost (`rater.outOfView` / `fitAround`); a part that
    still fits keeps the view.
  * Result step: under the buttons, *store the turned part(s) as orientation label(s)* (on by default) appears while a
    part is tilted and says when the rule book rates it worse than packed; unticked, the save stores no orientation
    label (`orient_labels: false`) and the message says so.
  * Browser check (scratchpad `learn_learn/pw_fix.py`, Chromium, deviceScaleFactor 2): 14 checks pass, screenshots
    `samples/learnfix_*.png`.

* **v6 learning environment, browser part (v6-learn, 2026-11-22)** — the owner: "better controls for the learning
  environment. I want to be able to move the parts such that I can show what orientation would be better than the
  initial orientation. The issue bar showing which factor contributes the most for a bad rating should also update if
  the user moves the part."
  * `web/rater.js` (new): `Rater` (the client of `GET /api/part|job|learn/.../rate`: one request in flight, the newest
    rotation wins; `mask=0&xsec=0` while a ring is dragged, the full rating with the face mask on release),
    `issueBar` (the factors of a rating as bars, largest first on either side - a factor the turn removed stays in view -,
    initial vs now in one hue / two steps, the total
    initial -> now with "better / worse by x", an *estimate* tag while O-XSEC is left out), `Turner` (three r160
    `TransformControls` in rotate mode, world axes, snap 15°; the orbit pauses while a ring is dragged; "lay a face on
    the plate" = the smallest rotation of the picked face's normal to -Z, so the heading stays; the ghost of the initial
    pose; the turned part keeps its box's XY centre and bottom, as knapsack_edit does). `TransformControls.js` is
    vendored unchanged from three@0.160.0 (MIT, `web/vendor/THREE_LICENSE.txt`), the revision of the vendored three.
  * Layout editor (Result step and training box, `web/editor.js`): pad rows move / turn / step; turn ±90° about X, Y,
    Z (buttons; keys T, Y, R, Shift the other way; the cage only about Z), *drag rings* (G), *snap 15°*, *lay a face
    down* (L, then click the face; Esc cancels), *initial* (back to the packed orientation where the part stands: its
    turns drop out when it has no moves of its own), *issues* (I: the selected part in its issue colours with the
    legend `#edit-legend` / `#train-legend`). A drag is one `{op:'orient', R}` move (undo: one step); an orient
    replaces the turns of the same part right before it (compactMoves). While a ring is dragged only the rating is
    asked; the layout is validated on release. The panel shows the selected part's issue bar (initial = packed vs
    now) from the validation's orient rows or the newest rating, the lock and orientation-rule notes. Free keys
    checked against every keydown handler: T Y L G I (R was the Z turn already).
  * Training box (`web/training.js`): the live issue bar on `/api/learn/rate`, the J-term bars (packed vs edited,
    largest first) under the figures, the save message names the orientation labels it stored (`orient_note`).
  * Label tab (`web/learn.js`): both sides are rated on the server on load (`/api/learn/rate?i=`: the bars are the
    numbers every turn after it gets; the record's own penalty shows as "logged when packed") and drawn from the
    stored mesh in part coordinates (`/api/learn/part.glb`) with their issue colours (a legend while a face has a
    problem). A turn bar acts on side A or B (click a view or the A / B buttons): ±90° about X / Y / Z (T Y R), drag
    rings, snap, lay a face down, back to the logged orientation, undo / redo (Ctrl+Z / Ctrl+Shift+Z), issues. A turned
    side shows the ghost of its logged pose and bars "A as logged" vs "yours"; the question below asks "Is your
    orientation better than A as logged?" with *Save: this orientation is better* / *Equal* / *No - A was better*
    (`POST /api/learn/orient-edit`, the server rates both) and *back to A*; the A / B keys wait until no side is turned.
  * Fixed on the way: the camera sync of the two Label views took the follower's distance after moving it to its
    target (distance 0), which turned the follower into a top view whenever the other view was touched.
  * Browser check (scratchpad `learn6ui/pw_learn.py`, Chromium, deviceScaleFactor 2): packs a small job in the UI,
    turns the clamp ring +90° about X with the pad button in the Result editor (bar initial vs now, legend, the bar
    scrolled into the panel's view, undo), drags the X ring in the training box's side view (an estimate mid-drag,
    exact on release), saves a block turned about X (an orientation label), turns side A of a Label pair by the button
    and by a drag (mid-drag the question shows the bar's numbers), saves "this orientation is better", lays a face of B
    on the plate (its card fits without scrolling) and turns A in the light theme. Screenshots `samples/learn_*.png`.
    28 checks pass. Measured there (software WebGL, no GPU, at deviceScaleFactor 2): a ±90° button to the exact bar
    250-370 ms in the page (most of it drawing frames); rate requests timed in the browser 5-9 ms median while a ring is
    dragged (`mask=0&xsec=0`, 10-26 ms at most), 7-16 ms median for a full rating; a validation 17-52 ms median.
  * Fixed after looking at the screenshots: the turned side's bar card of the Label tab overflowed its 180 px (the
    key of the two series and "+n smaller factors" now go into the head's second line, four bars when turned, five
    otherwise: `issueBar(..., {compact})`); the long term names were cut in the narrow panels (`warpage`,
    `cross-section`, `small features`); the narrow issue legends cut their labels (the Label views hide the rule id,
    it is in the tooltip; the training view's legend is 270 px); the Result card's issue bar sat below the fold after a
    turn (the editor scrolls it into the panel's view on a turn and after each check, not while a ring is dragged);
    while a ring is dragged the Label tab's question showed the exact logged penalty next to the bar's estimate (both
    are estimates now, marked); the Model tab counts the orientation labels shown by turning.

* **v5.0 final (branch v5, 2026-10-19)** — v5-int with the three review branches merged (engine, UI, learning). The
  four browser flows pass on it (flow_v5 43/43 with the palette check of UI-1, flow_edit 47/47, flow_main5 43/43,
  flow_learn5 64/64 with the private rating of RL-12). The screenshots were made again with `shots_v5.py` and compared
  with docs/ui_v5_*.png: the engine and learning fixes change nothing they show (the only differences are timings,
  dates and job A's layout, which the Quick run in time mode varies from run to run), so the images of the UI review
  are kept.

* **v5 review fixes, UI lens (v5-fix-ui, 2026-10-19)** — the findings UI-1..UI-8 of the v5 review.
  * Part colours: the server (`hex_color`) and the GLB writer truncate the palette floats (#2a78d5 for #2a78d6, 6 of 8
    slots), so cards, swatches and 3D views missed the theme step. `viewer.js paletteRef` maps a colour within 2 per
    channel of a `PALETTE_REF` entry to that entry (`partColor`, the GLB vertex colours, the section's cap colours).
  * Export block: `POST /api/job/<id>/edit/close` drops the server's block; the page sends it on Close, when another
    result replaces the editor, on pagehide (keepalive) and when it shows a result no editor of the page edits (a
    reload). While blocked the report CSV / JSON links lose their href and tab stop; `/file/<kind>` answers 409 too
    (not the GLB).
  * Unsaved moves: a `beforeunload` prompt while the Result editor or the training box has unsaved moves; Execute
    with an unsaved edit goes back to the Result step and asks for Save / Discard; the training box's close / Esc
    says how many moves are unsaved and closes on the second press (moves unchanged).
  * Invalid parts: the red skin is hatched with light diagonal stripes in screen space (a cue that does not depend on
    the hue: red was close to the orange and red slots).
  * Training box: the toolbar of the result view (`#train-tools`: Iso / Top / Front / Side, Fit, Ortho, Edges, X-ray,
    Section with `#train-sec`) and its keys while the box is open; the build label sits under it (`.ttl`).
  * Rate / flag: the form's buttons and the hint are a sticky bar (`.flag-foot`) at the dialog's bottom (1280 x 800
    with the sharing section); after a saved edit the question is "How good is the packer's layout?" with a note
    (`#flag-q`, `#flag-edited`).
  * Self-tests (scratchpad `v5/fix-ui`, Chromium): `check_palette.py` (16 card + 14 3D colours, both themes; 14 FAIL
    with v5-int's viewer), `check_unsaved.py` 12/12, `check_train_tools.py` 14/14, `check_invalid_cue.py` (light
    stripe pixels 2331 vs 367 on v5-int), `check_flag_fix.py` 12/12 (3 FAIL on v5-int), `check_stale.py` /
    `check_blocked.py` of the review (STEP downloads after a reload; Enter on a blocked link downloads nothing);
    `test_edit_api.test_1b_close_lifts_block`.

* **v5 integration (v5-int, 2026-10-19)** — v5-edit (on v5-ui) merged with v5-engine and v5-learn (no textual
  conflicts) and the packages connected where each had coded against the contract.
  * **One review card** in the Result step, *Review this run* (`#edit-card`, under the result's figures): *Edit layout*
    with Save / Discard / Close, and *Rate / flag this run* (`#flag-btn`, moved out of the result card's stats) as the
    quiet link at the end of the same row - one flag control in the page; every id of both packages kept. The flag
    dialog's meta line says "layout edited by hand"; after a saved edit `setFlagJob` gets the saved summary.
  * **Parts inside cavities** (P-NEST) in the browser: a Build-step card after the small-parts cage (`#nest` switch,
    `#nest-min` smallest opening in mm -> `nest_cavities`, `nest_min_cavity_mm`; stored with the other settings in
    `settings3`; the Run step's job summary names it on the Rules line). Result: `#nest-card` / `#nesting` - every
    nested part with its colour, its host, the way out (`wayText` of `util.js`: +Z, -X+Y, as the PDF report writes it)
    and the distance kept on the way against the requirement, then what the final check tested (pairs, none trapped,
    parts left out, the smallest opening); "No part lies in the cavity of another" or "off for this run" otherwise. It
    follows the editor's draft and the saved edit ("Edited by hand: ..."). Editor: a `.nestb` badge "in obox_1" in the
    part list and, for the selected part, `.ed-nest` lines "lies in obox_1 · comes out towards +Z" / "holds cup_1,
    cup_2 in its cavity" (knapsack_edit `nested_in` / `holds`); the other nested parts keep their badge while one part
    is red.
  * The brand carries the version as its tooltip ("knapsack 5.0 · rule book 5.0").
  * Self-tests (scratchpad `v5/integrate/flows`, Chromium 1440 x 900, one worker): `flow_v5.py` 41/41 (a NEST-BOX job
    packed through the app: 5/5, the 4 cups in the box with +Z; navy by default with an OS in light mode; the Build
    card and the job summary; the result's nesting card; one review card and one flag button; the section at 40 mm
    with caps in navy and light, the light theme remembered; editor: detangling checked, 4 nested badges, a cup pushed
    into the box wall red with the reason, the other 3 badges kept, export blocked in the page and by the server (409),
    undo, a valid move, Save -> a `layout_edit` label (source result), the saved summary's nesting from the engine's
    final check, the PDF with "Nested parts", +Z, "edited by hand" and "knapsack 5.0"; Rate / flag: 4 stars, a reason,
    a comment -> one `run_flag` label of the logged job, the button "Rated ★★★★ · flagged"; the training box: the 4
    cups nested, a valid move, Save -> a second `layout_edit` label (source training); no console errors, no
    unexpected 4xx / 5xx); `flow_edit.py` 47/47 (validate requests 44-93 ms in the browser); `flow_main5.py` 43/43;
    `flow_learn5.py` 63/63 (the Learning view, Rate / flag and sharing to a local collection server; navy by default).
  * Screenshots (navy, 1440 x 900): docs/ui_v5_1_parts, ui_v5_2_popup_face, ui_v5_3_build, ui_v5_4_run,
    ui_v5_5_build_room, ui_v5_6_result_section, ui_v5_6b_result_nesting, ui_v5_7_editor_invalid, ui_v5_8_flag,
    ui_v5_9_rules, ui_v5_10_learning, ui_v5_11_training_box. Removed (no document refers to them; v2.4 images):
    app_section.png, app_v23_result.png, app_v24_result.png, testbench_report.png, viewer_edges.png, viewer_xray.png.

* **v5 layout editor (v5-edit, 2026-10-19)** — the owner's v5 point (iv): "after packing / slicing and before
  exporting, I would like to be able to move parts within the box by x-, y-, z-arrows (also for the training box to
  optimize manually)".
  * **Result step** (`web/editor.js`, `app.js`, `index.html`): an *Edit layout* card between the result and the
    downloads. Selection: click a part in the 3D view or a row of the list (`[` / `]` previous / next, Esc deselects);
    the small-parts cage and its contents move as one part. The pad over the viewer: X / Y / Z −/+, step 1 / 5 / 10 mm
    or custom (remembered: `knapsack.edit-step`, `edit-custom`), ⟳ 90° (R, Shift+R the other way), undo / redo / reset;
    keys ← → X, ↑ ↓ Y, PageUp / PageDown Z, Shift = 5x the step, Ctrl+Z / Ctrl+Shift+Z (Ctrl+Y). The editor takes the
    keys in the capture phase only when it handles them (the arrow keys of a pinned section otherwise), never in a
    text field or under a dialog.
  * Every change sends the whole move list from the packed layout to `POST /api/job/<id>/edit/validate`
    (knapsack_edit: box clearances, gaps, a part inside another, P-NEST extraction when the engine has it); the view
    moves at once and takes the server's poses when the newest request answers. An invalid part: a red see-through
    skin (a child mesh on its geometry: it moves with the part, the section clips it, it is not picked), a red emissive
    and a red box; the selected part a green box; the hover tint is off while editing (it would clear the red). The
    side panel: status (✓ every part passes / ⚠ N invalid), the selected part (lowest corner, shift and turn, nearest
    part, reasons, notes such as a turn out of the orientation lock), the parts with their state and shift.
  * While the editor is open the result panel shows the draft (`lastResult.view`): stats, density, the fused-area
    chart (dashed: packed, solid: edited - `cross_section.before_label / after_label`), J tiers, groups, conflicts,
    advice, the hover tip, the section's fused area; the view label says "layout editor (not saved)". The downloads
    wait: "export blocked: N parts are invalid" (the server answers 409 too) or "not saved yet"; Save layout only when
    valid and changed, Discard changes, Close editor only without unsaved changes; the replay waits. A saved edit:
    "Result (edited by hand)"; a page reload resumes from `summary.manual_edits.moves`.
  * **Training box** (`web/training.js`): Learning ▸ Print feedback ▸ a build ▸ *Open as training box* (the one entry
    in that view; nothing else of it changed) - a dialog with its own viewer, the same editor, the packed → edited
    figures (J, Js, height, density, fused-area jumps), a note and *Save as learning example* (`POST /api/learn/job/<id>/
    edit` -> `knapsack_learn.label_layout_edit`, source training; without that function the server answers 501 and the
    dialog says so).
  * Test hooks: the viewer element carries `data-edit-red` (red copies) and `data-edit-sel`; the panel `data-invalid`,
    `data-moves`, `data-ms`; the pad `data-busy`.
  * Self-tests (scratchpad `v5/edit/flows/flow_edit.py`, Chromium 1440 x 900, navy and light): a packed job of the test
    parts with a cage -> Edit layout -> select in the list and by clicking the view -> 10 mm button steps and an arrow
    key into a collision (red, reasons naming the neighbour, export blocked in the page and by the server, Save
    blocked) -> section on while editing -> Ctrl+Z back (green), redo, R, reset, Shift = 5x, a custom step -> a valid
    move with the keys -> Save -> the downloaded 3MF has the moved part at the edited pose, the STEP's envelope is the
    edited layout's, the PDF says "Layout edited by hand" -> reload resumes -> light theme collision -> discard ->
    close -> Learning entry -> training box move and save: 44/44 on this branch (the save answers 501: no
    label_layout_edit here) and 44/44 on a scratch merge with v5-engine and v5-learn (the label is written; the checks
    include detangling). Validate requests in the browser 51-61 ms. Unit tests `test/test_edit.py` 16 (+1 with the
    engine's detangle_ok), API tests `test/test_edit_api.py` 4; `testbench --jobs api` 15/15 (4 editor checks);
    flow_main 43/43, flow_learn 44/44. Screenshots: scratchpad `v5/edit/shots`.
* **v5 ui (v5-ui, 2026-10-19)** — the owner's v5 points (i) "a dark navy blue background color" and (ii) "larger edges
  in the cross section ... a bright version of the cross section color of the specific part and a pale color
  equivalent for the lower body with edge lines".
  * **Navy theme, the default** (`web/style.css`): one token block per theme, `:root` = navy, `:root[data-theme="light"]`
    = v4's light look; the OS setting no longer picks the theme. Page / panels `--bg` #0a1930, 3D viewer `--viewer`
    #0e1f39, dialogs `--sheet` #11233d, ink #e8edf5, muted #9aacc8, hairlines #182840 / #263854, green accent #3fb950
    (text #4cc35e), white pill buttons with navy ink. Structure unchanged (quiet chrome, hairlines, pill buttons, serif
    headings, text tabs). The theme toggle switches navy <-> light; the choice is stored per browser under
    `knapsack.ui-theme` (a v4 choice under `theme` is not taken over, so v5 opens in navy); an inline script in
    `index.html` applies a stored light theme before the first paint, `<html data-theme="dark">` is the default.
    `data-theme="dark"` now means navy (flows and `issues.isDark` keep working); v4's grey dark theme is gone.
  * **Part colours per theme**: the engine's palette (`knapsack_core.PALETTE`, the dataviz light steps) fails the
    dark lightness band on navy (orange 0.671, yellow 0.764, magenta 0.716 > 0.67), so on navy every part is shown in
    the dark step of its slot (`--parts`, `viewer.partColor`; cards, thumbnails, popup swatch, preview, build room,
    result). Exports, the PDF and the PNG keep the light steps. The GLB vertex colours of the result / preview files
    (8-bit sRGB from trimesh, read as linear by GLTFLoader, so v4 showed them lighter than the cards) are now shown as
    the part colours of the cards and the build room; colours outside the palette (face roles in the preview, the
    neutral part of the Learning view) stay as v4 showed them.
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
    v4 contrast WARN (labelled); face roles on navy: CVD WARN 6.9 (labelled in the face list), contrast PASS; chart
    jump + limit on navy #4b93ea / #e8644e: PASS (ΔE 22.7 / 29.6), the first navy picks #6fb6ff / #f17264 failed the
    band; goals on navy page and dialogs: PASS.
  * Slicing cost (Chromium, swiftshader, shared CPU): a 1.2 M-triangle torus knot 22-46 ms per height, a 4 k-triangle
    tube 31 ms on the first call (JIT); fill areas exact (tube 2199.1 = π(40² - 30²); a plate with 9 holes 6291.2 vs
    6290.4 of the true circles).
  * Self-tests: flow_main (adapted: navy by default, light remembered after a reload, build-room section in navy with
    caps and contours, section off clears them, the caps follow the chart hover height, pinned section caps) 43/43;
    flow_learn (navy by default) 44/44; no console errors; `testbench --profile quick --jobs api` 11/11 PASS.
    Screenshots before (v4) / after at 1440x900 and 1920x1080, both themes: Parts with the popup, Build, Run, Build
    room while packing (+ section), Result (+ section pinned, close-up, chart hover), Rules, Learning.
* **v4f-docs (2026-10-18)** — the result step for the tiered objective (J = J0 + J1 + Js, `knapsack_core.objective`).
  * Objective card: the header reads "J = … = J0 + J1 + Js"; three tiles J0 fit, J1 requirements, Js soft (< cap),
    each with a hover tip (the units, the J1 split into grouped families / relaxed copies, r and the soft cap); the
    bars show the soft terms only, as their contribution to J (`terms` less the J1 units of `tiers.J1_terms`, they add
    up to Js), each labelled with its raw value in r (`terms_raw`, uncompressed, without learned multipliers); a line
    says layouts are compared by (copies not placed, J). A summary without `tiers` keeps the old bars of `terms`.
  * Result stat "objective J": the tip names the three tiers.
  * Grouped parts card: "N levels (M needed)" from `groups[].levels_needed`, in the bad colour when a family has more
    levels than needed (each extra level is a J1 unit); the note under the table says so.
* **v4 learning run (v4-learn-ui)** — the owner's "setup for data labelling and machine learning, separate from the
  packing algorithm, apart in a menu" on top of `knapsack_learn` (backend unchanged).
  * Header: a menu button ☰ at the far right (after the theme toggle) with **Rule book** (the former "Rules" button,
    same `#rules-btn`) and **Learning**. When learned weights are switched on, the menu button carries a green dot and
    the Learning entry says "weights vN on". The step flow is unchanged; `#learning` in the URL opens the view.
  * Learning view (`web/learn.js`, a large dialog like the rule book; Escape closes it), three tabs:
    * **Label orientations**: the next pair of `next_pairs` - the same part twice, A and B, in two viewers (`Viewer`
      of `viewer.js`; a drag in one turns the other the same way; Iso / Top / Front / Side / fit for both), each with
      its rule-book penalty, size in that orientation and the five largest contributions w × term (rule id links to
      the rule book), a tag when the candidate is one the quality filter rejected. Buttons and keys: A / ← "A is
      better", B / → "B is better", E "Equal", X "Both bad", S skip (this session), 1–4 views, F fit; optional
      defect tags (`DEFECTS`) of the worse one and a note. Counter: labels, decisive pairs (A / B and pairs from
      print feedback) of `MIN_PAIRS`, how many are still needed, a meter. "Label the current parts" logs the parts of
      step 1 with the build settings of step 2 (`log_parts`, no packing) and shows their pairs first.
    * **Print feedback**: the logged builds that placed copies, newest first (parts-only records are counted, not
      listed), with copies checked and rating. A build: header (box, copies, height, density, learned weights
      version), a top / front layout (one rectangle per copy, hover a row or part to find it, click a rectangle to
      jump to its row), a 1–5 star rating with `BUILD_DEFECTS` and a note, and per part every copy as in the 3MF /
      STEP names (`<part>_<copy>`, z range): – / OK / defects (+ `DEFECTS` tags) and a note, "all OK" per part,
      "Save feedback" posts the changed copies. Saved feedback is shown (✓) and can be changed.
    * **Model**: tiles (jobs, orientation labels A/B vs equal / both bad, copies with print feedback and the training
      pairs they give, rated builds), Train (the log lines; "Not enough data yet" below `MIN_PAIRS` / `MIN_BUILDS`),
      agreement with the labels of the rule book vs the learned model (cross-validated from 30 pairs), the learned
      multipliers per term as one horizontal bar series on a log axis 0.5×–2× around 1× (dashed bounds, values as
      text, hover tip), the switch "Use learned weights in packing" (`Store.set_active`; disabled until a model
      exists), model version / date, the data folder and "Export data (zip)".
  * Endpoints (`knapsack_app.py`, same Host / X-Knapsack / Origin / size rules as the rest of the API):
    `GET /api/learn/status` (Store.stats + decisive / print / other pair counts, rated builds, term lists),
    `GET /api/learn/next?n=&job=` (pairs with the part's classes, dims and the contributions of both sides),
    `GET /api/learn/view.glb?job=&part=&i=` (the stored mesh in candidate i, centred on the floor; X-Extents),
    `GET /api/learn/jobs`, `GET /api/learn/job/<id>` (parts, copies, feedback so far),
    `GET /api/learn/export.zip`, `POST /api/learn/label {pair, winner, defects, note}`,
    `POST /api/learn/log-parts {settings, uids?}`, `POST /api/learn/print {job, items: [{part, copy, ok, defects,
    note}]}`, `POST /api/learn/build {job, rating, defects, note}`, `POST /api/learn/train`,
    `POST /api/learn/activate {on}` (409 without a model). Notes are cut at 500 characters, unknown tags dropped.
    Folder: `--learn-dir DIR`, else `knapsack_learn.default_dir()` (KNAPSACK_LEARN_DIR or ~/.knapsack/learning); a
    packing job of the app gets the same folder (Settings.learn_log stays on by default). `/api/config` has `learn`.
  * Self-tests: API checks 30/30 (status, log-parts with / without parts, next, view glb incl. 404 / 400, labels
    incl. bad winner / pair, defect filter, note cap, labelled pairs not offered again, train without data, activate
    409, jobs, job, print / build incl. bad job / copy, export zip, missing X-Knapsack / foreign Host / Origin 403).
    Playwright 43/43 at 1440x900 (+1024x720), light and dark, no console errors: upload clamp ring STL + F_upper
    STEP, confirm, menu (Escape, Rule book), Learning empty state, Label the current parts, 3 labels (key A, button
    B with a defect and a note, key E), skip, views, Train -> "Not enough data", 22 more labels via the API, Train ->
    model v1 with agreement and chart, switch on / off / on (menu dot), tooltip, export download, one Quick job from
    the step flow (logged, learned weights v1 used), Print feedback (all OK, one copy with warpage + note, rating 4
    with thermal lines), layout highlight. Screenshots: docs/ui_learn_1_label.png, ui_learn_2_feedback.png,
    ui_learn_3_model.png, ui_learn_3b_model_dark.png.
  * Wishes for knapsack_learn (not changed here): `label_build` appends, and `_build_pairs` counts every rating of
    a job - a re-rated build counts twice (the UI shows and counts the newest only); `Store.stats()` parses every job
    record to count them; `stats()` could report the training pair counts (the app calls `_pairs_from_labels`).
* **v4 run (v4-ui)** — the browser app for rule book 4.0 (HP documents and HP partners only) and the owner's v3 feedback.
  * Grouping per part only: the build-level "Identical parts" control and the Z-stagger input are gone. The part popup
    has "scattered" (default, no key in the rules) / "grouped" with the HP56 p17 explanation (copies side by side in
    one neighbourhood, bottoms in one plane, same orientation up to a Z rotation, shuffled off common XY lines).
  * Issue colours (key I, legend, hover list) in the Parts step only: part popup and the part preview of the main view.
    The Colours / Issues toggle is hidden in Build, Run, Build room and Result, key I does nothing there, and an issue
    preview turns back into the plain preview when the step changes. `GET /api/job/<id>/issues` and `job_issues` are
    removed. The PDF report keeps its print-risk section.
  * Removed: rule priority segment and its conflict list, the diagonal-finish settings, the "groove" face role, the
    Z-stagger progress stage, all shop-handbook references (hints, chart limits, density band). `SETTINGS_GROUPS` and
    `/api/config` follow Settings v4 (`run_times` instead of `rule_priorities`).
  * Advanced run settings: Run time "Normal (up to ~5 min)" / "Quick", "Relax orientation only when a part does not
    fit" (`relax_orientation`), the fused-area limits `jump_1mm` / `jump_5mm` / `peak_x` (knapsack defaults, K24), and a
    compaction time field.
  * Relaxed searches: the engine's progress carries `relaxed = {step, steps, delta, copies, parts}` while
    the placement or the optimizer runs again; the build room says "relaxed orientation search 1/2 (tolerance 0.35): N
    copies did not fit – parts · placing …" and tags the stage. The result names `relaxed_orientation` parts and lists
    the stages with their J (e.g. "greedy (relaxed 0.35)").
  * Result: density against HP56 only (8–12 %, dense 8–10 %, > 20 % discouraged); fused-area chart with the
    configurable limits, the peak limit line (peak_x × reference area) and the kinds peak / onset / finish in the
    violation list; grouped parts with bottoms (levels_mm), copies per level, Z spins and "lined up" pairs; conflicts
    applied with the engine's resolution. The chart ⟷ section link is unchanged (hover cuts the 3D view, click pins
    the section, the section slider moves the chart's pin line).
  * Rules view: conflicts as HP56 / other HP and partner documents / knapsack (owner's decisions tagged), level 3 =
    other HP / partner documents, sources of rule book 4.0.
  * Self-tests: Playwright flow (upload clamp ring STL + F_upper STEP, popup issues imported / rule-book / isolate, face
    pick, grouped, confirm, parts preview issues, build, rules, run Quick with short budgets, Execute by double click,
    build room with an injected relaxed progress, result, chart hover and click, section slider, hover tip, X-ray,
    replay) at 1280x800 / 1440x900 / 1920x1080, light and dark, no console errors; run_job with a stubbed engine for
    the relaxed progress. Screenshots refreshed: docs/ui_1..9, ui_issues_1..3b, ui_issues_6 (result hover, no issue
    map); ui_issues_4 / 5 / 7 (job issue map) removed.
* **review fix run (v3-fix-app)** — findings APP-1 .. APP-12 of the v3 review.
  * Requests (APP-1): the Host must be `127.0.0.1` / `localhost:<port>` (or the `--host` address; any IPv4 address
    when bound to all interfaces), else 403 (DNS rebinding). POST / DELETE need `X-Knapsack: 1` (sent by `api()` in
    `web/util.js`, the uploader and the port takeover) or a non-simple Content-Type such as `application/json`, and
    an `Origin`, if any, of this server: a cross-site page cannot send either without a CORS preflight, which is
    never answered. Content-Length: not a number or negative 400; JSON above 32 MB or an upload above 1 GB 413
    (`upload_cap` in `/api/config`, checked by the client first); uploads go to disk in 1 MB chunks; bad JSON 400.
  * `POST /api/pack` (APP-2, APP-10): part entries `{uid, qty, rules}` (DESIGN 4.1) or the flat browser form (rule
    keys next to uid / qty; the nested object wins); an entry without rules uses the part's stored rules and keeps
    them. One job at a time, also for concurrent requests (busy is checked and claimed under the state lock);
    Execute is disabled while the request is on its way.
  * `POST /api/part/<uid>/rules` takes `qty` (APP-9): quantities survive a page reload.
  * Job log (APP-5): lines are numbered from the job start (`log0` counts the dropped ones), `since` / `log_len`
    use that numbering; a client that fell behind gets a "lines dropped" note.
  * Memory (APP-11): the newest `KEEP_JOBS` = 3 finished jobs keep placement, templates, frames, geometry and issue
    map; older ones keep summary, log and files like a restored job (410 for a new export or issue map). The
    browser disposes the issue-map meshes of earlier jobs and clears the build-room mesh cache on another job (it
    is keyed by template key: a later job showed the first job's small-parts cage).
  * Live summary (APP-3) carries the per-copy rows (`parts`) like a restored one: hover tip with HP penalty /
    nearest part ("none" without neighbours) / classes, dense density targets.
  * Colours (APP-4): a part keeps its card colour when other parts are removed; job templates carry it in
    `info['color']` and the job's colours come from the engine's `template_colors` (see Open points).
  * UI: a slow preview / issue map / result load no longer covers a newer one (APP-8: one ticket per main-view
    load, voided by a newer load or a step change); polling stops on a 404 and says the job is lost (APP-12);
    "Defaults for the other N" confirms the open part (APP-7); a job that placed nothing exports its PDF and shows
    its issue map, STEP / 3MF / PNG answer 409 with the reason (APP-6).
  * Self-tests: curl checks of Host / Origin / header / Content-Length / interrupted upload / port takeover;
    `run_job` with a stubbed engine for the rule forms; a 1000-line log polled like `poll()`; concurrent packs;
    5 jobs in-process for the eviction; card / job / viewer-file colours; Playwright: popup rest + reload, preview
    race (delayed glb, pixel compare), server restart during a job, and the full flow (upload, popup, face pick,
    confirm, build, run, double-click Execute = one job, build room, result hover, issues, PDF, replay) with no
    console errors. `testbench.api_smoke`: all pass except the body-less export POST (see Open points).
    Screenshot refreshed: `docs/ui_issues_6_result_hover_dark.png` (hover tip with HP penalty).
* **continuation run (v3k-ui-cont)** — merged v3 (issue map in the rule book).
  * done: issue map endpoints and views (part popup, main view "Issues" mode, legend, hover); popup queue count
    updates while uploads arrive; PDF button says "not available" without a failing request when knapsack_report is
    missing; `orienting` stage shown as "Placing"; legend placement and fold button, whole-part problems grouped per
    problem in the job legend; self-tests below (API smoke all passed with the v3k engine + report branches,
    Playwright flows at 1280x800 / 1440x900 / 1920x1080, light / dark, no console errors); screenshots
    docs/ui_*.png (ui_1..9 = step flow, ui_issues_* = issue map).
  * next (if there is time): see "Open points".
* **earlier runs (v3k-ui)**: endpoints 4.1 (config rulebook / settings_groups / defaults, part mesh.glb, preview glb
  with settings + X-Explain, region, frames, job geom glb, PDF export with 501 fallback); vendored three r160 GTAO
  post-processing; viewer modules (depth shading, feature edges, X-ray edges), part motion, charts, rules view, part
  popup, step flow in app.js.

## What the UI does (DESIGN 4)

| step | where | notes |
|---|---|---|
| 1 Parts | drop zone, part cards | thumbnail, qty, classes, settings summary, edit, remove |
| 2 Part popup | `web/popup.js` | 3D view as imported / rule-book orientation (penalty + X-Explain bars), settings, face roles (pick -> `POST /region` -> role), load axis, Confirm / Cancel ("Keep defaults" after an upload), queue with "Defaults for the other N" |
| 3 Build | side panel | preset / box, material, profile, distances, goal mix, floor mode, quality, small-parts cage, class thresholds (v4: no rule priority, no build-level grouping) |
| 4 Run | side panel | advanced run settings: run time (Normal / Quick), relax orientation, orientation search, search, attempts, optimizer time, workers, fused-area limits; compaction (+ time), cross-section + extra height, mesh in STEP; big Execute bottom right |
| 5 Build room | `web/motion.js` | frames polled from `/frames`, parts glide (lerp / slerp), "show part motion" switch, stage list and progress |
| 6 Result | `web/charts.js`, `web/editor.js`, `web/rater.js` | stats, relaxed-orientation note, layout editor (moves and turns by hand, checked like the final check; v5 / v6: turns about X / Y / Z, drag rings, lay a face down, ghost, live issue bar), density vs the HP56 targets, fused area per height with the jump / peak limits (hover = section), grouped parts, conflicts applied, advice, downloads incl. PDF, motion replay |
| Rules (menu ☰) | `web/rulesview.js` | hierarchy, weight bars per goal (orientation and placement terms), conflicts (HP56 / other HP and partner documents / knapsack), catalogue |
| Learning (menu ☰) | `web/learn.js`, `web/training.js`, `web/rater.js` | label orientation pairs (A / B / equal / both bad; v6: turn a side to show a better orientation, live issue bar, "Save: this orientation is better"), print feedback per copy and build (a build opens as a training box: the layout editor, saved as a learning example; v5), model: train, multipliers, "Use learned weights in packing", export |

Viewer: views 1-4, ortho O, fit F, section S (bright caps with a thick contour, pale see-through bodies below, arrow keys), edges E, X-ray X (edges stay visible), outline B,
depth shading A (GTAO, drawn once the camera rests), Issues I (Parts step only), hover tooltip, double-click focus, navy (default) and light theme.

## Issue map (owner's UX requirement)

* `GET /api/part/<uid>/issues?orient=best|imported&settings=<json>&rules=<json>` -> `{faces, mask, issues, precedence,
  R, penalty, part}`. `mask` = base64 of little-endian uint16, one per face of `mesh.glb` (bit i = `ISSUES[i]`);
  `issues` = the ISSUES rows with `share` and `faces`; `part` = problems of the whole part (explain_terms rows whose
  term has no face in the map: warpage, long & thin, dense, cross-section jumps, height, last layer ...).
  Same query as the preview glb, so the popup shows the state before Confirm. The rule-book orientation is cached
  per (part, settings, rules) and shared with the preview glb (`cached_orientation`).
* v4: the job issue map (`GET /api/job/<id>/issues`) is removed; the owner wants the colours in the Parts step only
  (the packer is meant to fix what they show).
* Colours: `ISSUES[i].color` (light theme) / `.dark` (dark theme); a face with several problems takes the first
  shown problem of `ISSUE_PRECEDENCE`; faces without (shown) problems are neutral grey. Section caps stay neutral.
* Popup: "Issues" (I) colours the part as imported and in the rule-book orientation; changes of settings or face
  roles refresh both maps (debounced). Face-role regions are drawn as outlines over the issue colours.
* Main view: "Colours | Issues" (I), Parts step only: the selected part in its rule-book orientation. X-ray, section
  and edges work in the issue view.
* Legend: colour, label, rule id, area share (job: weighted by part surface); click toggles a problem, double-click
  isolates it (again: all); checks without findings are folded away; "Whole part" lists the part-level problems.
  Hover a face: every problem of that face with `what`, `fix` and rule id.

## Self-tests (this run)

* API smoke (`/api/config`, upload STEP + STL, mesh.glb, preview glb with settings + X-Explain, v2 query, regions:
  flat face, clamp ring top with fillets, crease 60, the bracket hole (seeded from the issue map's hole faces), bad
  request, rules, preview with face role, pack, job polling + frames, geom glb per template, exports png / 3mf / step
  / pdf, jobs/latest, job issues (mask length = geom faces), part issues best / imported for 4 parts): 35/35 with a
  job and 24/24 for the part endpoints incl. the bracket-hole region (added after the job run), with the engine of
  v3k-engine-cont and the report of v3k-report-cont copied next to this branch's app (frames=True, pdf=True: 14-21
  frames per small job, PDF 8.8 s). With this branch's own v2.5 engine frames are empty and the PDF answers 501 as
  specified; the UI flow passes there too.
* Playwright (chromium, swiftshader): upload -> popup -> pick a face -> issue view -> rule-book view -> confirm ->
  second popup -> build -> rules view -> run -> execute -> build room (live frames) -> result -> chart hover section ->
  X-ray -> PDF -> replay; issue map: popup imported / rule-book / hover / toggle / isolate / live (holes critical),
  parts preview, result + hover + X-ray + section + theme switch. 1280x800 light + dark, 1440x900 light,
  1920x1080 light + dark: no console errors.

## Open points / for the integrator

* Done in v4: the progress dicts of a relaxed search carry `relaxed=dict(step, steps, delta, copies, parts)`; the app
  no longer reads the engine's log lines.

* `testbench.py` `api_smoke` `call()`: send `X-Knapsack: 1` with every request. Its JSON and binary POSTs pass by
  their Content-Type, but the body-less `POST /api/job/<id>/export/pdf` is refused with 403 without the header.
* Colours (APP-4): `knapsack_core.template_colors` should use `t.info['color']` (an RGB tuple of the palette, set by
  the app to the part-card colour) when a template has one, and give the others (the generated cage) the next
  palette colours no template of the job uses; without `info['color']` this is today's palette order. Until then
  the job stays self-consistent (build room, replay, PDF and the viewer / STEP / 3MF / PNG files all use the
  palette order of the packed templates), but a part's colour there differs from its card when an earlier card
  has quantity 0.

* The issue view is shown when a job is done (result, or the build room after the job). While the engine still
  moves parts, the build room keeps the part colours: frames carry only transforms, and an issue map per frame
  orientation would cost a server round trip per layout frame.
* Big jobs: one mask per distinct orientation of a part (about 76 kB of JSON per 28k-face variant, 0.08 s to
  compute). A job with hundreds of scattered, differently spun copies sends a few MB on the first "Issues" press.
* Lit surfaces make the issue colours look lighter than the legend swatches; identity is carried by the legend
  labels and the hover list, as required.
* Depth shading (GTAO, 16 samples) is drawn once the camera has rested 180 ms and not in X-ray; result files over
  2.5 M triangles are drawn flat-shaded without feature edges (creased normals and edges cost too much there).

## v4 design (Medium style)

The owner asked for Medium's look. Spec (summary): content first and quiet chrome; near-monochrome with one green
accent (#1a8917; #167a13 for green text, for contrast); serif headings (Charter stack, ships with macOS) over the
system sans; hairlines instead of grey cards and shadows; black pill buttons; text tabs with an underline for the
steps, the viewer toolbar and the Rules / Learning tabs; app-drawn sliders (2px track, fill, 14px thumb); a light 3D
viewer in light mode (viewer.js reads the --viewer* tokens and re-colours on a theme change). System fonts only, so
the app stays offline. Contrast of every text / background token pair passes WCAG AA in both themes; chart, goal,
face-role and part colours were checked with the dataviz palette validator (CVD separation; the remaining WARNs are
labelled everywhere). The glyph icons became thin-stroke inline SVGs.

Screenshots (1440 x 900): docs/ui_1_parts, ui_2_popup (+ _2b dark, _2c face pick), ui_3_build_goals, ui_4_run,
ui_5_build_room (+ _5b dark), ui_6_result (+ _6b dark), ui_issues_6_result_hover_dark, ui_7_rules_weights,
ui_7b_rules_conflicts, ui_8_menu, ui_learn_1_label, ui_learn_2_feedback, ui_learn_3_model (+ _3b dark).

## v5 learning package: Rate / flag this run (Result step)

* `web/feedback.js` (own module; the hook is one import and `setFlagJob(id, summary)` in `showResult` of `app.js`,
  and one quiet text button `#flag-btn` "Rate / flag this run" under the stats of the Result card; the integration
  moved it into the *Review this run* card next to *Edit layout*). The dialog
  `#flag-dlg` builds its own markup: a 1-5 star rating (`#flag-stars`, keys 1-5), the reasons of
  `knapsack_learn.FLAG_REASONS` as chips (`#flag-reasons [data-r]`), a comment (`#flag-comment`, 1000 characters),
  Save / Cancel. Save posts `POST /api/job/<id>/flag` and stores a `run_flag` label at once (no network); the button
  then reads "Rated ★★ · flagged – change" and the dialog opens with the earlier rating and reasons.
* Sharing appears only when `GET /api/share/status` says a collection server is set up: the list of what is sent
  (`knapsack_share.WHAT_IS_SENT`), the server's host name and a consent box `#flag-consent`, unticked every time; only
  with the tick does Save become "Save and send" and queue the run. The dialog follows the submission ("Sending …",
  "✓ Sent", "Not sent yet … tries again automatically", "refused").
* Styles at the end of `style.css` (tokens only, so both themes work: `--muted`, `--ink`, `--line-2`, `--surface-2`,
  `--input-line`, `--accent`); the stars and chips reuse `.lstars` and `.tagchip` of the Learning view.
* Learning view: one line of counts in the Model tab (`#md-runs`: rated / flagged runs, layout edits and their training
  pairs, build units, shared submissions); otherwise unchanged.
* Self-test: the Learning flow plus the dialog (empty Save hint, key rating, reasons, comment, stored label, no outbox
  without a server; with a local collection server: what is sent, unticked box, Save without the tick sends nothing,
  "Save and send" -> sent, the server has the run and its three labels, Escape; the Model tab's counts line), 62/62,
  light and dark, no console errors, no 4xx / 5xx answers; the main flow 37/37 (both with one worker, 2026-10-19).
