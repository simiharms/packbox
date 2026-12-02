# Learning data and learned weights

knapsack can learn from your judgement and from your prints. This part is kept **apart from the packing
algorithm**: you reach it through the menu (☰ ▸ Learning), and the packer only reads its result when you activate a
model (or set `use_learned` to `on`). The Parts step then previews each part in the orientation the packer will lock,
with the same learned weights.

**For the data scientist and the knapsack team:** every table and field of the learning data with its units, what
each label teaches, the dataset API (pandas DataFrames when pandas is installed), the exports (CSV, JSONL, Parquet),
model plugins, evaluation and model cards are in **[docs/LEARNING_DATA.md](docs/LEARNING_DATA.md)**, with an example
notebook, **[docs/notebooks/learning_quickstart.ipynb](docs/notebooks/learning_quickstart.ipynb)**. The **collection
server** that receives the runs users share, `knapsack_collect.py` (standard library only: `serve`, `merge`,
`status`, `token`), and how to run it behind HTTPS are in
[docs/LEARNING_DATA.md, section 8](docs/LEARNING_DATA.md#8-the-collection-server).

## What is collected

* **Every packing job** is written to the learning folder as one record: the settings, per part its classes, size,
  rule-book goal weights and its candidate orientations with every rule-book term, the orientation of every placed
  copy, and the build-score terms and fused-area figures of the layout. Weights and build-score terms are stored as
  the rule book computes them, without any learned multiplier, together with the version of the model the job used
  (if any): a new model is never trained on its own output. The build-score terms are the uncompressed ones
  (`objective.terms_raw` of the summary, before the soft cap of J), with the rule-book J computed from them. The part
  meshes are stored once each (by content).
  Nothing leaves your computer unless you share a run (below).
* The folder is `~/.knapsack/learning` (or the environment variable `KNAPSACK_LEARN_DIR`, or the setting `learn_dir`).
  Logging is the setting `learn_log` (on by default). The testbench and the audit's own packing runs never write to
  this folder and never use a model.

## Rate / flag a run (Result step)

In the result's review card, next to *Edit layout*, **Rate / flag this run** opens a small dialog: a rating 1-5, what
is wrong (bad orientation, bad packing density, parts too close, thermal / fused-area problem, grouping wrong, run too
slow, other) and a comment. Save stores it at once as a label of the run in the learning folder (`run_flag`); nothing
goes over the network. A run whose layout you edited and saved is rated as the packer's run (the learning record keeps
the packed layout; the edit is its own `layout_edit` label). A rating trains the build-score multipliers like a rated
print (pairs among your rated runs with the same J0 and J1, each with the next 32 in time); the orientation pairs of a run flagged for a bad
orientation are offered for labelling first. A layout you improve by hand (the Result step's layout editor, or a
training box of the Learning view) is stored as a `layout_edit` label: the edited layout beats the packer's (the newest edit of a run counts; saving the packed layout again withdraws it).
A part you turned beyond a Z spin (about X or Y, or freely) in such a saved edit also gives an `orient_edit` label:
the orientation you turned it to beats the one it was packed in (in the Result step untick *store the turned parts as
orientation labels* when you turned a part only to make it fit). Like the layout edit, only the newest save of a run
counts: saving again replaces its orientation labels, saving the packed layout again withdraws them. The Label tab
stores the same kind when you turn a part there and say which orientation is better. knapsack rates both orientations
again itself, from the part's stored mesh with the rule book and the part's face roles (the numbers of the issue bar),
and a turn that changes no learnable rule term by at least 0.05 is kept but teaches nothing - nor does one whose face
roles it cannot rate as the bar did (a job logged before knapsack 6 kept no face roles); the save's message says how
many orientation labels it stored and which of them teach nothing.

## Share with the knapsack team (opt-in)

Off by default. When a collection server is set up for your installation (the setting `share_url` + `share_token`:
the environment variables `KNAPSACK_SHARE_URL` / `KNAPSACK_SHARE_TOKEN`, `python knapsack_learn.py share config --url
https://... --token ...`, or a `knapsack_share.json` that came with knapsack), the dialog also offers to send the run.
It says plainly what is sent - the part geometry and names, the job's name and settings, the layout with its build
figures, your labels of the run, and a random id of this installation (no name, e-mail address, computer name or file
path) - and only a ticked consent box sends it; the box is unticked every time, and a rating you save without ticking it
stays on this computer for good (a later share of the run does not send it). Offline the run waits in the outbox
(`<learning folder>/outbox`) and is sent later automatically. `python knapsack_learn.py share status` shows what waits
and what was sent; `share off` switches sharing off whatever else is set.

## What you label

