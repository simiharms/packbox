#!/usr/bin/env python3
"""
bench_seeds - a multi-seed bench of knapsack (the research of 2026-12-10: "measure before changing anything" - the same
code gave a largest 1 mm change of 85 % and 16 % on two seeds, so a change smaller than the spread between seeds cannot
be seen in one run). It packs built-in synthetic jobs (or a job file of your own) over several seeds and variants, each
run in its own subprocess, strictly one after the other, and tabulates the median and the spread of every metric with
the paired difference (same seed) to the first variant. By default it packs what knapsack 7 packs (--mode v7): every
part upright in a rotation the operator chose, turned about Z only, with the settings knapsack 7 fixes.

    python bench_seeds.py --jobs mix,cavity --seeds 0-4 --variant base \\
        --variant "nocav:knapsack_core.CAVITY_PREFER=False" -o OUT
    python bench_seeds.py --jobs mix --seeds 0,1 --evals 150 --settings '{"compact_time": 600, "cs_time": 600}' -o OUT
    python bench_seeds.py --jobs mix --seeds 0,1 --variant base --variant "q0:s.quality=0.0" -o OUT
    python bench_seeds.py --mode auto --repo ../v6_checkout --jobs cavity --seeds 0-2 -o OUT   # a 6.x checkout's engine
    python bench_seeds.py --job-file my_job.py --seeds 0 --max-copies 40 -o OUT       # a job of your own
    python bench_seeds.py --table OUT                                                 # the table again (OUT/runs.jsonl)

Options
  --mode M         v7 (default) | auto.
                   v7: the packing mode of knapsack 7. Every part gets the rules of knapsack_v7.coerce_rules:
                   orientation 'upright' in the operator's rotation R, and its grouping. R of a built-in job's part is
                   fixed per job: drawn once from a generator seeded by the job's name, never by the run's seed, so
                   every seed and variant packs the same job. The hosts of the cavity jobs keep their opening up (as
                   imported, or turned about Z); of the other parts about half are tilted (15-90 deg about an axis in
                   their own XY plane) and half stay as imported; the cubes of 'overfull' stay as imported. A job
                   file keeps the R its templates give. The settings: the job's, --settings, then the ones knapsack 7
                   fixes (knapsack_v7.pin_settings: quality, search, goal mix, no learning, no relaxed orientations),
                   then the variant's - so only a variant can change a fixed setting (s.quality=0.0); one given
                   with --settings fails the run. The record of a run holds 'mode' and the parts' tilts.
                   auto: as before knapsack 7 - the parts' own rules (most parts orientation 'auto': the engine's
                   orientation search) and the engine's default settings. For a 6.x checkout (--repo).
                   --resume refuses an output folder whose runs are of the other mode.
  --jobs J1,J2     built-in jobs (below), default mix,cavity; with --job-file only the file's job unless --jobs is given
  --seeds S        0-4 | 0,2,7 | 0-2,9   (Settings.seed; default 0-4)
  --variant V      repeatable: 'base' (nothing changed) or 'name:TARGET=value,TARGET=value,...'. TARGET is a module
                   attribute set before packing - knapsack_core.CONST or knapsack_optimizer.CONST (short: core. pc.
                   opt. po.) - or a Settings field: settings.FIELD (short: s.). A value is a Python literal (True, 0.5,
                   "auto", (0.05, 0.08)) or else a plain string; commas inside brackets or quotes belong to the value.
                   An unknown attribute or field fails the run (a typo never measures nothing). The first variant is
                   the reference of the paired differences. Default: base
  --settings JSON  Settings fields for every run, over the job's own
  --evals N        Settings.optimizer_evals, default 200: evaluation mode - the optimizer's result is the same for a seed
                   on any machine, under any load and for any number of workers; 0 = time mode (the machine's speed and
                   load decide how far the search gets: not reproducible). Compaction and the cross-section pass keep
                   their time budgets: a run they cut (column 'cut') can differ by a move between two runs - give them
                   room for small effects: --settings '{"compact_time": 600, "cs_time": 600}' (they stop converged)
  --workers N      Settings.workers, default 1 (a run with N > 1 starts N optimizer processes)
  --repo PATH      the checkout whose engine is imported (default: the folder of this file)
  --job-file PATH  a python file with templates(pc) -> [Template] and optionally settings() -> dict (or a dict
                   SETTINGS): the job 'file' (--job-name to rename it). Its own __main__ code does not run
  --max-copies N   scale a job's copies down to at most N in all, every part keeping at least one (0 = as built)
  --timeout S      per run, default 600 s: a run that takes longer is recorded as failed
  --audit          also audit every layout (knapsack_audit): FAIL / ERROR rows per run
  --resume         skip the runs OUT/runs.jsonl already holds (job, seed, variant)
  --table OUT      only print / write the table of OUT/runs.jsonl
  -o OUT           output folder: runs.jsonl (one JSON line per run), table.txt, table.json, logs/JOB_VARIANT_sSEED.log

Built-in jobs (deterministic shapes from trimesh and knapsack_testparts, no files):
  mix            roomy: 32 copies of six kinds, two grouped families (discs, plates)
  cavity         roomy: four large open hosts - an open box, a bowl, a tube and a frame (a 20 mm tall rectangular
                 ring) - and 34 small parts that fit their cavities
  cavity_scarce  four hosts (about 108 x 108 x 60 mm) fill the floor of a box 30 mm taller than they are: none of the
                 26 small parts is flat enough for the 10 mm above the hosts, so they fit only in the cavities
  scarce         height-scarce: 46 copies of blocks and cylinders
  clips          like the owner's build of 2026-12-07: three grouped families of 18 small clips, two plates and two
                 frames, quality 0 (54 + 4 copies: the bench's limit is 60); in mode v7 the quality is the fixed one
  overfull       a box where a few of the 34 cubes are left over

One JSON line per run: job, seed, variant, mode (v7: with the parts' tilts), requested / placed / unplaced, J with its
terms and tiers, height, density, the fused-area jumps (summary 'jumps': interior max within 1 mm / 5 mm, peak, start,
finish, violations), the nested copies (summary 'nesting'), the grouped families' levels (summary 'groups'), run time
and stage times (summary 'timing'), the optimizer (evaluations, rounds, stopped by, J greedy / optimizer / final,
finish rows, provenance, the choice by nests if one was made), the cross-section pass (metrics and jump cost before / after) and the stages of J. A failed
run is a line with 'error'.
The table: per job x variant the median and the IQR (below 5 seeds the min-max) of each metric, and the median of the
paired differences (same job and seed) to the first variant, with how many seeds it was better / worse.
"""
from __future__ import annotations

