#!/usr/bin/env python3
"""
knapsack app - local browser interface for knapsack.

    python knapsack_app.py            -> opens http://127.0.0.1:8765 in your browser
    python knapsack_app.py --port 9000 --no-browser
    python knapsack_app.py --learn-dir DIR     -> learning data folder (default KNAPSACK_LEARN_DIR or ~/.knapsack/learning)

Layout editor (knapsack_edit, web/editor.js): the Result step's "Edit layout" moves parts by hand after packing; every
move is checked like the final check, the summary follows, export waits while a part is invalid, "Save layout" writes
the edited outputs. The same editor opens a logged job of the Learning view as a training box. knapsack 6: parts turn
about X / Y / Z or to any orientation; GET /api/part/<uid>/rate, /api/job/<id>/rate and /api/learn/rate rate any
rotation (knapsack_rules.rate_orientation: the issue bar while a part is turned), and a part turned beyond a Z spin
becomes an orientation label (orient_edit) when the edit is saved. knapsack 6.2: every validation of either editor
whose layout is valid and differs from the step before is recorded as a step of the editor session's adjustment trail
(knapsack_learn kind 'adjustment', note_adjustment; the Result step only for a job in the learning data) - kept or
taken-back moves train the model even when the edit is never saved.

Step flow: drop STEP / STL / 3MF files (each part opens its settings popup), set up the build, press Execute. While the
engine packs, the build room shows the parts moving (live frames); the result has the downloads incl. the PDF report.
Everything runs locally on this PC; uploaded parts and results live in a temporary work folder (shown in the console).
The menu (☰) opens the rule book and the Learning view (knapsack_learn): orientation labels, print feedback, training -
apart from the step flow; every packing job is logged there as learning data. The Result step's "Rate / flag this run"
stores a rating / flag as a label at once (no network); with the user's consent and a collection server set up
(knapsack_share: KNAPSACK_SHARE_URL / KNAPSACK_SHARE_TOKEN, --share-url / --share-token) the run is also sent to the
knapsack team from an outbox that retries in the background.
"""
from __future__ import annotations

import argparse, base64, bisect, copy, dataclasses, errno, importlib, importlib.util, inspect, ipaddress, json, math, mimetypes, \
    os, queue, re, shutil, tempfile, threading, time, traceback, uuid, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

import numpy as np
import trimesh
import knapsack_core as pc
import knapsack_rules as pr

WEB = Path(__file__).parent / "web"
VERSION = pc.__version__
RELEASE = f"{pc.__version__} ({pc.__date__})" if getattr(pc, "__date__", None) else pc.__version__
SERVER = None
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("model/gltf-binary", ".glb")

# the engine gets a frames callback (live part motion) only if its pack() takes one (DESIGN 3.8)
FRAMES = "frames" in inspect.signature(pc.pack).parameters
FRAME_PAGE = 200                 # frames per response of /frames
FRAME_LAYOUT_CAP = 600           # stored "layout" frames per job; older ones are thinned out (replay keeps the shape)
LOG_KEEP = 400                   # log lines kept per job; older ones are dropped (job["log0"] counts them)
KEEP_JOBS = 3                    # finished jobs that keep placement, templates, frames and geometry in memory
# requests from other web sites (DESIGN 4.1): a POST / DELETE carries this header (web/util.js api(), the uploader) or
# a JSON / binary Content-Type; a cross-site page can send neither without a CORS preflight, which is never answered
CLIENT_HEADER = "X-Knapsack"
SIMPLE_TYPES = ("", "text/plain", "application/x-www-form-urlencoded", "multipart/form-data")
JSON_CAP = 32_000_000            # largest JSON request body (face roles with their face ids included)
UPLOAD_CAP = 1_000_000_000       # largest part file of an upload
# face roles: categorical set validated (dataviz) on the light (#f7f7f7) and dark (#161616) viewer, always labelled;
# one definition in the rule book for the app, the browser (GET /api/config) and both reports
FACE_ROLE_COLORS = pr.FACE_ROLE_COLORS
FACE_ROLE_LABELS = pr.FACE_ROLE_LABELS
# the report files a job can export (POST /api/job/<id>/export/<kind>); parts also writes the measurement sheet
REPORT_KINDS = ("pdf", "parts", "measure")
FLOOR_MODES = {"auto": "Auto: floor first only when the volume is scarce", "always": "Always floor first (no spreading, "
               "every part pressed down)",
               "off": "Off: no floor preference"}
RUN_TIMES = {"normal": "Normal (up to ~5 min; less for a small job in a roomy box)", "quick": "Quick"}
# which settings belong to which step / block of the browser flow (DESIGN 4.2). v4: grouping is set per part only
SETTINGS_GROUPS = {
    "build": ["box", "material", "print_profile", "gap", "wall_xy", "wall_z", "wall_top", "dense_gap", "priority",
              "emphasis", "floor_mode", "quality", "cage_small", "cage_volume", "cage_bar", "cage_gap", "dense_wall",
              "big_part_mm", "thin_wall_mm", "nest_cavities", "nest_min_cavity_mm", "spread_density"],
    "run": ["run_time", "relax_orientation", "loosen", "orient_level", "search", "attempts", "optimizer_time", "compact",
            "compact_time", "cross_section", "cs_extra_height", "cs_time", "jump_1mm", "jump_5mm", "peak_x", "group_stagger", "workers",
            "mesh_in_step"],
    "part": ["qty", "priority", "emphasis", "quality", "gap", "orientation", "grouping", "critical", "holes_critical",
             "load_axis", "faces"],
}


class State:
    def __init__(self, work: Path):
        self.work = work
        (work / "uploads").mkdir(parents=True, exist_ok=True)
        (work / "jobs").mkdir(parents=True, exist_ok=True)
        self.parts: dict[str, pc.Template] = {}
        self.order: list[str] = []
        self.jobs: dict[str, dict] = {}
        self.glb: dict[str, bytes] = {}                  # uid -> mesh.glb of the part in its own coordinates
        self.pal: dict[str, int] = {}                    # uid -> palette index of the part card (kept when others go)
        self.lock = threading.Lock()
        self.preview_lock = threading.Lock()             # previews set a part's rules for a moment
        self.orient_cache: dict[tuple, tuple] = {}       # (uid, orient, settings + rules + learned multipliers) ->
        #                                                  orientation, penalty, terms
        self.busy = None
        self.load_jobs()

    def load_jobs(self):
        """finished jobs of an earlier session in the same work folder (python knapsack_app.py --work DIR)"""
        for rep in sorted((self.work / "jobs").glob("*/*_report.json")):
            try:
                summ = json.loads(rep.read_text())
                stem = rep.name[:-len("_report.json")]
                d = rep.parent
                files = {k: str(d / f) for k, f in (("step", stem + ".step"), ("3mf", stem + ".3mf"), ("glb", stem + "_view.glb"),
                                                     ("csv", stem + "_report.csv"), ("json", stem + "_report.json"),
                                                     ("png", stem + "_preview.png"), ("pdf", stem + "_report.pdf"),
                                                     ("parts", stem + "_parts.pdf"), ("measure", stem + "_measure.csv"))
                         if (d / f).exists()}
                summ["files"] = files
                self.jobs[d.name] = new_job(status="done", t0=rep.stat().st_mtime, summary=summ, name=stem)
            except Exception:
                pass

    def part_json(self, t: pc.Template):
        i = {k: v for k, v in t.info.items() if not k.startswith("_")}
        return dict(uid=t.uid, name=t.name, source=Path(t.source).name, qty=t.qty, rules=t.rules, info=i,
                    color=self.color_of(t.uid))

    def add_part(self, t):
        """a new part: its card colour is the first palette colour no other part has"""
        used = set(self.pal.values())
        self.pal[t.uid] = next((i for i in range(len(pc.PALETTE)) if i not in used), len(self.order) % len(pc.PALETTE))
        self.parts[t.uid] = t; self.order.append(t.uid)

    def remove_part(self, uid):
        self.parts.pop(uid); self.order.remove(uid); self.glb.pop(uid, None); self.pal.pop(uid, None)

    def palette_of(self, uid):
        return pc.PALETTE[self.pal.get(uid, 0) % len(pc.PALETTE)]

    def color_of(self, uid):
        return hex_color(self.palette_of(uid))


STATE: State = None
PART_RULE_KEYS = ("orientation", "R", "critical", "priority", "emphasis", "quality", "gap", "holes_critical", "grouping",
                  "faces", "load_axis", "cosmetic")


def hex_color(c):
    return "#%02x%02x%02x" % tuple(int(255 * x) for x in c)


def new_job(**kw):
    job = dict(status="running", log=[], log0=0, cancel=False, t0=time.time(), frames=[], fseq=0, n_layout=0,
               flock=threading.Lock(), tmap={}, tmeta=[], geom={}, name="build")
    job.update(kw)
    return job


def _vec(v, unit=False):
    """three finite floats (a unit vector with unit=True), else None"""
    try:
        a = np.asarray(v, float).reshape(3)
    except Exception:
        return None
    if not np.all(np.isfinite(a)):
        return None
    if unit:
        n = float(np.linalg.norm(a))
        if n < 1e-9:
            return None
        a = a / n
    return [round(float(x), 6) for x in a]


def _rot(v):
    """a rotation matrix (3 x 3, orthonormal, det +1 within 1e-3; made exactly orthonormal), else None"""
    try:
        R = np.asarray(v, float).reshape(3, 3)
    except (TypeError, ValueError):
        return None
    if not np.all(np.isfinite(R)) or np.abs(R @ R.T - np.eye(3)).max() > 1e-3 or np.linalg.det(R) < 0.5:
        return None
    U, _, Vt = np.linalg.svd(R)
    R = U @ Vt
    return [[round(float(x), 9) for x in row] for row in R]


def part_rules(p):
    """per-part settings from the browser; empty / 'build' values fall back to the build settings"""
    r = dict(orientation=p.get("orientation", "auto") or "auto", critical=bool(p.get("critical", False)))
    if r["orientation"] not in pc.ORIENT_RULES:
        r["orientation"] = "auto"
    if r["orientation"] in ("fixed", "upright") and p.get("R") is not None:
        R = _rot(p["R"])                      # the orientation turned in the part popup (knapsack_rules.base_rotation)
        if R is not None and np.abs(np.asarray(R) - np.eye(3)).max() > 1e-6:
            r["R"] = R
    if p.get("priority") and p["priority"] != "build":
        r["priority"] = p["priority"]
        if p["priority"] == "custom" and isinstance(p.get("emphasis"), dict):
            r["emphasis"] = {g: float(p["emphasis"].get(g, 0)) for g in pc.GOALS}
    if p.get("quality") not in (None, "", "build"):
        r["quality"] = float(np.clip(float(p["quality"]), 0, 1))
    if p.get("gap") not in (None, "", 0, "0"):
        r["gap"] = float(p["gap"])
    if p.get("holes_critical"):
        r["holes_critical"] = True
    if p.get("grouping") in ("grouped", "scattered"):
        r["grouping"] = p["grouping"]
    faces = []
    for f in (p.get("faces") or [])[:12]:                    # face roles picked in the part popup (rule U-FACE)
        if not isinstance(f, dict) or f.get("role") not in pr.FACE_ROLES or _vec(f.get("point")) is None:
            continue
        e = dict(role=f["role"], point=_vec(f["point"]), normal=_vec(f.get("normal"), unit=True) or [0.0, 0.0, -1.0],
                 crease_deg=float(np.clip(float(f.get("crease_deg") or 25.0), 1.0, 89.0)),
                 drift_deg=float(np.clip(float(f.get("drift_deg") or 70.0), 5.0, 180.0)))
        if f.get("face_ids"):
            e["face_ids"] = [int(i) for i in f["face_ids"]]
        faces.append(e)
    if faces:
        r["faces"] = faces
    la = _vec(p.get("load_axis"), unit=True) if p.get("load_axis") else None
    if la:
        r["load_axis"] = la
    if p.get("cosmetic"):
        r["cosmetic"] = [[float(x) for x in n] for n in p["cosmetic"]][:6]
    return r


def entry_rules(p):
    """the rules a part entry of POST /api/pack carries: DESIGN 4.1 {uid, qty, rules} and the flat form of the browser
    (rule keys next to uid and qty; the nested object wins), or None when the entry carries no rules"""
    nested = p.get("rules") if isinstance(p.get("rules"), dict) else None
    flat = {k: p[k] for k in PART_RULE_KEYS if k in p}
    if nested is None and not flat:
        return None
    return part_rules({**flat, **(nested or {})})


def clean(o):
    """JSON for the browser: no NaN / Infinity (JSON.parse rejects them)"""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, np.ndarray):
        return clean(o.tolist())
    if isinstance(o, (np.floating, np.integer, np.bool_)):
        return clean(o.item())
    return o


