#!/usr/bin/env python3
"""
knapsack - command line.  (Browser interface: python knapsack_app.py)

    python knapsack.py --box 380 284 380 --gap 5 --quality 0.6 --priority accuracy bracket.step:4 cover.stl:2 -o build
    python knapsack.py --job job.json -o build

See README.md (usage) and RULES.md (HP Multi Jet Fusion orientation rules used by --quality).
Exit code: 0 every part fits, 2 some parts did not fit, 3 a PDF report (--report-pdf, --report-parts) was asked for
but not written.
"""
from __future__ import annotations
import argparse, json, sys, time
from pathlib import Path
import knapsack_core as pc


def main(argv=None):
    d = pc.Settings()                                         # the defaults named in the help texts
    ap = argparse.ArgumentParser(description="Pack STEP/STL/3MF parts into a build box (HP MJF rules).",
                                 epilog="exit code: 0 every part fits, 2 some parts did not fit, 3 a PDF report "
                                        "(--report-pdf, --report-parts) was asked for but not written")
    ap.add_argument("inputs", nargs="*", help="files or folders, optional quantity suffix  part.step:4")
    ap.add_argument("--job", help="job file (JSON): any build setting (box, gap, wall_xy, wall_z, wall_top, quality, priority, "
                                  "emphasis, grouping, material, print_profile, floor_mode, ...), items[...] "
                                  "with file, qty, name and the part rules")
    ap.add_argument("--box", nargs=3, type=float, metavar=("X", "Y", "Z"), help="box size in mm (Z = build height)")
    ap.add_argument("--gap", type=float, help=f"min distance between parts, mm (default {d.gap:g}, at least {pc.GAP_MIN:g})")
    ap.add_argument("--wall", type=float, help="shortcut: same distance to all walls")
    ap.add_argument("--wall-xy", type=float, help=f"min distance to the side walls, mm (default {d.wall_xy:g}, HP56 p39)")
    ap.add_argument("--wall-z", type=float, help=f"min distance to the floor, mm (default {d.wall_z:g}; v2: also the top if "
                                                 "--wall-top is not given)")
    ap.add_argument("--wall-top", type=float, help=f"min distance below the maximum build height, mm (default {d.wall_top:g}, knapsack default)")
    ap.add_argument("--material", choices=sorted(pc.MATERIALS), type=str.upper, help="material (default PA12; TPU is not covered by HP56)")
    ap.add_argument("--profile", choices=sorted(pc.PRINT_PROFILES), type=str.lower,
                    help="print profile: stair-stepping limits and advice (default balanced)")
    ap.add_argument("--quality", type=float, help="0 = max quantity (pure packing) ... 1 = max quality (HP rules), default 0.5")
    ap.add_argument("--priority", choices=list(pc.EMPHASIS_PRESETS) + ["custom"], help="goal preset for the HP rules (default balanced)")
    ap.add_argument("--emphasis", nargs=3, type=float, metavar=("LOOK", "ACCURACY", "MECHANICAL"),
                    help="custom goal emphasis 0..100 each (sets --priority custom), e.g. --emphasis 70 30 0")
    ap.add_argument("--cross-section", choices=("on", "off"), help="cross-section optimizer, HP p10 (default on)")
    ap.add_argument("--cs-extra-height", type=float, help="mm the cross-section optimizer may add to the build height (default 0)")
    ap.add_argument("--group-stagger", type=float, help="mm the bottoms of a grouped family's level may differ - its "
                    "copies side by side, their starts a ramp (default 10; 0 = one plane)")
    ap.add_argument("--cs-time", type=float, help="time budget of the cross-section optimizer in s (default automatic)")
    ap.add_argument("--grouping", choices=("scattered", "grouped", "mixed"),
                    help="build default for parts without their own grouping rule: scattered (fill gaps) or grouped")
    ap.add_argument("--jump-limits", type=float, nargs=3, metavar=("1MM", "5MM", "PEAK"),
                    help="fused-area limits (knapsack defaults, HP gives no number): relative change within 1 mm and "
                         "5 mm, peak ratio (default 0.40 0.25 1.5)")
    ap.add_argument("--big-part", type=float, help="parts longer than this (mm) count as big (default 200)")
    ap.add_argument("--thin-wall", type=float, help="walls thinner than this (mm) count as thin (default 2)")
    ap.add_argument("--orient", choices=("fast", "normal", "thorough"), help="orientation search depth")
    ap.add_argument("--attempts", type=int, help="chains of the global optimizer (with --optimizer off: part orders to try)")
    ap.add_argument("--optimizer", choices=("on", "off"), help="global optimizer: parallel tempering over order and orientations (default on)")
    ap.add_argument("--optimizer-time", type=float, help="time budget of the global optimizer in s (default 0 = automatic)")
    ap.add_argument("--run-time", choices=["normal", "quick"], help="automatic time budgets: normal (default, up to ~5 min; less for a small job in a roomy box) or quick")
    ap.add_argument("--loosen", choices=("auto", "more", "off"), help="orientations loosened for the build where the whole build "
                    "gains more than the price the objective charges (default auto; off: every copy keeps its lock)")
    ap.add_argument("--optimizer-evals", type=int, help="stop the global optimizer after this many evaluations instead of the "
                                                         "time budget: the same seed gives the same layout on any machine and "
                                                         "load (default 0 = off; the time budget is then only a safety cap)")
    ap.add_argument("--seed", type=int, help="random seed of the optimizers (default 0)")
    ap.add_argument("--pitch", type=float, help="voxel size in mm (default box/150)")
    ap.add_argument("--search", choices=("fast", "exact"), help="fast: coarse pre-selection of orientations (default); exact: full search")
    ap.add_argument("--workers", type=int, help="parallel processes of the optimizer chains (default: all CPU cores)")
    ap.add_argument("--dense-wall", type=float, help="a part counts as dense when at least half of its material is inside walls thicker "
                                                     f"than this, mm (default {d.dense_wall:g})")
    ap.add_argument("--dense-gap", type=float, help=f"gap for dense parts in mm, 0 = off (default {d.dense_gap:g})")
    ap.add_argument("--cage", choices=("on", "off"), help="collect small parts in a printed cage (default on)")
    ap.add_argument("--cage-volume", type=float, help="parts below this volume in cm3 go into the cage (default 1)")
    ap.add_argument("--cage-bar", type=float, help="cage bar thickness in mm (default 1.5)")
    ap.add_argument("--cage-gap", type=float, help=f"gap between parts inside the cage in mm (default {d.cage_gap:g}, at least {pc.GAP_MIN:g})")
    ap.add_argument("--floor", choices=("auto", "always", "off", "on"),
                    help="floor first: auto = only when the build volume is scarce, always (= on), off (default auto)")
    ap.add_argument("--floor-weight", type=float, help="cost of growing the build when the volume is scarce, x gravity (default 6)")
    ap.add_argument("--compact", choices=("on", "off"), help="Monte Carlo compaction after packing (default on)")
    ap.add_argument("--compact-time", type=float, help="time budget of the compaction in s (default automatic)")
    ap.add_argument("--nest", choices=("on", "off"), help="smaller parts in the open cavities of larger ones, only where "
                    "they can be taken out after unpacking (P-NEST, default on); off = every cavity closed")
    ap.add_argument("--spread-density", type=float, nargs=2, metavar=("LO", "HI"), help="a roomy build spreads its parts over "
                    "the height towards this packing density in %% (default 5 8; 0 0 = off: the parts stay low)")
    ap.add_argument("--nest-min-cavity", type=float, metavar="MM", help="a cavity behind an opening narrower than this "
                    f"counts as closed (default {d.nest_min_cavity_mm:g} mm, 0 = any opening)")
    ap.add_argument("--formats", default="step,3mf,png", help="output files besides GLB/CSV/JSON, e.g. 3mf or step,3mf (default step,3mf,png)")
    ap.add_argument("--step-mode", choices=("solid", "file"), default="solid")
    ap.add_argument("--mesh-in-step", choices=("tessellated", "brep", "none"), default="tessellated")
    ap.add_argument("-o", "--out", default="packed")
    ap.add_argument("--report-pdf", metavar="PATH", help="also write the PDF report of the build (knapsack_report)")
    ap.add_argument("--report-parts", metavar="PATH", help="also write the part reports (one section per part type: "
                    "positions, settings, faces, warnings, measurement sheet) and the measurement sheet "
                    "<stem>_measure.csv next to it")
    ap.add_argument("--no-preview", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args(argv)

    cfg, items = {}, []
    if a.job:
        job = json.loads(Path(a.job).read_text()); base = Path(a.job).parent
        cfg.update({k: v for k, v in job.items() if k != "items"})
        if "wall" in job:
            cfg.setdefault("wall_xy", job["wall"]); cfg.setdefault("wall_z", job["wall"])
        items += [(base / it["file"], int(it.get("qty", 1)), it.get("rules", {}), it.get("name")) for it in job.get("items", [])]
    cli = dict(box=a.box, gap=a.gap, quality=a.quality, priority=a.priority, grouping=a.grouping,
               orient_level=a.orient, attempts=a.attempts, pitch=a.pitch, search=a.search, workers=a.workers,
               dense_wall=a.dense_wall, dense_gap=a.dense_gap,
               cage_volume=a.cage_volume, cage_bar=a.cage_bar, cage_gap=a.cage_gap,
               floor_weight=a.floor_weight, compact_time=a.compact_time, wall_top=a.wall_top, material=a.material,
               print_profile=a.profile, big_part_mm=a.big_part,
               thin_wall_mm=a.thin_wall, optimizer_time=a.optimizer_time, optimizer_evals=a.optimizer_evals, seed=a.seed,
               run_time=a.run_time, loosen=a.loosen, group_stagger=a.group_stagger,
               wall_xy=a.wall_xy if a.wall_xy is not None else a.wall, wall_z=a.wall_z if a.wall_z is not None else a.wall)
    cfg.update({k: v for k, v in cli.items() if v is not None})
    if a.emphasis:
        cfg["priority"] = "custom"; cfg["emphasis"] = dict(zip(pc.GOALS, a.emphasis))
    if a.cross_section:
        cfg["cross_section"] = a.cross_section == "on"
    if a.cage:
        cfg["cage_small"] = a.cage == "on"
    if a.floor:
        cfg["floor_mode"] = "always" if a.floor == "on" else a.floor
    if a.nest_min_cavity is not None:
        cfg["nest_min_cavity_mm"] = a.nest_min_cavity
    if a.spread_density is not None:
        cfg["spread_density"] = [] if max(a.spread_density) <= 0 else list(a.spread_density)
    for flag, key in ((a.compact, "compact"), (a.optimizer, "optimize"), (a.nest, "nest_cavities")):
        if flag:
            cfg[key] = flag == "on"
    if a.jump_limits:
        cfg["jump_1mm"], cfg["jump_5mm"], cfg["peak_x"] = a.jump_limits
    if a.cs_extra_height is not None:
        cfg["cs_extra_height"] = a.cs_extra_height
    if a.cs_time is not None:
        cfg["cs_time"] = a.cs_time
    for spec in a.inputs:
        p, q = spec, 1
        if ":" in spec and spec.rsplit(":", 1)[1].isdigit():
            p, q = spec.rsplit(":", 1)[0], int(spec.rsplit(":", 1)[1])
        p = Path(p)
        if p.is_dir():
            items += [(f, q, {}, None) for f in sorted(p.iterdir()) if f.suffix.lower() in pc.SUPPORTED]
        else:
            items.append((p, q, {}, None))
    if "box" not in cfg:
        sys.exit("error: give the box size with --box X Y Z (or in the job file)")
    settings = pc.Settings.from_dict(cfg)
    log = (lambda m: print(m) if m.startswith("knapsack") else None) if a.quiet else print
    print("knapsack: loading parts")
    templates = []
    for p, q, rules, nm in items:
        if q > 0:
            templates += pc.load_file(p, q, a.step_mode, rules, nm)
    if not templates:
        sys.exit("error: no input parts")
    summary, placed, unplaced = pc.pack(templates, settings, a.out, a.mesh_in_step, not a.no_preview, log=log,
                                        formats=tuple(f.strip().lower() for f in a.formats.split(",") if f.strip()))
    print("knapsack: process advice (HP guide):")
    for line in summary["advice"]:
        print("   -", line)
    if unplaced:
        n = sum(r["placed"] for r in summary.get("per_part", []))
        print(f"knapsack: not everything fits: {n} of {n + len(unplaced)} parts are in the box")
        for r in summary.get("per_part", []):
            if r["placed"] < r["requested"]:
                print(f"   - {r['name']}: {r['placed']} of {r['requested']}")
    print("knapsack: files ->", ", ".join(summary["files"].values()))
    audit = None
    if a.report_pdf and a.report_parts:                       # both reports: the rule audit runs once
        audit = run_audit(summary, placed, unplaced, templates, settings)
    failed = False                                            # each report is tried, whether the other one failed or not
    if a.report_pdf and write_report(a.report_pdf, summary, placed, unplaced, templates, settings, audit) is None:
        failed = True
    if a.report_parts and write_parts(a.report_parts, summary, placed, unplaced, templates, settings, audit,
                                      title=Path(a.out).name) is None:
        failed = True
    if failed:
        return 3                                              # asked for and not written: a script must not assume it exists
    return 0 if not unplaced else 2


def _used(templates, placed):
    used = list(templates)
    for p in placed:                                          # the small-parts cage is a template of the build too
        if all(p.template is not t for t in used):
            used.append(p.template)
    return used


def run_audit(summary, placed, unplaced, templates, settings):
    """knapsack_audit rows for both reports (None: each report runs it, or says why it could not)"""
    try:
        import knapsack_report
        return knapsack_report.audit_rows(summary, placed, unplaced, _used(templates, placed), settings)
    except Exception:
        return None


def write_report(path, summary, placed, unplaced, templates, settings, audit=None):
    """the PDF report (knapsack_report, imported only when asked for); a missing module is not an error of the packing"""
    try:
        import knapsack_report
    except ImportError as ex:
        print(f"knapsack: no PDF report - the module knapsack_report is not available ({ex})")
        return None
    try:
        out = knapsack_report.write_report_pdf(summary, placed, unplaced, _used(templates, placed), settings, path, audit=audit)
    except Exception as ex:
        print(f"knapsack: the PDF report failed: {type(ex).__name__}: {ex}")
        return None
    print("knapsack: report ->", out)
    return out


def write_parts(path, summary, placed, unplaced, templates, settings, audit=None, title=None):
    """the part reports and, next to them, the measurement sheet <stem>_measure.csv (knapsack_report)"""
    try:
        import knapsack_report
    except ImportError as ex:
        print(f"knapsack: no part reports - the module knapsack_report is not available ({ex})")
        return None
    used = _used(templates, placed)
    out = csvp = None
    try:
        out = knapsack_report.write_part_report_pdf(summary, placed, unplaced, used, settings, path, audit=audit, title=title)
        print("knapsack: part reports ->", out)
    except Exception as ex:
        print(f"knapsack: the part reports failed: {type(ex).__name__}: {ex}")
    try:                                                      # the sheet does not need the PDF: written either way
        csvp = knapsack_report.write_measure_csv(summary, placed, unplaced, used, settings,
                                                 knapsack_report.measure_csv_path(path), title=title)
        print("knapsack: measurement sheet ->", csvp)
    except Exception as ex:
        print(f"knapsack: the measurement sheet failed: {type(ex).__name__}: {ex}")
    return out if csvp is not None else None


if __name__ == "__main__":
    sys.exit(main())