import argparse, ast, json, math, os, subprocess, sys, tempfile, time, traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
JOBS = ("mix", "cavity", "cavity_scarce", "scarce", "clips", "overfull")
MODES = ("v7", "auto")                  # v7: what knapsack 7 packs (the default); auto: the parts' own rules, as 6.x
V7_TILTS = (15.0, 30.0, 45.0, 60.0, 90.0)       # mode v7: the tilts a built-in job's parts are drawn from [deg]
MODULES = {"knapsack_core": "knapsack_core", "core": "knapsack_core", "pc": "knapsack_core",
           "knapsack_optimizer": "knapsack_optimizer", "opt": "knapsack_optimizer", "po": "knapsack_optimizer"}
SETTINGS_KEYS = ("settings", "s")
# every run: no learning data written, no learned model (the results depend on the code alone), no small-parts cage
FIXED = dict(learn_log=False, use_learned="off")
# table columns: (metric key, label, format, lower is better?)
COLUMNS = [("placed", "placed", "{:.0f}", False), ("unplaced", "unpl", "{:.0f}", True), ("J", "J", "{:.1f}", True),
           ("height", "height", "{:.1f}", True), ("density", "dens%", "{:.2f}", None),
           ("max1_in", "1mm%", "{:.0f}", True), ("max5_in", "5mm%", "{:.0f}", True), ("peak", "peak", "{:.2f}", True),
           ("nested", "nested", "{:.0f}", None), ("levels_extra", "lv+", "{:.0f}", True),
           ("runtime", "time s", "{:.0f}", True), ("evaluations", "evals", "{:.0f}", None),
           ("time_cut", "cut", "{:.0f}", None)]


# =========================================================================== CLI helpers
def parse_seeds(text):
    """'0-4' | '0,2,7' | '0-2,9' -> [0, 1, 2, 9] (in order, no repeats)"""
    out = []
    for part in str(text).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:                                 # a range (seeds are not negative)
            a, b = (int(x) for x in part.split("-", 1))
            out += [k for k in (range(a, b + 1) if b >= a else range(a, b - 1, -1)) if k not in out]
        elif int(part) not in out:
            out.append(int(part))
    if not out:
        raise ValueError(f"no seeds in {text!r}")
    return out


def _split_top(text, sep=","):
    """text split at sep outside brackets and quotes"""
    out, cur, depth, quote = [], [], 0, None
    for ch in text:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch; cur.append(ch)
        elif ch in "([{":
            depth += 1; cur.append(ch)
        elif ch in ")]}":
            depth -= 1; cur.append(ch)
        elif ch == sep and depth == 0:
            out.append("".join(cur)); cur = []
        else:
            cur.append(ch)
    out.append("".join(cur))
    return [x.strip() for x in out if x.strip()]


def _value(text):
    try:
        return ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return text


def parse_variant(text):
    """'base' -> {name: base, attrs: [], settings: {}}; 'name:knapsack_core.X=1,s.quality=0.0' -> module attributes
    [(module, attribute, value)] and Settings fields"""
    text = text.strip()
    if ":" not in text:
        if "=" in text:
            raise ValueError(f"variant {text!r}: give it a name, e.g. 'myname:{text}'")
        return dict(name=text or "base", attrs=[], settings={})
    name, body = text.split(":", 1)
    name = name.strip()
    if not name:
        raise ValueError(f"variant {text!r} has no name")
    attrs, sets = [], {}
    for item in _split_top(body):
        if "=" not in item:
            raise ValueError(f"variant {name}: {item!r} is not TARGET=value")
        target, val = item.split("=", 1)
        target = target.strip()
        if "." not in target:
            raise ValueError(f"variant {name}: {target!r} names no module (knapsack_core.X, knapsack_optimizer.X, "
                             f"s.FIELD)")
        mod, attr = target.rsplit(".", 1)
        if mod in SETTINGS_KEYS:
            sets[attr] = _value(val.strip())
        elif mod in MODULES:
            attrs.append([MODULES[mod], attr, _value(val.strip())])
        else:
            raise ValueError(f"variant {name}: unknown module {mod!r} (knapsack_core, knapsack_optimizer, settings)")
    return dict(name=name, attrs=attrs, settings=sets)


