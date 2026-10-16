# packbox 2.5 — MJF build packer with HP orientation rules

You drop STEP, STL or 3MF parts in, set the quantities, the box and the distances, and choose how much part
quality matters against the number of parts per build. packbox returns a **packed assembly STEP** together with:

* a 3MF of the same layout,
* a report,
* process advice taken from the HP guide.

Two guarantees hold for the output:

* every part lies inside the box, within the wall clearances you set;
* **no two parts are closer than the required gap**.

The orientation rules come from the guide *HP MJF General part quality tips and tricks*. They are listed with
page numbers in **[RULES.md](RULES.md)**.

**New in 2.5** (review of 2.4 against the HP guide, and speed)

* **Holes in STL / 3MF parts are detected.** Before, mesh parts always had 0 holes, so the HP hole rule (holes in the XY plane, p5, p13) did nothing for them. The same bracket had 2 holes as STEP and 0 as STL. Mesh and STEP now agree on the test parts (RULES.md §3).
* **Plates lie flat under Accuracy.** A loophole in the last-area rule let a 1° tilt look better than flat; a 3 mm plate stood 6.5 mm high instead of 3 mm (RULES.md §3).
* **Faster placement, same results:** the FFT search only spans the occupied height of the build, the gap dilations are cached, and each part is prepared once instead of once per attempt. Measured on a 4-core machine: example job 390 → 301 s, `test/job_rules.json` 82 → 46 s (placement alone 287 → 211 s and 61 → 28 s). The gain is largest while the build is low; jobs with very tall parts gain less.
* The minimum-gap report is exact for gap settings above 25 mm; the progress display keeps polling after a failed request; the testbench compares STEP and mesh analysis of the same part (MESH-holes).

**New in 2.4**

* **Floor first:** the floor and the lower part of the box fill up before the build grows. The build height drives powder, print and cooling time. Measured on test jobs: builds 8–37 % lower; in boxes that are not full, 89–100 % of the part volume sits in the lower third (2.3: 62–95 %). The gain is largest when the box is not full and no single tall part sets the height (table under *How it works*).
* **Monte Carlo orientation refinement** and **Monte Carlo compaction** after packing (ruin & recreate, drop, shake, refill).
* **Diagonal finish:** big flat faces at 30–60° to the base plate (look & feel; switchable, band adjustable).
* Plates are placed early (low in the bucket, HP p12).
* **Packing density label** on the 3D view and in the preview PNG: density of the used height, of the full box, and the share of part volume in the lower third.

**New in 2.3**

* Grouped parts share one orientation.
* Progress bar with an estimate of the remaining time.
* Fit report per part when not everything fits.
* Small parts (< 1 cm³) are packed into a printed cage.
* STEP / 3MF / PNG are generated only when you press their download button.
* The 3MF writer is fixed: no more `force_zip64` error, and files are much smaller.
* The HP penalty is explained in the app.

---

## Start

