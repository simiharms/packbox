"""
knapsack_learn - learning data and learned weights, kept apart from the packing algorithm.

The packer never needs this module. It only (a) logs every job as learning data when Settings.learn_log is on and
(b) reads bounded weight multipliers when Settings.use_learned allows it (learned_weights - also what the app's
Parts step scores with, so the orientation it shows is the one the packer locks). Everything else - labelling, print
feedback, training, the model's history - lives here and in the app's Learning page (menu, not the main flow).

Data (one folder; default ~/.knapsack/learning, environment variable KNAPSACK_LEARN_DIR or Settings.learn_dir):
  jobs/<id>.json    one record per packing job: settings, per part its classes, dimensions, goal weights, the
                    candidate orientations (the best of each up-direction) with their rule-book terms incl. the L1
                    terms, the orientation of every placed copy, and the build-score terms and fused-area figures of
                    the layout. Weights, penalties and build terms are the rule book's: the learned multipliers the
                    job was packed with are kept apart under 'learned' (with the model version), so a model trained
                    on jobs it packed itself does not fit its own output.
  parts/<hash>.stl  the part meshes of the logged jobs (deduplicated), so they can be labelled later
  labels.jsonl      human labels, one JSON object per line:
                      orient_pair  two orientations of one part, which one is better (a / b / tie / both_bad)
                      print        a printed copy: ok, or the defects seen (DEFECTS)
                      build        a printed build: rating 1-5 and build-level defects
  models/<n>.json   every trained model (multipliers, data counts, metrics); model.json = the newest
  active            present = the packer may use model.json (Settings.use_learned "auto")

Learning (Bradley-Terry, i.e. logistic regression on pairs): the rule book scores an orientation as
pen = sum_k w_k x m_k x term_k + L1_WEIGHT x (faces + load + holes), with the HP-based goal weights w_k and
multipliers m_k = 1. A labelled pair "a is better than b" has the likelihood
sigma(beta x (sum_k w_k m_k (term_b,k - term_a,k) + L1_WEIGHT x (L1 terms_b - L1 terms_a))): the L1 terms decide
pairs with their fixed weight but are never scaled. Training first fits the scale beta with every m_k = 1 (the rule
book), then log m_k with beta fixed, with an L2 pull towards m = 1 and bounds BOUNDS, so the rule book stays the prior
and one label cannot overturn it (fitted together, beta grows as the multipliers separate the labels until the
likelihood outweighs the pull). Pairs come from orientation labels and from print feedback (within one part: a copy
that printed well beats a copy in another orientation that showed defects the orientations differ in). Builds rated
by the user give pairs of layouts (higher rating beats lower) for multipliers on the build-score terms BUILD_TERMS;
the other terms of J count unscaled. What learning may change follows the hierarchy: L0 constraints and L1 part
requirements (face roles, load axis, holes critical, grouping) are never touched, 'unplaced' never.

    python knapsack_learn.py status | train | activate on|off | pairs [N] | export FILE.zip    [--dir DIR]
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import heapq
import json
import math
import os
import random
import re
import time
import zipfile
from pathlib import Path

import numpy as np

import knapsack_rules as pr

SCHEMA = 2                       # 2: rule-book weights, penalties and build terms in a job record; L1 terms logged
BOUNDS = (0.5, 2.0)              # a learned multiplier stays within these factors of the rule-book weight
L2_PRIOR = 16.0                  # pull of log(multiplier) towards 0 (the rule book): one label moves a multiplier by a
                                 # few %, a bound takes about 20 consistent ones
LOG_BETA = (-6.0, 6.0)           # range of log(scale beta), fitted with every multiplier 1 ...
BETA_MIN = dict(orient=1.0, build=0.1)   # ... but at least this per unit of penalty / of J: labels that mostly disagree
                                         # with the rule book still teach the multipliers
MIN_PAIRS = 20                   # orientation pairs needed before a model is trained
MIN_BUILDS = 8                   # rated builds needed before build-score multipliers are trained
MIN_DIFF = 0.05                  # term difference below which two orientations teach nothing (Z spins, near-duplicates)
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
ID_RE = re.compile(r"[\w-]+")    # job ids and mesh hashes are file names inside the store, never paths


def default_dir(settings=None):
    d = getattr(settings, "learn_dir", "") if settings is not None else ""
    return Path(d or os.environ.get("KNAPSACK_LEARN_DIR") or Path.home() / ".knapsack" / "learning")


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _id_ok(x):
    return isinstance(x, str) and ID_RE.fullmatch(x) is not None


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
    pick = lambda d, names: {k: _clip(v) for k, v in (d or {}).items() if k in names}
    return pick(m.get("orient"), ORIENT_TERMS), pick(m.get("build"), BUILD_TERMS)


def _unscale(vals, mult):
    """values scaled by learned multipliers back to the rule book's ('unplaced' is never scaled)"""
    mult = mult or {}
    return {k: (v / _clip(mult[k]) if k in mult and k != "unplaced" else v) for k, v in (vals or {}).items()}