# =========================================================================== built-in jobs
def _cup(profile, sections, rot45=False):
    """a watertight solid of revolution about Z from a closed (r, z) profile that starts and ends on the axis"""
    import numpy as np
    import trimesh
    m = trimesh.creation.revolve(np.asarray(profile, float), sections=sections)
    if rot45:                                       # 4 sections: a square, its sides along X and Y
        m.apply_transform(trimesh.transformations.rotation_matrix(math.pi / 4, [0, 0, 1]))
    trimesh.repair.fix_normals(m)
    return m


def open_box(side, H, wall=5.0, floor=5.0):
    """an open box (square, side x side x H, walls `wall` thick, a floor `floor` thick, open at the top)"""
    R, r = side / 2 * math.sqrt(2), (side / 2 - wall) * math.sqrt(2)
    return _cup([(0, 0), (R, 0), (R, H), (r, H), (r, floor), (0, floor)], 4, True)


def bowl(D, H, d0, wall=5.0, floor=5.0):
    """a bowl: diameter d0 at the floor widening to D at the rim, H tall"""
    R, R0 = D / 2, d0 / 2
    return _cup([(0, 0), (R0, 0), (R, H), (R - wall, H), (R0 - 0.7 * wall, floor), (0, floor)], 48)


def _extrude(poly, tri, h):
    """a prism: the polygon (counter-clockwise) with its triangles, extruded h (no shapely needed)"""
    import numpy as np
    import trimesh
    m = trimesh.creation.extrude_triangulation(np.asarray(poly, float), np.asarray(tri, int), h)
    trimesh.repair.fix_normals(m)
    return m


def u_clip(L=30.0, W=12.0, t=3.0, h=10.0):
    """a U-shaped clip, L x W, walls t, extruded h"""
    return _extrude([(0, 0), (L, 0), (L, W), (L - t, W), (L - t, t), (t, t), (t, W), (0, W)],
                    [(0, 1, 4), (0, 4, 5), (1, 2, 3), (1, 3, 4), (0, 5, 6), (0, 6, 7)], h)


def l_clip(a=26.0, b=18.0, t=3.0, h=8.0):
    """an L-shaped clip, legs a and b, t thick, extruded h"""
    return _extrude([(0, 0), (a, 0), (a, t), (t, t), (t, b), (0, b)], [(0, 1, 2), (0, 2, 3), (0, 3, 4), (0, 4, 5)], h)


def _items(pc, spec):
    """[(name, mesh, copies, rules)] -> analysed templates"""
    out = []
    for name, mesh, qty, rules in spec:
        t = pc.Template(name=name, source=name + ".stl", mesh=mesh, qty=int(qty), uid=name, rules=dict(rules or {}))
        pc.analyze(t)
        out.append(t)
    return out


def v7_rotations(job, parts):
    """mode v7: the operator's rotation of every part of a built-in job, {part: R (3 x 3 rows) or None = as imported}.
    Fixed per job: drawn once from a generator seeded by the job's name - never by the run's seed - so every seed and
    variant packs the same job. parts: [(name, role)] in the job's order. Role 'host': the opening stays up - as
    imported or, every second one on average, turned about Z by a multiple of 15 deg; 'flat': as imported; any other
    part is free: half of a job's free parts (rounded down, at least one of two) are tilted by one of V7_TILTS about
    an axis in their own XY plane (R = Rx(tilt) Rz(a), a a multiple of 15 deg), the others stay as imported"""
    import zlib
    import numpy as np
    rng = np.random.default_rng(zlib.crc32(f"bench_seeds v7 {job}".encode()))

    def rz(deg):
        c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])

    def rx(deg):
        c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]])
    free = [n for n, role in parts if role not in ("host", "flat")]
    k = max(1, len(free) // 2) if len(free) > 1 else 0
    tilted = {free[int(i)] for i in rng.permutation(len(free))[:k]}
    out = {}
    for name, role in parts:
        R = None
        if role == "host":
            if rng.random() < 0.5:
                R = rz(15.0 * int(rng.integers(1, 24)))
        elif name in tilted:
            R = rx(float(rng.choice(V7_TILTS))) @ rz(15.0 * int(rng.integers(0, 12)))
        out[name] = None if R is None else [[round(float(x), 9) for x in row] for row in R]
    return out


def v7_rules(templates, rot=None):
    """mode v7: every template gets the rules of knapsack 7 (knapsack_v7.coerce_rules: orientation 'upright', the
    rotation R, the grouping; every other rule is dropped). rot: {part: R or None} of a built-in job (v7_rotations);
    without it a template keeps the R it has (a job file). Returns {part: tilt in degrees}"""
    import knapsack_v7 as v7
    tilts = {}
    for t in templates:
        r = dict(t.rules or {})
        if rot is not None:
            r["R"] = rot.get(t.name)
        t.rules = v7.coerce_rules(r)
        tilts[t.name] = v7.tilt_of(t.rules["R"])["tilt_deg"] if "R" in t.rules else 0.0
    return tilts


def job_templates(name, pc, mode="v7"):
    """(templates, settings dict) of a built-in job; mode 'v7': with the rules of knapsack 7 (v7_rules, the rotations
    of v7_rotations; each template's tilt in degrees as t._bench_tilt), 'auto': the parts' own rules"""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r} ({', '.join(MODES)})")
    spec, st, roles = job_spec(name)
    tpl = _items(pc, spec)
    if mode == "v7":
        tilts = v7_rules(tpl, v7_rotations(name, [(n, roles.get(n, "free")) for n, *_ in spec]))
        for t in tpl:
            t._bench_tilt = tilts[t.name]
    return tpl, st


