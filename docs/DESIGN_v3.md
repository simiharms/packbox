# knapsack 3 — design contract

This file was the contract between the parts of knapsack 3 (v3 history; v4 is described in `NOTES.md`, `README.md`
and `RULES.md`). Each workstream owns its files and may rely on the
interfaces below. If an interface must change, change it here first and say so in the commit message.

Sources and rule decisions live in `knapsack_rules.py` (rule catalogue `RULES`, hierarchy `LEVELS`, conflicts
`CONFLICTS`, weights `TERM_WEIGHTS`). Read its module docstring first. Page numbers refer to:

* **HP56** — HP Jet Fusion 5600 *Process recommendations for part quality* (Technical Newsletter, Ed. 3, Aug 2026),
  `/root/.claude/uploads/ecd1a126-06d3-52ab-b3d5-88a8ca0c278c/46cbacf4-Process_Recommendations_for_Part_Quality_for_PA12_PA12S_PA12_W_and_PA12_FR_enabled_by_Evonik_-_HP_Jet_Fusion_5600_Series_3D_Printing_Solution.pdf`
* (shop-handbook reference removed in v4)

(Read PDFs with the Read tool and the `pages` parameter, at most 20 pages per call.)

## 0. The owner's requirements (2026-10-17), verbatim in substance

1. Re-review all rules against HP56 (shop-handbook reference removed in v4); define which rule wins when two contradict.
2. Test data: a testbench that checks every packing rule 1:1, isolated (one part) and holistic (many parts), under
   different presets, on random STL / STEP / 3MF files; it must show where the code breaks and where rules are
   ambiguous.
3. The holistic packing must be able to leave local optima when a better (global) layout exists.
4. "Pick cosmetic face" must select a smooth connected surface bounded by clear (sharp) edges, not the whole part.
5. The build view must show cavities and fine edges of placed parts (if too expensive: note it in `NOTES.md`).
6. Grouped vs scattered is a **per-part** setting. Grouped = identical parts in the same neighbourhood, ideally on the
   same plane (shop-handbook reference removed in v4); scattered parts fill gaps.
7. The base-plate (floor-first) rule applies only when the build volume is scarce. Few parts need not sit on the
   floor. The cross-section optimizer's *sole* role is to avoid large jumps of fused area per layer; with free volume
   it may use a bit more height to protect part quality. Monte Carlo packing should be more sophisticated (take
   inspiration from netfabb / Siemens NX).
8. Advanced run settings (orientation search, search, attempts, mesh parts) in a separate block that appears shortly
   before executing.

UX: upload → popup with the part's settings → Confirm → back to the default view. Optional live part motion while
packing. Step flow: 1 drop parts, 2 part popup, 3 Execute button bottom right → build-room view with part motion.
Final PDF report of the print. Big, clearly separated controls. Keep section view and X-ray. A small visualisation of
the orientation and holistic factors and their weights.

## 1. Files and owners

| file | owner | status |
|---|---|---|
| `knapsack_rules.py`, `knapsack_geom.py` | integrator | done — do not change public names or signatures; report bugs |
| `knapsack_core.py`, `knapsack_optimizer.py` (new), `knapsack.py` | ENGINE | |
| `knapsack_app.py`, `web/**` | UI | |
| `knapsack_report.py` (new) | REPORT | |
| `knapsack_audit.py` (new), `knapsack_testparts.py` (new), `testbench.py`, `TESTBENCH.md` | AUDIT | |
| `README.md`, `RULES.md`, `NOTES.md` | integrator (workstreams may append notes to `NOTES.md` under their own heading) | |

Python 3.13 venv with the packages of `requirements.txt` (cadquery, trimesh, python-fcl, scipy, numpy, matplotlib,
lxml, networkx). No new runtime dependencies. The browser app must work offline (vendored libs only).

## 2. Data model (existing, extended)

* `Template` (core): `name, source, mesh (trimesh), shape (cadquery or None), qty, rules (dict), info (dict), uid`,
  runtime caches `pts, bvh, orients, penalty, kernels, profiles, planar_groups`. `info` comes from
  `knapsack_rules.analyze`; keys without a leading `_` are JSON-safe and shown in the UI.
  New `info` keys: `flat_panel, big, dense (by wall thickness), core_share, thick_max_mm, hollow, cavities, ribbed,
  thin_share, warp_prone, watertight`.
