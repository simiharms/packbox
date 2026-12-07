"""
knapsack_learn - learning data and learned weights, kept apart from the packing algorithm.

The packer never needs this module. It only (a) logs every job as learning data when Settings.learn_log is on and
(b) reads bounded weight multipliers when Settings.use_learned allows it (learned_weights - also what the app's Parts
step scores with, so the orientation it shows is the one the packer locks). Everything else - labelling, print
feedback, rating / flagging runs, layout edits, training, the model's history, the data scientist's dataset API - lives
here and in the app's Learning page (menu, not the main flow).

Data (one folder; default ~/.knapsack/learning, environment variable KNAPSACK_LEARN_DIR or Settings.learn_dir):
  jobs/<id>.json    one record per packing job: settings, per part its classes, dimensions, goal weights, the
                    candidate orientations (the best of each up-direction) with their rule-book terms incl. the L1
                    terms, the orientation and position of every placed copy, and the build-score terms and fused-area
                    figures of the layout. Weights, penalties and build terms are the rule book's: the learned
                    multipliers the job was packed with are kept apart under 'learned' (with the model version), so a
                    model trained on jobs it packed itself does not fit its own output.
  parts/<hash>.stl  the part meshes of the logged jobs (deduplicated), so they can be labelled later
  labels.jsonl      human labels, one JSON object per line (the adjustment steps too: export, merge, the dataset and
                    the order against the saved layout edits come with the file; knapsack_share leaves them out):
                      orient_pair  two orientations of one part, which one is better (a / b / tie / both_bad)
                      print        a printed copy: ok, or the defects seen (DEFECTS)
                      build        a printed build: rating 1-5 and build-level defects
                      run_flag     a packing run rated / flagged in the Result step: rating 1-5, reasons, comment
                      layout_edit  a layout the user improved by hand (Result step or training box): edited > original
                      orient_edit  an orientation the user turned a part to (Label tab, training box, Result step):
                                   'to' better / worse than 'from', both rated again from the stored mesh
                      adjustment   one step of an editor session's trail (training box, Result step; 6.2): every
                                   validated, valid layout that differs from the step before - its moves as a
                                   difference to that step, its objective, a turn beyond a Z spin rated as an
                                   orient_edit is. Recorded as the user works, saved or not; never shared
                                   (record_adjustment, _adjustments)
  models/<n>.json   every trained model (multipliers, data counts, metrics, the plugin that made it); model.json = the
                    newest; models/<n>.card.json its model card (data, evaluation, what it may change)
  active            present = the packer may use model.json (Settings.use_learned "auto")
  install_id, share.json, outbox/, sent/   opt-in sharing with the knapsack team (knapsack_share)

Learning (Bradley-Terry, i.e. logistic regression on pairs, the default model plugin): the rule book scores an
orientation as pen = sum_k w_k x m_k x term_k + L1_WEIGHT x (faces + load + holes), with the HP-based goal weights w_k
and multipliers m_k = 1. A labelled pair "a is better than b" has the likelihood
sigma(beta x (sum_k w_k m_k (term_b,k - term_a,k) + L1_WEIGHT x (L1 terms_b - L1 terms_a))): the L1 terms decide
pairs with their fixed weight but are never scaled. Training first fits the scale beta with every m_k = 1 (the rule
book), then log m_k with beta fixed, with an L2 pull towards m = 1 and bounds BOUNDS, so the rule book stays the prior
and one label cannot overturn it. Pairs come from orientation labels and from print feedback (within one part: a copy
that printed well beats a copy in another orientation that showed defects the orientations differ in). Builds give
pairs of layouts for multipliers on the build-score terms BUILD_TERMS: two printed builds rated by the user (higher
rating beats lower), two runs rated in the Result step (the same within the rated runs), and a layout edit (the edited
layout beats the one the packer made) - always only between layouts with the same J0 and J1; the other terms of J
count unscaled. Every adjustment in an editor teaches too (6.2, the owner: "learn from every adjustment made in the
sand box"): a step of a session's trail that adds a move is a build pair between the layouts before and after it -
and for a turn an orientation pair of its rated terms - judged against the session's final state (a reset ends a
segment; a newer saved layout_edit is the final state): a move still there was kept (after beats before), a move
taken back was not (before beats after). The fit has no row weights: x and the offset of such a pair are scaled by
ADJ_W = 0.5 (kept) / ADJ_UNDO_W = 0.25 (taken back), so it pulls less than a saved layout edit (_adjustments). What
learning may change follows the hierarchy: L0 constraints and L1 part requirements (face roles, load axis, holes
critical, grouping) are never touched, 'unplaced' never.

Model plugins (LearnModel): any class with fit(data) and predict() that returns multipliers per term; the framework
bounds them to BOUNDS and the packer reads nothing else. BradleyTerryModel is the default, RuleBookModel the baseline.
Dataset API for analysis: dataset(store).table(name) for the tables TABLES (pandas DataFrames when pandas is
installed, else lists of dicts), export_tables (CSV, JSONL, Parquet with pyarrow), merge_stores, evaluate, model cards.
docs/LEARNING_DATA.md documents every table and field.

    python knapsack_learn.py status | train | activate on|off | pairs [N] | export FILE.zip | tables | export-tables DIR
        | schema | merge SRC... | evaluate | card [V] | models | import-model FILE | flag JOB | share ... | demo DIR
        [--dir DIR]          (python knapsack_learn.py -h lists every command and option)
"""
from __future__ import annotations

import argparse
import bisect
import copy
import csv
import hashlib
import importlib
import importlib.util
import json
import math
import numbers
import os
import random
import re
import shutil
import threading
import time
import zipfile
from collections import OrderedDict
from pathlib import Path

import numpy as np

import knapsack_rules as pr

SCHEMA = 4                       # 2: rule-book weights, penalties and build terms in a job record; L1 terms logged.
#                                  3: copies carry their rotation R and translation t; run_flag / layout_edit labels
#                                  4: the settings keep the analysis thresholds and the clearances (RECORD_SETTINGS),
#                                     the part rules keep the face roles (rules.faces): the stored mesh rated again
#                                     (training box, Label tab, orient_edit labels) is the part the packer rated
BOUNDS = (0.5, 2.0)              # a learned multiplier stays within these factors of the rule-book weight
L2_PRIOR = 16.0                  # pull of log(multiplier) towards 0 (the rule book): one label moves a multiplier by a
                                 # few %, a bound takes about 20 consistent ones
LOG_BETA = (-6.0, 6.0)           # range of log(scale beta), fitted with every multiplier 1 ...
BETA_MIN = dict(orient=1.0, build=0.1)   # ... but at least this per unit of penalty / of J: labels that mostly disagree
                                         # with the rule book still teach the multipliers
MIN_PAIRS = 20                   # orientation pairs needed before a model is trained
MIN_BUILDS = 8                   # rated builds / rated runs / layout-edit pairs needed before build-score multipliers
RATED_WINDOW = 32                # a rated build / run pairs with the next 32 rated ones of its install (by time): the
#                                  pairs grow with N, not N^2, and a user's rating scale is compared with itself
CV_MIN, CV_FOLDS = 30, 5         # cross-validation from 30 pairs, 5 folds
MIN_DIFF = 0.05                  # term difference below which two orientations teach nothing (Z spins, near-duplicates)
LEVERAGE = (0.9, 2.0)            # the default fit scales a pair down to at most 2 x the 90th percentile of the pairs'
#                                  largest |x_k|: one label weighs at most about as much as the largest real ones
N_CAND = 12                      # candidate orientations kept per part in a job record (the best of each up-direction)
RESERVE_I = 1000                 # candidate index of the k-th orientation the quality filter rejected
ORIENT_TERMS = tuple(pr.ORIENT_TERMS)                         # L2 / L3 orientation terms: learnable
L1_TERMS = tuple(pr.L1_TERMS)                                 # face roles, load axis, holes: fixed weight L1_WEIGHT
BUILD_TERMS = ("height", "jumps", "homog", "center", "low")   # learnable build-score terms; 'quality' (holds the parts'
#   L1 terms), 'group' (U-GROUP, L1) and 'unplaced' (L0) count with multiplier 1
DEFECTS = {                      # print defect -> the rule-book terms that should have prevented it
    "stair": ("stair",), "rough_top": ("top", "last"), "first_layer": ("first",), "bleed": ("bleed",),
    "warpage": ("warp", "long", "ribs"), "sinks": ("last", "dense"), "porosity": ("thinwall",),
    "small_features": ("smallup",), "holes": ("cyl",), "tiger": ("tiger",), "surface_colour": ("matsurf",),
    "dimensions": ("height", "warp", "cyl"), "elephant_skin": (), "other": (),
}
BUILD_DEFECTS = ("warpage", "thermal_lines", "rough_tops", "elephant_skin", "colour", "porosity", "other")
# a packing run rated / flagged in the Result step (the owner's list, 2026-10-19): bad orientation, bad packing density,
# parts too close, thermal / fused-area problem, grouping wrong, run too slow, other
FLAG_REASONS = ("orientation", "density", "too_close", "thermal", "grouping", "slow", "other")
EDIT_SOURCES = ("result", "training")   # a layout edit of the Result step, or of a training box (Learning view)
EDIT_KEYS = ("rx_deg", "ry_deg", "rz_deg", "tx", "ty", "tz")
ORIENT_SOURCES = ("label", "training", "result")   # an orientation edit: Label tab, training box, Result step
ORIENT_WINNERS = ("to", "from", "tie")             # the user's orientation (to) or the one it started from is better
NOTE_CAP, COMMENT_CAP = 500, 1000
LABEL_KIND = dict(pair="orient_pair", print="print", build="build", flag="run_flag", edit="layout_edit",
                  orient_edit="orient_edit", adjust="adjustment", adjust_turn="adjustment")
# every adjustment in an editor (the owner's request of 2026-12-03: "learn from every adjustment made in the sand box"):
# a step of a session's trail (record_adjustment), pairs from the trail (_adjustments)
ADJ_CAP = 300                    # steps recorded per editor session (step 0, the layout the editor opened with, apart)
ADJ_STORE_CAP = 10000            # adjustment steps per store (about 0.4 kB each, 1.5 kB with a turn; 10 000 steps of 300
#                                  moves: Store.stats about 1 s): past it nothing more is recorded
ADJ_W, ADJ_UNDO_W = 0.5, 0.25    # an adjustment pair's x and offset scaled by this: kept / taken back (undone)
ADJ_TURN_MM = 1000.0             # a turn of a part, as a distance in mm when a step is judged against the final state
SESSION_RE = re.compile(r"[\w-]{1,64}")   # an editor session id (the client's, or the app's own)
ID_RE = re.compile(r"[\w-]+")    # job ids and mesh hashes are file names inside the store, never paths
# the job settings a record keeps: the build, the goals, the fused-area limits, and (schema 4) what the part analysis
# and the clearances read (dense_wall, thin_wall_mm, big_part_mm: knapsack_rules.analyze / reclassify; the walls)
RECORD_SETTINGS = ("box", "gap", "quality", "priority", "emphasis", "material", "print_profile", "floor_mode",
                   "run_time", "jump_1mm", "jump_5mm", "peak_x", "dense_wall", "thin_wall_mm", "big_part_mm",
                   "wall_xy", "wall_z", "wall_top", "loosen", "group_stagger")
L1_SEEN_TOL = 0.02               # an L1 term of an orient_edit rated apart from what the user was shown (the job's
#                                  own template) by more than this: the label does not say what the user saw


def default_dir(settings=None):
    d = getattr(settings, "learn_dir", "") if settings is not None else ""
    return Path(d or os.environ.get("KNAPSACK_LEARN_DIR") or Path.home() / ".knapsack" / "learning")


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _id_ok(x):
    return isinstance(x, str) and ID_RE.fullmatch(x) is not None


def _finite(v):
    """v is a finite number: Python or numpy (a plugin may predict float32 / int64), never a bool"""
    return isinstance(v, numbers.Real) and not isinstance(v, (bool, np.bool_)) and math.isfinite(v)


def _dict(d):
    return d if isinstance(d, dict) else {}


def _read(f):
    """the JSON object in file f; None if it is missing or unreadable (a crash or a full disk mid-write)"""
    try:
        r = json.loads(f.read_text())
    except (OSError, ValueError):
        return None
    return r if isinstance(r, dict) else None


def _write(f, txt):
    """write f atomically: a reader sees the old file or the new one, never half of it"""
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(txt)
    os.replace(tmp, f)


def _clip(m):
    return float(np.clip(float(m), *BOUNDS))


def _learnable(m):
    """the multipliers of a model the packer applies: the learnable terms only (a model of an older version may hold
    others, e.g. 'quality' or 'group'), within BOUNDS"""
    pick = lambda d, names: {k: _clip(v) for k, v in _dict(d).items() if k in names and _finite(v)}
    return pick(m.get("orient"), ORIENT_TERMS), pick(m.get("build"), BUILD_TERMS)


def _unscale(vals, mult):
    """values scaled by learned multipliers back to the rule book's ('unplaced' is never scaled)"""
    mult = mult or {}
    return {k: (v / _clip(mult[k]) if k in mult and k != "unplaced" else v) for k, v in (vals or {}).items()}


def _upgrade(rec):
    """a job record as of SCHEMA. Schema 1 logged the part weights, the candidate penalties and the build terms with
    the job's learned multipliers (rec['learned']) in: back to the rule book's. Schema 2 differs only in what it
    lacks (copy transforms)."""
    if rec is None or int(rec.get("schema") or 1) >= 2:
        return rec
    lw = rec.get("learned") or {}
    for part in rec.get("parts", []):
        w = part.get("weights") or {}
        w0 = _unscale(w, lw.get("orient"))
        for c in part.get("candidates", []):
            c["pen"] = round(float(c.get("pen") or 0.0) - sum((w[k] - w0[k]) * float(v)
                                                              for k, v in (c.get("terms") or {}).items() if k in w), 4)
        part["weights"] = w0
    b = rec.get("build") or {}
    if b.get("terms"):
        b["terms"] = _unscale(b["terms"], lw.get("build"))
    rec["schema"] = 2
    return rec


def _part(rec, key):
    return next((p for p in (rec or {}).get("parts", []) if p.get("key") == key), None)


# =========================================================================== store
class Store:
    def __init__(self, root=None):
        self.root = Path(root) if root else default_dir()

    def _p(self, *a):
        return self.root.joinpath(*a)

    def ensure(self):
        for d in ("jobs", "parts", "models"):
            self._p(d).mkdir(parents=True, exist_ok=True)
        return self

    # ---- jobs and meshes
    def save_mesh(self, mesh):
        data = mesh.export(file_type="stl")
        h = hashlib.sha1(data).hexdigest()[:16]
        f = self._p("parts", h + ".stl")
        if not f.exists():
            self.ensure()
            f.write_bytes(data)
        return h

    def mesh_path(self, h):
        f = self._p("parts", f"{h}.stl") if _id_ok(h) else None
        return f if f is not None and f.exists() else None

    def log_job(self, rec):
        self.ensure()
        _write(self._p("jobs", rec["id"] + ".json"), json.dumps(rec, separators=(",", ":"), default=float))
        return rec["id"]

    def n_jobs(self):
        d = self._p("jobs")
        return sum(1 for _ in d.glob("*.json")) if d.exists() else 0

    def job_files(self, jid=None):
        """the job files, oldest first (the ids start with the time); with jid only that job's"""
        if jid is not None:
            f = self._p("jobs", f"{jid}.json") if _id_ok(jid) else None
            return [f] if f is not None and f.exists() else []
        d = self._p("jobs")
        return sorted(d.glob("*.json")) if d.exists() else []

    def jobs(self):
        out = []
        for f in self.job_files():
            r = _read(f)
            if r is None or "id" not in r:
                continue
            out.append(dict(id=r["id"], time=r.get("time"), name=r.get("name", ""), parts=len(r.get("parts", [])),
                            placed=r.get("build", {}).get("placed"), requested=r.get("build", {}).get("requested")))
        return out

    def job(self, jid):
        """a job record (older schemas read as the current one); None for an id that is not one, or a missing or
        unreadable file"""
        if not _id_ok(jid):
            return None
        r = _read(self._p("jobs", f"{jid}.json"))
        return _upgrade(r) if r is not None and "id" in r else None

    # ---- labels
    def add_label(self, rec):
        rec = dict(rec, time=_now(), schema=SCHEMA)
        # the id: a hash of the label and a random salt - two equal labels given within one second stay two labels
        # (merges of stores deduplicate labels by id)
        rec.setdefault("id", hashlib.sha1(json.dumps(rec, sort_keys=True, default=str).encode()
                                          + os.urandom(8)).hexdigest()[:12])
        self.ensure()
        with self._p("labels.jsonl").open("a") as fh:
            fh.write(json.dumps(rec, separators=(",", ":"), default=float) + "\n")
        return rec["id"]

    def labels(self, kind=None):
        f = self._p("labels.jsonl")
        out = []
        if f.exists():
            skip = '{"kind":"adjustment",' if kind is not None and kind != "adjustment" else None
            for line in f.read_text().splitlines():
                if skip is not None and line.startswith(skip):    # the many adjustment steps (record_adjustment
                    continue                                       # writes the kind first): not parsed for others
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if isinstance(r, dict) and (kind is None or r.get("kind") == kind):
                    out.append(r)
        return out

    # ---- models
    def model(self):
        return _read(self._p("model.json"))

    def versions(self):
        """the version numbers of the stored models, oldest first"""
        d = self._p("models")
        return sorted(int(f.stem) for f in d.glob("*.json") if f.stem.isdigit()) if d.exists() else []

    def model_version(self, n):
        return _read(self._p("models", f"{int(n):04d}.json"))

    def save_model(self, m, card=None):
        """store a model as the next version and as model.json; card: the model card (a dict, or a function of the
        saved model) written to models/<n>.card.json"""
        self.ensure()
        vs = self.versions()
        n = (vs[-1] if vs else 0) + 1
        m = dict(m, version=n, time=_now())
        txt = json.dumps(m, indent=1, default=float)
        _write(self._p("models", f"{n:04d}.json"), txt)
        _write(self._p("model.json"), txt)
        if card is not None:
            c = dict(card(m) if callable(card) else card, version=n, time=m["time"])
            _write(self._p("models", f"{n:04d}.card.json"), json.dumps(c, indent=1, default=float))
        return m

    def card(self, n=None):
        """the model card of version n (default: the newest model)"""
        if n is None:
            n = (self.model() or {}).get("version")
        return _read(self._p("models", f"{int(n):04d}.card.json")) if n else None

    def active(self):
        return self._p("active").exists() and self._p("model.json").exists()

    def set_active(self, on):
        self.ensure()
        if on:
            self._p("active").write_text(_now())
        elif self._p("active").exists():
            self._p("active").unlink()

    def stats(self):
        lab = self.labels()
        kinds = {}
        for r in lab:
            kinds[r.get("kind", "?")] = kinds.get(r.get("kind", "?"), 0) + 1
        m = self.model()
        recs = {}
        adj = _adjustments(self, lab, recs)
        rows = _orient_rows(self, lab, adj=adj, recs=recs)
        brows, bc = _build_rows(self, lab, adj=adj, recs=recs)
        flags = [r for r in lab if r.get("kind") == "run_flag"]
        return dict(dir=str(self.root), jobs=self.n_jobs(), labels=kinds,
                    pairs_decisive=sum(1 for r in rows if r["kind"] == "pair"),
                    pairs_print=sum(1 for r in rows if r["kind"] == "print"),
                    pairs_orient_edit=sum(1 for r in rows if r["kind"] == "orient_edit"), pairs_train=len(rows),
                    rated_builds=bc["rated_builds"], rated_runs=bc["rated_runs"], edits=bc["edits"],
                    pairs_edit=bc["edit_pairs"], pairs_build=len(brows), build_units=bc["units"],
                    adjustments=bc["adjustments"], adjustment_sessions=bc["adjustment_sessions"],
                    adjustment_pairs=bc["adjustment_pairs"], pairs_adjust=bc["adjust_pairs"],
                    pairs_adjust_turn=bc["adjust_turn_pairs"], adjust_units=bc["adjust_units"],
                    flags=len(flags), flagged_jobs=len({r.get("job") for r in flags}),
                    model=m and dict(version=m.get("version"), time=m.get("time"), orient=_learnable(m)[0],
                                     build=_learnable(m)[1], metrics=m.get("metrics"),
                                     plugin=(m.get("plugin") or {}).get("name")),
                    active=self.active(), min_pairs=MIN_PAIRS, min_builds=MIN_BUILDS, defects=list(DEFECTS),
                    build_defects=list(BUILD_DEFECTS), flag_reasons=list(FLAG_REASONS), bounds=list(BOUNDS))


def as_store(x):
    """a Store from a Store, a folder (str / Path, '~' expanded) or None (the default learning folder)"""
    if isinstance(x, Store):
        return x
    return Store(Path(x).expanduser() if x is not None else None)


# =========================================================================== logging a job (called by pack)
def _terms_vec(tm):
    tm = tm or {}
    return {k: round(float(tm.get(k, 0.0)), 5) for k in ORIENT_TERMS + L1_TERMS if k in tm}


def _record_rules(rules):
    """the part rules a record keeps: all of them, the face roles (U-FACE) as the app stores them - role, the picked
    point and normal, the region's limits and its face ids (indices into the part mesh, which the store keeps in the
    same face order) - so a rating of the stored mesh scores the face roles as the packer did"""
    out = {k: v for k, v in (rules or {}).items() if k != "faces"}
    faces = []
    for f in (rules or {}).get("faces") or []:
        if not isinstance(f, dict):
            continue
        e = {k: f[k] for k in ("role", "crease_deg", "drift_deg") if k in f}
        try:
            for k in ("point", "normal"):
                if f.get(k) is not None:
                    e[k] = [float(x) for x in np.asarray(f[k], float).ravel()]
            if f.get("face_ids") is not None:
                e["face_ids"] = [int(i) for i in np.asarray(f["face_ids"], np.int64).ravel()]
        except (TypeError, ValueError):                          # what the packer could not read either
            continue
        faces.append(e)
    if faces:
        out["faces"] = faces
    return out


