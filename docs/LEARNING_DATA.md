# knapsack learning data — the data platform

knapsack 5 is handed out to users who review the packing and flag bad runs. Their flagged runs and labels become
learning data on their computer at once, and — only with their consent, per submission — are sent to the knapsack team,
where a collection server merges them into one central learning store. This page is for the data scientist who
works with that store: what is in it (every table and field, with units), what each label means for training, the
Python dataset API, exports, merging stores, model plugins, evaluation and model cards, the command line, and how to
run the collection server behind HTTPS. The user-facing part (labelling, print feedback, the Model tab) is in
[LEARNING.md](../LEARNING.md); an example notebook that runs against a synthetic store is
[notebooks/learning_quickstart.ipynb](notebooks/learning_quickstart.ipynb).

Everything here lives in `knapsack_learn.py` (the dataset API, training, plugins, the command line),
`knapsack_share.py` (the opt-in client, standard library only) and `knapsack_collect.py` (the collection server and
the merge, standard library only). pandas and pyarrow are optional: without pandas a table is a list of dicts, without
pyarrow there is no Parquet export. The packer itself never needs any of it: it only logs a job and, when a model is
activated, reads its bounded multipliers.

## Contents

1. [The store](#1-the-store) — folders and files of a learning folder or a central store
2. [Labels and what they teach](#2-labels-and-what-they-teach) — the seven label kinds, adjustment trails, training pairs, the tier rule
3. [The dataset API](#3-the-dataset-api) — tables as DataFrames, exports, merge
4. [Tables](#4-tables) — every column with type, unit and meaning
5. [Model plugins, evaluation, model cards](#5-model-plugins-evaluation-model-cards)
6. [Command line](#6-command-line)
7. [Sharing (the user's side)](#7-sharing-the-users-side)
8. [The collection server](#8-the-collection-server) — run it, put it behind HTTPS, what it checks

## 1. The store

A store is a folder. The user's is `~/.knapsack/learning` (or `KNAPSACK_LEARN_DIR`, or the setting `learn_dir`); the
central store of the collection server has the same layout, so every function below works on both.

| path | content |
|---|---|
| `jobs/<id>.json` | one **job record** per packing job (or per "Label the current parts": a parts-only record). The id is the local time of logging and a hash with a random salt (two installs that log the same parts in the same second get different ids), e.g. `20261019-014854-ff03dd`. |
| `parts/<hash>.stl` | the part meshes of the job records, binary STL, stored once per content: `<hash>` is the first 16 hex digits of the SHA-1 of the file. These are the parts the users uploaded (the owner's statement: the learning set may use them; every user still consents before anything is sent). |
| `labels.jsonl` | the human labels, one JSON object per line, appended (section 2) — and the steps of the editors' adjustment trails (kind `adjustment`) |
| `models/<n>.json`, `models/<n>.card.json`, `model.json` | every trained model version, its model card, and the newest model |
| `active` | present: the packer may use `model.json` (`Settings.use_learned` "auto") |
| `install_id` | the random id of this install (32 hex digits), made when it first shares |
| `share.json`, `outbox/`, `sent/` | sharing settings, submissions waiting to be sent, receipts of sent ones (user side) |
| `submissions/<sha256>.json`, `incoming/` | receipts of accepted submissions, uploads in progress (central store) |
| `DEMO` | marks a synthetic store made by `demo_store` (never real prints) |

**A job record** (`knapsack_learn.job_record`, schema 4):

```
{"id", "schema": 4, "time", "name", "rulebook", "install" (central store only),
 "settings": {"box": [x, y, z] mm, "gap" mm, "quality" 0-1, "priority", "emphasis": {look, accuracy, mechanical} %,
              "material", "print_profile", "floor_mode", "run_time", "jump_1mm", "jump_5mm", "peak_x",
              "dense_wall" mm, "thin_wall_mm", "big_part_mm",            # the part analysis' thresholds (schema 4)
              "wall_xy", "wall_z", "wall_top" mm},                       # the clearances (schema 4)
 "learned": null | {"version", "orient": {term: m}, "build": {term: m}}    # the multipliers the job was packed with
 "parts": [{"key", "name", "mesh", "qty", "classes": [...], "dims": [x, y, z] mm, "quality",
            "weights": {term: w},                      # rule-book goal weights of the orientation terms
            "rules": {..., "faces": [{"role", "point", "normal", "crease_deg", "drift_deg", "face_ids"}]},
                                                       # the part's own requirements; schema 4 keeps the face roles
            "candidates": [{"i", "R": 3x3, "terms": {term: value}, "pen"}],
            "copies": [{"copy", "i", "lo": [x, y, z], "hi": [x, y, z], "R": 3x3, "t": [x, y, z]}]}],
 "build": {"requested", "placed", "height_mm", "density": {"used", "box", ...}, "J",
           "terms": {term: value},                     # raw build-score terms (objective.terms_raw)
           "tiers": {"J0", "J1", "soft_cap"}, "jumps": {...}, "relaxed": [part names]}}
```

Conventions:

* **Schemas**: 2 logged the rule-book weights and penalties and the L1 terms, 3 added every copy's `R` and `t`, 4 keeps
  the settings the part analysis reads (`dense_wall`, `thin_wall_mm`, `big_part_mm`) and the clearances, and the face
  roles in `rules.faces` (their `face_ids` index the faces of `parts/<mesh>.stl`, which keeps the face order). A
  rating of the stored mesh (the training box, the Label tab, `orient_edit` labels) then sees the part the packer
  rated. Older records read as they are: their analysis uses the default thresholds and walls, and a part that had face
  roles shows them only in its logged candidates' `faces` term (`knapsack_learn.faces_lost`).
* **Rule book versions**: `rulebook` names the version that scored the record. 6.0 applies one angle tolerance
  (`ANGLE_EPS` = 0.001°) at every limit and slices O-XSEC 0.002 mm off the round heights, so a face lying exactly at a
  limit no longer flips with the rounding of R; the same orientation can score slightly apart from 5.0 (mostly the
  stair-stepping and cross-section terms of faces that lie at a limit). Records and labels of both versions train
  together: an `orient_pair` uses the terms its record logged, an `orient_edit` the terms the server computed when it
  was saved - each pair compares two orientations scored by one version.
* **Coordinates** in mm. A copy is the stored mesh turned and moved: `box = R · v + t` for every vertex `v` of
  `parts/<mesh>.stl`; `lo` / `hi` are its bounding box in the build box (0 … X, 0 … Y, 0 … Z, Z up).
* **Rotations**: `R` is 3 x 3, part coordinates to box coordinates; row 3 of `R` is the part axis that points up. The
  Euler angles of the tables are scipy's `xyz` (extrinsic) in degrees, as in the report CSV:
  `Rotation.from_euler("xyz", [rx, ry, rz], degrees=True).as_matrix()` gives `R` back.
* **Weights, penalties and build terms are the rule book's**, without learned multipliers, even when the job was packed
  with a model (that one is recorded in `learned`): a model is never trained on its own output. For the build terms
  this holds for the orientation multipliers too: the `quality` term, J1 and J are computed with the rule-book penalty
  of every placed orientation (`knapsack_core.objective(learned=False)`, `rulebook_penalties`; the summary's
  `objective.terms_raw` and, with a model, `objective.tiers.J1_raw`); which copies count as relaxed stays the
  packer's.
* **Candidates**: the best orientations of the part with distinct rule-book terms (Z spins share their terms), the
  orientations of the placed copies, and (index `i >= 1000`) orientations the quality filter rejected that are worth
  labelling. `pen = Σ_k w_k · term_k + 3 · (faces + load + holes)`.
* **Orientation terms** (`knapsack_rules.ORIENT_TERMS`, learnable, each 0 = ideal to about 1):

  | term | rule | level | meaning |
  |---|---|---|---|
  | `stair` | O-STAIR | L2 | Stair-stepping on shallow surfaces |
  | `top` | O-CAPIL | L2 | Capillarity: small horizontal top areas |
  | `last` | O-LAST | L2 | Finish with a small area (abraded tops, sinks) |
  | `first` | O-FIRST | L2 | Start small |
  | `xsec` | O-XSEC | L2 | The part's own cross-section changes gradually |
  | `bleed` | O-BLEED | L2 | No big mass above a narrow base (thermal bleed) |
  | `height` | O-HEIGHT | L2 | Minimise the part's Z dimension |
  | `warp` | O-WARP | L2 | Flat & thin parts (warpage) |
  | `long` | O-LONG | L2 | Thin & long parts |
  | `longy` | O-LONGY | L2 | Long parts along Y |
  | `cyl` | O-HOLES | L2 | Holes, pins and cylinders vertical |
  | `smallup` | O-SMALL | L2 | Small features upside down |
  | `thinwall` | O-THINWALL | L2 | Thin walls not vertical |
  | `ribs` | O-RIBS | L2 | Ribs on large flat areas face down |
  | `hollow` | O-HOLLOW | L2 | Hollow enclosed parts not flat (hot spots) |
  | `dense` | O-DENSE | L2 | Dense parts at an angle |
  | `tiger` | O-TIGER | L2 | PA12S / PA12W: few planes facing front or rear |
  | `matsurf` | O-MATSURF | L2 | Material-specific horizontal faces |

  and the **L1 terms** (`L1_TERMS`, the user's explicit requirements, fixed weight 3, never learned): `faces` (U-FACE,
  face roles picked on the part), `load` (U-LOAD, main load axis in the XY plane), `holes` (U-HOLES, holes / threads
  critical).
* **Build-score terms** (`build.terms`, the uncompressed terms of J, rule-book weights; J units): `unplaced` (J0, 1000
  per copy that did not fit), `quality` (Σ part quality x orientation penalty, holds the L1 terms and the J1 units of
  relaxed copies), `height` (build height, scaled by scarcity), `jumps` (fused-area jumps, peaks, start and finish
  against the reference area, P-JUMPS), `homog` (P-HOMOG, uneven part volume over the floor), `center` (P-CENTER),
  `low` (P-LOW), `group` (U-GROUP: J1 units of grouped families and the rest of grouping). The engine compares layouts
  by (copies not placed, J) with `J = J0 + J1 + 150 r / (150 + r)` and `r` the sum of the soft terms. Learnable:
  `BUILD_TERMS` = height, jumps, homog, center, low.

## 2. Labels and what they teach

Every label has `id` (12 hex digits), `kind`, `job` (the job record it is about), `time` (ISO 8601, local), `schema`,
and in a central store `install`. Notes and comments are cut at 500 / 1000 characters; unknown tags are dropped.

| kind | given in | fields | teaches |
|---|---|---|---|
| `orient_pair` | Learning view, *Label orientations* | `part`, `mesh`, `ia`, `ib` (candidate indices), `Ra`, `Rb`, `winner` (`a`, `b`, `tie`, `both_bad`), `weights`, `terms_a`, `terms_b`, `defects`, `note` | a / b: one orientation pair (`tie`, `both_bad` teach nothing) |
| `print` | Learning view, *Print feedback* | `part`, `copy`, `ok`, `defects` (`DEFECTS`), `note` | within a part: a copy that printed well beats a copy in another orientation whose defects point to terms the two orientations differ in |
| `build` | Learning view, *Print feedback* | `rating` 1-5, `defects` (`BUILD_DEFECTS`), `note` | build pairs among printed builds of one install: the higher rating beats the lower |
| `run_flag` | Result step, *Rate / flag this run* | `rating` 1-5 or null, `reasons` (`FLAG_REASONS`: orientation, density, too_close, thermal, grouping, slow, other), `comment`, `private` (true: saved while the dialog offered sharing, without consent - never sent) | build pairs among the rated runs of one install (not mixed with printed builds: the scales differ); runs flagged for a bad orientation have their orientation pairs offered for labelling first |
| `layout_edit` | Result step *Edit layout* (`source` "result") or a training box of the Learning view (`source` "training") | `original`, `edited` (`{"parts": [{"name", "template", "rx_deg", "ry_deg", "rz_deg", "tx", "ty", "tz", ...}], "objective": {"J", "terms", "terms_raw", "tiers"}}`), `moves`, `n_moves`, `note` | one build pair: the edited layout beats the packer's (the newest edit of a job and source; an edit without moves withdraws the earlier ones) |
| `orient_edit` | Learning view *Label orientations* (*this orientation is better*, `source` "label"), a training box save (`source` "training") or the Result step's *Save layout* (`source` "result"; the save's *store the turned parts as orientation labels* box, on by default) - one label per part turned beyond a Z spin | `part`, `mesh`, `copy` (null in the Label tab), `source`, `winner` (`to`: the new orientation is better, `from`, `tie`), `R_from`, `R_to`, `weights`, `terms_from`, `terms_to`, `pen_from`, `pen_to`, `d`, `learnable`, `why` (when not learnable for another reason than `d`), `defects`, `note` | one orientation pair: `to` against `from` (`tie` and a difference `d` < 0.05 teach nothing; `learnable` says which); a saved layout's labels count while that save is the newest of its job and source |
| `adjustment` | every validation of an editor - a training box (`source` "training") or the Result step's *Edit layout* (`source` "result", only for a run in the learning data) - whose layout is valid and differs from the session's step before; recorded as the user works, saved or not | `session` (one per editor opening), `step` (0 = the layout the editor opened with), `resets` (the editor's count of resets in the session so far), `keep`, `add`, `move` (the moves list after the step: the first `keep` moves of the step before, then `add`, then `move` - the step's own move, `{op, part, d / deg / axis / R}`; step 0, and a step after one that was not written, store their whole list as `add` and no `move`), `n_moves`, `objective` (`{"J", "tiers", "terms_raw"}` of the layout after the step), `turn` (a turn beyond a Z spin: `part`, `mesh`, `copy`, `R_from`, `R_to`, `weights`, `terms_from`, `terms_to`, `pen_from`, `pen_to`, `d`, `learnable`, `why` - rated on the server as an `orient_edit` label is) | a step that adds a move: a build pair (and for a turn an orientation pair) between the layouts before and after it, judged against the session's final state - kept: after beats before (weight 0.5), taken back: before beats after (0.25); see *Adjustment trails* |

The newest rating of a job counts (a run rated again counts once; a later flag without a rating keeps the earlier
rating), and so does the newest layout edit of a job and source: a run edited and saved again counts once, and saving
the packed layout again in the Result step (*Save* with no moves after a saved edit) stores a `layout_edit` without
moves that withdraws the earlier edits (it forms no pair). The orientation labels of a saved layout follow their save
(`_orient_edits`): a save stores its `layout_edit` first and then one `orient_edit` per part it turned, so a later
save of the same job and source replaces them (a part still turned gets a new label) and saving the packed layout
again withdraws them; a Label-tab turn saved twice counts once. Labels are written by `label_pair`, `label_print`,
`label_build`, `flag_run(store, job_id, rating=None, reasons=(), comment="")`,
`label_layout_edit(store, job_id, original, edited, moves, note="", source="result")` and
`label_orient_edit(store, job_id, part_key, R_from, R_to, winner="to", copy=None, source="label", note="", seen=None)`; each
checks its input and returns the label id. `label_orient_edit` never takes terms from the caller: it rates both
rotations again on the server from the stored mesh, the record's rules and settings and the rule-book weights
(`orient_ratings`, the template of the training box and of the app's `/api/learn/rate`) - not from the logged
candidates, whose terms come from the original file (a STEP part's holes from its B-rep). It stores the label as not
learnable (`why`) when its fixed L1 offset is not the one the user saw: a record of schema < 4 lost the part's face
roles, or the caller passes `seen` - the terms the server showed the user (the Result step rates the job's own
template) - and an L1 term differs by more than 0.02. Otherwise a face role that decided the user's choice would be
explained by the learnable multipliers.

**Adjustment trails** (knapsack 6.2; the owner: "learn from every adjustment made in the sand box"). Until 6.1
only a saved edit taught anything; every single adjustment, every adjustment taken back, and an edit closed without
saving were lost. Now each validation of an editor whose layout is valid and differs from the session's last recorded
one appends one `adjustment` label (`adjustment_plan` + `record_adjustment`; the app plans the step at once and a
worker thread rates a turn and writes it, so the editor never waits). The client sends a session id per editor
opening, its request number (an older request answered late is not recorded) and its count of resets (reset to the
packed layout, discard to the saved one); without them the app derives a session per editor and job that ends after
30 idle minutes. A turn beyond a Z spin is rated when it is any move of the step (a turn that collides is recorded
only with the shift that frees the part); a turn that cannot be rated is logged and the step recorded without it, and
a step the worker could not write makes the session's next step store its whole moves list, so the trail stays
whole. At most `ADJ_CAP` = 300 steps per session and
`ADJ_STORE_CAP` = 10 000 per store are recorded; a step keeps no mesh and no layout, only the moves as a difference to
the step before and the small objective (about 0.4 kB, 1.5 kB with a turn). **Where they live:** in `labels.jsonl`
as their own kind, so the export zip, `merge_stores` (deduplicated by id, with provenance; the collector checks every field and that a
turn's part is in its job) and the dataset (`labels`, `adjustments` and `pairs` tables) carry them with no code of
their own, and their order against the saved `layout_edit` labels is the file's order. They are never shared:
`knapsack_share` leaves the kind out of every submission (Result step and training box alike). Other readers of
labels skip them by kind (`Store.labels(kind)` does not even parse them).

Training (`_adjustments`): the steps of a session are put back in order and their moves lists rebuilt. A **reset**
ends a segment: the moves before it are judged against the state just before it, never all counted as taken back. A
step follows a reset when its `resets` count is higher than the step before's and it does not still hold all the
moves of the step before (steps recorded without the count: the moves back to none from two or more); a reset whose
next step is back at the layout before it (undone) ends nothing. Two undos across an invalid layout are therefore
taken back, not a reset. A step that **adds a move** (it appends or changes one, and its layout - the parts' poses,
shifts to 0.01 mm, rotations to 1e-3 - was not seen before in its segment: an undo, a redo, a turn and its opposite
or a repeated layout teaches nothing new) gives a pair between the layout before it and after it, judged against the
segment's **final state** - the state before the reset that ends it, or for the last segment the session's last
recorded state, or the newest `layout_edit` of the job and source saved after the session's last step and before
another session of that job and editor recorded a step (later in the file; the packed layout saved again therefore
takes the moves back; a save from a later opening is not this session's). Over the parts the step
moved, the distance to the final state counts the parts' shifts in mm and a turn as 1000 mm (`ADJ_TURN_MM`): nearer
the layout after the step - the move is still there, **kept**: after beats before; nearer the one before - it was
**taken back**: before beats after; neither: no pair (`open`). The pairs are made as their siblings: a build pair
over `BUILD_TERMS` between the two steps' objectives (the same J0 and J1 only, the other terms as offset; group = the
job) and, for a step with a rated turn, an orientation pair as an `orient_edit` gives (ORIENT_TERMS with the part's
weights, L1 terms as offset; group = the part's mesh; a kept turn: `to` beats `from`, y = 1; one taken back: y = 0).
The fit has no row weights, so x and the offset of an adjustment pair are scaled by `ADJ_W` = 0.5 (kept) or
`ADJ_UNDO_W` = 0.25 (taken back), as the leverage cap scales a pair: the pair still says which side is better, but
pulls less than a saved `layout_edit`, which stays a full-weight pair; the leverage cap is taken from the full-weight
pairs only (many small steps would lower it and cut the weight of the rated builds), and applied to every pair. A
session with adjustment build pairs counts as one unit towards `MIN_BUILDS` (as a layout edit counts once),
adjustment turns as orientation pairs towards `MIN_PAIRS`; cross-validation never splits a session's pairs into
training and test folds. A store without trails trains exactly as before (a unit test pins 6.1's numbers).

**Training pairs** (the `pairs` table, `TrainingData`): every pair says "a is better than b" (`y` = 1; an orientation
label can also say b: `y` = 0) as features `x` and a fixed offset `o`. The score difference with multipliers `m`
(1 = the rule book) is `s = x · m + o`; `s > 0` means the model scores a better.

* orientation pairs, features over `ORIENT_TERMS`: `x_k = w_k (term_b,k − term_a,k)`, `o = 3 Σ_L1 (term_b − term_a)`,
  with the weights and the two candidates' terms of the label's job record (the copies in the label only when the
  record is gone); an `orient_edit` label gives the same pair with a = `to`, b = `from` and the terms the server
  stored in the label (no candidate has them), with the record's weights; an adjustment's turn the same pair from its
  `turn` (y = 0 when it was taken back), x and o x 0.5 / 0.25;
* build pairs, features over `BUILD_TERMS`: `x_k = term_b,k − term_a,k` (raw build terms), `o` = the difference of the
  other terms of J (unscaled); an adjustment pair between the layouts before and after a step, x and o x 0.5 (kept) /
  0.25 (taken back) - the `weight` column of the `pairs` table.

**Rated layouts pair within one install**: a central store holds many users, whose rating scales differ, so a rated
build or run forms pairs only with rated ones of the same install, each with the next `RATED_WINDOW` = 32 of its kind
in time (job ids start with the time). N rated layouts give at most 32 N pairs instead of N² / 2; up to 33 of them
still pair every one with every other. Only the `pairs` table builds the pairs (the other tables never do).

**The tier rule**: two layouts form a build pair only when they have the same J0 and J1. The engine ranks builds by J0
first, then J1, and only then by the soft block, so between builds that differ in a part or a requirement unit the
learnable soft terms decide nothing — such a pair would teach them something wrong. Pairs without a learnable
difference (`d` < 0.05) are left out too, and so are pairs whose features or offset are not finite numbers.

**What is never learned** (`NEVER_LEARNED`): the L0 hard constraints (box, gaps, detangling) and the cost of a part
that does not fit (J0); the L1 part requirements (face roles, load axis, holes critical, grouping, the orientation lock,
the J1 units); the orientation-quality and grouping terms of J. A model only yields multipliers of the learnable
terms, each within 0.5-2x (`BOUNDS`).

## 3. The dataset API

```python
import knapsack_learn as kl

ds = kl.dataset("~/.knapsack/learning")          # or a Store, or the central store's folder
ds.counts()                                       # {"jobs": 412, "parts": 1310, "candidates": 9822, ...}
jobs = ds.table("jobs")                           # a pandas DataFrame when pandas is installed, else a list of dicts
cand = ds.table("candidates", as_frame=False)     # always a list of dicts
ds.export("out/", "parquet")                      # out/<table>.parquet + out/schema.json (csv, jsonl, parquet)
kl.export_tables(store, "out/", "csv", ["jobs", "flags"])
kl.merge_stores("central/", "install_a/", "submission.zip", "learning_export.zip")
kl.schema_markdown()                              # the column documentation below, as Markdown
kl.TABLE_DOC["copies"]                            # [(column, type, unit, meaning), ...]
```

Every function takes a `Store` or a folder (`kl.as_store`). A `Dataset` reads the store once; make a new one after new
jobs or labels. Columns come in the documented order;
`<term>` columns repeat for every term of the list the meaning names. Types: `str`, `int`, `float`, `bool`; a missing
value is `None` / NaN. A Parquet export has exactly these types (string, int64, double, bool), also for a column that is
missing in every row, so the exports of several installs or dates read as one dataset (`pyarrow.dataset`); an integer
beyond 64 bits is exported as missing. `schema.json` of an export holds the same documentation as the tables below.

**Merge** (`merge_stores`, `knapsack_collect.merge`): sources are learning folders, exported zips
(`knapsack_learn.py export`) or submission zips. Parts are deduplicated by content hash (their file name), jobs and
labels by id; a job id that exists with other content keeps the first record (`jobs_conflict`), and the source's labels
about that id are skipped (they are about the source's record, `labels_foreign_job`); a label whose job is in neither
store is skipped (`labels_unknown_job`). Every merged job and label carries the install id it came from (`install`):
the source's `install_id` file or manifest, `--install`, else a new random id per source. A submission zip (a source
with a manifest) is merged by the collection server's rules: every record takes the manifest's install id, whatever it
claims, and its labels may only be about jobs of that install; in other sources a label that names its install must
name its job's (`labels_foreign_job` otherwise). Every record is checked as on the collection server; bad ones are
skipped and reported (`--strict` refuses the whole source).

## 4. Tables

Generated from `knapsack_learn.TABLE_DOC` (`python knapsack_learn.py schema`); a unit test keeps this section and the
code in step.

<!-- schema:begin -->
### jobs

| column | type | unit | meaning |
|---|---|---|---|
| `job_id` | str |  | id of the job record (jobs/&lt;id&gt;.json): local time of logging + a random hash |
| `time` | str | ISO 8601 local time | when the job was logged |
| `name` | str |  | job name (the output name; 'parts' for a parts-only record) |
| `install` | str |  | random id of the install the record came from ('' = this computer; set by merge) |
| `schema` | int |  | schema version of the record (SCHEMA) |
| `rulebook` | str |  | rule book version that scored it |
| `parts_only` | bool |  | a record of 'Label the current parts': candidates only, nothing packed |
| `box_x_mm` | float | mm | build box X |
| `box_y_mm` | float | mm | build box Y |
| `box_z_mm` | float | mm | build box Z (build height) |
| `gap_mm` | float | mm | minimum gap between parts |
| `quality` | float | 0-1 | quality slider (0 = most parts, 1 = best orientation) |
| `priority` | str |  | goal preset (balanced, look, accuracy, mechanical, custom) |
| `emphasis_look` | float | % | custom goal mix: look &amp; feel |
| `emphasis_accuracy` | float | % | custom goal mix: accuracy |
| `emphasis_mechanical` | float | % | custom goal mix: mechanical |
| `material` | str |  | material (PA12, PA12S, PA12W, PA12GB, PA12FR, TPU) |
| `print_profile` | str |  | print profile (balanced, standard, fast) |
| `floor_mode` | str |  | floor first: auto, always, off |
| `run_time` | str |  | run time preset: normal, quick |
| `jump_1mm` | float | share | fused-area jump limit within 1 mm (setting) |
| `jump_5mm` | float | share | fused-area jump limit within 5 mm (setting) |
| `peak_x` | float | x reference area | peak limit (setting) |
| `dense_wall_mm` | float | mm | dense part: walls thicker than this (setting; schema &gt;= 4, else None) |
| `thin_wall_mm` | float | mm | thin wall / small feature limit (setting; schema &gt;= 4) |
| `big_part_mm` | float | mm | big part: longest dimension above this (setting; schema &gt;= 4) |
| `wall_xy_mm` | float | mm | clearance to the side walls (setting; schema &gt;= 4) |
| `wall_z_mm` | float | mm | clearance to the floor (setting; schema &gt;= 4) |
| `wall_top_mm` | float | mm | clearance below the top (setting; schema &gt;= 4) |
| `requested` | int | copies | copies asked for |
| `placed` | int | copies | copies placed |
| `height_mm` | float | mm | used build height |
| `density_used` | float | share | part volume / (box floor x used height) |
| `density_box` | float | share | part volume / box volume |
| `J` | float | J units | build score of the layout (rule-book weights, lower is better) |
| `J0` | float | J units | J0 tier: 1000 per copy that did not fit |
| `J1` | float | J units | J1 tier: part-requirement units (200 / 500) |
| `soft_cap` | float | J units | the soft block's cap (Js = cap r / (cap + r)) |
| `term_<k>` | float | J units | raw build-score term k (objective.terms_raw: uncompressed, rule-book weights), for every term the record holds: unplaced, quality, height, jumps, homog, center, low, group |
| `jump_max_1mm` | float | share | largest interior fused-area change within 1 mm |
| `jump_max_5mm` | float | share | largest interior fused-area change within 5 mm |
| `peak_max` | float | x reference area | largest fused area per layer |
| `onset_max` | float | x reference area | largest fused area in the first 3 mm |
| `finish_max` | float | x reference area | largest fused area in the last 3 mm |
| `area_ref_cm2` | float | cm² | reference area: part volume / compact height |
| `jump_cost` | float | J units | raw thermal cost of the fused-area profile |
| `jumps_ok` | bool |  | within the fused-area limits |
| `relaxed_parts` | int | parts | parts with copies in a relaxed orientation |
| `learned_version` | int |  | model version the job was packed with (None = the rule book) |
| `n_parts` | int | parts | part types in the record |
| `n_copies` | int | copies | copies placed (records) |
| `n_labels` | int | labels | labels of the job (every kind but the adjustment steps) |
| `n_adjustments` | int | steps | adjustment steps of the job (the editors' trails, step 0 of a session included) |
| `flagged` | bool |  | the run has a run_flag label |
| `flag_rating` | int | 1-5 | newest rating of the run in the Result step (run_flag) |
| `print_rating` | int | 1-5 | newest rating of the printed build (print feedback) |

### parts

| column | type | unit | meaning |
|---|---|---|---|
| `job_id` | str |  | job record |
| `install` | str |  | provenance (see jobs) |
| `part` | str |  | part key in the job (the app's part id or the name) |
| `name` | str |  | part name |
| `mesh` | str |  | SHA-1 prefix of the mesh file parts/&lt;mesh&gt;.stl |
| `mesh_stored` | bool |  | the mesh file is in the store |
| `qty` | int | copies | copies asked for |
| `classes` | str |  | part classes, space separated (plate, long_thin, dense, hollow, ...) |
| `dim_x_mm` | float | mm | size as imported, X |
| `dim_y_mm` | float | mm | size as imported, Y |
| `dim_z_mm` | float | mm | size as imported, Z |
| `quality` | float | 0-1 | quality used for the part |
| `rules` | str | JSON | the part's own rules; a face role's face ids are replaced by their count (n_face_ids). Schema &lt; 4: the face roles are left out |
| `face_roles` | str |  | the roles of its face regions (U-FACE), space separated (schema &gt;= 4) |
| `n_candidates` | int |  | candidate orientations logged |
| `n_copies` | int | copies | copies placed |
| `w_<term>` | float |  | rule-book goal weight of orientation term &lt;term&gt;, for every term of ORIENT_TERMS |

### candidates

| column | type | unit | meaning |
|---|---|---|---|
| `job_id` | str |  | job record |
| `install` | str |  | provenance |
| `part` | str |  | part key |
| `mesh` | str |  | mesh hash |
| `i` | int |  | candidate index (&gt;= 1000: an orientation the quality filter rejected, for labelling) |
| `rejected` | bool |  | i &gt;= 1000 |
| `pen` | float | penalty | rule-book penalty: sum of w_&lt;term&gt; x t_&lt;term&gt; + 3 x the L1 terms |
| `best` | bool |  | the part's lowest-penalty candidate |
| `up_x` | float |  | the part axis that points up (+Z of the box) in this orientation, X (row 3 of R) |
| `up_y` | float |  | ... Y |
| `up_z` | float |  | ... Z |
| `R` | str | JSON 3x3 | rotation, part coordinates -&gt; box coordinates |
| `n_copies` | int | copies | copies placed in this candidate |
| `t_<term>` | float | 0 .. ~1 | rule-book term value, for every term of ORIENT_TERMS and L1_TERMS |

### copies

| column | type | unit | meaning |
|---|---|---|---|
| `job_id` | str |  | job record |
| `install` | str |  | provenance |
| `part` | str |  | part key |
| `mesh` | str |  | mesh hash |
| `copy` | int |  | copy number (as in the STEP / 3MF names) |
| `copy_name` | str |  | &lt;part name&gt;_&lt;copy&gt; |
| `i` | int |  | candidate orientation of the copy |
| `pen` | float | penalty | rule-book penalty of that candidate |
| `lo_x` | float | mm | bounding box minimum, box coordinates |
| `lo_y` | float | mm | ... |
| `lo_z` | float | mm | ... (height of the copy's bottom) |
| `hi_x` | float | mm | bounding box maximum |
| `hi_y` | float | mm | ... |
| `hi_z` | float | mm | ... |
| `tx` | float | mm | translation of the copy (schema &gt;= 3; box = R x mesh + t) |
| `ty` | float | mm | ... |
| `tz` | float | mm | ... |
| `rx_deg` | float | deg | rotation as xyz Euler angles (as in the report CSV) |
| `ry_deg` | float | deg | ... |
| `rz_deg` | float | deg | ... |
| `R` | str | JSON 3x3 | rotation (schema &gt;= 3: of the copy; schema 2: of its candidate) |
| `loose` | bool |  | the packer loosened the copy's orientation for the build (knapsack 6.1, LOOSEN) |
| `loose_mult` | float |  | a loosened copy's price factor when not 1 (a flat part tilted 30 / 60 deg: 2; knapsack 6.2) |

### labels

| column | type | unit | meaning |
|---|---|---|---|
| `label_id` | str |  | label id |
| `kind` | str |  | orient_pair, print, build, run_flag, layout_edit, orient_edit, adjustment |
| `time` | str | ISO 8601 | when it was given |
| `job_id` | str |  | the job it is about |
| `install` | str |  | provenance |
| `schema` | int |  | schema when it was written |
| `part` | str |  | part key (orient_pair, print, orient_edit) |
| `copy` | int |  | copy number (print; orient_edit: the copy that was turned, None in the Label tab) |
| `winner` | str |  | orient_pair: a, b, tie, both_bad; orient_edit: to, from, tie |
| `rating` | int | 1-5 | build / run_flag rating |
| `ok` | bool |  | print: the copy printed well |
| `defects` | str |  | defect tags, space separated (DEFECTS, BUILD_DEFECTS) |
| `reasons` | str |  | run_flag reasons, space separated (FLAG_REASONS) |
| `source` | str |  | layout_edit, adjustment: result or training; orient_edit: label, training or result |
| `n_moves` | int |  | layout_edit: moves; adjustment: moves after the step |
| `note` | str |  | note or comment |
| `data` | str | JSON | the whole label |

### orient_edits

| column | type | unit | meaning |
|---|---|---|---|
| `label_id` | str |  | orient_edit label: a part turned by hand, 'to' (the new orientation) against 'from' |
| `time` | str | ISO 8601 | when |
| `job_id` | str |  | job |
| `install` | str |  | provenance |
| `part` | str |  | part key |
| `mesh` | str |  | mesh hash |
| `copy` | int |  | the copy that was turned (None: the Label tab) |
| `source` | str |  | label (Label tab), training (training box) or result (Result step) |
| `winner` | str |  | to (the user's orientation is better), from, tie |
| `pen_from` | float | penalty | rule-book penalty before the turn, rated again from the stored mesh |
| `pen_to` | float | penalty | rule-book penalty after the turn (the same template and settings) |
| `d` | float |  | sum of \|learnable term differences\| |
| `pair` | bool |  | a training pair: winner to / from, d &gt;= MIN_DIFF (0.05), learnable, and it counts - a Label-tab turn once (its newest label), a saved layout's turn while that save is the newest of its job and source (a later save, or the packed layout saved again, replaces it) |
| `why` | str |  | why a label with a term difference is not learnable (the face roles / L1 terms it was rated with are not the ones the user saw); '' = none |
| `up_from_x` | float |  | the part axis that points up before the turn, X (row 3 of R_from) |
| `up_from_y` | float |  | ... |
| `up_from_z` | float |  | ... |
| `up_to_x` | float |  | the part axis that points up after the turn, X (row 3 of R_to) |
| `up_to_y` | float |  | ... |
| `up_to_z` | float |  | ... |
| `R_from` | str | JSON 3x3 | rotation before the turn, part coordinates -&gt; box coordinates |
| `R_to` | str | JSON 3x3 | rotation after the turn |
| `note` | str |  | the user's note |
| `tf_<term>` | float | 0 .. ~1 | term before the turn, for every term of ORIENT_TERMS and L1_TERMS |
| `tt_<term>` | float | 0 .. ~1 | term after the turn, for every term of ORIENT_TERMS and L1_TERMS |

### pairs

| column | type | unit | meaning |
|---|---|---|---|
| `model` | str |  | orient (orientation multipliers) or build (build-score multipliers) |
| `source` | str |  | the label kind behind the pair: orient_pair, print, orient_edit, build, run_flag, layout_edit, adjustment |
| `label_id` | str |  | label id(s), space separated |
| `job_a` | str |  | job of the better side |
| `job_b` | str |  | job of the worse side |
| `part` | str |  | part key (orientation pairs) |
| `group` | str |  | cross-validation group (orientation pairs: the part's mesh; build pairs: the jobs linked by build pairs, named by the smallest job id - a job is in one group only) |
| `y` | float |  | 1 = a is better (orientation labels can say b: 0) |
| `offset` | float |  | fixed part of the score difference (L1 terms, unscaled J terms) |
| `d` | float |  | sum of \|term differences\| |
| `weight` | float |  | the factor x and the offset are scaled by: 1, an adjustment pair ADJ_W (0.5, kept) or ADJ_UNDO_W (0.25, taken back) |
| `xo_<term>` | float |  | orientation pairs: w_k (term_b,k - term_a,k), for every term of ORIENT_TERMS |
| `xb_<term>` | float | J units | build pairs: term_b,k - term_a,k, for every term of BUILD_TERMS |

### flags

| column | type | unit | meaning |
|---|---|---|---|
| `label_id` | str |  | run_flag label |
| `time` | str | ISO 8601 | when |
| `job_id` | str |  | job |
| `install` | str |  | provenance |
| `rating` | int | 1-5 | rating (None = flagged without one) |
| `reasons` | str |  | reasons, space separated |
| `reason_<r>` | bool |  | the flag names reason &lt;r&gt;, for every reason of FLAG_REASONS |
| `comment` | str |  | the user's comment |
| `n_edits` | int |  | layout edits of the job |
| `placed` | int | copies | copies placed in the run |
| `requested` | int | copies | copies asked for |
| `height_mm` | float | mm | used height of the run |

### edits

| column | type | unit | meaning |
|---|---|---|---|
| `label_id` | str |  | layout_edit label |
| `time` | str | ISO 8601 | when |
| `job_id` | str |  | job |
| `install` | str |  | provenance |
| `source` | str |  | result (Result step) or training (training box) |
| `n_moves` | int |  | moves of the edit |
| `n_parts` | int | copies | copies in the edited layout |
| `note` | str |  | the user's note |
| `J_orig` | float | J units | J of the packer's layout |
| `J_edit` | float | J units | J of the edited layout |
| `dJ` | float | J units | J_edit - J_orig |
| `J0_orig` | float | J units | J0 of the packer's layout |
| `J0_edit` | float | J units | J0 edited |
| `J1_orig` | float | J units | J1 of the packer's layout |
| `J1_edit` | float | J units | J1 edited |
| `pair` | bool |  | a build pair in training: the newest edit of its job and source (a later one, or a reset without moves, replaces it), raw terms, the same J0 and J1, a difference in BUILD_TERMS |
| `dterm_<k>` | float | J units | raw build-score term k, edited - original (objective.terms_raw) |

### adjustments

| column | type | unit | meaning |
|---|---|---|---|
| `label_id` | str |  | adjustment label: one step of an editor session's trail (a validated, valid layout that differs from the session's step before) |
| `time` | str | ISO 8601 | when |
| `job_id` | str |  | job |
| `install` | str |  | provenance |
| `source` | str |  | result (Result step) or training (training box) |
| `session` | str |  | the editor opening the step belongs to |
| `step` | int |  | step number in the session (0 = the layout the editor opened with, not an adjustment) |
| `n_moves` | int |  | moves from the packed layout after the step |
| `keep` | int |  | moves of the step before kept by this one: the moves after it are those, then add, then the move |
| `op` | str |  | the step's move: move, rotate or orient ('' = the step only took moves back, or it is step 0 or follows a step that was not recorded: it stores its whole moves list, no move of its own) |
| `part` | str |  | the copy (or the small-parts cage) of the move |
| `dx` | float | mm | move: shift X (the editor merges a part's consecutive shifts into one move: the shift so far) |
| `dy` | float | mm | move: shift Y |
| `dz` | float | mm | move: shift Z |
| `axis` | str |  | rotate: the axis x, y or z |
| `deg` | float | deg | rotate: the angle |
| `J` | float | J units | J of the layout after the step |
| `J0` | float | J units | J0 after the step |
| `J1` | float | J units | J1 after the step |
| `resets` | int |  | the editor's count of resets (to the packed layout, or discard to the saved one) in the session so far (None: not sent) |
| `reset` | bool |  | the step follows a reset (resets went up and the step does not hold all the moves of the step before; without the count: the moves went back to none from two or more), not undone at the next step: a new segment starts |
| `judged` | str |  | kept (the final state is nearer the layout after the step: it beats the one before), undone (taken back: the layout before beats it), open (neither), '' (no step that adds a move: the opening layout, an undo / redo, a reset, a repeated layout, a trail that cannot be rebuilt) |
| `build_pair` | bool |  | a build pair in training (judged, raw terms, the same J0 and J1, a difference in BUILD_TERMS) |
| `turned` | bool |  | the step turned a part beyond a Z spin (rated as an orient_edit label: turn_*) |
| `turn_part` | str |  | part key of the turned part |
| `turn_pen_from` | float | penalty | rule-book penalty before the turn (the stored mesh) |
| `turn_pen_to` | float | penalty | rule-book penalty after the turn |
| `turn_d` | float |  | sum of \|learnable term differences\| of the turn |
| `turn_learnable` | bool |  | the turn's learnable flag (as an orient_edit label's) |
| `turn_pair` | bool |  | an orientation pair in training |
| `term_<k>` | float | J units | raw build-score term k after the step (objective.terms_raw) |
<!-- schema:end -->

## 5. Model plugins, evaluation, model cards

A model is a **plugin**: a class with `fit(data)` and `predict(data=None)`. `fit` gets a `TrainingData` (the training
pairs per kind, `data.arrays("orient")` → `(X, y, o)` as numpy arrays, `data.terms["orient"]` the term names,
`data.sources(kind)`, `data.groups(kind)`, `data.store` for more features via `kl.dataset(data.store)`) and returns
self; `predict` returns the multipliers `{"orient": {term: m}, "build": {term: m}}` (terms left out stay 1; Python
or numpy numbers). The framework keeps only learnable terms, finite and within `BOUNDS` (`kl.bounded`), so a plugin can
never switch a rule off or touch an L0 / L1 term — and the packer reads nothing but these multipliers; `train` logs a
warning for a learnable term whose predicted value is no number. `BradleyTerryModel` is the default
(the Bradley-Terry / logistic fit: first one scale with every multiplier 1, then the log multipliers with an L2 pull
towards the rule book; a pair whose largest `|x_k|` exceeds twice the 90th percentile of the full-weight pairs' (all
but the adjustment pairs) is scaled down to that, `x` and `o` together - `LEVERAGE` -, so that no single label outweighs the rest: in a logistic fit a pair pulls
with `|x|`); `RuleBookModel` (every multiplier 1) is the baseline.

```python
import numpy as np
import knapsack_learn as kl

class SignMean(kl.LearnModel):
    """multiplier per term = exp(step x the mean signed direction in which the labels push the term)"""
    name, version = "sign_mean", "1"

    def __init__(self, step=0.6):
        super().__init__(step=step)
        self.m = {}

    def fit(self, data):
        for kind in data.KINDS:                                   # "orient", "build"
            if data.n(kind):
                X, y, o = data.arrays(kind)
                t = np.where(y > 0.5, 1.0, -1.0)                  # +1: a is better
                g = (X * t[:, None]).mean(0) / (np.abs(X).mean(0) + 1e-9)
                self.m[kind] = {k: float(np.exp(self.params["step"] * v)) for k, v in zip(data.terms[kind], g)
                                if abs(v) > 1e-9}
        return self

    def predict(self, data=None):
        return {k: dict(v) for k, v in self.m.items()}

kl.register_model(SignMean)                    # train(model="sign_mean"), --model sign_mean
kl.evaluate(store, SignMean)                   # agreement of the plugin vs the plain rule book
m = kl.train(store, model=SignMean)            # a new model version with its model card
kl.as_store(store).set_active(True)            # the packer uses it (Settings.use_learned "auto")
```

From the command line a plugin is `--model module:Class` (imported from `sys.path`: your own code — never anything
from a store or a submission).

**train** (`kl.train(store, log=print, model=None)`) fits the orientation multipliers from `MIN_PAIRS` = 20 pairs and the
build multipliers from `MIN_BUILDS` = 8 rated builds, rated runs, layout-edit pairs and editor sessions with adjustment
pairs (a session counts once); below both it trains nothing.
Each model is saved as the next version `models/<n>.json` (and `model.json`) with `orient`, `build`, `data` (counts per
source), `metrics`, `evaluation` and `plugin` (`name`, `version`, `cls`, `params`, `info`).

**evaluate** (`kl.evaluate(store, model=None, folds=5, seed=0)`) per kind (`orient`, `build`): `n` pairs,
`agreement_rulebook` (share of pairs in which the better side also scores better with every multiplier 1),
`agreement_fit` (the plugin fitted on all pairs), `agreement_cv` (cross-validated from 30 pairs; folds by group — a
part's pairs stay together, and so do the build pairs of the jobs linked by build pairs, so no job of a test fold is in
a training fold; in practice a group is one install's rated layouts or one job's edits — or by pair when there are
fewer groups than folds, the pairs of the adjustment trails still in their group: `grouped_by` says which; no fold
to test them against: no `agreement_cv`), `by_source` and the bounded `multipliers`. Agreement is measured with the bounded multipliers, as the packer would use them; a tie counts
as a miss.

**The model card** (`models/<n>.card.json`, `store.card(n)`, `python knapsack_learn.py card N`): the plugin, the rule
book version, the data it learned from (jobs, installs, labels per kind, time range, training pairs per source), the
evaluation, the multipliers, the intended use, what it may never change (`NEVER_LEARNED`) and its limitations.
`import_model(store, path)` takes a model trained elsewhere (e.g. on the central store) over as a new version of a
user's store — only its bounded learnable multipliers.

## 6. Command line

```
python knapsack_learn.py [--dir DIR] COMMAND        (--dir also after the command; default the user's folder)
  status                          counts, folder, active model
  train [--model NAME|module:Class]
  activate on|off                 let the packer use the newest model
  pairs [N]                       the next orientation pairs worth labelling
  export FILE.zip                 the whole learning folder (without the sharing settings and queue)
  tables                          row counts of the tables
  export-tables OUT [--format csv|jsonl|parquet] [--tables jobs,flags]
  schema [--tables ...]           the column documentation (Markdown)
  merge SRC... [--install ID]     merge folders / exported zips / submission zips into --dir
  evaluate [--model ...] [--folds 5] [--seed 0]
  card [VERSION]  |  models  |  import-model FILE
  flag JOB [--rating N] [--reason R ...] [--comment TEXT]
  share status|config|on|off|send|retry|clear [JOBS...] [--url URL --token TOKEN] [--all] [--yes]
  demo OUT [--seed N] [--overwrite]   a synthetic store (labels drawn from a hidden truth; not real prints)

python knapsack_collect.py token | serve ... | merge SRC... --dir CENTRAL [--install ID] [--strict] | status --dir CENTRAL
```

## 7. Sharing (the user's side)

Sharing is **off by default** and needs two things: a collection server set up for the install, and the user's
consent for each submission.

* **Setting** `share_url` + `share_token`, the first source that sets a URL wins: the environment variables
  `KNAPSACK_SHARE_URL` / `KNAPSACK_SHARE_TOKEN` (the app's `--share-url` / `--share-token` set them for its session);
  the learning folder's `share.json` (`python knapsack_learn.py share config --url https://… --token …`); a
  `knapsack_share.json` next to `knapsack_share.py` (`{"share_url": …, "share_token": …}` — put it into the build you
  hand out). `share.json` `{"enabled": false}` (`share off`) switches sharing off whatever the others say. The URL must
  be `https://` (plain http only for 127.0.0.1 / localhost); `/submit` is appended.
* **Consent**: the Rate / flag dialog of the Result step shows the consent box only when sharing is set up. It says
  plainly what is sent (`knapsack_share.WHAT_IS_SENT`): the part geometry and names, the job's name and settings, the
  layout with the build figures, the user's labels of the run, and a random id of the install — no name, e-mail,
  computer name or file path. The box is unticked every time; nothing is sent without it. A rating saved while the
  dialog offered sharing and the box was not ticked is private (`"private": true` in the label): it is never sent,
  also not with a later consented share of the same run or `share send --all`. On the command line `share send` needs
  `--yes`.
* **Submission**: a zip with `manifest.json` (format, version, install id, consent with its version and time, SHA-256
  and size of every entry), `jobs/<id>.json`, `parts/<hash>.stl` and `labels.jsonl` — the shared jobs with their labels
  not sent yet; job records and meshes already sent are left out. The editors' adjustment steps (kind `adjustment`)
  are never in it: they are recorded without asking and stay on the computer. It is checked with the server's own checks before it
  is queued (at most 100 MB).
* **Outbox**: submissions wait in `<learning folder>/outbox` and are sent at once; offline or on a server error they
  are retried with a growing delay (1 min, 2, 4, … 6 h; the app looks every 2 minutes and at its start). A submission
  the server refuses for its content (HTTP 400, 411, 413, 415, 422) is kept as *rejected* and not retried; a wrong
  token or address is retried, so a fixed setting sends what waited. A sent one leaves a receipt in `sent/`; when the
  server merged only a part of it (`jobs_conflict`, `labels_unknown_job`, `labels_foreign_job`, `labels_bad_part` of its
  answer) the receipt keeps those counts as `not_merged`, the log says so and `share status` counts it as `partial`.
* App endpoints: `POST /api/job/<id>/flag {rating?, reasons[], comment, share?, consent?}` (stores the label at once,
  logs the job first if it was packed with learning off; with `share` and `consent` and a server set up it queues the
  run), `GET /api/share/status` (also as POST), `POST /api/share/send {consent: true, jobs: [...] | all: true}`
  (`{}` sends the outbox now), `POST /api/share/clear {rejected_only?}`. The app's outbox worker looks every 2 minutes
  and when a run is queued; `--share-url` / `--share-token` set the server for one session.

## 8. The collection server

`knapsack_collect.py` (Python standard library only) receives submissions and merges them into a central store.

```
python knapsack_collect.py token > /etc/knapsack/collect.token          # a new random submission token
python knapsack_collect.py serve --dir /srv/knapsack/central --token-file /etc/knapsack/collect.token \
                                 --port 8790 [--host 127.0.0.1] [--max-mb 100] [--keep-zips]
python knapsack_collect.py status --dir /srv/knapsack/central
python knapsack_learn.py --dir /srv/knapsack/central train               # train on everything merged so far
```

The token can also come from `KNAPSACK_COLLECT_TOKEN` or `--token` (visible in the process list: prefer the file). It
must be at least 16 characters. Endpoints: `POST /submit` (`Authorization: Bearer <token>`, `Content-Type:
application/zip`, `Content-Length` at most `--max-mb`; answers `{"ok", "duplicate", "submission", "merged": {counts}}`;
the same zip again is answered as a duplicate), `GET /health` (no token), `GET /status` (token: counts).

**Behind HTTPS.** The server speaks plain HTTP and binds 127.0.0.1 by default; put a TLS reverse proxy in front and
give the users `https://collect.example.com` as `share_url`. With Caddy (certificates automatic):

```
collect.example.com {
    request_body {
        max_size 100MB
    }
    reverse_proxy 127.0.0.1:8790
}
```

(Caddy writes no access log unless a `log` directive asks for one.) With nginx:

```
server {
    listen 443 ssl;
    server_name collect.example.com;
    ssl_certificate     /etc/letsencrypt/live/collect.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/collect.example.com/privkey.pem;
    access_log off;                          # no client addresses (provenance is the random install id only)
    client_max_body_size 100m;
    location ~ ^/(submit|health|status)$ {
        proxy_pass http://127.0.0.1:8790;
        proxy_read_timeout 120s;
    }
    location / { return 404; }
}
```

A systemd unit keeps it running:

```
[Service]
User=knapsack
ExecStart=/usr/bin/python3 /opt/knapsack/knapsack_collect.py serve --dir /srv/knapsack/central --token-file /etc/knapsack/collect.token
Restart=on-failure
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/srv/knapsack/central
```

**What it checks — every submission is treated as hostile.** It is never extracted by its own paths and nothing in it
is executed or imported. Only the entry names `manifest.json`, `labels.jsonl`, `jobs/<id>.json` and
`parts/<16 hex>.stl` are accepted (any other name, `..`, an absolute path, a backslash, a duplicate, a symbolic link
or an encrypted entry refuses the whole submission); only stored or deflated entries; the body, the number of entries
(the central directory is counted header by header before zipfile parses it), each entry, the total (400 MB uncompressed), the JSON
(64 MB: manifest, job records and labels together - parsed JSON takes several times its size in memory) and the
compression ratio are capped (`LIMITS`). JSON is parsed as UTF-8 with finite numbers only (no NaN / Infinity / 1e999), nesting and string lengths
capped, and checked field by field: every field the dataset API, training and the Learning view read has its type,
and the numbers training reads lie in the range of what knapsack writes, with a wide margin (`RANGES`: orientation
terms 0-10, goal weights 0-20, candidate penalties up to 10 000, the raw J terms, J and its tiers 0-10⁹, multipliers
0-10; integers within 64 bits); a term dict may hold only term names (`ORIENT_TERMS`, `L1_TERMS`, the terms of J). A
mesh must be a binary STL whose size matches its triangle count (at most 3 million), with finite coordinates within
±100 m, and whose SHA-1 is its file name. Every entry must match the SHA-256 of the manifest, and the manifest must
record the user's consent. One bad entry refuses the whole submission, and its temporary file is gone before the
answer. At most four uploads are received at a time (written to disk), and one submission at a time is checked and
merged, so the memory of the checks stays that of one submission; a merge holds a lock file per store. A body that
arrives slower than 20 kB/s on average and takes longer than 2 minutes is dropped (408), and every body is dropped
after 15 minutes however large it is declared (`max_time`; a 100 MB submission needs 111 kB/s), so a trickling upload
holds a slot for 15 minutes at most. A busy server answers 503 (Retry-After); the client tries again later after
either. The server cannot tell two clients apart (it stores no address, and the install id is in the zip), so a
token holder who keeps four slow uploads going can still keep others waiting: limit that in the reverse proxy
(nginx `client_body_timeout`, `limit_conn`; Caddy `request_body` / `timeouts`).

**Provenance** is the random per-install id of the manifest: every job and label of a submission is recorded with it,
whatever a record claims, and a label may only be about a job of the same install (`labels_foreign_job` otherwise).
An orientation label must name a part and two different candidates of its job record (`labels_bad_part` otherwise):
training reads the terms and weights of a pair from the job record, not the numbers the label carries. An orientation
edit (`orient_edit`) must name a part of its job record with the record's mesh, and a copy of that part when it names
one (`labels_bad_part` otherwise); its terms (within the ranges of the checks) are the ones the sending install's
server computed for both rotations from that mesh - the standard-library server cannot rate them again.
The server never stores an IP address or an e-mail address; its log has neither (`submissions/<sha256>.json` holds the
install id, the app and rule-book versions, the consent version and time, the job ids and the merge counts).

**Training on the central store** is the same as on a user's: `python knapsack_learn.py --dir CENTRAL train`, then hand
the model file out (`import-model` on an install, then `activate on`), or ship it in a build.