def glb_bytes(mesh, color=None):
    m = mesh
    if color is not None:
        m = mesh.copy()
        m.visual = trimesh.visual.ColorVisuals(m, face_colors=np.tile(color, (len(m.faces), 1)))
    return trimesh.Scene(m).export(file_type="glb")


def job_template(t, qty, rules):
    """the job's own copy of an uploaded part: edits of the part while the job runs do not reach the engine. It carries
    its card colour (info['color']) for the job's views and files."""
    return dataclasses.replace(t, qty=qty, rules=rules, info=dict(t.info, color=tuple(STATE.palette_of(t.uid))), pts=None,
                               bvh=None, orients=None, penalty=None, kernels={}, profiles={})


def register_templates(job, templates):
    """template keys of the job (DESIGN 3.8: t.uid or t.name) -> template, and the colours of the viewer file (the
    engine's template_colors, which the viewer file, STEP, 3MF and preview image use)"""
    meta, cols = [], pc.template_colors(templates)
    for t in templates:
        key = t.uid or t.name
        job["tmap"][key] = t
        meta.append(dict(key=key, name=t.name, color=hex_color(cols[id(t)])))
    job["tmeta"] = meta
    return meta


def _round_m(m):
    """4x4 row-major transform, rounded: rotation 1e-5, translation 1e-3 mm"""
    a = [float(x) for x in np.asarray(m, float).reshape(16)]
    return [round(x, 3) if i in (3, 7, 11) else round(x, 5) for i, x in enumerate(a)]