def faces_lost(part):
    """a part of a record that kept no face roles (schema < 4) although the packer scored some (its logged candidates
    carry a U-FACE term): a rating of its stored mesh leaves the face roles out. The v2 'cosmetic' normals were always
    kept."""
    rules = part.get("rules") if isinstance(part.get("rules"), dict) else {}
    if rules.get("faces") or rules.get("cosmetic"):
        return False
    return any(_finite((c.get("terms") or {}).get("faces")) and float(c["terms"]["faces"]) > 1e-6
               for c in part.get("candidates") or [] if isinstance(c, dict) and isinstance(c.get("terms"), dict))


def _is_loose(p):
    """a copy the packer loosened for the build (knapsack_core.is_loose: one of its part's loose_idx, not relaxed)"""
    import knapsack_core as pc
    return pc.is_loose(p)


def _loose_mult(p):
    """the price factor of a loosened copy's orientation (knapsack_core.loose_mult: a flat part tilted 30 / 60 deg)"""
    import knapsack_core as pc
    return float(pc.loose_mult(p.template, p.orient_index))


def job_record(summary, placed, templates, settings, store, name=""):
    """the learning record of one packing job (see the module doc); part meshes go to the store. Weights, penalties
    and build terms are the rule book's: the learned multipliers of the job (in settings, and summary['learned'] for
    the build terms) are taken out."""
    rb = copy.copy(settings)
    rb.learned_weights = None
    by_t = {}
    for p in placed:
        by_t.setdefault(id(p.template), []).append(p)
    parts = []
    for t in templates:
        if t.orients is None or t.penalty is None or t.source == "(generated cage)" or t.info.get("in_cage"):
            continue
        ps = by_t.get(id(t), [])
        w0 = pr.part_weights(t, rb)
        w = pr.part_weights(t, settings)
        dw = {k: float(w.get(k, 0.0)) - float(w0.get(k, 0.0)) for k in ORIENT_TERMS}

        def cand(i, R, pen, tm):                                 # pen was scored with the job's weights
            return dict(i=i, R=np.round(np.asarray(R), 6).tolist(), terms=_terms_vec(tm), pen=round(
                float(pen) - sum(dw[k] * float(v) for k, v in (tm or {}).items() if k in dw), 4))
        seen = []                                                # term vectors logged so far

        def new(tm):                                             # not a Z spin / near-duplicate of a logged one
            tv = _terms_vec(tm)
            if any(_diff(tv, s_, ORIENT_TERMS + L1_TERMS) < MIN_DIFF for s_ in seen):
                return False
            seen.append(tv)
            return True
        # the best orientations with distinct terms (Z spins mostly share them: nothing to compare), the orientations
        # of the placed copies, then the ones the quality filter rejected that are not logged yet (the leftover
        # refill appends some of them to t.orients)
        tm_of = lambda i: t.terms[i] if t.terms and i < len(t.terms) else None
        n = t.n_free or len(t.orients)
        keep = []
        for i in np.argsort(t.penalty[:n], kind="stable"):
            if len(keep) >= N_CAND:
                break
            if new(tm_of(i)):
                keep.append(int(i))
        for p in ps:
            if p.orient_index not in keep:
                keep.append(int(p.orient_index))
                new(tm_of(p.orient_index))
        cands = [cand(i, t.orients[i], t.penalty[i], tm_of(i)) for i in keep]
        n0 = len(cands)
        for k, (R, p_, tm) in enumerate(getattr(t, "reserve", None) or []):
            if len(cands) - n0 < N_CAND and new(tm):             # index RESERVE_I + k: the alternatives worth labelling
                cands.append(cand(RESERVE_I + k, R, p_, tm))
        parts.append(dict(
            key=t.uid or t.name, name=t.name, mesh=store.save_mesh(t.mesh), qty=int(t.qty),
            classes=list(t.info.get("classes") or []), dims=[round(float(x), 2) for x in (t.info.get("dims") or [])],
            weights={k: round(float(w0.get(k, 0.0)), 4) for k in ORIENT_TERMS},
            quality=float(pr.part_quality(t, settings)), rules=_record_rules(t.rules),
            candidates=cands,
            copies=[dict(copy=int(p.copy), i=int(p.orient_index), lo=np.round(p.lo, 2).tolist(),
                         hi=np.round(p.hi, 2).tolist(), R=np.round(np.asarray(p.R, float), 6).tolist(),
                         t=np.round(np.asarray(p.t, float), 3).tolist(),
                         **(dict(loose=True) if _is_loose(p) else {}),
                         **(dict(loose_mult=_loose_mult(p)) if _is_loose(p) and _loose_mult(p) != 1.0 else {}))
                    for p in ps]))
    lb = (summary.get("learned") or {}).get("build") or {}
    ob = summary.get("objective") or {}
    if ob.get("terms_raw") and ob.get("tiers"):
        # tiered J (knapsack_core.objective): terms are compressed contributions to J; terms_raw are the terms
        # uncompressed and without learned multipliers (sum = J0 + J1 + r; with a model J1_raw, the J1 of the rule-book
        # penalties). The rule-book J of the layout from them: J0 + J1 + soft_cap x r / (soft_cap + r)
        obj = {k: float(v) for k, v in ob["terms_raw"].items()}
        tr = ob["tiers"]
        U, S = float(tr.get("J0") or 0.0), float(tr.get("soft_cap") or 0.0)
        J1 = float(tr.get("J1_raw", tr.get("J1")) or 0.0)
        r = max(0.0, float(sum(obj.values())) - U - J1)
        J_rb = U + J1 + (S * r / (S + r) if S > 0 else r)
        tiers = dict(J0=round(U, 4), J1=round(J1, 4), soft_cap=S)   # build pairs compare these first (_build_rows)
    else:                                                        # a summary of an engine before the tiered J
        obj = _unscale(ob.get("terms") or {}, lb)
        J_rb = float(sum(obj.values())) if obj else None
        tiers = None
    J = ob.get("J")
    jumps = summary.get("jumps") or {}
    # the id: the local time and a hash with a random salt - two installs that log the same parts in the same second
    # (the example job) get different ids (the collection server keeps the first record of an id)
    rid = time.strftime("%Y%m%d-%H%M%S") + "-" + hashlib.sha1(json.dumps(
        [p["mesh"] for p in parts] + [_now()], default=str).encode() + os.urandom(8)).hexdigest()[:6]
    s = summary.get("settings") or {}
    return dict(
        id=rid, schema=SCHEMA, time=_now(), name=name, rulebook=pr.RULEBOOK_VERSION,
        settings={k: s.get(k) for k in RECORD_SETTINGS if k in s},
        learned=summary.get("learned"), parts=parts,
        build=dict(requested=summary.get("requested"), placed=summary.get("placed"),
                   height_mm=summary.get("used_height_mm"), density=summary.get("density"),
                   J=round(float(J_rb), 4) if summary.get("learned") and J_rb is not None else J,
                   terms={k: round(float(v), 4) for k, v in obj.items()}, tiers=tiers,
                   jumps={k: jumps.get(k) for k in ("max_rel_1mm_interior", "max_rel_5mm_interior", "peak_max",
                                                    "onset_max", "finish_max", "area_ref_cm2", "area_peak_cm2", "cost", "ok")},
                   relaxed=summary.get("relaxed_orientation") or []))


def log_job(summary, placed, templates, settings, name="", log=None):
    """pack() calls this at the end when Settings.learn_log is on; never raises"""
    try:
        st = Store(default_dir(settings))
        return st.log_job(job_record(summary, placed, templates, settings, st, name))
    except Exception as ex:                                      # learning must never break a build
        if log:
            log(f"knapsack: learning data not written ({type(ex).__name__}: {ex})")
        return None


def log_parts(templates, settings, name="parts", store=None):
    """learning data without packing: the candidate orientations of the given parts as the packer sees them (its
    quality filter and learned weights) and the best ones it rejects, no placed copies - so they can be labelled
    right away (the app's 'Label the current parts'). Works on copies; the templates and settings are not changed."""
    import knapsack_core as pc
    st = store or Store(default_dir(settings))
    s = copy.copy(settings)
    s.learn_dir = str(st.root)
    s.learned_weights = learned_weights(s)
    pk = pc.Packer(s)
    work = []
    for t in templates:
        c = pc.clone_template(t, share=False)
        pr.reclassify(c, s)
        pk.orientations(c)                                       # the packer's candidates and its quality filter
        if np.isfinite(c.pen_lock):                              # all its rejects to label (it keeps the best 8)
            Rs, pen, terms, _, _ = pk.rulebook_candidates(c, 1.0)
            c.reserve = [(Rs[i], float(pen[i]), terms[i]) for i in np.argsort(pen, kind="stable")
                         if pen[i] > c.pen_lock + 1e-9]
        work.append(c)
    summary = dict(settings=dict((k, getattr(s, k, None)) for k in ("box", "gap", "quality", "priority",
                                                                   "material", "print_profile")),
                   requested=sum(t.qty for t in templates), placed=0, learned=s.learned_weights)
    return st.log_job(job_record(summary, [], work, s, st, name))


def learned_weights(settings):
    """the multipliers to pack with, from the learning folder of the settings (Settings.use_learned: auto = the model
    if activated, on = the newest model, off = none); a value already in Settings.learned_weights does not count.
    Only the learnable terms, within BOUNDS; None = the rule book. pack() and the app's Parts step both use it."""
    mode = str(getattr(settings, "use_learned", "auto") or "auto").lower()
    if mode == "off":
        return None
    st = Store(default_dir(settings))
    if mode == "auto" and not st.active():
        return None
    m = st.model()
    if not m:
        return None
    orient, build = _learnable(m)
    return dict(version=m.get("version"), orient=orient, build=build)


# =========================================================================== pairs to label
_JOB_PAIRS: dict = {}            # job file -> ((mtime, size), its candidate pairs worth labelling): parsed once


def _okey(R):
    """an orientation as a hashable key (the rounded rotation)"""
    return tuple(np.round(np.asarray(R, float), 3).ravel().tolist())


def _diff(ta, tb, terms=ORIENT_TERMS):
    return sum(abs(float(ta.get(k, 0.0)) - float(tb.get(k, 0.0))) for k in terms)


def _pair_x(w, ta, tb):
    """'a is better than b' as features: x_k = w_k (term_b,k - term_a,k) over the learnable terms, and the fixed
    offset of the L1 terms (weight L1_WEIGHT, never scaled)"""
    x = np.array([float(w.get(k, 0.0)) * (float(tb.get(k, 0.0)) - float(ta.get(k, 0.0))) for k in ORIENT_TERMS])
    return x, pr.L1_WEIGHT * sum(float(tb.get(k, 0.0)) - float(ta.get(k, 0.0)) for k in L1_TERMS)


def _job_pairs(f):
    """[(key, job id, part, candidate a, candidate b, x, offset, difference)] of a job file: the candidate pairs whose
    learnable terms differ; key = (mesh, {orientation a, orientation b}). Cached by the file's mtime and size."""
    try:
        fs = f.stat()
    except OSError:
        return []
    stamp = (fs.st_mtime_ns, fs.st_size)
    hit = _JOB_PAIRS.pop(str(f), None)                  # LRU: a hit moves to the end (a full scan never evicts
    if hit is not None and hit[0] == stamp:              # the entry it needs next)
        _JOB_PAIRS[str(f)] = hit
        return hit[1]
    rec = _upgrade(_read(f)) or {}
    out = []
    for part in rec.get("parts", []):
        c, w = part.get("candidates") or [], part.get("weights") or {}
        for a in range(len(c)):
            for b in range(a + 1, len(c)):
                d = _diff(c[a]["terms"], c[b]["terms"])
                if d < MIN_DIFF:                                 # Z spins / near-duplicates: nothing to learn
                    continue
                x, o = _pair_x(w, c[a]["terms"], c[b]["terms"])
                out.append(((part.get("mesh"), frozenset((_okey(c[a]["R"]), _okey(c[b]["R"])))), rec.get("id"), part,
                            c[a], c[b], x, o, d))
    _JOB_PAIRS[str(f)] = (stamp, out)
    while len(_JOB_PAIRS) > 2000:
        _JOB_PAIRS.pop(next(iter(_JOB_PAIRS)))
    return out


def _labelled(store):
    """keys (mesh, {orientation a, orientation b}) of the labelled orientation pairs: a pair is asked once, whichever
    job it comes from"""
    out, recs = set(), {}
    for r in store.labels("orient_pair"):
        ra, rb, mesh = r.get("Ra"), r.get("Rb"), r.get("mesh")
        if ra is None or rb is None or not mesh:                 # a label of schema 1: from its job record
            jid = str(r.get("job"))
            if jid not in recs:
                recs[jid] = store.job(jid)
            part = _part(recs[jid], r.get("part"))
            cand = {c["i"]: c for c in (part or {}).get("candidates", [])}
            if r.get("ia") not in cand or r.get("ib") not in cand:
                continue
            ra, rb, mesh = cand[r["ia"]]["R"], cand[r["ib"]]["R"], part["mesh"]
        out.add((mesh, frozenset((_okey(ra), _okey(rb)))))
    return out


def next_pairs(store, n=1, seed=None, job=None):
    """orientation pairs worth labelling: two candidates of one logged part whose learnable terms differ but whose
    current scores (rule-book weights x the newest model's multipliers, plus the L1 terms) are close - the model is
    least sure there. One pair per mesh and two orientations over all jobs (from the newest job); pairs already
    labelled are skipped. Pairs of runs flagged for a bad orientation come first among equals. The parts take turns
    (knapsack 6.1): the most uncertain pair of every part (mesh), the parts ordered by it, then the second of every
    part, ... - a part with many near-equal orientations (a cube, a tube, a ring) no longer fills the queue."""
    store = as_store(store)
    rng = random.Random(seed)
    mult = (store.model() or {}).get("orient") or {}
    mv = np.array([_clip(mult.get(k, 1.0)) for k in ORIENT_TERMS])
    done = _labelled(store)
    flagged = {r.get("job") for r in store.labels("run_flag") if "orientation" in (r.get("reasons") or [])}
    pool = {}
    for f in store.job_files(job):
        for e in _job_pairs(f):
            if e[0] not in done:
                pool[e[0]] = e
    pool = list(pool.values())
    score = [(abs(float(e[5] @ mv) + e[6]) / (1.0 + e[7]) + 0.05 * rng.random()) * (0.5 if e[1] in flagged else 1.0)
             for e in pool]
    by_part = {}
    for i in sorted(range(len(pool)), key=score.__getitem__):
        by_part.setdefault(pool[i][2].get("mesh") or pool[i][2].get("key"), []).append(i)
    groups = sorted(by_part.values(), key=lambda g: score[g[0]])
    turns = [g[r] for r in range(max(map(len, groups), default=0)) for g in groups if r < len(g)]
    out = []
    for i in turns[:max(0, int(n))]:
        _, jid, part, a, b = pool[i][:5]
        if rng.random() < 0.5:
            a, b = b, a
        out.append(dict(job=jid, part=part["key"], name=part["name"], mesh=part["mesh"], ia=a["i"], ib=b["i"],
                        Ra=a["R"], Rb=b["R"], pen_a=a["pen"], pen_b=b["pen"], terms_a=a["terms"], terms_b=b["terms"]))
    return out


def label_pair(store, pair, winner, note="", defects=()):
    """store the user's choice for a pair from next_pairs: winner 'a', 'b', 'tie' or 'both_bad'"""
    if winner not in ("a", "b", "tie", "both_bad"):
        raise ValueError("winner must be a, b, tie or both_bad")
    rec = store.job(pair["job"])
    part = _part(rec, pair["part"])
    if part is None:
        raise ValueError("unknown job / part")
    cand = {c["i"]: c for c in part["candidates"]}
    ia, ib = int(pair["ia"]), int(pair["ib"])
    if ia == ib or ia not in cand or ib not in cand:
        raise ValueError("two different candidate orientations of the part expected")
    return store.add_label(dict(kind="orient_pair", job=rec["id"], part=part["key"], mesh=part["mesh"], ia=ia, ib=ib,
                                Ra=cand[ia]["R"], Rb=cand[ib]["R"], winner=winner, weights=part["weights"],
                                terms_a=cand[ia]["terms"], terms_b=cand[ib]["terms"],
                                note=str(note)[:NOTE_CAP], defects=[d for d in defects if d in DEFECTS]))


def label_print(store, job, part, copy, ok, defects=(), note=""):
    defects = [d for d in defects if d in DEFECTS]
    return store.add_label(dict(kind="print", job=job, part=part, copy=int(copy), ok=bool(ok) and not defects,
                                defects=defects, note=str(note)[:NOTE_CAP]))


def label_build(store, job, rating, defects=(), note=""):
    return store.add_label(dict(kind="build", job=job, rating=int(np.clip(int(rating), 1, 5)),
                                defects=[d for d in defects if d in BUILD_DEFECTS], note=str(note)[:NOTE_CAP]))


# =========================================================================== rated / flagged runs, layout edits
def _rating(v):
    """a rating 1-5 or None; anything else raises ValueError"""
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise ValueError("rating 1-5 expected")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError("rating 1-5 expected")
    if not math.isfinite(f) or f != int(f) or not 1 <= f <= 5:
        raise ValueError("rating 1-5 expected")
    return int(f)


def flag_run(store, job_id, rating=None, reasons=(), comment="", private=False):
    """a packing run rated or flagged by the user ('Rate / flag this run' in the Result step): label kind run_flag with
    a rating 1-5 (optional), reasons (FLAG_REASONS; unknown ones are dropped) and a comment. The job must be in the
    store. A rating trains the build-score multipliers like a printed build's (pairs among the rated runs with the same
    J0 and J1); reasons and comment are kept for review (flags table, the training box) and pairs of runs flagged for
    a bad orientation are offered for labelling first. private: the user saw the offer to share and did not consent -
    the label ('private': true) is never sent to the knapsack team, also not with a later consented share of the run
    (knapsack_share). Returns the label id."""
    store = as_store(store)
    rec = store.job(job_id) if _id_ok(job_id) else None
    if rec is None:
        raise ValueError("unknown job")
    rating = _rating(rating)
    if isinstance(reasons, str):
        reasons = [reasons]
    rs = []
    for x in reasons or ():
        if x in FLAG_REASONS and x not in rs:
            rs.append(x)
    comment = str(comment or "")[:COMMENT_CAP]
    if rating is None and not rs and not comment.strip():
        raise ValueError("a rating, a reason or a comment expected")
    lab = dict(kind="run_flag", job=rec["id"], rating=rating, reasons=rs, comment=comment)
    if private:
        lab["private"] = True
    return store.add_label(lab)


def _small(v, depth=0):
    """a small plain-JSON copy of v (moves of the editor): strings <= 200 characters, lists <= 50, depth <= 3; other
    values dropped (None)"""
    if v is None or isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v if math.isfinite(v) else None
    if isinstance(v, str):
        return v[:200]
    if depth >= 3:
        return None
    if isinstance(v, (list, tuple)):
        return [_small(x, depth + 1) for x in list(v)[:50]]
    if isinstance(v, dict):
        return {str(k)[:40]: _small(x, depth + 1) for k, x in list(v.items())[:40]}
    return None


def _move_copy(m):
    """an editor move (knapsack_edit.clean_moves: {op: move, part, d} | {op: rotate, part, deg, axis x / y} | {op:
    orient, part, R}) as a small exact JSON copy - an orient's 3 x 3 R whole (_small would cut it at depth 3); None for
    anything else"""
    if not isinstance(m, dict) or not isinstance(m.get("part"), str) or not m["part"]:
        return None
    op, part = m.get("op"), m["part"][:300]
    try:
        if op == "move":
            d = [round(float(x), 4) for x in m["d"]]
            return dict(op="move", part=part, d=d) if len(d) == 3 and all(map(math.isfinite, d)) else None
        if op == "rotate":
            deg = float(m["deg"])
            if not math.isfinite(deg) or isinstance(m["deg"], bool):
                return None
            out = dict(op="rotate", part=part, deg=int(deg) if deg == int(deg) else round(deg, 4))
            if m.get("axis") in ("x", "y"):
                out["axis"] = m["axis"]
            elif m.get("axis") not in (None, "z"):
                return None
            return out
        if op == "orient":
            R = np.asarray(m["R"], float)
            return dict(op="orient", part=part, R=np.round(R, 6).tolist()) if R.shape == (3, 3) and \
                np.isfinite(R).all() else None
    except (KeyError, TypeError, ValueError):
        return None
    return None


def _objective(o):
    """the part of summary.objective a layout-edit label keeps: J, the tiers, the terms and the raw terms"""
    if not isinstance(o, dict):
        return None
    num = lambda d: {str(k)[:40]: float(v) for k, v in d.items() if _finite(v)} if isinstance(d, dict) else None
    out = {}
    if _finite(o.get("J")):
        out["J"] = float(o["J"])
    for k in ("terms", "terms_raw"):
        if isinstance(o.get(k), dict):
            out[k] = num(o[k])
    tr = o.get("tiers")
    if isinstance(tr, dict):
        out["tiers"] = {k: float(tr[k]) for k in ("J0", "J1", "J1_raw", "Js", "r", "soft_cap", "slope")
                        if _finite(tr.get(k))}
        if isinstance(tr.get("J1_terms"), dict):
            out["tiers"]["J1_terms"] = num(tr["J1_terms"])
    return out


def _layout(d, what):
    """a layout of a layout-edit label: {parts: [{name, template, rx_deg, ry_deg, rz_deg, tx, ty, tz}], objective}"""
    if not isinstance(d, dict) or not isinstance(d.get("parts"), list):
        raise ValueError(f"{what}: {{parts, objective}} expected")
    if len(d["parts"]) > 20000:
        raise ValueError(f"{what}: too many parts")
    parts = []
    for p in d["parts"]:
        if not isinstance(p, dict) or not isinstance(p.get("name"), str) or not p["name"]:
            raise ValueError(f"{what}: every part needs a name")
        # template: the part's name, or its file name - never a folder path (a shared label carries no file paths)
        e = dict(name=p["name"][:300], template=re.split(r"[/\\]", str(p.get("template") or ""))[-1][:300])
        for k in EDIT_KEYS:
            try:
                v = float(p.get(k))
            except (TypeError, ValueError):
                raise ValueError(f"{what}: {k} of {e['name']} must be a number")
            if not math.isfinite(v):
                raise ValueError(f"{what}: {k} of {e['name']} must be finite")
            e[k] = round(v, 4)
        for k, v in p.items():                                   # the editor's small extras (copy, ok, spin flag ...)
            if k not in e and isinstance(k, str) and len(k) <= 40 and len(e) < 24 and (
                    isinstance(v, bool) or _finite(v) or isinstance(v, str)):
                e[k] = v[:200] if isinstance(v, str) else v
        parts.append(e)
    return dict(parts=parts, objective=_objective(d.get("objective")))


