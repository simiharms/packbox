"""orders go straight into the packer (SPEC section 8): batching of queued copies into builds per material, packing
with knapsack_core.pack, the layout kept for knapsack_edit (review / edit by the operator), release with knapsack's
exports (3MF for the printer software, STEP, the knapsack PDF build report)."""
from __future__ import annotations

import dataclasses
import json
import logging
import math
import pickle
import re
import shutil
import threading
import time
from collections import OrderedDict
from datetime import timedelta
from pathlib import Path

import numpy as np
from sqlalchemy import select

from . import config  # noqa: F401
import knapsack_core as pc

from . import catalog, services
from .analysis import euler_up
from .models import Build, BuildCopy, Order, OrderItem, now

log = logging.getLogger("portal.packing")
ACTIVE = ("packing", "review", "released", "printing", "cooling", "post_processing", "qm", "done")
PROFILES = {
    "normal": dict(run_time="normal"),
    "quick": dict(run_time="quick"),
    # tests and demos: one greedy pass, no optimizer, compaction or cross-section pass (seconds, not minutes)
    "test": dict(run_time="quick", optimize=False, compact=False, cross_section=False, attempts=1, workers=1,
                 orient_level="fast"),
}


def clean(o):
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, np.ndarray):
        return clean(o.tolist())
    if isinstance(o, (np.floating, np.integer, np.bool_)):
        return clean(o.item())
    if isinstance(o, Path):
        return str(o)
    return o


def jsonable(o):
    return json.loads(json.dumps(clean(o), default=str))


def slug(s, n=28):
    s = re.sub(r"[^A-Za-z0-9]+", "_", s or "").strip("_")
    return (s or "part")[:n]


# ------------------------------------------------------------------ batching
def live_copies(item):
    """copies of an item that are in a build that still counts (placed, or waiting to be packed)"""
    return [c for c in item.copies if c.build.status in ACTIVE and (c.placed or c.build.status == "packing")]


def remaining(item):
    used = {c.copy_no for c in live_copies(item)}
    return [k for k in range(1, item.qty + 1) if k not in used]


def queue(db, material):
    """[(item, [copy numbers])] of queued orders of a material, by due date"""
    rows = db.scalars(select(OrderItem).join(Order).where(Order.status.in_(("queued", "packed")),
                                                          OrderItem.material == material,
                                                          OrderItem.status.in_(("queued", "packed")))
                      .order_by(Order.due_date, Order.id, OrderItem.pos)).all()
    out = []
    for it in rows:
        r = remaining(it)
        if r:
            out.append((it, r))
    return out


def box_volume_cm3(pk):
    X, Y, Z = pk["box"]
    return X * Y * Z / 1000.0


def downstream_hours(db, material, height_mm=None):
    du = catalog.get(db, "durations")
    h = height_mm or du["default_height_mm"]
    pr = du["print_base_h"] + du["print_h_per_cm"] * h / 10.0
    return pr + pr * du["cooling_factor"] + du["post_processing_h"] + du["qm_h"]


def plan(db, material=None, force=False, reason=None, profile="normal"):
    """propose builds where a material's queue is full enough or due (or force). Returns the new builds."""
    pk = catalog.get(db, "packing")
    vb = box_volume_cm3(pk)
    made = []
    for mat in ([material] if material else list(catalog.MATERIALS)):
        if db.scalar(select(Build).where(Build.material == mat, Build.status == "packing")) is not None:
            continue                                            # one packing run per material at a time
        q = queue(db, mat)
        if not q:
            continue
        vol = sum(it.volume_cm3 * len(cs) for it, cs in q)
        due = min(it.order.due_date for it, _ in q)
        slack_h = (due - now()).total_seconds() / 3600.0 - downstream_hours(db, mat)
        why = None
        if force:
            why = reason or "manual"
        elif vol >= pk["fill_target"] * vb:
            why = "full"
        elif slack_h <= 24.0 * pk["due_margin_days"]:
            why = "due"
        if why is None:
            continue
        cap = pk["candidate_cap"] * vb
        b = Build(number=services.next_number(db, f"B{mat}", Build, Build.number), material=mat, status="packing",
                  reason=why, settings=dict(profile=profile, box=pk["box"]))
        db.add(b)
        db.flush()
        total = 0.0
        for it, cs in q:
            for k in cs:
                if total > 0 and total + it.volume_cm3 > cap:
                    break
                db.add(BuildCopy(build_id=b.id, order_item_id=it.id, copy_no=k, placed=False))
                total += it.volume_cm3
            else:
                continue
            break
        b.dir = str(Path("builds") / b.number)
        services.audit(db, None, "build.proposed", b.number, reason=why, volume_cm3=round(total, 1),
                       queue_cm3=round(vol, 1))
        services.enqueue(db, "pack", ref=b.id)
        made.append(b)
    return made


