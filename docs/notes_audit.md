# Workstream AUDIT - notes for the owner / integrator

## Progress log (newest first)

* run 3 (v3-fix-audit_report, review findings)
  * INV-gap: own point-in-solid test (ray parity, no rtree); a crashed check gives ERROR rows for every rule it owns
    (never 'not applicable'); a failing containment test is a WARN for that pair only (AUDIT-2)
  * C-GAP / INV-gap: 3 mm floor (K13) for every non-cage pair, per-part gaps included; settings test covers every
    part's own gap (AUDIT-1)
  * INV-summary: J = sum of terms within the engine's reporting precision (J 1e-3, terms 1e-4) (AUDIT-3)
  * U-CRIT: absolute limits when no other part is there to compare with (AUDIT-4)
  * O-THINWALL: judges the K9 variant of the active rule priority, K9 row INFO (AUDIT-5); O-LONG K2 row INFO
    'resolved by rule priority'; AMB: AMBIG only when a conflict spans the rules pulling apart, else INFO
    'rule-book tie' (AUDIT-7)
  * ORI-optimal: engine penalty compared like with like (exact O-XSEC passes, the engine's estimate is INFO,
    neither is FAIL); best candidate rescored exactly (AUDIT-6)
  * JUMPS: engine interior fields (`*_interior`, `ok_interior`) when reported; older figures include the onset
  * testbench: density_pct = used-height density (+ box_fill_pct); API 404 / 501 FAIL (--lenient skips);
    robust_oversize 700 mm; test parts: flat-panel span = longest in-plane dimension, strip_panel kind
  * rebased on v3 3ce47a0 (rule book RULES-1..9) and followed it: O-LONG judges K2 as now resolved (long axis
    horizontal in both modes; HP first a small strip on its edge, a big one flat), O-THINWALL's shop variant counts
    thin faces within 15 deg of horizontal (as issue_map colours them), test-part rods are dense above dense_wall
    (RULES-6) with the random rod diameters clear of the threshold; the span reading now agrees (RULES-7)

* run 2 (v3k-audit-cont, 2026-10-17)
  * done: merged v3 (issue_map); packbox_testparts self-test; audit smoke test (fixed a method / attribute clash in
    the jump check); issue_map coverage (ISSUE_CASES, ISSUES rows); testbench.py v3; TESTBENCH.md v3; scarcity
    ignores oversize parts; engine profiles resampled by dz_mm; traps run greedy-only (INFO) without the optimizer
  * self-tests (v2.5 engine of this branch, see "Self-test results" below)
  * done: standard-profile holistic + trap jobs on the v2.5 engine (every check path runs, no ERROR)
  * next: standard / full profile on the integrated engine (integrator); nothing left open in this workstream
* run 1 (v3k-audit): packbox_audit.py, packbox_testparts.py written (untested), stopped by the usage limit

## Findings in files the audit does not own

The four rule-book findings (voxelize_solid, _thickness, thin_faces, xsec_term) were fixed on v3 in commit a23ca4a with the proposed fixes; their KNOWN_FINDINGS entries are removed. The engine findings are handled when the engine branch is merged.