def add_frame(job, d):
    """frames callback of the engine (DESIGN 3.8). Frames are kept as compact JSON; when a job has many "layout" frames
    every other one of the older half is dropped, so a long run keeps its shape for the replay at bounded memory."""
    try:
        f = dict(seq=int(d.get("seq", 0)), t=round(float(d.get("t", time.time() - job["t0"])), 2), stage=str(d.get("stage", "")),
                 kind=str(d.get("kind", "layout")), best=clean(d.get("best") or {}),
                 items=[dict(name=str(i["name"]), key=str(i["key"]), m=_round_m(i["m"])) for i in d.get("items") or []])
    except Exception as ex:
        job["log"].append(f"(frame skipped: {type(ex).__name__}: {ex})")
        return
    with job["flock"]:
        job["fseq"] += 1
        f["n"] = job["fseq"]
        job["frames"].append((f["n"], f["kind"], json.dumps(f, separators=(",", ":"), allow_nan=False)))
        if f["kind"] == "layout":
            job["n_layout"] += 1
            if job["n_layout"] > FRAME_LAYOUT_CAP:
                fr = job["frames"]
                lay = [k for k, x in enumerate(fr[:-1]) if x[1] == "layout"]
                drop = set(lay[:len(lay) // 2:2])
                job["frames"] = [x for k, x in enumerate(fr) if k not in drop]
                job["n_layout"] -= len(drop)


def evict_old_jobs():
    """only the newest KEEP_JOBS finished jobs keep their heavy data (placement, templates with their kernels, frames,
    geometry); older ones keep summary, log and files, like a job restored from disk"""
    done = sorted((j for j in list(STATE.jobs.values()) if j["status"] != "running"), key=lambda j: j["t0"])
    for j in done[:-KEEP_JOBS]:
        with j.get("export_lock") or threading.Lock():      # an export being made finishes first
            for k in ("placed", "unplaced", "templates", "out", "edit_layout", "edit_base"):
                j.pop(k, None)
            j["tmap"], j["geom"] = {}, {}
        with j["flock"]:
            j["frames"], j["n_layout"] = [], 0


def run_job(job_id, payload):
    job = STATE.jobs[job_id]
    try:
        settings = request_settings(payload.get("settings"))       # the app's learning folder and learned weights
        templates = []
        for p in payload.get("parts", []):
            t, qty = STATE.parts.get(p.get("uid")), int(p.get("qty", 0))
            if t is None or qty <= 0:
                continue
            rules = entry_rules(p)
            with STATE.preview_lock:                                # a preview sets the part's rules for a moment
                if rules is None:                                   # none in the request: the part's stored rules
                    rules = dict(t.rules)
                t.qty, t.rules = qty, rules                         # remembered for the next page load
            templates.append(job_template(t, qty, rules))
        # table order; each template carries its card colour (info['color'], read by the engine's template_colors)
        templates.sort(key=lambda t: STATE.order.index(t.uid) if t.uid in STATE.order else len(STATE.order))
        if not templates:
            raise ValueError("no parts with quantity > 0")
        register_templates(job, templates)
        out = STATE.work / "jobs" / job_id / job["name"]

        def log(msg):
            with job["flock"]:
                job["log"].append(msg)
                if len(job["log"]) > LOG_KEEP:
                    job["log0"] += len(job["log"]) - LOG_KEEP
                    del job["log"][:-LOG_KEEP]

        def progress(d):
            # a relaxed orientation search: the engine adds relaxed = {step, steps, delta, copies, parts (names)}
            job["progress"] = d

        mis = payload.get("mesh_in_step", "tessellated")
        kw = dict(frames=lambda d: add_frame(job, d)) if FRAMES else {}
        # only the 3D view and the reports now; STEP / 3MF / preview image / PDF are made when their download is pressed
        summary, placed, unplaced = pc.pack(templates, settings, out, mis, preview=False, log=log, progress=progress,
                                            cancel=lambda: job["cancel"], formats=(), **kw)
        remember_learning_job(summary)
        tlist, ids = [], set()
        for t in list(templates) + [p.template for p in placed]:   # table order first, then e.g. the generated cage
            if id(t) not in ids:
                ids.add(id(t)); tlist.append(t)
        meta = register_templates(job, tlist)
        job.update(placed=placed, unplaced=unplaced, templates=tlist, settings=settings, out=out, mesh_in_step=mis,
                   export_lock=threading.Lock())
        # per-copy rows (HP penalty, nearest part, classes: hover tip, dense targets) as in the job's _report.json
        summary.setdefault("parts", pc.report_rows(placed, unplaced, settings))
        summary["colors"] = {m["name"]: m["color"] for m in meta}      # the colours of the viewer file (write_glb)
        summary.setdefault("templates", meta)
        job["summary"] = json.loads(json.dumps(clean(summary), default=float))
        job["status"] = "done"
    except pc.Cancelled:
        job["status"] = "cancelled"
    except Exception as ex:
        job["status"] = "error"
        job["error"] = f"{type(ex).__name__}: {ex}"
        job["log"].append(traceback.format_exc())
    finally:
        with STATE.lock:
            if STATE.busy == job_id:
                STATE.busy = None
        evict_old_jobs()


def rule_book_orientation(t, settings):
    """orientation of the part preview: the rule book's best one (auto / upright), else as imported or as the user
    turned it in the part popup ('fixed' with rules R); with its
    penalty, the terms and their explanation (rule ids, weights, contributions). With the learned multipliers of
    settings (request_settings) - the orientation the packer locks."""
    prio = pc.part_weights(t, settings)
    mode = t.rules.get("orientation", "auto")
    if mode in ("auto", "upright"):
        R, pen, terms = pc.Packer(settings).best_orientation(t)
    else:                                         # fixed: as imported or as turned in the popup; free: as imported
        B = pc.base_rotation(t.rules) if mode == "fixed" else None
        R = np.eye(3) if B is None else B
        pen, terms = pc.hp_penalty(t, R, prio, with_xsec=True)
    return R, pen, terms, pc.explain_terms(terms, prio)


def cached_orientation(t, settings, ckey, orient="best"):
    """rule_book_orientation (orient "best") or the imported orientation with its terms, cached per part, settings and
    rules: the popup asks for the preview and for the issue map of the same state. Call with t.rules set."""
    key = (t.uid, orient, ckey)
    hit = STATE.orient_cache.get(key)
    if hit is None:
        if orient == "best":
            hit = rule_book_orientation(t, settings)
        else:
            prio = pc.part_weights(t, settings)
            pen, terms = pc.hp_penalty(t, np.eye(3), prio, with_xsec=True)
            hit = (np.eye(3), pen, terms, pc.explain_terms(terms, prio))
        STATE.orient_cache[key] = hit
        while len(STATE.orient_cache) > 64:
            STATE.orient_cache.pop(next(iter(STATE.orient_cache)))
    return hit


# ---------- issue map (knapsack_rules.issue_map): a bit per problem and face. The face order is the one of the part's
# mesh, i.e. of /api/part/<uid>/mesh.glb; the mask travels as base64 of uint16 (LE). v4: the map is shown in the Parts
# step only (popup and part preview) - the packer is meant to fix what it shows, so build room and result go without.
FACE_TERMS = pr.FACE_TERMS       # terms the map colours (knapsack_rules)


def mask_b64(mask):
    return base64.b64encode(np.ascontiguousarray(mask, dtype="<u2").tobytes()).decode("ascii")


def part_problems(explain):
    """problems of the whole part (warpage, long & thin, dense, cross-section jumps, height ...): the explain_terms rows
    that cost something and have no face in the issue map"""
    out = []
    for k, rid, v, w, c in explain:
        if k in FACE_TERMS or c <= 0.004:
            continue
        r = pr.RULE_BY_ID.get(rid, {})
        out.append(dict(term=k, rule=rid, title=r.get("title", k), what=r.get("rule", ""), value=round(float(v), 3),
                        weight=round(float(w), 3), contribution=round(float(c), 3)))
    return out


def issue_json(t, R, settings):
    """the face map of part t in rotation R from the shared rating (rate_orientation, the map without O-XSEC - it has
    no face): ISSUES rows with their share, the mask, R"""
    r = pr.rate_orientation(t, R, settings, with_xsec=False, mask=True)
    rows = [dict(pr.ISSUES[pr.ISSUE_BIT[d["key"]]], share=d["share"], faces=d["faces"]) for d in r["issues"]]
    return dict(faces=int(len(r["mask"])), mask=mask_b64(r["mask"]), issues=clean(rows),
                precedence=list(pr.ISSUE_PRECEDENCE), R=np.round(np.asarray(R, float), 6).tolist())


# ---------- the rating of any orientation (knapsack_rules.rate_orientation): GET /api/part/<uid>/rate (a part of the
# Parts step), /api/job/<id>/rate (a packed copy), /api/learn/rate (a logged part) - side-effect free, so the browser
# can ask while a part is turned (one request in flight, the newest rotation wins: web/rater.js)
RATE_LOCK = threading.Lock()     # the rating templates of the Parts step (RATE_PARTS)
RATE_PARTS: dict = {}            # (uid, preview query key) -> a clone of the part with the query's rules (a few)


def whole_part(rows):
    """the problems of the whole part from explain rows (dicts): part_problems for the IssueLegend's 'Whole part'"""
    return [dict(term=e["term"], rule=e["rule"], title=e["title"], what=pr.RULE_BY_ID.get(e["rule"], {}).get("rule", ""),
                 value=round(e["value"], 3), weight=round(e["weight"], 3), contribution=round(e["contribution"], 3))
            for e in rows if not e["face"] and e["contribution"] > 0.004]


def rot_query(qs, key="R"):
    """the rotation of a query: 9 numbers, row-major (commas, spaces or a JSON 3x3), projected to the nearest rotation;
    None when the query has none; 400 for anything else, a non-finite matrix or a mirror image (det < 0)"""
    v = qs.get(key, [""])[0].strip()
    if not v:
        return None
    try:
        nums = [float(x) for x in re.split(r"[\s,;\[\]]+", v) if x]
    except ValueError:
        raise Refused(400, f"{key}: 9 numbers expected (a 3x3 rotation, row by row)")
    if len(nums) != 9:
        raise Refused(400, f"{key}: 9 numbers expected (a 3x3 rotation, row by row), got {len(nums)}")
    try:
        return pr.nearest_rotation(np.array(nums).reshape(3, 3))
    except ValueError as ex:
        raise Refused(400, f"{key}: {ex}")


def rate_json(t, R, settings, qs, lock=None, t0=None):
    """the rating of template t in rotation R (rate_orientation with the settings' weights): penalty, terms, explain
    rows (largest first, the L1 terms with weight 3), top, the area share of every face problem, with mask=1 the face
    mask (base64 uint16 per face of the part's mesh.glb), xsec=0 leaves out O-XSEC (estimate: true); allowed by the
    part's orientation rule; in_lock against lock (the packer's limit) when O-XSEC is in"""
    mask = bool(_qint(qs, "mask", 1, lo=0, hi=1))
    xsec = bool(_qint(qs, "xsec", 1, lo=0, hi=1))
    t0 = time.perf_counter() if t0 is None else t0
    try:
        r = pr.rate_orientation(t, R, settings, pc.part_weights(t, settings), with_xsec=xsec, mask=mask)
    except ValueError as ex:
        raise Refused(400, f"R: {ex}")
    out = dict(r, estimate=not r["xsec"], precedence=list(pr.ISSUE_PRECEDENCE), faces=int(len(t.mesh.faces)),
               penalty=round(r["penalty"], 4), R=np.round(np.asarray(r["R"]), 9).tolist(),
               allowed=bool(pc.allowed_orientation(np.asarray(r["R"]), t.rules or {})),
               lock=round(float(lock), 4) if lock is not None and math.isfinite(lock) else None)
    out["in_lock"] = bool(r["penalty"] <= lock + 1e-6) if out["lock"] is not None and r["xsec"] else None
    out["part"] = whole_part(r["explain"])
    if mask:
        out["mask"] = mask_b64(r["mask"])
    out["learned"] = (getattr(settings, "learned_weights", None) or {}).get("version")
    out["ms"] = round(1000 * (time.perf_counter() - t0), 1)
    return out


def rate_part(t, settings, rules, ckey):
    """the rating template of a part of the Parts step for a preview query: a clone with the query's rules and its own
    analysis copy (reclassify), sharing the mesh caches - the part itself is never changed and a preview that holds
    preview_lock does not stall a rating"""
    key = (t.uid, ckey)
    with RATE_LOCK:
        c = RATE_PARTS.get(key)
    if c is None:
        c = pc.clone_template(t, share=True)
        c.rules, c.info = dict(rules), dict(t.info)
        for k in ("_cyl_patches", "_role_cache"):          # geometry caches (the role cache is keyed by its rules)
            if getattr(t, k, None) is not None:
                setattr(c, k, getattr(t, k))
        pc.reclassify(c, settings)
        with RATE_LOCK:
            RATE_PARTS[key] = c
            while len(RATE_PARTS) > 16:
                RATE_PARTS.pop(next(iter(RATE_PARTS)))
    return c


def orient_edit_labels(pl, st, jid, lay, moves, source, note="", store=True):
    """the orientation labels of a saved edit (knapsack_learn.label_orient_edit, winner 'to'): one per part the moves
    turned beyond a Z spin, its packed orientation against the edited one. The label rates both from the stored mesh;
    it is given the L1 terms the user was shown (the layout's own template - in the Result step the job's) and is
    not learnable when they differ. store=False (the user unticked 'turned parts print better'): none is stored.
    Returns ([{id, part, pen_from, pen_to, learnable, why}], a line for the message or None)."""
    if not hasattr(pl, "label_orient_edit"):
        return [], None
    turned = lay.reoriented(moves)
    if not store:
        return [], (f"{len(turned)} turned part{'' if len(turned) == 1 else 's'} not stored as orientation labels "
                    "(unticked)") if turned else None
    out, bad = [], []
    for name, t, cp, R0, R1 in turned:
        key = t.uid or t.name
        try:
            prio = pc.part_weights(t, lay.s)
            seen = [pr.rate_orientation(t, R, lay.s, prio, with_xsec=False, mask=False, issues=False)["terms"]
                    for R in (R0, R1)]
            _edit().record_template_cached(st, jid, key)        # the slow part (analysis) outside the lock
            with LEARN_LOCK:
                lab = pl.label_orient_edit(st, jid, key, R0, R1, "to", cp, source, note, full=True, seen=seen)
        except (LookupError, ValueError) as ex:
            bad.append(f"{name}: {ex}")
            continue
        out.append(dict(id=lab["id"], part=name, pen_from=lab["pen_from"], pen_to=lab["pen_to"],
                        learnable=lab["learnable"], why=lab.get("why") or ""))
    if not out and not bad:
        return out, None
    n = len(out)
    msg = f"{n} orientation label{'' if n == 1 else 's'} stored ({', '.join(x['part'] for x in out[:6])})" if n else \
        "no orientation label stored"
    flat = [x for x in out if not x["learnable"] and not x["why"]]
    off = [x for x in out if x["why"]]
    if flat:
        msg += f"; {len(flat)} of them change{'s' if len(flat) == 1 else ''} no learnable rule term"
    if off:
        msg += f"; not used for training: {off[0]['part']} - {off[0]['why']}" + (
            f" (+{len(off) - 1})" if len(off) > 1 else "")
    if bad:
        msg += "; not stored: " + "; ".join(bad[:3])
    return out, msg


# ---------- learning (knapsack_learn): labelling, print feedback, training - the Learning view of the menu, apart from
# the step flow. The folder: --learn-dir, else knapsack_learn.default_dir() (KNAPSACK_LEARN_DIR or ~/.knapsack/learning);
# the packing jobs of the app log into the same folder (Settings.learn_log, on by default).
LEARN_DIR = ""                   # --learn-dir
LEARN_LOCK = threading.Lock()    # label appends, training and the active flag
LEARN_MESH: dict = {}            # mesh hash -> trimesh of the stored part (a few, for the pair views)
LEARN_GLB: dict = {}             # (job, part, candidate) -> glb of the pair view
NOTE_CAP = 500


def _learn():
    try:
        return importlib.import_module("knapsack_learn")
    except Exception as ex:
        raise Refused(501, f"learning not available: knapsack_learn could not be loaded ({type(ex).__name__}: {ex})")


def _module(name):
    """an optional module of knapsack, or None when it cannot be loaded (GET /api/config says what is there)"""
    try:
        return importlib.import_module(name)
    except Exception:
        return None


def learn_store():
    pl = _learn()
    return pl.Store(LEARN_DIR or pl.default_dir())


def request_settings(d):
    """Settings of a request (packing, part preview / issue map, log-parts): the client's values, but the learning
    folder is the app's (--learn-dir, else the default; a client never picks one) and the learned multipliers are the
    ones knapsack_learn.learned_weights resolves there for use_learned - so the Parts step shows the orientation the
    packer locks. A learned_weights sent by the client does not count."""
    s = pc.Settings.from_dict({k: v for k, v in (d if isinstance(d, dict) else {}).items()
                               if k not in ("learn_dir", "learned_weights")})
    s.learn_dir = LEARN_DIR
    try:
        s.learned_weights = _learn().learned_weights(s)
    except Exception:                                               # learning not available: the rule book
        s.learned_weights = None
    return s


def _qint(qs, k, default, lo=None, hi=None):
    """an integer query value (clipped to lo / hi where given); a malformed one answers 400"""
    v = qs.get(k, [""])[0]
    try:
        n = int(v) if v != "" else int(default)
    except ValueError:
        raise Refused(400, f"{k}: integer expected")
    n = n if lo is None else max(lo, n)
    return n if hi is None else min(hi, n)


def _job_id(x):
    """a logged job's id (a file name in the learning folder), else '' - never a path"""
    return x if isinstance(x, str) and re.fullmatch(r"[\w-]+", x) else ""


def _lru(d, key, make, keep):
    v = d.get(key)
    if v is None:
        v = d[key] = make()
        while len(d) > keep:
            d.pop(next(iter(d)))
    return v


def _tags(v, allowed):
    return [str(x) for x in (v if isinstance(v, (list, tuple)) else []) if str(x) in allowed][:20]


def learn_status(st):
    """Store.stats() - the counts training uses: decisive orientation pairs (a / b with a learnable difference), pairs
    from print feedback, rated builds (one per job, the newest rating counts; unreadable jobs are skipped), rated /
    flagged runs and layout edits - plus the orientation labels that do not train (equal, both bad), the copies with
    print feedback and the sharing queue (share: configured, waiting, sent)"""
    pl = _learn()
    d = st.stats()
    lab = st.labels()
    d.update(pairs_other=sum(1 for r in lab if r.get("kind") == "orient_pair") - d["pairs_decisive"],
             prints=sum(1 for r in lab if r.get("kind") == "print"),
             orient_edits=sum(1 for r in lab if r.get("kind") == "orient_edit"), orient_terms=list(pl.ORIENT_TERMS),
             build_terms=list(pl.BUILD_TERMS), app_dir=bool(LEARN_DIR))
    try:
        sh = _share().status(st.root)
        d["share"] = {k: sh[k] for k in ("configured", "waiting", "rejected", "sent", "last_sent")}
    except Exception:
        d["share"] = None
    return d


# ---------- sharing with the knapsack team (knapsack_share): opt-in, consent per submission, outbox retried here
SHARE_WAKE = threading.Event()   # set: the outbox worker sends now
SHARE_STOP = threading.Event()   # set: the outbox worker ends (stop_share_worker)
SHARE_POLL = 120.0               # s between the worker's looks at the outbox (due retries)
SHARE_WORKER = None


def _share():
    try:
        return importlib.import_module("knapsack_share")
    except Exception as ex:
        raise Refused(501, f"sharing not available: knapsack_share could not be loaded ({type(ex).__name__}: {ex})")


def share_worker():
    """sends the outbox of the app's learning folder when woken (a new consented submission) and every SHARE_POLL s
    (retries that are due); without a configured collection server it never touches the network"""
    while not SHARE_STOP.is_set():
        SHARE_WAKE.wait(SHARE_POLL)
        SHARE_WAKE.clear()
        if SHARE_STOP.is_set():
            break
        try:
            root = learn_store().root
            if (root / "outbox").exists():
                _share().flush(root, log=print)
        except Exception as ex:                                    # never let the worker die
            print(f"knapsack: sharing worker: {type(ex).__name__}: {ex}")


def start_share_worker():
    global SHARE_WORKER
    SHARE_STOP.clear()
    if SHARE_WORKER is None or not SHARE_WORKER.is_alive():
        SHARE_WORKER = threading.Thread(target=share_worker, daemon=True, name="knapsack-share")
        SHARE_WORKER.start()
    SHARE_WAKE.set()                                               # a start sends what an earlier session queued


def stop_share_worker(timeout=10.0):
    """end the outbox worker (an in-process server that is shut down - tests, the testbench, the flows - so that a
    later server of the same process, with another learning folder, has no worker of the old one sending its outbox)"""
    global SHARE_WORKER
    w, SHARE_WORKER = SHARE_WORKER, None
    SHARE_STOP.set()
    SHARE_WAKE.set()
    if w is not None and w is not threading.current_thread():
        w.join(timeout)


def share_now(st, jobs=None, all_unsent=False, consent=False):
    """queue a submission of the given learning jobs (or of every label not sent yet) - only with the user's consent
    and a configured collection server - and wake the worker. Returns dict(state off | no_consent | queued | nothing |
    error, submission, error)"""
    ks = _share()
    cfg = ks.config(st.root)
    if not cfg["configured"]:
        return dict(state="off", submission=None, error=cfg["error"] or "sharing is not set up on this computer")
    if consent is not True:
        return dict(state="no_consent", submission=None, error="nothing is sent without your consent")
    with LEARN_LOCK:                                               # labels are not appended while the zip is made
        r = ks.share_jobs(st.root, jobs, all_unsent, consent=True, send=False,
                          app=dict(knapsack=VERSION, rulebook=pr.RULEBOOK_VERSION))
    if r["state"] == "queued":
        SHARE_WAKE.set()
    return r


def remember_learning_job(summary):
    """summary.learning_job also into the job's _report.json: a run restored after a restart of the app (--work) can
    still be rated / flagged"""
    jid, f = summary.get("learning_job"), (summary.get("files") or {}).get("json")
    if not jid or not f:
        return
    try:
        d = json.loads(Path(f).read_text())
        if d.get("learning_job") != jid:
            d["learning_job"] = jid
            Path(f).write_text(json.dumps(d, indent=1, default=float))
    except (OSError, ValueError):
        pass


def learning_job(job, pl, st):
    """the learning record of a finished app job: summary.learning_job when it is in the app's learning folder, else
    the job is logged now from its placement (packed with learning off, or into another folder); None when the job
    is no longer in memory. Call with LEARN_LOCK held."""
    s = job["summary"]
    jid = s.get("learning_job")
    if jid and st.job(jid) is not None:
        return jid
    if "placed" not in job or not job.get("templates") or job.get("settings") is None:
        return None
    settings = copy.copy(job["settings"])
    settings.learn_dir = str(st.root)
    base = job.get("edit_base")                                    # a saved edit: the record is the packed layout
    s_log, placed = (base["summary"], base["placed"]) if base and s.get("manual_edits") else (s, job["placed"])
    jid = pl.log_job(s_log, placed, job["templates"], settings, name=job["name"], log=job["log"].append)
    if jid:
        s["learning_job"] = jid
        remember_learning_job(s)
    return jid


def learn_pair_json(st, p, cache):
    """a pair of next_pairs with what the view shows: the part's weights, the rule-book contributions w x term of both
    orientations (largest first), its classes and size"""
    rec = cache.get(p["job"]) or cache.setdefault(p["job"], st.job(p["job"]) or {})
    part = next((q for q in rec.get("parts", []) if q["key"] == p["part"]), {})
    w = part.get("weights") or {}

    def contrib(terms):
        rows = [(k, round(float(w.get(k, 0.0)) * float(v), 4), float(v), float(w.get(k, 0.0))) for k, v in (terms or {}).items()]
        return [r for r in sorted(rows, key=lambda r: -r[1]) if r[1] > 0.004]
    return dict(job=p["job"], part=p["part"], name=p["name"], mesh=p["mesh"], ia=p["ia"], ib=p["ib"],
                pen_a=p["pen_a"], pen_b=p["pen_b"], contrib_a=contrib(p["terms_a"]), contrib_b=contrib(p["terms_b"]),
                classes=part.get("classes") or [], dims=part.get("dims") or [], job_name=rec.get("name", ""),
                job_time=rec.get("time"), rejected_a=p["ia"] >= _learn().RESERVE_I, rejected_b=p["ib"] >= _learn().RESERVE_I)


def learn_view_glb(st, job, key, i):
    """the stored part mesh in candidate orientation i of a logged job, centred on the floor (as the part preview)"""
    rec = st.job(job)
    part = next((q for q in (rec or {}).get("parts", []) if q["key"] == key), None)
    cand = next((c for c in (part or {}).get("candidates", []) if int(c["i"]) == i), None)
    if cand is None:
        return None, None
    f = st.mesh_path(part["mesh"])
    if f is None:
        return None, None
    mesh = _lru(LEARN_MESH, part["mesh"], lambda: trimesh.load(str(f), file_type="stl", force="mesh"), 4)
    mm = mesh.copy(); T = np.eye(4); T[:3, :3] = np.asarray(cand["R"], float); mm.apply_transform(T)
    mm.apply_translation(-np.array([*(mm.bounds[0][:2] + mm.bounds[1][:2]) / 2, mm.bounds[0][2]]))
    data = glb_bytes(mm, (143, 163, 191, 255))
    return data, [round(float(x), 1) for x in mm.extents]


def learn_job_json(st, jid):
    """a logged job for the print feedback: parts with their copies (number, orientation, position) and the feedback
    given so far (newest per copy, newest build rating)"""
    rec = st.job(jid)
    if rec is None:
        return None
    prints, build = {}, None
    for r in st.labels():
        if r.get("job") != jid:
            continue
        if r.get("kind") == "print":
            prints.setdefault(r["part"], {})[str(r["copy"])] = {k: r.get(k) for k in ("ok", "defects", "note", "time")}
        elif r.get("kind") == "build":
            build = {k: r.get(k) for k in ("rating", "defects", "note", "time")}
    parts = []
    for p in rec.get("parts", []):
        pen = {c["i"]: c.get("pen") for c in p.get("candidates", [])}
        parts.append(dict(key=p["key"], name=p["name"], qty=p.get("qty"), classes=p.get("classes") or [], dims=p.get("dims"),
                          copies=[dict(c, pen=pen.get(c["i"])) for c in p.get("copies", [])], feedback=prints.get(p["key"], {})))
    return dict(id=rec["id"], name=rec.get("name", ""), time=rec.get("time"), settings=rec.get("settings") or {},
                build={k: v for k, v in (rec.get("build") or {}).items() if k != "jumps"}, learned=rec.get("learned"),
                parts=parts, feedback_build=build)


# ---------- layout editor (knapsack_edit): manual moves after packing in the Result step, and the training box of the
# Learning view. Moves are always relative to the packed layout (undo / redo / reset are the client's list); every
# request validates the whole list with the checks of the final check.
LEARN_EDIT: dict = {}            # (learning folder, job id) -> EditLayout of its training box (a few)


def _edit():
    try:
        return importlib.import_module("knapsack_edit")
    except Exception as ex:
        raise Refused(501, f"layout editor not available: knapsack_edit could not be loaded ({type(ex).__name__}: {ex})")


def _moves(d):
    try:
        return _edit().clean_moves(d.get("moves"))
    except ValueError as ex:
        raise Refused(400, str(ex))


def job_layout(job):
    """the EditLayout of a finished app job (404 no result, 409 still running, 410 no longer in memory)"""
    if job is None or not job.get("summary"):
        raise Refused(404, "no result")
    if job.get("status") != "done":
        raise Refused(409, "the job is not finished")
    try:
        return _edit().layout_of(job)
    except LookupError as ex:
        raise Refused(410, str(ex))


def checked(lay, moves):
    """EditLayout.validate; a move the layout cannot apply (an unknown part) answers 400"""
    try:
        return lay.validate(moves)
    except ValueError as ex:
        raise Refused(400, str(ex))


def job_audit(job):
    """knapsack_audit rows of the job's saved layout, run once and kept (dropped by edit_save): the build report and the
    part reports share them. None when the audit cannot run (each report then says why)."""
    if "audit_rows" not in job:
        try:
            kr = importlib.import_module("knapsack_report")
            job["audit_rows"] = kr.audit_rows(job["summary"], job["placed"], job["unplaced"], job["templates"],
                                              job["settings"])
        except Exception:
            job["log"].append(traceback.format_exc())
            job["audit_rows"] = None
    return job["audit_rows"]


def edit_validate(job, moves):
    """validate the layout after the moves; an invalid draft blocks the exports until it is valid again, saved, or
    the editor closes (edit_close)"""
    res = checked(job_layout(job), moves)
    job["edit_block"] = list(res["invalid"]) if not res["ok"] else None
    return res


def result_adjustment(job, res, d):
    """the 'adjust' of a validation of the Result step's editor (note_adjustment): recorded only when the job is in
    the learning store (logged_job, as the save's label); None otherwise"""
    try:
        st = learn_store()
        return note_adjustment(st, job_layout(job), res, logged_job(job, st), "result", d, job["log"].append)
    except Exception as ex:                                       # learning not available: the editor goes on
        job["log"].append(f"knapsack: adjustment not recorded ({type(ex).__name__}: {ex})")
        return None


def edit_close(job):
    """the editor of the Result step closed (Close, another result, the page left or loaded again): its unsaved draft
    is dropped, so an invalid draft no longer blocks the exports of the saved layout"""
    if job is None or not job.get("summary"):
        raise Refused(404, "no result")
    job["edit_block"] = None
    return dict(ok=True)


# ---------- every adjustment in an editor as a lesson (the owner's request of 2026-12-03: "learn from every adjustment
# made in the sand box"; knapsack_learn.adjustment_plan / record_adjustment). A validation of the training box or of
# the Result step's editor whose layout is valid and differs from its session's last recorded one becomes a step of
# the session's trail: planned here (cheap), recorded by one worker thread - the rating of a turn beyond a Z spin, the
# slow part, never holds up the editor. A failure only reaches the job's log (the training box: the console).
ADJ_AUTO: dict = {}              # (learning folder, editor, job) -> [session id, last use]: requests without a session
ADJ_IDLE = 1800.0                # s: such a derived session ends after this long without a validation
ADJ_QUEUE_MAX = 64               # steps waiting for the worker; past this a step is not recorded (the editor goes on)
ADJ_QUEUE: queue.Queue = queue.Queue()
ADJ_LOCK = threading.Lock()
ADJ_WORKER = None


def logged_job(job, st):
    """the learning record of an app job when it is in the app's learning folder (summary.learning_job: packed with
    its learn log on, or logged since by a rating), else None - what the Result step's save labels and its
    adjustments are recorded into; nothing is logged here. The check that the record exists is kept per job."""
    jid = _job_id((job.get("summary") or {}).get("learning_job"))
    if not jid:
        return None
    key = (str(st.root), jid)
    if job.get("learn_rec") != key:
        if st.job(jid) is None:
            return None
        job["learn_rec"] = key
    return jid


def adjust_session(sid, st, source, jid):
    """the editor session of a validation: the client's (one per editor opening, web/editor.js), else one derived per
    learning folder, editor and job that ends after ADJ_IDLE s without a validation"""
    if isinstance(sid, str) and re.fullmatch(r"[\w-]{1,64}", sid):
        return sid
    key, now = (str(st.root), source, jid), time.time()
    with ADJ_LOCK:
        e = ADJ_AUTO.get(key)
        if e is None or now - e[1] > ADJ_IDLE:
            e = ADJ_AUTO[key] = [f"auto-{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}", now]
            while len(ADJ_AUTO) > 64:
                ADJ_AUTO.pop(next(iter(ADJ_AUTO)))
        e[1] = now
        return e[0]


def note_adjustment(st, lay, res, jid, source, d, log):
    """after a validation (res) of an editor: the step of its session planned (knapsack_learn.adjustment_plan) and
    queued for the worker. Returns the response's 'adjust' - dict(session, steps = the adjustments recorded in the
    session, capped) - or None when nothing is recorded (no learning job, a learning module without trails). Never
    raises: a failure goes to log."""
    if not jid:
        return None
    try:
        pl = _learn()
        if not hasattr(pl, "adjustment_plan"):
            return None
        sid = adjust_session(d.get("session"), st, source, jid)
        if not res.get("ok") or ADJ_QUEUE.qsize() >= ADJ_QUEUE_MAX:          # an invalid layout teaches nothing
            return pl.adjustment_info(st, sid) or dict(session=sid, steps=0, capped=False)
        num = lambda v: v if isinstance(v, int) and not isinstance(v, bool) else None
        # seq: the client's request number; resets: its count of resets (the step after one starts a new segment)
        plan, info = pl.adjustment_plan(st, jid, source, sid, res.get("moves") or [], num(d.get("seq")),
                                        num(d.get("resets")))
        if plan is not None:
            ADJ_QUEUE.put((st, lay, plan, (res.get("summary") or {}).get("objective"), log))
            start_adjust_worker()
        return info
    except Exception as ex:                                       # learning must never break the editor
        log(f"knapsack: adjustment not recorded ({type(ex).__name__}: {ex})")
        return None


def turn_move(plan):
    """the move of an adjustment step that may turn a part beyond a Z spin (an orientation, or a turn about X / Y):
    the last such one among the step's moves (add, then move) - a turn that collides is recorded only together with
    the shift that frees the part. None for a step without a move of its own (step 0: the opening layout)"""
    if not isinstance(plan.get("move"), dict):
        return None
    for m in reversed(list(plan.get("add") or []) + [plan["move"]]):
        if m.get("op") == "orient" or (m.get("op") == "rotate" and m.get("axis") in ("x", "y")):
            return m
    return None


def record_step(st, lay, plan, objective, log):
    """the worker's part of an adjustment step: a turn beyond a Z spin rated as an orientation label rates it (the
    stored mesh, the rule book; the terms the editor showed for the L1 check), then the step appended. A turn that
    cannot be rated is logged and the step recorded without it (a step lost would leave the trail unrebuildable)"""
    pl = _learn()
    turn, m = None, turn_move(plan)
    if m is not None and hasattr(lay, "turn_between"):
        try:
            tr = lay.turn_between(plan["prev"], plan["moves"], m["part"])     # None: no turn beyond a Z spin
            if tr is not None:
                _edit().record_template_cached(st, plan["job"], tr["key"])   # the analysis outside the lock
                turn = pl.adjustment_turn(st, plan["job"], tr["key"], tr["R_from"], tr["R_to"], tr["copy"], tr["seen"])
        except Exception as ex:
            log(f"knapsack: the turn of {m['part']} not rated for learning ({type(ex).__name__}: {ex})")
    with LEARN_LOCK:
        pl.record_adjustment(st, plan, objective, turn)


def adjust_worker():
    while True:
        item = ADJ_QUEUE.get()
        try:
            record_step(*item)
        except Exception as ex:                                   # never let the worker die
            try:
                item[-1](f"knapsack: adjustment not recorded ({type(ex).__name__}: {ex})")
            except Exception:
                pass
            try:                                                  # the session's next step stores its whole moves
                _learn().adjustment_lost(item[0], item[2]["session"])
            except Exception:
                pass
        finally:
            ADJ_QUEUE.task_done()


def start_adjust_worker():
    global ADJ_WORKER
    with ADJ_LOCK:
        if ADJ_WORKER is None or not ADJ_WORKER.is_alive():
            ADJ_WORKER = threading.Thread(target=adjust_worker, daemon=True, name="knapsack-adjust")
            ADJ_WORKER.start()


def wait_adjustments(timeout=5.0):
    """wait until the queued adjustment steps are recorded (a save writes its layout_edit after them, so the order of
    labels.jsonl is the order things happened in; tests). False when they are not after timeout s."""
    end = time.time() + timeout
    with ADJ_QUEUE.all_tasks_done:
        while ADJ_QUEUE.unfinished_tasks:
            rem = end - time.time()
            if rem <= 0:
                return False
            ADJ_QUEUE.all_tasks_done.wait(rem)
    return True


def edit_save(job, moves, note="", orient_labels=True):
    """write the layout after the moves as the job's result: the viewer GLB, the CSV / JSON report with
    summary.manual_edits now; STEP / 3MF / PNG / PDF are made again from it when their download is pressed. No moves:
    the packed layout and its summary again. Refused (409) while a part is invalid. A layout_edit label (edited >
    packed, knapsack_learn.label_layout_edit, source 'result') is stored when the learning module has it and the job
    is logged; a reset after a saved edit stores one without moves, which withdraws the earlier (only the newest edit
    of a run counts). Each part turned beyond a Z spin also gives an orientation label (orient_edit_labels: 'the
    edited orientation prints better') unless orient_labels is false. The label is written after the session's
    adjustment steps still queued (wait_adjustments). Returns (http code, response)."""
    lay = job_layout(job)
    had_edit = bool(job["summary"].get("manual_edits"))
    with job["export_lock"]:
        res = checked(lay, moves)
        if not res["ok"]:
            job["edit_block"] = list(res["invalid"])
            return 409, dict(error="the layout has invalid parts: " + ", ".join(res["invalid"][:6]) + " - move them "
                             "back or reset before saving", invalid=res["invalid"], parts=res["parts"])
        base = job["edit_base"]
        if moves:
            S, placed, _ = lay.build(moves, final=True)
            trapped = S.pop("_trapped", None)
            if trapped:
                return 409, dict(error="the final check finds parts that cannot be taken out: "
                                 + ", ".join(f"{a} / {b}" for a, b in trapped[:4]) + " (P-NEST)", invalid=[a for a, _ in trapped])
        else:                                                     # reset: the packed layout and its own summary
            S, placed = json.loads(json.dumps(clean(base["summary"]), default=float)), list(base["placed"])
            S.pop("manual_edits", None)
        out = Path(job["out"])
        files = dict(job["summary"].get("files") or {})
        keep = out.parent / (out.stem + "_packed_report.json")
        if moves and not keep.exists() and files.get("json") and Path(files["json"]).exists() \
                and not job["summary"].get("manual_edits"):
            shutil.copyfile(files["json"], keep)                  # the packer's report, once, before the first edit
        for k in ("step", "3mf", "png") + REPORT_KINDS:          # made again from the edited layout when pressed
            f = files.pop(k, None)
            if f:
                Path(f).unlink(missing_ok=True)
        job.pop("audit_rows", None)                               # the audit of the packed layout no longer applies
        log = lambda m: job["log"].append(m)
        new = pc.write_outputs(placed, lay.unplaced, job["templates"], job["settings"], out, S, job["mesh_in_step"],
                               preview=False, log=log, formats=())
        if keep.exists():
            new["packed_json"] = str(keep)
        S["files"] = new
        for k in ("colors", "templates", "learning_job", "timing"):    # what run_job / pack added stays
            if k in job["summary"] and k not in S:
                S[k] = job["summary"][k]
        job["placed"] = placed
        job["summary"] = json.loads(json.dumps(clean(S), default=float))
        job["edit_block"] = None
        job["log"].append(f"knapsack: layout edited by hand - {len(moves)} moves, J {S['objective']['J']}, "
                          f"height {S['used_height_mm']:.1f} mm" if moves else "knapsack: the packed layout restored")
    label, label_note, olab, onote = None, None, [], None
    if moves or had_edit:
        try:
            pl = _learn()
            st = learn_store()
            jid = logged_job(job, st)
            if not hasattr(pl, "label_layout_edit"):
                label_note = "not stored as a learning example: this knapsack_learn has no label_layout_edit"
            elif jid:
                orig = lay.label_layout([])
                wait_adjustments(2.0)                             # the session's steps first: the save is newer
                with LEARN_LOCK:
                    label = pl.label_layout_edit(st, jid, orig, lay.label_layout(moves, S) if moves else orig, moves,
                                                 str(note or "")[:NOTE_CAP], source="result")
                # the parts turned beyond a Z spin: an orientation label each (the edited orientation is better)
                olab, onote = orient_edit_labels(pl, st, jid, lay, moves, "result", str(note or "")[:NOTE_CAP],
                                                 store=orient_labels)
                if onote:
                    job["log"].append(f"knapsack: {onote}")
            else:
                label_note = "not stored as a learning example: the job is not in the learning data"
        except Refused as ex:
            label_note = str(ex)
        except Exception as ex:                                   # the saved layout stands; the label is optional
            label_note = f"learning example not stored ({type(ex).__name__}: {ex})"
    return 200, dict(ok=True, summary=job["summary"], label=label, label_note=label_note, orient_labels=olab,
                     orient_note=onote)


def training_box(jid):
    """the EditLayout of a logged learning job (training box), kept for the last two opened"""
    st = learn_store()
    key = (str(st.root), jid)
    lay = LEARN_EDIT.get(key)
    if lay is None:
        try:
            lay = _edit().training_layout(st, jid)
        except LookupError as ex:
            raise Refused(404, str(ex))
        _lru(LEARN_EDIT, key, lambda: lay, 2)
    return lay


def training_json(jid, lay):
    """GET /api/learn/job/<id>/layout: the logged layout, the validation of the unedited layout and its summary"""
    rec, s = lay.record, lay.s
    res = lay.validate([])
    cols = pc.template_colors(lay.templates)
    return dict(res, job=jid, name=rec.get("name", ""), time=rec.get("time"), box=list(s.box),
                walls=dict(xy=s.wall_xy, floor=s.wall_z, top=s.wall_top), settings=rec.get("settings") or {},
                templates=[dict(key=t.uid or t.name, name=t.name, color=hex_color(cols[id(t)])) for t in lay.templates],
                glb=f"/api/learn/job/{jid}/layout.glb", label_available=hasattr(_learn(), "label_layout_edit"))


class Refused(Exception):
    """a request answered with an HTTP error code (bad Host / origin, body too large ...) instead of a 500"""
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


class Handler(BaseHTTPRequestHandler):
    server_version = f"knapsack/{VERSION}"

    def log_message(self, fmt, *args):
        pass

    # ---------- helpers
    def _json(self, obj, code=200):
        body = json.dumps(clean(obj), default=float).encode()
        self._send(body, "application/json", code)

    def _send(self, body, ctype, code=200, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path, download_name=None):
        if not path.exists() or not path.is_file():
            return self._json({"error": "not found"}, 404)
        data = path.read_bytes()
        hd = {"Content-Disposition": f'attachment; filename="{download_name}"'} if download_name else None
        self._send(data, mimetypes.guess_type(str(path))[0] or "application/octet-stream", 200, hd)

    def _length(self, cap):
        """Content-Length of the request body: 400 if it is not a number >= 0, 413 above cap (the body is not read)"""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise Refused(400, "bad Content-Length")
        if n < 0:
            raise Refused(400, "bad Content-Length")
        if n > cap:
            raise Refused(413, f"request body too large ({n / 1e6:.0f} MB, at most {cap / 1e6:.0f} MB)")
        return n

    def _body(self):
        n = self._length(JSON_CAP)
        data = self.rfile.read(n) if n else b""
        if len(data) < n:
            raise Refused(400, "request body ended early")
        return data

    def _save_body(self, path: Path):
        """the request body (an uploaded file) to path, in chunks"""
        n = self._length(UPLOAD_CAP)
        with open(path, "wb") as fh:
            while n > 0:
                chunk = self.rfile.read(min(n, 1 << 20))
                if not chunk:
                    raise Refused(400, "upload ended early")
                fh.write(chunk)
                n -= len(chunk)

    def _jbody(self):
        try:
            d = json.loads(self._body() or b"{}")
        except ValueError as ex:
            raise Refused(400, f"bad JSON: {ex}")
        if not isinstance(d, dict):
            raise Refused(400, "JSON object expected")
        return d

    def _check_origin(self, write):
        """DNS rebinding: the Host must be this server (127.0.0.1 / localhost:<port>, or the --host address; any IP when
        bound to all interfaces). Cross-site requests: a POST / DELETE needs the X-Knapsack header or a non-simple
        Content-Type, and its Origin, if any, must be this server."""
        host = (self.headers.get("Host") or "").strip().lower()
        m = re.fullmatch(r"(\[[0-9a-f:.]+\]|[^:\[\]]+)(?::(\d+))?", host)
        bound, port = self.server.server_address[:2]
        name, hport = (m.group(1), int(m.group(2) or 80)) if m else ("", -1)
        ok = name in ("127.0.0.1", "localhost", str(bound).lower())
        if not ok and str(bound) in ("", "0.0.0.0"):
            try:
                ok = ipaddress.ip_address(name.strip("[]")).version == 4
            except ValueError:
                pass
        if not ok or hport != port:
            raise Refused(403, f"unknown host {host!r}: open knapsack at http://127.0.0.1:{port}/")
        if not write:
            return
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if self.headers.get(CLIENT_HEADER) != "1" and ctype in SIMPLE_TYPES:
            raise Refused(403, f"a {self.command} request needs the header {CLIENT_HEADER}: 1")
        origin = self.headers.get("Origin")
        if origin is not None and origin.lower() != "http://" + host:
            raise Refused(403, f"requests from {origin} are not accepted")

    def _guard(self, fn, write=False):
        """a failing request answers with a JSON error instead of a dropped connection"""
        try:
            self._check_origin(write)
            return fn()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Refused as ex:
            self.close_connection = True                 # an unread request body must not be taken for the next request
            try:
                self._json({"error": str(ex)}, ex.code)
            except Exception:
                pass
        except Exception as ex:
            traceback.print_exc()
            try:
                self._json({"error": f"{type(ex).__name__}: {ex}"}, 500)
            except Exception:
                pass

    def do_GET(self):
        self._guard(self._get)

    def do_POST(self):
        self._guard(self._post, write=True)

    def do_DELETE(self):
        self._guard(self._delete, write=True)

    # ---------- routes
    def _get(self):
        u = urlparse(self.path); p = u.path; qs = parse_qs(u.query)
        if p in ("/", "/index.html"):
            return self._file(WEB / "index.html")
        if p.startswith("/web/"):
            f = (WEB / unquote(p[5:])).resolve()
            if WEB.resolve() in f.parents:
                return self._file(f)
            return self._json({"error": "forbidden"}, 403)
        if p == "/api/config":
            return self._json(dict(app="knapsack", version=VERSION, date=getattr(pc, "__date__", None), busy=bool(STATE.busy), job=STATE.busy, presets=pc.BOX_PRESETS,
                                   priorities=pc.PRIORITY_LABELS, orient_rules=pc.ORIENT_RULES, rules=pc.HP_RULES,
                                   goals=pc.GOAL_LABELS, emphasis_presets=pc.EMPHASIS_PRESETS,
                                   defaults=dataclasses.asdict(pc.Settings()), work=str(STATE.work),
                                   rulebook=pr.rulebook_json(), settings_groups=SETTINGS_GROUPS,
                                   face_role_colors=FACE_ROLE_COLORS, face_role_labels=FACE_ROLE_LABELS,
                                   floor_modes=FLOOR_MODES,
                                   run_times=RUN_TIMES, frames=FRAMES, upload_cap=UPLOAD_CAP,
                                   pdf=importlib.util.find_spec("knapsack_report") is not None,
                                   parts_report=importlib.util.find_spec("knapsack_report") is not None,
                                   learn=importlib.util.find_spec("knapsack_learn") is not None,
                                   edit=importlib.util.find_spec("knapsack_edit") is not None,
                                   nesting_check=hasattr(pc, "detangle_ok"),
                                   rate=hasattr(pr, "rate_orientation"),       # the rate endpoints (knapsack 6)
                                   edit_ops=["move", "rotate", "orient"] if hasattr(_module("knapsack_edit"), "ROT_AX")
                                   else ["move", "rotate"],
                                   orient_edit=hasattr(_module("knapsack_learn"), "label_orient_edit")))
        if p == "/api/parts":
            return self._json([STATE.part_json(STATE.parts[u_]) for u_ in STATE.order])
        m = re.match(r"^/api/part/([\w-]+)/mesh\.glb$", p)
        if m:
            t = STATE.parts.get(m.group(1))
            if t is None:
                return self._json({"error": "unknown part"}, 404)
            data = STATE.glb.get(t.uid)
            if data is None:
                data = STATE.glb[t.uid] = glb_bytes(t.mesh)
            return self._send(data, "model/gltf-binary", 200, {"X-Faces": str(len(t.mesh.faces))})
        m = re.match(r"^/api/part/([\w-]+)/glb$", p)
        if m:
            return self._part_preview(m.group(1), qs)
        m = re.match(r"^/api/part/([\w-]+)/issues$", p)
        if m:
            return self._part_issues(m.group(1), qs)
        m = re.match(r"^/api/part/([\w-]+)/rate$", p)
        if m:
            return self._part_rate(m.group(1), qs)
        m = re.match(r"^/api/job/([\w-]+)/rate$", p)
        if m:
            return self._job_rate(m.group(1), qs)
        if p == "/api/jobs/latest":
            done = [(k, j) for k, j in STATE.jobs.items() if j.get("status") == "done" and j.get("summary")]
            if not done:
                return self._json(dict(id=None, summary=None))
            k, j = max(done, key=lambda kj: kj[1]["t0"])
            return self._json(dict(id=k, summary=j["summary"], frames=len(j["frames"])))
        m = re.match(r"^/api/job/([\w-]+)$", p)
        if m:
            job = STATE.jobs.get(m.group(1))
            if job is None:
                return self._json({"error": "unknown job"}, 404)
            since = _qint(qs, "since", 0, lo=0)                    # log lines are numbered from the job's start
            with job["flock"]:
                log0, lines = job["log0"], job["log"][max(0, since - job["log0"]):]
                log_len = log0 + len(job["log"])
            if since < log0:
                lines.insert(0, f"... ({log0 - since} earlier log lines dropped)")
            return self._json(dict(id=m.group(1), status=job["status"], progress=job.get("progress"), t_start=job["t0"],
                                   log=lines, log_len=log_len, summary=job.get("summary"),
                                   error=job.get("error"), elapsed=round(time.time() - job["t0"], 1), name=job["name"],
                                   templates=job["tmeta"], frames=job["fseq"], frames_supported=FRAMES))
        m = re.match(r"^/api/job/([\w-]+)/flag$", p)
        if m:                                                # the run's last rating this session (web/feedback.js)
            job = STATE.jobs.get(m.group(1))
            if job is None:
                return self._json({"error": "unknown job"}, 404)
            return self._json(dict(flag=job.get("flag")))
        m = re.match(r"^/api/job/([\w-]+)/frames$", p)
        if m:
            return self._frames(m.group(1), qs)
        m = re.match(r"^/api/job/([\w-]+)/geom/([^/]+)\.glb$", p)
        if m:
            job = STATE.jobs.get(m.group(1)); key = unquote(m.group(2))
            if job is None:
                return self._json({"error": "unknown job"}, 404)
            t = job["tmap"].get(key)
            if t is None:                    # e.g. the small-parts cage while the job runs: known when it is done
                return self._json({"error": f"unknown template {key}"}, 404)
            data = job["geom"].get(key)
            if data is None:
                data = job["geom"][key] = glb_bytes(t.mesh)
            return self._send(data, "model/gltf-binary")
        m = re.match(r"^/api/job/([\w-]+)/file/(\w+)$", p)
        if m:
            job = STATE.jobs.get(m.group(1))
            if job is None or not job.get("summary"):
                return self._json({"error": "no result"}, 404)
            f = job["summary"].get("files", {}).get(m.group(2))
            if not f:
                return self._json({"error": "no such file"}, 404)
            if job.get("edit_block") and m.group(2) != "glb":     # as _export: the 3D view keeps its file
                return self._json({"error": "download blocked: the edited layout has invalid parts ("
                                            + ", ".join(job["edit_block"][:6]) + ") - move them back or reset"}, 409)
            return self._file(Path(f), None if m.group(2) == "glb" else Path(f).name)
        if p.startswith("/api/learn/"):
            return self._learn_get(p[len("/api/learn/"):], qs)
        if p == "/api/share/status":
            return self._share_status()
        return self._json({"error": "not found"}, 404)

    # ---------- learning view (menu > Learning)
    def _learn_get(self, p, qs):
        """GET /api/learn/status | next?n=&job= | view.glb?job=&part=&i= | rate?job=&part=&R=|i= | part.glb?job=&part=
        | jobs | job/<id> | export.zip"""
        pl, st = _learn(), learn_store()
        q = lambda k, d="": qs.get(k, [d])[0]
        if p == "status":
            return self._json(learn_status(st))
        if p in ("rate", "part.glb"):
            return self._learn_rate(st, qs, glb=p == "part.glb")
        if p == "next":
            n = _qint(qs, "n", 8, lo=1, hi=50)
            cache = {}
            pairs = [learn_pair_json(st, x, cache) for x in pl.next_pairs(st, n, job=q("job") or None)]
            return self._json(dict(pairs=pairs))
        if p == "view.glb":
            try:
                i = int(q("i"))
            except ValueError:
                return self._json({"error": "candidate index i expected"}, 400)
            if not _job_id(q("job")):                              # a file name in the learning folder, never a path
                return self._json({"error": "unknown job"}, 404)
            key = (q("job"), q("part"), i)
            hit = LEARN_GLB.get(key)
            if hit is None:
                hit = learn_view_glb(st, *key)
                if hit[0] is None:
                    return self._json({"error": "unknown job, part or orientation (or its mesh is not stored)"}, 404)
                _lru(LEARN_GLB, key, lambda: hit, 12)
            return self._send(hit[0], "model/gltf-binary", 200, {"X-Extents": json.dumps(hit[1])})
        if p == "jobs":
            per = {}
            for r in st.labels():
                if r.get("kind") in ("print", "build", "run_flag"):
                    e = per.setdefault(r.get("job"), dict(prints=set(), rating=None, flag=None))
                    if r["kind"] == "print":
                        e["prints"].add((r.get("part"), r.get("copy")))
                    elif r["kind"] == "build":
                        e["rating"] = r.get("rating")
                    else:                                          # the newest rating / flag of the Result step
                        e["flag"] = dict(rating=r.get("rating"), reasons=r.get("reasons") or [], time=r.get("time"))
            out = []
            for j in reversed(st.jobs()):                          # newest first (the ids start with the time)
                e = per.get(j["id"], {})
                out.append(dict(j, feedback=len(e.get("prints", ())), rating=e.get("rating"), flag=e.get("flag")))
            return self._json(dict(jobs=out, dir=str(st.root)))
        m = re.match(r"^job/([\w-]+)$", p)
        if m:
            d = learn_job_json(st, m.group(1))
            return self._json(d) if d else self._json({"error": "unknown job"}, 404)
        m = re.match(r"^job/([\w-]+)/layout(\.glb)?$", p)        # the training box (knapsack_edit.training_layout)
        if m:
            lay = training_box(m.group(1))
            if m.group(2):
                if getattr(lay, "glb", None) is None:
                    lay.glb = _edit().layout_glb(lay)
                return self._send(lay.glb, "model/gltf-binary")
            return self._json(training_json(m.group(1), lay))
        if p == "export.zip":
            path = STATE.work / "learning_export.zip"
            with LEARN_LOCK:
                pl.export_zip(st, path)
            return self._file(path, f"knapsack_learning_{time.strftime('%Y%m%d_%H%M')}.zip")
        return self._json({"error": "not found"}, 404)

    def _learn_rate(self, st, qs, glb=False):
        """GET /api/learn/rate?job=&part=&R=<9 numbers>|i=<candidate>&mask=&xsec= -> the rating of a logged part (part:
        its key, or a copy name of the training box) in rotation R, else candidate i's, else the copy's, else the
        first candidate's - on the template of the training box and of the orientation labels (the stored mesh, the
        record's rules and settings, the rule book; knapsack_edit.record_template_cached). logged: the record's own
        penalty of candidate i (the packer's on the original file - shown as such, never mixed with the rating).
        GET /api/learn/part.glb?job=&part= -> that template's mesh in part coordinates (the face order of the mask)."""
        t0 = time.perf_counter()
        jid, name = _job_id(qs.get("job", [""])[0]), qs.get("part", [""])[0]
        if not jid:
            return self._json({"error": "unknown job"}, 404)
        try:
            t, s, rec, part, cp = _edit().record_template_cached(st, jid, name)
        except LookupError as ex:
            return self._json({"error": str(ex)}, 404)
        if glb:
            data = glb_bytes(t.mesh)
            return self._send(data, "model/gltf-binary", 200, {"X-Faces": str(len(t.mesh.faces))})
        R, logged, i = rot_query(qs), None, None
        cands = {int(c["i"]): c for c in part.get("candidates") or [] if isinstance(c, dict) and c.get("R") is not None}
        if qs.get("i", [""])[0] != "":
            i = _qint(qs, "i", 0)
            if i not in cands:
                return self._json({"error": f"no candidate {i} of {part.get('name')}"}, 404)
            logged = dict(pen=cands[i].get("pen"), terms=cands[i].get("terms"))
            R = pr.nearest_rotation(cands[i]["R"]) if R is None else R
        if R is None and cp is not None:
            c = next((x for x in part.get("copies") or [] if int(x.get("copy", -1)) == cp), {})
            R = pr.nearest_rotation(c["R"]) if c.get("R") is not None else None
        if R is None:
            R = t.orients[0] if t.orients else np.eye(3)
        d = rate_json(t, R, s, qs, lock=t.pen_lock, t0=t0)
        d.update(job=jid, part=part["key"], name=part.get("name"), copy=cp, i=i, logged=logged)
        return self._json(d)

    def _learn_post(self, p):
        """POST /api/learn/label | orient-edit | log-parts | print | build | train | activate (JSON bodies, see
        web/learn.js)"""
        pl, st = _learn(), learn_store()
        d = self._jbody()
        note = str(d.get("note") or "")[:NOTE_CAP]
        if p == "label":
            pair = d.get("pair") if isinstance(d.get("pair"), dict) else {}
            try:
                pair = dict(job=str(pair["job"]), part=str(pair["part"]), ia=int(pair["ia"]), ib=int(pair["ib"]))
            except (KeyError, TypeError, ValueError):
                return self._json({"error": "pair {job, part, ia, ib} expected"}, 400)
            if not _job_id(pair["job"]):
                return self._json({"error": "unknown job"}, 404)
            try:
                with LEARN_LOCK:
                    lid = pl.label_pair(st, pair, str(d.get("winner")), note, _tags(d.get("defects"), pl.DEFECTS))
            except (ValueError, KeyError) as ex:
                return self._json({"error": f"label not stored: {ex}"}, 400)
            return self._json(dict(ok=True, id=lid, status=learn_status(st)))
        if p == "orient-edit":                          # "this orientation is better": the Label tab's turned part
            jid = _job_id(d.get("job"))
            if not jid or st.job(jid) is None:
                return self._json({"error": "unknown job"}, 404)
            if not hasattr(pl, "label_orient_edit"):
                return self._json({"error": "not stored: this knapsack_learn has no label_orient_edit"}, 501)
            part = d.get("part") if isinstance(d.get("part"), str) else ""
            try:
                _edit().record_template_cached(st, jid, part)  # the analysis outside the lock
                with LEARN_LOCK:                                # terms in the body are never read: both rated here
                    lab = pl.label_orient_edit(st, jid, part, d.get("R_from"), d.get("R_to"),
                                               str(d.get("winner") or "to"), d.get("copy"), "label", note,
                                               _tags(d.get("defects"), pl.DEFECTS), full=True)
            except LookupError as ex:
                return self._json({"error": str(ex)}, 404)
            except ValueError as ex:
                return self._json({"error": f"label not stored: {ex}"}, 400)
            return self._json(dict(ok=True, id=lab["id"], label={k: lab[k] for k in (
                "part", "copy", "winner", "source", "pen_from", "pen_to", "d", "learnable", "R_from", "R_to")},
                                   status=learn_status(st)))
        if p == "log-parts":
            settings = request_settings(d.get("settings"))
            uids = d.get("uids") if isinstance(d.get("uids"), list) else list(STATE.order)
            with STATE.preview_lock:                                # a preview sets a part's rules for a moment
                ts = [pc.clone_template(STATE.parts[u], share=False) for u in uids if isinstance(u, str) and u in STATE.parts]
            for t in ts:                                            # own rules / info: the part stays as it is
                t.rules, t.info, t.qty = dict(t.rules or {}), dict(t.info), max(1, int(t.qty or 0))
            if not ts:
                return self._json({"error": "no parts: add parts in step 1 first"}, 409)
            t0 = time.time()
            jid = pl.log_parts(ts, settings, name=str(d.get("name") or "parts")[:80], store=st)
            rec = st.job(jid) or {}
            return self._json(dict(ok=True, job=jid, parts=len(rec.get("parts", [])), seconds=round(time.time() - t0, 1),
                                   pairs=len(pl.next_pairs(st, 200, job=jid))))
        if p in ("print", "build"):
            jid = _job_id(d.get("job"))
            rec = st.job(jid) if jid else None
            if rec is None:
                return self._json({"error": "unknown job"}, 404)
            if p == "build":
                try:
                    rating = int(d.get("rating"))
                except (TypeError, ValueError):
                    return self._json({"error": "rating 1-5 expected"}, 400)
                with LEARN_LOCK:
                    lid = pl.label_build(st, jid, rating, _tags(d.get("defects"), pl.BUILD_DEFECTS), note)
                return self._json(dict(ok=True, ids=[lid]))
            items = d.get("items") if isinstance(d.get("items"), list) else [d]
            keys = {q["key"]: {int(c["copy"]) for c in q.get("copies", [])} for q in rec.get("parts", [])}
            ids = []
            with LEARN_LOCK:
                for it in items[:2000]:
                    if not isinstance(it, dict) or not isinstance(it.get("part"), str) or it["part"] not in keys:
                        continue
                    try:
                        copy = int(it.get("copy"))
                    except (TypeError, ValueError):
                        continue
                    if copy not in keys[it["part"]]:
                        continue
                    ids.append(pl.label_print(st, jid, it["part"], copy, bool(it.get("ok")), _tags(it.get("defects"), pl.DEFECTS),
                                              str(it.get("note") or "")[:NOTE_CAP]))
            if not ids:
                return self._json({"error": "no known part copy in the feedback"}, 400)
            return self._json(dict(ok=True, ids=ids))
        if p == "train":
            lines = []
            with LEARN_LOCK:
                m = pl.train(st, log=lines.append)
            return self._json(dict(ok=m is not None, log=lines, model=m, status=learn_status(st)))
        if p == "activate":
            with LEARN_LOCK:
                if d.get("on") and not st.model():
                    return self._json({"error": "no trained model yet - train first"}, 409)
                st.set_active(bool(d.get("on")))
            return self._json(dict(ok=True, active=st.active(), status=learn_status(st)))
        m = re.match(r"^job/([\w-]+)/edit(/validate)?$", p)     # the training box: validate, save as a label
        if m:
            jid, moves = m.group(1), _moves(d)
            lay = training_box(jid)
            res = checked(lay, moves)
            if m.group(2):                                      # every valid adjustment: a step of the session's trail
                return self._json(dict(res, adjust=note_adjustment(st, lay, res, jid, "training", d, print)))
            if not moves:
                return self._json({"error": "nothing moved yet: the label needs an edited layout"}, 400)
            if not res["ok"]:
                return self._json(dict(error="the layout has invalid parts: " + ", ".join(res["invalid"][:6]),
                                       invalid=res["invalid"], parts=res["parts"]), 409)
            if not hasattr(pl, "label_layout_edit"):
                return self._json({"error": "not stored: this knapsack_learn has no label_layout_edit (the learning "
                                            "module of knapsack 5 adds it)"}, 501)
            wait_adjustments(2.0)                               # the session's steps first: the save is newer
            with LEARN_LOCK:
                try:
                    lid = pl.label_layout_edit(st, jid, lay.label_layout([]), lay.label_layout(moves, res["summary"]),
                                               moves, note, source="training")
                except ValueError as ex:
                    return self._json({"error": f"label not stored: {ex}"}, 400)
            olab, onote = orient_edit_labels(pl, st, jid, lay, moves, "training", note,
                                             store=d.get("orient_labels") is not False)
            return self._json(dict(ok=True, id=lid, summary=res["summary"], status=learn_status(st), orient_labels=olab,
                                   orient_note=onote))
        return self._json({"error": "not found"}, 404)

    def _part_preview(self, uid, qs):
        """GET /api/part/<uid>/glb?settings=<json>&rules=<json>: the part in its rule-book orientation, centred on the
        floor; X-Explain = explain_terms of that orientation, X-Learned = the version of the learned multipliers it is
        scored with (request_settings; empty = the rule book's weights). The rules of the query are used for this
        preview only (the part popup previews before Confirm); v2 queries (priority, look, accuracy, mechanical) still
        work."""
        t = STATE.parts.get(uid)
        if t is None:
            return self._json({"error": "unknown part"}, 404)
        s, rules, ckey = self._preview_args(t, qs)
        with STATE.preview_lock:
            saved = t.rules
            try:
                t.rules = rules
                pc.reclassify(t, s)
                R, pen, terms, explain = cached_orientation(t, s, ckey)
                regions = pr.face_role_regions(t)
            finally:
                t.rules = saved
        mm = t.mesh.copy(); T = np.eye(4); T[:3, :3] = R; mm.apply_transform(T)
        shift = -np.array([*(mm.bounds[0][:2] + mm.bounds[1][:2]) / 2, mm.bounds[0][2]])
        mm.apply_translation(shift)
        c = tuple(int(255 * x) for x in STATE.palette_of(t.uid)) + (255,)
        fc = np.tile(c, (len(mm.faces), 1))
        cos = [n for n in rules.get("cosmetic") or []]
        if regions or cos:
            mm.unmerge_vertices()                         # crisp face colours (no bleeding onto neighbours)
        for role, f in regions:                           # face roles in their colour (as in the part popup)
            h = FACE_ROLE_COLORS.get(role, "#d55181")
            fc[f] = (int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16), 255)
        for n in cos:                                     # v2 cosmetic normals
            nn = np.array(n, float) / (np.linalg.norm(n) + 1e-12)
            fc[(t.mesh.face_normals @ nn) > 0.985] = (236, 72, 153, 255)
        mm.visual = trimesh.visual.ColorVisuals(mm, face_colors=fc)
        data = trimesh.Scene(mm).export(file_type="glb")
        ex = [[k, rid, round(v, 3), round(w, 3), round(c_, 3)] for k, rid, v, w, c_ in explain]
        return self._send(data, "model/gltf-binary", 200, {
            "X-HP-Penalty": f"{pen:.3f}", "X-HP-Terms": json.dumps(clean(terms)), "X-Explain": json.dumps(clean(ex)),
            "X-Extents": json.dumps([round(float(x), 1) for x in mm.extents]),
            "X-Rotation": json.dumps(np.round(R, 6).tolist()), "X-Translation": json.dumps(np.round(shift, 4).tolist()),
            "X-Classes": json.dumps(t.info.get("classes", [])), "X-Learned": str((s.learned_weights or {}).get("version") or "")})

    @staticmethod
    def _preview_args(t, qs):
        """settings and part rules of a preview query (settings=<json>&rules=<json>; v2: priority, look, accuracy,
        mechanical, orientation) and their cache key. The settings carry the learned multipliers the packer would use
        (request_settings), and the key their version: training or switching a model renews the cached orientation."""
        try:
            sd = json.loads(qs.get("settings", ["{}"])[0] or "{}")
            if not isinstance(sd, dict):
                raise ValueError("settings: JSON object expected")
            if not sd:
                sd = dict(priority=qs.get("priority", ["balanced"])[0], emphasis={g: float(qs.get(g, [50])[0]) for g in pc.GOALS})
            sd.setdefault("orient_level", "normal")
            rq = json.loads(qs.get("rules", ["null"])[0] or "null")
            rules = part_rules(rq) if isinstance(rq, dict) else dict(t.rules, orientation=qs.get("orientation", [t.rules.get("orientation", "auto")])[0])
        except (ValueError, TypeError, AttributeError) as ex:
            raise Refused(400, f"bad preview query: {ex}")
        s = request_settings(sd)
        return s, rules, json.dumps([sd, rules, s.learned_weights], sort_keys=True, default=str)

    def _part_issues(self, uid, qs):
        """GET /api/part/<uid>/issues?orient=best|imported&settings=<json>&rules=<json> -> the issue map of the part in
        the rule-book orientation or as imported (mask: base64 uint16 per face of mesh.glb, R), its penalty, the
        problems of the whole part and the learned multipliers' version (as X-Learned of the preview). Same query as
        the preview: the popup shows the state before Confirm."""
        t = STATE.parts.get(uid)
        if t is None:
            return self._json({"error": "unknown part"}, 404)
        orient = qs.get("orient", ["best"])[0]
        if orient not in ("best", "imported"):
            return self._json({"error": "orient must be best or imported"}, 400)
        s, rules, ckey = self._preview_args(t, qs)
        with STATE.preview_lock:
            saved = t.rules
            try:
                t.rules = rules
                pc.reclassify(t, s)
                R, pen, terms, explain = cached_orientation(t, s, ckey, orient)
                d = issue_json(t, R, s)
            finally:
                t.rules = saved
        ex = pr.explain_rows(explain)
        d.update(orient=orient, penalty=round(float(pen), 4), part=part_problems(explain),
                 learned=(s.learned_weights or {}).get("version"), explain=ex,
                 top=ex[0] if ex and ex[0]["contribution"] > 0 else None)
        return self._json(d)

    def _part_rate(self, uid, qs):
        """GET /api/part/<uid>/rate?R=<9 numbers>&mask=0|1&xsec=0|1&settings=<json>&rules=<json> -> the rating of the
        part in rotation R (rate_json; R omitted: as imported), with the settings and rules of the query as the
        preview and the issue map take them. Custom rotations never enter the preview's orientation cache."""
        t0 = time.perf_counter()
        t = STATE.parts.get(uid)
        if t is None:
            return self._json({"error": "unknown part"}, 404)
        R = rot_query(qs)
        s, rules, ckey = self._preview_args(t, qs)
        c = rate_part(t, s, rules, ckey)
        d = rate_json(c, np.eye(3) if R is None else R, s, qs, t0=t0)
        d.update(uid=uid, name=t.name)
        return self._json(d)

    def _job_rate(self, job_id, qs):
        """GET /api/job/<id>/rate?part=<copy name>&R=<9 numbers>&mask=&xsec= -> the rating of a packed copy's part in
        rotation R (R omitted: as packed) with the job's template and settings (the learned multipliers it was packed
        with), its lock and the packed rotation (R_packed: the editor's moves start there)"""
        t0 = time.perf_counter()
        job = STATE.jobs.get(job_id)
        if job is None or not job.get("summary"):
            return self._json({"error": "no result"}, 404)
        name = qs.get("part", [""])[0]
        base = (job.get("edit_base") or {}).get("placed") or job.get("placed")
        if base is None:
            return self._json({"error": "this result is no longer in memory - pack again"}, 410)
        p = next((x for x in base if x.name == name), None)
        if p is None:
            return self._json({"error": f"unknown part copy {name!r}"}, 404)
        t = p.template
        if t.source == pc.CAGE_SRC:
            return self._json({"error": "the small-parts cage has no orientation rating"}, 400)
        R = rot_query(qs)
        d = rate_json(t, np.asarray(p.R, float) if R is None else R, job["settings"], qs, lock=t.pen_lock, t0=t0)
        d.update(part=name, template=t.name, R_packed=np.round(np.asarray(p.R, float), 9).tolist())
        return self._json(d)

    def _frames(self, job_id, qs):
        """GET /api/job/<id>/frames?since=N -> {frames, next, more, status, supported}; N = the "next" of the last call"""
        job = STATE.jobs.get(job_id)
        if job is None:
            return self._json({"error": "unknown job"}, 404)
        since = _qint(qs, "since", 0)
        limit = _qint(qs, "limit", FRAME_PAGE, lo=1, hi=2000)
        with job["flock"]:
            fr = job["frames"]
            i = bisect.bisect_right(fr, since, key=lambda x: x[0])
            chunk = fr[i:i + limit]
            more = i + limit < len(fr)
        nxt = chunk[-1][0] if chunk else max(since, 0)
        body = ('{"frames":[' + ",".join(x[2] for x in chunk) + f'],"next":{nxt},"more":{json.dumps(more)},'
                f'"status":{json.dumps(job["status"])},"supported":{json.dumps(FRAMES)}}}').encode()
        return self._send(body, "application/json")

    def _post(self):
        u = urlparse(self.path); p = u.path; qs = parse_qs(u.query)
        if p == "/api/shutdown":                       # a newer start of knapsack takes over the port
            if STATE.busy:
                return self._json({"error": "a packing job is running"}, 409)
            self._json(dict(ok=True))
            print("knapsack: another knapsack window took over - this one stops now.")
            threading.Thread(target=SERVER.shutdown, daemon=True).start()
            return
        if p == "/api/upload":
            name = Path(unquote(qs.get("name", ["part.stl"])[0])).name
            if Path(name).suffix.lower() not in pc.SUPPORTED:
                return self._json({"error": f"{name}: unsupported file type (use STEP, STL or 3MF)"}, 400)
            folder = STATE.work / "uploads" / uuid.uuid4().hex[:8]
            folder.mkdir(parents=True)
            path = folder / name
            try:
                self._save_body(path)
            except Exception:
                shutil.rmtree(folder, ignore_errors=True)
                raise
            try:
                ts = pc.load_file(path, 1, qs.get("step_mode", ["solid"])[0])
            except Exception as ex:
                return self._json({"error": f"{name}: {ex}"}, 400)
            out = []
            with STATE.lock:
                for t in ts:
                    t.uid = uuid.uuid4().hex[:10]
                    t.rules = dict(orientation="auto", critical=False)
                    STATE.add_part(t)
                    out.append(STATE.part_json(t))
            return self._json(out)
        if p == "/api/pack":
            payload = self._jbody()
            job_id = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:4]
            name = re.sub(r"[^\w.-]+", "_", str(payload.get("name") or "build"))[:80] or "build"
            with STATE.lock:                                # one job at a time: check and claim in one step
                if STATE.busy:
                    return self._json({"error": "a packing job is already running"}, 409)
                STATE.jobs[job_id] = new_job(name=name)
                STATE.busy = job_id
            threading.Thread(target=run_job, args=(job_id, payload), daemon=True).start()
            return self._json(dict(id=job_id, frames_supported=FRAMES))
        m = re.match(r"^/api/job/([\w-]+)/export/(step|3mf|png|pdf|parts|measure)$", p)
        if m:
            return self._export(m.group(1), m.group(2))
        m = re.match(r"^/api/job/([\w-]+)/edit/(validate|save|close)$", p)   # the layout editor (knapsack_edit)
        if m:
            job, d = STATE.jobs.get(m.group(1)), self._jbody()
            if m.group(2) == "close":
                return self._json(edit_close(job))
            moves = _moves(d)
            if m.group(2) == "validate":
                res = edit_validate(job, moves)
                return self._json(dict(res, adjust=result_adjustment(job, res, d)))
            code, res = edit_save(job, moves, d.get("note"), orient_labels=d.get("orient_labels") is not False)
            return self._json(res, code)
        m = re.match(r"^/api/part/([\w-]+)/rules$", p)
        if m and m.group(1) in STATE.parts:                     # {rule keys..., qty?}: the part's settings
            d = self._jbody()
            t, rules = STATE.parts[m.group(1)], part_rules(d)
            qty = int(np.clip(int(d["qty"]), 0, 9999)) if d.get("qty") is not None else t.qty
            with STATE.preview_lock:                                # a preview sets the part's rules for a moment
                t.rules, t.qty = rules, qty
            return self._json(dict(ok=True, rules=rules, qty=qty))
        m = re.match(r"^/api/part/([\w-]+)/region$", p)
        if m:
            return self._region(m.group(1))
        m = re.match(r"^/api/job/([\w-]+)/cancel$", p)
        if m and m.group(1) in STATE.jobs:
            STATE.jobs[m.group(1)]["cancel"] = True
            return self._json(dict(ok=True))
        if p.startswith("/api/learn/"):
            return self._learn_post(p[len("/api/learn/"):])
        m = re.match(r"^/api/job/([\w-]+)/flag$", p)
        if m:
            return self._flag(m.group(1))
        if p in ("/api/share/send", "/api/share/clear"):
            return self._share_post(p[len("/api/share/"):])
        if p == "/api/share/status":                                 # as GET (no side effect)
            return self._share_status()
        return self._json({"error": "not found"}, 404)

    # ---------- rate / flag a run (Result step) and sharing (web/feedback.js)
    def _flag(self, job_id):
        """POST /api/job/<id>/flag {rating?, reasons[], comment, share?, consent?} -> knapsack_learn.flag_run on the
        job's learning record (logged now if needed, learning_job), stored at once. With share and consent (and a
        collection server set up) the run is queued for the knapsack team and sent in the background. Saved while a
        collection server is set up (the dialog offered to share) without consent, the label is private: it is never
        sent, also not with a later consented share of the run."""
        job = STATE.jobs.get(job_id)
        if job is None or not job.get("summary"):
            return self._json({"error": "no result"}, 404)
        d = self._jbody()
        pl, st = _learn(), learn_store()
        consent = bool(d.get("share")) and d.get("consent") is True
        private = not consent and _share().config(st.root)["configured"]
        with LEARN_LOCK:
            jid = learning_job(job, pl, st)
            if jid is None:
                return self._json({"error": "this result is not in the learning data and no longer in memory - pack "
                                            "again to rate it"}, 409)
            reasons = _tags(d.get("reasons"), pl.FLAG_REASONS)
            try:
                lid = pl.flag_run(st, jid, d.get("rating"), reasons,
                                  str(d.get("comment") or "")[:pl.COMMENT_CAP], private=private)
            except ValueError as ex:
                return self._json({"error": f"not stored: {ex}"}, 400)
            r = d.get("rating")                                  # for GET /api/job/<id>/flag after a page reload
            job["flag"] = dict(rating=r if isinstance(r, int) and not isinstance(r, bool) else None,
                               reasons=list(reasons), shared=consent)
        share = share_now(st, [jid], consent=d.get("consent") is True) if d.get("share") else dict(state="local")
        return self._json(dict(ok=True, id=lid, job=jid, share=share, status=learn_status(st)))

    def _share_status(self):
        """GET (or POST) /api/share/status -> knapsack_share.status (configured, outbox, sent, what is sent) + the flag
        reasons"""
        st = learn_store()
        d = _share().status(st.root)
        d.update(flag_reasons=list(_learn().FLAG_REASONS))
        return self._json(d)

    def _share_post(self, p):
        """POST /api/share/send {consent: true, jobs: [learning job ids] | all: true}: queue a submission and send;
        {} sends the outbox now (consented submissions only). POST /api/share/clear {rejected_only?}: empty the outbox"""
        ks, st = _share(), learn_store()
        d = self._jbody()
        if p == "clear":
            return self._json(dict(ok=True, removed=ks.clear(st.root, bool(d.get("rejected_only"))),
                                   status=ks.status(st.root)))
        res = None
        jobs = [j for j in (d.get("jobs") if isinstance(d.get("jobs"), list) else []) if _job_id(j)][:200]
        if jobs or d.get("all"):
            res = share_now(st, jobs or None, all_unsent=bool(d.get("all")) and not jobs, consent=d.get("consent") is True)
            if res["state"] in ("off", "no_consent", "error"):
                return self._json(dict(ok=False, error=res["error"], share=res, status=ks.status(st.root)),
                                  409 if res["state"] == "off" else 400)
        fl = ks.flush(st.root, force=True, log=print) if ks.config(st.root)["configured"] else None
        return self._json(dict(ok=True, share=res, flush=fl, status=ks.status(st.root)))

    def _region(self, uid):
        """POST /api/part/<uid>/region {point, normal, crease_deg?, drift_deg?} -> {face_ids, info}: the smooth surface
        around the picked point, bounded by sharp edges (rule book: seed_face, segment_region, region_info)"""
        t = STATE.parts.get(uid)
        if t is None:
            return self._json({"error": "unknown part"}, 404)
        d = self._jbody()
        point, normal = _vec(d.get("point")), _vec(d.get("normal"), unit=True)
        if point is None:
            return self._json({"error": "point [x, y, z] in part coordinates expected"}, 400)
        crease = float(np.clip(float(d.get("crease_deg") or 25.0), 1.0, 89.0))
        drift = float(np.clip(float(d.get("drift_deg") or 70.0), 5.0, 180.0))
        sf = pr.seed_face(t.mesh, point, normal)
        f = pr.segment_region(t.mesh, sf, crease, drift)
        return self._json(dict(face_ids=np.asarray(f).tolist(), info=pr.region_info(t.mesh, f), seed_face=sf,
                               crease_deg=crease, drift_deg=drift, faces_total=len(t.mesh.faces)))

    def _export(self, job_id, kind):
        job = STATE.jobs.get(job_id)
        if job is None or not job.get("summary"):
            return self._json({"error": "no result"}, 404)
        if job.get("edit_block"):                       # the layout editor: no export while a part is invalid
            return self._json({"error": "export blocked: the edited layout has invalid parts ("
                                        + ", ".join(job["edit_block"][:6]) + ") - move them back or reset"}, 409)
        files = job["summary"].setdefault("files", {})
        if files.get(kind) and Path(files[kind]).exists():
            return self._json(dict(ok=True, url=f"/api/job/{job_id}/file/{kind}", seconds=0))
        if "placed" not in job:                         # restored jobs keep no placement (a live one may place none)
            return self._json({"error": "this result is no longer in memory (restored from disk or an older job) - "
                                        "pack again to export"}, 410)
        if not job["placed"] and kind not in REPORT_KINDS:
            return self._json({"error": f"no part was placed - nothing to export as {kind.upper()} "
                                        f"(the PDF report lists the unplaced parts)"}, 409)
        if kind in REPORT_KINDS:
            try:
                kr = importlib.import_module("knapsack_report")
                if kind != "pdf":
                    kr.write_part_report_pdf             # an older report module has no part reports
            except Exception as ex:
                return self._json({"error": f"{'PDF report' if kind == 'pdf' else 'part reports'} not available: "
                                            f"knapsack_report could not be loaded ({type(ex).__name__}: {ex})"}, 501)
        with job["export_lock"]:
            t0 = time.time()
            if kind in REPORT_KINDS:
                out = Path(job["out"])
                args = (job["summary"], job["placed"], job["unplaced"], job["templates"], job["settings"])
                try:
                    rows = job_audit(job)                 # the rule audit once for both PDFs
                    if kind == "pdf":
                        path = out.parent / (out.stem + "_report.pdf")
                        f = {"pdf": kr.write_report_pdf(*args, str(path), audit=rows, title=job["name"]) or str(path)}
                    else:                                 # the part reports and their measurement sheet together
                        path = out.parent / (out.stem + "_parts.pdf")
                        f = {"parts": kr.write_part_report_pdf(*args, str(path), audit=rows, title=job["name"]) or str(path)}
                        f["measure"] = kr.write_measure_csv(*args, str(out.parent / (out.stem + "_measure.csv")),
                                                            title=job["name"])
                except Exception as ex:
                    job["log"].append(traceback.format_exc())
                    return self._json({"error": f"{'PDF report' if kind == 'pdf' else 'part reports'} failed: "
                                                f"{type(ex).__name__}: {ex}"}, 500)
            else:
                f = pc.export_files(job["placed"], job["templates"], job["settings"], job["out"], job["summary"], [kind],
                                    job["mesh_in_step"], log=lambda m: job["log"].append(m))
            if not f.get(kind) or not Path(f[kind]).exists():
                return self._json({"error": f"{kind} could not be written (see log)"}, 500)
            files.update(f)
        return self._json(dict(ok=True, url=f"/api/job/{job_id}/file/{kind}", seconds=round(time.time() - t0, 1)))

    def _delete(self):
        m = re.match(r"^/api/part/([\w-]+)$", urlparse(self.path).path)
        if m and m.group(1) in STATE.parts:
            with STATE.lock:
                STATE.remove_part(m.group(1))
            return self._json(dict(ok=True))
        return self._json({"error": "not found"}, 404)