def _upgrade(rec):
    """a job record as of SCHEMA. Schema 1 logged the part weights, the candidate penalties and the build terms with
    the job's learned multipliers (rec['learned']) in: back to the rule book's"""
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
    rec["schema"] = SCHEMA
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
        rec.setdefault("id", hashlib.sha1(json.dumps(rec, sort_keys=True, default=str).encode()).hexdigest()[:12])
        self.ensure()
        with self._p("labels.jsonl").open("a") as fh:
            fh.write(json.dumps(rec, separators=(",", ":"), default=float) + "\n")
        return rec["id"]

    def labels(self, kind=None):
        f = self._p("labels.jsonl")
        out = []
        if f.exists():
            for line in f.read_text().splitlines():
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

    def save_model(self, m):
        self.ensure()
        n = len(list(self._p("models").glob("*.json"))) + 1
        m = dict(m, version=n, time=_now())
        txt = json.dumps(m, indent=1, default=float)
        _write(self._p("models", f"{n:04d}.json"), txt)
        _write(self._p("model.json"), txt)
        return m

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
        rows = _pairs_from_labels(self)
        return dict(dir=str(self.root), jobs=self.n_jobs(), labels=kinds,
                    pairs_decisive=sum(1 for r in rows if r[2] == "pair"), pairs_print=sum(1 for r in rows if r[2] == "print"),
                    pairs_train=len(rows), rated_builds=_build_pairs(self)[1], model=m and dict(
            version=m.get("version"), time=m.get("time"), orient=_learnable(m)[0], build=_learnable(m)[1],
            metrics=m.get("metrics")), active=self.active(), min_pairs=MIN_PAIRS, min_builds=MIN_BUILDS,
            defects=list(DEFECTS), build_defects=list(BUILD_DEFECTS), bounds=list(BOUNDS))


