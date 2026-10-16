#!/usr/bin/env python3
"""
packbox - command line.  (Browser interface: python packbox_app.py)

    python packbox.py --box 380 284 380 --gap 5 --quality 0.6 --priority accuracy bracket.step:4 cover.stl:2 -o build
    python packbox.py --job job.json -o build

See README.md (usage) and RULES.md (HP Multi Jet Fusion orientation rules used by --quality).
"""
from __future__ import annotations
import argparse, json, sys, time
from pathlib import Path
import packbox_core as pc


def main(argv=None):
    ap = argparse.ArgumentParser(description="Pack STEP/STL/3MF parts into a build box (HP MJF rules).")
    ap.add_argument("inputs", nargs="*", help="files or folders, optional quantity suffix  part.step:4")
    ap.add_argument("--job", help="job file (JSON): box, gap, wall_xy, wall_z, quality, priority, emphasis, grouping, "
                                  "cross_section, cs_extra_height, items[...]")
    ap.add_argument("--box", nargs=3, type=float, metavar=("X", "Y", "Z"), help="box size in mm (Z = build height)")
    ap.add_argument("--gap", type=float, help="min distance between parts, mm (default 5)")
    ap.add_argument("--wall", type=float, help="shortcut: same distance to all walls")
    ap.add_argument("--wall-xy", type=float, help="min distance to the side walls, mm (default 5)")
    ap.add_argument("--wall-z", type=float, help="min distance to floor and top, mm (default 3)")
    ap.add_argument("--quality", type=float, help="0 = max quantity (pure packing) ... 1 = max quality (HP rules), default 0.5")
    ap.add_argument("--priority", choices=list(pc.EMPHASIS_PRESETS) + ["custom"], help="goal preset for the HP rules (default balanced)")
    ap.add_argument("--emphasis", nargs=3, type=float, metavar=("LOOK", "ACCURACY", "MECHANICAL"),
                    help="custom goal emphasis 0..100 each (sets --priority custom), e.g. --emphasis 70 30 0")
    ap.add_argument("--cross-section", choices=("on", "off"), help="cross-section optimizer, HP p10 (default on)")
    ap.add_argument("--cs-extra-height", type=float, help="mm the cross-section optimizer may add to the build height (default 0)")
    ap.add_argument("--cs-time", type=float, help="time budget of the cross-section optimizer in s (default automatic)")
    ap.add_argument("--grouping", choices=("mixed", "grouped"), help="identical parts anywhere (best fit) or kept together")
    ap.add_argument("--orient", choices=("fast", "normal", "thorough"), help="orientation search depth")
    ap.add_argument("--attempts", type=int, help="part orders to try, best is kept")
    ap.add_argument("--pitch", type=float, help="voxel size in mm (default box/150)")
    ap.add_argument("--search", choices=("fast", "exact"), help="fast: coarse pre-selection of orientations (default); exact: full search")
    ap.add_argument("--workers", type=int, help="parallel processes for --attempts (default: all CPU cores)")
    ap.add_argument("--dense-wall", type=float, help="mean wall thickness (2V/A) in mm from which a part counts as dense (default 8)")
    ap.add_argument("--dense-gap", type=float, help="gap for dense parts in mm, 0 = off (default 10)")
    ap.add_argument("--cage", choices=("on", "off"), help="collect small parts in a printed cage (default on)")
    ap.add_argument("--cage-volume", type=float, help="parts below this volume in cm3 go into the cage (default 1)")
    ap.add_argument("--cage-bar", type=float, help="cage bar thickness in mm (default 1.5)")
    ap.add_argument("--cage-gap", type=float, help="gap between parts inside the cage in mm (default 3)")
    ap.add_argument("--floor", choices=("on", "off"), help="floor first: fill the floor / lower part before the build grows (default on)")
    ap.add_argument("--floor-weight", type=float, help="cost of growing the build, x gravity (default 6)")
    ap.add_argument("--compact", choices=("on", "off"), help="Monte Carlo compaction after packing (default on)")
    ap.add_argument("--compact-time", type=float, help="time budget of the compaction in s (default automatic)")
    ap.add_argument("--diag", choices=("on", "off"), help="diagonal finish: big planar faces 30-60 deg to the base plate (look & feel, default on)")
    ap.add_argument("--diag-range", type=float, nargs=2, metavar=("MIN", "MAX"), help="angle band of the diagonal finish in deg (default 30 60)")
    ap.add_argument("--formats", default="step,3mf,png", help="output files besides GLB/CSV/JSON, e.g. 3mf or step,3mf (default step,3mf,png)")
    ap.add_argument("--step-mode", choices=("solid", "file"), default="solid")
    ap.add_argument("--mesh-in-step", choices=("tessellated", "brep", "none"), default="tessellated")
    ap.add_argument("-o", "--out", default="packed")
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
               floor_weight=a.floor_weight, compact_time=a.compact_time,
               wall_xy=a.wall_xy if a.wall_xy is not None else a.wall, wall_z=a.wall_z if a.wall_z is not None else a.wall)
    cfg.update({k: v for k, v in cli.items() if v is not None})
    if a.emphasis:
        cfg["priority"] = "custom"; cfg["emphasis"] = dict(zip(pc.GOALS, a.emphasis))
    if a.cross_section:
        cfg["cross_section"] = a.cross_section == "on"
    if a.cage:
        cfg["cage_small"] = a.cage == "on"
    for flag, key in ((a.floor, "floor_first"), (a.compact, "compact"), (a.diag, "diag_finish")):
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
    log = (lambda *x, **k: None) if a.quiet else print
    print("packbox: loading parts")
    templates = []
    for p, q, rules, nm in items:
        if q > 0:
            templates += pc.load_file(p, q, a.step_mode, rules, nm)
    if not templates:
        sys.exit("error: no input parts")
    summary, placed, unplaced = pc.pack(templates, settings, a.out, a.mesh_in_step, not a.no_preview, log=print if not a.quiet else
                                        (lambda m: print(m) if m.startswith("packbox") else None),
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
    return 0 if not unplaced else 2


if __name__ == "__main__":
    sys.exit(main())
