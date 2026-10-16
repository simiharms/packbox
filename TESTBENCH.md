# packbox testbench

`testbench.py` packs parts under a matrix of settings and checks every **finished** job against the HP rules,
1:1 per rule ID (see RULES.md). It runs two kinds of jobs:

* **single**: one part per job. Isolates how a part is oriented under each goal and quality.
* **holistic**: all parts together, under the preset matrix of the profile.

## Run

```
~/.packbox/venv/bin/python testbench.py ~/Desktop/test_parts                # standard profile
~/.packbox/venv/bin/python testbench.py ~/Desktop/test_parts --profile quick
~/.packbox/venv/bin/python testbench.py --synthetic                         # built-in rule parts only
~/.packbox/venv/bin/python testbench.py ~/Desktop/test_parts --synthetic --profile full -o tb_full
```

Then open `testbench_out/report.html`.

| option | default | meaning |
|---|---|---|
| `--profile quick/standard/full` | standard | size of the setting matrix (see below) |
| `--jobs single,holistic` | both | which job types run |
| `--box X Y Z` | 380 284 380 | build box |
| `--orient fast/normal/thorough` | normal | orientation search depth |
| `--synthetic` | off | adds 15 generated rule parts, including robustness cases |
| `--no-files` | off | single-part jobs without preview images (faster) |
| `-o DIR` | testbench_out | output folder |

**Profiles:**

| profile | single-part jobs | holistic jobs | rough time for 30 parts on a laptop |
|---|---|---|---|
| quick | goals Balanced and Accuracy, quality 1 | 2: Balanced, and Accuracy + grouped | ≈ 15–30 min |
| standard | 4 goals × quality 0.5 and 1 | 9: each goal; quality 0 and 1; grouped; optimizer off; exact search | ≈ 1–3 h |
| full | 4 goals × quality 0, 0.5 and 1 | 48: goal × quality × grouping × optimizer | overnight |

## Part settings for the test: `parts.csv` in the parts folder (optional)

```
file,qty,goal,critical,holes_critical,quality,gap,cosmetic
bracket.step,4,accuracy,1,1,,,
cover.stl,2,look,,,,,0 0 1
plate_threads.step,1,accuracy,,1,1.0,,
```

* `goal`: `balanced`, `look`, `accuracy` or `mechanical`.
* `cosmetic`: face normal(s) in the part's own coordinates, several separated by `;`.
* Files without a row get quantity 1 and the build settings.

## What is checked

Statuses:

* **PASS**: the rule holds.
* **WARN**: rule not met, but allowed by the settings (low quality, other goal).
* **FAIL**: bug or hard rule broken.
* **AMBIG**: the guide does not decide clearly.
* **INFO**: measured value.
* **ERROR**: exception, i.e. where the code breaks.

| ID | Check on the finished job | FAIL when |
|---|---|---|
| LOAD | file loads; triangles, size, classes, holes; mesh watertight | exception (ERROR); WARN for open meshes |
| CRASH | packing raises an exception | always (ERROR, with traceback) |
| MESH-holes | a part present as STEP **and** STL / 3MF (same name): holes and classes found in the mesh match the exact STEP analysis (v2.5) | WARN if the hole count differs by more than max(1, 10 %) or the classes differ |
| INV-count | placed + unplaced = requested; the generated small-parts cage is not counted, its contents are | a part is lost |
| INV-box | every part inside the walls | any part outside |
| INV-gap | **every pair** ≥ max(gap_i, gap_j), exact mesh distance | any pair closer |
| INV-files | 3MF / JSON / CSV written, 3MF holds every placed part (counted as build items, since the 3MF is instanced), STEP for B-rep parts; no 3MF required when nothing was placed | missing or incomplete |
| INV-spin | the part's HP penalty is unchanged after a 37° spin about Z (v2.4: the height term used the XY bounding box, so a spin changed it) | any difference |
| ORI-optimal | penalty ≤ best candidate + quality tolerance | outside the tolerance (bug in the filter) |
| AMB | another orientation within 0.03 penalty with the up-axis > 25° apart | — (AMBIG; lists the terms pulling apart) |
| R01-borders | critical parts nearer the centre than the others; closest wall distance | WARN only |
| R02-stair | surface share at 2–20° | WARN for look-emphasis parts > 5 % |
| R03-cosmetic | marked face normal z | facing up (z > 0.2) |
| R04-last | last-area share; rotated as the flowchart says | WARN; INFO when holes keep it flat (flowchart NO branch) |
| R05-capill | top-area share | WARN for look parts > 15 % |
| R06-dense | nearest part ≥ dense gap; first-area share | a dense part closer than the dense gap |
| R07-long | ≤ 200 mm: long axis ≤ 10° from vertical; > 200 mm: ≥ 80°; low in the bucket | wrong direction at quality 1 |
| R08-warpage | plate height ≤ 1.5 × thickness (accuracy) | WARN only |
| R09-holes | hole / cylinder axes ≤ 10° from vertical | WARN for accuracy / holes-critical parts |
| R10-fused | optimizer never made the largest jump or the peak worse | worse after the optimizer |
| R11-mech | build height and density (mechanical goal) | INFO |
| R12-process | CONFLICT advice present for mechanical + accurate parts, and for mechanical + warpage-prone parts; slow-cooling advice for warpage-prone parts | missing advice |
| R13-diag | share of the big planar faces outside the diagonal-finish band (0 = all inside) | WARN for look parts at quality ≥ 0.5 with deviation > 0.3 |
| FLOOR | packing density (used height, full box) and lower-third share; then the top part is test-dropped: could it sit ≥ 2 voxels lower? | WARN if it could (a gap the packer missed); INFO when extra height for the cross-section optimizer is allowed |
| TIME | run time and stage breakdown (FFT, coarse search, verification, optimizer, outputs) | INFO |

**Synthetic parts** (`--synthetic`), one or two per rule:

| part(s) | rule |
|---|---|
| rods 150 / 260 mm | R07 |
| plate | R08 / R04 |
| strip 300 × 30 × 3 | R07 + plate |
| tube | R09 |
| dense block, dense cylinder | R06 |
| 4 tetrahedra | R10 staircase, as on p10 |
| cone | R02 / R04 |
| wedge with a cosmetic face | R03 |
| thin wall | — |
| sphere | control |

There are also three robustness parts:

* a 500 mm part that cannot fit;
* a 2 mm part, below the voxel size; with the cage on (default) it goes into the small-parts cage;
* an open (non-watertight) mesh.

The cage itself is skipped in the per-part rule checks R01–R12 (it is a packbox addition, see RULES.md §7).
The parts inside it are checked normally, with the cage gap as their required gap.

## Output

| file | content |
|---|---|
| `report.html` | rule × status matrix, all issues sorted by severity, the job table with links to preview images |
| `results.csv` / `results.json` | one row per check: job, part, rule, status, value, expected, note |
| `jobs.csv` | per job: parts, placed, height, min gap, density, mean penalty, seconds, settings |
| `jobs/<job>/` | the packed STEP / 3MF / report of every job, for opening in NX |