You need Python 3.10–3.13 (3.14 also works on Apple-silicon Macs). If you don't have it, get it from
[python.org](https://www.python.org/downloads/).

| system | how to start |
|---|---|
| **macOS** | Double-click `start_packbox_app.command`. If macOS blocks it, right-click → Open → Open, or run it once in Terminal: `sh ~/Desktop/packbox/start_packbox_app.command` (adjust the path to where the folder is). |
| **Windows** | Double-click `start_packbox_app.bat`. |
| **Linux** | `./start_packbox_app.sh` |

What happens:

* **First start:** the launcher creates a private Python environment and installs everything into it. This takes a few minutes, downloads about 350 MB and needs about 2 GB of disk space.
  * macOS / Linux: `~/.packbox/venv`
  * Windows: `%LOCALAPPDATA%\packbox\venv`

  The environment is kept outside the packbox folder, so it is not synced to iCloud or OneDrive.
* **Later starts:** a few seconds. The browser opens **http://127.0.0.1:8765**.
* **To stop packbox:** close the terminal window or press Ctrl+C.

The installation never changes your system Python. To reset it, delete the `venv` folder named above; the next start
reinstalls.

**Manual install** (instead of the launchers):

```
python3 -m venv ~/.packbox/venv
~/.packbox/venv/bin/python -m pip install -r requirements.txt        (Windows: %LOCALAPPDATA%\packbox\venv\Scripts\python ...)
~/.packbox/venv/bin/python packbox_app.py
```

The command-line tool runs on the same environment: `~/.packbox/venv/bin/python packbox.py ...`.

**If packbox is already running** (an older Terminal window still open):

* An idle packbox 2.1 or later hands its port over to the new start.
* An older version, a running job or another program keeps port 8765. The new start then uses the next free port
  (8766, …) and opens the browser there.
* To stop an old instance, close its Terminal window. You can also run this in Terminal:
  `lsof -ti tcp:8765 | xargs kill` (Windows: close the console window).

## 1. Browser interface (recommended)

```
python packbox_app.py
```

Or use the launcher from the table above. This opens **http://127.0.0.1:8765** in your browser. Everything runs
locally on your PC, and the interface needs no internet access.
The console prints the work folder that holds the uploads and results.

**Parts**

* Drag files onto the window. A multi-solid STEP or a 3MF build is split into its parts.
* The badges show what packbox recognised:
  * thin & long
  * plate
  * cylindrical
  * dense
  * number of holes
* Each part has these controls:
  * **Qty**
  * **Orient.**
    * **Auto (HP rules)**
    * **Free** (best fit)
    * **Upright only** (spin about Z)
    * **Keep as imported**
  * 👁: preview the part standing in its HP-best orientation, with its penalty terms
  * ★: mark the part critical, which pulls it to the centre (HP: best accuracy)
  * ×: remove the part
  * ⚙: **part-specific settings**, for parts from different customers in one job. The ⚙ turns blue when a part has its own settings:
    * **Goal**: as build, a preset (Balanced / Look & feel / Accuracy / Mechanical) or a custom mix with its own sliders.
    * **Quality**: its own orientation tolerance.
    * **Gap**: its own minimum distance.
    * **Holes / threads critical**: hole axes vertical with triple weight (HP p13).
    * **Pick cosmetic face**: click the visible surface in the preview. packbox then turns it face down (HP p6, p14), and marked faces show in pink.

    Orientation and placement are per part, but print mode and cooling are one setting per job. The advice reports
    **CONFLICT** when the parts' goals need different process settings (see RULES.md §2).

**Build box**

Pick an HP printer preset, or type X / Y / Z. Z is the build height.

**Distances** (in mm)

* **Between parts**: the minimum gap.
* **To side walls**.
* **To floor & top**.
* **Dense parts ≥ 10 mm apart**: HP's rule against elephant skin.

**Quantity ⟷ Quality**

* Fully left: pure packing, the most parts per build.
* Fully right: every part close to its HP-best orientation, centred and placed sensibly in the bucket.

**Floor first** (on/off switch, on by default)

Placement prefers spots that do not raise the current top of the build. Parts fill the floor and the lower part of
the box, and the build only grows when nothing fits below. The order of decisions is:

1. **Orientation.** The HP rules plus the diagonal finish pick the best orientations, refined by a small Monte Carlo search (random rotations around the best candidates). The quality slider sets how far a part may stray from its best orientation.
2. **Floor.** Among those orientations and all free positions, the one that keeps the build lowest wins. Growing the build costs 6× as much as lifting a part inside the current height (`--floor-weight`).
3. **Height.** Only when no allowed orientation fits below the current top does the build grow.

**Monte Carlo compaction** (checkbox) runs after packing, for 10–60 s (`--compact-time`). Each move is kept only if
the build gets lower, or the parts sit lower overall, or a part that did not fit now fits. Every move passes the
exact gap check.

* **ruin & recreate:** take out the top part and 1–4 neighbours, put them back one by one in a random order, floor first;
* **drop:** a top part moves as low as it can;
* **shake:** parts low in the box are pushed into a random corner, then the top part drops into the room that opened;
* **refill:** parts that did not fit are tried again after every gain.

Grouped parts keep their group orientation. ★ critical parts are not moved. Thin & long parts and plates never move up.

**HP goals**

Three sliders weigh the HP guide's goals against each other:

* Look & feel
* Dimensional accuracy
* Mechanical properties

The value next to each slider is its share of the mix. A preset sets the sliders and locks them:

| preset | look & feel | accuracy | mechanical |
|---|---|---|---|
| Balanced | 50 | 50 | 50 |
| Look & feel | 100 | 0 | 0 |
| Dimensional accuracy | 0 | 100 | 0 |
| Mechanical properties | 0 | 0 | 100 |

**Diagonal finish** (checkbox under the goals, on by default, part of Look & feel): big flat faces (≥ 3 % of the
surface) should end up **30–60° to the base plate** (band adjustable). This is diagonal placement as on HP p12, for
an even finish. Plates and boxy parts then stand tilted, which makes them taller and wider. On balanced test jobs the
build was between 3 % lower and 5 % higher with it (139 vs 143 mm, 154 vs 146 mm). Turn it off for jobs where height matters more
than the finish, or give such parts the goal *Accuracy* in their ⚙ settings.

**🔒 Edit** (or choosing **Custom mix**) unlocks the sliders. The app remembers your custom mix. Each goal is a
complete weight table of all HP rules, and the sliders blend these tables (see RULES.md). The process advice
follows the dominant goal.

**Cross-section optimizer** (on/off switch)

HP p10 warns against fused-area discontinuities: several large areas starting or ending in the same layer.
After packing, the optimizer moves single parts to reduce that effect:

* **vertical shift**: same XY position and orientation, a different height;
* **relocate**: anywhere in the box, in the same orientation or an equally good one. Not used for grouped or ★
  critical parts.

A move is kept only if all of these hold:

* the largest layer-to-layer jump and the peak fused area do not get worse;
* the exact gap check passes;
* the part's HP orientation penalty stays the same;
* the build height stays within the limit. **Allowed extra build height** (default 0 mm) lets it stagger parts
  upwards, like the staircase example in the guide.

How long it runs:

* It takes about half the packing time (15–120 s).
* It stops early when no move helps any more.
* `--cs-time` sets a fixed time budget instead.

One limit: a single flat part starts with its full area. Only tilting it would reduce that jump, and the
optimizer never changes an orientation for this. What it does prevent is several such jumps landing in the
same layer.

**Identical parts**

* **Best fit (scattered)**: copies go wherever they fit best.
* **Grouped together**: copies are kept in one cluster and get **the same orientation**: the first copy's orientation is tried first for every further copy. A copy only falls back to another orientation if that one no longer fits, and the log says so. Grouped parts are easier to find when depowdering.

**Small parts cage** (on/off switch)

Parts smaller than **1 cm³** (setting) are not scattered through the powder. packbox packs them together into a
printed cage that is part of the build:

* The cage is a grid box: a frame plus bars on all six faces. It is one watertight body, red in the viewer, `small_parts_cage_1` in the outputs.
* The openings are sized from the smallest part inside (its second-smallest dimension / 1.5, between 1.5 and 6 mm). Powder gets out, the parts stay in.
* The parts inside keep their HP orientation and the cage gap (default 3 mm). The cage is placed upright like a normal part.
* After printing: depowder the cage as a whole, then cut 2–3 bars to take the parts out.
* Settings: volume threshold (cm³), bar thickness (default 1.5 mm), gap inside the cage.

**Advanced**

* Orientation search depth.
* Search: **fast** (default) or **exact**.
  * *fast*: all orientations on a 2× coarser grid, then the 6 best at full resolution. About 2–4× faster.
  * *exact*: every orientation at full resolution.
  * Gaps are verified exactly in both modes.
* Attempts (different part orders; the best one is kept). They run in parallel processes on all CPU cores.
* How mesh parts are written into the STEP.

**3D view**

* **Views:**
  * **Iso / Top / Front / Side** (keys 1–4) turn the camera and **fit and centre** the content in the free part of the view.
  * **Parts / Box** chooses what the views centre on: the parts (default) or the whole build box.
  * **⤢ Fit** (key F) re-centres without turning the camera.
  * **Ortho** (key O) switches between orthographic, the default as in NX, and perspective.
* **Mouse:**
  * drag to rotate, right-drag to pan;
  * the wheel zooms towards the cursor;
  * double-click a part to make it the rotation centre;
  * double-click empty space to fit.
* **Hover:** shows the part's name, HP penalty, nearest-part distance and the height at the cursor. The part's row in the list lights up.
* **Section** (key S):
  * cuts the build at a height, with the cut faces filled;
  * set the height with the slider or the arrow keys (Shift = 10 mm);
  * Esc closes it.
* **Outline** (key B) shows or hides the build box.
* **Rendering:** smooth shading with sharp feature edges and a headlight that follows the camera, so cavities and fine edges stay readable.
  * **Edges** (key E) toggles the edge lines.
  * **X-ray** (key X) makes the parts see-through to show inner features.

**Pack**

* While the job runs, a progress bar shows the stage (cage, placing, cross-section optimizer), how many parts are already packed, the elapsed time and **≈ the time left**. The estimate comes from the measured placing rate and is rough during the first parts. A Cancel button stops the job.
* When it finishes, the build is shown in the 3D view at once, with the **packing density label** in the top-left corner:
  * **packing density** = part volume / (box floor area × used build height);
  * the same against the full box;
  * the used height;
  * how much of the part volume sits in the lower third of the box;
  * what the compaction gained.

  The same numbers are in the preview PNG and the report JSON (`density`, `compaction`). Only the viewer file and the report are written.
* **Not everything fits?** The placed parts are shown, and a notice lists *"X of Y parts are in the box"* with the count per part, e.g. *F_upper 0 of 3, clamp_ring 2 of 2*.
* The result column on the right shows:
  * stats, including the **HP penalty** (hover the tile for the explanation, see below);
  * downloads: **STEP assembly ⇣**, **3MF ⇣**, **preview PNG ⇣** are generated **when you press the button** (a few seconds up to a minute for big STEP jobs), then downloaded. Report CSV / JSON are direct links. Generated files stay available for that job;
  * the process advice for the job;
  * the **fused area per height** chart:
    * dashed line = after packing, solid line = after the optimizer;
    * the dot marks the largest jump;
    * hover the chart to cut the 3D view at that height, click it to pin the section;
    * a data table is included.
* The **HP rules** button in the header shows the rule table.

**What is the HP penalty?** For every part orientation packbox adds up how strongly it breaks the HP guide's rules:

* stair-stepping;
* large top area and large last / first fused area;
* a long part in the wrong direction;
* a plate standing up;
* holes or cylinders not vertical;
* a cosmetic face pointing up.

Each term is weighted by the part's goal mix (RULES.md, goal weight tables). **0 = ideal**. Below about 0.3 the
orientation is very good, 0.3–1 is a compromise, and above 1 rules are clearly broken. The build tile shows the
mean over all parts. Hover a part in the 3D view, or open its 👁 preview, to see its own value and the terms behind it.
* Settings are remembered in the browser.

## 2. Command line

```
python packbox.py --box 380 284 380 --gap 5 --wall-xy 10 --wall-z 5 --quality 0.6 --priority accuracy ^
                  --grouping grouped  bracket.step:4  cover.stl:2  plates.3mf  -o build_042
```

* Arguments take the form `file:qty`, with a default quantity of 1.
* A folder is expanded to all `.step/.stp/.stl/.3mf` files in it.
* A job file is the easier way for repeat jobs. Values given on the command line override the file:

```
python packbox.py --job example_job.json -o out/build
```

```json
{
  "box": [380, 284, 380], "gap": 5, "wall_xy": 10, "wall_z": 5,
  "quality": 0.6, "priority": "custom", "emphasis": {"look": 70, "accuracy": 30, "mechanical": 0},
  "grouping": "grouped", "cross_section": true, "cs_extra_height": 10,
  "items": [
    {"file": "parts/lower_leg.step", "qty": 4},
    {"file": "parts/cover.stl", "qty": 2, "name": "cover_v3", "rules": {"critical": true}},
    {"file": "parts/insert.stl", "qty": 6, "rules": {"orientation": "upright"}}
  ]
}
```

**Windows drag & drop**: edit the settings at the top of `pack_dropped_files.bat`, then drop files onto it.
Each file gets quantity 1.

| option | default | meaning |
|---|---|---|
| `--box X Y Z` | — | box size in mm; Z is the build height (required here or in the job file) |
| `--gap` | 5 | minimum distance between any two parts, mm |
| `--wall-xy` / `--wall-z` / `--wall` | 5 / 3 | distance to the side walls / to floor and top; `--wall` sets both |
| `--quality` | 0.5 | 0 = max quantity (pure packing) … 1 = max quality (HP rules) |
| `--priority` | balanced | goal preset: `balanced`, `look`, `accuracy`, `mechanical` (or `custom` with `--emphasis`) |
| `--emphasis L A M` | — | custom goal emphasis 0–100 for look & feel, accuracy and mechanical, e.g. `--emphasis 70 30 0` |
| `--cross-section on/off` | on | cross-section optimizer (HP p10) |
| `--cs-extra-height` | 0 | mm the optimizer may add to the build height to stagger parts |
| `--cs-time` | auto | time budget of the optimizer in s (auto = half the packing time, 15–120 s) |
| `--grouping` | mixed | `mixed` (best fit) or `grouped` (identical parts together) |
| `--orient fast/normal/thorough` | normal | orientations tried per part (≈24 / ≈100 / ≈200) |
| `--attempts N` | 4 | Monte Carlo restarts: N part orders and placement strategies (attempt 3+ vary the floor weight and corner bias), in parallel; the best is kept (most parts placed, then lowest height) |
| `--pitch` | box/150 | voxel size of the search grid in mm; smaller is tighter but slower |
| `--search fast/exact` | fast | coarse pre-selection of orientations, or the full search |
| `--workers N` | all cores | parallel processes for `--attempts` |
| `--dense-wall` / `--dense-gap` | 8 / 10 | mean wall (2V/A) from which a part is "very dense" / its gap (0 = off) |
| `--cage on/off` | on | pack parts below `--cage-volume` into a printed cage |
| `--cage-volume` / `--cage-bar` / `--cage-gap` | 1 / 1.5 / 3 | cage threshold in cm³ / bar thickness in mm / gap between the parts inside in mm |
| `--floor on/off` | on | floor first: fill the floor / lower part before the build grows |
| `--floor-weight` | 6 | cost of growing the build, × gravity (higher = flatter builds, may pick less ideal orientations within the quality tolerance) |
| `--compact on/off` / `--compact-time` | on / auto | Monte Carlo compaction after packing; time budget in s (auto = 30 % of the packing time, 10–60 s) |
| `--diag on/off` / `--diag-range MIN MAX` | on / 30 60 | diagonal finish for look & feel: big flat faces at MIN–MAX° to the base plate |
| `--formats` | step,3mf,png | which files to write besides GLB / CSV / JSON, e.g. `--formats 3mf` for a fast run |
| `--step-mode solid/file` | solid | STEP input: every solid is its own part, or the whole file is one part |
| `--mesh-in-step tessellated/brep/none` | tessellated | how STL/3MF parts are written into the STEP (see below) |
| `--no-preview`, `--quiet` | | |

Item rules in a job file:

* `"orientation": "auto" | "free" | "upright" | "fixed"`
* `"critical": true`
* `"priority": "accuracy"` (or `"custom"` with `"emphasis": {"look": 70, "accuracy": 30, "mechanical": 0}`)
* `"quality": 1.0`
* `"gap": 8`
* `"holes_critical": true`
* `"cosmetic": [[0, 0, 1]]` (normals of the visible faces, in part coordinates)

The exit code is `0` when every part fits and `2` when some parts did not. The console then prints
*"not everything fits: X of Y parts are in the box"* with the count per part; the report lists the unplaced copies.

## Outputs

These are written with the prefix given by `-o`; the app has download buttons for them.

| file | content |
|---|---|
| `build.step` | packed assembly: one named, colour-coded instance per part copy, in box coordinates (0…X, 0…Y, 0…Z) |
| `build.3mf` | the same layout as meshes, ready for the print software. Each part is stored once, and every copy is a build item with its transform, so the file stays small. Written as zip64, so large builds work |
| `build_report.csv` / `.json` | per part: placed or not, rotation (xyz Euler, deg), translation, required gap, distance to the nearest part, HP penalty, part classes. The JSON summary also has min gap, used height, fill ratio, mean HP penalty, goal mix, process advice and `cross_section`: the fused-area profile (cm² per mm of height) before and after the optimizer, with its metrics |
| `build_preview.png` | isometric, top and front view, plus the fused-area chart |
| `build_view.glb` | the layout for the app's 3D viewer |

**STEP inputs**

* They stay exact B-rep in the output STEP.
* Copies of the same part are stored once and placed as instances, so files stay small.

**STL/3MF inputs**

* By default they are written as **AP242 tessellated geometry**. This is compact (about the STL size) and opens in NX and other current CAD systems.
* `--mesh-in-step brep` writes faceted solids instead. These open everywhere, but the files get very large for detailed meshes.
* The 3MF always contains every part.

## How it works

1. **Analysis.** packbox measures each part:
   * size
   * volume
   * mean wall thickness (2·V/A)
   * whether it is thin & long, a plate or dense
   * the cylinder and hole axes, taken exactly from STEP faces, or from the cylindrical facet strips of meshes
2. **Orientations.** About 100 candidates are generated per part:
   * axis-aligned rotations
   * principal axes
   * flat face down
   * 30°/45° tilts
   * rule targets: long axis vertical or horizontal, cylinder axes vertical
   * spins about Z for all of the above

   Each candidate gets an **HP penalty** (RULES.md). The quality slider sets how far a part may stray from its best orientation.
3. **Placement.** Parts are placed greedily and low in the bucket using voxel FFT correlation. Long, thin parts go first in quality mode. Each part goes to the position with the best score, which combines:
   * gravity
   * HP penalty
   * centre pull
   * layer balance
   * grouping
4. **Exact check.** Every accepted position is verified with exact mesh-to-mesh distances (FCL), with a 0.05 mm margin for tessellation. Each pair must respect the larger of the two parts' gaps. The final layout is checked again pair by pair, and the report gives the smallest gap found.
5. **Monte Carlo compaction** (optional, on by default): see *Floor first* above.
6. **Cross-section optimizer** (optional, on by default).
   * **Profile:** the exact cross-sectional area of every part is computed by slicing its mesh every 0.25 mm. Holes subtract correctly; the result is accurate to < 0.1 % against analytic shapes. The build profile is the sum of all parts per 1 mm of height.
   * **Search:** a local search moves single parts, as a vertical shift or a relocation. It minimises a score made of the largest jump, the root-sum-square of all jumps and the peak, measured in units of the mean fused area.
   * **Guarantees:** it never accepts a move that worsens the largest jump or the peak. The gap and wall rules of step 4 apply to every move.

**Floor first, measured (2.3 → 2.4).** Same parts, same settings, one attempt, 380 × 284 × 380 mm unless noted.
The lower third is the share of the part volume in the lowest third of the box height. (1 attempt each, so the comparison is like for like; the 2.4 default of 4 attempts can only do better.)

| job | 2.3 height · lower third | 2.4 height · lower third |
|---|---|---|
| 33 mixed parts, Balanced, diagonal finish off | 177 mm · 77 % | **146 mm · 93 %** |
| same, diagonal finish on (default) | 177 mm · 77 % | **154 mm · 91 %** |
| 28 mixed parts incl. four 150 mm rods, Balanced, diagonal finish off | 155 mm · 89 % | **143 mm · 95 %** |
| same, diagonal finish on (default) | 155 mm · 89 % | **139 mm · 98 %** |
| 28 mixed parts, Accuracy, quality 0.8 | 246 mm · 62 % | **155 mm · 89 %** |
| 28 mixed parts, quality 0 (pure packing) | 147 mm · 95 % | **110 mm · 100 %** |
| 40 small parts in a 250 × 200 × 250 box (stacking needed) | 39/40 placed · 237 mm | **40/40 placed · 210 mm** |
| 28 parts in a too small 260 × 200 × 160 box, best of 4 attempts | 23/28 placed · 154 mm | **24/28 placed · 146 mm** |

What each Monte Carlo part contributes:

* **Compaction** gained 0–8 mm on these jobs (ruin & recreate moves).
* **Attempts** helped more where the greedy floor-first choice backfires. Example: two 150 × 100 × 3 mm plates on a 300 × 250 floor. Laying both flat leaves the brackets no room, so the build is 56 mm. Stacking the plates keeps everything else on the floor: 44 mm. One of 4 varied attempts found the 44 mm layout. Hence 4 attempts by default.
* **Floor first** is the main effect.

* HP penalties are not comparable 1:1 between the versions: the height term was corrected in 2.4 (RULES.md §3), and the diagonal-finish term is new.
* Builds with a part that must stand tall cannot go below that part's height; floor first then only fills the floor better. Examples: a 150 mm rod (vertical by the 200 mm rule), or, under Accuracy at high quality, the float lying flat but needing two layers.
* The diagonal finish can cost height (tilted plates and boxy parts are taller and take more floor); on these jobs the effect was −3 % to +5 %.
* Under floor first, mean HP penalties rise a little: within the quality tolerance packbox now prefers the orientation that keeps the build low.

**3MF fix (2.3).** Before 2.3 the 3MF was written by trimesh. It wrote every copy as a full mesh and opened the
zip entry without zip64. Large builds went over 2 GB, the export stopped with the `force_zip64` error, and no
STEP / 3MF finished. packbox now has its own instanced zip64 writer: the float example job went from 2.0 MB to
285 KB.

**Run time 2.5.** Default settings (4 attempts, compaction, cross-section optimizer), 4-core machine:

| job | 2.4 | 2.5 | placement 2.4 → 2.5 |
|---|---|---|---|
| `example_job.json` (16 large parts, 380 × 380 × 284) | 390 s | 301 s | 287 → 211 s |
| `test/job_rules.json` (11 parts, 300 × 300 × 250) | 82 s | 46 s | 61 → 28 s |

Where 2.5 saves time:

* the FFT correlation only covers the box up to the highest occupied layer (above it every spot is free; the result is identical);
* the coarse orientation ranking stops as soon as no remaining orientation can enter the shortlist;
* surface sampling, hole filling and gap dilation of the voxel kernels are 3–18× faster, and dilations are cached;
* each part's orientations and HP penalties are computed once and shared with all attempt processes.

Compaction and the cross-section optimizer keep their time budgets (a share of the packing time).

**Run time 2.4.** Measured on a 30-part mixed job on a 2-core machine:

| mode | time | used height | mean HP penalty |
|---|---|---|---|
| v2.1 (single-thread FFT) | 580 s | — | — |
| exact, multi-thread | 360 s | 371 mm | 0.73 |
| fast (default) | 146 s | 358 mm | 0.76 |

* **Where the time goes:**
  * 80–90 % of placement time is FFT correlations, one pair per candidate orientation per part.
  * Time grows with (number of parts) × (orientations: fast ≈ 24, normal ≈ 100, thorough ≈ 200).
  * Every extra attempt is a full repack.
  * Low quality keeps more orientations, so it is *slower* than high quality.
* **Which preset costs most:** thorough × many attempts. 68 parts × thorough × 20 attempts is ≈ 270,000 FFT pairs.
* **Recommended for large jobs:** `normal` + `fast` search + 4 attempts (the default since 2.4). Attempts now run on all cores in parallel.
* **2.4 adds** the Monte Carlo compaction: 30 % of the packing time, at least 10 s and at most 60 s. It is skipped for single parts; `--compact off` or the checkbox removes it. The orientation refinement adds about 1 s per part type (normal) or 2 s (thorough), none for `fast`.
* **Stage timing:** the report JSON (`timing`) and the log show the time per stage: FFT, coarse search, verification, cross-section optimizer, final check, outputs.

## Testbench

`testbench.py` checks finished jobs against every HP rule, 1:1. See **TESTBENCH.md**.

## Independent check
`python verify_step.py build.step 380 284 380 5` re-reads a packed STEP made of B-rep parts. It checks:

* the solid count
* validity
* box fit
* exact distances between neighbouring parts
