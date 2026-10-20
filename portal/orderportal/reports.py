"""the customer QM report after printing (SPEC section 12): a PDF per order from knapsack's build data, in the style
of knapsack's build report (its page, table and view primitives)."""
from __future__ import annotations

import logging
import re
from pathlib import Path

import numpy as np

from . import config  # noqa: F401
import knapsack_report as kr
from matplotlib.backends.backend_pdf import PdfPages

from .models import Build, Order, QMRecord, STATE_LABELS, PAYMENT_LABELS
from . import packing
from sqlalchemy import select

log = logging.getLogger("portal.reports")
GREY = (0.80, 0.82, 0.85)
PALETTE = [(0.165, 0.471, 0.839), (0.922, 0.408, 0.204), (0.106, 0.686, 0.478), (0.929, 0.631, 0.0),
           (0.910, 0.482, 0.643), (0.0, 0.514, 0.0), (0.384, 0.314, 0.839), (0.890, 0.286, 0.282)]


class QMDoc(kr._Doc):
    def finish(self):
        n = len(self.pages)
        for i, p in enumerate(self.pages, 1):
            p.hline(kr.MX, kr.PAGE_W - kr.MX, 15.0, kr.LINE, 0.6)
            p.text(kr.MX, 12.0, "QM / customer report  ·  HP Multi Jet Fusion 5600", 7.0, self.ty.semibold, kr.MUTED)
            p.text(kr.PAGE_W - kr.MX, 12.0, self.job_name, 7.0, "normal", kr.MUTED, ha="right")
            p.hline(kr.MX, kr.PAGE_W - kr.MX, 284.5, kr.LINE, 0.6)
            p.text(kr.MX, 289.0, self.footer_left, 6.6, "normal", kr.MUTED)
            p.text(kr.PAGE_W - kr.MX, 289.0, f"Page {i} of {n}", 6.6, self.ty.semibold, kr.MUTED, ha="right")


def _d(dt, fmt="%d.%m.%Y %H:%M"):
    return dt.strftime(fmt) + " UTC" if dt else "-"


def _views(placed, mine, box, walls):
    items = []
    for p in placed:
        c = mine.get(p.name)
        items.append((p.template.mesh, p.R, p.t, PALETTE[c % len(PALETTE)] if c is not None else GREY))
    out = {}
    X, Y, Z = box
    for k, (cam, w, h) in {"iso": (kr._Camera(24, -55), kr.CW, 105.0), "top": (kr._Camera(90, -90), 86.0, 66.0)}.items():
        corners = np.array([[x, y, z] for x in (0, X) for y in (0, Y) for z in (0, Z)], float)
        sx, sy, _ = cam.project(corners)
        px = max(np.ptp(sx) * 1.06 / (w / 25.4 * 150), np.ptp(sy) * 1.06 / (h / 25.4 * 150))
        out[k] = kr.render_view(items, box, cam, px, ss=2, walls=walls)
        out[k]["cam"] = cam
    return out