def _knapsack_at(host, port):
    """config of a knapsack already running on that port, or None"""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/config", timeout=1.5) as r:
            d = json.loads(r.read())
            return d if "presets" in d else None
    except Exception:
        return None


def bind(host, port):
    """Bind the port. If an idle knapsack (2.1+) already runs there, it is asked to stop and the port is taken over;
    an older knapsack or another program keeps its port and the next free one is used."""
    for p in range(port, port + 20):
        try:
            return ThreadingHTTPServer((host, p), Handler), p
        except OSError as ex:
            if ex.errno not in (errno.EADDRINUSE, 48, 98, 10048):
                raise
        other = _knapsack_at(host, p)
        if other and other.get("version") and not other.get("busy"):
            import urllib.request
            try:
                urllib.request.urlopen(urllib.request.Request(f"http://{host}:{p}/api/shutdown", method="POST",
                                                              headers={CLIENT_HEADER: "1"}), timeout=3).read()
                for _ in range(30):
                    time.sleep(0.2)
                    try:
                        return ThreadingHTTPServer((host, p), Handler), p
                    except OSError:
                        pass
            except Exception:
                pass
        if other:
            print(f"knapsack: port {p} is used by another knapsack window "
                  f"({'version ' + other['version'] if other.get('version') else 'older version'}"
                  f"{', packing' if other.get('busy') else ''}) - using the next port. Close that window to stop it.")
        else:
            print(f"knapsack: port {p} is used by another program - trying the next one.")
    raise SystemExit(f"knapsack: no free port between {port} and {port + 19}")