* `rules` per part (all optional): `orientation` (auto|free|upright|fixed), `critical` (bool), `priority` /
  `emphasis` (own goal mix), `quality`, `gap`, `holes_critical`, **`grouping`** (build|grouped|scattered),
  **`faces`**: `[{role, point:[x,y,z], normal:[x,y,z], crease_deg, drift_deg, face_ids:[int]}]` in part coordinates
  (`role` in `knapsack_rules.FACE_ROLES`), **`load_axis`**: `[x,y,z]` in part coordinates, legacy `cosmetic`
  (list of normals).
* `Placement` (core): `template, copy, R, t, gap, obj, orient_index, lo, hi, gap_req, abc, r` — keep.
* `Settings` (core) — fields and meaning are in the dataclass. New in v3: `wall_top`, `material`, `print_profile`,
  `rule_priority`, `big_part_mm`, `thin_wall_mm`, `zstagger_mm`, `floor_mode` (auto|always|off), `optimizer_time`.
  Defaults: walls 10 / floor 5 / ceiling 10 mm (shop-handbook reference removed in v4; v4 sources them in C-BOX) and HP56 (gap 5 mm,
  dense gap 10 mm).

Rule-book functions to use (do not re-implement): `analyze, reclassify, part_weights, part_quality, part_grouping,
candidate_orientations, allowed_orientation, orientation_penalties, hp_penalty, xsec_term, best_orientation,
explain_terms, segment_region, seed_face, region_info, face_role_regions, process_advice(templates, placed,
settings, density=None), rulebook_json(), stair_limits`.

**Penalties of candidate lists must come from `orientation_penalties(t, Rs, prio)`** (two-stage: the slow
cross-section term O-XSEC is computed for the best 24 only). `hp_penalty(t, R, prio)` without `with_xsec` is the fast
variant for inner loops (e.g. the Monte Carlo orientation refinement); orientations added by such a loop must be
re-scored with `hp_penalty(..., with_xsec=True)` before they join the candidate list.

## 3. ENGINE

### 3.1 Settings plumbing
* Floor clearance `wall_z`, ceiling clearance `wall_top` (separate limits in `lim_lo/lim_hi`, the wall voxels and
  `FreeSpace` interior).
* `material == "TPU"`: (shop-handbook reference removed in v4).
* C-PARALLEL: flat & thin parts (`info.plate`) with qty >= 4 and mechanical share >= 0.5 get the dense gap.
* `reclassify(t, settings)` once per job (already in `pack`).

### 3.2 Per-part grouping (rule U-GROUP, P-ZSTAGGER, P-NOARRAY)
Replace every build-level `grouping == "grouped"` test with `part_grouping(t, settings)`.
A grouped family:
* same orientation for all copies up to a rotation about Z (HP56 p11 repeatability, p9 varied Z rotation spreads
  the printhead load — conflict K19); long warpage-prone parts keep their long axis along Y; another orientation only
  if none of these fits — log it;
