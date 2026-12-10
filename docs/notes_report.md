# REPORT workstream notes (knapsack_report.py)

*History of the report writer of knapsack 3 to 6, kept for reference. knapsack 7 changed the build report: it opens
with the overview, the issue views, the unpacking list, the fused area and the sorting checklists, and the pages
described below follow as the technical pages; the cover, the "learned" and "manual edits" notes and the face-role
sections are gone, and `write_report_pdf` takes `meta` (build ID, printer, logo, company). The consumer reports are
new (`knapsack_report_consumer.py`). The README (Reports) describes both. The sample report named below
(`docs/sample_report.pdf` of `example_job.json` with `docs/report_page*.png`) was replaced by the knapsack 7 samples;
how they are made is in the README. The part reports section still holds, without the per-part settings knapsack 7
removed.*

## Progress log
* v5.0 final (branch v5, the review fixes merged, 2026-10-19): docs/sample_report.pdf and docs/report_page1-16.png made
  again with the same command (`--run-time quick --seed 0 --workers 1`, then `pdftoppm -r 80 -png`): 15 / 16 placed
  (F_lower_leg_4 left out: the job is over-full), height 277.2 mm, 147.5 s, mean HP penalty 1.07, no copy relaxed,
  16 pages. The audit's P-NEST row now also takes the whole layout apart part by part (a set of parts locked together
  is a FAIL; "every pair comes apart keeping its gap, the layout part by part"); the example job has no nested parts,
  so still no "Nested parts" page.
* v5.0 integration (2026-10-19): docs/sample_report.pdf and docs/report_page1-16.png made again with knapsack 5.0
  (the footer and the PDF metadata say "knapsack 5.0 · rule book 5.0"):
  `python knapsack.py --job example_job.json --run-time quick --seed 0 --workers 1 -o OUT/sample_report
  --report-pdf OUT/sample_report.pdf`, then `pdftoppm -r 80 -png`: 14 / 16 placed (F_upper_3, F_upper_4 left out:
  Quick in time mode, see NOTES), height 278.4 mm, 155.9 s, 16 pages. The example job has no nested parts, so this
  report has no "Nested parts" page; it appears when summary `nesting` lists a copy (P-NEST: the copy, its host, the
  direction to take it out, the distance kept on the way; e.g. the NEST-TUBE trap or an open box with cups). A layout
  edited by hand says so on the cover, and its fused-area charts label the curves "packed" and "edited".
