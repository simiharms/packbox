"""
knapsack_learn - learning data and learned weights, kept apart from the packing algorithm.

The packer never needs this module. It only (a) logs every job as learning data when Settings.learn_log is on and
(b) reads bounded weight multipliers when Settings.use_learned allows it. Everything else - labelling, print
feedback, training, the model's history - lives here and in the app's Learning page (menu, not the main flow).

Data (one folder; default ~/.knapsack/learning, environment variable KNAPSACK_LEARN_DIR or Settings.learn_dir):
  jobs/<id>.json    one record per packing job: settings, per part its classes, dimensions, goal weights, the
                    candidate orientations with their rule-book terms, the orientation of every placed copy, and the
                    build-score terms and fused-area figures of the layout
  parts/<hash>.stl  the part meshes of the logged jobs (deduplicated), so they can be labelled later
  labels.jsonl      human labels, one JSON object per line:
                      orient_pair  two orientations of one part, which one is better (a / b / tie / both_bad)
                      print        a printed copy: ok, or the defects seen (DEFECTS)
                      build        a printed build: rating 1-5 and build-level defects
  models/<n>.json   every trained model (multipliers, data counts, metrics); model.json = the newest
  active            present = the packer may use model.json (Settings.use_learned "auto")

Learning (Bradley-Terry, i.e. logistic regression on pairs): the rule book scores an orientation as
pen = sum_k w_k x m_k x term_k, with the HP-based goal weights w_k and multipliers m_k = 1. A labelled pair "a is
better than b" has the likelihood sigma(beta x sum_k w_k m_k (term_b,k - term_a,k)). Training fits log m_k (and the
scale beta) with an L2 pull towards m = 1 and bounds BOUNDS, so the rule book stays the prior and one label cannot
overturn it. Pairs come from orientation labels and from print feedback (within one part: a copy that printed well
beats a copy in another orientation that showed defects). Builds rated by the user give pairs of layouts (higher
rating beats lower) for multipliers on the build-score terms. What learning may change follows the hierarchy:
L0 constraints and L1 part requirements are never touched, 'unplaced' never.

    python knapsack_learn.py status | train | activate on|off | pairs [N] | export FILE.zip    [--dir DIR]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import time
import zipfile
from pathlib import Path

import numpy as np

import knapsack_rules as pr

SCHEMA = 1
BOUNDS = (0.5, 2.0)              # a learned multiplier stays within these factors of the rule-book weight
L2_PRIOR = 0.5                   # pull of log(multiplier) towards 0 (the rule book)
MIN_PAIRS = 20                   # orientation pairs needed before a model is trained
MIN_BUILDS = 8                   # rated builds needed before build-score multipliers are trained
N_CAND = 12                      # candidate orientations kept per part in a job record
RESERVE_I = 1000                 # candidate index of the k-th orientation the quality filter rejected
ORIENT_TERMS = tuple(pr.ORIENT_TERMS)                         # L2 / L3 orientation terms (L1 terms are fixed)
BUILD_TERMS = ("height", "quality", "jumps", "homog", "center", "low", "group")   # not 'unplaced' (L0)
DEFECTS = {                      # print defect -> the rule-book terms that should have prevented it
    "stair": ("stair",), "rough_top": ("top", "last"), "first_layer": ("first",), "bleed": ("bleed",),
    "warpage": ("warp", "long", "ribs"), "sinks": ("last", "dense"), "porosity": ("thinwall",),
    "small_features": ("smallup",), "holes": ("cyl",), "tiger": ("tiger",), "surface_colour": ("matsurf",),
    "dimensions": ("height", "warp", "cyl"), "elephant_skin": (), "other": (),
}
BUILD_DEFECTS = ("warpage", "thermal_lines", "rough_tops", "elephant_skin", "colour", "porosity", "other")


def default_dir(settings=None):
    d = getattr(settings, "learn_dir", "") if settings is not None else ""
    return Path(d or os.environ.get("KNAPSACK_LEARN_DIR") or Path.home() / ".knapsack" / "learning")


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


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
        f = self._p("parts", f"{h}.stl")
        return f if f.exists() else None

    def log_job(self, rec):
        self.ensure()
        self._p("jobs", rec["id"] + ".json").write_text(json.dumps(rec, separators=(",", ":"), default=float))
        return rec["id"]

    def n_jobs(self):
        d = self._p("jobs")
        return sum(1 for _ in d.glob("*.json")) if d.exists() else 0

    def jobs(self):
        out = []
        for f in sorted(self._p("jobs").glob("*.json")) if self._p("jobs").exists() else []:
            try:
                r = json.loads(f.read_text())
            except Exception:
                continue
            out.append(dict(id=r["id"], time=r.get("time"), name=r.get("name", ""), parts=len(r.get("parts", [])),
                            placed=r.get("build", {}).get("placed"), requested=r.get("build", {}).get("requested")))
        return out

    def job(self, jid):
        f = self._p("jobs", f"{jid}.json")
        return json.loads(f.read_text()) if f.exists() else None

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
                if kind is None or r.get("kind") == kind:
                    out.append(r)
        return out

    # ---- models
    def model(self):
        f = self._p("model.json")
        return json.loads(f.read_text()) if f.exists() else None

    def save_model(self, m):
        self.ensure()
        n = len(list(self._p("models").glob("*.json"))) + 1
        m = dict(m, version=n, time=_now())
        txt = json.dumps(m, indent=1, default=float)
        self._p("models", f"{n:04d}.json").write_text(txt)
        self._p("model.json").write_text(txt)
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
                    pairs_train=len(rows), rated_builds=len(_newest_ratings(self)), model=m and dict(
            version=m.get("version"), time=m.get("time"), orient=m.get("orient"), build=m.get("build"),
            metrics=m.get("metrics")), active=self.active(), min_pairs=MIN_PAIRS, min_builds=MIN_BUILDS,
            defects=list(DEFECTS), build_defects=list(BUILD_DEFECTS), bounds=list(BOUNDS))


# =========================================================================== logging a job (called by pack)
def _terms_vec(tm):
    tm = tm or {}
    return {k: round(float(tm.get(k, 0.0)), 5) for k in ORIENT_TERMS if k in tm}


def job_record(summary, placed, templates, settings, store, name=""):
    """the learning record of one packing job (see the module doc); part meshes go to the store"""
    by_t = {}
    for p in placed:
        by_t.setdefault(id(p.template), []).append(p)
    parts = []
    for t in templates:
        if t.orients is None or t.penalty is None or t.source == "(generated cage)" or t.info.get("in_cage"):
            continue
        ps = by_t.get(id(t), [])
        n = t.n_free or len(t.orients)
        keep = [int(i) for i in np.argsort(t.penalty[:n], kind="stable")[:N_CAND]]
        for p in ps:
            if p.orient_index not in keep:
                keep.append(int(p.orient_index))
        prio = pr.part_weights(t, settings)
        parts.append(dict(
            key=t.uid or t.name, name=t.name, mesh=store.save_mesh(t.mesh), qty=int(t.qty),
            classes=list(t.info.get("classes") or []), dims=[round(float(x), 2) for x in (t.info.get("dims") or [])],
            weights={k: round(float(prio.get(k, 0.0)), 4) for k in ORIENT_TERMS},
            quality=float(pr.part_quality(t, settings)), rules={k: v for k, v in (t.rules or {}).items() if k != "faces"},
            candidates=[dict(i=i, R=np.round(np.asarray(t.orients[i]), 6).tolist(), pen=round(float(t.penalty[i]), 4),
                             terms=_terms_vec(t.terms[i] if t.terms and i < len(t.terms) else None)) for i in keep]
            # the orientations the quality filter rejected (index RESERVE_I + k): the alternatives worth labelling
            + [dict(i=RESERVE_I + k, R=np.round(np.asarray(R), 6).tolist(), pen=round(float(p_), 4), terms=_terms_vec(tm))
               for k, (R, p_, tm) in enumerate(getattr(t, "reserve", None) or [])],
            copies=[dict(copy=int(p.copy), i=int(p.orient_index), lo=np.round(p.lo, 2).tolist(),
                         hi=np.round(p.hi, 2).tolist()) for p in ps]))
    obj = (summary.get("objective") or {}).get("terms") or {}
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
                   J=(summary.get("objective") or {}).get("J"), terms={k: round(float(v), 4) for k, v in obj.items()},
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
    """learning data without packing: the candidate orientations of the given parts (no placed copies), so they
    can be labelled right away (the app's 'Label these parts'). Works on copies; the templates are not changed."""
    import knapsack_core as pc
    st = store or Store(default_dir(settings))
    pk = pc.Packer(settings)
    work = []
    for t in templates:
        c = pc.clone_template(t, share=False)
        pr.reclassify(c, settings)
        pk.orientations(c, delta=1.0)                            # a wide choice to label
        work.append(c)
    summary = dict(settings=dict((k, getattr(settings, k, None)) for k in ("box", "gap", "quality", "priority",
                                                                          "material", "print_profile")),
                   requested=sum(t.qty for t in templates), placed=0)
    return st.log_job(job_record(summary, [], work, settings, st, name))


def learned_weights(settings):
    """the multipliers the packer uses (Settings.use_learned: auto = if activated in the store, on, off), or None"""
    mode = str(getattr(settings, "use_learned", "auto") or "auto").lower()
    if mode == "off":
        return None
    st = Store(default_dir(settings))
    if mode == "auto" and not st.active():
        return None
    m = st.model()
    if not m:
        return None
    return dict(version=m.get("version"), orient=m.get("orient") or {}, build=m.get("build") or {})


# =========================================================================== pairs to label
def _model_pen(cand, weights, mult):
    return sum(weights.get(k, 0.0) * mult.get(k, 1.0) * v for k, v in cand["terms"].items())


def next_pairs(store, n=1, seed=None, job=None):
    """orientation pairs worth labelling: two candidates of one logged part whose rule-book terms differ but whose
    current scores are close (the model is least sure there); pairs already labelled are skipped"""
    rng = random.Random(seed)
    m = store.model() or {}
    mult = m.get("orient") or {}
    done = {(r.get("job"), r.get("part"), tuple(sorted((r.get("ia"), r.get("ib"))))) for r in store.labels("orient_pair")}
    pool = []
    for js in store.jobs():
        if job and js["id"] != job:
            continue
        rec = store.job(js["id"])
        for part in rec.get("parts", []):
            c = part["candidates"]
            for a in range(len(c)):
                for b in range(a + 1, len(c)):
                    if (rec["id"], part["key"], tuple(sorted((c[a]["i"], c[b]["i"])))) in done:
                        continue
                    ta, tb = c[a]["terms"], c[b]["terms"]
                    diff = sum(abs(ta.get(k, 0) - tb.get(k, 0)) for k in set(ta) | set(tb))
                    if diff < 0.05:                              # Z spins / near-duplicates: nothing to learn
                        continue
                    gap = abs(_model_pen(c[a], part["weights"], mult) - _model_pen(c[b], part["weights"], mult))
                    pool.append((gap / (1.0 + diff) + 0.05 * rng.random(), rec["id"], part, c[a], c[b]))
    pool.sort(key=lambda x: x[0])
    out = []
    for _, jid, part, a, b in pool[:n]:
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
    part = next((p for p in (rec or {}).get("parts", []) if p["key"] == pair["part"]), None)
    if part is None:
        raise ValueError("unknown job / part")
    cand = {c["i"]: c for c in part["candidates"]}
    return store.add_label(dict(kind="orient_pair", job=pair["job"], part=pair["part"], ia=int(pair["ia"]),
                                ib=int(pair["ib"]), winner=winner, weights=part["weights"],
                                terms_a=cand[int(pair["ia"])]["terms"], terms_b=cand[int(pair["ib"])]["terms"],
                                note=str(note)[:500], defects=[d for d in defects if d in DEFECTS]))


def label_print(store, job, part, copy, ok, defects=(), note=""):
    defects = [d for d in defects if d in DEFECTS]
    return store.add_label(dict(kind="print", job=job, part=part, copy=int(copy), ok=bool(ok) and not defects,
                                defects=defects, note=str(note)[:500]))


def label_build(store, job, rating, defects=(), note=""):
    return store.add_label(dict(kind="build", job=job, rating=int(np.clip(int(rating), 1, 5)),
                                defects=[d for d in defects if d in BUILD_DEFECTS], note=str(note)[:500]))


# =========================================================================== training
def _pairs_from_labels(store):
    """(x, y) rows for the orientation model: x_k = w_k (term_b,k - term_a,k), y = 1 if a is better"""
    rows = []
    for r in store.labels("orient_pair"):
        if r.get("winner") not in ("a", "b"):
            continue
        w, ta, tb = r["weights"], r["terms_a"], r["terms_b"]
        x = [w.get(k, 0.0) * (tb.get(k, 0.0) - ta.get(k, 0.0)) for k in ORIENT_TERMS]
        rows.append((x, 1.0 if r["winner"] == "a" else 0.0, "pair"))
    # print feedback: within one part, a copy that printed well beats a copy with defects in another orientation
    prints = {}
    for r in store.labels("print"):
        prints.setdefault((r["job"], r["part"]), {})[int(r["copy"])] = r
    for (jid, key), cp in prints.items():
        rec = store.job(jid)
        part = next((p for p in (rec or {}).get("parts", []) if p["key"] == key), None)
        if part is None:
            continue
        cand = {c["i"]: c for c in part["candidates"]}
        orient = {c["copy"]: c["i"] for c in part["copies"]}
        good = [orient[c] for c, r in cp.items() if r.get("ok") and c in orient]
        bad = [orient[c] for c, r in cp.items() if not r.get("ok") and c in orient]
        for g in set(good):
            for b in set(bad):
                if g == b or g not in cand or b not in cand:
                    continue
                ta, tb = cand[g]["terms"], cand[b]["terms"]
                rows.append(([part["weights"].get(k, 0.0) * (tb.get(k, 0.0) - ta.get(k, 0.0)) for k in ORIENT_TERMS],
                             1.0, "print"))
    return rows


def _newest_ratings(store):
    """job -> its newest build label (a build rated again counts once, with the newest rating)"""
    out = {}
    for r in store.labels("build"):
        out[r["job"]] = r
    return out


def _build_pairs(store):
    rated = []
    for jid, r in _newest_ratings(store).items():
        rec = store.job(jid)
        if rec:
            rated.append((r["rating"], rec["build"].get("terms") or {}))
    rows = []
    for i in range(len(rated)):
        for j in range(len(rated)):
            if rated[i][0] > rated[j][0]:
                ta, tb = rated[i][1], rated[j][1]
                rows.append(([tb.get(k, 0.0) - ta.get(k, 0.0) for k in BUILD_TERMS], 1.0, "build"))
    return rows, len(rated)


def fit_bt(rows, names, l2=L2_PRIOR, bounds=BOUNDS):
    """Bradley-Terry fit of log-multipliers theta (bounded, L2 towards 0) and a scale beta > 0.
    Returns (multipliers, beta, accuracy of the rule book, accuracy of the fit, cross-validated accuracy or None)."""
    from scipy.optimize import minimize
    X = np.array([r[0] for r in rows], float); y = np.array([r[1] for r in rows], float)
    used = np.abs(X).sum(0) > 1e-12
    lo, hi = math.log(bounds[0]), math.log(bounds[1])

    def fit(Xf, yf):
        k = Xf.shape[1]

        def f(v):
            th, lb = v[:k], v[k]
            s = math.exp(lb) * (Xf @ np.exp(th))
            # log-likelihood of y with p = sigma(s); stable form
            ll = -(np.logaddexp(0, -s) * yf + np.logaddexp(0, s) * (1 - yf)).sum()
            return -ll + l2 * float((th * th).sum())
        v0 = np.zeros(k + 1)
        res = minimize(f, v0, method="L-BFGS-B", bounds=[(lo, hi) if used[j] else (0.0, 0.0) for j in range(k)]
                       + [(-6.0, 6.0)])
        return res.x[:k], res.x[k]

    def acc(Xf, yf, th, lb):
        s = Xf @ np.exp(th)
        return float(((s > 0) == (yf > 0.5)).mean()) if len(yf) else None
    th, lb = fit(X, y)
    base = acc(X, y, np.zeros(X.shape[1]), 0.0)
    cv = None
    if len(y) >= 30:                                             # 5-fold cross-validation
        idx = np.random.default_rng(0).permutation(len(y))
        hits = []
        for f_ in range(5):
            te = idx[f_::5]; tr = np.setdiff1d(idx, te)
            t2, l2_ = fit(X[tr], y[tr])
            hits.append(acc(X[te], y[te], t2, l2_) * len(te))
        cv = float(sum(hits) / len(y))
    mult = {n: round(float(math.exp(t)), 3) for n, t, u in zip(names, th, used) if u}
    return mult, float(math.exp(lb)), base, acc(X, y, th, lb), cv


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
        mult, beta, base, fit_acc, cv = fit_bt(brows, BUILD_TERMS)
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
