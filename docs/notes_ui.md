# packbox 3 — UI workstream notes

## Progress log (newest first)

* **review fix run (v3-fix-app)** — findings APP-1 .. APP-12 of the v3 review.
  * Requests (APP-1): the Host must be `127.0.0.1` / `localhost:<port>` (or the `--host` address; any IPv4 address
    when bound to all interfaces), else 403 (DNS rebinding). POST / DELETE need `X-Packbox: 1` (sent by `api()` in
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
    updates while uploads arrive; PDF button says "not available" without a failing request when packbox_report is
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
| 3 Build | side panel | preset / box, material, profile, distances, goal mix, rule priority (with conflicts), floor mode, quality, grouping, advanced build settings |
| 4 Run | side panel | orientation search, search, attempts, optimizer time, compaction, cross-section + extra height, workers, mesh in STEP; big Execute bottom right |
| 5 Build room | `web/motion.js` | frames polled from `/frames`, parts glide (lerp / slerp), "show part motion" switch, stage list and progress |
| 6 Result | `web/charts.js` | stats, density vs targets, fused area per height with the SH limits (hover = section), conflicts applied, advice, downloads incl. PDF, motion replay |
| Rules | `web/rulesview.js` | hierarchy, weight bars per goal (orientation and placement terms), conflicts with the active priority highlighted, catalogue |

Viewer: views 1-4, ortho O, fit F, section S (caps, arrow keys), edges E, X-ray X (edges stay visible), outline B,
depth shading A (GTAO, drawn once the camera rests), Issues I, hover tooltip, double-click focus, dark mode.

## Issue map (owner's UX requirement)

* `GET /api/part/<uid>/issues?orient=best|imported&settings=<json>&rules=<json>` -> `{faces, mask, issues, precedence,
  R, penalty, part}`. `mask` = base64 of little-endian uint16, one per face of `mesh.glb` (bit i = `ISSUES[i]`);
  `issues` = the ISSUES rows with `share` and `faces`; `part` = problems of the whole part (explain_terms rows whose
  term has no face in the map: warpage, long & thin, dense, cross-section jumps, height, last layer, diagonal ...).
  Same query as the preview glb, so the popup shows the state before Confirm. The rule-book orientation is cached
  per (part, settings, rules) and shared with the preview glb (`cached_orientation`).
* `GET /api/job/<id>/issues` -> per template key `{name, faces, area, variants: [{mask, issues, penalty, part, R}]}`
  (one variant per distinct orientation of its copies) and per copy `{name, key, v, m}`; computed on the first
  request and kept with the job; the cage has no variants (drawn neutral).
* Colours: `ISSUES[i].color` (light theme) / `.dark` (dark theme); a face with several problems takes the first
  shown problem of `ISSUE_PRECEDENCE`; faces without (shown) problems are neutral grey. Section caps stay neutral.
* Popup: "Issues" (I) colours the part as imported and in the rule-book orientation; changes of settings or face
  roles refresh both maps (debounced). Face-role regions are drawn as outlines over the issue colours.
* Main view: "Colours | Issues" (I). Result / finished build room: every placed part in its build orientation; parts
  step: the selected part in its rule-book orientation. X-ray, section and edges work in the issue view.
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

* `testbench.py` `api_smoke` `call()`: send `X-Packbox: 1` with every request. Its JSON and binary POSTs pass by
  their Content-Type, but the body-less `POST /api/job/<id>/export/pdf` is refused with 403 without the header.
* Colours (APP-4): `packbox_core.template_colors` should use `t.info['color']` (an RGB tuple of the palette, set by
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