def label_layout_edit(store, job_id, original, edited, moves, note="", source="result"):
    """a layout the user improved by hand (the editor of the Result step, or a training box of the Learning view):
    label kind layout_edit. original / edited = {"parts": [{"name", "template", "rx_deg", "ry_deg", "rz_deg", "tx",
    "ty", "tz"}, ...], "objective": summary.objective}; moves = the editor's moves (kept small). For training the
    edited layout beats the original as a build pair over BUILD_TERMS (objective.terms_raw), when both have the same
    J0 and J1 - only the newest edit of a job and source counts: an edit saved again replaces the earlier one, and an
    edit without moves (the Result step's reset to the packed layout) withdraws it. The job must be in the store. The
    moves of the editor are kept exactly (_move_copy: an adjustment trail is judged against them, _adjustments), other
    values small. Returns the label id."""
    store = as_store(store)
    rec = store.job(job_id) if _id_ok(job_id) else None
    if rec is None:
        raise ValueError("unknown job")
    if source not in EDIT_SOURCES:
        raise ValueError("source must be 'result' or 'training'")
    o, e = _layout(original, "original"), _layout(edited, "edited")
    if moves is not None and not isinstance(moves, (list, tuple)):
        raise ValueError("moves: a list expected")
    mv = [_move_copy(m) or _small(m) for m in list(moves or [])[:5000]]
    return store.add_label(dict(kind="layout_edit", job=rec["id"], source=source, original=o, edited=e, moves=mv,
                                n_moves=len(mv), note=str(note or "")[:NOTE_CAP]))


def orient_ratings(store, job_id, part_key, Rs):
    """the rule-book ratings (knapsack_rules.rate_orientation with O-XSEC, no face map) of a logged part in the
    rotations Rs, computed here from the stored mesh, the record's rules and settings - the template of the training
    box and of the app's /api/learn/rate (knapsack_edit.record_template_cached). Returns (ratings, weights, record,
    part, copy of a copy name). ValueError for an unknown job / part, a mesh that is not stored or a bad rotation."""
    try:
        import knapsack_edit as ke
    except Exception as ex:                                      # pragma: no cover - part of knapsack
        raise ValueError(f"orientation not rated: knapsack_edit could not be loaded ({type(ex).__name__}: {ex})")
    try:
        t, s, rec, part, cp = ke.record_template_cached(as_store(store), job_id, part_key)
    except LookupError as ex:
        raise ValueError(str(ex))
    prio = pr.part_weights(t, s)
    out = []
    for R in Rs:
        try:
            out.append(pr.rate_orientation(t, R, s, prio, with_xsec=True, mask=False, issues=False))
        except ValueError as ex:
            raise ValueError(f"orientation: {ex}")
    return out, prio, rec, part, cp


def label_orient_edit(store, job_id, part_key, R_from, R_to, winner="to", copy=None, source="label", note="",
                      defects=(), full=False, seen=None):
    """the user turned a logged part from orientation R_from to R_to and says which one is better: label kind
    orient_edit (winner 'to' = the new orientation, 'from', or 'tie'). Both orientations are rated again here with
    the same template and settings (orient_ratings: the stored mesh, the rule book) - no term is taken from the
    caller, and never a logged candidate's terms (they come from the original file and the packer's rounding).
    It trains like an orientation pair (_orient_rows): learnable terms only, L1 terms as the fixed offset, nothing
    when the terms differ by less than MIN_DIFF (the label says so: learnable false) - a turn about Z mostly changes
    nothing. Not learnable either (the reason in 'why') when the L1 offset is not the one the user saw: a record that
    kept no face roles of a part that has some (schema < 4, faces_lost), or seen = (terms of R_from, terms of R_to)
    as the server rated them for the user (the Result step: the job's own template) whose L1 terms differ from these
    by more than L1_SEEN_TOL - else the label could teach the multipliers what a face role decided. part_key: the
    record's part key or a copy name; copy: the copy it was turned in (None in the Label tab). source: label (Label
    tab), training (training box), result (Result step). Returns the label id (full=True: the stored label)."""
    store = as_store(store)
    if not _id_ok(job_id) or store.job(job_id) is None:
        raise ValueError("unknown job")
    if winner not in ORIENT_WINNERS:
        raise ValueError("winner must be to, from or tie")
    if source not in ORIENT_SOURCES:
        raise ValueError("source must be label, training or result")
    turn, rec = _rate_turn(store, job_id, part_key, R_from, R_to, copy, seen)
    why = turn.pop("why", "")
    lab = dict(kind="orient_edit", job=rec["id"], part=turn.pop("part"), mesh=turn.pop("mesh"), copy=turn.pop("copy"),
               source=source, winner=winner, **turn)
    lab.update(note=str(note or "")[:NOTE_CAP], defects=[x for x in defects or () if x in DEFECTS])
    if why:
        lab["why"] = why
    lid = store.add_label(lab)
    return dict(lab, id=lid) if full else lid


def _rate_turn(store, job_id, part_key, R_from, R_to, copy=None, seen=None):
    """a part of a logged job turned from R_from to R_to, rated as label_orient_edit rates it (orient_ratings: the
    stored mesh, the record's rules and settings, the rule book): (dict(part, mesh, copy, R_from, R_to, weights,
    terms_from, terms_to, pen_from, pen_to, d, learnable, why), record). learnable: d >= MIN_DIFF and the L1 offset is
    the one the user saw ('why' says when it is not: faces_lost, or seen differs by more than L1_SEEN_TOL).
    ValueError for an unknown job / part / copy or a bad rotation."""
    (ra, rb), prio, rec, part, cp = orient_ratings(store, job_id, part_key, (R_from, R_to))
    copies = {int(c["copy"]) for c in part.get("copies") or [] if _id_int(c.get("copy"))}
    if copy is None:
        copy = cp
    if copy is not None:
        try:
            copy = int(copy)
        except (TypeError, ValueError):
            raise ValueError("copy: a copy number expected")
        if copy not in copies:
            raise ValueError(f"copy {copy} of {part.get('name')} is not in the job")
    tf, tt = _terms_vec(ra["terms"]), _terms_vec(rb["terms"])
    d = _diff(tf, tt)
    why = ""
    if faces_lost(part):
        why = "the job record keeps no face roles (an older record): U-FACE is not rated"
    elif seen is not None:
        off = max(abs(float((sv or {}).get(k, 0.0)) - float(tv.get(k, 0.0)))
                  for sv, tv in zip(seen, (tf, tt)) for k in L1_TERMS)
        if off > L1_SEEN_TOL:
            why = f"the stored part rates its face roles / load axis / holes apart from the job ({off:.2f})"
    out = dict(part=part["key"], mesh=part["mesh"], copy=copy, R_from=np.round(np.asarray(ra["R"]), 6).tolist(),
               R_to=np.round(np.asarray(rb["R"]), 6).tolist(),
               weights={k: round(float(prio.get(k, 0.0)), 4) for k in ORIENT_TERMS}, terms_from=tf, terms_to=tt,
               pen_from=round(float(ra["penalty"]), 4), pen_to=round(float(rb["penalty"]), 4), d=round(float(d), 4),
               learnable=bool(d >= MIN_DIFF and not why))
    if why:
        out["why"] = why
    return out, rec


# =========================================================================== adjustments: every step in an editor
# The owner's request of 2026-12-03 ("learn from every adjustment made in the sand box"): each validation of an editor
# (the training box, the Result step's Edit layout) whose layout is valid and differs from the session's last recorded
# one appends a step to the session's trail - one label line of kind 'adjustment' (labels.jsonl: the export zip, the
# merge of stores, the dataset and the job / source rules of layout_edit work on it as on every label; it is never
# shared, knapsack_share leaves it out). A step keeps the moves as a difference to the step before (keep, add, move:
# the moves list after it is the first `keep` moves of the one before, then `add`, then `move`), the layout's
# objective (J, tiers, raw terms) and, for a turn beyond a Z spin, both orientations rated as an orient_edit label is.
_ADJ_SESS = OrderedDict()        # (learning folder, session) -> dict(job, source, moves, step, seq): the last step
_ADJ_COUNT = {}                  # learning folder -> adjustment steps in its labels.jsonl (counted once, then kept)
_ADJ_LOCK = threading.Lock()


def _session_ok(s):
    return isinstance(s, str) and SESSION_RE.fullmatch(s) is not None


def _adj_count(store):
    """the adjustment steps of a store (labels.jsonl read once per process and folder, then counted here)"""
    root = str(store.root)
    n = _ADJ_COUNT.get(root)
    if n is None:
        f = store._p("labels.jsonl")
        try:
            n = f.read_bytes().count(b'"kind":"adjustment"') if f.exists() else 0
        except OSError:
            n = 0
        _ADJ_COUNT[root] = n
    return n


def _session_tail(store, session):
    """the last recorded step of a session in the store (after a restart of the app): dict(job, source, moves, step,
    seq) - moves None when the trail cannot be rebuilt (the next step stores its whole list) - or None"""
    f = store._p("labels.jsonl")
    if not f.exists():
        return None
    needle = json.dumps(session)
    steps = []
    for line in f.read_text().splitlines():
        if needle not in line or '"adjustment"' not in line:
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("kind") == "adjustment" and r.get("session") == session:
            steps.append(r)
    if not steps:
        return None
    steps.sort(key=lambda r: r.get("step") if _id_int(r.get("step")) else -1)
    last = steps[-1]
    return dict(job=str(last.get("job")), source=str(last.get("source")), moves=_trail_states(steps)[-1],
                step=last.get("step") if _id_int(last.get("step")) else len(steps) - 1, seq=None)


def adjustment_plan(store, job_id, source, session, moves, seq=None, resets=None):
    """the next step of an editing session (call it after a validation whose layout is valid): (plan, info). plan:
    the step to record (record_adjustment; it holds prev / moves, the lists before and after, which are not stored) or
    None - the moves are the session's last recorded ones, an older request answered late (seq: the client's request
    number, not above the last one), the session holds ADJ_CAP steps or the store ADJ_STORE_CAP. info: dict(session,
    steps = the adjustments recorded in the session so far, capped). The plan reserves its step at once (cheap, no
    file is written): a validation does not wait for the rating of a turn. The first validation of a session is its
    step 0, the layout the editor opened with; it - and a step whose step before is not known (adjustment_lost, a
    trail that cannot be rebuilt) - stores its whole moves list as `add` and no `move`: it is no adjustment of its own.
    resets: the client's count of resets (reset to the packed layout, discard to the saved one) in the session so far,
    stored with the step - a step whose count is higher than the step before's follows a reset (_adjustments).
    ValueError for a bad job id, source, session or move."""
    store = as_store(store)
    if not _id_ok(job_id):
        raise ValueError("unknown job")
    if source not in EDIT_SOURCES:
        raise ValueError("source must be 'result' or 'training'")
    if not _session_ok(session):
        raise ValueError("session: 1-64 letters, digits, _ or - expected")
    mv = [_move_copy(m) for m in moves or []]
    if any(m is None for m in mv):
        raise ValueError("moves: the editor's moves expected")
    seq = seq if _id_int(seq) else None
    resets = resets if _id_int(resets) and resets >= 0 else None
    key = (str(store.root), session)
    with _ADJ_LOCK:
        s = _ADJ_SESS.get(key)
        if s is None:
            s = _session_tail(store, session) or dict(job=job_id, source=source, moves=None, step=-1, seq=None)
            _ADJ_SESS[key] = s
            while len(_ADJ_SESS) > 256:
                _ADJ_SESS.popitem(last=False)
        else:
            _ADJ_SESS.move_to_end(key)
        if s["job"] != job_id or s["source"] != source:
            raise ValueError("session: of another job or editor")
        info = dict(session=session, steps=max(0, s["step"]), capped=False)
        if seq is not None and s["seq"] is not None and seq <= s["seq"]:
            return None, info
        if seq is not None:
            s["seq"] = seq
        if s["moves"] is not None and mv == s["moves"]:
            return None, info
        n = _adj_count(store)
        if s["step"] >= ADJ_CAP or n >= ADJ_STORE_CAP:
            info["capped"] = True
            return None, info
        prev = s["moves"]
        keep = 0
        if prev is not None:
            while keep < min(len(prev), len(mv)) and prev[keep] == mv[keep]:
                keep += 1
        tail = mv[keep:]
        if prev is None:                                          # no step before: the whole list, no move of its own
            add, move = tail, None
        else:
            add, move = tail[:-1], (tail[-1] if tail else None)
        plan = dict(job=job_id, source=source, session=session, step=s["step"] + 1, keep=keep, n_moves=len(mv),
                    add=add, move=move, prev=list(prev or []), moves=mv)
        if resets is not None:
            plan["resets"] = resets
        s.update(moves=mv, step=plan["step"])
        _ADJ_COUNT[str(store.root)] = n + 1
        info["steps"] = plan["step"]
        return plan, info


def _adj_objective(o):
    """the objective an adjustment step keeps: J, the numbers of the tiers and the raw terms, rounded (what a build
    pair reads; layout_edit's 'objective' without the compressed terms and J1_terms)"""
    ob = _objective(o) or {}
    out = {}
    if "J" in ob:
        out["J"] = round(ob["J"], 4)
    tr = {k: round(v, 4) for k, v in (ob.get("tiers") or {}).items() if k != "J1_terms"}
    if tr:
        out["tiers"] = tr
    if ob.get("terms_raw"):
        out["terms_raw"] = {k: round(v, 4) for k, v in ob["terms_raw"].items()}
    return out


def adjustment_turn(store, job_id, part_key, R_from, R_to, copy=None, seen=None):
    """the turn of an adjustment step that turned a part beyond a Z spin: both orientations rated as an orient_edit
    label rates them (_rate_turn: the stored mesh, the rule book; seen = the terms the editor showed, for the L1
    check) - rated when the step is recorded, so training reads terms only. ValueError as label_orient_edit."""
    store = as_store(store)
    if not _id_ok(job_id) or store.job(job_id) is None:
        raise ValueError("unknown job")
    return _rate_turn(store, job_id, part_key, R_from, R_to, copy, seen)[0]


def record_adjustment(store, plan, objective, turn=None):
    """append the step of adjustment_plan to the store: label kind 'adjustment' with job, source, session, step,
    keep / add / move (the moves list after the step: the first keep moves of the step before, add, move), n_moves,
    objective (_adj_objective of summary.objective) and turn (adjustment_turn, a turn beyond a Z spin). No mesh and
    no layout. Returns the label id."""
    store = as_store(store)
    rec = dict(kind="adjustment", job=plan["job"], source=plan["source"], session=plan["session"], step=plan["step"],
               keep=plan["keep"], n_moves=plan["n_moves"])
    if _id_int(plan.get("resets")):
        rec["resets"] = plan["resets"]
    if plan.get("add"):
        rec["add"] = plan["add"]
    if plan.get("move") is not None:
        rec["move"] = plan["move"]
    rec["objective"] = _adj_objective(objective)
    if turn:
        rec["turn"] = turn
    return store.add_label(rec)


def adjustment_info(store, session):
    """dict(session, steps, capped) of a session this process records (None when it has none)"""
    with _ADJ_LOCK:
        s = _ADJ_SESS.get((str(as_store(store).root), session))
        return None if s is None else dict(session=session, steps=max(0, s["step"]), capped=s["step"] >= ADJ_CAP)


def adjustment_lost(store, session):
    """a planned step of the session was not written (the app's worker failed): its next step stores its whole moves
    list (adjustment_plan), so the trail can be rebuilt again from there on (_trail_states)"""
    with _ADJ_LOCK:
        s = _ADJ_SESS.get((str(as_store(store).root), session))
        if s is not None:
            s["moves"] = None


# =========================================================================== training rows
def _orient_edits(labels):
    """the orient_edit labels that count, in label order. A label of the Label tab: once per turn (the same part, copy
    and pair of rotations saved again counts with its newest label). A label of a saved layout (Result step, training
    box) belongs to that save, which stores its layout_edit first and then one orient_edit per part it turned: as for
    layout_edit only the newest save of a job and source counts - a later save (a later layout_edit of the same job
    and source) replaces its labels, the packed layout saved again (no moves, no turn) withdraws them - and within it
    one label per copy."""
    last = {}
    for n, r in enumerate(labels):
        if r.get("kind") == "layout_edit":
            last[(str(r.get("job")), str(r.get("source")))] = n
    newest = {}
    for n, r in enumerate(labels):
        if r.get("kind") != "orient_edit":
            continue
        jid, src = str(r.get("job")), str(r.get("source"))
        if src in EDIT_SOURCES:
            if last.get((jid, src), -1) > n:                    # a later save of the layout replaced it
                continue
            key = (jid, src, str(r.get("part")), str(r.get("copy")))
        else:
            try:
                key = (jid, src, str(r.get("part")), str(r.get("copy")), _okey(r.get("R_from")), _okey(r.get("R_to")))
            except (TypeError, ValueError):
                continue
        newest.pop(key, None)
        newest[key] = r
    return list(newest.values())


def _label_weights(store, r, recs):
    """the rule-book weights of an orientation label (labels of schema 1 copied them with the job's learned
    multipliers in)"""
    if int(r.get("schema") or 1) >= 2:
        return r.get("weights") or {}
    jid = str(r.get("job"))
    if jid not in recs:
        recs[jid] = store.job(jid)
    return _unscale(r.get("weights"), ((recs[jid] or {}).get("learned") or {}).get("orient"))


def _orient_rows(store, labels=None, adj=None, recs=None):
    """the orientation model's training rows: dict(x over ORIENT_TERMS (_pair_x), y = 1 if a is better, kind 'pair' |
    'orient_edit' | 'print' | 'adjust_turn' (a turn of an adjustment trail, _adjustments; adj: computed here when not
    given), o = the fixed L1 offset, group = the part's mesh (cross-validation keeps a part together), label = the
    label id(s), job, part, d = the term difference). Pairs without a learnable difference teach nothing and are left
    out (of training, the counts and the agreement)."""
    lab = store.labels() if labels is None else labels
    rows, recs = [], ({} if recs is None else recs)
    for r in lab:
        if r.get("kind") != "orient_pair" or r.get("winner") not in ("a", "b"):
            continue
        # the terms and weights of the two candidates in the job record (what label_pair copied into the label; a
        # label from elsewhere could carry any numbers) - the label's own only when its record is gone
        jid = str(r.get("job"))
        if jid not in recs:
            recs[jid] = store.job(jid)
        part = _part(recs[jid], r.get("part")) or {}
        cand = {c.get("i"): c for c in part.get("candidates") or [] if isinstance(c, dict) and _id_int(c.get("i"))}
        ia, ib = r.get("ia"), r.get("ib")
        if part.get("weights") and _id_int(ia) and _id_int(ib) and ia in cand and ib in cand and ia != ib:
            ta, tb, w = cand[r["ia"]].get("terms") or {}, cand[r["ib"]].get("terms") or {}, part["weights"]
        else:
            ta, tb, w = r.get("terms_a") or {}, r.get("terms_b") or {}, _label_weights(store, r, recs)
        d = _diff(ta, tb)
        if d < MIN_DIFF:
            continue
        x, o = _pair_x(w, ta, tb)
        rows.append(dict(x=x, y=1.0 if r["winner"] == "a" else 0.0, kind="pair", o=o,
                         group=str(r.get("mesh") or f"{r.get('job')}/{r.get('part')}"), label=str(r.get("id")),
                         job=str(r.get("job")), part=str(r.get("part")), d=d))
    # orientation edits (label_orient_edit): the user's orientation 'to' against the one it was turned from, as a pair
    # - the terms the label stored, which the server computed for both sides from the stored mesh (no logged candidate
    # has them), the weights of the job record like an orientation pair's; only the labels that count (_orient_edits)
    for r in _orient_edits(lab):
        if r.get("winner") not in ("to", "from") or r.get("learnable") is False:
            continue
        ta, tb = r.get("terms_to"), r.get("terms_from")
        if not isinstance(ta, dict) or not isinstance(tb, dict):
            continue
        jid = str(r.get("job"))
        if jid not in recs:
            recs[jid] = store.job(jid)
        part = _part(recs[jid], r.get("part")) or {}
        w = part.get("weights") or r.get("weights") or {}
        try:
            d = _diff(ta, tb)
            if d < MIN_DIFF:
                continue
            x, o = _pair_x(w, ta, tb)
        except (TypeError, ValueError):
            continue
        rows.append(dict(x=x, y=1.0 if r["winner"] == "to" else 0.0, kind="orient_edit", o=o,
                         group=str(r.get("mesh") or f"{jid}/{r.get('part')}"), label=str(r.get("id")), job=jid,
                         part=str(r.get("part")), d=d))
    # print feedback: within one part, a copy that printed well beats a copy in another orientation with defects -
    # if the two orientations differ in the terms of those defects (DEFECTS; a copy marked bad without a defect: in
    # any term). Defects no orientation term explains (elephant skin, other) give no pair.
    prints = {}
    for r in lab:
        if r.get("kind") != "print":
            continue
        try:
            prints.setdefault((str(r.get("job")), str(r.get("part"))), {})[int(r.get("copy"))] = r
        except (TypeError, ValueError):
            continue
    for (jid, key), cp in prints.items():
        if jid not in recs:
            recs[jid] = store.job(jid)
        part = _part(recs[jid], key)
        if part is None:
            continue
        cand = {c["i"]: c for c in part["candidates"]}
        orient = {c["copy"]: c["i"] for c in part["copies"]}
        good, bad, ids = set(), {}, {}                          # orientation -> the terms its defects point to
        for c, r in cp.items():
            if c not in orient:
                continue
            ids.setdefault(orient[c], []).append(str(r.get("id")))
            if r.get("ok"):
                good.add(orient[c])
            else:
                d = [x for x in r.get("defects") or [] if x in DEFECTS]
                bad.setdefault(orient[c], set()).update(
                    {k for x in d for k in DEFECTS[x]} if d else ORIENT_TERMS)
        for g in good:
            for b, terms in bad.items():
                if g == b or g not in cand or b not in cand or not terms:
                    continue
                ta, tb = cand[g]["terms"], cand[b]["terms"]
                if _diff(ta, tb) < MIN_DIFF or _diff(ta, tb, terms) < MIN_DIFF:
                    continue
                x, o = _pair_x(part["weights"], ta, tb)
                rows.append(dict(x=x, y=1.0, kind="print", o=o, group=str(part.get("mesh") or f"{jid}/{key}"),
                                 label=" ".join(ids[g][:3] + ids[b][:3]), job=jid, part=key, d=_diff(ta, tb)))
    # the turns of the editors' adjustment trails (a kept turn: 'to' beats 'from'; one taken back: 'from' beats 'to')
    rows += [dict(r) for r in (_adjustments(store, lab, recs) if adj is None else adj)["orient"]]
    return _finite_rows(rows)


