# knapsack 4.0 — HP MJF 5600 build packer with a rule book

*knapsack is the new name of packbox (same project; the GitHub repository is still `simiharms/packbox`, so a
`git clone` creates a folder named `packbox` - the instructions below call the folder `knapsack`).*

You drop STEP, STL or 3MF parts in, tell knapsack what each part needs, and press Execute. knapsack orients every
part by a rule book built from the official **HP Jet Fusion 5600 process recommendations** (HP56) and other HP and
HP-partner documents, packs the build with a global optimizer, shows where each part may print badly, and returns:

* a **packed assembly STEP**, a 3MF of the same layout and a GLB for the 3D view,
* a **PDF report** of the print with every part, the rule audit and an HP-based pre-print checklist,
* a CSV / JSON report and process advice (print profile, cooling, density).

Two guarantees hold for every output:

* every part lies inside the box, within the wall, floor and ceiling clearances;
* **no two parts are closer than the required gap** (exact distance check; never below 3 mm).

The rules, their sources with page numbers, the hierarchy and the documented conflicts are in
**[RULES.md](RULES.md)** (generated from the code). The weight of every rule per goal is shown on
**[docs/rule_weights.html](docs/rule_weights.html)** (open it in a browser). Decisions knapsack took for you, rendering
costs and known limits: **[NOTES.md](NOTES.md)**. Learning data and learned weights: **[LEARNING.md](LEARNING.md)**.

## New in 4.0