* copies in one neighbourhood (attraction to the family centroid);
* one base level: a plane (bottoms within 1 mm), or - knapsack 6.2, USER 2026-12-07, setting `group_stagger`
  (default 10 mm; 0 = one plane) - a band: a level holds every copy whose bottom lies up to the band (at most the
  copy's own height) above the level's lowest, the copies' starts staggered so the fused area ramps; the summary's
  `levels_mm` are then the levels' lowest bottoms (`zstagger_mm` of v3 is ignored);
* XY positions not aligned on the same X or Y lines (HP56 p17): small cost when a copy's centre x or y is within
  3 mm of another copy's; copies stacked above each other are offset in XY (HP56 p17).
Scattered copies have none of these terms and fill gaps.
Summary key `groups`: `[{template, grouping, members, orientation_same, base_mm, stagger_mm, min_neighbour_dz_mm}]`.

### 3.3 Scarcity and the floor rule (P-FLOOR, user decision 7)
1. Quick compact pre-pack (pitch x2, 1 attempt, `floor_mode` "always", orient_level "fast", no optimizers) →
   `H_min` (height needed when packed compactly) and unplaced count.
2. `s = H_min / H_usable` (`H_usable = box_z - wall_z - wall_top`); `s = 1` if anything did not fit.
3. `sc = clip((s - 0.4) / 0.4, 0, 1)` (0 = relaxed, 1 = scarce).
   * `floor_mode = auto`: floor weight = `floor_weight * max(sc, 0.05)`; `always`: full; `off`: 0.
   * Height allowance (used by the cross-section optimizer, the stagger pass and the objective):
     `allow = 0` if `sc == 1` or `floor_mode == always`, else `min(H_usable - H_min, max(10, 0.25 * H_min)) * (1 - sc)`,
     plus `cs_extra_height` if the user set it.
   * `floor_mode = always` is floor first whatever the scarcity: J counts the height as scarce, there is no
     allowance, and a final **settle pass** lowers every part that is not a grouped copy straight down as far as the
     exact check allows (the objective has no gravity term, so the optimizer may otherwise leave a small part floating
     where it smooths the fused-area profile). Summary key `settle`: `{moves, lowered_mm}`.
4. Parts that the rules want low (P-LOW: warpage-prone, critical, accuracy share >= 0.5) keep a gravity term
   independent of `sc`. Everything else only gets a tiny tie-break towards low.
Summary key `scarcity`: `{s, sc, mode, H_min_mm, H_usable_mm, floor_weight, allowance_mm}`.

### 3.4 Holistic objective J (one function, used everywhere a layout is judged)
`objective(placed, unplaced, ctx) -> (J, terms)` with terms (all >= 0):
* `unplaced`: 1000 per unplaced part (volume-weighted share x 1000 is fine too);
* `height`: `100 * H / H_usable * (0.2 + 0.8 * sc)`;
* `quality`: `sum(q_part * hp_penalty(part))` (q = part quality);
* `jumps`: fused-area profile per 1 mm (`CS_DZ`): `sum(max(0, rel1 - L1)^2) + sum(max(0, rel5 - 0.25)^2)` +
  1 per near-zero gap (> 5 mm of < 2 % of the mean area between parts), where
  `rel_k(z) = |A(z+k) - A(z)| / max(A(z), A(z+k), 0.25 * mean(A))`, `L1 = 0.40` (0.50 for print_profile "fast")
  (shop-handbook reference removed in v4; v4: knapsack defaults, K24); weight 20;
* `homog`: XY inhomogeneity: fused volume per cell of a 4 x 3 XY grid, coefficient of variation, Y weighted 1.5
  (HP56 p5); weight 5;
* `center`: centre-pull costs of the classes in P-CENTER; `low`: heights of the P-LOW parts; `group`: dispersion of
  grouped families + stagger violations.
Summary key `objective`: `{J, terms}`.

### 3.5 Global optimizer (`knapsack_optimizer.py`) — requirement 3 and 7
netfabb's Monte Carlo packer and NX's nesting optimisers search the space of part orders and orientations with a
fast placement decoder. Do the same:
* **Encoding**: a permutation of all copies + one orientation gene per copy (index into that template's allowed
  orientations, restricted to the quality tolerance; grouped families share one gene) + one **placement-policy gene
  per copy** (`PLACE_POLICIES`: centre-pull / border-band multiplier 1, 0.4 or 0, or an anchor corner of the free
  floor; J still charges the full centre and band cost) + a strategy gene (floor-weight multiplier, corner bias).
  Without the policy gene identical copies were degenerate and the search could not leave a centred first copy
  (review ENGINE-2: two critical blocks, 1 of 2 placed).
* **Decoder**: the existing greedy placer (`Packer.run`) with forced orientations, at a coarse pitch (2x) — one FFT
  pair per copy instead of dozens. Cache decoder states by prefix so a move at position k re-decodes only from k.
* **Search**: parallel tempering — C chains (C = workers, default all cores) at geometric temperatures, Metropolis
  acceptance on J, moves: swap two copies, move a copy earlier/later (block insertion), change an orientation gene,
  swap genes, change the strategy gene; chains exchange states between rounds (replica exchange). Anytime: keep the
  best K distinct solutions.
* **Finish**: decode the best K solutions at full resolution (exact gap checks), pick the best J; then large
  neighbourhood search (the existing ruin-and-recreate compactor, judged by J), then the cross-section optimizer,
  then the stagger pass.
* Budget `optimizer_time` (0 = auto: `clip(greedy_time, 20, 180)` s), cancellable. A time budget ends on the wall
  clock, so it is not reproducible; `optimizer_evals` > 0 stops after that many evaluations (whole rounds) and makes
  the same seed give the same layout on any machine and load (summary `seed`, `stopped_by`, `evaluations_budget`).
  `trace` holds full-resolution best J only (monotone); `trace_coarse` the coarse decoder's best J per round.
* Record `trace = [[t_s, best_J, best_height_mm, placed]]` for the report and the UI.
Summary key `optimizer`: `{method, chains, evaluations, runtime_s, J_greedy, J_final, trace}`.
Guarantees unchanged: every final placement passes the exact (FCL) gap and wall check.

### 3.6 Cross-section optimizer (P-JUMPS) — requirement 7
Its only objective is the jump cost of 3.4 (+ 0.1 x root-sum-square of the relative jumps as a tie-breaker). No peak
term; the height: the limit `max(H0, wall_z + H_min + allowance)` (the allowance over the compact height, knapsack
6.2) and a price for a move that raises the build top (`CS_RAISE_GAIN` x the cost x the share of the height it adds,
USER 2026-12-07). Never accept a move that raises the largest violation:
the guard binds on the interior windows and on the taper windows (build onset / end, which reach into the zero
padding) separately; padded runs are reported with kind `taper`, `ok` and `max_rel_*_interior` describe the interior.
Summary key `jumps`: `{limit_1mm, limit_5mm, max_rel_1mm, max_rel_5mm, violations: [{z_mm, kind, value, limit}],
ok}` (before and after: `cross_section.metrics_before/after` stay as they are).

### 3.7 Placement terms per class (P-CENTER, P-LOW, P-HOMOG)
Centre pull (`prio["center"]`) for critical (x3), warpage-prone, dense (not for material PA12FR, K11),
thin-walled parts (`thin_share >= 0.05`) and, with print_profile "balanced", parts taller than 100 mm in Z in their
orientation (HP56 p14-15); the border band cost (to ~15 mm, K15) for every part; extra gravity (`prio["low"]`) for
P-LOW parts (flat & thin parts aim for the lowest quarter of the build height, HP56 p17); an XY crowding cost
(P-HOMOG) while placing. Conflicts K1-K30 in `knapsack_rules.CONFLICTS` record how competing rules are resolved; the
summary key `conflicts_applied` lists the ones that affected this job (`[{id, mode, parts}]`).

### 3.8 Frames (live part motion) — UX 2
`pack(..., frames=callable)`; the engine calls `frames(dict)` from the main process only:
`{seq, t, stage, kind, items, best}` with
* `stage`: "placing" | "optimizing" | "compaction" | "cross-section" | "stagger" | "final";
* `kind`: "place" (items = newly placed copies) | "layout" (items = the whole current layout) | "remove";
* `items`: `[{name, key, m}]` — `key` = template key (`t.uid or t.name`), `m` = 4x4 transform, row-major, 16 floats;
* `best`: `{J, height_mm, placed}`.
Rate-limit "layout" frames to ~4 per second. Parallel worker processes do not emit frames; the main process emits
the best layout when it receives results. The summary gets `templates: [{key, name, color}]` so the UI can fetch
each template's mesh (the cage is a template too).

### 3.9 CLI (`knapsack.py`)
New flags: `--material`, `--profile`, `--rule-priority hp|shop`, `--floor auto|always|off` (accept on → always),
`--wall-top`, `--zstagger`, `--optimizer-time`, `--big-part`, `--thin-wall`, `--report-pdf` (writes the PDF via
`knapsack_report`); job files accept the new part rules.

### 3.10 Performance
`example_job.json` default settings: not slower than v2.5 (~300 s on 4 cores) and with an equal or lower J;
`test/job_rules.json` < 90 s.

## 4. UI (`knapsack_app.py`, `web/`)

### 4.1 Endpoints (existing ones keep working)
Request rules (review APP-1): the Host must be `127.0.0.1` / `localhost:<port>` (or the `--host` address), else 403;
POST / DELETE need the header `X-Knapsack: 1` or a non-simple Content-Type such as `application/json` (a cross-site
page cannot send either without a CORS preflight, which is never answered), and an `Origin`, if any, of this server;
bodies: JSON <= 32 MB, uploads <= 1 GB (`upload_cap` in `/api/config`), else 413; a negative Content-Length 400.
* `GET /api/config` adds `rulebook` (= `knapsack_rules.rulebook_json()`), `settings_groups` (which settings belong to
  which step/block) and `defaults`.
* `GET /api/part/<uid>/mesh.glb` — the part in its own (imported) coordinates, for the popup, face picking and motion.
* `GET /api/part/<uid>/glb?...` (best-orientation preview) also accepts `settings` (JSON of build settings) and
  returns `X-Explain` (JSON of `explain_terms`).
* `POST /api/part/<uid>/region` `{point, normal, crease_deg?, drift_deg?}` → `{face_ids, info}` via
  `seed_face` + `segment_region` + `region_info` (part coordinates = `mesh.glb` coordinates).
* `POST /api/part/<uid>/rules` (exists).
* `POST /api/pack` `{settings, parts:[{uid, qty, rules}], name, mesh_in_step}` (exists).
* `GET /api/job/<id>/frames?since=N` → `{frames, next, status}`; `job["frames"]` is filled by the `frames` callback.
* `GET /api/job/<id>/geom/<key>.glb` — mesh of a template used in the job (incl. the cage).
* `POST /api/job/<id>/export/pdf` → `knapsack_report.write_report_pdf(...)`; step / 3mf / png as before.
* `POST /api/job/<id>/export/parts` (knapsack 6; `export/measure` is the same call) →
  `knapsack_report.write_part_report_pdf(...)` and `write_measure_csv(...)` together: `<stem>_parts.pdf` and
  `<stem>_measure.csv`, registered as the file kinds `parts` and `measure` (`GET /api/job/<id>/file/parts`,
  `/file/measure`). Same rules as `export/pdf`: 409 while an edit draft is invalid, 410 for a job restored from disk
  that has not got the files yet (no placements in memory), 501 when the report module cannot be loaded. Both PDFs share the job's audit rows (run
  once per job); `edit_save` drops both files and the rows, `load_jobs` restores the files. `GET /api/config` says
  `parts_report: true` and gives `face_role_labels` next to `face_role_colors`.

