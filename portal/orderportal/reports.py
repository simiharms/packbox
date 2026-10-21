"""the customer QM report after printing (SPEC section 12): a PDF per order with its print jobs, the steps done
(who, when), the QM measurement plan and notes. Laid out with the page and table primitives of knapsack's report
module (used as a PDF library only: no packing, no learning data)."""
from __future__ import annotations

import logging
import re
from pathlib import Path

from . import config  # noqa: F401
import knapsack_report as kr
from matplotlib.backends.backend_pdf import PdfPages

from .models import now, Order, QMRecord, STATE_LABELS, PAYMENT_LABELS
from sqlalchemy import select

log = logging.getLogger("portal.reports")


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
    from .app import local
    return local(dt).strftime(fmt) if dt else "-"


def make_report(portal, order_id) -> Path:
    P = portal
    with P.Session() as db:
        o = db.get(Order, order_id)
        out = P.cfg.data_dir / "reports" / f"QM-report-{o.number}.pdf"
        doc = QMDoc(o.number, f"Order {o.number} · made {_d(now())}")
        builds = {}
        for it in o.items:
            for c in it.copies:
                if c.placed and c.build.status != "cancelled":
                    builds.setdefault(c.build_id, c.build)
        # ---------------------------------------------------------- cover
        p = doc.page("Quality report", f"Order {o.number}", section="Order")
        p.intro("This report documents how your parts were made: their identification, the print job(s), the "
                "process steps with their dates and our quality check. Part ids are written in the build files as "
                "<order>-<item>_<name>.")
        y = kr.kv_list(p, kr.MX, p.y, kr.CW / 2 - 4, [
            ("Customer", f"{o.user.name} <{o.user.email}>"),
            ("Group", (o.group.name if o.group else "-") + (f" · Kostenstelle {o.cost_center}" if o.cost_center else "")),
            ("Payment", PAYMENT_LABELS.get(o.payment_status, o.payment_status)),
            ("Status", STATE_LABELS.get(o.status, o.status)),
        ])
        y2 = kr.kv_list(p, kr.MX + kr.CW / 2 + 4, p.y, kr.CW / 2 - 4, [
            ("Placed", _d(o.placed_at)), ("Approved / paid", _d(o.approved_at or o.paid_at)),
            ("Ready", _d(o.ready_at)), ("Print job(s)", ", ".join(b.number for b in builds.values()) or "-"),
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
        # ---------------------------------------------------------- per print job
        for b in builds.values():
            S = b.summary or {}
            p = doc.page(f"Print job {b.number}", "Process data", section=f"Print job {b.number}")
            p.intro(f"Your parts were printed in print job {b.number} together with parts of other orders "
                    f"({b.n_copies} parts in the build). The steps below are recorded by our operators.")
            doc.need(62)
            p = doc.cur
            p.h2("Process data")
            st_ = b.stamps or {}

            def when(state, at):
                who = (st_.get(state) or {}).get("by")
                return _d(at) + (f" · {who}" if who and at else "")
            kr.kv_list(p, kr.MX, p.y, kr.CW, [
                ("Printer", b.printer + (f" · build unit {b.build_unit}" if b.build_unit else "")),
                ("Material", b.material + (f" · print profile {(S.get('settings') or {}).get('print_profile')}"
                                           if (S.get("settings") or {}).get("print_profile") else "")),
                *([("Packed with knapsack", f"build height {S.get('used_height_mm', 0):.0f} mm · packing density "
                                            f"{100 * float((S.get('density') or {}).get('used') or 0):.1f} % of the used "
                                            f"height · {S.get('placed')} of {S.get('requested')} parts placed")]
                  if S.get("knapsack") else []),
                ("Planned", when("planned", b.created_at)), ("Printing", when("printing", b.printing_at)),
                ("Cooling / unpacking", when("cooling", b.cooling_at)),
                ("Post-processing", when("post_processing", b.post_processing_at)),
                ("Quality check", when("qm", b.qm_at)), ("Done", when("done", b.done_at)),
            ])
            p.y += 60
            # where the customer's parts were in the build unit: knapsack's layout, only their own parts
            from . import layout_view
            mine = sorted(((it, c) for it in o.items for c in it.copies if c.build_id == b.id and c.placed),
                          key=lambda x: (x[0].pos, x[1].copy_no))
            parts = layout_view.copies_in_box(b, [(f"{it.pos}.{c.copy_no}", c) for it, c in mine])
            if parts:
                doc.need(102)
                p = doc.cur
                p.h2("Where your parts were in the build unit", "knapsack's layout of the print job")
                layout_view.draw(p, kr.MX, p.y + 4, kr.CW, 74, parts,
                                 (S.get("settings") or {}).get("box") or [380.0, 284.0, 380.0], kr)
                p.y += 90
                p.y = p.para(kr.MX, p.y, kr.CW, "Only your parts are shown: the other parts printed in the same build "
                             "belong to other customers and are left out. Labels: item.copy (see Part copies). The "
                             "build unit is 380 x 284 x 380 mm; z is the height in the build.", 7.0,
                             color=kr.MUTED) + 2
            steps = []
            from .production import item_steps
            for it in o.items:
                if not any(c.build_id == b.id for c in it.copies):
                    continue
                for k, label in item_steps(it):
                    d = (it.steps or {}).get(k) or {}
                    from .app import fmt_stamp
                    steps.append(dict(i=f"{it.pos} · {it.name}"[:44], s=label,
                                      w=fmt_stamp(d, f="%d.%m.%Y %H:%M") or "-"))
            if steps:
                doc.need(20)
                doc.cur.h2("Finishing steps")
                kr.table(doc, [kr._Col("i", "Item", 70), kr._Col("s", "Step", 50), kr._Col("w", "Done · by", 60)],
                         steps)
            adv = [anonymise(a, o) for a in (S.get("advice") or []) if not a.startswith("Environment")][:5]
            if adv:
                doc.need(24)
                doc.cur.h2("Process advice of the rule book")
                for a in adv:
                    doc.need(10)
                    doc.cur.y = doc.cur.para(kr.MX, doc.cur.y + 3, kr.CW, "· " + a, 7.2) + 1
            if b.operator_notes:
                doc.need(20)
                p = doc.cur
                p.h2("Operator notes on the print job")
                p.y = p.para(kr.MX, p.y + 3, kr.CW, b.operator_notes, 7.6) + 2
        # ---------------------------------------------------------- copies
        p = doc.page("Part copies", "Which copy was printed in which print job", section="Copies")
        p.intro("Every copy of your parts with its print job and the day it was printed. Orientation lock: the side "
                "you chose faced up in the build.")
        rows = []
        for it in o.items:
            groups = {}
            for c in it.copies:
                if c.placed and c.build.status != "cancelled":
                    groups.setdefault(c.build_id, [c.build, []])[1].append(c.copy_no)
            for b, nos in groups.values():
                rows.append(dict(id=f"{it.part_id} · {it.name}"[:46], b=b.number, n=_ranges(nos),
                                 d=_d(b.printing_at, "%d.%m.%Y") if b.printing_at else "-",
                                 lock="yes" if (it.orientation or {}).get("locked") else "-"))
        kr.table(doc, [kr._Col("id", "Part", 70), kr._Col("b", "Print job", 34), kr._Col("n", "Copies", 30),
                       kr._Col("d", "Printed", 24), kr._Col("lock", "Orientation lock", 22)], rows, zebra=True)
        # where each copy lay in the build (print jobs packed with knapsack: its layout)
        poses = []
        for it in o.items:
            for c in sorted(it.copies, key=lambda c: (c.build_id, c.copy_no)):
                t, e = (c.pose or {}).get("t"), (c.pose or {}).get("euler")
                if c.placed and c.build.status != "cancelled" and t and None not in t:
                    poses.append(dict(id=f"{it.pos}.{c.copy_no} · {it.part_id} #{c.copy_no}", b=c.build.number,
                                      t=" / ".join(f"{float(x):.0f}" for x in t),
                                      r=" / ".join(f"{float(x):.0f}" for x in (e or [0, 0, 0]) if x is not None),
                                      n="small-parts cage" if c.pose.get("in_cage") else
                                      ("inside another part" if c.pose.get("nested_in") else "-")))
        if poses:
            doc.need(30)
            doc.cur.h2("Position in the build", "x / y / z of the part's centre in mm, rotation about x / y / z in °")
            kr.table(doc, [kr._Col("id", "Copy", 50), kr._Col("b", "Print job", 34), kr._Col("t", "Position (mm)", 40),
                           kr._Col("r", "Rotation (°)", 36), kr._Col("n", "Note", 30)], poses, zebra=True)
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
            if it.plan:
                doc.need(20)
                doc.cur.y = doc.cur.para(kr.MX, doc.cur.y + 3, kr.CW, "Measurement plan: your critical dimensions "
                                         "and dimensions picked at random by the portal, measured by the operator.",
                                         7.2, color=kr.MUTED) + 1
                kr.table(doc, [kr._Col("t", "Dimension", 62), kr._Col("s", "Why", 30), kr._Col("c", "Copy", 12),
                               kr._Col("n", "Nominal", 20, "right"), kr._Col("tol", "Tol. ±", 16, "right"),
                               kr._Col("v", "Measured", 20, "right"), kr._Col("r", "Result", 18)],
                         [dict(t=m.feature, s="your critical dim." if m.source == "customer" else "random check",
                               c=f"#{m.copy_no}", n=f"{m.nominal:.2f}", tol=f"{m.tol:.2f}",
                               v=f"{m.value:.2f}" if m.value is not None else "-",
                               r={"text": "", "status": "INFO" if m.ok is None else "PASS" if m.ok else "FAIL"})
                          for m in it.plan])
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


def _ranges(nos):
    """copy numbers as short ranges: [1, 2, 3, 5] -> '#1-3, #5'"""
    nos, out = sorted(nos), []
    for n in nos:
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(f"#{a}" if a == b else f"#{a}-{b}" for a, b in out)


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