def make_report(portal, order_id) -> Path:
    P = portal
    with P.Session() as db:
        o = db.get(Order, order_id)
        out = P.cfg.data_dir / "reports" / f"QM-report-{o.number}.pdf"
        doc = QMDoc(o.number, f"Order {o.number} · made {_d(__import__('datetime').datetime.utcnow())}")
        builds = {}
        for it in o.items:
            for c in it.copies:
                if c.placed and c.build.status not in ("failed", "cancelled"):
                    builds.setdefault(c.build_id, c.build)
        # ---------------------------------------------------------- cover
        p = doc.page("Quality report", f"Order {o.number}", section="Order")
        p.intro("This report documents how your parts were printed: their identification, orientation and position "
                "in the build, the checks of the build, the process data and our quality check. Part ids are printed "
                "in the build files as <order>-<item>_<name>_<copy>.")
        y = kr.kv_list(p, kr.MX, p.y, kr.CW / 2 - 4, [
            ("Customer", f"{o.user.name} <{o.user.email}>"),
            ("Group", (o.group.name if o.group else "-") + (f" · Kostenstelle {o.cost_center}" if o.cost_center else "")),
            ("Payment", PAYMENT_LABELS.get(o.payment_status, o.payment_status)),
            ("Status", STATE_LABELS.get(o.status, o.status)),
        ])
        y2 = kr.kv_list(p, kr.MX + kr.CW / 2 + 4, p.y, kr.CW / 2 - 4, [
            ("Placed", _d(o.placed_at)), ("Approved / paid", _d(o.approved_at or o.paid_at)),
            ("Ready", _d(o.ready_at)), ("Build(s)", ", ".join(b.number for b in builds.values()) or "-"),
        ])
        p.y = max(y, y2) + 3
        p.h2("Items")
        rows = []
        for it in o.items:
            rows.append(dict(pos=str(it.pos), id=it.part_id, name=it.name, mat=it.material,
                             fin=", ".join({"dyeing": "dyed", "vapor_smoothing": "vapor smoothed"}[f] for f in it.finishes) or "-",
                             qty=str(it.qty), qm={"text": "", "status": {"pass": "PASS", "fail": "FAIL"}.get(it.qm_status, "INFO")}))
        kr.table(doc, [kr._Col("pos", "#", 8), kr._Col("id", "Part id", 34), kr._Col("name", "Name", 52),
                       kr._Col("mat", "Material", 18), kr._Col("fin", "Finish", 30), kr._Col("qty", "Qty", 12, "right"),
                       kr._Col("qm", "QM", 24)], rows)
        # ---------------------------------------------------------- per build
        for b in builds.values():
            mine = {}
            ci = {it.id: k for k, it in enumerate(o.items)}
            for it in o.items:
                for c in it.copies:
                    if c.build_id == b.id and c.placed:
                        mine[c.knapsack_name] = ci[it.id]
            S = b.summary or {}
            p = doc.page(f"Build {b.number}", "Your parts in the build", section=f"Build {b.number}")
            p.intro("Your parts are shown in colour; parts of other orders in the same build are grey and anonymous. "
                    "Box: HP Jet Fusion 5600 build unit, 380 × 284 × 380 mm.")
            try:
                st, placed = packing.current_placements(P, b)
                s = st["settings"]
                views = _views(placed, mine, tuple(s.box), (s.wall_xy, s.wall_z, s.wall_top))
                kr.draw_view(p, kr.MX, p.y, kr.CW, 100.0, views["iso"], "isometric view", used_h=b.height_mm,
                             box=tuple(s.box), cam=views["iso"]["cam"])
                p.y += 106
                kr.draw_view(p, kr.MX, p.y, 86.0, 62.0, views["top"], "top view (Y up)")
                yy = p.y + 2
            except Exception as ex:
                log.warning("views of %s: %s", b.number, ex)
                p.note_box(f"The build views are not available ({type(ex).__name__}).", "WARN")
                yy = p.y
            nest = S.get("nest_check") or {}
            dens = S.get("density") or {}
            checks = [
                ("Inside the box", "all parts within the wall, floor and ceiling clearances (final check)"),
                ("Smallest gap", f"{S.get('min_gap_mm', 0) or 0:.1f} mm (required {s_gap(S)} mm)"),
                ("Detangling", "every part can be taken out" if nest.get("ok", True) else "see the build report"),
                ("Build height", f"{b.height_mm:.0f} mm"),
                ("Packing density", f"{100 * float(dens.get('used', 0) if isinstance(dens, dict) else dens or 0):.1f} %"),
                ("Parts in the build", str(S.get("placed", b.n_copies))),
            ]
            kr.kv_list(p, kr.MX + 92, yy, kr.CW - 92, checks, key_w=30)
            p.y = max(p.y + 66, yy + 40)
            doc.need(62)
            p = doc.cur
            p.h2("Process data")
            kr.kv_list(p, kr.MX, p.y, kr.CW, [
                ("Printer", b.printer + (f" · build unit {b.build_unit}" if b.build_unit else "")),
                ("Material", f"{b.material} · print profile {(S.get('settings') or {}).get('print_profile', 'balanced')}"),
                ("Packed", _d(b.packed_at)), ("Released", _d(b.released_at)), ("Printing", _d(b.printing_at)),
                ("Cooling / unpacking", _d(b.cooling_at)), ("Post-processing", _d(b.post_processing_at)),
                ("Quality check", _d(b.qm_at)),
            ])
            p.y += 52
            adv = [anonymise(a, o) for a in (S.get("advice") or []) if not a.startswith("Environment")][:5]
            if adv:
                doc.need(24)
                doc.cur.h2("Process advice of the rule book")
                for a in adv:
                    doc.need(10)
                    doc.cur.y = doc.cur.para(kr.MX, doc.cur.y + 3, kr.CW, "· " + a, 7.2) + 1
            if b.operator_notes:
                p = doc.cur
                p.h2("Operator notes on the build")
                p.y = p.para(kr.MX, p.y + 3, kr.CW, b.operator_notes, 7.6) + 2
        # ---------------------------------------------------------- copies
        p = doc.page("Part copies", "Orientation and position", section="Copies")
        p.intro("Orientation: rotation of the part from its file coordinates (xyz Euler angles) and the side of the "
                "part that faced up. Position: the lower corner of the copy's bounding box in the build (mm from the "
                "front-left corner of the build unit floor).")
        rows = []
        for it in o.items:
            for c in it.copies:
                if not c.placed or c.build.status in ("failed", "cancelled"):
                    continue
                po = c.pose or {}
                rows.append(dict(id=c.knapsack_name or f"{it.part_id}#{c.copy_no}", b=c.build.number,
                                 rot=", ".join(f"{x:.0f}°" for x in po.get("euler", [])), up=po.get("up", "-"),
                                 pos=", ".join(f"{x:.0f}" for x in po.get("lo", [])),
                                 z="{:.0f}-{:.0f}".format(po["lo"][2], po["hi"][2]) if po.get("lo") else "-",
                                 nest=po.get("nested_in") and "in " + po["nested_in"].split("_")[0] or
                                 ("cage" if po.get("in_cage") else "-")))
        kr.table(doc, [kr._Col("id", "Copy", 52), kr._Col("b", "Build", 26), kr._Col("rot", "Rotation", 26),
                       kr._Col("up", "Up", 12), kr._Col("pos", "Position x, y, z", 26), kr._Col("z", "Z range", 18),
                       kr._Col("nest", "Nested", 18)], rows, zebra=True)
        # ---------------------------------------------------------- QM
        recs = db.scalars(select(QMRecord).where(QMRecord.order_item_id.in_([it.id for it in o.items]))
                          .order_by(QMRecord.id)).all()
        brecs = db.scalars(select(QMRecord).where(QMRecord.build_id.in_(list(builds) or [-1]),
                                                  QMRecord.order_item_id.is_(None)).order_by(QMRecord.id)).all()
        p = doc.page("Quality check", "QM", section="QM")
        for it in o.items:
            doc.need(30)
            p = doc.cur
            p.h2(f"Item {it.pos}: {it.name}", f"{it.part_id} · QM {it.qm_status.upper()}")
            if it.qm_notes:
                p.y = p.para(kr.MX, p.y + 3, kr.CW, it.qm_notes, 7.4) + 2
            meas = [r for r in recs if r.order_item_id == it.id and r.kind == "measurement"]
            if meas:
                kr.table(doc, [kr._Col("t", "Feature", 70), kr._Col("n", "Nominal", 24, "right"),
                               kr._Col("v", "Measured", 24, "right"), kr._Col("tol", "Tolerance", 24, "right"),
                               kr._Col("r", "Result", 36)],
                         [dict(t=r.text, n=f"{r.nominal:g} {r.unit}" if r.nominal is not None else "-",
                               v=f"{r.value:g} {r.unit}" if r.value is not None else "-",
                               tol=f"± {r.tol:g}" if r.tol is not None else "-",
                               r={"text": "", "status": "PASS" if r.in_tolerance else "FAIL" if r.in_tolerance is False else "INFO"})
                          for r in meas])
            for r in [r for r in recs if r.order_item_id == it.id and r.kind == "note"]:
                doc.need(10)
                doc.cur.y = doc.cur.para(kr.MX, doc.cur.y + 3, kr.CW, f"Note ({r.author.name}, {_d(r.created_at)}): {r.text}", 7.2) + 1
            for r in [r for r in recs + brecs if r.kind == "photo" and r.order_item_id in (it.id, None)]:
                _photo(doc, P.cfg.data_dir / r.file_path, r.text)
        for r in [r for r in brecs if r.kind == "note"]:
            doc.need(10)
            doc.cur.y = doc.cur.para(kr.MX, doc.cur.y + 3, kr.CW, f"Build note ({r.author.name}): {r.text}", 7.2) + 1
        # ---------------------------------------------------------- suggestions given at upload
        p = doc.page("Design notes", "From the upload", section="Design notes")
        p.intro("The design suggestions and print risks shown when you uploaded the parts (rule book of knapsack: HP "
                "Jet Fusion 5600 process recommendations and HP partner documents; 'shop default' marks our own "
                "numbers).")
        for it in o.items:
            sug = (it.analysis or {}).get("suggestions") or {}
            rows = [r for r in (sug.get("general") or []) + ((sug.get("material") or {}).get(it.material) or [])
                    if r["severity"] != "info"]
            for f in it.finishes:
                rows += [r for r in (sug.get("finish") or {}).get(f) or []]
            doc.need(14)
            doc.cur.h2(f"Item {it.pos}: {it.name}")
            if not rows:
                doc.cur.y = doc.cur.para(kr.MX, doc.cur.y + 3, kr.CW, "No warnings.", 7.2) + 1
            kr.table(doc, [kr._Col("t", "Topic", 40), kr._Col("w", "What could happen / how to improve", 100),
                           kr._Col("s", "Source", 38)],
                     [dict(t={"text": r["title"], "status": {"warn": "WARN", "block": "FAIL"}.get(r["severity"], "INFO")},
                           w=r["what"] + " " + r["fix"], s=r["source"] or r["basis"]) for r in rows]) if rows else None
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp.pdf")
        with PdfPages(tmp) as pdf:
            doc.finish()
            for pg in doc.pages:
                pdf.savefig(pg.fig)
        tmp.replace(out)
        return out


PART_ID = re.compile(r"P\d{9}-\d+_[A-Za-z0-9_]+")


def anonymise(text, o):
    """other orders' part ids in a text of the build (knapsack's advice names the parts) become 'another part'"""
    mine = o.number.replace("-", "")
    return PART_ID.sub(lambda m: m.group(0) if m.group(0).startswith(mine) else "another part", text)


def s_gap(S):
    return f"{float((S.get('settings') or {}).get('gap', 5.0)):g}"


def _photo(doc, path, caption):
    try:
        import matplotlib.image as mpimg
        img = mpimg.imread(str(path))
    except Exception as ex:
        log.warning("photo %s: %s", path, ex)
        return
    h_img, w_img = img.shape[:2]
    w = 80.0
    h = min(70.0, w * h_img / max(w_img, 1))
    w = h * w_img / max(h_img, 1)
    doc.need(h + 8)
    p = doc.cur
    ax = p.axes(kr.MX, p.y + 2, w, h)
    ax.imshow(img); ax.set_axis_off()
    p.text(kr.MX + w + 3, p.y + 6, caption or "Photo", 7.2, "normal", kr.MUTED)
    p.y += h + 5