def pack_settings(db, material, profile):
    pk = catalog.get(db, "packing")
    d = dict(box=pk["box"], material=material, print_profile=pk["print_profile"], gap=pk["gap_mm"],
             run_time=pk["run_time"], learn_log=False, use_learned="off", priority="balanced")
    d.update(PROFILES.get(profile, PROFILES["normal"]))
    return pc.Settings.from_dict(d)


def item_rules(it):
    r = dict(orientation="auto", priority=it.goal or "balanced",
             grouping="grouped" if it.grouped else "scattered")
    if it.holes_critical:
        r["holes_critical"] = True
    return r


def load_part(data_dir, upload, index, cache):
    key = (upload.id, index)
    if key not in cache:
        p = Path(data_dir) / "uploads" / upload.stored_name
        ext = {"step": ".step", "stl": ".stl", "3mf": ".3mf"}[upload.kind]
        alias = p.with_suffix(ext)
        if not alias.exists():
            shutil.copyfile(p, alias)
        ts = pc.load_file(alias, 1, "solid", None, "part")
        for k, t in enumerate(ts):
            cache[(upload.id, k)] = t
    return cache[key]


def pack_build(portal, build_id, log_fn=None):
    """the worker's pack job: knapsack packs the build's copies; placed copies get their pose, unplaced ones go
    back to the queue; the layout is kept for the editor"""
    S = portal.Session
    with S() as db:
        b = db.get(Build, build_id)
        if b is None or b.status != "packing":
            return
        material = b.material
        profile = (b.settings or {}).get("profile") or portal.cfg.pack_profile
        settings = pack_settings(db, material, profile)
        by_item = OrderedDict()
        for c in b.copies:
            by_item.setdefault(c.order_item_id, []).append(c.copy_no)
        cache, templates, mapping = {}, [], {}
        for iid, copy_nos in by_item.items():
            it = db.get(OrderItem, iid)
            base = load_part(portal.cfg.data_dir, it.upload, it.part_index, cache)
            locked = bool((it.orientation or {}).get("locked"))
            if locked:                                       # the customer's orientation: turned, then upright
                from .analysis import rotate_template
                t = rotate_template(base, it.orientation["R"])
            else:
                t = pc.clone_template(base, share=False)
                t.info = dict(base.info)
            t.name = f"{it.part_id}_{slug(it.name)}"
            t.uid = f"item{it.id}"
            t.qty, t.rules = len(copy_nos), item_rules(it)
            if locked:
                t.rules["orientation"] = "upright"           # keeps the customer's up side, spins about Z only
            t.source = base.source
            templates.append(t)
            mapping[t.name] = (it.id, sorted(copy_nos))
        out_dir = portal.cfg.data_dir / b.dir
        number = b.number
    out_dir.mkdir(parents=True, exist_ok=True)
    lines = []

    def log(m):
        lines.append(str(m))
        if log_fn:
            log_fn(m)
    t0 = time.time()
    try:
        summary, placed, unplaced = pc.pack(templates, settings, out_dir / number, "tessellated", preview=False,
                                            log=log, formats=())
    except Exception as ex:
        with S() as db:
            b = db.get(Build, build_id)
            b.status, b.error = "failed", f"{type(ex).__name__}: {ex}"
            for c in list(b.copies):
                db.delete(c)
            services.audit(db, None, "build.failed", b.number, error=b.error)
            db.commit()
        (out_dir / "pack.log").write_text("\n".join(lines))
        raise
    tlist, ids = [], set()
    for t in list(templates) + [p.template for p in placed]:
        if id(t) not in ids:
            ids.add(id(t)); tlist.append(t)
    summary["parts"] = pc.report_rows(placed, unplaced, settings)
    save_layout(out_dir / "layout.pkl", placed, unplaced, tlist, settings, summary)
    LAYOUTS.drop(build_id)
    LAYOUTS.put(build_id, dict(placed=placed, unplaced=unplaced, templates=tlist, settings=settings, summary=summary,
                               out=out_dir / number))
    (out_dir / "pack.log").write_text("\n".join(lines))
    with S() as db:
        b = db.get(Build, build_id)
        apply_poses(db, b, placed, summary, mapping)
        b.summary = jsonable(summary)
        b.files = jsonable(summary.get("files") or {})
        b.height_mm = float(summary.get("used_height_mm") or 0.0)
        b.density = float((summary.get("density") or {}).get("used") or 0.0) if isinstance(summary.get("density"), dict) \
            else float(summary.get("density") or 0.0)
        b.status, b.packed_at = "review", now()
        b.settings = dict(b.settings or {}, runtime_s=round(time.time() - t0, 1))
        n_left = sum(1 for c in b.copies if not c.placed)
        for c in [c for c in b.copies if not c.placed]:
            db.delete(c)                                    # back to the queue
        services.audit(db, None, "build.packed", b.number, placed=b.n_copies, left=n_left,
                       height=round(b.height_mm, 1))
        db.flush()
        for o in services.orders_of_build(db, b):
            services.roll_up(db, o)
        if n_left:
            services.enqueue(db, "plan", ref="auto", delay_s=5)
        db.commit()