def job_spec(name):
    """([(part, mesh, copies, rules)], settings dict, {part: role}) of a built-in job; the roles are those of
    v7_rotations ('host', 'flat'; a part without one is free)"""
    import trimesh
    import knapsack_testparts as tp
    box, cyl, ann = trimesh.creation.box, trimesh.creation.cylinder, trimesh.creation.annulus
    G, UP = dict(grouping="grouped"), dict(orientation="upright")
    # the owner's clearances (his build of 2026-12-07: gap 5, dense gap 10, floor 5, walls 10, top 10), no cage
    base = dict(cage_small=False, quality=0.5, gap=5.0, dense_gap=10.0, wall_z=5.0, wall_xy=10.0, wall_top=10.0)
    if name == "mix":
        spec = [("blk", box((30.0, 20.0, 15.0)), 8, None), ("disc", cyl(radius=15.0, height=4.0, sections=40), 8, G),
                ("plate", box((80.0, 50.0, 4.0)), 3, G), ("pin", cyl(radius=6.0, height=40.0, sections=24), 5, None),
                ("ring", ann(r_min=8.0, r_max=14.0, height=10.0, sections=32), 4, None), ("uclip", u_clip(), 4, None)]
        return spec, dict(base, box=(250.0, 200.0, 200.0)), {}
    if name in ("cavity", "cavity_scarce"):
        if name == "cavity":
            hosts = [("obox", open_box(100.0, 55.0), 1, UP), ("bowl", bowl(110.0, 45.0, 70.0), 1, UP),
                     ("tube", ann(r_min=28.0, r_max=34.0, height=80.0, sections=48), 1, UP),
                     ("frame", tp.frame_ring(L=120.0, S=80.0, T=20.0, w=7.0), 1, dict(orientation="fixed"))]
            small = [("cube", box((18.0, 18.0, 18.0)), 10, None),
                     ("pin", cyl(radius=6.0, height=30.0, sections=24), 8, None),
                     ("disc", cyl(radius=10.0, height=4.0, sections=32), 8, None),
                     ("blk", box((24.0, 14.0, 10.0)), 8, None)]
            return hosts + small, dict(base, box=(300.0, 250.0, 200.0)), {h[0]: "host" for h in hosts}
        # four hosts of about 108 x 108 x 60 mm fill the floor 2 x 2 (236 mm usable: 2 x 108 + gap); above them 10 mm
        # (box 90: floor 5, top 10, gap 5) - no small part is that flat (cube 18, pin D12, block 14 mm at its thinnest)
        hosts = [("obox", open_box(108.0, 60.0), 1, UP), ("bowl", bowl(108.0, 60.0, 70.0), 1, UP),
                 ("tube", ann(r_min=46.0, r_max=53.0, height=60.0, sections=48), 1, UP),
                 ("frame", tp.frame_ring(L=108.0, S=108.0, T=60.0, w=7.0), 1, dict(orientation="fixed"))]
        small = [("cube", box((18.0, 18.0, 18.0)), 10, None), ("pin", cyl(radius=6.0, height=30.0, sections=24), 8, None),
                 ("blk", box((24.0, 16.0, 14.0)), 8, None)]
        return hosts + small, dict(base, box=(256.0, 256.0, 90.0)), {h[0]: "host" for h in hosts}
    if name == "scarce":
        spec = [("blk", box((40.0, 30.0, 20.0)), 30, None), ("cyl", cyl(radius=12.0, height=30.0, sections=32), 16, None)]
        return spec, dict(base, box=(200.0, 200.0, 100.0)), {}
    if name == "clips":
        spec = [("clipU", u_clip(), 18, G), ("clipL", l_clip(), 18, G),
                ("clipR", ann(r_min=7.0, r_max=11.0, height=6.0, sections=32), 18, G),
                ("plate", box((120.0, 80.0, 4.0)), 2, None),
                ("frame", tp.frame_ring(L=100.0, S=70.0, T=6.0, w=8.0), 2, None)]
        return spec, dict(base, quality=0.0, box=(300.0, 250.0, 250.0)), {}
    if name == "overfull":                         # 4 x 4 cubes per layer, 2 layers (no dense gap: 5 mm between them;
        spec = [("cube", box((40.0, 40.0, 40.0)), 34, dict(orientation="fixed"))]   # fixed: not tilted onto an edge)
        return spec, dict(base, box=(205.0, 205.0, 110.0), dense_gap=0.0), dict(cube="flat")
    raise ValueError(f"unknown job {name!r} (built in: {', '.join(JOBS)})")