def _id_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _finite_rows(rows):
    """the rows whose features and offset are finite numbers (a record of extreme values - e.g. terms of +-1e308 -
    makes x or o infinite or NaN, and one such row turns the whole fit into NaN)"""
    return [r for r in rows if np.isfinite(r["x"]).all() and math.isfinite(float(r["o"])) and math.isfinite(r["d"])]


def _pairs_from_labels(store):
    """(x, y, kind, offset) rows for the orientation model (v4 interface of _orient_rows)"""
    return [(r["x"], r["y"], r["kind"], r["o"]) for r in _orient_rows(store)]


# --------------------------------------------------------------------------- adjustment trails -> training pairs
def _trail_states(steps):
    """the moves list after every step of one session's trail (its adjustment labels in step order): the first `keep`
    moves of the step before, then `add`, then `move`. None where it cannot be rebuilt - a step missing, a count
    (n_moves) that does not match; a later step that stores its whole list (keep 0) is known again."""
    out, cur, last = [], None, None
    for r in steps:
        k, keep, n = r.get("step"), r.get("keep"), r.get("n_moves")
        add = r.get("add") if isinstance(r.get("add"), list) else []
        tail = list(add) + ([r["move"]] if isinstance(r.get("move"), dict) else [])
        if not (_id_int(k) and _id_int(keep) and keep >= 0):
            cur = None
        elif keep == 0:
            cur = tail
        elif cur is not None and last is not None and k == last + 1 and keep <= len(cur):
            cur = cur[:keep] + tail
        else:
            cur = None
        if cur is not None and (not _id_int(n) or len(cur) != n):
            cur = None
        out.append(cur)
        last = k if _id_int(k) else None
    return out


def _axis_rot(ax, deg):
    """the rotation by deg about the box axis x, y or z (as knapsack_edit turns a part: R_new = this @ R)"""
    t = math.radians(float(deg))
    c, s = round(math.cos(t), 12), round(math.sin(t), 12)
    if ax == "x":
        return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]])
    if ax == "y":
        return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]])
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])


def _pose0(part, R0):
    """a part's pose as packed: no shift, its packed rotation (absolute when the job record knows the copy, else the
    identity relative to it)"""
    R = (R0 or {}).get(part)
    return (0.0, 0.0, 0.0), (("abs", R) if R is not None else ("rel", _EYE3))


_EYE3 = np.eye(3)
_NAN3 = (math.nan, math.nan, math.nan)


def _move_poses(moves, R0=None):
    """{part: (shift, rotation)} after an editor moves list (from the packed layout): shift = the sum of the part's
    move vectors, (x, y, z) in mm (a turn keeps the part's XY centre and bottom, so this is where its box went),
    rotation = ('abs', R) from the packed R0[part] or an orient move, or ('rel', Q) relative to the packed one when R0
    does not know the part; the rotation None when a turn of the part cannot be read (an orient move without its R),
    the shift NaN when a move of it cannot"""
    out = {}
    for m in moves or ():
        if not isinstance(m, dict) or not isinstance(m.get("part"), str):
            continue
        p = m["part"]
        sh, rot = out.get(p) or _pose0(p, R0)
        op = m.get("op") or ("rotate" if "deg" in m else "orient" if "R" in m else "move")
        try:
            if op == "move":
                dx, dy, dz = (float(v) for v in m.get("d"))
                sh = (sh[0] + dx, sh[1] + dy, sh[2] + dz)
            elif op == "rotate":
                Rr = _axis_rot(m.get("axis") or "z", m.get("deg", 90))
                rot = None if rot is None else (rot[0], Rr @ rot[1])
            elif op == "orient":
                R = np.asarray(m.get("R"), float)
                rot = ("abs", R) if R.shape == (3, 3) and np.isfinite(R).all() else None
            else:
                rot = None
        except (TypeError, ValueError):
            sh, rot = _NAN3, None
        out[p] = (sh, rot)
    return out


def _same_rot(a, b):
    """True / False: two rotations of a part are the same / not; None when it cannot be told (one unknown, or one
    absolute and one relative to an unknown packed rotation)"""
    if a is None or b is None or a[0] != b[0]:
        return None
    return bool(np.abs(np.asarray(a[1]) - np.asarray(b[1])).max() < 1e-3)


def _judge(a, b, f):
    """where a part's final pose f lies between its pose a before a step and b after it: D(f, b) - D(f, a), with D =
    the distance of the shifts in mm + ADJ_TURN_MM when the rotations differ. < 0: nearer the step's result (kept),
    > 0: nearer its start (taken back); None when it cannot be told"""
    ds = math.dist(f[0], b[0]) - math.dist(f[0], a[0])
    ab = _same_rot(a[1], b[1])
    if not math.isfinite(ds) or ab is None:
        return None
    if ab:
        return ds
    fb, fa = _same_rot(f[1], b[1]), _same_rot(f[1], a[1])
    if fb is None or fa is None:
        return None
    return ds + ADJ_TURN_MM * (float(not fb) - float(not fa))


def _changed(pa, pb, R0):
    """the parts whose pose differs between two pose maps (_move_poses)"""
    out = []
    for p in sorted(set(pa) | set(pb)):
        a, b = pa.get(p) or _pose0(p, R0), pb.get(p) or _pose0(p, R0)
        if not all(abs(x - y) <= 1e-6 for x, y in zip(a[0], b[0])) or _same_rot(a[1], b[1]) is not True:
            out.append(p)
    return out


def _record_R0(rec):
    """{copy name '<part name>_<copy>' (the editors' part names): its packed rotation} of a job record"""
    out = {}
    for p in _dict(rec).get("parts") or []:
        for c in (p.get("copies") or []) if isinstance(p, dict) else []:
            if not isinstance(c, dict):
                continue
            try:
                R = np.asarray(c.get("R"), float)
            except (TypeError, ValueError):
                continue
            if R.shape == (3, 3) and np.isfinite(R).all():
                out[f"{p.get('name')}_{c.get('copy')}"] = R
    return out


_UNREAD = "?"                    # _pose_key: a pose that cannot be read


def _pose_key(p, pose, R0):
    """a part's pose (_move_poses) as a key: None at its packed pose, else (shift to 0.01 mm, rotation kind, rotation
    to 1e-3) - _UNREAD when it cannot be read"""
    sh, rot = pose
    if rot is None or not all(map(math.isfinite, sh)):
        return _UNREAD
    s = tuple(round(x, 2) + 0.0 for x in sh)
    if not any(s) and _same_rot(rot, _pose0(p, R0)[1]) is True:
        return None
    return s, rot[0], tuple((np.round(np.asarray(rot[1], float), 3) + 0.0).ravel().tolist())


def _layout_keys(labs, states, R0):
    """the layout after every step of a trail as a key (None where its moves are not known): the parts away from their
    packed pose with their poses (_pose_key) - two moves lists that put every part in the same place (a turn and its
    opposite, an orientation back to the packed one) have the same key; the moves' JSON when a pose cannot be read.
    Only the parts a step touched are worked out again (the moves after the kept ones)."""
    keys, poses = [], None
    for i, S in enumerate(states):
        if S is None:
            poses = None
        elif poses is None or i == 0 or states[i - 1] is None:
            poses = {p: _pose_key(p, ps, R0) for p, ps in _move_poses(S, R0).items()}
        else:
            kp = labs[i]["keep"]
            touched = {m.get("part") for m in states[i - 1][kp:] + S[kp:] if isinstance(m, dict)}
            poses = {p: c for p, c in poses.items() if p not in touched}
            poses.update({p: _pose_key(p, ps, R0) for p, ps in _move_poses(
                [m for m in S if isinstance(m, dict) and m.get("part") in touched], R0).items()})
        if poses is None:
            keys.append(None)
        elif _UNREAD in poses.values():
            keys.append(("moves",) + tuple(json.dumps(m, sort_keys=True, default=str) for m in S))
        else:
            keys.append(frozenset((p, c) for p, c in poses.items() if c is not None))
    return keys


def _row_ok(r):
    return bool(np.isfinite(r["x"]).all() and math.isfinite(float(r["o"])) and math.isfinite(r["d"]))


def _adjustments(store, labels, recs=None):
    """the training pairs of the editors' adjustment trails (record_adjustment): dict(build = rows of kind 'adjust',
    orient = rows of kind 'adjust_turn', counts = dict(adjustments (steps after the opening one), sessions, kept,
    undone, open, build_sessions = sessions with a build pair), steps = {label id: dict(judged, build, turn, reset)}).

    The steps of a session (job, source, session) are put back in order and their moves lists rebuilt (_trail_states).
    A reset ends a segment: the moves before it are judged against the state just before it, never all counted as
    taken back. A step follows a reset when the client's reset count (`resets`) is higher than the step before's and
    the step does not still hold all the moves of the step before; for steps without the count, when the moves went
    back to none from two or more. A reset whose next step is back at the layout before it (undone) ends nothing. A
    step that adds a move (it appends or changes one, and its layout - the parts' poses, _layout_keys - was not seen
    before in its segment: an undo, a redo, a turn and its opposite or a layout repeated teaches nothing new) gives a
    pair between the layout before it (the session's step before) and after it, judged against the segment's final
    state: the last state before the reset that ends it, or for the last segment the session's last recorded state -
    or the newest layout_edit of the job and source saved after the session's last step and before another session of
    the job and source recorded a step (a save from a later opening is not this session's). Over the parts the step
    moved (_judge: their shifts in mm, a turn ADJ_TURN_MM): when the final state is nearer the layout after the step,
    the move is still in it (kept) and the layout after the step beats the one before; nearer the one before, it was
    taken back (undone) and the layout before beats the one after; neither: no pair ('open').

    The pairs are made as their siblings: a build pair over BUILD_TERMS between the two steps' objectives (_obj_pair:
    the same J0 and J1 only, the other terms of J as the offset; group = the job) and, for a step that turned a part
    beyond a Z spin, an orientation pair of its rated turn as an orient_edit row (ORIENT_TERMS with the part's weights
    of the job record, the L1 terms as the offset; group = the part's mesh; not when the turn is not learnable): a kept
    turn says 'to' beats 'from' (y = 1), one taken back the opposite (y = 0). The fit has no row weights: x and the
    offset of an adjustment pair are scaled by ADJ_W (kept) or ADJ_UNDO_W (undone), as _leverage scales a pair - it
    still says which side is better and agrees or disagrees with any multipliers as before, but pulls less than a
    saved layout_edit, which stays a full-weight pair (and the row keeps the factor as 'w')."""
    recs = {} if recs is None else recs
    trails, edits, at = {}, {}, {}
    for n, r in enumerate(labels):
        k = r.get("kind")
        if k == "adjustment":
            trails.setdefault((str(r.get("job")), str(r.get("source")), str(r.get("session"))), []).append((n, r))
            at.setdefault((str(r.get("job")), str(r.get("source"))), []).append(n)
        elif k == "layout_edit":
            edits.setdefault((str(r.get("job")), str(r.get("source"))), []).append((n, r))
    build, orient, steps = [], [], {}
    counts = dict(adjustments=0, sessions=len(trails), kept=0, undone=0, open=0, build_sessions=0)
    for (jid, src, _), trail in trails.items():
        trail.sort(key=lambda e: (e[1]["step"] if _id_int(e[1].get("step")) else -1, e[0]))
        labs = [r for _, r in trail]
        counts["adjustments"] += sum(1 for r in labs if _id_int(r.get("step")) and r["step"] >= 1)
        states = _trail_states(labs)
        if jid not in recs:
            recs[jid] = store.job(jid) if _id_ok(jid) else None
        rec = recs[jid]
        R0 = _record_R0(rec)
        keys = _layout_keys(labs, states, R0)
        nm = [r.get("n_moves") if _id_int(r.get("n_moves")) else None for r in labs]
        rs = [r.get("resets") if _id_int(r.get("resets")) else None for r in labs]

        def reset(i):
            if rs[i] is not None and rs[i - 1] is not None:       # the client counts its resets (6.2)
                a, b = states[i - 1], states[i]
                # one since the step before - unless this step still holds all its moves (the reset undone at once)
                return rs[i] > rs[i - 1] and not (a is not None and b is not None and b[:len(a)] == a)
            return nm[i] == 0 and nm[i - 1] is not None and nm[i - 1] >= 2    # else: the moves back to none from 2+
        segs, cur = [], [0]
        for i in range(1, len(labs)):
            # a reset: a new segment from here - unless the step after it is back at the layout before it (undone)
            if reset(i) and not (i + 1 < len(labs) and keys[i + 1] is not None and keys[i + 1] == keys[i - 1]):
                segs.append(cur)
                cur = [i]
            else:
                cur.append(i)
        segs.append(cur)
        end = max(n for n, _ in trail)
        later = at[(jid, src)]                               # every step of the job and editor, in file order
        j = bisect.bisect_right(later, end)
        nxt = later[j] if j < len(later) else math.inf     # the first step of another session after this one's last
        # the layout saved after the session's last step, before another session of the job and editor went on
        newer = [r for n, r in edits.get((jid, src), []) if end < n < nxt]
        built = False
        for si, seg in enumerate(segs):
            for i in seg:
                steps[str(labs[i].get("id"))] = dict(judged="", build=False, turn=False, reset=si > 0 and i == seg[0])
            F = states[seg[-1]]
            if si == len(segs) - 1 and newer:
                F = newer[-1].get("moves") if isinstance(newer[-1].get("moves"), list) else None
            if F is None:
                continue
            pf = _move_poses(F, R0)
            seen = set()                                     # the layouts of the segment so far (_layout_keys)
            for pos, i in enumerate(seg):
                S, r, key = states[i], labs[i], keys[i]
                fresh = key is not None and key not in seen
                if key is not None:
                    seen.add(key)
                if pos == 0 or not fresh or not isinstance(r.get("move"), dict):
                    continue
                rp, prev = labs[seg[pos - 1]], states[seg[pos - 1]]
                if prev is None or not _id_int(r.get("step")) or rp.get("step") != r["step"] - 1:
                    continue
                # the parts the step touched (the moves after the kept ones); the others have the same pose before
                touched = {m.get("part") for m in prev[r["keep"]:] + S[r["keep"]:] if isinstance(m, dict)}
                mine = lambda mvs: [m for m in mvs if isinstance(m, dict) and m.get("part") in touched]
                pa, pb = _move_poses(mine(prev), R0), _move_poses(mine(S), R0)
                moved = _changed(pa, pb, R0)
                score = 0.0 if moved else None
                for p in moved:
                    j = _judge(pa.get(p) or _pose0(p, R0), pb.get(p) or _pose0(p, R0), pf.get(p) or _pose0(p, R0))
                    if j is None:
                        score = None
                        break
                    score += j
                info = steps[str(r.get("id"))]
                if score is None:
                    continue
                if abs(score) <= 1e-6:
                    info["judged"] = "open"
                    counts["open"] += 1
                    continue
                kept = score < 0
                info["judged"] = "kept" if kept else "undone"
                counts[info["judged"]] += 1
                w = ADJ_W if kept else ADJ_UNDO_W
                after, before = r.get("objective"), rp.get("objective")
                bp = _obj_pair(after, before) if kept else _obj_pair(before, after)
                if bp is not None:
                    x, o = bp
                    row = dict(x=x * w, y=1.0, kind="adjust", o=o * w, w=w, group=jid, label=str(r.get("id")), job=jid,
                               job_b=jid, part="", d=float(np.abs(x).sum()))
                    if _row_ok(row):
                        build.append(row)
                        info["build"] = built = True
                t = r.get("turn")
                if not isinstance(t, dict) or t.get("learnable") is False or not isinstance(t.get("terms_to"), dict) \
                        or not isinstance(t.get("terms_from"), dict):
                    continue
                part = _part(rec, t.get("part")) or {}
                try:
                    d = _diff(t["terms_to"], t["terms_from"])
                    if d < MIN_DIFF:
                        continue
                    x, o = _pair_x(part.get("weights") or t.get("weights") or {}, t["terms_to"], t["terms_from"])
                except (TypeError, ValueError, AttributeError):
                    continue
                row = dict(x=x * w, y=1.0 if kept else 0.0, kind="adjust_turn", o=o * w, w=w,
                           group=str(t.get("mesh") or part.get("mesh") or f"{jid}/{t.get('part')}"),
                           label=str(r.get("id")), job=jid, part=str(t.get("part")), d=d)
                if _row_ok(row):
                    orient.append(row)
                    info["turn"] = True
        counts["build_sessions"] += built
    return dict(build=build, orient=orient, counts=counts, steps=steps)


def _tier(b):
    """(J0, J1) of a build record (a record without tiers: J0 = its 'unplaced' term, J1 0 - the linear J before them)"""
    terms, tr = b.get("terms") or {}, b.get("tiers") or {}
    return float(tr.get("J0", terms.get("unplaced", 0.0)) or 0.0), float(tr.get("J1") or 0.0)


def _same_tier(a, b):
    return max(abs(x - y) for x, y in zip(a, b)) < 1e-3


def _rated_rows(store, ratings, kind, recs):
    """build pairs of rated layouts (the higher rating is the better): x_k = term_b,k - term_a,k over BUILD_TERMS,
    offset = the difference of the other (unscaled) terms of J. Only pairs with the same J0 and J1: the engine ranks
    two builds by J0, then J1, and only then by Js(r), which rises with r - so the multipliers inside r decide nothing
    between builds that differ in a part or an L1 unit, and the raw soft terms must not be fitted against them. Only
    pairs within one install (a central store holds many users, whose rating scales differ), each rated layout with
    the next RATED_WINDOW of its install in time (job ids start with the time): N rated layouts give at most
    N x RATED_WINDOW pairs, every pair while there are at most RATED_WINDOW + 1."""
    rated = {}
    n = 0
    for jid, r in ratings.items():
        if jid not in recs:
            recs[jid] = store.job(jid)
        rec = recs[jid] or {}
        b = rec.get("build") or {}
        terms = b.get("terms") or {}
        if terms and r.get("rating") is not None:
            rated.setdefault(str(rec.get("install") or ""), []).append(
                (int(r["rating"]), terms, _tier(b), jid, str(r.get("id"))))
            n += 1
    rows = []
    for runs in rated.values():
        runs.sort(key=lambda e: e[3])
        for i in range(len(runs)):
            for j in range(i + 1, min(len(runs), i + 1 + RATED_WINDOW)):
                a, b = (runs[i], runs[j]) if runs[i][0] > runs[j][0] else (runs[j], runs[i])
                if a[0] == b[0] or not _same_tier(a[2], b[2]):
                    continue
                ta, tb = a[1], b[1]
                x = np.array([float(tb.get(k, 0.0)) - float(ta.get(k, 0.0)) for k in BUILD_TERMS])
                if np.abs(x).sum() > 1e-9:
                    rows.append(dict(x=x, y=1.0, kind=kind, o=sum(float(tb.get(k, 0.0)) - float(ta.get(k, 0.0))
                                                                for k in set(ta) | set(tb) if k not in BUILD_TERMS),
                                     group=a[3], label=f"{a[4]} {b[4]}", job=a[3], job_b=b[3], part="",
                                     d=float(np.abs(x).sum())))
    return rows, n


def _obj_pair(a, b):
    """(x, o) of the build pair 'layout a beats layout b' from their objectives (terms_raw and tiers), or None when it
    teaches nothing: the raw terms or the tiers missing, a different J0 / J1, or no difference in BUILD_TERMS"""
    a, b = _dict(a), _dict(b)
    ta, tb = a.get("terms_raw"), b.get("terms_raw")
    if not isinstance(ta, dict) or not isinstance(tb, dict) or not ta or not tb or not a.get("tiers") \
            or not b.get("tiers") or not isinstance(a["tiers"], dict) or not isinstance(b["tiers"], dict):
        return None
    tier = lambda o: (float(o["tiers"].get("J0") or 0.0), float(o["tiers"].get("J1_raw", o["tiers"].get("J1")) or 0.0))
    try:
        if not _same_tier(tier(a), tier(b)):
            return None
        x = np.array([float(tb.get(k, 0.0)) - float(ta.get(k, 0.0)) for k in BUILD_TERMS])
        if np.abs(x).sum() <= 1e-9:
            return None
        o = sum(float(tb.get(k, 0.0)) - float(ta.get(k, 0.0)) for k in set(ta) | set(tb) if k not in BUILD_TERMS)
    except (TypeError, ValueError):
        return None
    return x, o


def _edit_pair(r):
    """the build pair of a layout-edit label (edited beats original), or None when it teaches nothing (_obj_pair)"""
    p = _obj_pair((r.get("edited") or {}).get("objective"), (r.get("original") or {}).get("objective"))
    if p is None:
        return None
    x, o = p
    return dict(x=x, y=1.0, kind="edit", o=o, group=str(r.get("job")), label=str(r.get("id")), job=str(r.get("job")),
                job_b=str(r.get("job")), part="", d=float(np.abs(x).sum()))


def _newest_edits(labels):
    """(job, source) -> its newest layout_edit label: a run edited and saved again counts once, with its newest edit,
    and an edit without moves (the Result step's reset to the packed layout) withdraws the earlier ones"""
    out = {}
    for r in labels:
        if r.get("kind") == "layout_edit":
            out[(str(r.get("job")), str(r.get("source")))] = r
    return out


def _newest(labels, kind, rated=False):
    """job -> its newest label of a kind (a build rated again counts once, with the newest rating); rated: only
    labels with a rating (a later flag without a rating keeps the earlier rating)"""
    out = {}
    for r in labels:
        if r.get("kind") == kind and (not rated or r.get("rating") is not None):
            out[str(r.get("job"))] = r
    return out