* **HP sources only.** The rules come from HP56 and from HP / HP-partner documents (HP tips & tricks hosted by
  Cimquest, HP's design guide, SmartStream, Forward AM for TPU); the shop-handbook rules of v3 are gone. Numbers HP
  does not give (fused-area limits, floor and top clearance) are labelled knapsack defaults you can change.
* **Orientation as shown in Parts.** From quality 0.5 up every copy keeps the rule-book best orientation of the part
  popup; the packer only turns it about Z. If copies do not fit, a relaxed search runs; in it a copy takes a relaxed
  orientation only when it fits in none of the locked ones, so the copies that fit locked keep their orientation.
  The report lists the relaxed parts; the summary also counts the copies the locked search left over.
* **Thermal quality while placing.** The placement avoids peaks of the fused area, a heavy start and jumps between
  layers, measured against the job's reference area (part volume / compact height); the build score also wants a
  small finish (HP56 p6; HP tips & tricks, excerpt). On the example job the largest fused-area peak halves and the first
  layers carry a quarter of v3's area.
* **Grouping per part only.** Grouped copies lie side by side with their bottoms in one plane (HP56 p17); a further
  level only when the plane is full, with a similar number of copies per level; later passes move a level only as a
  whole. Print-risk colours appear only in the Parts step.
* **Run time** Normal (up to ~5 min) or Quick.
* **Learning** (menu ▸ Learning, apart from the packing flow): every job is logged as learning data; you can label
  orientations and record print results; a trained model adjusts the weights of the HP orientation rules and of five
  build-score terms (height, thermal profile, homogeneity, centre, low) within 0.5-2x, only when you activate it -
  never your part requirements or grouping. The Parts step shows the orientation the packer will lock.

<details><summary>Earlier versions</summary>

**3.0** — rule book with hierarchy and conflicts, floor first only when the volume is scarce, global optimizer
(parallel tempering), part popup with face roles, print-risk colours, build room with live motion, PDF report,
rule audit and testbench.

**2.5** — holes in STL / 3MF parts detected; plates lie flat under Accuracy; faster placement (example job 390 →
301 s). **2.4** — floor first (builds 8-37 % lower), Monte Carlo orientation refinement and compaction, diagonal
finish, density label. **2.3** — grouped parts share one orientation, progress bar, fit report, small-parts cage,
on-demand STEP / 3MF / PNG, fixed 3MF writer, HP penalty explained.
</details>

---

## Start

You need Python 3.10–3.13 (3.14 also works on Apple-silicon Macs). If you don't have it, get it from
[python.org](https://www.python.org/downloads/).

| system | how to start |
|---|---|
| **macOS** | Double-click `start_knapsack_app.command`. If macOS blocks it, right-click → Open → Open, or run it once in Terminal: `sh ~/Desktop/knapsack/start_knapsack_app.command` (adjust the path to where the folder is). |
| **Windows** | Double-click `start_knapsack_app.bat`. |
| **Linux** | `./start_knapsack_app.sh` |

What happens:

* **First start:** the launcher creates a private Python environment and installs everything into it. This takes a few minutes, downloads about 350 MB and needs about 2 GB of disk space.
  * macOS / Linux: `~/.knapsack/venv`
  * Windows: `%LOCALAPPDATA%\knapsack\venv`

  The environment is kept outside the knapsack folder, so it is not synced to iCloud or OneDrive.
* **Later starts:** a few seconds. The browser opens **http://127.0.0.1:8765**.
* **To stop knapsack:** close the terminal window or press Ctrl+C.

The installation never changes your system Python. To reset it, delete the `venv` folder named above; the next start
reinstalls.

**Manual install** (instead of the launchers):

```
python3 -m venv ~/.knapsack/venv
~/.knapsack/venv/bin/python -m pip install -r requirements.txt        (Windows: %LOCALAPPDATA%\knapsack\venv\Scripts\python ...)
~/.knapsack/venv/bin/python knapsack_app.py
```

The command-line tool runs on the same environment: `~/.knapsack/venv/bin/python knapsack.py ...`.

**If knapsack is already running** (an older Terminal window still open):

* An idle knapsack 2.1 or later hands its port over to the new start.
* An older version, a running job or another program keeps port 8765. The new start then uses the next free port
  (8766, …) and opens the browser there.
* To stop an old instance, close its Terminal window. You can also run this in Terminal:
  `lsof -ti tcp:8765 | xargs kill` (Windows: close the console window).

## 1. Browser interface (recommended)

```
python knapsack_app.py
```

Or use the launcher from the table above. This opens **http://127.0.0.1:8765** in your browser. Everything runs
locally on your PC, and the interface needs no internet access. The console prints the work folder that holds the
uploads and results.

The interface walks through six steps; the bar at the top shows where you are.

| step | what you do |
|---|---|
| **1 Parts** | Drag STEP / STL / 3MF files onto the window. A multi-solid STEP or a 3MF build is split into its parts. Each part gets a card with thumbnail, quantity, the classes knapsack recognised (plate, long & thin, dense, hollow, thin walls, ...) and a summary of its settings. |
| **2 Part popup** | Opens after every upload (one after the other for several files). The 3D view shows the part as imported and in the orientation the rule book chooses, with the penalty explained term by term and the **print-risk colours** (**I**). Set the goal mix, quality, gap, orientation mode, grouped / scattered, critical, holes critical, the load axis, and pick **face roles** on the part (cosmetic, datum / sealing, embossed or debossed text). The orientation shown
here is the one the packer uses. **Confirm** closes the popup; *Defaults for the other N* confirms this part and keeps the defaults for the rest. |
| **3 Build** | Box preset, material, print profile, distances, the build's goal mix, floor mode and quality. Grouping is set per part (popup). The **Rules** view shows the hierarchy, the weights per goal and the conflicts. |
| **4 Run** | The advanced settings in one block before execution: run time (Normal / Quick), relaxed orientation only when a part does not fit, the fused-area limits, orientation search, search mode, optimizer chains and time, compaction, cross-section pass and its extra height, workers, how meshes go into the STEP. The big **Execute** button is at the bottom right. |
| **5 Build room** | The parts glide to their places while the engine packs (*show part motion* switches it off), with the stage list and the remaining time. |
| **6 Result** | Build height, parts placed, density against the HP targets, the fused area per mm of height against the limits with peaks, start and finish (hover a point to see that section), grouped families with their levels, relaxed orientations, the conflicts that were applied, process advice, downloads (STEP, 3MF, GLB, PNG, **PDF report**) and a replay of the packing. |

Viewer keys: **1-4** views, **O** orthographic, **F** fit, **S** section (with caps), **E** edges, **X** X-ray,
**B** outline, **A** depth shading, **I** print-risk colours (Parts step only); hover shows the part and its HP penalty, double-click
focuses a part. Light and dark mode follow the system or the toggle.

**Print-risk colours.** Faces that cost penalty in the shown orientation, one colour per problem; a face with
several problems shows the most specific one. Click a legend entry to hide a problem, double-click to show only
that one. Hovering a face lists all its problems with what happens and how to fix it. Problems of the whole part
(warpage, long & thin, dense, cross-section jumps, height) have no face; they are listed next to the legend.

## 2. Command line

```
python knapsack.py --box 380 284 380 --material PA12 --profile balanced --priority accuracy --quality 0.6 ^
                  bracket.step:4  cover.stl:2  plates.3mf  -o build_042  --report-pdf build_042.pdf
```

* Arguments take the form `file:qty`, with a default quantity of 1; a folder is expanded to all
  `.step/.stp/.stl/.3mf` files in it.
* A job file is the easier way for repeat jobs. Values given on the command line override the file:

```
python knapsack.py --job example_job.json -o out/build --report-pdf out/build.pdf
```

```json
{
  "box": [380, 284, 380], "gap": 5, "wall_xy": 10, "wall_z": 5, "wall_top": 10,
  "material": "PA12", "print_profile": "balanced", "floor_mode": "auto", "run_time": "normal",
  "quality": 0.6, "priority": "custom", "emphasis": {"look": 70, "accuracy": 30, "mechanical": 0},
  "items": [
    {"file": "parts/lower_leg.step", "qty": 4, "rules": {"grouping": "grouped"}},
    {"file": "parts/cover.stl", "qty": 2, "name": "cover_v3",
     "rules": {"critical": true, "faces": [{"role": "cosmetic", "point": [0, 0, 12], "normal": [0, 0, 1]}]}},
    {"file": "parts/insert.stl", "qty": 6, "rules": {"orientation": "upright", "holes_critical": true}}
  ]
}
```

**Windows drag & drop**: edit the settings at the top of `pack_dropped_files.bat` (the rule book's clearances 10 / 5 / 10 mm
by default), then drop files onto it; it uses the Python environment that `start_knapsack_app.bat` sets up, so start the
app once first.

`python knapsack.py --help` lists every option with its default. The most used:

| option | default | meaning |
|---|---|---|
| `--box X Y Z` | 380 284 380 | box size in mm; Z is the build height |
| `--gap` | 5 | minimum distance between parts, mm (at least 3; dense parts `--dense-gap` 10) |
| `--wall-xy` / `--wall-z` / `--wall-top` | 10 / 5 / 10 | distance to the side walls (HP56 p39) / floor / maximum height (knapsack defaults) |
| `--material` / `--profile` | PA12 / balanced | material and print profile: stair-stepping limits, capillarity, porosity and advice |
| `--run-time normal/quick` | normal | automatic time budgets: up to ~5 min, or v3's shorter ones |
| `--jump-limits 1MM 5MM PEAK` | 0.40 0.25 1.5 | fused-area limits (knapsack defaults; HP gives no number) |
| `--priority` / `--emphasis L A M` | balanced | goal preset or custom mix of look & feel, accuracy and mechanical (normalised to shares that add up to 100 %; each share is the factor of that goal's rule weights) |
| `--quality` | 0.5 | 0 = most parts per build … 1 = best orientation for every part |
| `--grouping scattered/grouped` | scattered | default for parts without their own grouping (set it per part in the job file or the app) |
| `--floor auto/always/off` | auto | floor first by scarcity / always / never |
| `--optimizer on/off`, `--optimizer-time`, `--optimizer-evals`, `--seed` | on, auto, 0, — | global optimizer; with `--optimizer-evals N` the same seed gives the same layout on any machine |
| `--attempts` | 4 | optimizer chains (with `--optimizer off`: part orders to try) |
| `--cross-section on/off`, `--cs-extra-height`, `--cs-time` | on, 0, auto | fused-area jump pass |
| `--compact on/off`, `--compact-time` | on, auto | compaction (ruin & recreate) |
| `--orient fast/normal/thorough` | normal | orientations tried per part |
| `--cage on/off` | on | small parts (< `--cage-volume` cm³) go into a printed cage |
| `--report-pdf PATH` | — | write the PDF report |
| `--formats` | step,3mf,png | files to write besides GLB / CSV / JSON |

Part rules in a job file (`items[].rules`): `orientation` (`auto`, `free`, `upright`, `fixed`), `grouping`
(`grouped`, `scattered`), `critical`, `holes_critical`, `priority` / `emphasis`, `quality`, `gap`, `load_axis`
(`[x, y, z]` in part coordinates) and `faces` (`[{"role", "point", "normal"}]`; roles `cosmetic`, `datum`,
`text_embossed`, `text_debossed`).

Exit codes: `0` every part fits, `2` some parts did not fit (the console and the report list them), `3` the PDF
report was requested but could not be written.

## Outputs

These are written with the prefix given by `-o`; the app has download buttons for them.

| file | content |
|---|---|
| `build.step` | packed assembly: one named, colour-coded instance per part copy, in box coordinates (0…X, 0…Y, 0…Z) |
| `build.3mf` | the same layout as meshes, ready for the print software. Each part is stored once, and every copy is a build item with its transform, so the file stays small. Written as zip64, so large builds work |
| `build_report.csv` / `.json` | per part: placed or not, rotation (xyz Euler, deg), translation, required gap, distance to the nearest part, HP penalty, part classes. The JSON summary also has min gap, used height, fill ratio, mean HP penalty, goal mix, process advice, `cross_section` (the fused-area profile before and after the cross-section pass), `jumps`, `scarcity`, `objective`, `optimizer`, `groups`, `conflicts_applied` and `templates` |
| `build_preview.png` | isometric, top and front view, plus the fused-area chart |
| `build_view.glb` | the layout for the app's 3D viewer |
| `build.pdf` (`--report-pdf`, or the PDF button in the app) | the print report: cover with the key numbers, build views, fused area per mm of height against the limits, parts table, print-risk views per part type, rule audit, hierarchy and the conflicts applied, build score and optimizer convergence, scarcity, process advice and the HP-based pre-print checklist. Example: [docs/sample_report.pdf](docs/sample_report.pdf) |

**STEP inputs**

* They stay exact B-rep in the output STEP.
* Copies of the same part are stored once and placed as instances, so files stay small.

**STL/3MF inputs**

* By default they are written as **AP242 tessellated geometry**. This is compact (about the STL size) and opens in NX and other current CAD systems.
* `--mesh-in-step brep` writes faceted solids instead. These open everywhere, but the files get very large for detailed meshes.
* The 3MF always contains every part.

## How it works

1. **Analysis** (`knapsack_rules.analyze`). Size, volume, wall thickness, holes and pins (exact from STEP faces,
   from facet strips for meshes), thin walls, enclosed cavities, ribs, and the classes the rules need: plate, flat
   panel, long & thin, cylindrical, dense, hollow, ribbed, thin walls. Terms the guides do not define (dense, big,
   thin, flat panel, scarce …) are quantified in RULES.md.
2. **Orientation.** Every candidate orientation is scored by the rule book: each term costs 0 (ideal) to about 1 and
   is weighted by the part's goal mix, the material and the print profile (`docs/rule_weights.html`). Your explicit
   requirements (face roles, load axis, critical holes) weigh 3 whatever the goal. The quality slider keeps the
   orientations within a tolerance of the best one; the packer may use any of them.
3. **Scarcity.** A quick compact pre-pack measures how much of the usable height the parts need. It sets how much
   the floor rule and the build height count (L5 binds only when the box is full) and how much extra height the
   cross-section pass may use.
4. **Greedy placement.** Parts are placed one after the other at the best free position of a voxel search (FFT
   correlation), with the placement rules of each class: sensitive parts towards the centre, away from the border,
   warpage-prone and accurate parts low, grouped copies side by side on one level (a copy that opens a level leaves
   room there for the next one), and a thermal term against peaks, a heavy start and jumps of the fused area. Every
   position is confirmed with an exact distance check (FCL).
5. **Global optimizer** (`knapsack_optimizer.py`). Parallel tempering: several chains change the order of the copies,
   their orientation genes, their placement-policy genes (centre pull, border band, corner anchor) and a strategy
   gene (floor weight, corner bias, thermal strength, room look-ahead), decode each candidate with the greedy
   placer on a coarse grid, accept by the build score J at their temperature, and exchange states between rounds.
   The best layouts are decoded again at full resolution with the exact check. If copies are left over, the
   relaxed steps (orientation tolerance 0.35, then 0.9) continue from the best solution: it is decoded again with
   the wider orientation lists, where only a copy that fits in no locked orientation takes a relaxed one, and the
   optimizer goes on from it with its own seed. The steps share the time the run-time target leaves after the later
   stages' budgets, so an over-full job runs close to the target.
6. **Compaction** (ruin & recreate, drop, shake, refill), judged by J. Then the **level merge**: a grouped family
   with more levels than it needs gets two of its levels re-placed together on one layer when there is room (flat
   parts no higher than before unless they stay in the lowest quarter of the build).
7. **Cross-section pass.** Moves parts (a grouped level only as a whole) to smooth the fused area per layer; it
   never accepts a move that raises the largest jump or peak, and stays within the current height plus the
   scarcity allowance.
8. With floor mode *always* a final **settle** pass.
9. **Final check** of every distance and limit, then the outputs and the advice.

**The build score J** (lower is better; one function for every stage):

| term | weight | measures |
|---|---|---|
| unplaced | 1000 per part | a part that did not fit |
| height | 100 × H / H_usable × (0.2 + 0.8 sc), more above the compact height + allowance | build height; cheap while the volume is free |
| quality | Σ part quality × orientation penalty | the rule book per part |
| jumps | 20 | fused-area jumps, peaks, start and finish against the reference area |
| homog | 5 | uneven part volume over the floor (Y counts 1.5×) |
| center / low / group | 2 each | centre pull, low parts, grouped families (an extra level costs 500) |

The exact formulas are in `knapsack_optimizer.OBJECTIVE_DOC`, shown on `docs/rule_weights.html`.

**Local vs. global optimum.** Packing is NP-hard: no practical program can promise the global optimum, and knapsack
does not claim to. What it does is search much wider than one greedy pass and keep the exact guarantees. The
testbench contains trap jobs built so that greedy placement fails: two critical blocks that only fit side by side
(greedy 1 of 2, knapsack: 2 of 2) and two flat plates that only fit stacked (greedy 9 of 12 parts, knapsack:
12 of 12). Time-budget runs end on the wall clock; `--optimizer-evals` makes a run reproducible.

### Performance

Measured for v4 (engine 7d2a8e3 and later) on a shared 4-core machine with other jobs running, so the times are
upper bounds:

| job | result | time |
|---|---|---|
| `example_job.json` (16 parts, 380 × 380 × 284 mm) with short budgets: optimizer 8 s, compaction / cross-section 4 s, Quick, 1 worker (`docs/sample_report.pdf`) | 16 / 16 placed only after the relaxed search (the locked orientations leave 2 copies out: the job is over-full), build height 278 mm | 150 s, the PDF report ~8 s of it |
| testbench `--profile quick --random 4 --no-files --box 300 220 220` | 2360 checks, 0 FAIL, 0 ERROR, 51 of 51 rule ids judged | 247 s |
| testbench `--profile quick --jobs parts,issue,region` (no packing) | 74 checks, all PASS | 32 s |

With the default run time Normal the automatic budgets give the optimizer twice the greedy packing time, clipped
to 60-240 s, and the compaction half of it (20-90 s); Quick gives 1x (20-180 s, v3's budget) and 0.3x (10-60 s).
Relaxed orientation searches run only while the job stays below ~300 s (Normal) or ~150 s (Quick); each gets at
least 0.4x the optimizer budget, and together they use the time up to that target less the later stages' budgets,
so a job with copies left over takes about 5 minutes (2.5 in Quick). For crowded or awkward builds give the optimizer
more time (`--optimizer-time 120`, or the Run step in the app). Analysis takes 0.2-3 s per part type (a solid
60 mm block is the slowest case, because of the wall-thickness measurement).

## Testbench

`testbench.py` packs test jobs and checks every finished layout against every rule of the rule book, 1:1,
measured independently of the engine (gaps with FCL, orientations re-scored, fused area from the meshes):

```
python testbench.py --profile quick --random 4 --api        # ~5 min: parts, issue map, regions, single and mixed jobs, traps, app
python testbench.py --profile standard --random 8           # ~1 h: every part class x goal x quality x material
python knapsack_testparts.py -o testparts_out                 # generate the parametric test parts and check the analysis
```

It writes `report.html` (rule × status matrix with sources, issues by severity), `results.csv/json` and `jobs.csv`;
the exit code is 1 when anything FAILs. FAIL = a broken hard rule or a bug, WARN = a rule not met but allowed by
the settings, AMBIG = the guides do not decide (with the conflict id), INFO = a measurement. See **TESTBENCH.md**.

## Independent check
`python verify_step.py build.step 380 284 380 5` re-reads a packed STEP made of B-rep parts. It checks:

* the solid count
* validity
* box fit
* exact distances between neighbouring parts