| where | finding | proposed fix |
|---|---|---|
| packbox_geom.py:94 `voxelize_solid` | surface samples a hair below the origin floor to index -1 and wrap to the far side of the grid: the shell gets a hole, `fill_holes` leaks and a plain box comes back as a shell. `analyze` then finds no core: a 60 x 50 x 40 block is not `dense` (core share 0, thick_max 0.75 mm) | `idx = np.maximum(np.floor((pts - o) / pitch).astype(int), 0)` (the audit's own `_solid_points` does this) |
| packbox_rules.py:736 `_thickness` | `voxelize_solid` fills enclosed cavities, so a hollow box with 4 mm walls measures as a solid block and is classed `dense` (core 0.41, thick_max 33 mm) | voxelize each body (`mesh.split`) on one grid and combine by parity (inner shells subtract) |
| packbox_rules.py:752-771 `thin_faces` | samples are deduplicated per half-spacing cell; the sliver triangles of a finely tessellated pin keep no sample and get share 0, so only ~20 % of the flanks of 1.5 mm pins are thin (thin_share 0.022 instead of ~0.11; the pins block is not `thin_walls`) | compute the share over all samples: `np.unique(key, return_index=True, return_inverse=True)` and `ts[inverse]` |
| packbox_rules.py:1252 `xsec_term` | runs `area_profile` on open meshes; the slice polygons do not close, the shoelace sum depends on the position, so O-XSEC changes with a spin about Z (INV-spin FAIL on the open-mesh robustness part) | return 0 when `not t.mesh.is_watertight` |
| packbox_core.py:162 `_mesh_from_shape` (engine) | STEP meshes are built with `process=True` but without `validate=True`; OCC's degenerate pole / apex triangles stay and a STEP sphere is not watertight | `trimesh.Trimesh(v, tris, process=True, validate=True)` |
| packbox_core.py (v2.5 cross-section optimizer, engine) | accepts moves that raise the largest jump violation (robust job: 0.667 -> 0.728) - DESIGN 3.6 forbids it | expected to be fixed by the ENGINE workstream's new optimizer |

Open after run 3 (owners: rule book / engine):

| where | finding | proposed fix |
|---|---|---|
| packbox_core.py:724 `Packer.part_gap` | no lower clamp: a part gap of 1 mm is honoured (INV-gap / C-GAP FAIL now) | `max(g, 3.0)` (K13: the app never goes below 3 mm) |
| packbox_core.py `orientations` | orientations kept after the fit / quality filters may carry orientation_penalties' estimated O-XSEC (ORI-optimal INFO 'estimated O-XSEC') | rescore O-XSEC exactly for the kept candidates (penalty and terms) |
| packbox_optimizer.py trace | the trace mixes the exact greedy / final J with the coarse decoder's J, so 'best J' rises (INV-summary optimizer FAIL); DESIGN 3.5: trace = best J | one scale in the trace (exact J, or label the coarse entries) |
| packbox_core.py cross-section pass | still accepts moves that raise the largest interior violation (JUMPS optimizer FAIL); its jump cost counts the zero-padded onset / end windows | judge moves on interior windows (as the engine's `*_interior` fields) |

issue_map vs. hp_penalty: consistent on every test case (16 cases x 2 formats) and on every placed part of the test
jobs. Two definitions differ by design and are checked one way only (coloured faces => term > 0): `bleed` / `first`
use whole planar groups up to the stair limit in `hp_penalty`, single faces below 2 deg in `issue_map`; `smallup`
is the height of thin regions above the part centre in `hp_penalty`, the facing direction in `issue_map`.

## Interpretations and open questions

* DESIGN 3.3 sets `s = 1` (scarce) when anything did not fit the pre-pack. A part that fits no empty box in any
  orientation (oversize) would make every build scarce; the audit's own fallback ignores such parts (it still uses
  the engine's `sc` when reported). Proposal for the engine: same exception.
* The audit compares the engine's `cross_section.before / after` profiles at `dz_mm`; the jump limits are applied
  to the audit's own 1 mm profile from the meshes (CS_DZ), which includes the stagger pass.
* Optimizer traps need `packbox_optimizer`; until it exists the trap rows are INFO "skipped". The traps are built so
  that greedy placement with the centre pull of critical parts takes the middle with the first part; if the
  integrated engine already solves them without the optimizer, they still pass (the row says so via the optimizer
  column).
* App endpoints of DESIGN 4.1 that answer 404 (mesh.glb, region, frames, geom, export/pdf on the v2 app) are INFO
  "not implemented: skipped"; `/api/config` has no `rulebook` yet (noted in the PASS row).
* Testbench run time: single jobs ~10-20 s each with the v2.5 engine on a 300 x 220 x 220 box; the standard profile
  (96 single jobs, 7 holistic) takes about an hour on one worker - run it on the integrated engine, not in CI.

## Self-test results (2026-10-17, v2.5 engine of this branch)

* `python packbox_testparts.py --random 4`: 329 checks, 15 not PASS - all from the four findings above
  (dense_block x3 voxelize_solid, hollow_box x3 + 1 random _thickness, pins_block x6 + 1 random thin_faces, sphere
  STEP not watertight). Issue map: 16 cases x STEP / STL = 64 checks PASS; face regions 5 x 2 PASS.
* `python testbench.py --profile quick --random 4 --no-files --box 300 220 220 --api` (97 s): 1254 checks,
  FAIL 6, ERROR 0, WARN 89, AMBIG 14, PASS 500, INFO 645; exit code 1.
  * FAIL ORI-optimal mushroom (single): engine - v2.5 scores candidates without O-XSEC (DESIGN 2:
    orientation_penalties); with O-XSEC the chosen orientation is 1.06 above the best (tolerance 0.83).
  * FAIL INV-gap tpu_shop: engine - gap requirement 5 mm for TPU parts (DESIGN 3.1: >= 6 mm); the measured gaps
    themselves pass.
  * FAIL FLOOR tpu_shop: engine - floor mode 'always' and a bracket 13 mm above a free spot (its bounding box fits
    at the floor).
  * FAIL INV-spin robust_open_mesh: rule book - xsec_term on an open mesh (packbox_rules.py:1252).
  * FAIL PARTS rnd1_00_hollow_box.step / rnd1_03_pins_block.3mf: rule book - _thickness / thin_faces (above).
  * AMBIG (genuine, cited conflicts): K2 small rod inclined 45 deg (x2), K4 embossed text down, K1 flat panel flat,
    K26 thin cosmetic panel, K9 thin walls inclined, K24 / goal-weight ties between orientations 30-117 deg apart
    (mushroom, cone, plates, embossed plate, open mesh, multi-body, pins block).
  * traps (run separately with the optimizer check forced): the v2.5 engine places 1 of 2 (centre) and 1 of 4
    (plates) - both instances are real traps for greedy + compaction.
  * api: config, upload, part preview, rules, pack, job PASS; mesh.glb, region, frames, geom, export/pdf answer 404
    on the v2 app (INFO); /api/config has no rulebook and the preview no X-Explain yet.
* `python testbench.py --profile standard --jobs holistic,trap --no-files --box 300 220 220` (170 s, 9 jobs):
  1325 checks, FAIL 8, ERROR 0, WARN 101, AMBIG 19 - all FAIL are engine findings against the v3 contract:
  * ORI-optimal h_rod_short (mix, floor_always, floor_off): no O-XSEC in the engine's candidate scoring (DESIGN 2);
  * INV-gap tpu_shop: TPU gap 5 < 6 mm (DESIGN 3.1);
  * JUMPS scarce: the cross-section optimizer raised the largest violation 0.446 -> 0.733 (DESIGN 3.6);
  * INV-gap / C-PARALLEL flat_parallel: 6 mechanical plates 9.95 mm apart, C-PARALLEL asks the dense gap 10 mm
    (DESIGN 3.1; engine gap requirement 5 mm);
  * WARN worth a look on the integrated engine: P-ZSTAGGER (no stagger pass in v2.5), GROUP clusters.
  * ISSUES: 36 placed-part orientations, issue_map consistent with hp_penalty on all.