def _build_rows(store, labels=None, adj=None, recs=None):
    """the build-score model's training rows (kind 'build': printed builds rated in the print feedback; 'flag': runs
    rated in the Result step - pairs only within each kind, the two scales differ; 'edit': layout edits; 'adjust':
    the steps of the editors' adjustment trails, _adjustments) and the counts dict(rated_builds, rated_runs, edits,
    edit_pairs, adjustments, adjustment_sessions, adjust_pairs, adjust_turn_pairs, adjustment_pairs, adjust_units =
    the sessions with an adjustment build pair, units = rated builds + rated runs + edit pairs + adjust_units: a
    session counts once, as a layout edit does). adj: _adjustments of the same labels (computed here when not given)"""
    lab = store.labels() if labels is None else labels
    recs = {} if recs is None else recs
    r1, n1 = _rated_rows(store, _newest(lab, "build"), "build", recs)
    r2, n2 = _rated_rows(store, _newest(lab, "run_flag", rated=True), "flag", recs)
    edits = [r for r in lab if r.get("kind") == "layout_edit"]
    r3 = _finite_rows([p for p in map(_edit_pair, _newest_edits(edits).values()) if p is not None])
    r1, r2 = _finite_rows(r1), _finite_rows(r2)
    adj = _adjustments(store, lab, recs) if adj is None else adj
    r4 = [dict(r) for r in adj["build"]]
    _job_groups(r1 + r2 + r3 + r4)
    ac = adj["counts"]
    nu = ac.get("build_sessions", 0)
    return r1 + r2 + r3 + r4, dict(rated_builds=n1, rated_runs=n2, edits=len(edits), edit_pairs=len(r3),
                                   adjustments=ac["adjustments"], adjustment_sessions=ac["sessions"],
                                   adjust_pairs=len(r4), adjust_turn_pairs=len(adj["orient"]),
                                   adjustment_pairs=len(r4) + len(adj["orient"]), adjust_units=nu,
                                   units=n1 + n2 + len(r3) + nu)


def _job_groups(rows):
    """the cross-validation group of every build pair: the jobs linked by build pairs (a union-find over job and
    job_b), named by the smallest job id among them - so every pair that shares a job with a test pair is in the same
    fold, and no job of a test fold is seen in training (in practice: one install's rated layouts, or one job's
    edits)"""
    up = {}

    def root(j):
        while up.setdefault(j, j) != j:
            up[j] = up[up[j]]
            j = up[j]
        return j
    for r in rows:
        a, b = root(r["job"]), root(r.get("job_b") or r["job"])
        if a != b:
            up[max(a, b)] = min(a, b)
    for r in rows:
        r["group"] = root(r["job"])
    return rows


def _build_pairs(store):
    """(x, y, kind, offset) rows of the build-score model and the number of rated printed builds (v4 interface)"""
    rows, c = _build_rows(store)
    return [(r["x"], r["y"], r["kind"], r["o"]) for r in rows], c["rated_builds"]


# =========================================================================== the Bradley-Terry fit
def _arrays(rows, m):
    X = np.array([r[0] if isinstance(r, tuple) else r["x"] for r in rows], float).reshape(len(rows), m)
    y = np.array([r[1] if isinstance(r, tuple) else r["y"] for r in rows], float)
    o = np.array([(r[3] if len(r) > 3 else 0.0) if isinstance(r, tuple) else r["o"] for r in rows], float)
    return X, y, o


def _agree(X, y, o, m):
    """share of pairs in which the better one also scores better with multipliers m (a tie counts as a miss)"""
    if not len(y):
        return None
    return float((((X @ m + o) > 0) == (y > 0.5)).mean())


def _leverage(X, o, q=LEVERAGE[0], k=LEVERAGE[1], ref=None):
    """(X, o) with every pair whose largest |x_k| exceeds k x the q-quantile of the pairs' largest |x_k| scaled down to
    that cap - x and the offset together, so the pair still says which side is better and agrees or disagrees with
    any multipliers as before, but cannot outweigh the rest (in a logistic fit one pair pulls with |x|: a single
    label with terms 100 times the real ones would set a multiplier to its bound). ref: the rows the quantile is taken
    over (a bool mask: the full-weight labels - the adjustment pairs, small single steps scaled down by ADJ_W, would
    pull the cap down and cut the weight of every rated build; every row is capped); None or no row: all rows"""
    r = np.abs(X).max(1) if X.size else np.zeros(len(o))
    if not len(r):
        return X, o
    ref = None if ref is None else np.asarray(ref, bool)
    cap = k * float(np.quantile(r[ref] if ref is not None and ref.shape == r.shape and ref.any() else r, q))
    if not cap > 0:
        return X, o
    f = np.minimum(1.0, cap / np.maximum(r, 1e-300))
    return X * f[:, None], o * f


def _bt_fit(X, y, o, l2=L2_PRIOR, bounds=BOUNDS, beta_min=BETA_MIN["orient"], ref=None):
    """P(a better) = sigma(beta (x . m + offset)), m = exp(theta): first the scale beta with every multiplier 1 (the
    rule book; at least beta_min), then theta with beta fixed, bounded and pulled towards 0 by l2 |theta|^2. (Fitted
    together, beta grows as theta separates the labels and outweighs the pull: one label could reach the bounds.)
    ref: the full-weight rows the leverage cap is taken from (_leverage, _full_weight). Returns (theta, beta, used
    terms)."""
    from scipy.optimize import minimize, minimize_scalar
    from scipy.special import expit
    X, o = _leverage(X, o, ref=ref)
    used = np.abs(X).sum(0) > 1e-12
    lo, hi = math.log(bounds[0]), math.log(bounds[1])

    def nll(s, yf):                                              # -log-likelihood of y with p = sigma(s); stable form
        return float((np.logaddexp(0, -s) * yf + np.logaddexp(0, s) * (1 - yf)).sum())
    s0 = X.sum(1) + o
    b = max(beta_min, math.exp(minimize_scalar(lambda v: nll(math.exp(v) * s0, y), bounds=LOG_BETA,
                                               method="bounded").x))

    def f(th):
        m = np.exp(th)
        s = b * (X @ m + o)
        return nll(s, y) + l2 * float(th @ th), b * m * (X.T @ (expit(s) - y)) + 2 * l2 * th
    res = minimize(f, np.zeros(X.shape[1]), jac=True, method="L-BFGS-B",
                   bounds=[(lo, hi) if used[j] else (0.0, 0.0) for j in range(X.shape[1])])
    return res.x, b, used


def _full_weight(rows):
    """the rows that are full-weight labels (a bool mask): every row but an adjustment pair (its factor 'w')"""
    return np.array([not (isinstance(r, dict) and r.get("w") is not None) for r in rows], bool)


def fit_bt(rows, names, l2=L2_PRIOR, bounds=BOUNDS, beta_min=BETA_MIN["orient"]):
    """Bradley-Terry fit of (x, y, kind, offset) rows (_bt_fit). Returns (multipliers, beta, accuracy of the rule book,
    accuracy of the fit, cross-validated accuracy (5 random folds from 30 rows) or None)."""
    X, y, o = _arrays(rows, len(names))
    ref = _full_weight(rows)
    th, beta, used = _bt_fit(X, y, o, l2, bounds, beta_min, ref)
    base = _agree(X, y, o, np.ones(X.shape[1]))
    cv = None
    if len(y) >= CV_MIN:                                         # 5-fold cross-validation
        idx = np.random.default_rng(0).permutation(len(y))
        hits = []
        for f_ in range(CV_FOLDS):
            te = idx[f_::CV_FOLDS]; tr = np.setdiff1d(idx, te)
            t2, _, _ = _bt_fit(X[tr], y[tr], o[tr], l2, bounds, beta_min, ref[tr])
            hits.append(_agree(X[te], y[te], o[te], np.exp(t2)) * len(te))
        cv = float(sum(hits) / len(y))
    mult = {n: round(float(math.exp(t)), 3) for n, t, u in zip(names, th, used) if u}
    return mult, float(beta), base, _agree(X, y, o, np.exp(th)), cv


# =========================================================================== model plugins
class TrainingData:
    """the training pairs of a store per model kind: 'orient' (features over ORIENT_TERMS: w_k (term_b,k -
    term_a,k)) and 'build' (over BUILD_TERMS: term_b,k - term_a,k); a pair says 'a is better than b' when y = 1. Each
    row is a dict: x (numpy array), y, kind (pair, print, orient_edit, adjust_turn | build, flag, edit, adjust), o (the
    fixed, unscaled part of the score difference), group (cross-validation group: the part's mesh / the jobs linked by
    build pairs), label (label ids), job, part, d; an adjustment row also w, the factor its x and o are scaled by
    (ADJ_W / ADJ_UNDO_W, _adjustments). A score difference is s = x . m + o with the multipliers m (1 = the rule
    book): s > 0 means a scores better. store: the Store, for plugins that want more features
    (dataset(data.store))."""
    KINDS = ("orient", "build")
    TERMS = dict(orient=ORIENT_TERMS, build=BUILD_TERMS)

    def __init__(self, rows=None, store=None, counts=None):
        rows = rows or {}
        self.rows = {k: list(rows.get(k) or []) for k in self.KINDS}
        self.store, self.counts = store, dict(counts or {})
        self.terms = dict(self.TERMS)

    @classmethod
    def from_store(cls, store, labels=None):
        lab = store.labels() if labels is None else labels
        recs = {}
        adj = _adjustments(store, lab, recs)
        brows, counts = _build_rows(store, lab, adj, recs)
        return cls(dict(orient=_orient_rows(store, lab, adj, recs), build=brows), store, counts)

    def n(self, kind):
        return len(self.rows[kind])

    def arrays(self, kind):
        """(X, y, offset) of a kind as numpy arrays"""
        return _arrays(self.rows[kind], len(self.terms[kind]))

    def sources(self, kind):
        return [r["kind"] for r in self.rows[kind]]

    def groups(self, kind):
        return [r["group"] for r in self.rows[kind]]

    def take(self, kind, idx):
        """a TrainingData with the rows idx of one kind only"""
        return TrainingData({kind: [self.rows[kind][i] for i in idx]}, self.store, self.counts)

    def only(self, *kinds):
        return TrainingData({k: self.rows[k] for k in kinds}, self.store, self.counts)


class LearnModel:
    """the interface of a model plugin. fit(data: TrainingData) learns from the training pairs and returns self;
    predict(data=None) returns the multipliers {"orient": {term: m}, "build": {term: m}} (terms left out stay 1).
    The framework bounds every multiplier to BOUNDS and drops terms that are not learnable (bounded()), so a plugin
    can never switch a rule off or touch an L0 / L1 term; the packer reads nothing but these multipliers. describe()
    adds JSON information to the model file and its card. Register a plugin with register_model(cls) or pass it to
    train / evaluate (a class, an instance, a name of MODELS or 'module:Class')."""
    name = "base"
    version = "1"

    def __init__(self, **params):
        self.params = params

    def fit(self, data):
        raise NotImplementedError

    def predict(self, data=None):
        raise NotImplementedError

    def describe(self):
        return {}


class RuleBookModel(LearnModel):
    """the plain rule book: every multiplier 1 (the baseline of evaluate)"""
    name = "rulebook"

    def fit(self, data):
        return self

    def predict(self, data=None):
        return dict(orient={}, build={})


class BradleyTerryModel(LearnModel):
    """the default plugin: the Bradley-Terry fit of v4 (_bt_fit) per kind, scale first, then the log multipliers with
    an L2 pull towards the rule book. params: l2 (L2_PRIOR), bounds (BOUNDS)"""
    name = "bradley_terry"
    version = "4"

    def __init__(self, l2=L2_PRIOR, bounds=BOUNDS):
        super().__init__(l2=float(l2), bounds=[float(bounds[0]), float(bounds[1])])
        self.mult, self.beta = {}, {}

    def fit(self, data):
        self.mult, self.beta = {}, {}
        for kind in data.KINDS:
            if not data.n(kind):
                continue
            X, y, o = data.arrays(kind)
            th, b, used = _bt_fit(X, y, o, self.params["l2"], tuple(self.params["bounds"]), BETA_MIN[kind],
                                  _full_weight(data.rows[kind]))
            self.mult[kind] = {n: round(float(math.exp(t)), 3) for n, t, u in zip(data.terms[kind], th, used) if u}
            self.beta[kind] = float(b)
        return self

    def predict(self, data=None):
        return dict(orient=dict(self.mult.get("orient") or {}), build=dict(self.mult.get("build") or {}))

    def describe(self):
        return dict(scale=dict(self.beta), l2=self.params["l2"])


MODELS = {"bradley_terry": BradleyTerryModel, "bt": BradleyTerryModel, "rulebook": RuleBookModel}


def register_model(cls, name=None):
    """make a plugin class available by name (train(model='name'), --model name)"""
    MODELS[name or cls.name] = cls
    return cls


def model_factory(model=None):
    """a function that makes a fresh, unfitted model: from None (BradleyTerryModel), a class, an instance (copied), a
    name of MODELS or 'module:Class' (imported from sys.path - your own code, never data of a store)"""
    if model is None:
        return BradleyTerryModel
    if isinstance(model, str):
        if model in MODELS:
            return MODELS[model]
        mod, _, cls = model.partition(":")
        if not cls:
            raise ValueError(f"unknown model {model!r}: a name of {sorted(MODELS)} or module:Class expected")
        return getattr(importlib.import_module(mod), cls)
    if isinstance(model, type):
        return model
    if isinstance(model, LearnModel) or hasattr(model, "fit"):
        return lambda: copy.deepcopy(model)
    if callable(model):
        return model
    raise ValueError("model: a LearnModel class or instance expected")


def _fitted(make, data):
    """a fresh model of the factory, fitted (a plugin whose fit returns None instead of self counts too)"""
    m = make()
    r = m.fit(data)
    return m if r is None else r


def bounded(pred):
    """the multipliers of a prediction the packer may use: learnable terms only, finite, within BOUNDS"""
    pred = _dict(pred)
    pick = lambda d, names: {k: round(_clip(v), 3) for k, v in _dict(d).items() if k in names and _finite(v)}
    return dict(orient=pick(pred.get("orient"), ORIENT_TERMS), build=pick(pred.get("build"), BUILD_TERMS))


def _mvec(mult, names):
    return np.array([float((mult or {}).get(k, 1.0)) for k in names])


def evaluate(store=None, model=None, folds=CV_FOLDS, seed=0, data=None, min_cv=CV_MIN):
    """how well a model plugin agrees with the labels, against the plain rule book: per kind (orient, build) the
    number of pairs, the agreement of the rule book (every multiplier 1), of the model fitted on all pairs, and
    cross-validated (folds by group - a part's pairs stay together, and every build pair of the jobs linked by build
    pairs, so no job of a test fold is in a training fold; with fewer groups than folds by pair, but the pairs of the
    adjustment trails stay in their group: a session's nearly equal steps are never split into training and test;
    a pair in no fold that can be tested counts for none, no such pair: no agreement_cv) - overall and per source of
    the pairs. Agreement = share of pairs in which the better one also scores better
    with the bounded multipliers, i.e. as the packer would use them. Cross-validation from min_cv pairs."""
    make = model_factory(model)
    data = data if data is not None else TrainingData.from_store(as_store(store))
    out = dict(model=getattr(make(), "name", "?"), folds=folds, seed=seed, min_cv=min_cv)
    for kind in data.KINDS:
        n = data.n(kind)
        if not n:
            out[kind] = dict(n=0)
            continue
        X, y, o = data.arrays(kind)
        names = data.terms[kind]
        base_hit = ((X @ np.ones(len(names)) + o) > 0) == (y > 0.5)
        full = _fitted(make, data.only(kind))
        m_all = bounded(full.predict(data.only(kind)))[kind]
        res = dict(n=n, agreement_rulebook=float(base_hit.mean()), agreement_fit=_agree(X, y, o, _mvec(m_all, names)),
                   agreement_cv=None, folds=None, groups=None, grouped_by=None, by_source={}, multipliers=m_all)
        if isinstance(full, BradleyTerryModel):
            res["scale"] = full.beta.get(kind)
        src = data.sources(kind)
        groups = data.groups(kind)
        ug = sorted(set(groups))
        cv_hit = None
        tested = np.zeros(n, bool)
        if n >= min_cv:
            by = "group"
            if len(ug) < folds:                                  # too few parts / builds: one row per group ...
                adj = [src[i] in ("adjust", "adjust_turn") for i in range(n)]   # ... but a trail stays together
                groups = [f"adj:{groups[i]}" if adj[i] else str(i) for i in range(n)]
                ug = [str(i) for i in range(n) if not adj[i]] + sorted({groups[i] for i in range(n) if adj[i]})
                by = "pair"
            rng = random.Random(seed)
            rng.shuffle(ug)
            fold_of = {g: i % folds for i, g in enumerate(ug)}
            cv_hit = np.zeros(n, bool)
            for f_ in range(folds):
                te = [i for i in range(n) if fold_of[groups[i]] == f_]
                tr = [i for i in range(n) if fold_of[groups[i]] != f_]
                if not te or not tr:
                    continue
                sub = data.take(kind, tr)
                mv = _mvec(bounded(_fitted(make, sub).predict(sub))[kind], names)
                cv_hit[te] = ((X[te] @ mv + o[te]) > 0) == (y[te] > 0.5)
                tested[te] = True
            if tested.any():
                res.update(agreement_cv=float(cv_hit[tested].mean()), folds=folds, groups=len(ug), grouped_by=by)
        for s_ in sorted(set(src)):
            idx = [i for i in range(n) if src[i] == s_]
            hit = [i for i in idx if tested[i]]
            res["by_source"][LABEL_KIND.get(s_, s_)] = dict(
                n=len(idx), agreement_rulebook=float(base_hit[idx].mean()),
                agreement_cv=float(cv_hit[hit].mean()) if hit else None)
        out[kind] = res
    return out


NEVER_LEARNED = ("L0 hard constraints: box, gaps, detangling - and the cost of a part that does not fit (J0)",
                 "L1 part requirements: face roles, load axis, holes critical, grouping, the orientation lock, the "
                 "requirement units J1",
                 "the orientation-quality and grouping terms of J (they hold the L1 terms)")


def model_card(m, store=None, ev=None, counts=None):
    """the model card of a trained model: the plugin, the data it learned from (counts per source, installs, time
    range), the evaluation (evaluate), the bounded multipliers, what it may and may never change"""
    store = as_store(store) if store is not None else None
    labels = store.labels() if store is not None else []
    installs = {r.get("install") for r in labels if r.get("install")}
    if store is not None:
        for f in store.job_files():
            iid = (_read(f) or {}).get("install")
            if iid:
                installs.add(iid)
    kinds = {}
    for r in labels:
        kinds[r.get("kind", "?")] = kinds.get(r.get("kind", "?"), 0) + 1
    times = sorted(str(r.get("time")) for r in labels if r.get("time"))
    ev = ev or m.get("evaluation") or {}
    return dict(
        card="knapsack learned weight multipliers", plugin=m.get("plugin"), rulebook=m.get("rulebook"),
        data_schema=SCHEMA, bounds=m.get("bounds"),
        intended_use="multipliers of the rule-book weights the packer applies when the model is activated "
                     "(Settings.use_learned): the HP orientation terms (ORIENT_TERMS) and five build-score terms "
                     f"({', '.join(BUILD_TERMS)}), each within {BOUNDS[0]}-{BOUNDS[1]}x",
        never_changed=list(NEVER_LEARNED),
        data=dict(jobs=store.n_jobs() if store is not None else None, installs=len(installs), labels=kinds,
                  first_label=times[0] if times else None, last_label=times[-1] if times else None,
                  training=dict(m.get("data") or {}), counts=dict(counts or {})),
        evaluation={k: {x: v for x, v in (ev.get(k) or {}).items() if x != "multipliers"} for k in ("orient", "build")},
        multipliers=dict(orient=m.get("orient") or {}, build=m.get("build") or {}),
        limitations=["agreement is measured on the labels themselves (pairs the users chose), not on printed outcomes",
                     "build pairs compare layouts of different jobs only through their raw soft terms",
                     "with few labels the multipliers stay close to 1 (the L2 pull towards the rule book)"])


def _module_of(obj):
    """the module of a plugin's class ('knapsack_learn' for the built-in ones, also when run as a script)"""
    mod = type(obj).__module__
    return "knapsack_learn" if mod == "__main__" and type(obj) in (BradleyTerryModel, RuleBookModel) else mod


def train(store, log=print, model=None):
    """trains the orientation multipliers (from MIN_PAIRS pairs, adjustment turns included) and the build-score
    multipliers (from MIN_BUILDS rated builds, rated runs, layout-edit pairs and editor sessions with adjustment pairs:
    a session counts once) with a model plugin (default BradleyTerryModel); saves a new model version with its
    evaluation and model card. Returns the model, or None when there is not enough data."""
    store = as_store(store)
    make = model_factory(model)
    data = TrainingData.from_store(store)
    c = data.counts
    n_o, units = data.n("orient"), int(c.get("units") or 0)
    src_n = lambda kind, s: sum(1 for x in data.sources(kind) if x == s)
    model_d = dict(rulebook=pr.RULEBOOK_VERSION, bounds=list(BOUNDS), l2=L2_PRIOR, orient={}, build={},
                   data=dict(pairs=src_n("orient", "pair"), print_pairs=src_n("orient", "print"),
                             orient_edit_pairs=src_n("orient", "orient_edit"),
                             rated_builds=c.get("rated_builds", 0), rated_runs=c.get("rated_runs", 0),
                             edits=c.get("edits", 0), edit_pairs=c.get("edit_pairs", 0), build_pairs=data.n("build"),
                             adjustments=c.get("adjustments", 0), adjust_pairs=src_n("build", "adjust"),
                             adjust_turn_pairs=src_n("orient", "adjust_turn")),
                   metrics={})
    if n_o < MIN_PAIRS and units < MIN_BUILDS:
        log(f"learn: {n_o} orientation pairs ({MIN_PAIRS} needed), {units} rated builds, rated runs, layout edits and "
            f"adjustment sessions ({MIN_BUILDS} needed) - no model trained")
        return None
    kinds = [k for k, ok in (("orient", n_o >= MIN_PAIRS), ("build", units >= MIN_BUILDS and data.n("build"))) if ok]
    sub = data.only(*kinds)
    mdl = _fitted(make, sub)
    raw = mdl.predict(sub)
    pred = bounded(raw)
    lost = [f"{kind}.{k}" for kind in kinds for k, v in _dict(_dict(raw).get(kind)).items()
            if k in sub.terms[kind] and k not in pred[kind]]
    if lost:                                                     # learnable terms whose value is no finite number
        log(f"learn: the model plugin predicted no usable number for {', '.join(lost)} - those multipliers stay 1 "
            f"(predict must return numbers)")
    ev = evaluate(model=make, data=sub)
    for kind in kinds:
        e = ev[kind]
        X, y, o = sub.arrays(kind)
        fit_acc = _agree(X, y, o, _mvec(pred[kind], sub.terms[kind]))
        model_d[kind] = pred[kind]
        model_d["metrics"][kind] = dict(n=e["n"], agreement_rulebook=e["agreement_rulebook"], agreement_fit=fit_acc,
                                        agreement_cv=e["agreement_cv"], scale=e.get("scale"), by_source=e["by_source"])
        if kind == "orient":
            log(f"learn: orientation model from {e['n']} pairs - agreement rule book {e['agreement_rulebook']:.0%}, "
                f"learned {fit_acc:.0%}" + (f", cross-validated {e['agreement_cv']:.0%}" if e["agreement_cv"] is not None
                                            else " (too few pairs for cross-validation)"))
        else:
            model_d["metrics"][kind]["builds"] = units
            log(f"learn: build-score model from {units} rated builds, rated runs, layout edits and adjustment sessions "
                f"({e['n']} pairs) - "
                f"agreement {e['agreement_rulebook']:.0%} -> {fit_acc:.0%}")
    info = mdl.describe() if hasattr(mdl, "describe") else {}
    model_d["plugin"] = dict(name=getattr(mdl, "name", type(mdl).__name__), version=str(getattr(mdl, "version", "")),
                             cls=f"{_module_of(mdl)}.{type(mdl).__qualname__}",
                             params=json.loads(json.dumps(getattr(mdl, "params", {}), default=str)),
                             info=json.loads(json.dumps(info, default=str)))
    if not isinstance(mdl, BradleyTerryModel):
        model_d.pop("l2", None)
    model_d["evaluation"] = {k: v for k, v in ev.items()}
    return store.save_model(model_d, card=lambda mm: model_card(mm, store, ev, c))


