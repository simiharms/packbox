# Learning data and learned weights

knapsack can learn from your judgement and from your prints. This part is kept **apart from the packing
algorithm**: you reach it through the menu (☰ ▸ Learning), and the packer only reads its result when you activate a
model (or set `use_learned` to `on`). The Parts step then previews each part in the orientation the packer will lock,
with the same learned weights.

## What is collected

* **Every packing job** is written to the learning folder as one record: the settings, per part its classes, size,
  rule-book goal weights and its candidate orientations with every rule-book term, the orientation of every placed
  copy, and the build-score terms and fused-area figures of the layout. Weights and build-score terms are stored as
  the rule book computes them, without any learned multiplier, together with the version of the model the job used
  (if any): a new model is never trained on its own output. The build-score terms are the uncompressed ones
  (`objective.terms_raw` of the summary, before the soft cap of J), with the rule-book J computed from them. The part
  meshes are stored once each (by content).
  Nothing leaves your computer.
* The folder is `~/.knapsack/learning` (or the environment variable `KNAPSACK_LEARN_DIR`, or the setting `learn_dir`).
  Logging is the setting `learn_log` (on by default). The testbench and the audit's own packing runs never write to
  this folder and never use a model.

## What you label

| tab | you do | what it teaches |
|---|---|---|
| **Label orientations** | knapsack shows one part twice, in two orientations whose rule-book scores are close but whose terms differ (where the rule book is least sure). Pick *A is better*, *B is better*, *Equal* or *Both bad*, optionally with defect tags. *Label the current parts* turns the parts you uploaded into labelling data without packing. | how much each HP orientation rule (stair-stepping, capillarity, warpage, holes vertical, ...) should weigh |
| **Print feedback** | after printing a logged job: per part copy *OK* or the defects you see (stair-stepping, rough top, warpage, sinks, porosity, holes, ...); per build a rating 1-5 and build defects. | copies of one part that printed well in one orientation and badly in another become pairs for the orientation weights; rated builds become pairs for the build-score weights |
| **Model** | *Train*, look at the result, switch *Use learned weights in packing* on or off, export the data. | — |

## How it learns

The rule book scores an orientation as a weighted sum of its terms; the weights come from the HP documents and
the part's goal mix. Training fits one **multiplier per HP orientation term** (the L2 / L3 terms,
`knapsack_rules.ORIENT_TERMS`) with a Bradley-Terry / logistic regression on your pairs: first one common scale with
every multiplier at 1, then the multipliers with that scale fixed, pulled towards 1 so that the rule book stays the
starting point (one label moves them only a little), and **bounded to 0.5-2x**: no amount of labels can switch an
HP rule off or make it dominate everything. The terms of your explicit part requirements (face roles, load axis,
holes critical) still count in every pair, as a fixed part of the score, but are never scaled. The build-score
multipliers work the same way on five terms of J: height, thermal profile (jumps), homogeneity, centre and low.
They act inside the soft block of J (Js, always below 150), so even at 2x no soft term can outweigh a requirement
unit (J1, 200 or 500) or a part that fits (1000). For the same reason two rated builds form a pair only when they
have the same J0 and J1 (the job record keeps both): between builds that differ in a part or a requirement unit the
packer never lets the soft terms decide, so such a pair says nothing about their multipliers.

What learning never changes, following the rule hierarchy: hard constraints (box, gaps), your explicit part
requirements (face roles, load axis, holes critical, grouping), the orientation-quality term of J (it contains those
requirements), the grouping term of J, the requirement units J1 (extra levels and orientation of grouped families,
relaxed orientations) and the cost of a part that does not fit (J0).

A model is trained only with enough data (20 orientation pairs, 8 rated builds). The Model tab shows how often the
plain rule book and the learned model agree with your labels (cross-validated from 30 pairs), and every model is
kept as a version. Learning is incremental: label more, train again; switch the model off at any time to return to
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
