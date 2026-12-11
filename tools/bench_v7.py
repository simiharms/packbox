#!/usr/bin/env python3
"""
bench_v7 - the benchmark gate of knapsack 7 (dev only, not part of the app): the same builds packed by knapsack 6.3 and by
the knapsack 7 engine in each variant of the settings knapsack 7 pins (search, quality, turn step), every part upright in
the same tilt on both sides. It decides the pinned values of knapsack_v7.V7_PINNED.

    git worktree add --detach ../ref63 03bb25e                           # the 6.3 reference, once
    python tools/bench_v7.py --ref ../ref63 -o bench_out                  # every build, seeds 0-2, every variant
    python tools/bench_v7.py --ref ../ref63 -o bench_out --builds v7_bars12 --seeds 0 --variants fast-q0.5-normal
    python tools/bench_v7.py --list                                       # the builds and the variants

Sides:
  ref63   knapsack 6.3 (a checkout of 03bb25e, --ref): every part orientation 'upright' with the same R as knapsack 7,
          the 6.3 defaults otherwise (no learning data written or read)
  v7      this checkout: knapsack_v7.pin_settings, then the variant's search / quality / orient_level
Builds: the testbench's holistic builds (testbench.HOLISTIC: synthetic test parts as imported, their grouping; the
build's own box, material, profile, floor mode and limits) plus three made for knapsack 7: 40 small parts with random
tilts, 12 long bars (O-LONGY), a roomy mixed build with two open hosts. Synthetic meshes only (knapsack_testparts,
trimesh, the trap fixtures of test/traps). Settings the knapsack 7 pins are left at the 6.3 defaults on the reference
side and set by the variant on the v7 side; a testbench build that then packs the same job as an earlier one
(two builds that differ only in a pinned setting) is left out, so no job counts twice in the means.
Metrics per build and seed: copies placed, used height, packing density, P-JUMPS violations (count, worst value / limit),
cross-section score (J's fused-area term, objective terms_raw 'jumps'), run time.
Decision rule (spec 2.10):
  0. no decision while a 6.3 reference job of the chosen builds and seeds is missing or failed (a later run with the
     same OUT retries failed jobs);
  1. a variant may not place fewer copies than the 6.3 reference on any build, each seed compared with its own 6.3
     result;
  2. among those, the lowest mean used height (relative to the reference, averaged over the builds); within 2 % of
     it the fewest P-JUMPS violations; within that the shortest run time;
  3. if the chosen variant is worse than the reference by more than 3 % in mean height or mean density: STOP and report
     to the owner before merging (the lost relaxed / leftover steps are the first suspect).
Every job packs in its own process, one after the other (python tools/bench_v7.py --worker JOB.json); results are
appended to OUT/results.jsonl and reused by a later run with the same OUT, failed jobs excepted (--fresh starts over).
The table is printed and written to OUT/table.md (for NOTES.md).
"""
from __future__ import annotations

import argparse, json, math, os, subprocess, sys, time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
REF_COMMIT = "03bb25e"
SEARCH, QUALITY, LEVEL = ("fast", "exact"), (0.0, 0.5), ("fast", "normal")
VARIANTS = {f"{s}-q{q:g}-{lv}": dict(search=s, quality=q, orient_level=lv) for s in SEARCH for q in QUALITY for lv in LEVEL}
PINNED_NOW = "fast-q0.5-fast"                      # knapsack_v7.V7_PINNED and V7_DEFAULTS (the release comparison)
DEFAULT_BOX = (380.0, 284.0, 380.0)                # the testbench's box of holistic jobs
# settings a build may not set for either side: knapsack 7 pins them (the reference keeps the 6.3 defaults)
PINNED_KEYS = ("learn_log", "use_learned", "learned_weights", "loosen", "relax_orientation", "priority", "emphasis",
               "quality", "search", "optimize")


# ============================================================================ builds
def _rot(rng):
    """a random rotation (uniform), rows = part -> build"""
    q = rng.normal(size=4)
    q /= math.sqrt(float((q * q).sum()))
    w, x, y, z = q
    return [[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]]