* v4f-docs (2026-10-18), the tiered objective of the engine (J = J0 + J1 + Js, knapsack_core.objective):
  * holistic layout: four tiles (J, J0 fit, J1 your requirements, Js soft block with r and the cap), the hierarchy in
    one paragraph (units and caps read from knapsack_core when importable), the J1 items of the layout (families
    with more levels than needed from `groups[].levels_needed`, copies outside the family's up axis, relaxed copies),
    then the soft terms as bars: each one's contribution to J (`terms` less the J1 units, they add up to Js) with
    its raw value in r (`terms_raw`). A summary without `tiers` (an engine before the tiered J) keeps the old bars
    of `terms`, labelled as terms that add up to J. The section starts on a new page unless 150 mm are left, so the
    tiles, the text and the bars stay together
  * stages: J after each stage (`objective.stages`), the relaxed search per step (tolerance, start 'previous best' /
    'greedy', copies left over before / after, kept) and the copies the locked search left over, the level merge
    (`merge`: merges, copies re-placed, joint placements tried; or "no grouped family had more levels than it needs")
  * cover: the J tile's subline gives J0 / J1 / Js; the "Relaxed orientation" row and the parts page say when the
    relaxed search ran but no copy fitted in a relaxed orientation (instead of "none needed"); the relaxed note says
    a relaxed copy costs a requirement unit (J1)
  * malformed `terms` (not a dict) and `levels_mm` (not a list) no longer fail the holistic and families sections
* v4 (v4-audit, 2026-10-17), rule book 4.0 - HP documents and HP partners only:
  * the pre-slice checklist is built on the HP guide: 18 items with their source (HP56 pages, HPSS, HPDG, FAM-TPU, or
    PB where knapsack checks something HP does not state); items the rule audit judges take its worst status
    (orientation lock, grouping, centre / low); the earlier checklist and every shop-handbook reference are
    gone from the report
  * fused area: the limits are knapsack defaults (HP gives no number, K24) read from the engine's `jumps` or the
    settings (jump_1mm, +0.10 Fast; jump_5mm; peak_x); six tiles (change in 1 mm / over 5 mm, peak layer, start,
    finish - both first / last 3 mm against 1x the reference area -, near-zero gaps); the chart shows the reference
    area, the peak limit and the start / finish bands; violations of kind peak / start / finish listed with their
    ratio. The check itself is `knapsack_audit.profile_jumps` (the rule book's definition with
    `knapsack_core.REL_FLOOR`), so report and audit agree; without it the engine's figures are shown
  * families table: base levels, copies per level, aligned pairs (no Z-stagger); grouped families PASS on one plane
    without aligned copies; relaxed parts marked
  * relaxed orientations: cover ("Relaxed orientation" row), parts table (block header) and a note under it on the
    orientation lock
  * conflicts with the v4 schema (one resolution per conflict, the engine's text when it reports one; K31 for TPU;
    the retired ids are gone); hierarchy: HP56 first, L2 highlighted; no rule-priority text anywhere
  * density measured as SmartStream does (up to the highest part), HP56 bands only; one gap for every material
  * holistic layout: the relaxed search and the settle pass in the intro, reference area in the scarcity block
  * docs/sample_report.pdf (+ docs/report_page1-N.png, 80 dpi) from a Quick pack of example_job.json (see below):
    `python knapsack.py --job example_job.json --run-time quick --seed 0 -o OUT/sample_report
    --report-pdf OUT/sample_report.pdf`, then
    `pdftoppm -r 80 -png OUT/sample_report.pdf` (one docs/report_pageN.png per page)
* v3 runs: write_report_pdf with cover, build views (numpy z-buffer rasteriser), fused-area profile, parts, groups,
  print-risk areas (issue_map colours), rule audit, hierarchy / conflicts, optimizer / scarcity, advice and checklist;
  synthetic, empty, unplaced-only, summary-only and malformed-summary jobs render without a failed section.

## Interface
`write_report_pdf(summary, placed, unplaced, templates, settings, path, audit=None, title=None) -> str` (the path).
* `placed` / `unplaced` / `templates` may be empty or None (summary-only report: e.g. a job restored from disk);
  `unplaced` takes `[(Template, copy)]` or names; `settings` a Settings, a dict or None (then `summary["settings"]`).
* `audit`: rows of `knapsack_audit.audit`; when None the report calls `knapsack_audit.audit(...)` if importable and
  says so on the page otherwise. The checklist uses the same rows.
* After a call, `write_report_pdf.last_info = {pages, seconds, views_seconds, part_views_seconds}`.
* Summary keys read, all optional (a missing or malformed key gives "-" or a note): `name, placed, requested,
  unplaced, used_height_mm, density.used, min_gap_mm, closest_pair, envelope_mm, runtime_s, timing, settings
  (incl. jump_1mm, jump_5mm, peak_x, relax_orientation, run_time), per_part, advice, cross_section{before, after,
  dz_mm, metrics_before, metrics_after, moves, enabled, reverted}, compaction, cage, templates[{key, name, color}],
  colors, objective{J, terms, terms_raw, tiers{J0, J1, Js, r, soft_cap, slope, J1_terms{quality, group}}, stages},
  optimizer{method, chains, evaluations, runtime_s, J_greedy, J_final, trace,
  trace_coarse}, scarcity{s, sc, mode, H_min_mm, H_usable_mm, floor_weight, allowance_mm, area_ref_cm2},
  jumps{limit_1mm, limit_5mm, limit_peak, area_ref_cm2, max_rel_*, peak_max, onset_max, finish_max, violations,
  ok}, groups[{template, grouping, members, orientation_same, base_mm, levels_mm, per_level, aligned,
  levels_needed}], relaxed_orientation[...], relaxed_search{locked_unplaced, steps[{delta, start, unplaced_before,
  unplaced_after, kept}]}, merge{families, moves, merges, tried, runtime_s}, conflicts_applied[{id, resolution,
  parts}]`. Without `jumps` / `groups` /
  `conflicts_applied` the report measures them itself (and says so).
* A section that fails anyway is replaced by a short ERROR note on its page (logged with the traceback); the rest of
  the report is still written.

## Part reports (knapsack 6, owner's request: "reports based on the packed parts")
`write_part_report_pdf(summary, placed, unplaced, templates, settings, path, audit=None, title=None, parts=None) -> str`
(`<stem>_parts.pdf`) and `write_measure_csv(...same, path, title=None, parts=None) -> str` (`<stem>_measure.csv`,
`measure_csv_path(pdf)` names it; UTF-8 with a byte-order mark, so that Excel opens it by double-click with '°' and '±'
intact - read it in Python with encoding 'utf-8-sig'). Same inputs and robustness rules as `write_report_pdf`; `parts` = names of the
part types to include. `write_part_report_pdf.last_info = {pages, seconds, views_seconds, parts, copies}`.
`audit_rows(...)` runs `knapsack_audit.audit` once for both reports (the CLI with both flags, the app per job:
`job["audit_rows"]`, dropped by `edit_save`).
* Cover: job, date, printer / material / profile, box, used height (layers), density, copies placed, the part types
  with the page of their section and of their measurement sheet, the coordinate frame stated once (checked against
  the code: STEP / 3MF place each copy with `[R | t]` in the box frame, no offset; the views call Y = 0 the front;
  where the slicer puts this frame on the printer is not known to knapsack and the page says so), a top view of the
  build in the part colours.
* Per part type (new page): header (source, swatch, copies, L x W x H, volume, classes); "Position in the build":
  top and front view rendered ONCE per report with `render_view(keep=True)` (per-pixel copy index, shade and
  outline masks) and recoloured per part with `recolor` (this part in its colour, the rest grey, faint outlines); the
  front view is cropped to the used height; copy numbers at the centre of each copy's visible pixels (`item_centres`;
  a hidden copy at its box centre in grey), moved off each other inside the picture with a leader line; the origin
  with X / Y (top) or X / Z (front) arrows and "FRONT (Y = 0)". Tables: copy (3MF name), centre x / y / z, X / Y / Z
  from - to, layers (layer 1 = z 0-0.08 mm); rotation (Euler xyz), part axes ("long axis along X, thin axis up"),
  nearest part / required, locked / relaxed / turned by hand (a part with its own orientation mode, not 'auto': "as
  imported" / "upright" / "free (best fit)" - the rule book's lock does not apply to it), nested in / cage. "Settings used": build and the part's effective
  values (part_quality, part_shares, part_grouping, gap_req per copy, stair_limits, load axis, roles). "Faces for
  special treatment": per distinct up direction of the copies (up to FACE_VIEWS_MAX = 12, in rows of three) a
  picture from above and below of the group's first copy with the role colours (`knapsack_rules.FACE_ROLE_COLORS` /
  `FACE_ROLE_LABELS`, shared with the app and the browser). The two cameras look from opposite sides (azimuth a and
  a + 180 deg, so every face faces one of them), a the one of the four three-quarter views (ROLE_AZIMUTHS) that shows
  the role regions most squarely (`_role_azimuth`, from their normals in the build; ties: the regions seen from above,
  then the front right): a role face standing sideways is always in a picture. The build report's print-risk views
  keep both cameras at the front right. Under each pair "from above" / "from below" and once the copies it shows
  ("copies #1-#4, #7, #8", wrapped to the pair's width); copies of that up direction with another Z spin are named
  under it ("also #3: turned about Z" - the same pictures seen from another side, since the cameras are chosen
  relative to the part). A row per role and orientation R of the
  copies (a Z spin turns the normal, so copies share a row only when their whole R agrees;
  `knapsack_audit.face_checks`: the U-FACE logic, normal in the build, angle to up, PASS / WARN and the reason in
  words, the same numbers as `face_roles` in the report rows); holes-critical axes and the load axis per R as well.
  "Warnings": audit rows of the part by
  their `copies` list (labels only for rows without one), print-risk terms >= PART_TERM_MIN not already reported by
  the audit (the penalty source is said under the table: hp_penalty recomputed on the final orientation, as the build
  report's parts table; copies whose cross-section term ran out of the report's time budget are named), relaxed
  copies not already named by an ORI-lock row (a copy the user turned out of its lock, `knapsack_audit.hand_turned`,
  is "turned by hand in the layout editor (HP penalty a, the lock allows b)", not "relaxed"), gaps within 0.5 mm of
  the requirement (below: FAIL; not for the cage's
  contents, which the cage packs at the cage gap), nesting (in a host / holds a copy), the cage, unplaced copies,
  fused-area jumps in a copy's height range. Rows with the same status, check and text are one row with the set of
  copies. Measurement sheet
  (new page): feature | build axis | designed | tol (knapsack default +-max(0.3 mm, 0.3 %), the page says to replace
  it) | one box per copy (6 per table, more copies in a further table; the axis or the designed value in the box
  when copies differ) | max deviation; 6 blank rows; inspector / date / measuring tool / signature. A further table
  of copies starts on a new page when it does not fit on the current one but fits on one, and the sign-off lines take
  at least the last MEASURE_KEEP = 2 rows with them (no page with the sign-off alone). The legends under the tables
  (position, faces, the penalty note under the warnings) stay on the page of the table's last row, never in the
  footer (`table(..., tail=)`); the "Settings used" lists reserve their real height (`_kv_h`). Copy lists read
  "#1-#4, #7, #8".
* Features (`part_features`): L / W / H of the oriented box (info dims, axes `_long/_mid/_thin_axis`) on the build
  axis of each copy; every copy's X / Y / Z extents (its bounding box as placed, from R, t and the mesh when the
  placement carries no bounds; for a copy square to the axes they are L / W / H unrounded); hole diameters from
  `info["_holes"]` (analyze keeps the radii of `_brep_cylinder_axes` / `_mesh_cylinder_axes`, merged per axis line by
  `merge_holes`, which keeps a hole only when its faces go round >= HOLE_COVER_DEG = 270 deg - an inside-corner
  fillet or a slot end is concave but no hole -, B-rep faces by their u range, mesh patches by their facet normals;
  a mesh patch's axis is refined to the direction its normals are perpendicular to and the radius measured at its
  vertices, a patch whose vertices lie on no one circle is dropped: a STEP and its STL give the same holes on the
  test parts), one row per diameter and axis direction; distances between parallel planar datum regions. Every feature names the
  source of its designed value (critic R7; `src`, under the feature on the sheet and `source: ...` in the CSV note):
  hole diameters of a STEP part from the B-rep cylinder (exact), of a mesh part fitted on the facets (approx.);
  L / W / H and the extents from the mesh (for a STEP knapsack's tessellation, ±TESS_TOL 0.05 mm; L / W / H rounded to
  0.1 mm); datum distances from the planar regions (exact for the planes of a STEP).