### 4.2 Flow and look
1. **Parts**: a large drop zone; part cards (thumbnail, name, qty, classes, settings summary, edit, remove).
2. **Part popup** after each upload (and on "edit"): 3D view of the part (own coordinates and "rule-book
   orientation" preview with its penalty and explanation), settings (qty, goal, quality, gap, orientation mode,
   grouping, critical, holes critical, load axis, face roles: pick a face → the grown region is highlighted, choose
   its role, remove), **Confirm** / Cancel. Several uploads → one popup after the other.
3. **Build**: printer preset / box, material, print profile, distances, goal mix, rule priority (HP first / shop
   first, with the conflict list), floor rule (auto / always / off), quality slider, default grouping.
4. **Run**: the advanced block (orientation search depth, search fast/exact, optimizer time, compaction,
   cross-section optimizer and its extra height, workers, mesh-in-STEP) and a big **Execute** button bottom right.
5. **Build room**: the box, parts appearing and moving (frames, interpolated), stage and progress; a "show part
   motion" switch.
6. **Result**: stats, packing density vs. targets, fused area per height with the jump limits, conflicts applied,
   advice, downloads (STEP, 3MF, PNG, **PDF report**), replay of the motion.
* Keep: views 1-4, ortho, fit, section (S) with caps, edges (E), X-ray (X), outline (B), hover tooltip, double-click
  focus, dark mode.
