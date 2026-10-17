#!/usr/bin/env python3
"""
packbox - command line.  (Browser interface: python packbox_app.py)

    python packbox.py --box 380 284 380 --gap 5 --quality 0.6 --priority accuracy bracket.step:4 cover.stl:2 -o build
    python packbox.py --job job.json -o build

See README.md (usage) and RULES.md (HP Multi Jet Fusion orientation rules used by --quality).
Exit code: 0 every part fits, 2 some parts did not fit, 3 the PDF report (--report-pdf) was asked for but not written.
"""
from __future__ import annotations
import argparse, json, sys, time
from pathlib import Path
import packbox_core as pc


def main(argv=None):
    d = pc.Settings()                                         # the defaults named in the help texts
    ap = argparse.ArgumentParser(description="Pack STEP/STL/3MF parts into a build box (HP MJF rules).",
                                 epilog="exit code: 0 every part fits, 2 some parts did not fit, 3 the PDF report "
                                        "(--report-pdf) was asked for but not written")
    ap.add_argument("inputs", nargs="*", help="files or folders, optional quantity suffix  part.step:4")
    ap.add_argument("--job", help="job file (JSON): any build setting (box, gap, wall_xy, wall_z, wall_top, quality, priority, "
                                  "emphasis, grouping, material, print_profile, rule_priority, floor_mode, ...), items[...] "
                                  "with file, qty, name and the part rules")
    ap.add_argument("--box", nargs=3, type=float, metavar=("X", "Y", "Z"), help="box size in mm (Z = build height)")
    ap.add_argument("--gap", type=float, help=f"min distance between parts, mm (default {d.gap:g}, at least {pc.GAP_MIN:g})")
    ap.add_argument("--wall", type=float, help="shortcut: same distance to all walls")
    ap.add_argument("--wall-xy", type=float, help=f"min distance to the side walls, mm (default {d.wall_xy:g}, SH 6.2)")
    ap.add_argument("--wall-z", type=float, help=f"min distance to the floor, mm (default {d.wall_z:g}; v2: also the top if "
                                                 "--wall-top is not given)")
    ap.add_argument("--wall-top", type=float, help=f"min distance below the maximum build height, mm (default {d.wall_top:g}, SH 6.2)")
    ap.add_argument("--material", choices=sorted(pc.MATERIALS), type=str.upper, help="material (TPU: every gap >= 6 mm; default PA12)")
    ap.add_argument("--profile", choices=sorted(pc.PRINT_PROFILES), type=str.lower,
                    help="print profile: stair-stepping limits and advice (default balanced)")
    ap.add_argument("--rule-priority", choices=("hp", "shop"), help="which rule wins on conflicts: HP guide or Slicing Handbook (default hp)")
    ap.add_argument("--quality", type=float, help="0 = max quantity (pure packing) ... 1 = max quality (HP rules), default 0.5")
    ap.add_argument("--priority", choices=list(pc.EMPHASIS_PRESETS) + ["custom"], help="goal preset for the HP rules (default balanced)")
    ap.add_argument("--emphasis", nargs=3, type=float, metavar=("LOOK", "ACCURACY", "MECHANICAL"),
                    help="custom goal emphasis 0..100 each (sets --priority custom), e.g. --emphasis 70 30 0")
    ap.add_argument("--cross-section", choices=("on", "off"), help="cross-section optimizer, HP p10 (default on)")
    ap.add_argument("--cs-extra-height", type=float, help="mm the cross-section optimizer may add to the build height (default 0)")
    ap.add_argument("--cs-time", type=float, help="time budget of the cross-section optimizer in s (default automatic)")
    ap.add_argument("--grouping", choices=("scattered", "grouped", "mixed"),
                    help="build default for parts without their own grouping rule: scattered (fill gaps) or grouped")
    ap.add_argument("--zstagger", type=float, help="Z offset between neighbouring grouped copies in mm, 0 = off (default 5, SH 5.5)")
    ap.add_argument("--big-part", type=float, help="parts longer than this (mm) count as big (default 200)")
    ap.add_argument("--thin-wall", type=float, help="walls thinner than this (mm) count as thin (default 2)")
    ap.add_argument("--orient", choices=("fast", "normal", "thorough"), help="orientation search depth")
    ap.add_argument("--attempts", type=int, help="chains of the global optimizer (with --optimizer off: part orders to try)")
    ap.add_argument("--optimizer", choices=("on", "off"), help="global optimizer: parallel tempering over order and orientations (default on)")
    ap.add_argument("--optimizer-time", type=float, help="time budget of the global optimizer in s (default 0 = automatic)")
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
    ap.add_argument("--diag", choices=("on", "off"), help=f"diagonal finish: big planar faces {d.diag_min:g}-{d.diag_max:g} deg to "
                                                          "the base plate (look & feel, default on)")
    ap.add_argument("--diag-range", type=float, nargs=2, metavar=("MIN", "MAX"),
                    help=f"angle band of the diagonal finish in deg (default {d.diag_min:g} {d.diag_max:g})")
    ap.add_argument("--formats", default="step,3mf,png", help="output files besides GLB/CSV/JSON, e.g. 3mf or step,3mf (default step,3mf,png)")
    ap.add_argument("--step-mode", choices=("solid", "file"), default="solid")
    ap.add_argument("--mesh-in-step", choices=("tessellated", "brep", "none"), default="tessellated")
    ap.add_argument("-o", "--out", default="packed")
    ap.add_argument("--report-pdf", metavar="PATH", help="also write the PDF report of the build (packbox_report)")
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
               print_profile=a.profile, rule_priority=a.rule_priority, zstagger_mm=a.zstagger, big_part_mm=a.big_part,
               thin_wall_mm=a.thin_wall, optimizer_time=a.optimizer_time, optimizer_evals=a.optimizer_evals, seed=a.seed,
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
    for flag, key in ((a.compact, "compact"), (a.diag, "diag_finish"), (a.optimizer, "optimize")):
        if flag:
            cfg[key] = flag == "on"
    if a.diag_range:
        cfg["diag_min"], cfg["diag_max"] = sorted(a.diag_range)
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
    log = (lambda m: print(m) if m.startswith("packbox") else None) if a.quiet else print
    print("packbox: loading parts")
    templates = []
    for p, q, rules, nm in items:
        if q > 0:
            templates += pc.load_file(p, q, a.step_mode, rules, nm)
    if not templates:
        sys.exit("error: no input parts")
    summary, placed, unplaced = pc.pack(templates, settings, a.out, a.mesh_in_step, not a.no_preview, log=log,
                                        formats=tuple(f.strip().lower() for f in a.formats.split(",") if f.strip()))
    print("packbox: process advice (HP guide):")
    for line in summary["advice"]:
        print("   -", line)
    if unplaced:
        n = sum(r["placed"] for r in summary.get("per_part", []))
        print(f"packbox: not everything fits: {n} of {n + len(unplaced)} parts are in the box")
        for r in summary.get("per_part", []):
            if r["placed"] < r["requested"]:
                print(f"   - {r['name']}: {r['placed']} of {r['requested']}")
    print("packbox: files ->", ", ".join(summary["files"].values()))
    if a.report_pdf and write_report(a.report_pdf, summary, placed, unplaced, templates, settings) is None:
        return 3                                              # asked for and not written: a script must not assume it exists
    return 0 if not unplaced else 2


def write_report(path, summary, placed, unplaced, templates, settings):
    """the PDF report (packbox_report, imported only when asked for); a missing module is not an error of the packing"""
    try:
        import packbox_report
    except ImportError as ex:
        print(f"packbox: no PDF report - the module packbox_report is not available ({ex})")
        return None
    used = list(templates)
    for p in placed:                                          # the small-parts cage is a template of the build too
        if all(p.template is not t for t in used):
            used.append(p.template)
    try:
        out = packbox_report.write_report_pdf(summary, placed, unplaced, used, settings, path)
    except Exception as ex:
        print(f"packbox: the PDF report failed: {type(ex).__name__}: {ex}")
        return None
    print("packbox: report ->", out)
    return out


if __name__ == "__main__":
    sys.exit(main())