def import_model(store, path):
    """a model file trained elsewhere (e.g. on the central store) as a new version of this store: only its bounded
    learnable multipliers are taken over. Returns the saved model (activate it to pack with it)."""
    store = as_store(store)
    m = _read(Path(path))
    if m is None:
        raise ValueError("not a model file")
    orient, build = _learnable(m)
    return store.save_model(dict(rulebook=m.get("rulebook"), bounds=list(BOUNDS), orient=orient, build=build,
                                 data=m.get("data") if isinstance(m.get("data"), dict) else {},
                                 metrics=m.get("metrics") if isinstance(m.get("metrics"), dict) else {},
                                 plugin=m.get("plugin") if isinstance(m.get("plugin"), dict) else None,
                                 imported=dict(file=Path(path).name, version=m.get("version"), time=m.get("time"))),
                            card=store_card_of(m))


def store_card_of(m):
    """the card of an imported model: the original card fields when the file carries none of its own"""
    return lambda mm: dict(card="knapsack learned weight multipliers (imported)", imported=mm.get("imported"),
                           multipliers=dict(orient=mm.get("orient"), build=mm.get("build")),
                           never_changed=list(NEVER_LEARNED), plugin=mm.get("plugin"))


def export_zip(store, path):
    """the learning folder as a zip (job records, part meshes, labels, models) - without the sharing settings and
    queue (share.json holds the submission token)"""
    store = as_store(store)
    skip = ("share.json", ".merge.lock")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in store.root.rglob("*"):
            rel = f.relative_to(store.root)
            if not f.is_file() or rel.parts[0] in ("outbox", "sent") or rel.name in skip or rel.name.endswith(".tmp"):
                continue
            z.write(f, rel)
    return path


# =========================================================================== dataset API (data scientist)
TABLES = ("jobs", "parts", "candidates", "copies", "labels", "orient_edits", "pairs", "flags", "edits", "adjustments")
# column, type, unit, meaning. '<term>' columns repeat for every term of the list named in the meaning.
TABLE_DOC = {
    "jobs": [
        ("job_id", "str", "", "id of the job record (jobs/<id>.json): local time of logging + a random hash"),
        ("time", "str", "ISO 8601 local time", "when the job was logged"),
        ("name", "str", "", "job name (the output name; 'parts' for a parts-only record)"),
        ("install", "str", "", "random id of the install the record came from ('' = this computer; set by merge)"),
        ("schema", "int", "", "schema version of the record (SCHEMA)"),
        ("rulebook", "str", "", "rule book version that scored it"),
        ("parts_only", "bool", "", "a record of 'Label the current parts': candidates only, nothing packed"),
        ("box_x_mm", "float", "mm", "build box X"), ("box_y_mm", "float", "mm", "build box Y"),
        ("box_z_mm", "float", "mm", "build box Z (build height)"),
        ("gap_mm", "float", "mm", "minimum gap between parts"),
        ("quality", "float", "0-1", "quality slider (0 = most parts, 1 = best orientation)"),
        ("priority", "str", "", "goal preset (balanced, look, accuracy, mechanical, custom)"),
        ("emphasis_look", "float", "%", "custom goal mix: look & feel"),
        ("emphasis_accuracy", "float", "%", "custom goal mix: accuracy"),
        ("emphasis_mechanical", "float", "%", "custom goal mix: mechanical"),
        ("material", "str", "", "material (PA12, PA12S, PA12W, PA12GB, PA12FR, TPU)"),
        ("print_profile", "str", "", "print profile (balanced, standard, fast)"),
        ("floor_mode", "str", "", "floor first: auto, always, off"),
        ("run_time", "str", "", "run time preset: normal, quick"),
        ("jump_1mm", "float", "share", "fused-area jump limit within 1 mm (setting)"),
        ("jump_5mm", "float", "share", "fused-area jump limit within 5 mm (setting)"),
        ("peak_x", "float", "x reference area", "peak limit (setting)"),
        ("dense_wall_mm", "float", "mm", "dense part: walls thicker than this (setting; schema >= 4, else None)"),
        ("thin_wall_mm", "float", "mm", "thin wall / small feature limit (setting; schema >= 4)"),
        ("big_part_mm", "float", "mm", "big part: longest dimension above this (setting; schema >= 4)"),
        ("wall_xy_mm", "float", "mm", "clearance to the side walls (setting; schema >= 4)"),
        ("wall_z_mm", "float", "mm", "clearance to the floor (setting; schema >= 4)"),
        ("wall_top_mm", "float", "mm", "clearance below the top (setting; schema >= 4)"),
        ("requested", "int", "copies", "copies asked for"), ("placed", "int", "copies", "copies placed"),
        ("height_mm", "float", "mm", "used build height"),
        ("density_used", "float", "share", "part volume / (box floor x used height)"),
        ("density_box", "float", "share", "part volume / box volume"),
        ("J", "float", "J units", "build score of the layout (rule-book weights, lower is better)"),
        ("J0", "float", "J units", "J0 tier: 1000 per copy that did not fit"),
        ("J1", "float", "J units", "J1 tier: part-requirement units (200 / 500)"),
        ("soft_cap", "float", "J units", "the soft block's cap (Js = cap r / (cap + r))"),
        ("term_<k>", "float", "J units", "raw build-score term k (objective.terms_raw: uncompressed, rule-book weights), "
                                         "for every term the record holds: unplaced, quality, height, jumps, homog, "
                                         "center, low, group"),
        ("jump_max_1mm", "float", "share", "largest interior fused-area change within 1 mm"),
        ("jump_max_5mm", "float", "share", "largest interior fused-area change within 5 mm"),
        ("peak_max", "float", "x reference area", "largest fused area per layer"),
        ("onset_max", "float", "x reference area", "largest fused area in the first 3 mm"),
        ("finish_max", "float", "x reference area", "largest fused area in the last 3 mm"),
        ("area_ref_cm2", "float", "cm²", "reference area: part volume / compact height"),
        ("jump_cost", "float", "J units", "raw thermal cost of the fused-area profile"),
        ("jumps_ok", "bool", "", "within the fused-area limits"),
        ("relaxed_parts", "int", "parts", "parts with copies in a relaxed orientation"),
        ("learned_version", "int", "", "model version the job was packed with (None = the rule book)"),
        ("n_parts", "int", "parts", "part types in the record"), ("n_copies", "int", "copies", "copies placed (records)"),
        ("n_labels", "int", "labels", "labels of the job (every kind but the adjustment steps)"),
        ("n_adjustments", "int", "steps", "adjustment steps of the job (the editors' trails, step 0 of a session "
                                          "included)"),
        ("flagged", "bool", "", "the run has a run_flag label"),
        ("flag_rating", "int", "1-5", "newest rating of the run in the Result step (run_flag)"),
        ("print_rating", "int", "1-5", "newest rating of the printed build (print feedback)"),
    ],
    "parts": [
        ("job_id", "str", "", "job record"), ("install", "str", "", "provenance (see jobs)"),
        ("part", "str", "", "part key in the job (the app's part id or the name)"),
        ("name", "str", "", "part name"), ("mesh", "str", "", "SHA-1 prefix of the mesh file parts/<mesh>.stl"),
        ("mesh_stored", "bool", "", "the mesh file is in the store"),
        ("qty", "int", "copies", "copies asked for"),
        ("classes", "str", "", "part classes, space separated (plate, long_thin, dense, hollow, ...)"),
        ("dim_x_mm", "float", "mm", "size as imported, X"), ("dim_y_mm", "float", "mm", "size as imported, Y"),
        ("dim_z_mm", "float", "mm", "size as imported, Z"),
        ("quality", "float", "0-1", "quality used for the part"),
        ("rules", "str", "JSON", "the part's own rules; a face role's face ids are replaced by their count "
                                 "(n_face_ids). Schema < 4: the face roles are left out"),
        ("face_roles", "str", "", "the roles of its face regions (U-FACE), space separated (schema >= 4)"),
        ("n_candidates", "int", "", "candidate orientations logged"), ("n_copies", "int", "copies", "copies placed"),
        ("w_<term>", "float", "", "rule-book goal weight of orientation term <term>, for every term of ORIENT_TERMS"),
    ],
    "candidates": [
        ("job_id", "str", "", "job record"), ("install", "str", "", "provenance"), ("part", "str", "", "part key"),
        ("mesh", "str", "", "mesh hash"),
        ("i", "int", "", "candidate index (>= 1000: an orientation the quality filter rejected, for labelling)"),
        ("rejected", "bool", "", "i >= 1000"),
        ("pen", "float", "penalty", "rule-book penalty: sum of w_<term> x t_<term> + 3 x the L1 terms"),
        ("best", "bool", "", "the part's lowest-penalty candidate"),
        ("up_x", "float", "", "the part axis that points up (+Z of the box) in this orientation, X (row 3 of R)"),
        ("up_y", "float", "", "... Y"), ("up_z", "float", "", "... Z"),
        ("R", "str", "JSON 3x3", "rotation, part coordinates -> box coordinates"),
        ("n_copies", "int", "copies", "copies placed in this candidate"),
        ("t_<term>", "float", "0 .. ~1", "rule-book term value, for every term of ORIENT_TERMS and L1_TERMS"),
    ],
    "copies": [
        ("job_id", "str", "", "job record"), ("install", "str", "", "provenance"), ("part", "str", "", "part key"),
        ("mesh", "str", "", "mesh hash"), ("copy", "int", "", "copy number (as in the STEP / 3MF names)"),
        ("copy_name", "str", "", "<part name>_<copy>"), ("i", "int", "", "candidate orientation of the copy"),
        ("pen", "float", "penalty", "rule-book penalty of that candidate"),
        ("lo_x", "float", "mm", "bounding box minimum, box coordinates"), ("lo_y", "float", "mm", "..."),
        ("lo_z", "float", "mm", "... (height of the copy's bottom)"),
        ("hi_x", "float", "mm", "bounding box maximum"), ("hi_y", "float", "mm", "..."), ("hi_z", "float", "mm", "..."),
        ("tx", "float", "mm", "translation of the copy (schema >= 3; box = R x mesh + t)"),
        ("ty", "float", "mm", "..."), ("tz", "float", "mm", "..."),
        ("rx_deg", "float", "deg", "rotation as xyz Euler angles (as in the report CSV)"),
        ("ry_deg", "float", "deg", "..."), ("rz_deg", "float", "deg", "..."),
        ("R", "str", "JSON 3x3", "rotation (schema >= 3: of the copy; schema 2: of its candidate)"),
        ("loose", "bool", "", "the packer loosened the copy's orientation for the build (knapsack 6.1, LOOSEN)"),
        ("loose_mult", "float", "", "a loosened copy's price factor when not 1 (a flat part tilted 30 / 60 deg: 2; "
                                    "knapsack 6.2)"),
    ],
    "labels": [
        ("label_id", "str", "", "label id"),
        ("kind", "str", "", "orient_pair, print, build, run_flag, layout_edit, orient_edit, adjustment"),
        ("time", "str", "ISO 8601", "when it was given"), ("job_id", "str", "", "the job it is about"),
        ("install", "str", "", "provenance"), ("schema", "int", "", "schema when it was written"),
        ("part", "str", "", "part key (orient_pair, print, orient_edit)"),
        ("copy", "int", "", "copy number (print; orient_edit: the copy that was turned, None in the Label tab)"),
        ("winner", "str", "", "orient_pair: a, b, tie, both_bad; orient_edit: to, from, tie"),
        ("rating", "int", "1-5", "build / run_flag rating"), ("ok", "bool", "", "print: the copy printed well"),
        ("defects", "str", "", "defect tags, space separated (DEFECTS, BUILD_DEFECTS)"),
        ("reasons", "str", "", "run_flag reasons, space separated (FLAG_REASONS)"),
        ("source", "str", "", "layout_edit, adjustment: result or training; orient_edit: label, training or result"),
        ("n_moves", "int", "", "layout_edit: moves; adjustment: moves after the step"),
        ("note", "str", "", "note or comment"), ("data", "str", "JSON", "the whole label"),
    ],
    "orient_edits": [
        ("label_id", "str", "", "orient_edit label: a part turned by hand, 'to' (the new orientation) against 'from'"),
        ("time", "str", "ISO 8601", "when"), ("job_id", "str", "", "job"), ("install", "str", "", "provenance"),
        ("part", "str", "", "part key"), ("mesh", "str", "", "mesh hash"),
        ("copy", "int", "", "the copy that was turned (None: the Label tab)"),
        ("source", "str", "", "label (Label tab), training (training box) or result (Result step)"),
        ("winner", "str", "", "to (the user's orientation is better), from, tie"),
        ("pen_from", "float", "penalty", "rule-book penalty before the turn, rated again from the stored mesh"),
        ("pen_to", "float", "penalty", "rule-book penalty after the turn (the same template and settings)"),
        ("d", "float", "", "sum of |learnable term differences|"),
        ("pair", "bool", "", "a training pair: winner to / from, d >= MIN_DIFF (0.05), learnable, and it counts - a "
                             "Label-tab turn once (its newest label), a saved layout's turn while that save is the "
                             "newest of its job and source (a later save, or the packed layout saved again, replaces "
                             "it)"),
        ("why", "str", "", "why a label with a term difference is not learnable (the face roles / L1 terms it was "
                           "rated with are not the ones the user saw); '' = none"),
        ("up_from_x", "float", "", "the part axis that points up before the turn, X (row 3 of R_from)"),
        ("up_from_y", "float", "", "..."), ("up_from_z", "float", "", "..."),
        ("up_to_x", "float", "", "the part axis that points up after the turn, X (row 3 of R_to)"),
        ("up_to_y", "float", "", "..."), ("up_to_z", "float", "", "..."),
        ("R_from", "str", "JSON 3x3", "rotation before the turn, part coordinates -> box coordinates"),
        ("R_to", "str", "JSON 3x3", "rotation after the turn"),
        ("note", "str", "", "the user's note"),
        ("tf_<term>", "float", "0 .. ~1", "term before the turn, for every term of ORIENT_TERMS and L1_TERMS"),
        ("tt_<term>", "float", "0 .. ~1", "term after the turn, for every term of ORIENT_TERMS and L1_TERMS"),
    ],
    "pairs": [
        ("model", "str", "", "orient (orientation multipliers) or build (build-score multipliers)"),
        ("source", "str", "", "the label kind behind the pair: orient_pair, print, orient_edit, build, run_flag, "
                              "layout_edit, adjustment"),
        ("label_id", "str", "", "label id(s), space separated"),
        ("job_a", "str", "", "job of the better side"), ("job_b", "str", "", "job of the worse side"),
        ("part", "str", "", "part key (orientation pairs)"),
        ("group", "str", "", "cross-validation group (orientation pairs: the part's mesh; build pairs: the jobs linked "
                             "by build pairs, named by the smallest job id - a job is in one group only)"),
        ("y", "float", "", "1 = a is better (orientation labels can say b: 0)"),
        ("offset", "float", "", "fixed part of the score difference (L1 terms, unscaled J terms)"),
        ("d", "float", "", "sum of |term differences|"),
        ("weight", "float", "", "the factor x and the offset are scaled by: 1, an adjustment pair ADJ_W (0.5, kept) or "
                                "ADJ_UNDO_W (0.25, taken back)"),
        ("xo_<term>", "float", "", "orientation pairs: w_k (term_b,k - term_a,k), for every term of ORIENT_TERMS"),
        ("xb_<term>", "float", "J units", "build pairs: term_b,k - term_a,k, for every term of BUILD_TERMS"),
    ],
    "flags": [
        ("label_id", "str", "", "run_flag label"), ("time", "str", "ISO 8601", "when"), ("job_id", "str", "", "job"),
        ("install", "str", "", "provenance"), ("rating", "int", "1-5", "rating (None = flagged without one)"),
        ("reasons", "str", "", "reasons, space separated"),
        ("reason_<r>", "bool", "", "the flag names reason <r>, for every reason of FLAG_REASONS"),
        ("comment", "str", "", "the user's comment"),
        ("n_edits", "int", "", "layout edits of the job"),
        ("placed", "int", "copies", "copies placed in the run"), ("requested", "int", "copies", "copies asked for"),
        ("height_mm", "float", "mm", "used height of the run"),
    ],
    "edits": [
        ("label_id", "str", "", "layout_edit label"), ("time", "str", "ISO 8601", "when"), ("job_id", "str", "", "job"),
        ("install", "str", "", "provenance"), ("source", "str", "", "result (Result step) or training (training box)"),
        ("n_moves", "int", "", "moves of the edit"), ("n_parts", "int", "copies", "copies in the edited layout"),
        ("note", "str", "", "the user's note"),
        ("J_orig", "float", "J units", "J of the packer's layout"), ("J_edit", "float", "J units", "J of the edited layout"),
        ("dJ", "float", "J units", "J_edit - J_orig"),
        ("J0_orig", "float", "J units", "J0 of the packer's layout"), ("J0_edit", "float", "J units", "J0 edited"),
        ("J1_orig", "float", "J units", "J1 of the packer's layout"), ("J1_edit", "float", "J units", "J1 edited"),
        ("pair", "bool", "", "a build pair in training: the newest edit of its job and source (a later one, or a reset "
                             "without moves, replaces it), raw terms, the same J0 and J1, a difference in BUILD_TERMS"),
        ("dterm_<k>", "float", "J units", "raw build-score term k, edited - original (objective.terms_raw)"),
    ],
    "adjustments": [
        ("label_id", "str", "", "adjustment label: one step of an editor session's trail (a validated, valid layout "
                                "that differs from the session's step before)"),
        ("time", "str", "ISO 8601", "when"), ("job_id", "str", "", "job"), ("install", "str", "", "provenance"),
        ("source", "str", "", "result (Result step) or training (training box)"),
        ("session", "str", "", "the editor opening the step belongs to"),
        ("step", "int", "", "step number in the session (0 = the layout the editor opened with, not an adjustment)"),
        ("n_moves", "int", "", "moves from the packed layout after the step"),
        ("keep", "int", "", "moves of the step before kept by this one: the moves after it are those, then add, then "
                            "the move"),
        ("op", "str", "", "the step's move: move, rotate or orient ('' = the step only took moves back, or it is step 0 "
                          "or follows a step that was not recorded: it stores its whole moves list, no move of its "
                          "own)"),
        ("part", "str", "", "the copy (or the small-parts cage) of the move"),
        ("dx", "float", "mm", "move: shift X (the editor merges a part's consecutive shifts into one move: the shift so "
                              "far)"),
        ("dy", "float", "mm", "move: shift Y"), ("dz", "float", "mm", "move: shift Z"),
        ("axis", "str", "", "rotate: the axis x, y or z"), ("deg", "float", "deg", "rotate: the angle"),
        ("J", "float", "J units", "J of the layout after the step"),
        ("J0", "float", "J units", "J0 after the step"), ("J1", "float", "J units", "J1 after the step"),
        ("resets", "int", "", "the editor's count of resets (to the packed layout, or discard to the saved one) in the "
                              "session so far (None: not sent)"),
        ("reset", "bool", "", "the step follows a reset (resets went up and the step does not hold all the moves of "
                              "the step before; without the count: the moves went back to none from two or more), not "
                              "undone at the next step: a new segment starts"),
        ("judged", "str", "", "kept (the final state is nearer the layout after the step: it beats the one before), "
                              "undone (taken back: the layout before beats it), open (neither), '' (no step that adds "
                              "a move: the opening layout, an undo / redo, a reset, a repeated layout, a trail that "
                              "cannot be rebuilt)"),
        ("build_pair", "bool", "", "a build pair in training (judged, raw terms, the same J0 and J1, a difference in "
                                   "BUILD_TERMS)"),
        ("turned", "bool", "", "the step turned a part beyond a Z spin (rated as an orient_edit label: turn_*)"),
        ("turn_part", "str", "", "part key of the turned part"),
        ("turn_pen_from", "float", "penalty", "rule-book penalty before the turn (the stored mesh)"),
        ("turn_pen_to", "float", "penalty", "rule-book penalty after the turn"),
        ("turn_d", "float", "", "sum of |learnable term differences| of the turn"),
        ("turn_learnable", "bool", "", "the turn's learnable flag (as an orient_edit label's)"),
        ("turn_pair", "bool", "", "an orientation pair in training"),
        ("term_<k>", "float", "J units", "raw build-score term k after the step (objective.terms_raw)"),
    ],
}


def _rules_row(rules):
    """a part's rules for the parts table: the face ids of a face role (thousands of ints) as their count"""
    r = dict(_d(rules))
    if isinstance(r.get("faces"), list):
        r["faces"] = [dict({k: v for k, v in f.items() if k != "face_ids"}, n_face_ids=len(_l(f.get("face_ids"))))
                      if isinstance(f, dict) else f for f in r["faces"]]
    return r