def serve(work=None, host="127.0.0.1", port=8765):
    """set up the app state and bind the server: (server, port). The caller runs server.serve_forever() (the testbench
    uses this for its in-process API test; port 0 = any free port)."""
    global STATE, SERVER
    work = Path(work) if work else Path(tempfile.mkdtemp(prefix="knapsack_"))
    STATE = State(work)
    if port == 0:
        srv = ThreadingHTTPServer((host, 0), Handler); port = srv.server_address[1]
    else:
        srv, port = bind(host, port)
    SERVER = srv
    start_share_worker()
    return srv, port


def main():
    ap = argparse.ArgumentParser(description="knapsack browser interface")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--work", help="work folder for uploads and results (default: a temp folder)")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--learn-dir", help="learning data folder (default: KNAPSACK_LEARN_DIR or ~/.knapsack/learning)")
    ap.add_argument("--share-url", help="collection server for opt-in sharing (default: KNAPSACK_SHARE_URL, the learning "
                                        "folder's share.json or knapsack_share.json; off when none is set)")
    ap.add_argument("--share-token", help="its submission token (default: KNAPSACK_SHARE_TOKEN)")
    a = ap.parse_args()
    if a.share_url:                                    # this session's sharing settings (knapsack_share reads them first)
        os.environ["KNAPSACK_SHARE_URL"] = a.share_url
    if a.share_token:
        os.environ["KNAPSACK_SHARE_TOKEN"] = a.share_token
    global LEARN_DIR
    LEARN_DIR = a.learn_dir or ""
    srv, port = serve(a.work, a.host, a.port)
    url = f"http://{a.host}:{port}/"
    print(f"knapsack {RELEASE} running at {url}   (work folder: {STATE.work})   Ctrl+C or close this window to stop")
    if not a.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("bye")


if __name__ == "__main__":
    main()