* `knapsack_audit` rows of per-copy checks carry `copies` (box, gaps, nesting, every orientation row of a group of
  copies, the lock, centre / low / edge, families) - the copies the row judges: the ORI-lock WARN / FAIL rows the
  copies above the lock (or whose R is not their orientation), the P-EDGE WARN the critical / dense copies in the band
  (every copy in it for PA12S); `face_checks` is the shared U-FACE judgement and compares its limits through the rule
  book's `_above` / `_below` (one angle tolerance) where the rule book has them. ORI-lock in a layout edited by hand:
  the copies the user turned out of the lock (`hand_turned`: `manual_edits.spun_out_of_lock`, or a copy the engine
  never relaxed - no entry in `relaxed_search.turns` - from an earlier edit) get their own WARN that says so, with
  their penalties; the engine's relaxed-orientation checks (strict D5) judge the other copies.
* `knapsack_core.report_rows` adds `lo_mm, hi_mm, centre_mm, size_mm, layers, gap_margin_mm, in_lock, relaxed,
  face_roles` (lists in the JSON only, `LIST_KEYS`), and `part_settings` without the face ids.

## Measured (4 shared cores, 2026-10-17, v4 engine 7d2a8e3; the sample report again on 2026-10-18)
| job | pages | time |
|---|---|---|
| example_job.json, 16 parts, Quick, v5.0 final (docs/sample_report.pdf; automatic budgets, 1 worker, seed 0: 15 / 16 placed, height 277 mm; 2026-10-19) | 16 | 148 s run, ~55 s more for STEP, 3MF and the report |
| the same at the v5.0 integration (before the review fixes: 14 / 16 placed, height 278 mm) | 16 | 156 s run, ~35 s more for STEP, 3MF and the report |
| example_job.json, 16 parts, Quick, v4 (automatic budgets, 4 workers, seed 0; strict orientation lock: 15 / 16 placed, height 276 mm; 2026-10-18) | 16 | 149 s run, report included |
| the same short pack at 7d2a8e3 (before the strict lock: 16 / 16 after the relaxed search, height 278 mm) | 16 | report ~8 s of a 150 s run |
| 6 grouped plates, 2 brackets, debossed relief, cone in 300 x 220 x 220 | 14 | 6.7 s (build views 2.1 s) |
| summary only (the same job as JSON) | 8 | 1.7 s |
| empty job | 5 | 0.8 s |
| two malformed summaries (wrong types in every v4 key) | 5-6 | 1-1.6 s, no failed section |
| part reports, 40 copies / 5 part types in 380 x 284 x 380 (2026-11-22, knapsack 6) | 19 | 6.6 s with the audit given, 7.4 s with it (audit 0.8 s); views 1.1 s |
| the same after the review rounds (extent rows, rows per orientation, the role pictures' cameras, the sheet kept together; 2026-11-22) | 23 | 7.0 s with the audit given, 8.9 s with it; views 1.1 s |

## Print-risk areas (owner's request 2026-10-17)
* One block per placed part type with problems: views from above and from below in the orientation of the first copy,
  faces coloured by `knapsack_rules.issue_map` + `issue_colors`, legend of the problems present (area share, rule id,
  `fix`), and the part-level terms (weighted contribution >= 0.1). Parts without problems are named in one line.
* When the copies of a part use different Z directions (scattered parts) the header says so; only the first copy's
  orientation is drawn. Unplaced parts get no view.

## Open points
* Fonts: the first installed of Inter / Segoe UI / Roboto / Helvetica / Arial / Liberation Sans / DejaVu Sans,
  embedded as TrueType (Type 3 for .otf). Offline, matplotlib only.
* The relative jump measure follows `knapsack_core.REL_FLOOR` (1.0 since v4; 0.25 at 7d2a8e3).
* Tests used (not shipped): the short packs above -> report -> pdftoppm PNGs, checked page by page; summary-only,
  empty and malformed summaries.