# =========================================================================== logging a job (called by pack)
def _terms_vec(tm):
    tm = tm or {}
    return {k: round(float(tm.get(k, 0.0)), 5) for k in ORIENT_TERMS + L1_TERMS if k in tm}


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
            quality=float(pr.part_quality(t, settings)), rules={k: v for k, v in (t.rules or {}).items() if k != "faces"},
            candidates=cands,
            copies=[dict(copy=int(p.copy), i=int(p.orient_index), lo=np.round(p.lo, 2).tolist(),
                         hi=np.round(p.hi, 2).tolist()) for p in ps]))
    lb = (summary.get("learned") or {}).get("build") or {}
    ob = summary.get("objective") or {}
    if ob.get("terms_raw") and ob.get("tiers"):
        # tiered J (knapsack_core.objective): terms are compressed contributions to J; terms_raw are the terms
        # uncompressed and without learned multipliers (sum = J0 + J1 + r). The rule-book J of the layout from them:
        # J0 + J1 + soft_cap x r / (soft_cap + r)
        obj = {k: float(v) for k, v in ob["terms_raw"].items()}
        tr = ob["tiers"]
        U, J1, S = float(tr.get("J0") or 0.0), float(tr.get("J1") or 0.0), float(tr.get("soft_cap") or 0.0)
        r = max(0.0, float(sum(obj.values())) - U - J1)
        J_rb = U + J1 + (S * r / (S + r) if S > 0 else r)
        tiers = dict(J0=round(U, 4), J1=round(J1, 4), soft_cap=S)   # build pairs compare these first (_build_pairs)
    else:                                                        # a summary of an engine before the tiered J
        obj = _unscale(ob.get("terms") or {}, lb)
        J_rb = float(sum(obj.values())) if obj else None
        tiers = None
    J = ob.get("J")
    jumps = summary.get("jumps") or {}
    rid = time.strftime("%Y%m%d-%H%M%S") + "-" + hashlib.sha1(json.dumps(
        [p["mesh"] for p in parts] + [_now()], default=str).encode()).hexdigest()[:6]
    s = summary.get("settings") or {}
    return dict(
        id=rid, schema=SCHEMA, time=_now(), name=name, rulebook=pr.RULEBOOK_VERSION,
        settings={k: s.get(k) for k in ("box", "gap", "quality", "priority", "emphasis", "material", "print_profile",
                                        "floor_mode", "run_time", "jump_1mm", "jump_5mm", "peak_x") if k in s},
        learned=summary.get("learned"), parts=parts,
        build=dict(requested=summary.get("requested"), placed=summary.get("placed"),
                   height_mm=summary.get("used_height_mm"), density=summary.get("density"),
                   J=round(float(J_rb), 4) if lb and J_rb is not None else J,
                   terms={k: round(float(v), 4) for k, v in obj.items()}, tiers=tiers,
                   jumps={k: jumps.get(k) for k in ("max_rel_1mm_interior", "max_rel_5mm_interior", "peak_max",
                                                    "onset_max", "finish_max", "area_ref_cm2", "cost", "ok")},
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
    labelled are skipped."""
    rng = random.Random(seed)
    mult = (store.model() or {}).get("orient") or {}
    mv = np.array([_clip(mult.get(k, 1.0)) for k in ORIENT_TERMS])
    done = _labelled(store)
    pool = {}
    for f in store.job_files(job):
        for e in _job_pairs(f):
            if e[0] not in done:
                pool[e[0]] = e
    pool = list(pool.values())
    score = [abs(float(e[5] @ mv) + e[6]) / (1.0 + e[7]) + 0.05 * rng.random() for e in pool]
    out = []
    for i in heapq.nsmallest(n, range(len(pool)), key=score.__getitem__):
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
                                note=str(note)[:500], defects=[d for d in defects if d in DEFECTS]))


def label_print(store, job, part, copy, ok, defects=(), note=""):
    defects = [d for d in defects if d in DEFECTS]
    return store.add_label(dict(kind="print", job=job, part=part, copy=int(copy), ok=bool(ok) and not defects,
                                defects=defects, note=str(note)[:500]))


def label_build(store, job, rating, defects=(), note=""):
    return store.add_label(dict(kind="build", job=job, rating=int(np.clip(int(rating), 1, 5)),
                                defects=[d for d in defects if d in BUILD_DEFECTS], note=str(note)[:500]))


# =========================================================================== training
def _label_weights(store, r, recs):
    """the rule-book weights of an orientation label (labels of schema 1 copied them with the job's learned
    multipliers in)"""
    if int(r.get("schema") or 1) >= 2:
        return r.get("weights") or {}
    jid = str(r.get("job"))
    if jid not in recs:
        recs[jid] = store.job(jid)
    return _unscale(r.get("weights"), ((recs[jid] or {}).get("learned") or {}).get("orient"))


def _pairs_from_labels(store):
    """(x, y, kind, offset) rows for the orientation model (_pair_x; y = 1 if a is better). Pairs without a learnable
    difference teach nothing and are left out (of training, the counts and the agreement)."""
    rows, recs = [], {}
    for r in store.labels("orient_pair"):
        if r.get("winner") not in ("a", "b"):
            continue
        ta, tb = r.get("terms_a") or {}, r.get("terms_b") or {}
        if _diff(ta, tb) < MIN_DIFF:
            continue
        x, o = _pair_x(_label_weights(store, r, recs), ta, tb)
        rows.append((x, 1.0 if r["winner"] == "a" else 0.0, "pair", o))
    # print feedback: within one part, a copy that printed well beats a copy in another orientation with defects -
    # if the two orientations differ in the terms of those defects (DEFECTS; a copy marked bad without a defect: in
    # any term). Defects no orientation term explains (elephant skin, other) give no pair.
    prints = {}
    for r in store.labels("print"):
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
        good = {orient[c] for c, r in cp.items() if r.get("ok") and c in orient}
        bad = {}                                                 # orientation -> the terms its defects point to
        for c, r in cp.items():
            if not r.get("ok") and c in orient:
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
                rows.append((x, 1.0, "print", o))
    return rows


def _newest_ratings(store):
    """job -> its newest build label (a build rated again counts once, with the newest rating)"""
    out = {}
    for r in store.labels("build"):
        out[str(r.get("job"))] = r
    return out


def _build_pairs(store):
    """(x, y, 'build', offset) rows for the build-score model, of two rated builds the higher rating is the better:
    x_k = term_b,k - term_a,k over BUILD_TERMS, offset = the difference of the other (unscaled) terms of J. Only pairs
    with the same J0 and J1 (build tiers; a record without them: J0 = its 'unplaced' term, J1 0 - the linear J before
    the tiers): the engine ranks two builds by J0, then J1, and only then by Js(r), which rises with r - so the
    multipliers inside r decide nothing between builds that differ in a part or an L1 unit, and the raw soft terms
    (thousands of units) must not be fitted against them. Returns (rows, number of rated builds with build terms)."""
    rated = []
    for jid, r in _newest_ratings(store).items():
        b = (store.job(jid) or {}).get("build") or {}
        terms = b.get("terms") or {}
        if terms:
            tr = b.get("tiers") or {}
            tier = (float(tr.get("J0", terms.get("unplaced", 0.0)) or 0.0), float(tr.get("J1") or 0.0))
            rated.append((r["rating"], terms, tier))
    rows = []
    for i in range(len(rated)):
        for j in range(len(rated)):
            if rated[i][0] > rated[j][0] and max(abs(a - b) for a, b in zip(rated[i][2], rated[j][2])) < 1e-3:
                ta, tb = rated[i][1], rated[j][1]
                x = np.array([float(tb.get(k, 0.0)) - float(ta.get(k, 0.0)) for k in BUILD_TERMS])
                if np.abs(x).sum() > 1e-9:
                    rows.append((x, 1.0, "build", sum(float(tb.get(k, 0.0)) - float(ta.get(k, 0.0))
                                                      for k in set(ta) | set(tb) if k not in BUILD_TERMS)))
    return rows, len(rated)


def fit_bt(rows, names, l2=L2_PRIOR, bounds=BOUNDS, beta_min=BETA_MIN["orient"]):
    """Bradley-Terry fit, P(a better) = sigma(beta (x . m + offset)) with the multipliers m = exp(theta): first the
    scale beta with every multiplier 1 (the rule book; at least beta_min), then theta with beta fixed, bounded and
    pulled towards 0 by l2 |theta|^2. (Fitted together, beta grows as theta separates the labels and outweighs the
    pull: one label could reach the bounds.) Returns (multipliers, beta, accuracy of the rule book, accuracy of the
    fit, cross-validated accuracy or None)."""
    from scipy.optimize import minimize, minimize_scalar
    from scipy.special import expit
    X = np.array([r[0] for r in rows], float).reshape(len(rows), len(names))
    y = np.array([r[1] for r in rows], float)
    o = np.array([r[3] if len(r) > 3 else 0.0 for r in rows], float)
    used = np.abs(X).sum(0) > 1e-12
    lo, hi = math.log(bounds[0]), math.log(bounds[1])

    def nll(s, yf):                                              # -log-likelihood of y with p = sigma(s); stable form
        return float((np.logaddexp(0, -s) * yf + np.logaddexp(0, s) * (1 - yf)).sum())

    def fit(Xf, yf, of):
        s0 = Xf.sum(1) + of
        b = max(beta_min, math.exp(minimize_scalar(lambda v: nll(math.exp(v) * s0, yf), bounds=LOG_BETA,
                                                   method="bounded").x))

        def f(th):
            m = np.exp(th)
            s = b * (Xf @ m + of)
            return nll(s, yf) + l2 * float(th @ th), b * m * (Xf.T @ (expit(s) - yf)) + 2 * l2 * th
        res = minimize(f, np.zeros(Xf.shape[1]), jac=True, method="L-BFGS-B",
                       bounds=[(lo, hi) if used[j] else (0.0, 0.0) for j in range(Xf.shape[1])])
        return res.x, b

    def acc(Xf, yf, of, th):
        s = Xf @ np.exp(th) + of
        return float(((s > 0) == (yf > 0.5)).mean()) if len(yf) else None
    th, beta = fit(X, y, o)
    base = acc(X, y, o, np.zeros(X.shape[1]))
    cv = None
    if len(y) >= 30:                                             # 5-fold cross-validation
        idx = np.random.default_rng(0).permutation(len(y))
        hits = []
        for f_ in range(5):
            te = idx[f_::5]; tr = np.setdiff1d(idx, te)
            t2, _ = fit(X[tr], y[tr], o[tr])
            hits.append(acc(X[te], y[te], o[te], t2) * len(te))
        cv = float(sum(hits) / len(y))
    mult = {n: round(float(math.exp(t)), 3) for n, t, u in zip(names, th, used) if u}
    return mult, float(beta), base, acc(X, y, o, th), cv


def train(store, log=print):
    """trains the orientation multipliers (and the build-score multipliers once enough builds are rated); saves a
    new model version. Returns the model, or None when there is not enough data."""
    rows = _pairs_from_labels(store)
    brows, n_builds = _build_pairs(store)
    model = dict(rulebook=pr.RULEBOOK_VERSION, bounds=list(BOUNDS), l2=L2_PRIOR, orient={}, build={},
                 data=dict(pairs=sum(1 for r in rows if r[2] == "pair"), print_pairs=sum(1 for r in rows if r[2] == "print"),
                           rated_builds=n_builds), metrics={})
    if len(rows) < MIN_PAIRS and n_builds < MIN_BUILDS:
        log(f"learn: {len(rows)} orientation pairs ({MIN_PAIRS} needed), {n_builds} rated builds ({MIN_BUILDS} needed) "
            f"- no model trained")
        return None
    if len(rows) >= MIN_PAIRS:
        mult, beta, base, fit_acc, cv = fit_bt(rows, ORIENT_TERMS)
        model["orient"] = mult
        model["metrics"]["orient"] = dict(n=len(rows), agreement_rulebook=base, agreement_fit=fit_acc,
                                          agreement_cv=cv, scale=beta)
        log(f"learn: orientation model from {len(rows)} pairs - agreement rule book {base:.0%}, learned {fit_acc:.0%}"
            + (f", cross-validated {cv:.0%}" if cv is not None else " (too few pairs for cross-validation)"))
    if n_builds >= MIN_BUILDS and brows:
        mult, beta, base, fit_acc, cv = fit_bt(brows, BUILD_TERMS, beta_min=BETA_MIN["build"])
        model["build"] = mult
        model["metrics"]["build"] = dict(n=len(brows), builds=n_builds, agreement_rulebook=base, agreement_fit=fit_acc,
                                         agreement_cv=cv, scale=beta)
        log(f"learn: build-score model from {n_builds} rated builds - agreement {base:.0%} -> {fit_acc:.0%}")
    return store.save_model(model)


def export_zip(store, path):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in store.root.rglob("*"):
            if f.is_file():
                z.write(f, f.relative_to(store.root))
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="knapsack learning data and learned weights")
    ap.add_argument("cmd", choices=("status", "train", "activate", "pairs", "export"))
    ap.add_argument("arg", nargs="?")
    ap.add_argument("--dir", help="learning folder (default ~/.knapsack/learning or KNAPSACK_LEARN_DIR)")
    a = ap.parse_args(argv)
    st = Store(a.dir or None)
    if a.cmd == "status":
        print(json.dumps(st.stats(), indent=1))
    elif a.cmd == "train":
        m = train(st)
        if m:
            print(json.dumps(dict(version=m["version"], orient=m["orient"], build=m["build"], metrics=m["metrics"]), indent=1))
    elif a.cmd == "activate":
        st.set_active((a.arg or "on") == "on")
        print("active" if st.active() else "not active")
    elif a.cmd == "pairs":
        for p in next_pairs(st, int(a.arg or 5)):
            print(json.dumps({k: p[k] for k in ("job", "name", "ia", "ib", "pen_a", "pen_b")}))
    elif a.cmd == "export":
        print(export_zip(st, a.arg or "learning.zip"))


if __name__ == "__main__":
    main()