def _rx(deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return [[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]]


def _item(path, qty, R=None, grouping=None):
    import knapsack_v7 as v7
    return dict(file=str(path), qty=int(qty), rules=v7.coerce_rules(dict(R=R, grouping=grouping)))


def _mesh(folder, name, mesh):
    p = Path(folder) / f"{name}.stl"
    if not p.exists():
        mesh.export(str(p))
    return p


def build_v7_small40(parts):
    """40 small parts (8 shapes x 5 copies, about 0.2-6 cm3: some go into the small-parts cage), each shape in its
    own random tilt"""
    import numpy as np
    import trimesh
    rng = np.random.default_rng(40)
    items = []
    for k in range(8):
        a, b, c = (float(x) for x in rng.uniform(6.0, 30.0, 3))
        m = trimesh.creation.box((a, b, c)) if k % 2 == 0 else trimesh.creation.cylinder(radius=a / 2.0, height=c, sections=32)
        items.append(_item(_mesh(parts, f"v7_small_{k}", m), 5, _rot(rng)))
    return items, dict(box=(240.0, 200.0, 150.0))


def build_v7_bars12(parts):
    """12 long bars 180 x 12 x 10 (O-LONGY: the long axis along Y is HP's tie-break): 6 lying, 6 on an edge tilted 15"""
    import trimesh
    p = _mesh(parts, "v7_bar_180", trimesh.creation.box((180.0, 12.0, 10.0)))
    return [_item(p, 6), _item(p, 6, _rx(15.0))], {}


def build_v7_roomy_hosts(parts):
    """a roomy mixed build: two open boxes 120 x 120 x 70 as hosts, 4 cups, 6 small blocks, 3 tilted brackets"""
    import trimesh
    traps = REPO / "test" / "traps"
    blk = _mesh(parts, "v7_block_15", trimesh.creation.box((15.0, 15.0, 10.0)))
    brk = _mesh(parts, "v7_plate_70", trimesh.creation.box((70.0, 40.0, 6.0)))
    return [_item(traps / "open_box_120x120x70.stl", 2), _item(traps / "cup_46x46x30.stl", 4), _item(blk, 6),
            _item(brk, 3, _rx(30.0))], {}


V7_BUILDS = {"v7_small40": build_v7_small40, "v7_bars12": build_v7_bars12, "v7_roomy_hosts": build_v7_roomy_hosts}


def holistic_builds():
    """the testbench's holistic builds: name -> (parts [(kind, qty, rules)], settings, note)"""
    import testbench
    return testbench.HOLISTIC


def all_build_names():
    return list(holistic_builds()) + list(V7_BUILDS)


def _settings(st):
    """a build's settings for both sides: without the keys knapsack 7 pins, with the box (default DEFAULT_BOX)"""
    st = {k: v for k, v in dict(st).items() if k not in PINNED_KEYS}
    st["box"] = [float(x) for x in st.get("box", DEFAULT_BOX)]
    return st


def make_build(name, parts):
    """(items [{file, qty, rules}], settings) of a build; the meshes are written into parts once"""
    parts.mkdir(parents=True, exist_ok=True)
    if name in V7_BUILDS:
        items, st = V7_BUILDS[name](parts)
    else:
        import knapsack_testparts as tp
        spec, st, _ = holistic_builds()[name]
        items = []
        for kind, qty, rules in spec:
            f = parts / f"h_{kind}.stl"
            if not f.exists():
                tp.make(kind, parts, ("stl",), name=f"h_{kind}")
            items.append(_item(f, qty, None, (rules or {}).get("grouping")))
    return items, _settings(st)


def build_key(name):
    """what a build packs on both sides (parts, quantities, grouping, settings without the pinned keys): two builds
    with one key are the same job"""
    if name in V7_BUILDS:
        return ("v7", name)
    spec, st, _ = holistic_builds()[name]
    return (json.dumps([[kind, int(qty), (rules or {}).get("grouping")] for kind, qty, rules in spec]),
            json.dumps(_settings(st), sort_keys=True, default=str))


def distinct_builds(builds):
    """(the builds without the ones that pack the same job as an earlier one, [(left out, same as)]): once the pinned
    keys are removed, two builds that differ only in such a key are one job, and packing it again would count that job
    twice in the means"""
    seen, out, same = {}, [], []
    for b in builds:
        k = build_key(b)
        if k in seen:
            same.append((b, seen[k]))
        else:
            seen[k] = b
            out.append(b)
    return out, same


# ============================================================================ one job (worker process)
def worker(job_path):
    """pack one build on one side and write its metrics (the job file says which checkout, build, seed, variant)"""
    job = json.loads(Path(job_path).read_text())
    sys.path.insert(0, job["repo"])
    import knapsack_core as pc
    assert Path(pc.__file__).resolve().parent == Path(job["repo"]).resolve(), pc.__file__
    base = dict(job["settings"], learn_log=False, use_learned="off", seed=job["seed"], workers=job["workers"],
                run_time=job["run_time"])
    if job.get("evals"):
        base["optimizer_evals"] = int(job["evals"])
    s = pc.Settings.from_dict(base)
    if job["side"] == "v7":
        import knapsack_v7 as v7
        v7.pin_settings(s)
        for k, v in (job.get("variant") or {}).items():
            setattr(s, k, v)
    s.learn_log, s.use_learned, s.learned_weights = False, "off", None
    templates = []
    for it in job["items"]:
        templates += pc.load_file(Path(it["file"]), it["qty"], "solid", dict(it["rules"]))
    t0 = time.time()
    summ, placed, unplaced = pc.pack(templates, s, str(Path(job["out"]) / "k"), "tessellated", False,
                                     log=lambda m: None, formats=())
    wall = time.time() - t0
    viol = [v for v in ((summ.get("jumps") or {}).get("violations") or []) if v.get("kind") != "taper"]
    res = dict(placed=int(summ["placed"]), requested=int(summ["requested"]),
               height_mm=round(float(summ.get("used_height_mm") or 0.0), 2),
               density=round(float((summ.get("density") or {}).get("used") or 0.0), 5),
               jumps_n=len(viol),
               jumps_worst=round(max((float(v["value"]) / float(v["limit"]) for v in viol if v.get("limit")), default=0.0), 3),
               xsec=round(float(((summ.get("objective") or {}).get("terms_raw") or {}).get("jumps", 0.0)), 4),
               runtime_s=round(wall, 1), version=pc.__version__)
    Path(job["result"]).write_text(json.dumps(res))


# ============================================================================ the gate
def _key(r):
    return (r["side"], r["build"], int(r["seed"]), r.get("variant") or "")


def run_jobs(a, builds, seeds, variants):
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    resf = out / "results.jsonl"
    if a.fresh and resf.exists():
        resf.unlink()
    done = {}
    if resf.exists():
        for line in resf.read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                done[_key(r)] = r
    parts = out / "parts"
    sides = [("ref63", str(Path(a.ref).resolve()), None)] + [("v7", str(REPO), v) for v in variants]
    jobs = [(b, sd, side, repo, v) for b in builds for sd in seeds for side, repo, v in sides]
    print(f"bench_v7: {len(jobs)} jobs ({len(builds)} builds x {len(seeds)} seeds x {len(sides)} sides)", flush=True)
    for n, (b, sd, side, repo, v) in enumerate(jobs, 1):
        key = (side, b, sd, v or "")
        if key in done and "error" not in done[key]:     # a failed job is tried again
            continue
        items, st = make_build(b, parts)
        jd = out / "jobs" / f"{b}_s{sd}_{side}{'_' + v if v else ''}"
        jd.mkdir(parents=True, exist_ok=True)
        job = dict(repo=repo, side=side, build=b, seed=sd, variant=VARIANTS.get(v) if v else None, items=items,
                   settings=st, workers=a.workers, run_time=a.run_time, evals=a.evals, out=str(jd),
                   result=str(jd / "result.json"))
        (jd / "job.json").write_text(json.dumps(job, indent=1))
        env = {k: x for k, x in os.environ.items() if k not in ("PYTHONPATH",)} if side == "ref63" else dict(os.environ)
        t0 = time.time()
        try:
            cp = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--worker", str(jd / "job.json")],
                                env=env, capture_output=True, text=True, timeout=a.timeout)
            ok = cp.returncode == 0 and (jd / "result.json").exists()
            err = None if ok else (cp.stderr or cp.stdout or "")[-1200:]
        except subprocess.TimeoutExpired:
            ok, err = False, f"timeout after {a.timeout} s"
        r = dict(side=side, build=b, seed=sd, variant=v or "")
        r.update(json.loads((jd / "result.json").read_text()) if ok else dict(error=err))
        with open(resf, "a") as f:
            f.write(json.dumps(r) + "\n")
        done[key] = r
        print(f"  [{n}/{len(jobs)}] {b} seed {sd} {side} {v or ''}: "
              + (f"{r['placed']}/{r['requested']} placed, height {r['height_mm']} mm, density {100 * r['density']:.1f} %, "
                 f"jumps {r['jumps_n']}, {r['runtime_s']} s" if ok else f"ERROR {err.strip().splitlines()[-1] if err else ''}")
              + f" ({time.time() - t0:.0f} s)", flush=True)
    return [done[k] for k in done if k[1] in builds and k[2] in seeds and (k[0] == "ref63" or k[3] in variants)]


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def decide(results, builds, seeds, variants):
    """the table rows (reference first, then the variants) and the decision (spec 2.10). Rule 1 compares every build
    and seed with its own 6.3 result; there is no decision while a 6.3 job of the builds and seeds has no result (it
    failed or did not run), because a variant could then place fewer copies where the reference is unknown"""
    ok = [r for r in results if "error" not in r and r["build"] in builds and r["seed"] in seeds]
    ref = {(r["build"], r["seed"]): r for r in ok if r["side"] == "ref63"}
    ref_gaps = [(b, sd) for b in builds for sd in seeds if (b, sd) not in ref]
    rows = []
    for name in ["ref63"] + list(variants):
        rs = [r for r in ok if (r["side"] == "ref63" if name == "ref63" else (r["side"] == "v7" and r["variant"] == name))]
        per = {}
        for b in builds:
            pairs = [(r, ref[(b, r["seed"])]) for r in rs if r["build"] == b and (b, r["seed"]) in ref]
            per[b] = dict(fewer=sorted(r["seed"] for r, q in pairs if r["placed"] < q["placed"]),
                          h_ratio=_mean([r["height_mm"] / q["height_mm"] for r, q in pairs if q["height_mm"] > 0]),
                          d_ratio=_mean([r["density"] / q["density"] for r, q in pairs if q["density"] > 0]))
        missing = sum(1 for b in builds for sd in seeds if not any(r["build"] == b and r["seed"] == sd for r in rs))
        fewer = [f"{b} (seed {', '.join(map(str, per[b]['fewer']))})" for b in builds if per[b]["fewer"]]
        errors = sum(1 for r in results if "error" in r and r["build"] in builds and r["seed"] in seeds
                     and (r["side"] == "ref63" if name == "ref63" else r["variant"] == name))
        rows.append(dict(name=name, jobs=len(rs), missing=missing, placed=sum(r["placed"] for r in rs),
                         requested=sum(r["requested"] for r in rs), fewer=fewer,
                         height=_mean([r["height_mm"] for r in rs]), density=_mean([r["density"] for r in rs]),
                         h_ratio=_mean([per[b]["h_ratio"] for b in builds]), d_ratio=_mean([per[b]["d_ratio"] for b in builds]),
                         jumps_n=sum(r["jumps_n"] for r in rs), jumps_worst=max((r["jumps_worst"] for r in rs), default=0.0),
                         xsec=_mean([r["xsec"] for r in rs]), runtime_s=sum(r["runtime_s"] for r in rs), errors=errors))
    if ref_gaps:
        return rows, None, [f"no decision: the 6.3 reference has no result for {len(ref_gaps)} job(s) ("
                            + ", ".join(f"{b} seed {sd}" for b, sd in ref_gaps) + "); rule 1 compares every build and "
                            "seed with its own 6.3 result. Run again with the same --out: failed jobs are retried"]
    cand = [r for r in rows[1:] if not r["fewer"] and not r["missing"] and not r["errors"] and r["h_ratio"] is not None]
    lines = []
    if not cand:
        return rows, None, ["no variant qualifies (rule 1: fewer copies than 6.3 on some build and seed, or jobs "
                            "missing or failed)"]
    best_h = min(r["h_ratio"] for r in cand)
    near = [r for r in cand if r["h_ratio"] <= best_h * 1.02]
    fewest = min(r["jumps_n"] for r in near)
    pick = min((r for r in near if r["jumps_n"] == fewest), key=lambda r: r["runtime_s"])
    lines.append(f"rule 1: {len(cand)} of {len(rows) - 1} variants place no fewer copies than 6.3 on any build and "
                 f"seed")
    lines.append(f"rule 2: lowest mean height ratio {best_h:.4f}; within 2 %: {', '.join(r['name'] for r in near)}; "
                 f"fewest P-JUMPS violations {fewest}; shortest run time -> {pick['name']}")
    stop = pick["h_ratio"] > 1.03 or (pick["d_ratio"] is not None and pick["d_ratio"] < 0.97)
    lines.append("rule 3: " + (f"STOP - {pick['name']} is worse than 6.3 by more than 3 % (height ratio "
                               f"{pick['h_ratio']:.3f}, density ratio {pick['d_ratio']:.3f}): report to the owner before "
                               f"merging; the lost relaxed / leftover steps are the first suspect" if stop else
                               f"pass - height ratio {pick['h_ratio']:.3f}, density ratio {pick['d_ratio']:.3f} vs 6.3"))
    if pick["name"] in VARIANTS:
        v = VARIANTS[pick["name"]]
        lines.append(f"V7_PINNED: search={v['search']!r}, quality={v['quality']:g}; V7_DEFAULTS: orient_level "
                     f"{v['orient_level']!r}" + ("" if pick["name"] == PINNED_NOW else f" (now {PINNED_NOW})"))
    return rows, pick["name"], lines


