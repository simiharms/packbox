# Workstream AUDIT - notes for the owner / integrator

## Progress log (newest first)

* run 2 (v3k-audit-cont, 2026-10-17)
  * done: merged v3 (issue_map); packbox_testparts self-test (245 checks, 13 FAIL = rule-book / engine findings,
    below); audit smoke test on a 5-part job (fixed a method / attribute clash in the jump check); issue_map coverage
    (ISSUE_CASES: 16 cases x STEP / STL, all PASS; ISSUES rows in the audit); testbench.py v3 (profiles, parts /
    issue / region / single / holistic / trap / robust / random / api); TESTBENCH.md v3; scarcity ignores oversize
    parts; engine profiles resampled by dz_mm
  * in progress: final quick run (`--profile quick --random 4 --no-files --box 300 220 220 --api`)
  * next (if time): standard profile run on the integrated engine
* run 1 (v3k-audit): packbox_audit.py, packbox_testparts.py written (untested), stopped by the usage limit

## Findings in files the audit does not own (proposed fixes, not applied)

| where | finding | proposed fix |
|---|---|---|
| packbox_geom.py:94 `voxelize_solid` | surface samples a hair below the origin floor to index -1 and wrap to the far side of the grid: the shell gets a hole, `fill_holes` leaks and a plain box comes back as a shell. `analyze` then finds no core: a 60 x 50 x 40 block is not `dense` (core share 0, thick_max 0.75 mm) | `idx = np.maximum(np.floor((pts - o) / pitch).astype(int), 0)` (the audit's own `_solid_points` does this) |
| packbox_rules.py:736 `_thickness` | `voxelize_solid` fills enclosed cavities, so a hollow box with 4 mm walls measures as a solid block and is classed `dense` (core 0.41, thick_max 33 mm) | voxelize each body (`mesh.split`) on one grid and combine by parity (inner shells subtract) |
| packbox_rules.py:752-771 `thin_faces` | samples are deduplicated per half-spacing cell; the sliver triangles of a finely tessellated pin keep no sample and get share 0, so only ~20 % of the flanks of 1.5 mm pins are thin (thin_share 0.022 instead of ~0.11; the pins block is not `thin_walls`) | compute the share over all samples: `np.unique(key, return_index=True, return_inverse=True)` and `ts[inverse]` |
| packbox_rules.py:1252 `xsec_term` | runs `area_profile` on open meshes; the slice polygons do not close, the shoelace sum depends on the position, so O-XSEC changes with a spin about Z (INV-spin FAIL on the open-mesh robustness part) | return 0 when `not t.mesh.is_watertight` |
| packbox_core.py:162 `_mesh_from_shape` (engine) | STEP meshes are built with `process=True` but without `validate=True`; OCC's degenerate pole / apex triangles stay and a STEP sphere is not watertight | `trimesh.Trimesh(v, tris, process=True, validate=True)` |
| packbox_core.py (v2.5 cross-section optimizer, engine) | accepts moves that raise the largest jump violation (robust job: 0.667 -> 0.728) - DESIGN 3.6 forbids it | expected to be fixed by the ENGINE workstream's new optimizer |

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
