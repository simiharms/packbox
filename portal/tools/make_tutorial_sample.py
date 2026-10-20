"""writes the sample part of the interactive tutorial: orderportal/static/tutorial/sample.json (knapsack's analysis
with the design suggestions, as an upload would get it), sample.glb (the 3D view) and the risk pictures, and
orderportal/tutorial_sample.stl (for the orientation check of the tutorial).

    python portal/tools/make_tutorial_sample.py
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
from orderportal import analysis  # noqa: E402

SRC = HERE.parent / "test" / "rules" / "bracket_holes.stl"
OUT = HERE / "orderportal" / "static" / "tutorial"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = OUT / "sample.stl"
    shutil.copyfile(SRC, tmp)
    parts = analysis.analyse_file(tmp, "stl", "sample_bracket.stl", out_dir=OUT)
    p = parts[0]
    p["name"] = "sample_bracket"
    if p.get("glb"):
        (OUT / p["glb"]).replace(OUT / "sample.glb")
    p["glb"] = "sample.glb"
    for mat, md in p["materials"].items():
        if md.get("image"):
            (OUT / md["image"]).replace(OUT / f"sample_{mat}.png")
            md["image"] = f"sample_{mat}.png"
    (OUT / "sample.json").write_text(json.dumps(p, indent=1, default=float))
    shutil.move(str(tmp), HERE / "orderportal" / "tutorial_sample.stl")
    for f in OUT.glob("sample_p0*"):
        f.unlink()
    print("wrote", sorted(x.name for x in OUT.iterdir()))


if __name__ == "__main__":
    main()