def apply_poses(db, b, placed, summary, mapping=None):
    hosts = {r.get("copy"): r.get("host") for r in (summary.get("nesting") or []) if isinstance(r, dict)}
    by_name = {}
    for p in placed:
        if p.template.source == pc.CAGE_SRC:
            continue
        by_name[p.name] = p
    if mapping is None:
        mapping = (b.settings or {}).get("mapping") or {}
        mapping = {k: (v[0], v[1]) for k, v in mapping.items()}
    else:
        b.settings = dict(b.settings or {}, mapping={k: [v[0], v[1]] for k, v in mapping.items()})
    copies = {(c.order_item_id, c.copy_no): c for c in b.copies}
    n = 0
    for tname, (iid, copy_nos) in mapping.items():
        for k, copy_no in enumerate(copy_nos, 1):
            c = copies.get((iid, copy_no))
            if c is None:
                continue
            p = by_name.get(f"{tname}_{k}")
            if p is None:
                c.placed = False
                continue
            Rw = np.asarray(p.R, float)
            o = c.item.orientation or {}
            if o.get("locked"):                     # the packer turned the pre-rotated part: back to the file's frame
                Rw = Rw @ np.asarray(o["R"], float)
            e, up = euler_up(Rw)
            c.placed, c.knapsack_name = True, p.name
            c.pose = dict(R=np.round(Rw, 6).tolist(), t=np.round(np.asarray(p.t, float), 3).tolist(),
                          lo=np.round(np.asarray(p.lo, float), 2).tolist(), hi=np.round(np.asarray(p.hi, float), 2).tolist(),
                          euler=e, up=up, nested_in=hosts.get(p.name) or "",
                          in_cage=bool((p.template.info or {}).get("in_cage")), locked=bool(o.get("locked")))
            n += 1
    b.n_copies = n


# ------------------------------------------------------------------ layout persistence and the editor
class _Cache:
    def __init__(self, n=4):
        self.d, self.n, self.lock = OrderedDict(), n, threading.Lock()

    def get(self, k):
        with self.lock:
            v = self.d.get(k)
            if v is not None:
                self.d.move_to_end(k)
            return v

    def put(self, k, v):
        with self.lock:
            self.d[k] = v
            self.d.move_to_end(k)
            while len(self.d) > self.n:
                self.d.popitem(last=False)

    def drop(self, k):
        with self.lock:
            self.d.pop(k, None)


LAYOUTS = _Cache(4)


def save_layout(path, placed, unplaced, templates, settings, summary):
    """the packed layout for the editor after a restart (written and read by the portal only). B-rep shapes, FCL
    models and the large voxel kernels are left out (rebuilt when needed; STEP then carries meshes)."""
    tm = {}

    def strip(t):
        if id(t) not in tm:
            c = dataclasses.replace(t, shape=None, bvh=None, solid_for_step=None, pts=None,
                                    kernels={k: v for k, v in (t.kernels or {}).items()
                                             if isinstance(k, tuple) and k and k[0] == "col"})
            for a in ("block", "block_index"):
                if hasattr(t, a):
                    setattr(c, a, getattr(t, a))
            if isinstance(getattr(t, "block", None), pc.Template):
                c.block = strip(t.block)
            tm[id(t)] = c
        return tm[id(t)]
    P = [dataclasses.replace(p, template=strip(p.template), obj=None) for p in placed]
    U = [(strip(t), k) if isinstance(t, pc.Template) else (t, k) for t, k in unplaced]
    T = [strip(t) for t in templates]
    tmp = Path(str(path) + ".tmp")
    with open(tmp, "wb") as f:
        pickle.dump(dict(placed=P, unplaced=U, templates=T, settings=settings, summary=summary), f,
                    protocol=pickle.HIGHEST_PROTOCOL)
    tmp.replace(path)