def file_job(path, pc):
    """(templates, settings dict) of a job file: templates(pc), settings() or SETTINGS"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("_bench_job_file", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tpl = list(mod.templates(pc))
    st = mod.settings() if callable(getattr(mod, "settings", None)) else getattr(mod, "SETTINGS", None)
    return tpl, dict(st or {})


def cap_copies(templates, n):
    """the copies scaled down to at most n in all (every part keeps at least one); returns the requested count before"""
    tot = sum(t.qty for t in templates)
    if not n or tot <= n:
        return tot
    f = n / tot
    for t in templates:
        t.qty = max(1, int(math.floor(t.qty * f)))
    while sum(t.qty for t in templates) > n and any(t.qty > 1 for t in templates):
        max(templates, key=lambda t: t.qty).qty -= 1
    return tot


# =========================================================================== one run (child process)
def _r(x, nd=3):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, nd) if math.isfinite(x) else None


def run_metrics(summ, placed, unplaced, runtime, pc):
    """the JSON record of a finished run (summary keys, robust to an engine without some of them)"""
    obj = summ.get("objective") or {}
    jr = summ.get("jumps") or {}
    cs = summ.get("cross_section") or {}
    opt = summ.get("optimizer") or {}
    groups = [g for g in (summ.get("groups") or []) if g.get("grouping") == "grouped"]
    lv = [dict(part=g.get("template"), members=g.get("members"), levels=len(g.get("levels_mm") or []),
               needed=g.get("levels_needed"), per_level=g.get("per_level"), levels_mm=g.get("levels_mm"))
          for g in groups]
    nest = summ.get("nesting") or []
    hosts = {}
    for row in nest:
        h = str(row.get("host", "")).rsplit("_", 1)[0]
        hosts[h] = hosts.get(h, 0) + 1
    dens = (summ.get("density") or {}).get("used")
    # the later stages keep their time budgets in evaluation mode: a run they cut is not reproducible to the move
    comp = summ.get("compaction") or {}
    cut = [k for k, v in (("compaction", comp.get("stopped_by")), ("cross_section", cs.get("stopped_by"))) if v == "time"]
    rec = dict(requested=summ.get("requested"), placed=summ.get("placed"), unplaced=len(summ.get("unplaced") or []),
               unplaced_names=list(summ.get("unplaced") or []),
               J=_r(obj.get("J")), terms={k: _r(v) for k, v in (obj.get("terms") or {}).items()},
               tiers=obj.get("tiers"), stages=[[x.get("stage"), x.get("J")] for x in (obj.get("stages") or [])],
               height=_r(summ.get("used_height_mm"), 1), density=_r(100 * dens, 3) if dens is not None else None,
               max1_in=_r(100 * jr["max_rel_1mm_interior"], 1) if jr.get("max_rel_1mm_interior") is not None else None,
               max5_in=_r(100 * jr["max_rel_5mm_interior"], 1) if jr.get("max_rel_5mm_interior") is not None else None,
               peak=_r(jr.get("peak_max")), onset=_r(jr.get("onset_max")), finish=_r(jr.get("finish_max")),
               jump_cost=_r(jr.get("cost"), 4), jumps_ok=jr.get("ok"),
               violations=[[v.get("z_mm"), v.get("kind"), v.get("value")] for v in (jr.get("violations") or [])
                           if v.get("kind") != "taper"][:40],
               nested=len(nest), nest_hosts=hosts, nest_trapped=len((summ.get("nest_check") or {}).get("trapped") or []),
               nest_removed=len((summ.get("nest_check") or {}).get("removed") or []),
               levels=lv, levels_extra=sum(max(0, x["levels"] - (x["needed"] or x["levels"])) for x in lv),
               min_gap=_r(summ.get("min_gap_mm"), 2), runtime=_r(runtime, 1),
               timing={k: v for k, v in (summ.get("timing") or {}).items() if isinstance(v, (int, float))},
               evaluations=opt.get("evaluations"), rounds=opt.get("rounds"), stopped_by=opt.get("stopped_by"),
               optimizer=dict(method=opt.get("method"), chains=opt.get("chains"), processes=opt.get("processes"),
                              J_greedy=opt.get("J_greedy"), J_optimizer=opt.get("J_optimizer"),
                              J_final=opt.get("J_final"), improved=opt.get("improved"),
                              moves_accepted=opt.get("moves_accepted"), temperatures=opt.get("temperatures"),
                              finish_rows=(opt.get("finish") or {}).get("rows"), provenance=opt.get("provenance"),
                              nest_choice=opt.get("nest_choice")),
               cross_section=dict(metrics_before=cs.get("metrics_before"), metrics_after=cs.get("metrics_after"),
                                  score_before=cs.get("score_before"), score_after=cs.get("score_after"),
                                  moves=cs.get("moves"), reverted=cs.get("reverted"), stopped_by=cs.get("stopped_by")),
               relaxed_steps=len(((summ.get("relaxed_search") or {}).get("steps")) or []),
               time_cut=len(cut), time_cut_stages=cut, compaction_stopped_by=comp.get("stopped_by"),
               engine=summ.get("engine"))
    return rec


def run_settings(spec, st, pc):
    """the Settings fields of a run, for Settings.from_dict: the job's (st), --settings, the bench's own (FIXED, the
    seed, the workers, the evaluations); in mode v7 then the ones knapsack 7 fixes (knapsack_v7.pin_settings, as every
    v7 path sets them) - one of them given with --settings is an error, it would measure nothing -; then the
    variant's, which may change a fixed one"""
    d = dict(st)
    d.update(spec.get("settings") or {})
    d.update(FIXED, seed=int(spec["seed"]), workers=int(spec["workers"]), optimizer_evals=int(spec["evals"]))
    if (spec.get("mode") or "auto") == "v7":
        import knapsack_v7 as v7
        fixed = [k for k in (spec.get("settings") or {}) if k in v7.V7_PINNED]
        if fixed:
            raise ValueError(f"--settings {', '.join(fixed)}: fixed by knapsack 7 (pin_settings) - set "
                             f"{'it' if len(fixed) == 1 else 'them'} in a variant (s.{fixed[0]}=...)")
        sp = v7.pin_settings(pc.Settings.from_dict(d))
        d.update({k: getattr(sp, k) for k in v7.V7_PINNED})
    for k, v in spec["variant"]["settings"].items():
        if not hasattr(pc.Settings(), k):
            raise AttributeError(f"Settings has no field {k} (variant {spec['variant']['name']})")
        d[k] = v
    return d


