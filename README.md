# knapsack 7.0 — you orient, knapsack packs (HP MJF 5600)

*An internal tool for local use: the app runs on your own computer and listens on 127.0.0.1 only unless it is
started with `--host` (see [Start](#start)).*

*knapsack is the new name of packbox (same project; the GitHub repository is still `simiharms/packbox`). The
instructions below call the folder of this version `knapsack7`.*

You drop STEP, STL or 3MF parts in and set the tilt of each part yourself, with two rings in a 3D view. A panel next
to the view shows every rule of the rule book for that part, live, in the orientation you chose. Then you press
Execute. knapsack packs the build and only turns the parts about the vertical axis (Z): **your tilt is never
changed**. The rule book is built from the official **HP Jet Fusion 5600 process recommendations** (HP56) and other
HP and HP-partner documents.

knapsack 7 reads the **consumer** (the customer a part is printed for) and the order number from each file name
([File names](#file-names)). It returns:

* a **packed assembly STEP**, a 3MF of the same layout and a GLB for the 3D view,
* an **operator report** (PDF): the build with every issue numbered and marked in the views, the unpacking list and
  one sorting checklist per consumer,
* **consumer reports** (ZIP): one PDF per consumer that shows only that consumer's own parts,
* **part reports** for the shop floor with a measurement sheet (also as CSV),
* a CSV / JSON report and process advice (print profile, cooling, density).

**When to use knapsack 6.x instead.** knapsack 6.x chooses the orientation of every part by itself, lets you set
goals, quality and face roles per part, and has the learning environment (labelled orientations, print feedback,
learned weights). knapsack 7 has none of these. Use 6.x when you want the program to orient the parts or to learn
from your prints. Use 7 when you orient the parts yourself and want the build split by consumer. Both can be
installed and run on the same computer (next section).

Three guarantees hold for every output:

* every part lies inside the box, within the wall, floor and ceiling clearances;
* **no two parts are closer than the required gap** (exact distance check; never below 3 mm);
* **every part can be taken out after unpacking**: a part that lies in the cavity of another one comes out along a
  straight path that keeps the gap (exact check; closed cavities and positions behind a lip or around a peg are
  never used).

The rules, their sources with page numbers, the hierarchy, the documented conflicts and the limits of the rule
panel are in **[RULES.md](RULES.md)** (generated from the code). Decisions knapsack took for you and known limits:
**[NOTES.md](NOTES.md)**. The testbench: **[TESTBENCH.md](TESTBENCH.md)**.

## Side by side with 6.x

knapsack 7 is a separate program. It shares nothing with a knapsack 6.x on the same computer.

| | knapsack 7 | why |
|---|---|---|
| **Folder** | its own folder, for example `knapsack7`. Do not unpack it over a 6.x folder. | 7 removed files that 6.x needs. |
| **Port** | **http://127.0.0.1:8800**; when that port is busy the next free one up to 8819. | 6.x uses another port range, so both windows can be open at once. The browser also keeps the settings of the two apart, because the address differs. |
| **Python environment** | `~/.knapsack7/venv` (Windows: `%LOCALAPPDATA%\knapsack7\venv`) | 6.x keeps its own environment. Setting up or resetting one never touches the other. |
| **Shared data** | none. knapsack 7 has no learning: it never reads a 6.x model and never writes 6.x learning data. | |
| **Logo and company name** | `~/.knapsack7/branding/` | They survive an update of the `knapsack7` folder. |

Neither version stops the other's window. A new start of knapsack 7 takes over the port of an idle knapsack 7
window only. It never asks a 6.x window to stop, and a 6.x start cannot stop a knapsack 7 window.

## Start

You need Python 3.10–3.14. **Python 3.15 does not work yet:** the CAD kernel (`cadquery-ocp`) and the collision
library (`python-fcl`) have no builds for it. If you install Python now, take **3.14** from
[python.org](https://www.python.org/downloads/): python.org no longer has installers for 3.13 (it only gets security
fixes, as source code). 3.14 and 3.15 can be installed side by side; the launchers pick a version that works. On an
Intel Mac use 3.13 or older (`brew install python@3.13`): one package (`nlopt`) has no Intel build for 3.14 yet.

| system | how to start |
|---|---|
| **macOS** | Double-click `start_knapsack_app.command`. If macOS blocks it, right-click → Open → Open, or run it once in Terminal: `sh ~/Desktop/knapsack7/start_knapsack_app.command` (adjust the path to where the folder is). |
| **Windows** | Double-click `start_knapsack_app.bat`. |
| **Linux** | `./start_knapsack_app.sh` |

What happens:

* **First start:** the launcher creates a private Python environment and installs everything into it. This takes a
  few minutes, downloads about 350 MB and needs about 2 GB of disk space.
  * macOS / Linux: `~/.knapsack7/venv`
  * Windows: `%LOCALAPPDATA%\knapsack7\venv`

  The environment is kept outside the knapsack folder, so it is not synced to iCloud or OneDrive.
* **Later starts:** a few seconds. The browser opens **http://127.0.0.1:8800**.
* **To stop knapsack:** close the terminal window or press Ctrl+C.

The installation never changes your system Python. To reset it, delete the `venv` folder named above; the next start
reinstalls.

**Manual install** (instead of the launchers):

```
python3 -m venv ~/.knapsack7/venv
~/.knapsack7/venv/bin/python -m pip install -r requirements.txt       (Windows: %LOCALAPPDATA%\knapsack7\venv\Scripts\python ...)
~/.knapsack7/venv/bin/python knapsack_app.py
```

The command-line tool runs on the same environment: `~/.knapsack7/venv/bin/python knapsack.py ...`.

`python knapsack_app.py --help` lists the options of the app: `--port`, `--host`, `--work` (the folder for uploads
and results; a temporary folder by default), `--no-browser`, `--logo` and `--company` (see [Reports](#reports)).

**If knapsack 7 is already running** (an older Terminal window still open):

* An idle knapsack 7 window hands its port over to the new start.
* A window that is packing, or another program, keeps port 8800. The new start then uses the next free port
  (8801, …) and opens the browser there.
* To stop an old instance, close its Terminal window. You can also run this in Terminal:
  `lsof -ti tcp:8800 | xargs kill` (Windows: close the console window).

## Browser flow

```
python knapsack_app.py
```

Or use the launcher from the table above. Everything runs locally on your PC, and the interface needs no internet
access. The console prints the work folder that holds the uploads and results.

The interface walks through five steps; the bar at the top shows where you are. The **Rule book** button at the top
right opens the whole rule book (hierarchy, weights, conflicts, every rule with its sources).

| step | what you do |
|---|---|
| **1 Parts** | Drag STEP / STL / 3MF files onto the window. Each part gets a card, and the part dialog opens so you can orient it. |
| **2 Build** | Printer and box, material, print profile, distances, floor rule, small-parts cage, parts inside cavities, spreading of a roomy build. Under *Advanced*: the class thresholds (from which wall thickness a part counts as dense, from which length as big, below which wall as thin-walled), the material check, the company name and the report logo. |
| **3 Run** | A summary of the job with a pre-check, the build ID, the run time (Normal / Quick), the step of the turns about Z, the fused-area limits (how much the area the printer fuses per layer may change from one layer to the next), compaction and the cross-section optimizer. Under *Advanced*: the optimizer time, attempts, workers and how mesh parts are written into the STEP. The big **Execute** button is at the bottom right. |
| **4 Build room** | The parts glide to their places while the engine packs (*show part motion* switches it off), with the stage list and the remaining time. |
| **5 Result** | The figures of the build, the downloads, the consumers with their reports, the fused area per height, and a replay of the packing. |

### Parts: file names and consumers

A multi-solid STEP or a 3MF build is split into its parts. Each card shows:

* a thumbnail, the part name and the **consumer** read from the file name: a code letter, a colour and the name
  (`A` Anna Muster). A file without a readable name shows *Unassigned*;
* the size and volume, and the volume number from the file name (`100001_O1`);
* the **tilt** you set, and how many rules are red and yellow in that orientation (`✕ 1 ▲ 2`);
* warnings: the file names another material than the build, or the name looks like a consumer name but could not
  be read ([File names](#file-names));
* the classes knapsack recognised (flat & thin, thin & long, dense, hollow, thin walls, …);
* the quantity, **Orient** (opens the part dialog) and remove.

![The Parts step: the consumers read from the file names, and the cards under one header per
consumer](docs/ui7_parts.png)

*The pictures and the sample reports in this README show an invented build: the names and order numbers are made
up.*

*by consumer* above the list puts the cards under one header per consumer. A short list of the consumers with their
files and copies stands above the cards. The colour switch of the 3D view has three modes: *Parts* (every part its
own colour), *Consumers* (key **C**) and *Issues* (key **I**: the areas of the selected part that may print badly,
in your orientation).

### The part dialog: rings, tilt and the rule book

The dialog opens after every upload (one part after the other for several files) and with **Orient** on a card.

![The part dialog while the X ring is dragged: the label X +30° at the pointer, the tilt readout at the top left
and the rule book panel on the right](docs/ui7_dialog_rings.png)

**Rings.** The view shows the part in its current orientation with two rings, one for a turn about X and one about
Y. Drag a ring to tilt the part. There is no ring for Z: the turn about Z belongs to the packer.

* While you drag, a label at the pointer shows the ring and the angle, for example `X +30°`. It stays for about a
  second after you let go.
* *Snap 15°* is on by default: the rings turn in steps of 15°. Switch it off for any angle; the label then shows
  one decimal.
* Keys **T** and **Y** turn the part 90° about X and Y (with Shift the other way). *Face down* (**F**) lays a face
  you click flat on the floor. **Ctrl+Z** undoes the last turn, **0** goes back to the orientation of the file,
  **G** hides or shows the rings.

**Tilt readout.** The box at the top left of the view always shows the tilt: the angle between the part's CAD +Z axis
(the Z axis of the file) and the build's up axis, and which side of the part points up. For example:
`Tilt from imported 30.0°` and `Up: CAD +Z, 30.0° towards CAD +Y`. The readout follows every ring move. A turn about
Z, by you or by the packer, never changes it, so the same number appears on the card, in the Result and in the
reports.

**Rule book panel.** The panel on the right lists every rule that applies to this part, judged in the orientation
shown:

* Each row has a status icon in the colour of the status: `✕` red, `▲` yellow or `✓` green (the tooltip says the
  word). It also shows the measured value, the green and the red limit and the source (for example HP56 p7).
* Green means the value meets the limit that the rule audit of the reports calls PASS (one exception: O-HEIGHT is
  green when the part lies nearly as low as it can). Red means it is clearly beyond; the red limits are knapsack
  defaults, not HP numbers. Yellow is in between. RULES.md lists every limit (*Rule panel limits*).
* The panel is **live**: it follows the rings while you drag (a quick rating) and gets the full rating when you let
  go. A slow rule shows `…` until then. The rows are sorted again, red first, only on release, so they do not jump
  while the part turns.
* **Click a rule** to see where it applies: the faces it judges are painted on the part and the other faces turn grey.
  A rule about an axis also draws an arrow, a rule about the whole part a box around it. Faces inside a hollow part
  are shown through the X-ray mode. A line under the view says what is highlighted. Click the rule again or press Esc
  to clear it. Moving the pointer over a row shows the same highlight for as long as it stays there.
* Open a row (▸) for the text of the guide, what knapsack measures with its limits, how to fix it and all sources.
  The rules that do not apply to the part are listed under the rows (*Not applicable for this part*).

![A click on the rule O-STAIR: the faces with stair-stepping keep their colour, the other faces are
grey](docs/ui7_dialog_highlight.png)

A banner over the view warns when the part fits the box in no turn about Z in this tilt, or only just.

**Per part** you set only the quantity and how the copies lie: *Scattered* (the copies fill gaps, the default) or
*Grouped* (the copies side by side with the same tilt). **Apply** keeps the orientation, **Apply & next part** goes
on to the next part, **Cancel** leaves the part as it was.

### Build, Run and the pre-check

The Build step holds the settings of the box and the material. The Run step starts with a summary of the job and a
**pre-check** that lists, before any packing:

* part types that fit the box in no turn about Z in the tilt you set (Execute asks before it packs the rest),
* part types that fit only just and may stay unplaced,
* files whose name says another material than the build's,
* files whose name looks like a consumer name but could not be read.

![The Run step: the job, the settings knapsack 7 fixes and the pre-check](docs/ui7_run.png)

**Build ID.** The build's name on every report and in the file names of the consumer reports. The default is `build_`
plus the local date and time, for example `build_20261210_1432`; *now* makes a new one. It may be 1–60 characters of
`A-Z a-z 0-9 _ . -` and may not start with a dot. A build ID that contains a consumer's name or order number is
refused, because the ID is printed in every consumer's report.

**Turns about Z.** The packer tries each part in turns about Z in steps of 90° (fast, the default), 45° (normal) or
15° (thorough). Your tilt stays as you set it.

### Result: consumer colours and downloads

The Result step shows the parts placed, the build height, the density against the HP targets, the smallest gap and
the fused area per mm of height against the limits (hover a point of the chart to cut the 3D view at that height).
It also lists grouped families with their levels, the parts inside cavities with their host and the direction to
take them out, the conflicts that were applied and the process advice.

**Consumer colours.** In the colour mode *Consumers* (key **C**) every copy has the colour of its consumer. The
legend shows the code letter, the colour, the name and the copies of each consumer. Colour is never the only sign:
the code letter stands next to every swatch, and from the ninth consumer on the colours carry stripes. Move the
pointer over a legend entry to dim all other consumers; a click keeps that. The tip of a copy names its consumer,
for example `B · Ben Beispiel · pin_1`.

![The Result step in the colour mode Consumers, with the legend and a part that did not
fit](docs/ui7_result_consumers.png)

**Consumers card.** One row per consumer: code and name, copies placed of copies requested, the number of issues,
and a link to the consumer's PDF once the consumer reports are written.

**Downloads.** STEP assembly, 3MF, the 3D view (GLB), the preview PNG, the **operator report (PDF)**, the part
reports (PDF) with their measurement sheet (CSV), the **consumer reports (ZIP)** and the report as CSV / JSON. The
files marked ⇣ are made when you press the button. The consumer zip holds one PDF per consumer, named
`<build>_<consumer>.pdf`, and one shared PDF for the files without a consumer.

![The downloads and the Consumers card after the consumer reports were written](docs/ui7_downloads.png)

Viewer keys: **1-4** views, **O** orthographic, **F** fit, **S** section, **E** edges, **X** X-ray, **B** outline,
**A** depth shading, **C** consumer colours, **I** issue colours (Parts step only); hover shows the part, double-click
focuses a part. The app opens in a dark navy theme; the toggle next to the status chip switches to the light theme
(remembered by the browser).

## File names

knapsack 7 reads the consumer from the file name. The pattern is:

```
<material>-<First>_<Last>-<order>_<position>-<part>.<ext>

pa12_hp-Anna_Muster-100001_O1-bracket.stl
```

| field | example | what is recognised |
|---|---|---|
| material | `pa12_hp` | words of letters and digits joined by `_` (no hyphen): `pa12_hp`, `tpu01`, `pa12gb` |
| consumer name | `Anna_Muster` | name words joined by `_`, a hyphen or a space; letters of any alphabet, no digits: `Chloé_Exemple`, `Jürgen_Größe`, `Anna-Lena_Muster` |
| volume number | `100001_O1` | the order number (3 to 10 digits), `_`, and the position (1 to 3 letters and 1 to 4 digits) |
| part | `bracket` | everything after it; hyphens and spaces are allowed |

* **A consumer is a name plus an order number.** Two orders of the same person are two consumers and get two
  reports; their order number is then shown next to the name. Upper and lower case and the separators do not
  matter: `Anna_Muster` and `anna-muster` with the same order are one consumer.
* Every consumer gets a **code letter** (A, B, C, …) in the order of the names, and a colour. The files without a
  consumer come last under the sign `–`.
* **Extra text before the material** is ignored: up to three fields separated by hyphens, in front of a material
  knapsack knows (see the material check below). An example is the counter of a download tool:
  `beb5aadf-1-pa12_hp-Anna_Muster-100001_O2-cover.stl`. The card says which text was ignored.
* **Other files** are packed like any other part. They are *Unassigned* and share one report
  (`<build>_unassigned.pdf`). `spacer.stl` is such a file.
* **A name that looks like a consumer name but cannot be read** is flagged on the card and in the pre-check, for
  example `pa12_hp-Dora_Probe-bracket.stl` (no volume number). The part is Unassigned. The reports do not print the
  name: the part is shown by the text after the last hyphen (`bracket`) or as `file 1`. Rename the file to the
  pattern to assign it.
* A name as the very last field (`pa12_hp-Anna_Muster.stl`) is **not** detected. knapsack takes it for a part name
  and prints it in the shared report. Put the name where the pattern expects it.

**Material check.** The material field is compared with the build's material: `tpu…` is TPU, `pa11…` PA11, `pp`
PP, and `pa12…` PA 12 with its variants (`pa12s`, `pa12w`, `pa12gb`, `pa12fr`). When a file names another material
than the build, the card, the pre-check and the operator report warn (for example a TPU file on a PA 12 build).
PA11 and PP always warn: knapsack has no profile for them. Packing goes on either way. A material knapsack does
not know gives no warning. Switch the check off under Build ▸ Advanced ▸ *Material check* or with
`--material-check off`.

## Reports

### Operator report

*Operator report (PDF)* in the downloads, or `--report-pdf` on the command line. It is for the person who runs the
printer and shows every consumer's name. Its pages, in this order:

1. **Overview.** The build ID, date, printer, material and print profile; the key numbers (copies, build height,
   density, consumers, issues); a view of the build coloured by consumer with numbered issue markers; the list of
   consumers; the copies that were not placed; the contents with the pages to print for unpacking.
2. **Issues.** The top and the front view with the markers, and the issue list: number, severity (FAIL: a hard
   rule is broken; WARN: a rule is not met; CHECK: the guides leave it open), consumer, part and copies, where it is
   in the box, the rule, and what to do. A crowded spot gets a zoomed picture.
3. **Unpacking.** The parts that lie inside another part, in the order to take them out, each with its host and
   the direction; the small-parts cage and what is in it.
4. **Fused area per height.** The chart against the limits, with the problem spots numbered.
5. **Sorting checklists.** One page per consumer, then the files without a consumer: every copy with a box to tick
   while sorting the unpacked parts.
6. **Technical pages.** The build views with the setup (including the settings knapsack 7 fixes), the parts table,
   the print-risk views per part type, the rule audit, the rule hierarchy and conflicts, the build score and the
   optimizer (with one sentence on where the layout it chose came from), and the HP-based pre-slice checklist.

A sample: **[docs/sample_report.pdf](docs/sample_report.pdf)**, the operator report of an invented build (16 copies
for three consumers and one file without a consumer).

| page 1: overview | page 2: issues |
|---|---|
| ![Operator report, page 1: the overview](docs/report7_overview.png) | ![Operator report, page 2: the issue list](docs/report7_issues.png) |

### Consumer reports

*Consumer reports (ZIP)* in the downloads, or `--consumer-reports ZIP` on the command line. One PDF per consumer,
made to be handed to that consumer:

1. **Cover.** The consumer's name, the build ID and date, printer, material and print profile, the volume numbers,
   and the list of their parts with a picture, the quantity built of the quantity ordered, the size and the tilt.
2. **Your parts in the build.** Views of the build that show only this consumer's copies.
3. **Your parts one by one.** For each part: where its copies are, the height in the build, the tilt, the size, the
   expected surface quality per side of the part, and the issues of its copies.
4. **Issues for your parts.** The summary of what to fix and what to note.

The files without a consumer share one report of the same kind, *Parts without a consumer in the file name*. A
consumer with no copy placed gets no report; the Consumers card says so.

A sample: **[docs/sample_consumer_report.pdf](docs/sample_consumer_report.pdf)**, the report of one consumer of the
same invented build.

| page 1: cover | page 3: the parts one by one |
|---|---|
| ![Consumer report, page 1: the cover](docs/consumer7_cover.png) | ![Consumer report, page 3: the parts one by one](docs/consumer7_part.png) |

### Privacy rules

The consumer reports are built so that no consumer sees another one's data.

* A consumer report holds only that consumer's own parts. It says nothing about the whole build: no build height,
  no density, no totals, no other consumer, none of their file names.
* The views draw only the consumer's own copies. Other parts are not drawn at all, not even in grey.
* The issue texts are written from fixed sentences and the consumer's own numbers. A neighbour is called "another
  part".
* A file or part name that contains another consumer's name or order number is not printed; the part is shown as
  `file 2`.
* The file names in the zip are plain ASCII (`Jürgen Größe` becomes `Juergen_Groesse`). Two consumers with the same
  name get their order number in the file name.
* The build ID cannot contain a consumer's name or order number.

**The privacy guard.** Before a consumer report is saved, a guard reads every text on every page and the PDF
properties. If it finds another consumer's name, order number, volume number or file name, it refuses: that
consumer's PDF is **not written** and is not in the zip. The Consumers card and the command line say that the report
was stopped by the privacy check; the detail goes to the server log only, never into a file a consumer could get.
The other consumers' reports are still written. A consumer whose whole name is one common word can stop other
reports this way; rename the file then.

### Logo and company name

* **Logo.** Build ▸ Advanced ▸ *Report logo* ▸ *Choose PNG …* stores the picture as
  `~/.knapsack7/branding/logo.png`; *Remove* deletes it. It goes into the header of every page of the operator
  report and of the consumer reports and, larger, onto their first page. Use a PNG with a transparent background,
  at least 1200 px wide (the app also takes a JPEG; SVG does not work). You can also copy a PNG to that place by
  hand.
* **Company name.** Build ▸ Advanced ▸ *Company name* stores it in `~/.knapsack7/branding/company.txt`. It is the
  author of the PDFs and stands in the footer of the consumer reports ("Prepared by …").
* On the command line: `--logo PNG` and `--company NAME` (for the app and for `knapsack.py`). Without `--logo`
  knapsack looks for the environment variable `KNAPSACK_LOGO`, then `~/.knapsack7/branding/logo.png`, then
  `branding/logo.png` in the knapsack folder. The `branding` folder is not tracked by git.

## Command line

```
python knapsack.py --box 380 284 380 --material PA12 --profile balanced ^
                  bracket.step:4  cover.stl:2  plates.3mf  -o build_042  --report-pdf build_042.pdf
```

* The `^` at the end of a line continues the command in the Windows command prompt; on macOS and Linux write `\`
  instead, or put the command on one line.
* Arguments take the form `file:qty`, with a default quantity of 1; a folder is expanded to all
  `.step/.stp/.stl/.3mf` files in it.
* Parts given this way are packed **as imported** (tilt 0) and turned about Z only.
* A job file carries the orientation of each part. Values given on the command line override the file:

```
python knapsack.py --job job.json -o out/build --build-id build_20261210_1432 ^
                  --report-pdf out/build.pdf --consumer-reports out/build_consumers.zip
```

```json
{
  "box": [380, 284, 380], "gap": 5, "wall_xy": 10, "wall_z": 10, "wall_top": 10,
  "material": "PA12", "print_profile": "balanced", "floor_mode": "auto", "run_time": "normal",
  "items": [
    {"file": "parts/pa12_hp-Anna_Muster-100001_O1-bracket.stl", "qty": 4,
     "rules": {"R": [[1, 0, 0], [0, 0.866025, -0.5], [0, 0.5, 0.866025]]}},
    {"file": "parts/pa12_hp-Ben_Beispiel-100002_O1-cover.stl", "qty": 2, "rules": {"grouping": "grouped"}},
    {"file": "parts/spacer.stl", "qty": 6}
  ]
}
```

Part rules in a job file (`items[].rules`): `R`, the orientation set for the part (a 3 × 3 rotation from the
part's CAD frame to the build frame, as the part dialog stores it; the example is a tilt of 30° about X), and
`grouping` (`grouped`, `scattered`).

**Old job files.** A job file of knapsack 6 still runs. Every part is coerced to *upright plus its `R`*: the part
keeps the rotation `R` of the file, or the imported orientation without one, and is turned about Z only. The
orientation modes `auto`, `free` and `fixed` all become this. Every other part setting (goal, quality, gap,
critical, holes critical, load axis, face roles) is dropped. A build setting that knapsack 7 fixes (the goal mix,
the quality, …) is ignored with one log line, `knapsack 7: <key> is fixed at <value>`. An `R` that is not a
rotation is dropped with a message and the part is packed as imported. `example_job.json` is such an older file.

**Windows drag & drop**: edit the settings at the top of `pack_dropped_files.bat`, then drop files onto it. The
files are packed as they are, turned about Z only. It uses the Python environment that `start_knapsack_app.bat`
sets up, so start the app once first.

`python knapsack.py --help` lists every option with its default. The most used:

| option | default | meaning |
|---|---|---|
| `--box X Y Z` | 380 284 380 | box size in mm; Z is the build height |
| `--gap` | 5 | minimum distance between parts, mm (at least 3; dense parts `--dense-gap` 15) |
| `--wall-xy` / `--wall-z` / `--wall-top` | 10 / 10 / 10 | distance to the side walls (HP56 p39) / floor / maximum height (knapsack defaults) |
| `--material` / `--profile` | PA12 / balanced | material and print profile: stair-stepping limits, capillarity, porosity and advice |
| `--build-id ID` | `build_<date>_<time>` | the build's name on the reports and in the consumer reports' file names: 1–60 characters of `A-Z a-z 0-9 _ . -`, not starting with a dot. It may not contain a consumer's name or order number; the run stops with an error then |
| `--report-pdf PATH` | — | write the operator report |
| `--consumer-reports ZIP` | — | write one PDF per consumer (from the file names), zipped into ZIP; the single PDFs go into the folder ZIP without `.zip` |
| `--logo PNG` / `--company NAME` | — | the logo in the reports' header; the company name for the PDF author and the consumer reports' footer |
| `--material-check warn/off` | warn | warn when a file name says another material than the build's |
| `--report-parts PATH` | — | write the part reports (one section per part type) and the measurement sheet `<stem>_measure.csv` next to them |
| `--orient fast/normal/thorough` | fast | the step of the turns about Z: 90°, 45° or 15° |
| `--run-time normal/quick` | normal | automatic time budgets: up to ~5 min (less for a small job in a roomy box), or shorter ones |
| `--grouping scattered/grouped` | scattered | default for parts without their own grouping |
| `--group-stagger MM` | 10 | the bottoms of a grouped family's level may differ by up to MM, so the copies' starts ramp instead of one step of the fused area; 0 = one plane |
| `--jump-limits 1MM 5MM PEAK` | 0.40 0.25 1.5 | fused-area limits (knapsack defaults; HP gives no number) |
| `--floor auto/always/off` | auto | floor first by scarcity / always / never |
| `--spread-density LO HI` | 5 8 | a roomy build spreads its parts over the height towards this packing density in %; `0 0` = off |
| `--optimizer-time`, `--optimizer-evals`, `--seed` | auto, 0, 0 | global optimizer; with `--optimizer-evals N` the same seed gives the same layout on any machine |
| `--attempts` | 4 | optimizer chains |
| `--cross-section on/off`, `--cs-extra-height`, `--cs-time` | on, 0, auto | fused-area jump pass |
| `--compact on/off`, `--compact-time` | on, auto | compaction (ruin & recreate) |
| `--cage on/off` | on | small parts (< `--cage-volume` cm³) go into a printed cage |
| `--nest on/off`, `--nest-min-cavity MM` | on, 15 | smaller parts in the open cavities of larger ones, only where each can be taken out after unpacking (P-NEST); a cavity behind an opening narrower than MM counts as closed |
| `--formats` | step,3mf,png | files to write besides GLB / CSV / JSON |

The options `--quality`, `--priority`, `--emphasis`, `--loosen`, `--search` and `--optimizer` are still accepted,
but knapsack 7 fixes their values ([How it works](#how-it-works)).

Exit codes: `0` every part fits, `2` some parts did not fit (the console and the report list them), `3` a report
(`--report-pdf`, `--report-parts`, `--consumer-reports`) was requested but could not be written (each requested
report is still tried; 3 wins over 2). For the consumer reports, 3 means that none could be written; when single
reports were skipped, the console says why.

## Outputs

These are written with the prefix given by `-o`; the app has download buttons for them.

| file | content |
|---|---|
| `build.step` | packed assembly: one named, colour-coded instance per part copy, in box coordinates (0…X, 0…Y, 0…Z) |
| `build.3mf` | the same layout as meshes, ready for the print software. Each part is stored once, and every copy is a build item with its transform, so the file stays small. Written as zip64, so large builds work |
| `build_report.csv` / `.json` | per copy: placed or not, rotation (xyz Euler, deg), translation, required gap, distance to the nearest part, HP penalty, part classes. The JSON rows also carry the consumer, the tilt (`tilt_deg`, `up_part`), the packer's turn about Z (`spin_deg`), the world bounds and `nested_in`. The JSON summary also has `build` (ID, date, printer, material), `consumers` (code, name, colour, copies requested and placed), `unpacking` (the nested copies in the order to take them out, the cage), `material_check`, min gap, used height, density, process advice, `cross_section` (the fused-area profile), `jumps`, `objective` (the build score J and its tiers), `optimizer`, `groups`, `nesting`, `nest_check` and `templates` |
| `build_preview.png` | isometric, top and front view, plus the fused-area chart |
| `build_view.glb` | the layout for the app's 3D viewer |
| the operator report (`--report-pdf`, or *Operator report (PDF)* in the app) | see [Reports](#reports) |
| the consumer reports (`--consumer-reports`, or *Consumer reports (ZIP)* in the app) | a zip with one `<build>_<consumer>.pdf` per consumer and `<build>_unassigned.pdf`; see [Reports](#reports) |
| the part reports (`--report-parts`, or *Part reports (PDF)* in the app) | for the shop floor: a cover with the part types and the coordinate frame (origin at the box corner, X width, Y depth, Z up), then one section per part type: the top and front view of the build with this part's copies numbered, every copy's centre, X / Y / Z range and layers, its rotation, nearest part, nesting and cage; the settings used; the warnings that concern the part, per copy; and a measurement sheet (overall L / W / H, every copy's extents as placed, hole diameters, each with the source of its designed value; an empty box per copy, inspector / date / tool / signature) |
| `<stem>_measure.csv` (written with the part reports) | the measurement sheet as a table: job, part, copy, feature, build axis, designed and tolerance (mm), empty measured and deviation columns, and a note that starts with the source of the designed value. UTF-8 with a byte-order mark: Excel opens it by double-click with ° and ± intact |

**STEP inputs**

* They stay exact B-rep in the output STEP.
* Copies of the same part are stored once and placed as instances, so files stay small.

**STL/3MF inputs**

* By default they are written as **AP242 tessellated geometry**. This is compact (about the STL size) and opens in
  NX and other current CAD systems.
* `--mesh-in-step brep` writes faceted solids instead. These open everywhere, but the files get very large for
  detailed meshes.
* The 3MF always contains every part.

## How it works

**Manual orientation.** In knapsack 7 the orientation of a part is a decision of the operator, not of the program.
The rotation you set with the rings is stored with the part (`R`). A part you did not turn is packed as imported.
The rule book still judges the orientation, in the panel of the part dialog, in the rule audit and in the reports,
but it never changes it. The *HP penalty* in the Result and the reports says how far your orientation is from the
rule book's ideal (0 = ideal); the packer does not try to lower it.

**The turns about Z.** The packer may turn every part about the vertical axis. Each pose is a turn about Z of your
rotation, so the tilt is exactly the same in the dialog, in the build and in the reports. For each part the packer
has a fixed set of turns:

* the heading in which the tilted part has the **smallest footprint** seen from above, and the turns from there in
  the chosen step: 90° (fast, the default), 45° (normal) or 15° (thorough);
* **your own heading** and its quarter turns (0°, 90°, 180°, 270°). When the best heading lies within half a
  degree of your own heading's steps and the footprint there is as small (within 0.5 %), the first set starts at
  your heading and already holds these four.

That gives at most 8, 12 or 28 poses per part. The set is ordered by footprint, smallest first. Among equal
footprints HP's rules that depend on the turn decide: long parts along Y, and for PA 12 S / W few faces towards the
front and rear (tiger stripes). No rule ever removes a turn; the packer picks the one that fits and gives the best
build.

**Packing.** The rest of the engine is that of knapsack 6.3, with one addition: small parts are placed in the
large open cavities of other parts ([Parts inside large cavities](#parts-inside-large-cavities)).

1. **Analysis.** Size, volume, wall thickness, holes, thin walls, enclosed cavities and the classes the rules need
   (flat & thin, thin & long, dense, hollow, …).
2. **Scarcity.** A quick compact pre-pack measures how much of the usable height the parts need. It sets how much
   the floor rule and the build height count.
3. **Greedy placement.** Parts are placed one after the other at the best free position of a voxel search, with the
   placement rules of each class (warpage-prone parts low, grouped copies side by side on one level, no peaks and no
   jumps of the fused area, a small part into a large open cavity). Every position is confirmed with an exact
   distance check.
4. **Global optimizer** (parallel tempering). Several chains change the order of the copies, their turns and the
   placement strategy, and keep what places more copies or gives a better build score. Among layouts of nearly the
   same score it takes the one with the most parts in large cavities.
5. **Compaction**, the **level merge** of grouped families, a **slide** pass and the **cross-section pass** that
   smooths the fused area per layer. With floor mode *always* a final settle pass.
6. **Final check** of every distance and limit, and the check that every part comes apart from its neighbours along
   a straight path (P-NEST).

One build score J judges every layout: a part that does not fit weighs most, then your grouping, then the soft
terms together (height, fused-area profile, homogeneity, centre, low). Every choice of a layout compares the
number of copies not placed first, then J. Packing is NP-hard: knapsack does not promise the global optimum; it
searches much wider than one greedy pass and keeps the exact guarantees.

**What is switched off or fixed.**

* No orientation search: no candidate orientations, no refinement, no relaxed orientations when a part does not
  fit, no loosened orientations for the build, no standing up of a big flat part. If a part does not fit in the tilt
  you set, it is reported as not placed.
* No learning: nothing is logged for learning and no learned weights are used.
* No part settings other than the quantity, the orientation and scattered / grouped.
* Fixed build settings (`knapsack_v7.V7_PINNED`): the goal mix is *Balanced*, the quality is 0.5, the search mode
  is fast and the global optimizer is on. The Run step (Advanced) and the operator report's setup say so.

Everything else is as before and can be set: the gaps and clearances, the small-parts cage, parts inside cavities,
the spreading of a roomy build, the floor rule, grouping with staggered bottoms, compaction and the cross-section
pass.

### Parts inside large cavities

When a build has room, a small part should still go into the open cavity of a larger part where that does not make
the build taller, instead of taking free space next to it. Such a part always has a straight way out, and the
unpacking list and the sorting checklists of the operator report name every part that must be taken out of
another one. A large cavity is one with an opening of at least 30 mm. Switching *Parts inside cavities* off in the
Build step (`--nest off`) switches this placement off as well.

The table shows three test jobs of synthetic parts, each packed with this placement and without it. A run with it
and the run without it use the same seed. The numbers are means over the runs; for the parts in cavities the
table gives the lowest and the highest run.

| test job | small parts in cavities | build height | build score J | largest 1 mm jump |
|---|---|---|---|---|
| roomy: 4 open hosts, 34 small parts (5 runs) | 14 to 18; without 1 to 5 | 92 mm; without 108 mm | 40.1; without 33.8 | 62 %; without 56 % |
| space is scarce: 4 hosts, 26 small parts (3 runs) | 20 to 24; without 20 | 65.1 mm both ways | 63.6; without 63.8 | 52 %; without 54 % |
| no large cavity: 32 parts (1 run) | none | 63.4 mm both ways | 46.8 both ways | 67 % both ways |

In the roomy job the build with the placement was never higher than the build without it, in any run, and no part
was left out. It has a price there: the build score J is higher (lower is better), and so is the largest change of
the fused area within 1 mm of height. In 4 of the 5 runs the hosts stand at the bottom with their guests, and the
build starts with the floor of the open box. Where space is scarce, the height and J stay as they were. A job
without a large cavity ends in the same layout. Placing takes longer when a build has large cavities: one
placement pass of the roomy job takes 1.65 times as long.

The limit: a nest that would cost more than 6 % of J, or more than 3 % in a layout that is higher, is not taken.
The full measurements are in [NOTES.md](NOTES.md) (*Cavity-aware placement*); whether the price in a roomy build is
right is an open question there.

## Testbench

`testbench.py` packs test jobs and checks every finished layout against every rule of the rule book, 1:1,
measured independently of the engine (gaps with FCL, orientations re-scored, fused area from the meshes). Its
parts keep the orientation of their files and are turned about Z only, as in the app:

```
python testbench.py --profile quick --random 4 --api        # parts, issue map, regions, single and mixed jobs, traps
                                                             #   (cavity nesting included), the app and its reports
python testbench.py --profile standard --random 8           # every part class and scenario
python knapsack_testparts.py -o testparts_out                 # generate the parametric test parts and check the analysis
python -m unittest discover -s test -p "test_*.py"          # the unit tests
```

It writes `report.html` (rule × status matrix with sources, issues by severity), `results.csv/json` and `jobs.csv`;
the exit code is 1 when a row is FAIL or ERROR. FAIL = a broken hard rule or a bug, ERROR = a check or a job
raised an exception, WARN = a rule not met but allowed by the settings, AMBIG = the guides do not decide (with the
conflict id), INFO = a measurement. See **[TESTBENCH.md](TESTBENCH.md)**.

Two more tools measure the packing itself. They are for development and not part of the app:

* `bench_seeds.py` packs built-in test jobs over several seeds, with the engine as it is and with single switches
  changed, and tabulates the differences. It packs as knapsack 7 does: every part upright in a fixed tilt, turned
  about Z only. The measurements of the cavity placement and of the optimizer in NOTES.md come from it
  (TESTBENCH.md, *The multi-seed bench*).
* `tools/bench_v7.py` is the release comparison: the same builds packed by knapsack 6.3 and by knapsack 7, to
  decide the settings that knapsack 7 fixes (NOTES.md, *Packing settings against knapsack 6.3*).

## Independent check

`python verify_step.py build.step 380 284 380 5` re-reads a packed STEP made of B-rep parts. It checks:

* the solid count
* validity
* box fit
* exact distances between neighbouring parts