def layout_state(portal, b):
    st = LAYOUTS.get(b.id)
    if st is None:
        f = portal.cfg.data_dir / b.dir / "layout.pkl"
        if not f.exists():
            raise LookupError("the layout of this build is not stored")
        with open(f, "rb") as fh:
            d = pickle.load(fh)                               # our own file (written by save_layout)
        st = dict(d, out=portal.cfg.data_dir / b.dir / b.number)
        LAYOUTS.put(b.id, st)
    if st.get("lay") is None:
        import knapsack_edit as ke
        st["lay"] = ke.EditLayout(st["placed"], st["unplaced"], st["templates"], st["settings"], summary=st["summary"],
                                  name=b.number, kind="result")
    return st


def validate(portal, b, moves):
    st = layout_state(portal, b)
    return st["lay"].validate(moves)


def save_edit(portal, db, b, moves, user=None):
    """the operator's moves as the build's layout: outputs (GLB, CSV / JSON) written again, copies' poses updated.
    Refused while a part is invalid or the final detangling check fails."""
    import knapsack_edit as ke
    if b.status != "review":
        raise services.Refused("the layout can only be edited before release")
    moves = ke.clean_moves(moves)
    st = layout_state(portal, b)
    lay = st["lay"]
    res = lay.validate(moves)
    if not res["ok"]:
        raise services.Refused("the layout has invalid parts: " + ", ".join(res["invalid"][:6]))
    if moves:
        S, placed, _ = lay.build(moves, final=True)
        trapped = S.pop("_trapped", None)
        if trapped:
            raise services.Refused("the final check finds parts that cannot be taken out: "
                                   + ", ".join(f"{a} / {c}" for a, c in trapped[:4]))
    else:
        S, placed = dict(st["summary"]), list(st["placed"])
    files = pc.write_outputs(placed, lay.unplaced, st["templates"], st["settings"], st["out"], S, preview=False,
                             log=lambda m: None, formats=())
    S["files"] = files
    S["parts"] = pc.report_rows(placed, lay.unplaced, st["settings"])
    apply_poses(db, b, placed, S)
    b.summary, b.files, b.edit_moves = jsonable(S), jsonable(files), moves
    b.height_mm = float(S.get("used_height_mm") or b.height_mm)
    services.audit(db, user, "build.edited", b.number, moves=len(moves))
    return S


def current_placements(portal, b):
    st = layout_state(portal, b)
    if b.edit_moves:
        placed, _ = st["lay"].placements(list(b.edit_moves))
        return st, placed
    return st, list(st["placed"])


def release(portal, db, b, user=None):
    if b.status != "review":
        raise services.Refused("only a build in review can be released")
    res = validate(portal, b, b.edit_moves or [])
    if not res["ok"]:
        raise services.Refused("the layout has invalid parts: " + ", ".join(res["invalid"][:6]))
    services.set_build_status(db, b, "released", user)
    services.enqueue(db, "export", ref=b.id)


def export_build(portal, build_id):
    """the worker's export job after release: 3MF for HP SmartStream / the printer software, STEP, knapsack's PDF
    build report (with its rule audit) - knapsack's own writers"""
    with portal.Session() as db:
        b = db.get(Build, build_id)
        st, placed = current_placements(portal, b)
        files = dict(b.files or {})
        summary = dict(b.summary or {})
    f = pc.export_files(placed, st["templates"], st["settings"], st["out"], summary, ["3mf", "step"],
                        log=lambda m: log.info("%s", m))
    files.update(f)
    try:
        import knapsack_report
        pdf = Path(str(st["out"]) + "_report.pdf")
        knapsack_report.write_report_pdf(summary, placed, st["unplaced"], st["templates"], st["settings"], str(pdf),
                                         title=b.number)
        files["pdf"] = str(pdf)
    except Exception as ex:
        log.exception("build report failed")
        files["pdf_error"] = f"{type(ex).__name__}: {ex}"
    with portal.Session() as db:
        b = db.get(Build, build_id)
        b.files = jsonable(files)
        services.audit(db, None, "build.exported", b.number, files=sorted(k for k in files if not k.endswith("error")))
        db.commit()