def _have_pandas():
    return importlib.util.find_spec("pandas") is not None


def _f(v):
    return float(v) if _finite(v) else None


def _i(v):
    return int(v) if _finite(v) else None


def _d(v):
    return v if isinstance(v, dict) else {}


def _l(v):
    return list(v) if isinstance(v, list) else []


def _euler(R):
    try:
        from scipy.spatial.transform import Rotation as Rot
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            e = Rot.from_matrix(np.asarray(R, float)).as_euler("xyz", degrees=True)
        return [round(float(x), 3) for x in e]
    except Exception:
        return [None, None, None]


def _normalize(rows):
    """columns of one type, for DataFrames and Parquet: numbers of a column with any float -> float, a column mixing
    numbers and text -> text"""
    cols = {}
    for r in rows:
        for k, v in r.items():
            if v is None:
                continue
            t = "bool" if isinstance(v, bool) else "int" if isinstance(v, int) else "float" if isinstance(v, float) \
                else "str"
            cols.setdefault(k, set()).add(t)
    conv = {}
    for k, ts in cols.items():
        if len(ts) > 1:
            conv[k] = float if ts <= {"int", "float"} else str
    if not conv:
        return rows
    out = []
    for r in rows:
        r = dict(r)
        for k, fn in conv.items():
            if r.get(k) is not None:
                r[k] = fn(r[k])
        out.append(r)
    return out


def _columns(rows, name):
    """the columns of a table: documented order first, then the term columns as they appear"""
    seen = []
    for r in rows:
        for k in r:
            if k not in seen:
                seen.append(k)
    doc = [c for c, *_ in TABLE_DOC.get(name, []) if "<" not in c]
    return [c for c in doc if c in seen] + [c for c in seen if c not in doc] if rows else doc


class Dataset:
    """the learning data of a store as tables (TABLES; columns in TABLE_DOC and docs/LEARNING_DATA.md):
        ds = dataset("~/.knapsack/learning"); ds.table("candidates")      # a DataFrame (pandas) or a list of dicts
        ds.tables(); ds.counts(); ds.export("out", "parquet")
    The records are read once per Dataset (make a new one after new jobs or labels)."""

    def __init__(self, store):
        self.store = as_store(store)
        self._rows, self._loaded, self._data = {}, False, None

    def _load(self):
        if self._loaded:
            return
        st = self.store
        self.recs = [r for r in (st.job(f.stem) for f in st.job_files()) if r is not None]
        self.labels = st.labels()
        pdir = st._p("parts")
        self.meshes = {f.stem for f in pdir.glob("*.stl")} if pdir.exists() else set()
        self._loaded = True

    @property
    def data(self):
        """the training pairs (TrainingData) - built only for the 'pairs' table"""
        if self._data is None:
            self._load()
            self._data = TrainingData.from_store(self.store, self.labels)
        return self._data

    # ---- row builders
    def _jobs(self):
        by_job = {}
        for r in self.labels:
            by_job.setdefault(str(r.get("job")), []).append(r)
        rows = []
        for rec in self.recs:
            s, b = _d(rec.get("settings")), _d(rec.get("build"))
            tr, jm, dens = _d(b.get("tiers")), _d(b.get("jumps")), b.get("density")
            box = _l(s.get("box")) + [None] * 3
            em = _d(s.get("emphasis"))
            parts = _l(rec.get("parts"))
            lab = by_job.get(rec["id"], [])
            fl = [r for r in lab if r.get("kind") == "run_flag"]
            fr = [r for r in fl if r.get("rating") is not None]
            br = [r for r in lab if r.get("kind") == "build"]
            n_cp = sum(len(p.get("copies") or []) for p in parts)
            row = dict(job_id=rec["id"], time=rec.get("time"), name=rec.get("name", ""), install=rec.get("install") or "",
                       schema=_i(rec.get("schema")) or 1, rulebook=rec.get("rulebook"),
                       parts_only=not b.get("placed") and n_cp == 0,
                       box_x_mm=_f(box[0]), box_y_mm=_f(box[1]), box_z_mm=_f(box[2]), gap_mm=_f(s.get("gap")),
                       quality=_f(s.get("quality")), priority=s.get("priority"),
                       emphasis_look=_f(em.get("look")), emphasis_accuracy=_f(em.get("accuracy")),
                       emphasis_mechanical=_f(em.get("mechanical")), material=s.get("material"),
                       print_profile=s.get("print_profile"), floor_mode=s.get("floor_mode"), run_time=s.get("run_time"),
                       jump_1mm=_f(s.get("jump_1mm")), jump_5mm=_f(s.get("jump_5mm")), peak_x=_f(s.get("peak_x")),
                       dense_wall_mm=_f(s.get("dense_wall")), thin_wall_mm=_f(s.get("thin_wall_mm")),
                       big_part_mm=_f(s.get("big_part_mm")), wall_xy_mm=_f(s.get("wall_xy")),
                       wall_z_mm=_f(s.get("wall_z")), wall_top_mm=_f(s.get("wall_top")),
                       requested=_i(b.get("requested")), placed=_i(b.get("placed")), height_mm=_f(b.get("height_mm")),
                       density_used=_f(dens.get("used")) if isinstance(dens, dict) else _f(dens),
                       density_box=_f(dens.get("box")) if isinstance(dens, dict) else None,
                       J=_f(b.get("J")), J0=_f(tr.get("J0")), J1=_f(tr.get("J1")), soft_cap=_f(tr.get("soft_cap")))
            for k, v in _d(b.get("terms")).items():
                row[f"term_{k}"] = _f(v)
            row.update(jump_max_1mm=_f(jm.get("max_rel_1mm_interior")), jump_max_5mm=_f(jm.get("max_rel_5mm_interior")),
                       peak_max=_f(jm.get("peak_max")), onset_max=_f(jm.get("onset_max")),
                       finish_max=_f(jm.get("finish_max")), area_ref_cm2=_f(jm.get("area_ref_cm2")),
                       jump_cost=_f(jm.get("cost")), jumps_ok=jm.get("ok") if isinstance(jm.get("ok"), bool) else None,
                       relaxed_parts=len(_l(b.get("relaxed"))),
                       learned_version=_i((rec.get("learned") or {}).get("version")) if isinstance(rec.get("learned"), dict) else None,
                       n_parts=len(parts), n_copies=n_cp,
                       n_labels=sum(1 for r in lab if r.get("kind") != "adjustment"),
                       n_adjustments=sum(1 for r in lab if r.get("kind") == "adjustment"), flagged=bool(fl),
                       flag_rating=_i(fr[-1].get("rating")) if fr else None,
                       print_rating=_i(br[-1].get("rating")) if br else None)
            rows.append(row)
        return rows

    def _parts(self):
        rows = []
        for rec in self.recs:
            for p in rec.get("parts") or []:
                d = _l(p.get("dims")) + [None] * 3
                w = _d(p.get("weights"))
                row = dict(job_id=rec["id"], install=rec.get("install") or "", part=p.get("key"), name=p.get("name"),
                           mesh=p.get("mesh"), mesh_stored=p.get("mesh") in self.meshes, qty=_i(p.get("qty")),
                           classes=" ".join(p.get("classes") or []), dim_x_mm=_f(d[0]), dim_y_mm=_f(d[1]),
                           dim_z_mm=_f(d[2]), quality=_f(p.get("quality")),
                           rules=json.dumps(_rules_row(p.get("rules")), sort_keys=True, default=str),
                           face_roles=" ".join(str(f.get("role")) for f in _l(_d(p.get("rules")).get("faces"))
                                               if isinstance(f, dict)),
                           n_candidates=len(p.get("candidates") or []), n_copies=len(p.get("copies") or []))
                for k in ORIENT_TERMS:
                    row[f"w_{k}"] = _f(w.get(k, 0.0))
                rows.append(row)
        return rows

    def _candidates(self):
        rows = []
        for rec in self.recs:
            for p in rec.get("parts") or []:
                cands = p.get("candidates") or []
                pens = [c.get("pen") for c in cands if _finite(c.get("pen"))]
                best = min(pens) if pens else None
                used = {}
                for c in p.get("copies") or []:
                    used[c.get("i")] = used.get(c.get("i"), 0) + 1
                for c in cands:
                    R = np.asarray(c.get("R") or np.eye(3), float)
                    tm = c.get("terms") or {}
                    row = dict(job_id=rec["id"], install=rec.get("install") or "", part=p.get("key"), mesh=p.get("mesh"),
                               i=_i(c.get("i")), rejected=int(c.get("i") or 0) >= RESERVE_I, pen=_f(c.get("pen")),
                               best=best is not None and c.get("pen") == best,
                               up_x=round(float(R[2, 0]), 6), up_y=round(float(R[2, 1]), 6), up_z=round(float(R[2, 2]), 6),
                               R=json.dumps(np.round(R, 6).tolist()), n_copies=used.get(c.get("i"), 0))
                    for k in ORIENT_TERMS + L1_TERMS:
                        row[f"t_{k}"] = _f(tm.get(k, 0.0))
                    rows.append(row)
        return rows

    def _copies(self):
        rows = []
        for rec in self.recs:
            for p in rec.get("parts") or []:
                cand = {c.get("i"): c for c in p.get("candidates") or []}
                for c in p.get("copies") or []:
                    ca = cand.get(c.get("i")) or {}
                    R = c.get("R") or ca.get("R")
                    lo, hi = _l(c.get("lo")) + [None] * 3, _l(c.get("hi")) + [None] * 3
                    t = _l(c.get("t")) + [None] * 3
                    e = _euler(R) if R is not None else [None] * 3
                    rows.append(dict(job_id=rec["id"], install=rec.get("install") or "", part=p.get("key"),
                                     mesh=p.get("mesh"), copy=_i(c.get("copy")), copy_name=f"{p.get('name')}_{c.get('copy')}",
                                     i=_i(c.get("i")), pen=_f(ca.get("pen")), lo_x=_f(lo[0]), lo_y=_f(lo[1]),
                                     lo_z=_f(lo[2]), hi_x=_f(hi[0]), hi_y=_f(hi[1]), hi_z=_f(hi[2]), tx=_f(t[0]),
                                     ty=_f(t[1]), tz=_f(t[2]), rx_deg=e[0], ry_deg=e[1], rz_deg=e[2],
                                     R=json.dumps(R) if R is not None else None, loose=bool(c.get("loose")),
                                     loose_mult=float(c["loose_mult"]) if _finite(c.get("loose_mult")) else None))
        return rows

    def _labels(self):
        rows = []
        for r in self.labels:
            rows.append(dict(label_id=r.get("id"), kind=r.get("kind"), time=r.get("time"), job_id=r.get("job"),
                             install=r.get("install") or "", schema=_i(r.get("schema")), part=r.get("part"),
                             copy=_i(r.get("copy")), winner=r.get("winner"), rating=_i(r.get("rating")),
                             ok=r.get("ok") if isinstance(r.get("ok"), bool) else None,
                             defects=" ".join(map(str, r.get("defects") or [])),
                             reasons=" ".join(map(str, r.get("reasons") or [])), source=r.get("source"),
                             n_moves=_i(r.get("n_moves")), note=r.get("note") or r.get("comment") or "",
                             data=json.dumps(r, sort_keys=True, default=str)))
        return rows

    def _orient_edits(self):
        rows = []
        up = lambda R: [round(float(x), 6) for x in np.asarray(R, float)[2]] if R is not None else [None] * 3
        counted = {id(r) for r in _orient_edits(self.labels)}
        for r in self.labels:
            if r.get("kind") != "orient_edit":
                continue
            Ra, Rb = r.get("R_from"), r.get("R_to")
            try:
                ua, ub = up(Ra), up(Rb)
            except (TypeError, ValueError, IndexError):
                ua = ub = [None] * 3
            tf, tt = _d(r.get("terms_from")), _d(r.get("terms_to"))
            d = _f(r.get("d"))
            row = dict(label_id=r.get("id"), time=r.get("time"), job_id=r.get("job"), install=r.get("install") or "",
                       part=r.get("part"), mesh=r.get("mesh"), copy=_i(r.get("copy")), source=r.get("source"),
                       winner=r.get("winner"), pen_from=_f(r.get("pen_from")), pen_to=_f(r.get("pen_to")), d=d,
                       pair=id(r) in counted and r.get("winner") in ("to", "from") and r.get("learnable") is not False
                       and d is not None and d >= MIN_DIFF, why=r.get("why") or "",
                       up_from_x=ua[0], up_from_y=ua[1], up_from_z=ua[2], up_to_x=ub[0], up_to_y=ub[1], up_to_z=ub[2],
                       R_from=json.dumps(Ra) if Ra is not None else None,
                       R_to=json.dumps(Rb) if Rb is not None else None,
                       note=r.get("note") or "")
            for k in ORIENT_TERMS + L1_TERMS:
                row[f"tf_{k}"] = _f(tf.get(k, 0.0))
            for k in ORIENT_TERMS + L1_TERMS:
                row[f"tt_{k}"] = _f(tt.get(k, 0.0))
            rows.append(row)
        return rows

    def _pairs(self):
        rows = []
        for model, prefix in (("orient", "xo_"), ("build", "xb_")):
            names = self.data.terms[model]
            for r in self.data.rows[model]:
                row = dict(model=model, source=LABEL_KIND.get(r["kind"], r["kind"]), label_id=r.get("label"),
                           job_a=r.get("job"), job_b=r.get("job_b", r.get("job")), part=r.get("part") or "",
                           group=str(r.get("group")), y=float(r["y"]), offset=float(r["o"]), d=float(r.get("d") or 0.0),
                           weight=float(r.get("w", 1.0)))
                for k, v in zip(names, r["x"]):
                    row[prefix + k] = float(v)
                rows.append(row)
        return rows

    def _flags(self):
        recs = {r["id"]: r for r in self.recs}
        edits = {}
        for r in self.labels:
            if r.get("kind") == "layout_edit":
                edits[str(r.get("job"))] = edits.get(str(r.get("job")), 0) + 1
        rows = []
        for r in self.labels:
            if r.get("kind") != "run_flag":
                continue
            b = (recs.get(r.get("job")) or {}).get("build") or {}
            rs = [str(x) for x in r.get("reasons") or []]
            row = dict(label_id=r.get("id"), time=r.get("time"), job_id=r.get("job"), install=r.get("install") or "",
                       rating=_i(r.get("rating")), reasons=" ".join(rs), comment=r.get("comment") or "",
                       n_edits=edits.get(str(r.get("job")), 0), placed=_i(b.get("placed")),
                       requested=_i(b.get("requested")), height_mm=_f(b.get("height_mm")))
            for x in FLAG_REASONS:
                row[f"reason_{x}"] = x in rs
            rows.append(row)
        return rows

    def _edits(self):
        rows = []
        newest = {id(r) for r in _newest_edits(self.labels).values()}
        for r in self.labels:
            if r.get("kind") != "layout_edit":
                continue
            a = (r.get("edited") or {}).get("objective") or {}
            b = (r.get("original") or {}).get("objective") or {}
            ta, tb = a.get("terms_raw") or {}, b.get("terms_raw") or {}
            ja, jb = _f(a.get("J")), _f(b.get("J"))
            row = dict(label_id=r.get("id"), time=r.get("time"), job_id=r.get("job"), install=r.get("install") or "",
                       source=r.get("source"), n_moves=_i(r.get("n_moves")),
                       n_parts=len((r.get("edited") or {}).get("parts") or []), note=r.get("note") or "",
                       J_orig=jb, J_edit=ja, dJ=ja - jb if ja is not None and jb is not None else None,
                       J0_orig=_f((b.get("tiers") or {}).get("J0")), J0_edit=_f((a.get("tiers") or {}).get("J0")),
                       J1_orig=_f((b.get("tiers") or {}).get("J1")), J1_edit=_f((a.get("tiers") or {}).get("J1")),
                       pair=id(r) in newest and _edit_pair(r) is not None)
            for k in sorted(set(ta) | set(tb)):
                row[f"dterm_{k}"] = _f(float(ta.get(k, 0.0)) - float(tb.get(k, 0.0)))
            rows.append(row)
        return rows

    def _adjustments(self):
        steps = _adjustments(self.store, self.labels, {r["id"]: r for r in self.recs})["steps"]
        rows = []
        for r in self.labels:
            if r.get("kind") != "adjustment":
                continue
            m, ob, t = _d(r.get("move")), _d(r.get("objective")), r.get("turn")
            tr, info = _d(ob.get("tiers")), steps.get(str(r.get("id"))) or {}
            d = _l(m.get("d")) + [None] * 3
            row = dict(label_id=r.get("id"), time=r.get("time"), job_id=r.get("job"), install=r.get("install") or "",
                       source=r.get("source"), session=r.get("session"), step=_i(r.get("step")),
                       n_moves=_i(r.get("n_moves")), keep=_i(r.get("keep")), resets=_i(r.get("resets")),
                       op=str(m.get("op") or ""),
                       part=m.get("part") if isinstance(m.get("part"), str) else None,
                       dx=_f(d[0]), dy=_f(d[1]), dz=_f(d[2]),
                       axis=(m.get("axis") or "z") if m.get("op") == "rotate" else None,
                       deg=_f(m.get("deg")) if m.get("op") == "rotate" else None,
                       J=_f(ob.get("J")), J0=_f(tr.get("J0")), J1=_f(tr.get("J1")), reset=bool(info.get("reset")),
                       judged=info.get("judged", ""), build_pair=bool(info.get("build")), turned=isinstance(t, dict))
            t = _d(t)
            row.update(turn_part=t.get("part") if isinstance(t.get("part"), str) else None,
                       turn_pen_from=_f(t.get("pen_from")), turn_pen_to=_f(t.get("pen_to")), turn_d=_f(t.get("d")),
                       turn_learnable=t.get("learnable") if isinstance(t.get("learnable"), bool) else None,
                       turn_pair=bool(info.get("turn")))
            for k, v in _d(ob.get("terms_raw")).items():
                row[f"term_{k}"] = _f(v)
            rows.append(row)
        return rows

    # ---- public
    def rows(self, name):
        """the table as a list of dicts"""
        if name not in TABLES:
            raise ValueError(f"unknown table {name!r}: one of {', '.join(TABLES)}")
        self._load()
        if name not in self._rows:
            self._rows[name] = getattr(self, "_" + name)()
        return self._rows[name]

    def table(self, name, as_frame=None):
        """a table: a pandas DataFrame when pandas is installed (as_frame None or True), else a list of dicts"""
        rows = self.rows(name)
        if as_frame is False or (as_frame is None and not _have_pandas()):
            return rows
        import pandas as pd                                      # ImportError with as_frame=True and no pandas
        return pd.DataFrame(_normalize(rows), columns=_columns(rows, name))

    def tables(self, names=None, as_frame=None):
        return {n: self.table(n, as_frame) for n in (names or TABLES)}

    def counts(self):
        return {n: len(self.rows(n)) for n in TABLES}

    def export(self, out, fmt="csv", names=None):
        return export_tables(self, out, fmt, names)


def dataset(store=None):
    """the Dataset of a store (a Store or a folder; default: the learning folder)"""
    return Dataset(as_store(store))


def table(store, name, as_frame=None):
    return dataset(store).table(name, as_frame)


def export_tables(store, out, fmt="csv", names=None):
    """write the tables as <out>/<table>.csv | .jsonl | .parquet (Parquet needs pyarrow) and <out>/schema.json (the
    column documentation). Returns {table: path}."""
    ds = store if isinstance(store, Dataset) else dataset(store)
    fmt = fmt.lower()
    if fmt not in ("csv", "jsonl", "parquet"):
        raise ValueError("format: csv, jsonl or parquet")
    if fmt == "parquet":
        try:
            import pyarrow as pa
            import pyarrow.parquet as pq
        except ImportError:
            raise RuntimeError("Parquet export needs pyarrow (pip install pyarrow); csv and jsonl work without it")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    names = list(names or TABLES)
    paths = {}
    for n in names:
        rows = ds.rows(n)
        f = out / f"{n}.{fmt}"
        cols = _columns(rows, n)
        if fmt == "csv":
            with open(f, "w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
                w.writeheader()
                for r in rows:
                    w.writerow({k: ("" if v is None else v) for k, v in r.items()})
        elif fmt == "jsonl":
            with open(f, "w", encoding="utf-8") as fh:
                for r in rows:
                    fh.write(json.dumps(r, default=str) + "\n")
        else:
            nr = _normalize(rows)
            types = {c: _doc_type(n, c) or _data_type(nr, c) for c in cols}
            schema = pa.schema([(c, ARROW_TYPES[types[c]](pa)) for c in cols])
            tbl = pa.Table.from_pylist([{c: _as_type(r.get(c), types[c]) for c in cols} for r in nr], schema=schema)
            pq.write_table(tbl, f)
        paths[n] = str(f)
    (out / "schema.json").write_text(json.dumps({n: [dict(column=c, type=t, unit=u, meaning=m)
                                                     for c, t, u, m in TABLE_DOC[n]] for n in names}, indent=1))
    return paths


ARROW_TYPES = dict(str=lambda pa: pa.string(), int=lambda pa: pa.int64(), float=lambda pa: pa.float64(),
                   bool=lambda pa: pa.bool_())


def _doc_type(name, col):
    """the documented type of a column (TABLE_DOC; a '<term>' column by its prefix), or None"""
    doc = TABLE_DOC.get(name, [])
    for c, t, *_ in doc:
        if c == col:
            return t
    for c, t, *_ in doc:
        if "<" in c and col.startswith(c.split("<")[0]):
            return t
    return None


def _data_type(rows, col):
    """the type of an undocumented column from its values (after _normalize: one type per column), 'str' when every
    value is None"""
    for r in rows:
        v = r.get(col)
        if v is not None:
            return "bool" if isinstance(v, bool) else "int" if isinstance(v, int) else "float" if isinstance(v, float) \
                else "str"
    return "str"


def _as_type(v, t):
    """v as a value of column type t (Parquet: the documented type, whatever the data): None when it is none - e.g.
    an integer beyond 64 bits"""
    if v is None:
        return None
    if t == "str":
        return v if isinstance(v, str) else json.dumps(v, default=str) if isinstance(v, (dict, list)) else str(v)
    if t == "bool":
        return bool(v) if isinstance(v, (bool, np.bool_, int)) else None
    if not _finite(v) and not isinstance(v, bool):
        return None
    if t == "float":
        return float(v)
    f = float(v)
    return int(v) if f.is_integer() and -2 ** 63 <= int(v) < 2 ** 63 else None


def schema_markdown(names=None):
    """the column documentation of the tables as Markdown (docs/LEARNING_DATA.md embeds it)"""
    out = []
    md = lambda x: str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "\\|")
    for n in names or TABLES:
        out += [f"### {n}", "", "| column | type | unit | meaning |", "|---|---|---|---|"]
        out += [f"| `{c}` | {t} | {md(u)} | {md(m)} |" for c, t, u, m in TABLE_DOC[n]]
        out.append("")
    return "\n".join(out)