def child(spec):
    """one run: import the engine of spec['repo'], set the variant, build the job, pack, print the record"""
    repo = str(Path(spec["repo"]).resolve())
    here = str(HERE)
    sys.path[:] = [repo] + [p for p in sys.path if p and str(Path(p).resolve()) != here and p != repo]
    t_all = time.time()
    mode = spec.get("mode") or "auto"
    rec = dict(job=spec["job"], seed=spec["seed"], variant=spec["variant"]["name"], mode=mode, repo=repo)
    try:
        import knapsack_core as pc
        import knapsack_optimizer as po
        mods = {"knapsack_core": pc, "knapsack_optimizer": po}
        for mod, attr, val in spec["variant"]["attrs"]:
            if not hasattr(mods[mod], attr):
                raise AttributeError(f"{mod} has no attribute {attr} (variant {spec['variant']['name']})")
            setattr(mods[mod], attr, val)
        if mode not in MODES:
            raise ValueError(f"unknown mode {mode!r} ({', '.join(MODES)})")
        if mode == "v7":
            try:
                import knapsack_v7  # noqa: F401
            except ImportError as ex:
                raise ImportError(f"mode v7 needs knapsack_v7 in {repo} ({ex}); a 6.x checkout: --mode auto") from ex
        if spec["job"] == spec.get("file_job_name") and spec.get("job_file"):
            tpl, st = file_job(spec["job_file"], pc)
            if mode == "v7":
                rec["tilts"] = v7_rules(tpl)
        else:
            tpl, st = job_templates(spec["job"], pc, mode)
            if mode == "v7":
                rec["tilts"] = {t.name: t._bench_tilt for t in tpl}
        rec["requested_full"] = cap_copies(tpl, spec.get("max_copies") or 0)
        d = run_settings(spec, st, pc)
        s = pc.Settings.from_dict(d)
        rec["settings"] = {k: v for k, v in d.items() if k not in ("learned_weights",)}
        lines = []
        t0 = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            summ, placed, unplaced = pc.pack(tpl, s, str(Path(tmp) / "k"), "tessellated", False, log=lines.append,
                                             formats=())
        el = time.time() - t0
        rec.update(run_metrics(summ, placed, unplaced, el, pc))
        if spec.get("audit"):
            import knapsack_audit as pa
            ta = time.time()
            rows = pa.audit(summ, placed, unplaced, tpl, s)
            bad = [(r["rule"], str(r["part"])[:40], str(r["value"])[:80]) for r in rows
                   if r["status"] in ("FAIL", "ERROR")]
            rec.update(audit_fail=len(bad), audit_rows=bad[:20], audit_s=round(time.time() - ta, 1))
        if spec.get("log"):
            Path(spec["log"]).write_text("\n".join(str(x) for x in lines))
    except Exception as ex:
        rec["error"] = f"{type(ex).__name__}: {ex}"
        rec["traceback"] = traceback.format_exc(limit=-6)
    rec["wall_s"] = round(time.time() - t_all, 1)
    print("BENCH_RESULT " + json.dumps(rec, default=_json_default), flush=True)


def _json_default(x):
    try:
        import numpy as np
        if isinstance(x, np.integer):
            return int(x)
        if isinstance(x, np.floating):
            return float(x)
        if isinstance(x, np.ndarray):
            return x.tolist()
    except ImportError:
        pass
    return str(x)


