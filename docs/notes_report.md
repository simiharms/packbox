# REPORT workstream notes (knapsack_report.py)

## Progress log
* v4 (v4-audit, 2026-10-17), rule book 4.0 - HP documents and HP partners only:
  * the pre-slice checklist is built on the HP guide: 18 items with their source (HP56 pages, HPSS, HPDG, FAM-TPU, or
    PB where knapsack checks something HP does not state); items the rule audit judges take its worst status
    (orientation lock, grouping, centre / low); the earlier checklist and every reference to the shop handbook are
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
  * docs/sample_report.pdf (+ docs/report_page1-N.png, 80 dpi) from a short pack of example_job.json (see below)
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
  colors, objective{J, terms}, optimizer{method, chains, evaluations, runtime_s, J_greedy, J_final, trace,
  trace_coarse}, scarcity{s, sc, mode, H_min_mm, H_usable_mm, floor_weight, allowance_mm, area_ref_cm2},
  jumps{limit_1mm, limit_5mm, limit_peak, area_ref_cm2, max_rel_*, peak_max, onset_max, finish_max, violations,
  ok}, groups[{template, grouping, members, orientation_same, base_mm, levels_mm, per_level, aligned}],
  relaxed_orientation[...], conflicts_applied[{id, resolution, parts}]`. Without `jumps` / `groups` /
  `conflicts_applied` the report measures them itself (and says so).
* A section that fails anyway is replaced by a short ERROR note on its page (logged with the traceback); the rest of
  the report is still written.

## Measured (4 shared cores, 2026-10-17, v4 engine 7d2a8e3)
| job | pages | time |
|---|---|---|
| example_job.json, 16 parts, short pack (docs/sample_report.pdf; optimizer 8 s, compaction / cross-section 4 s, quick budgets, 1 worker; 16 / 16 placed after the relaxed search, height 278 mm) | 16 | report ~8 s of a 150 s run |
| 6 grouped plates, 2 brackets, debossed relief, cone in 300 x 220 x 220 | 14 | 6.7 s (build views 2.1 s) |
| summary only (the same job as JSON) | 8 | 1.7 s |
| empty job | 5 | 0.8 s |
| two malformed summaries (wrong types in every v4 key) | 5-6 | 1-1.6 s, no failed section |

## Print-risk areas (owner's request 2026-10-17)
* One block per placed part type with problems: views from above and from below in the orientation of the first copy,
  faces coloured by `knapsack_rules.issue_map` + `issue_colors`, legend of the problems present (area share, rule id,
  `fix`), and the part-level terms (weighted contribution >= 0.1). Parts without problems are named in one line.
* When the copies of a part use different Z directions (scattered parts) the header says so; only the first copy's
  orientation is drawn. Unplaced parts get no view.

## Open points
* Fonts: the first installed of Inter / Segoe UI / Roboto / Helvetica / Arial / Liberation Sans / DejaVu Sans,
  embedded as TrueType (Type 3 for .otf). Offline, matplotlib only.
* The relative jump measure follows `knapsack_core.REL_FLOOR` (0.25 at 7d2a8e3; 1.0 once the engine defines it): the
  1 mm / 5 mm figures of the sample drop with the integration.
* Tests used (not shipped): the short packs above -> report -> pdftoppm PNGs, checked page by page; summary-only,
  empty and malformed summaries.
