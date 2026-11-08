"""the parts for netfabb (v0.3): a zip with one STL per order item, named so the operator sees copies, material and
finish at a glance and every part stays traceable by its part id, plus a manifest (CSV) and a short README.

The STL is the part's 3D view file (written at the analysis: the full mesh, moved to its centre, in mm). A
customer's locked orientation is applied, so the side the customer chose is up in netfabb. Without a 3D view file
(a very large mesh) the uploaded file itself goes into the zip when it holds just this one part."""
from __future__ import annotations

import csv
import io
import zipfile
from datetime import datetime

import numpy as np

from .util import slug

FIN = {"dyeing": "dyed", "vapor_smoothing": "smoothed"}


def base_name(it, n):
    fin = "".join("_" + FIN[f] for f in sorted(it.finishes or []) if f in FIN)
    lock = "_LOCKED" if (it.orientation or {}).get("locked") else ""
    return f"{it.part_id}_x{n}_{it.material}{fin}{lock}_{slug(it.name, 40)}"


def part_stl(data_dir, it):
    """the item's part as STL bytes, or None"""
    import trimesh
    name = ((it.upload.parts or [])[it.part_index] or {}).get("glb") if it.part_index < len(it.upload.parts or []) else None
    f = data_dir / "uploads" / name if name else None
    if f is None or not f.exists():
        return None
    m = trimesh.load(f, force="mesh")
    o = it.orientation or {}
    if o.get("locked"):
        M = np.eye(4)
        M[:3, :3] = np.asarray(o["R"], float)
        m.apply_transform(M)
    return m.export(file_type="stl")


def make_zip(data_dir, picks, title="parts", made_by=""):
    """picks [(item, number of copies)] -> (zip bytes, [names of items without a file])"""
    buf = io.BytesIO()
    rows, missing = [], []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for it, n in picks:
            base = base_name(it, n)
            data, fname = part_stl(data_dir, it), base + ".stl"
            if data is None and len(it.upload.parts or []) == 1:
                ext = {"step": ".step", "stl": ".stl", "3mf": ".3mf"}.get(it.upload.kind, "")
                src = data_dir / "uploads" / it.upload.stored_name
                if src.exists():
                    data, fname = src.read_bytes(), base + ext
            if data is None:
                missing.append(it.part_id)
                fname = ""
            else:
                z.writestr(fname, data)
            o = it.order
            a = it.analysis or {}
            rows.append(dict(part_id=it.part_id, file=fname or "MISSING - download the upload from the order page",
                             copies=n, material=it.material,
                             finishes=" + ".join(FIN.get(f, f) for f in it.finishes or []) or "-",
                             orientation_locked="yes (this side up; turning about Z is fine)"
                             if (it.orientation or {}).get("locked") else "no",
                             order=o.number, customer=o.user.name, group=o.group.name if o.group else "",
                             due=o.due_date.strftime("%Y-%m-%d"), goal=it.goal,
                             holes_critical="yes" if it.holes_critical else "no",
                             keep_copies_together="yes" if it.grouped else "no",
                             size_mm=" x ".join(f"{x:.1f}" for x in (a.get("dims") or [])),
                             volume_cm3_each=f"{it.volume_cm3:.2f}",
                             critical_dims="; ".join(f"{d['text']} {d['nominal']} ± {d['tol'] or 'shop tolerance'}" for d in it.critical_dims or [])))
        out = io.StringIO()
        w = csv.DictWriter(out, fieldnames=list(rows[0].keys()) if rows else ["part_id"], delimiter=";")
        w.writeheader()
        for r in rows:
            w.writerow({k: _cell(v) for k, v in r.items()})
        z.writestr("manifest.csv", "﻿" + out.getvalue())
        z.writestr("README.txt", README.format(title=title, when=datetime.now().strftime("%d.%m.%Y %H:%M"),
                                               who=made_by, n=len(rows), copies=sum(n for _, n in picks)))
    return buf.getvalue(), missing


def _cell(v):
    """no spreadsheet formulas from customer text (=, +, -, @ at the start)"""
    s = str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@") and not s.replace(".", "", 1).lstrip("-").isdigit() else s


README = """{title} - parts for netfabb
Downloaded {when} by {who}: {n} part file(s), {copies} copies in all.

File names:  <part id>_x<copies>_<material>[_dyed][_smoothed][_LOCKED]_<name>.stl
  part id     order number and item (P202600012-1 = order P-2026-00012, item 1) - keep it in the build
              file names, it is how the parts are found again after printing
  x<copies>   how many copies to place (set the number of copies in netfabb)
  _LOCKED     the customer fixed the orientation: keep this side up (turning about the vertical axis is fine)
  units       millimetres

manifest.csv lists every part with its order, customer, finish, due date and critical dimensions.

After packing: create the print job on the portal's Plan print page with the parts that fit. Parts that did not
fit: on the print job's page enter the copies that did not fit and press "Move to the next print job" - the
customers get an email with the new print date.
"""