# =========================================================================== the table
def _median(v):
    v = sorted(v)
    n = len(v)
    return None if not n else v[n // 2] if n % 2 else 0.5 * (v[n // 2 - 1] + v[n // 2])


def _quantile(v, q):
    """linear interpolation between order statistics (numpy's default)"""
    v = sorted(v)
    if not v:
        return None
    x = q * (len(v) - 1)
    i = int(math.floor(x))
    return v[i] if i + 1 >= len(v) else v[i] + (x - i) * (v[i + 1] - v[i])


def spread(v):
    """(median, lo, hi, kind): the IQR from 5 values on, the min-max below"""
    v = [x for x in v if x is not None]
    if not v:
        return None, None, None, "-"
    if len(v) >= 5:
        return _median(v), _quantile(v, 0.25), _quantile(v, 0.75), "IQR"
    return _median(v), min(v), max(v), "range"


def table(records, columns=COLUMNS):
    """{job: {variant: {metric: dict(median, lo, hi, kind, n, diff, better, worse)}}}; diff = the median of the paired
    differences (same seed) to the first variant, better / worse = seeds where the variant is better / worse (by the
    metric's direction; None: no direction)"""
    ok = [r for r in records if not r.get("error")]
    jobs, variants = [], []
    for r in records:
        if r["job"] not in jobs:
            jobs.append(r["job"])
        if r["variant"] not in variants:
            variants.append(r["variant"])
    out = {}
    for job in jobs:
        rows = [r for r in ok if r["job"] == job]
        vs = [v for v in variants if any(r["variant"] == v for r in rows)]
        if not vs:
            continue
        ref = {r["seed"]: r for r in rows if r["variant"] == vs[0]}
        out[job] = {}
        for v in vs:
            rv = [r for r in rows if r["variant"] == v]
            cell = dict(n=len(rv),
                        failed=sum(1 for r in records if r["job"] == job and r["variant"] == v and r.get("error")))
            for key, _, _, low in columns:
                med, lo, hi, kind = spread([r.get(key) for r in rv])
                d = [r.get(key) - ref[r["seed"]].get(key) for r in rv
                     if r["seed"] in ref and r.get(key) is not None and ref[r["seed"]].get(key) is not None]
                better = worse = None
                if low is not None and v != vs[0]:
                    better = sum(1 for x in d if (x < -1e-9 if low else x > 1e-9))
                    worse = sum(1 for x in d if (x > 1e-9 if low else x < -1e-9))
                cell[key] = dict(median=med, lo=lo, hi=hi, kind=kind, diff=_median(d) if d and v != vs[0] else None,
                                 better=better, worse=worse, pairs=len(d))
            out[job][v] = cell
    return out


def _fmt(fmt, x):
    """a whole-number format shows a half (the median of an even number of counts) with one decimal"""
    half = abs(2 * x - round(2 * x)) < 1e-9 and abs(x - round(x)) > 1e-9
    return f"{x:.1f}" if fmt == "{:.0f}" and half else fmt.format(x)


def table_text(tab, columns=COLUMNS):
    """the table as text: per job one block, per variant a line of 'median [lo-hi]' and, after the first variant, a
    line of paired differences 'd=+x (better/worse)'"""
    lines = []
    for job, cells in tab.items():
        vs = list(cells)
        kinds = {c[k]["kind"] for c in cells.values() for k, *_ in columns if c[k]["kind"] != "-"}
        lines.append(f"== {job}  (median [{'/'.join(sorted(kinds)) or '-'}]; d = median paired difference to "
                     f"'{vs[0]}', (b/w) = seeds better / worse)")
        head = ["variant", "n"] + [lab for _, lab, _, _ in columns]
        rows = [head]
        for v in vs:
            c = cells[v]
            row = [v, f"{c['n']}" + (f"+{c['failed']}F" if c["failed"] else "")]
            for key, _, fmt, _ in columns:
                m = c[key]
                if m["median"] is None:
                    row.append("-")
                elif m["lo"] == m["hi"]:
                    row.append(_fmt(fmt, m["median"]))
                else:
                    row.append(f"{_fmt(fmt, m['median'])} [{_fmt(fmt, m['lo'])}-{_fmt(fmt, m['hi'])}]")
            rows.append(row)
            if v != vs[0]:
                drow = ["", "d"]
                for key, _, fmt, low in columns:
                    m = c[key]
                    if m["diff"] is None:
                        drow.append("")
                        continue
                    s = ("+" if m["diff"] > 0 else "") + _fmt(fmt, m["diff"])
                    drow.append(s + (f" ({m['better']}/{m['worse']})" if m["better"] is not None else ""))
                rows.append(drow)
        w = [max(len(r[i]) for r in rows) for i in range(len(head))]
        for r in rows:
            lines.append("  ".join(x.rjust(w[i]) if i else x.ljust(w[i]) for i, x in enumerate(r)))
        lines.append("")
    return "\n".join(lines)


def provenance_text(records):
    """per job x variant, where the optimizer's winners came from (summary optimizer.provenance): how often a search
    candidate won over the start layout, and per seed chain / temperature rank (0 = coldest) / round / move / strategy
    gene with its thermal multiplier; the replica swaps accepted per temperature pair, summed over the seeds"""
    lines = []
    keys = []
    for r in records:
        if not r.get("error") and (r["job"], r["variant"]) not in keys:
            keys.append((r["job"], r["variant"]))
    for job, v in keys:
        rs = [r for r in records if r["job"] == job and r["variant"] == v and not r.get("error")]
        pvs = [(r["seed"], (r.get("optimizer") or {}).get("provenance")) for r in rs]
        pvs = [(sd, pv) for sd, pv in pvs if isinstance(pv, dict)]
        if not pvs:
            continue
        won = [(sd, pv) for sd, pv in pvs if pv.get("source") == "optimizer"]
        items = []
        for sd, pv in pvs:
            st = pv.get("strategy") or {}
            tm = st.get("thermal")
            gene = f"s{st.get('index')}/th{'-' if tm is None else f'{tm:g}'}"
            if pv.get("source") == "optimizer":
                o = pv.get("origin") or {}
                items.append(f"seed {sd}: c{o.get('chain')} T{o.get('T_rank')} r{o.get('round')} {o.get('move')} {gene}")
            else:
                items.append(f"seed {sd}: start ({pv.get('start')}) {gene}")
        sw = {}
        for _, pv in pvs:
            for x in pv.get("swaps") or []:
                k = tuple(x.get("T_rank") or ())
                a = sw.setdefault(k, [0, 0])
                a[0] += int(x.get("accepted") or 0); a[1] += int(x.get("tried") or 0)
        lines.append(f"  {job} / {v}: the optimizer won {len(won)}/{len(pvs)} - " + "; ".join(items)
                     + ("; swaps accepted " + ", ".join(f"{k[0]}-{k[1]} {a}/{t}" for k, (a, t) in sorted(sw.items()))
                        if sw else ""))
    return ("provenance (c chain, T temperature rank 0 = coldest, r round, move, s strategy gene / th thermal "
            "multiplier, '-' = greedy default):\n" + "\n".join(lines) + "\n") if lines else ""


def read_runs(path):
    out = []
    if Path(path).exists():
        for line in Path(path).read_text().splitlines():
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    return out


def modes_of(records):
    """the packing modes of the records, sorted (a record without one is of mode 'auto': written before the bench
    had modes)"""
    return sorted({r.get("mode") or "auto" for r in records})


def write_table(outdir, records):
    tab = table(records)
    md = modes_of(records)
    txt = (f"packing mode: {' + '.join(md)}\n\n" if md else "") + table_text(tab) + provenance_text(records)
    Path(outdir, "table.txt").write_text(txt + "\n")
    Path(outdir, "table.json").write_text(json.dumps(tab, indent=1))
    return txt


# =========================================================================== main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], epilog=__doc__.split("\n\n", 1)[1],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--_child", help=argparse.SUPPRESS)
    ap.add_argument("--mode", default="v7", choices=MODES)
    ap.add_argument("--jobs", default=None)
    ap.add_argument("--seeds", default="0-4")
    ap.add_argument("--variant", action="append", default=[])
    ap.add_argument("--settings", default=None)
    ap.add_argument("--evals", type=int, default=200)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--repo", default=str(HERE))
    ap.add_argument("--job-file", default=None)
    ap.add_argument("--job-name", default="file")
    ap.add_argument("--max-copies", type=int, default=0)
    ap.add_argument("--timeout", type=float, default=600.0)
    ap.add_argument("--audit", action="store_true")
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--table", default=None, metavar="OUT")
    ap.add_argument("-o", "--out", default=None)
    a = ap.parse_args(argv)
    if a._child:
        child(json.loads(a._child))
        return 0
    if a.table:
        print(write_table(a.table, read_runs(Path(a.table, "runs.jsonl"))))
        return 0
    if not a.out:
        ap.error("-o OUT is required")
    jobs = [j.strip() for j in (a.jobs or ("" if a.job_file else "mix,cavity")).split(",") if j.strip()]
    for j in jobs:
        if j not in JOBS:
            ap.error(f"unknown job {j!r} (built in: {', '.join(JOBS)})")
    if a.job_file:
        if not Path(a.job_file).is_file():
            ap.error(f"no job file {a.job_file}")
        jobs.append(a.job_name)
    if not jobs:
        ap.error("no jobs")
    seeds = parse_seeds(a.seeds)
    variants = [parse_variant(v) for v in (a.variant or ["base"])]
    if len({v["name"] for v in variants}) < len(variants):
        ap.error("two variants share a name")
    extra = json.loads(a.settings) if a.settings else {}
    if not isinstance(extra, dict):
        ap.error("--settings must be a JSON object")
    out = Path(a.out).resolve()
    (out / "logs").mkdir(parents=True, exist_ok=True)
    runs_path = out / "runs.jsonl"
    old = read_runs(runs_path) if a.resume else []
    other = [m for m in modes_of(old) if m != a.mode]
    if other:                                             # one output folder, one mode: its table pairs the runs
        ap.error(f"--resume: {runs_path} holds runs of mode {', '.join(other)}, not {a.mode} - another -o, or "
                 f"--mode {other[0]}")
    done = {(r["job"], r["seed"], r["variant"]) for r in old if not r.get("error")}
    if not a.resume and runs_path.exists():
        runs_path.write_text("")
    Path(out, "bench.json").write_text(json.dumps(dict(argv=sys.argv[1:] if argv is None else list(argv), jobs=jobs,
                                                        seeds=seeds, variants=variants, settings=extra, evals=a.evals,
                                                        mode=a.mode,
                                                        workers=a.workers, repo=str(Path(a.repo).resolve()),
                                                        job_file=a.job_file, max_copies=a.max_copies), indent=1))
    # job -> seed -> variant: the variants of one seed run back to back, so a drift of the machine's load hits the
    # pairs alike
    plan = [(j, sd, v) for j in jobs for sd in seeds for v in variants]
    print(f"bench: {len(plan)} runs ({len(jobs)} jobs x {len(seeds)} seeds x {len(variants)} variants), mode {a.mode}, "
          f"evals {a.evals}, workers {a.workers}, repo {Path(a.repo).resolve()}", flush=True)
    t_all = time.time()
    for n, (job, seed, v) in enumerate(plan, 1):
        if (job, seed, v["name"]) in done:
            continue
        log = out / "logs" / f"{job}_{v['name']}_s{seed}.log"
        spec = dict(job=job, seed=seed, variant=v, mode=a.mode, settings=extra, evals=a.evals, workers=a.workers,
                    repo=str(Path(a.repo).resolve()),
                    job_file=a.job_file and str(Path(a.job_file).resolve()), file_job_name=a.job_name,
                    max_copies=a.max_copies, audit=a.audit, log=str(log))
        t0 = time.time()
        try:
            cp = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--_child", json.dumps(spec)],
                                capture_output=True, text=True, timeout=a.timeout, cwd=str(out))
            got = [ln for ln in cp.stdout.splitlines() if ln.startswith("BENCH_RESULT ")]
            rec = json.loads(got[-1][len("BENCH_RESULT "):]) if got else \
                dict(job=job, seed=seed, variant=v["name"], mode=a.mode, error=f"no result (exit {cp.returncode})",
                     stderr=cp.stderr[-2000:])
        except subprocess.TimeoutExpired:
            rec = dict(job=job, seed=seed, variant=v["name"], mode=a.mode, error=f"timeout after {a.timeout:.0f} s")
        rec["subprocess_s"] = round(time.time() - t0, 1)
        with open(runs_path, "a") as f:
            f.write(json.dumps(rec) + "\n")
        msg = rec.get("error") or (f"{rec.get('placed')}/{rec.get('requested')} placed, J {rec.get('J')}, height "
                                   f"{rec.get('height')} mm, 1 mm {rec.get('max1_in')} %, nested "
                                   f"{rec.get('nested')}, {rec.get('runtime')} s")
        print(f"  [{n}/{len(plan)}] {job} seed {seed} {v['name']}: {msg}", flush=True)
    print(f"bench: done in {time.time() - t_all:.0f} s - {runs_path}\n", flush=True)
    print(write_table(out, read_runs(runs_path)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