def table(rows, builds, seeds):
    f = lambda x, fmt: "-" if x is None else format(x, fmt)
    head = ("| side / variant | jobs | placed / requested | builds with fewer copies than 6.3 | mean height mm | height vs 6.3 "
            "| mean density % | density vs 6.3 | P-JUMPS violations | worst / limit | cross-section (J jumps) | run time s |")
    out = [f"knapsack 7 benchmark gate: {len(builds)} builds ({', '.join(builds)}), seeds {', '.join(map(str, seeds))}", "",
           head, "|" + "---|" * 12]
    for r in rows:
        out.append(f"| {r['name']} | {r['jobs']}{' (' + str(r['missing']) + ' missing)' if r['missing'] else ''}"
                   f"{' (' + str(r['errors']) + ' errors)' if r['errors'] else ''} | {r['placed']} / {r['requested']} | "
                   f"{', '.join(r['fewer']) or '-'} | {f(r['height'], '.1f')} | {f(r['h_ratio'], '.3f')} | "
                   f"{f(None if r['density'] is None else 100 * r['density'], '.2f')} | {f(r['d_ratio'], '.3f')} | "
                   f"{r['jumps_n']} | {f(r['jumps_worst'], '.2f')} | {f(r['xsec'], '.3f')} | {r['runtime_s']:.0f} |")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="knapsack 7 benchmark gate (spec 2.10): 6.3 reference vs the v7 variants")
    ap.add_argument("--worker", metavar="JOB", help=argparse.SUPPRESS)
    ap.add_argument("--ref", help=f"a checkout of knapsack 6.3 ({REF_COMMIT}), e.g. a git worktree --detach")
    ap.add_argument("-o", "--out", default="bench_v7_out", help="output folder (results.jsonl, table.md, jobs/)")
    ap.add_argument("--builds", default="all", help="comma-separated build names (default all; --list)")
    ap.add_argument("--seeds", default="0,1,2", help="comma-separated seeds (default 0,1,2)")
    ap.add_argument("--variants", default="all", help="comma-separated variant names (default all; --list)")
    ap.add_argument("--run-time", choices=("quick", "normal"), default="normal", help="automatic budgets (default normal)")
    ap.add_argument("--evals", type=int, default=0, help="optimizer evaluations instead of the time budget (0 = time)")
    ap.add_argument("--workers", type=int, default=2, help="engine worker processes per job (default 2)")
    ap.add_argument("--timeout", type=float, default=3600.0, help="seconds per job (default 3600)")
    ap.add_argument("--fresh", action="store_true", help="forget the results of an earlier run in --out")
    ap.add_argument("--list", action="store_true", help="list the builds and the variants")
    a = ap.parse_args(argv)
    if a.worker:                                       # the checkout of the job only: no other knapsack on the path
        worker(a.worker)
        return 0
    sys.path.insert(0, str(REPO))
    if a.list:
        print("builds:", ", ".join(all_build_names()))
        print("variants:", ", ".join(VARIANTS), f"(pinned now: {PINNED_NOW})")
        return 0
    if not a.ref or not (Path(a.ref) / "knapsack_core.py").is_file():
        ap.error(f"--ref: a checkout of knapsack 6.3 is needed (git worktree add --detach <dir> {REF_COMMIT})")
    builds = all_build_names() if a.builds == "all" else [b.strip() for b in a.builds.split(",") if b.strip()]
    unknown = [b for b in builds if b not in all_build_names()]
    variants = list(VARIANTS) if a.variants == "all" else [v.strip() for v in a.variants.split(",") if v.strip()]
    unknown += [v for v in variants if v not in VARIANTS]
    if unknown:
        ap.error(f"unknown build / variant: {', '.join(unknown)} (--list)")
    builds, same = distinct_builds(builds)
    for b, other in same:
        print(f"bench_v7: {b} packs the same job as {other} once the pinned keys are removed - left out", flush=True)
    seeds = [int(x) for x in a.seeds.split(",") if x.strip()]
    results = run_jobs(a, builds, seeds, variants)
    rows, pick, lines = decide(results, builds, seeds, variants)
    text = table(rows, builds, seeds) + [""] + lines
    print("\n".join(text))
    (Path(a.out) / "table.md").write_text("\n".join(text) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