def merge_stores(dst, *sources, install=None, strict=False, log=print):
    """merge learning stores (folders, exported zips, submission zips) into dst: parts deduplicated by content hash,
    jobs and labels by id, provenance kept per record (knapsack_collect.merge). Returns one report per source."""
    import knapsack_collect as kc
    root = dst.root if isinstance(dst, Store) else Path(dst)
    return kc.merge(root, [s.root if isinstance(s, Store) else s for s in sources], install, strict, log)


# =========================================================================== a synthetic store to try things on
DEMO_TRUTH = dict(orient=dict(stair=1.8, top=1.4, warp=0.6), build=dict(jumps=1.6, height=0.7))


def demo_store(root, seed=0, jobs=16, truth=None, overwrite=False):
    """a synthetic learning store for trying the dataset API, the plugins and docs/notebooks: job records of the real
    schema (box and cylinder meshes, candidate orientations with rule-book-like terms, placed copies, build terms) and
    labels of every kind drawn from a hidden 'truth' of multipliers (DEMO_TRUTH), from two simulated installs. Not real
    print data. overwrite=True replaces an earlier demo store (a folder with the DEMO marker), never other data."""
    import trimesh
    root = Path(root)
    if root.exists() and any(root.iterdir()):
        if not (overwrite and (root / "DEMO").exists()):
            raise ValueError(f"{root} is not empty (overwrite=True replaces an earlier demo store only)")
        shutil.rmtree(root)
    truth = truth or DEMO_TRUTH
    st = Store(root).ensure()
    (root / "DEMO").write_text("synthetic data from knapsack_learn.demo_store - not real prints\n")
    rng = np.random.default_rng(seed)
    installs = [rng.bytes(16).hex() for _ in range(2)]
    shapes = [("bracket", trimesh.creation.box((60, 40, 8))), ("cover", trimesh.creation.box((120, 80, 3))),
              ("bushing", trimesh.creation.cylinder(12, 30, sections=48)), ("block", trimesh.creation.box((30, 30, 30))),
              ("lid", trimesh.creation.cylinder(40, 6, sections=64))]
    T = ("stair", "top", "last", "first", "xsec", "warp", "height", "bleed")
    ups = [np.eye(3), np.diag([1.0, -1.0, -1.0]), np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]], float),
           np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]], float), np.array([[0, 0, 1], [0, 1, 0], [-1, 0, 0]], float),
           np.array([[0, 0, -1], [0, 1, 0], [1, 0, 0]], float)]
    c45, s45 = math.cos(math.pi / 4), math.sin(math.pi / 4)
    ups += [np.array([[1, 0, 0], [0, c45, -s45], [0, s45, c45]]), np.array([[c45, 0, s45], [0, 1, 0], [-s45, 0, c45]])]
    tm_true = lambda w, tm: sum(w.get(k, 0.0) * truth["orient"].get(k, 1.0) * tm.get(k, 0.0) for k in ORIENT_TERMS)
    kinds = {}
    for name, mesh in shapes:
        w = {k: 0.0 for k in ORIENT_TERMS}
        for k in T:
            w[k] = round(float(rng.uniform(0.3, 1.2)), 4)
        cands = []
        for i, R in enumerate(ups):
            tm = {k: round(float(rng.uniform(0, 1) if rng.random() < 0.7 else 0.0), 4) for k in T}
            for k in L1_TERMS:
                tm[k] = 0.0
            cands.append(dict(i=i, R=np.round(R, 6).tolist(), terms=tm,
                              pen=round(sum(w[k] * tm.get(k, 0.0) for k in ORIENT_TERMS), 4)))
        kinds[name] = dict(mesh=st.save_mesh(mesh), w=w, cands=cands, dims=[round(float(x), 2) for x in mesh.extents])
    recs = []
    for k in range(jobs):
        iid = installs[k % 2]
        names = list(rng.choice([n for n, _ in shapes], size=int(rng.integers(2, 4)), replace=False))
        parts, x0, n_cp = [], 5.0, 0
        for nm in names:
            kd = kinds[nm]
            qty = int(rng.integers(1, 4))
            order = sorted(kd["cands"], key=lambda c: c["pen"])
            cps = []
            for cpy in range(1, qty + 1):
                c = order[int(rng.integers(0, 3))]
                R = np.asarray(c["R"])
                ext = np.abs(R) @ np.asarray(kd["dims"])
                lo = np.array([x0, 10.0 + 5 * cpy, 5.0 + float(rng.uniform(0, 40))])
                x0 += float(ext[0]) + 8
                cps.append(dict(copy=cpy, i=c["i"], lo=np.round(lo, 2).tolist(), hi=np.round(lo + ext, 2).tolist(),
                                R=c["R"], t=np.round(lo, 3).tolist()))
            n_cp += qty
            parts.append(dict(key=nm, name=nm, mesh=kd["mesh"], qty=qty, classes=["plate"] if nm in ("cover", "lid") else [],
                              dims=kd["dims"], weights=kd["w"], quality=0.6, rules={}, candidates=kd["cands"], copies=cps))
        terms = dict(unplaced=0.0, quality=round(float(rng.uniform(1, 6)), 4), height=round(float(rng.uniform(20, 80)), 4),
                     jumps=round(float(rng.uniform(0.5, 9)), 4), homog=round(float(rng.uniform(0, 3)), 4),
                     center=round(float(rng.uniform(0, 2)), 4), low=round(float(rng.uniform(0, 2)), 4), group=0.0)
        r_ = sum(terms.values())
        recs.append(dict(
            id=f"20261001-{9 + k // 6:02d}{(k * 7) % 60:02d}00-demo{seed:02d}{k:02d}", schema=SCHEMA,
            time=f"2026-10-01T{9 + k // 6:02d}:{(k * 7) % 60:02d}:00", name=f"demo_{k:02d}", rulebook=pr.RULEBOOK_VERSION,
            install=iid, settings=dict(box=[380.0, 284.0, 380.0], gap=5.0, quality=0.6, priority="balanced",
                                       material="PA12", print_profile="balanced", floor_mode="auto", run_time="normal",
                                       jump_1mm=0.4, jump_5mm=0.25, peak_x=1.5),
            learned=None, parts=parts,
            build=dict(requested=n_cp, placed=n_cp, height_mm=round(float(rng.uniform(60, 300)), 1),
                       density=dict(used=round(float(rng.uniform(0.04, 0.12)), 4), box=round(float(rng.uniform(0.01, 0.06)), 4)),
                       J=round(150 * r_ / (150 + r_), 4), terms=terms, tiers=dict(J0=0.0, J1=0.0, soft_cap=150.0),
                       jumps=dict(max_rel_1mm_interior=round(float(rng.uniform(0.1, 0.5)), 3), cost=terms["jumps"],
                                  ok=bool(terms["jumps"] < 5)), relaxed=[])))
    for rec in recs:
        st.log_job(rec)
    lab = lambda d, iid: st.add_label(dict(d, install=iid))
    sig = lambda z: 1.0 / (1.0 + math.exp(-z))
    for rec in recs:                                             # orientation pairs by the hidden truth
        for p in rec["parts"]:
            c, used = p["candidates"], set()
            for _ in range(2):
                a, b = (int(x) for x in rng.choice(len(c), size=2, replace=False))
                if _diff(c[a]["terms"], c[b]["terms"]) < MIN_DIFF or (a, b) in used:
                    continue
                used.add((a, b))
                z = 3.0 * (tm_true(p["weights"], c[b]["terms"]) - tm_true(p["weights"], c[a]["terms"]))
                win = "a" if rng.random() < sig(z) else "b"
                lab(dict(kind="orient_pair", job=rec["id"], part=p["key"], mesh=p["mesh"], ia=c[a]["i"], ib=c[b]["i"],
                         Ra=c[a]["R"], Rb=c[b]["R"], winner=win, weights=p["weights"], terms_a=c[a]["terms"],
                         terms_b=c[b]["terms"], note="", defects=[]), rec["install"])
    bscore = lambda t: sum(truth["build"].get(k, 1.0) * t.get(k, 0.0) for k in BUILD_TERMS)
    sc = sorted(bscore(r["build"]["terms"]) for r in recs)
    mid, spread = sc[len(sc) // 2], (sc[-1] - sc[0]) / 4 or 1.0
    for k, rec in enumerate(recs):
        z = (mid - bscore(rec["build"]["terms"])) / spread
        rating = int(np.clip(round(3 + 2 * math.tanh(z) + rng.normal(0, 0.4)), 1, 5))
        if k % 3 == 0:                                           # printed and rated, with copy feedback
            lab(dict(kind="build", job=rec["id"], rating=rating, defects=["thermal_lines"] if rating <= 2 else [],
                     note=""), rec["install"])
            for p in rec["parts"]:
                for cp in p["copies"]:
                    ca = next(c for c in p["candidates"] if c["i"] == cp["i"])
                    ok = tm_true(p["weights"], ca["terms"]) < 1.6
                    lab(dict(kind="print", job=rec["id"], part=p["key"], copy=cp["copy"], ok=bool(ok),
                             defects=[] if ok else ["stair"], note=""), rec["install"])
        if k % 3 == 1 or rating <= 2:                            # rated / flagged in the Result step
            rs = [x for x, cond in (("thermal", rec["build"]["terms"]["jumps"] > 6), ("density", rec["build"]["terms"]["height"] > 60),
                                    ("orientation", rng.random() < 0.3)) if cond]
            lab(dict(kind="run_flag", job=rec["id"], rating=rating, reasons=rs or ["other"],
                     comment="the fused area jumps in the middle" if "thermal" in rs else ""), rec["install"])
        if k % 4 == 2:                                           # a layout edit: the user smooths the profile
            t0 = rec["build"]["terms"]
            t1 = dict(t0, jumps=round(t0["jumps"] * 0.7, 4), height=round(t0["height"] * 1.02, 4))
            obj = lambda t: dict(J=round(150 * sum(t.values()) / (150 + sum(t.values())), 4), terms_raw=t,
                                 tiers=dict(J0=0.0, J1=0.0, soft_cap=150.0))
            lay = []
            for p in rec["parts"]:
                for cp in p["copies"]:
                    e = _euler(cp["R"])
                    lay.append(dict(name=f"{p['name']}_{cp['copy']}", template=p["key"], rx_deg=e[0], ry_deg=e[1],
                                    rz_deg=e[2], tx=cp["t"][0], ty=cp["t"][1], tz=cp["t"][2]))
            moved = [dict(d, tz=round(d["tz"] + 10.0, 3)) if i == 0 else d for i, d in enumerate(lay)]
            lab(dict(kind="layout_edit", job=rec["id"], source="training" if k % 8 == 2 else "result",
                     original=dict(parts=lay, objective=obj(t0)), edited=dict(parts=moved, objective=obj(t1)),
                     moves=[dict(copy=lay[0]["name"], axis="z", mm=10.0)], n_moves=1, note="moved up to smooth the profile"),
                rec["install"])
    # orientation edits: a copy turned from its packed candidate to another one, judged by the hidden truth (a random
    # stream of its own, so the labels above stay what they were before this kind existed)
    rng2 = np.random.default_rng(seed + 7919)
    for k, rec in enumerate(recs):
        if k % 2:
            continue
        p = rec["parts"][0]
        cp = p["copies"][0]
        a = next(c for c in p["candidates"] if c["i"] == cp["i"])
        b = p["candidates"][int(rng2.integers(0, len(p["candidates"])))]
        if b["i"] == a["i"]:
            continue
        z = 3.0 * (tm_true(p["weights"], a["terms"]) - tm_true(p["weights"], b["terms"]))
        win = "to" if rng2.random() < sig(z) else "from"
        d = _diff(a["terms"], b["terms"])
        src = ("training", "result", "label")[k % 3]
        lab(dict(kind="orient_edit", job=rec["id"], part=p["key"], mesh=p["mesh"],
                 copy=None if src == "label" else cp["copy"], source=src, winner=win, R_from=a["R"], R_to=b["R"],
                 weights=p["weights"], terms_from=a["terms"], terms_to=b["terms"], pen_from=a["pen"], pen_to=b["pen"],
                 d=round(d, 4), learnable=d >= MIN_DIFF, note="turned by hand", defects=[]), rec["install"])
    # adjustment trails (6.2): an editor session on every third job - the user lifts and lowers copies and turns one,
    # keeps a step when the hidden truth scores the layout better and takes it back (undo) otherwise; every second
    # session ends with a reset and one more step. A random stream of its own: the labels above stay what they were.
    rng3 = np.random.default_rng(seed + 104729)
    jobj = lambda t: dict(J=round(150 * sum(t.values()) / (150 + sum(t.values())), 4),
                          tiers=dict(J0=0.0, J1=0.0, soft_cap=150.0), terms_raw=dict(t))
    for k, rec in enumerate(recs):
        if k % 3 != 1:
            continue
        sid, src, n = f"demo{seed:02d}-{k:02d}", ("result", "training")[k % 2], [0]

        def step(moves, keep, t, turn=None):
            tail = moves[keep:]
            d = dict(kind="adjustment", job=rec["id"], source=src, session=sid, step=n[0], keep=keep,
                     n_moves=len(moves))
            if tail[:-1]:
                d["add"] = tail[:-1]
            if tail:
                d["move"] = tail[-1]
            d["objective"] = jobj(t)
            if turn:
                d["turn"] = turn
            lab(d, rec["install"])
            n[0] += 1
        names = [f"{p['name']}_{c['copy']}" for p in rec["parts"] for c in p["copies"]]
        t0 = dict(rec["build"]["terms"])
        moves, t = [], t0
        step(moves, 0, t)                                        # step 0: the layout the editor opened with
        for i in range(6):
            new = moves + [dict(op="move", part=names[i % len(names)], d=[0.0, 0.0, float(rng3.choice((-6, 4, 8)))])]
            t2 = dict(t, jumps=round(t["jumps"] * float(rng3.uniform(0.7, 1.3)), 4),
                      height=round(t["height"] * float(rng3.uniform(0.97, 1.04)), 4))
            turn = None
            if i == 3:                                           # a copy turned to another candidate
                p = rec["parts"][0]
                cp = p["copies"][0]
                a = next(c for c in p["candidates"] if c["i"] == cp["i"])
                b = next((c for c in p["candidates"] if _diff(a["terms"], c["terms"]) >= MIN_DIFF), None)
                if b is not None:
                    new[-1] = dict(op="rotate", part=f"{p['name']}_{cp['copy']}", axis="x", deg=90)
                    d = _diff(a["terms"], b["terms"])
                    turn = dict(part=p["key"], mesh=p["mesh"], copy=cp["copy"], R_from=a["R"], R_to=b["R"],
                                weights=p["weights"], terms_from=a["terms"], terms_to=b["terms"], pen_from=a["pen"],
                                pen_to=b["pen"], d=round(d, 4), learnable=True)
                    dq = tm_true(p["weights"], b["terms"]) - tm_true(p["weights"], a["terms"])
                    t2 = dict(t, quality=round(max(0.0, t["quality"] + dq), 4))
            step(new, len(moves), t2, turn)
            if bscore(t2) + t2["quality"] < bscore(t) + t["quality"]:    # better by the hidden truth: kept
                moves, t = new, t2
            else:                                                # taken back (undo)
                step(moves, len(moves), t)
        if k % 6 == 1 and len(moves) >= 2:                       # reset, and one more step
            moves, t = [], t0
            step(moves, 0, t)
            new = [dict(op="move", part=names[0], d=[0.0, 0.0, 5.0])]
            step(new, 0, dict(t, jumps=round(t["jumps"] * 0.8, 4)))
    return st


# =========================================================================== command line
def main(argv=None):
    hd = "learning folder (default ~/.knapsack/learning or KNAPSACK_LEARN_DIR)"
    common = argparse.ArgumentParser(add_help=False)          # --dir after the command too (v4: status --dir DIR)
    common.add_argument("--dir", default=argparse.SUPPRESS, help=hd)
    ap = argparse.ArgumentParser(description="knapsack learning data, learned weights and the dataset API")
    ap.add_argument("--dir", default=None, help=hd)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")
    add = lambda name, help_: sub.add_parser(name, help=help_, parents=[common])
    add("status", "counts, folder, active model")
    p = add("train", "train a new model version from all labels")
    p.add_argument("--model", help="model plugin: bradley_terry (default), rulebook or module:Class")
    p = add("activate", "let the packer use the newest model (Settings.use_learned auto)")
    p.add_argument("state", nargs="?", default="on", choices=("on", "off"))
    p = add("pairs", "the next orientation pairs worth labelling")
    p.add_argument("n", nargs="?", type=int, default=5)
    p = add("export", "the whole learning folder as a zip")
    p.add_argument("file", nargs="?", default="learning.zip")
    add("tables", "the dataset tables and their row counts")
    p = add("export-tables", "write the dataset tables (CSV, JSONL or Parquet) and schema.json")
    p.add_argument("out")
    p.add_argument("--format", default="csv", choices=("csv", "jsonl", "parquet"))
    p.add_argument("--tables", help="comma-separated table names (default: all)")
    p = add("schema", "the columns of every table (Markdown)")
    p.add_argument("--tables")
    p = add("merge", "merge learning folders, exported zips or submission zips into --dir")
    p.add_argument("sources", nargs="+")
    p.add_argument("--install", help="install id for sources that carry none")
    p = add("evaluate", "cross-validated agreement of a model plugin vs the plain rule book")
    p.add_argument("--model")
    p.add_argument("--folds", type=int, default=CV_FOLDS)
    p.add_argument("--seed", type=int, default=0)
    p = add("card", "the model card of a version (default: the newest)")
    p.add_argument("version", nargs="?", type=int)
    add("models", "every model version")
    p = add("import-model", "take over a model file trained elsewhere as a new version")
    p.add_argument("file")
    p = add("flag", "rate / flag a logged run")
    p.add_argument("job")
    p.add_argument("--rating", type=int)
    p.add_argument("--reason", action="append", default=[], choices=FLAG_REASONS)
    p.add_argument("--comment", default="")
    p = add("share", "opt-in sharing with the knapsack team: status | config | on | off | send | retry | clear")
    p.add_argument("action", choices=("status", "config", "on", "off", "send", "retry", "clear"))
    p.add_argument("jobs", nargs="*", help="send: learning job ids (default with --all: everything not sent yet)")
    p.add_argument("--url"); p.add_argument("--token")
    p.add_argument("--all", action="store_true", help="send: every label not sent yet, with its job")
    p.add_argument("--yes", action="store_true", help="send: I agree that this data is sent (required)")
    p = add("demo", "write a synthetic demo store (for the notebook and for trying plugins)")
    p.add_argument("out")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--overwrite", action="store_true")
    a = ap.parse_args(argv)
    st = Store(Path(a.dir).expanduser() if a.dir else None)
    say = lambda d: print(json.dumps(d, indent=1, default=str))
    if a.cmd == "status":
        say(st.stats())
    elif a.cmd == "train":
        m = train(st, model=a.model)
        if m:
            say(dict(version=m["version"], orient=m["orient"], build=m["build"], metrics=m["metrics"]))
    elif a.cmd == "activate":
        st.set_active(a.state == "on")
        print("active" if st.active() else "not active")
    elif a.cmd == "pairs":
        for p_ in next_pairs(st, a.n):
            print(json.dumps({k: p_[k] for k in ("job", "name", "ia", "ib", "pen_a", "pen_b")}))
    elif a.cmd == "export":
        print(export_zip(st, a.file))
    elif a.cmd == "tables":
        say(dataset(st).counts())
    elif a.cmd == "export-tables":
        say(export_tables(st, a.out, a.format, a.tables.split(",") if a.tables else None))
    elif a.cmd == "schema":
        print(schema_markdown(a.tables.split(",") if a.tables else None))
    elif a.cmd == "merge":
        reps = merge_stores(st, *a.sources, install=a.install)
        return 1 if any("error" in r for r in reps) else 0
    elif a.cmd == "evaluate":
        say(evaluate(st, a.model, a.folds, a.seed))
    elif a.cmd == "card":
        say(st.card(a.version) or {"error": "no model card"})
    elif a.cmd == "models":
        for v in st.versions():
            m = st.model_version(v) or {}
            print(json.dumps(dict(version=v, time=m.get("time"), plugin=(m.get("plugin") or {}).get("name"),
                                  orient=m.get("orient"), build=m.get("build"))))
    elif a.cmd == "import-model":
        m = import_model(st, a.file)
        print(f"model v{m['version']} imported - python knapsack_learn.py activate on to pack with it")
    elif a.cmd == "flag":
        print(flag_run(st, a.job, a.rating, a.reason, a.comment))
    elif a.cmd == "share":
        import knapsack_share as ks
        if a.action == "status":
            say(ks.status(st.root))
        elif a.action == "config":
            say({k: v for k, v in ks.set_config(st.root, a.url, a.token).items() if k != "token"})
        elif a.action in ("on", "off"):
            say({k: v for k, v in ks.set_config(st.root, enabled=a.action == "on").items() if k != "token"})
        elif a.action == "send":
            if not a.yes:
                print("nothing sent: add --yes to agree that the following is sent to the knapsack team:")
                for w in ks.WHAT_IS_SENT:
                    print("  - " + w)
                return 2
            say(ks.share_jobs(st.root, a.jobs, all_unsent=a.all or not a.jobs, consent=True,
                              app=dict(knapsack="cli", rulebook=pr.RULEBOOK_VERSION), log=print))
        elif a.action == "retry":
            say(ks.flush(st.root, force=True, log=print))
        elif a.action == "clear":
            print(f"{ks.clear(st.root)} submissions removed from the outbox")
    elif a.cmd == "demo":
        d = demo_store(a.out, a.seed, overwrite=a.overwrite)
        say(dict(dir=str(d.root), **dataset(d).counts()))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:                                      # output piped into head & co.: no traceback
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
        raise SystemExit(1)
