# knapsack — UI workstream notes

## Progress log (newest first)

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
| 6 Result | `web/charts.js` | stats, relaxed-orientation note, density vs the HP56 targets, fused area per height with the jump / peak limits (hover = section), grouped parts, conflicts applied, advice, downloads incl. PDF, motion replay |
| Rules (menu ☰) | `web/rulesview.js` | hierarchy, weight bars per goal (orientation and placement terms), conflicts (HP56 / other HP and partner documents / knapsack), catalogue |
| Learning (menu ☰) | `web/learn.js` | label orientation pairs (A / B / equal / both bad), print feedback per copy and build, model: train, multipliers, "Use learned weights in packing", export |

Viewer: views 1-4, ortho O, fit F, section S (caps, arrow keys), edges E, X-ray X (edges stay visible), outline B,
depth shading A (GTAO, drawn once the camera rests), Issues I (Parts step only), hover tooltip, double-click focus, dark mode.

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
  and one quiet text button `#flag-btn` "Rate / flag this run" under the stats of the Result card). The dialog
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