| tab | you do | what it teaches |
|---|---|---|
| **Label orientations** | knapsack shows one part twice, in two orientations whose rule-book scores are close but whose terms differ (where the rule book is least sure); the parts take turns, so one part with many near-equal orientations does not come up again and again. Pick *A is better*, *B is better*, *Equal* or *Both bad*, optionally with defect tags. *Label the current parts* turns the parts you uploaded into labelling data without packing. If neither is right, turn one of them (the turn bar under the views: ±90° about X / Y / Z, keys T Y R, the rings of the rotate gizmo, *lay a face down*): its issue bar compares the logged orientation with yours while you turn, and *Save: this orientation is better* stores it as an orientation label. | how much each HP orientation rule (stair-stepping, capillarity, warpage, holes vertical, ...) should weigh |
| **Print feedback** | after printing a logged job: per part copy *OK* or the defects you see (stair-stepping, rough top, warpage, sinks, porosity, holes, ...); per build a rating 1-5 and build defects. The build is shown in 3D as it was packed: hover a part card or a copy row and its copies light up (the others fade), click a copy in the view to jump to its row; *Parts* colours every part as its thumbnail, *Feedback* shows what is done (not checked grey, OK green, defects red). | copies of one part that printed well in one orientation and badly in another become pairs for the orientation weights; rated builds become pairs for the build-score weights |
| **Model** | *Train*, look at the result, switch *Use learned weights in packing* on or off, export the data. | — |

## How it learns

The rule book scores an orientation as a weighted sum of its terms; the weights come from the HP documents and
the part's goal mix. Training fits one **multiplier per HP orientation term** (the L2 / L3 terms,
`knapsack_rules.ORIENT_TERMS`) with a Bradley-Terry / logistic regression on your pairs: first one common scale with
every multiplier at 1, then the multipliers with that scale fixed, pulled towards 1 so that the rule book stays the
starting point (one label moves them only a little; a label far larger than the others is scaled down to their size), and **bounded to 0.5-2x**: no amount of labels can switch an
HP rule off or make it dominate everything. The terms of your explicit part requirements (face roles, load axis,
holes critical) still count in every pair, as a fixed part of the score, but are never scaled. The build-score
multipliers work the same way on five terms of J: height, thermal profile (jumps), homogeneity, centre and low.
They act inside the soft block of J (Js, always below 150), so even at 2x no soft term can outweigh a requirement
unit (J1, 200 or 500) or a part that fits (1000). For the same reason two rated builds form a pair only when they
have the same J0 and J1 (the job record keeps both): between builds that differ in a part or a requirement unit the
packer never lets the soft terms decide, so such a pair says nothing about their multipliers.

What learning never changes, following the rule hierarchy: hard constraints (box, gaps, detangling), your explicit part
requirements (face roles, load axis, holes critical, grouping), the orientation-quality term of J (it contains those
requirements), the grouping term of J, the requirement units J1 (extra levels and orientation of grouped families,
relaxed orientations) and the cost of a part that does not fit (J0).

A model is trained only with enough data (20 orientation pairs, or 8 rated builds, rated runs and layout edits). The
Model tab shows how often the plain rule book and the learned model agree with your labels (cross-validated from 30
pairs), and every model is kept as a version with its model card (`models/<n>.card.json`: the data it learned from,
the evaluation, what it may never change). The Bradley-Terry fit is the default model plugin; a data scientist can plug
in another one (docs/LEARNING_DATA.md) - whatever it predicts, the packer only reads multipliers of the learnable terms
within 0.5-2x. Learning is incremental: label more, train again; switch the model off at any time to return to
the rule book. A job packed with learned weights says so in its summary (`learned`) and in the log.

## Command line

```
python knapsack_learn.py status             # counts, folder, active model
python knapsack_learn.py train              # train a new model version from all labels
python knapsack_learn.py activate on|off    # let the packer use it (Settings.use_learned "auto")
python knapsack_learn.py pairs 5            # the next pairs worth labelling
python knapsack_learn.py export data.zip    # the whole learning folder
```

In a job file the setting `use_learned` is `auto` (use the model when it is activated), `on` (the newest model) or
`off` (the plain rule book, even when learned weights are passed in).

More commands - the dataset tables (`tables`, `export-tables DIR --format csv|jsonl|parquet`, `schema`), `merge`,
`evaluate`, `card`, `models`, `import-model`, `flag`, `share`, `demo` - and everything for the data scientist (every
table and field with its units, what each label teaches, model plugins, evaluation and model cards, the collection
server `knapsack_collect.py` and how to run it behind HTTPS) are in **[docs/LEARNING_DATA.md](docs/LEARNING_DATA.md)**;
an example notebook is **[docs/notebooks/learning_quickstart.ipynb](docs/notebooks/learning_quickstart.ipynb)**.