* Rendering (requirement 5): ambient occlusion (three r160 `GTAOPass` or `SAOPass` + `OutputPass`, vendored from
  `/tmp/claude-0/-home-user-knapsack/ecd1a126-06d3-52ab-b3d5-88a8ca0c278c/scratchpad/three/package/examples/jsm/`,
  same version as `web/vendor/three.module.min.js`), switchable ("depth shading", key A); crisp feature edges per
  part; edges visible in X-ray. Disable AO while the camera moves if needed for speed.
* A "Rules" view: the hierarchy, the weights per goal (bars) for orientation and placement terms, the conflicts with
  the active priority highlighted — from `rulebook`.

## 5. REPORT (`knapsack_report.py`)
`write_report_pdf(summary, placed, unplaced, templates, settings, path, audit=None, title=None) -> str`, matplotlib
only (Agg, `PdfPages`), robust to missing summary keys. A4 pages:
1. Cover: job name, date, printer / box, material, profile, rule priority, goal mix, key numbers (parts placed of
   requested, height, density vs. target, min gap, objective J), unplaced parts.
2. Build views (iso / top / front, parts coloured as in the app) and the fused-area profile with the jump limits and
   the violations marked.
3+. Parts table: name, copies placed/requested, classes, orientation (Euler xyz), Z range, HP penalty and the top
   terms with rule ids, per-part settings (grouping, faces, load axis, critical).
* Rule audit (from `audit` or `knapsack_audit.audit(...)` when importable): status per rule id with sources.
* Hierarchy and conflicts applied (`knapsack_rules.LEVELS`, `CONFLICTS`, active `rule_priority`).
* Optimizer convergence (trace) and scarcity.
* Process advice and a pre-slice checklist (shop-handbook reference removed in v4), auto-filled where knapsack knows the answer.

Part reports (knapsack 6): `write_part_report_pdf(summary, placed, unplaced, templates, settings, path, audit=None,
title=None, parts=None) -> str` (file kind `parts`) and `write_measure_csv(...) -> str` (file kind `measure`, one row
per copy and feature: job, part, copy, feature, build_axis, designed_mm, tol_mm, measured_mm, deviation_mm, note):
* Cover: the part types with the pages of their sections, the coordinate frame (origin = box corner, Y = 0 the side
  knapsack's views call the front; positions hold if the 3MF / STEP is placed unmoved).
* Per part type: the copies in the top and front view of the build, a table of each copy's centre, ranges, layers,
  rotation, nearest gap, lock and cage; the settings used; the faces for special treatment judged per copy
  (`knapsack_audit.face_checks`, the U-FACE logic); the warnings per copy (audit rows by their `copies` list); a
  measurement sheet with the source of every designed value (B-rep exact, the STEP's tessellation, or the mesh).

## 6. AUDIT / TESTBENCH
* `knapsack_audit.audit(summary, placed, unplaced, templates, settings) -> list[dict(rule, part, status, value,
  expected, note, source)]`, statuses PASS / WARN / FAIL / AMBIG / INFO / ERROR. One or more rows for **every** id in
  `knapsack_rules.RULES` (or an INFO "not applicable" row), plus invariants INV-count, INV-box (incl. ceiling),
  INV-gap (exact, every pair >= max gap), INV-spin (spin-invariant terms only: exclude `longy`, `tiger`),
  ORI-optimal, AMB, JUMPS (jump limits), GROUP (orientation same, neighbourhood), FLOOR (scarcity behaviour:
  relaxed builds may be taller, scarce builds must not leave droppable parts).
* `knapsack_testparts.py`: parametric generators (cadquery for STEP, trimesh export for STL / 3MF) for every rule
  class: plate, flat panel, ribbed panel, rod (short / long), tube, bracket with holes, dense block, hollow box with
  an enclosed cavity, thin-wall box, block with pins (small features), cone, sphere, mushroom (bulk on a stem),
  plate with embossed / debossed relief, plus `random_parts(n, seed)` mixing kinds and sizes in all three formats;
  each part comes with its expected classes.
* `testbench.py`: profiles quick / standard / full; single-part jobs per class x goal x quality x rule_priority;
  holistic jobs (grouping per part, floor modes, materials, rule priorities); optimizer trap tests (instances with a
  known better layout that greedy misses: the optimizer must find it); face-region tests; robustness (open mesh,
  inverted normals, multi-body, tiny, oversize, inch-scale); `--random N`; optional `--api` smoke test of the app
  endpoints (in-process server on a free port). Outputs report.html, results.csv / .json, jobs.csv; exit code 1 on
  FAIL / ERROR.
