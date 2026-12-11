#!/usr/bin/env python3
"""
knapsack app - local browser interface for knapsack 7.

    python knapsack_app.py            -> opens http://127.0.0.1:8800 in your browser
    python knapsack_app.py --port 9000 --no-browser
    python knapsack_app.py --logo logo.png --company "Example AG"   -> logo and company name of the reports

knapsack 7: the operator orients every part with the rings of the part dialog (rules R, shown as the tilt from the
imported orientation), the packer only turns parts about Z (knapsack_v7). Per part only the quantity and the grouping
are set; the build settings knapsack 7 fixes (knapsack_v7.V7_PINNED) are pinned on every request. The rule-book panel
of the part dialog rates the operator's orientation live (GET /api/part/<uid>/rulebook, knapsack_rulepanel). The
consumer of a part comes from its file name (knapsack_names); the Result step writes one PDF report per consumer and
zips them (POST /api/job/<id>/export/consumers, knapsack_report_consumer).

knapsack 7 runs next to knapsack 6: its own port range (8800-8819; 6.x uses 8765-8784), it takes over only an idle
knapsack 7 window on its port (POST /api/shutdown with X-Knapsack-Major: 7), and a 6.x start can never stop it.

Step flow: drop STEP / STL / 3MF files (each part opens its dialog), set up the build, press Execute. While the engine
packs, the build room shows the parts moving (live frames); the result has the downloads incl. the PDF reports.
Everything runs locally on this PC; uploaded parts and results live in a temporary work folder (shown in the console).
The rule book (header button) is the reference of every rule, apart from the step flow.
"""
from __future__ import annotations

import argparse, base64, bisect, dataclasses, errno, importlib, importlib.util, inspect, io, ipaddress, json, math, \
    mimetypes, os, re, shutil, tempfile, threading, time, traceback, uuid, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

import numpy as np
import trimesh
import knapsack_core as pc
import knapsack_rules as pr
import knapsack_v7 as v7
import knapsack_names as kn
import knapsack_consumers as kc

WEB = Path(__file__).parent / "web"
VERSION = pc.__version__
RELEASE = f"{pc.__version__} ({pc.__date__})" if getattr(pc, "__date__", None) else pc.__version__
SERVER = None
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("model/gltf-binary", ".glb")

# knapsack 7 next to knapsack 6 (spec 1.2): another port range, and only a knapsack 7 window is taken over or stopped
MAJOR = VERSION.split(".")[0]                # "7"
DEFAULT_PORT = 8800                          # 6.x: 8765
PORT_SCAN = 20                               # 8800-8819 when busy (6.x scans 8765-8784: the ranges never overlap)
MAJOR_HEADER = "X-Knapsack-Major"            # POST /api/shutdown needs it with our major version
# the logo and the company name of the reports (spec 5.12): kept outside the app folder, so an update keeps them
BRANDING = Path(os.environ.get("KNAPSACK7_BRANDING") or Path.home() / ".knapsack7" / "branding")
LOGO_CAP = 4_000_000                         # largest logo upload (PNG or JPEG)
COMPANY_MAX = 120
LOGO_ARG = None                              # --logo / --company of this session: before the stored ones
COMPANY_ARG = None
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
JSON_CAP = 32_000_000            # largest JSON request body
UPLOAD_CAP = 1_000_000_000       # largest part file of an upload
# the report files a job can export (POST /api/job/<id>/export/<kind>); parts also writes the measurement sheet,
# consumers one PDF per consumer and their zip
REPORT_KINDS = ("pdf", "parts", "measure", "consumers")
FLOOR_MODES = {"auto": "Auto: floor first only when the volume is scarce", "always": "Always floor first (no spreading, "
               "every part pressed down)",
               "off": "Off: no floor preference"}
RUN_TIMES = {"normal": "Normal (up to ~5 min; less for a small job in a roomy box)", "quick": "Quick"}
MATERIAL_CHECK = {"warn": "Warn when a file name says another material", "off": "Off"}
# which settings belong to which step / block of the browser flow (DESIGN 4.2). knapsack 7: the goal mix, the quality,
# the search, LOOSEN and the relaxed orientation are pinned (knapsack_v7.V7_PINNED); per part only qty and grouping
SETTINGS_GROUPS = {
    "build": ["box", "material", "print_profile", "gap", "wall_xy", "wall_z", "wall_top", "dense_gap", "floor_mode",
              "cage_small", "cage_volume", "cage_bar", "cage_gap", "dense_wall", "big_part_mm", "thin_wall_mm",
              "nest_cavities", "nest_min_cavity_mm", "spread_density"],
    "run": ["run_time", "orient_level", "attempts", "optimizer_time", "compact", "compact_time", "cross_section",
            "cs_extra_height", "cs_time", "jump_1mm", "jump_5mm", "peak_x", "group_stagger", "workers", "mesh_in_step"],
    "part": ["qty", "grouping"],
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
        self.orient_cache: dict[tuple, tuple] = {}       # (uid, orient, settings + rules) -> orientation, penalty, terms
        self.busy = None
        self.load_jobs()

    def load_jobs(self):
        """finished jobs of an earlier session in the same work folder (python knapsack_app.py --work DIR); the consumer
        reports come back from <stem>_consumers.json (which PDF is which consumer: the zip entry names are folded and
        cannot be read back); without it only the zip"""
        for rep in sorted((self.work / "jobs").glob("*/*_report.json")):
            try:
                summ = json.loads(rep.read_text())
                stem = rep.name[:-len("_report.json")]
                d = rep.parent
                files = {k: str(d / f) for k, f in (("step", stem + ".step"), ("3mf", stem + ".3mf"), ("glb", stem + "_view.glb"),
                                                     ("csv", stem + "_report.csv"), ("json", stem + "_report.json"),
                                                     ("png", stem + "_preview.png"), ("pdf", stem + "_report.pdf"),
                                                     ("parts", stem + "_parts.pdf"), ("measure", stem + "_measure.csv"),
                                                     ("consumers", stem + "_consumers.zip"))
                         if (d / f).exists()}
                summ["files"] = files
                if "consumers" in files:
                    reports = consumer_index_read(d / f"{stem}_consumers.json", d)
                    if reports is not None:
                        files.update({f"consumer_{r['i']}": r["path"] for r in reports["files"]})
                        summ["consumer_reports"] = consumer_reports_json(reports)
                self.jobs[d.name] = new_job(status="done", t0=rep.stat().st_mtime, summary=summ, name=stem)
            except Exception:
                pass

    def part_json(self, t: pc.Template):
        """a part for the browser: its analysis, rules, card colour and the fields its file name gives (consumer,
        volume number, part label, near-miss reason: knapsack_names; the name hint of a near-miss stays on the server)"""
        i = {k: v for k, v in t.info.items() if not k.startswith("_")}
        return dict(uid=t.uid, name=t.name, source=Path(t.source).name, qty=t.qty, rules=t.rules, info=i,
                    color=self.color_of(t.uid), file=file_json(kn.consumer_of(t)))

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

    def used_parts(self):
        """the uploaded parts with a quantity > 0, in table order (the parts of the next build)"""
        return [self.parts[u] for u in self.order if u in self.parts and int(self.parts[u].qty or 0) > 0]


STATE: State = None
# the per-part keys a request may carry: knapsack 7 keeps orientation (always 'upright'), R and grouping; the legacy
# keys of knapsack 6 (critical, priority, quality, gap, faces, ...) are accepted and dropped (knapsack_v7.coerce_rules)
PART_RULE_KEYS = ("orientation", "orientations", "R", "grouping")
FILE_FIELDS = ("recognised", "material_token", "consumer", "consumer_key", "volume", "order", "position", "part",
               "part_label", "near_miss", "prefix", "ext")


def hex_color(c):
    return "#%02x%02x%02x" % tuple(int(255 * x) for x in c)


def new_job(**kw):
    job = dict(status="running", log=[], log0=0, cancel=False, t0=time.time(), frames=[], fseq=0, n_layout=0,
               flock=threading.Lock(), tmap={}, tmeta=[], geom={}, name="build")
    job.update(kw)
    return job


def file_json(f):
    """the fields of a parsed file name the browser shows (knapsack_names.FileName without the name hint)"""
    return {k: getattr(f, k, None) for k in FILE_FIELDS}


def part_rules(p):
    """the per-part rules of a request: knapsack 7 keeps the operator's orientation (upright + R) and the grouping;
    every other key is dropped (knapsack_v7.coerce_rules)"""
    return v7.coerce_rules(p)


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
            for k in ("placed", "unplaced", "templates", "out"):
                j.pop(k, None)
            j["tmap"], j["geom"] = {}, {}
        with j["flock"]:
            j["frames"], j["n_layout"] = [], 0


# ---------- the build: its ID, its meta data (spec 3.7) and the logo / company name of the reports (spec 5.12)
def file_names(parts):
    """the file names of parts (templates), each once: the build-ID check and the consumer table read them"""
    return sorted({Path(str(t.source)).name for t in parts})


def build_id_of(payload, names):
    """the build ID of a pack request and None, or the default and None, or (None, the reason it is refused). The
    browser sends meta.build_id (the Run step's field); a request with only the old 'name' gets that name made a valid
    build ID. Either way it may not contain a consumer's name or order number: it appears in every consumer's report."""
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    given = meta.get("build_id")
    if given is not None and str(given).strip():
        b = str(given).strip()
    elif payload.get("name"):
        b = v7.sanitize_build_id(payload["name"])
    else:
        return v7.default_build_id(file_names=names), None
    err = v7.build_id_error(b, names)
    return (None, err) if err else (b, None)


def stored_company():
    try:
        return (BRANDING / "company.txt").read_text(encoding="utf-8").strip()[:COMPANY_MAX]
    except OSError:
        return ""


def logo_file():
    """the logo of the reports: --logo, else the one uploaded in the app (~/.knapsack7/branding/logo.png), else None"""
    for f in (LOGO_ARG, BRANDING / "logo.png"):
        if f and Path(f).is_file():
            return Path(f)
    return None


def company_name():
    return (COMPANY_ARG or stored_company() or "").strip()[:COMPANY_MAX]


def set_company(text):
    """the company name of the app (Build > Advanced), kept in ~/.knapsack7/branding/company.txt; '' removes it"""
    text = re.sub(r"\s+", " ", str(text or "")).strip()[:COMPANY_MAX]
    if text == stored_company():
        return
    f = BRANDING / "company.txt"
    if text:
        BRANDING.mkdir(parents=True, exist_ok=True)
        f.write_text(text + "\n", encoding="utf-8")
    elif f.exists():
        f.unlink()


def run_meta(payload, build_id):
    """the meta of a job (knapsack_v7.enrich_summary): build ID, printer, material check, logo, company"""
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    mc = "off" if str(meta.get("material_check") or "warn").lower() == "off" else "warn"
    printer = str(meta.get("printer") or "").strip()[:80] or None
    lf = logo_file()
    return dict(build_id=build_id, printer=printer, material_check=mc, logo=str(lf) if lf else None,
                company=company_name() or None)


def report_meta(job):
    """the meta of the report writers: build ID, printer and packing time of the job (summary['build']), and the logo
    and the company name as they are now"""
    b = (job.get("summary") or {}).get("build") or {}
    lf = logo_file()
    return dict(build_id=b.get("id") or job.get("name"), printer=b.get("printer"), packed_at=b.get("packed_at"),
                company=company_name() or None, logo=str(lf) if lf else None)


def run_job(job_id, payload):
    job = STATE.jobs[job_id]
    try:
        settings = request_settings(payload.get("settings"))       # knapsack 7's pinned values on top
        templates = []
        for p in payload.get("parts", []):
            t, qty = STATE.parts.get(p.get("uid")), int(p.get("qty", 0))
            if t is None or qty <= 0:
                continue
            rules = entry_rules(p)
            with STATE.preview_lock:                                # a preview sets the part's rules for a moment
                if rules is None:                                   # none in the request: the part's stored rules
                    rules = part_rules(t.rules)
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
            job["progress"] = d

        mis = payload.get("mesh_in_step", "tessellated")
        kw = dict(frames=lambda d: add_frame(job, d)) if FRAMES else {}
        # only the 3D view and the reports now; STEP / 3MF / preview image / PDF are made when their download is pressed
        summary, placed, unplaced = pc.pack(templates, settings, out, mis, preview=False, log=log, progress=progress,
                                            cancel=lambda: job["cancel"], formats=(), **kw)
        tlist, ids = [], set()
        for t in list(templates) + [p.template for p in placed]:   # table order first, then e.g. the generated cage
            if id(t) not in ids:
                ids.add(id(t)); tlist.append(t)
        tmeta = register_templates(job, tlist)
        job.update(placed=placed, unplaced=unplaced, templates=tlist, settings=settings, out=out, mesh_in_step=mis,
                   export_lock=threading.Lock())
        # per-copy rows (HP penalty, nearest part, classes: hover tip, dense targets) as in the job's _report.json
        summary.setdefault("parts", pc.report_rows(placed, unplaced, settings))
        summary["colors"] = {m["name"]: m["color"] for m in tmeta}     # the colours of the viewer file (write_glb)
        summary.setdefault("templates", tmeta)
        # knapsack 7: build, consumers (from the file names), the operator's tilt per copy, unpacking, material check;
        # also into the job's _report.json (a restored job has them)
        v7.enrich_summary(summary, placed, unplaced, tlist, settings, job.get("meta"))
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
    """orientation of the part preview: the operator's (rules R, set with the rings of the part dialog; the identity
    when the part was not turned) with its penalty, the terms and their explanation (rule ids, weights,
    contributions). knapsack 7 (E5): every part is 'upright' in its R, and the packer turns it about Z only, which
    leaves the tilt as it is - so the preview shows the operator's pose, not a turn the packer may choose."""
    prio = pc.part_weights(t, settings)
    B = pc.base_rotation(t.rules)
    R = np.eye(3) if B is None else np.asarray(B, float)
    pen, terms = pc.hp_penalty(t, R, prio, with_xsec=True)
    return R, pen, terms, pc.explain_terms(terms, prio)


def cached_orientation(t, settings, ckey, orient="best"):
    """rule_book_orientation (orient "best": the operator's orientation) or the imported orientation with its terms,
    cached per part, settings and rules: the preview and the issue map ask for the same state. Call with t.rules set."""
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
# mesh, i.e. of /api/part/<uid>/mesh.glb; the mask travels as base64 of uint16 (LE). The map is shown in the Parts step
# only (the part dialog and the part preview).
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


# ---------- the rating of any orientation of a part of the Parts step, side-effect free: GET /api/part/<uid>/rate
# (knapsack_rules.rate_orientation; kept for the API) and the rule-book panel of the part dialog, GET
# /api/part/<uid>/rulebook (knapsack_rulepanel.panel) - the browser asks while a part is turned (one request in
# flight, the newest rotation wins: web/rater.js Rater)
RATE_LOCK = threading.Lock()     # the rating templates of the Parts step (RATE_PARTS)
RATE_PARTS: dict = {}            # (uid, query key) -> a clone of the part with the query's rules and settings (a few)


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


def rate_json(t, R, settings, qs, t0=None):
    """the rating of template t in rotation R (rate_orientation with the settings' weights): penalty, terms, explain
    rows (largest first), top, the area share of every face problem, with mask=1 the face mask (base64 uint16 per face
    of the part's mesh.glb), xsec=0 leaves out O-XSEC (estimate: true); allowed by the part's orientation rule"""
    mask = bool(_qint(qs, "mask", 1, lo=0, hi=1))
    xsec = bool(_qint(qs, "xsec", 1, lo=0, hi=1))
    t0 = time.perf_counter() if t0 is None else t0
    try:
        r = pr.rate_orientation(t, R, settings, pc.part_weights(t, settings), with_xsec=xsec, mask=mask)
    except ValueError as ex:
        raise Refused(400, f"R: {ex}")
    out = dict(r, estimate=not r["xsec"], precedence=list(pr.ISSUE_PRECEDENCE), faces=int(len(t.mesh.faces)),
               penalty=round(r["penalty"], 4), R=np.round(np.asarray(r["R"]), 9).tolist(),
               allowed=bool(pc.allowed_orientation(np.asarray(r["R"]), t.rules or {})))
    out["part"] = whole_part(r["explain"])
    if mask:
        out["mask"] = mask_b64(r["mask"])
    out["ms"] = round(1000 * (time.perf_counter() - t0), 1)
    return out


def rate_part(t, settings, rules, ckey):
    """the rating template of a part of the Parts step for a query: a clone with the query's rules and its own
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


def _module(name):
    """an optional module of knapsack, or None when it cannot be loaded (GET /api/config says what is there)"""
    try:
        return importlib.import_module(name)
    except Exception:
        return None


def _capable(module, fn):
    """module.fn, or None when the module or the function is missing: the endpoint answers 501 (a lane of knapsack 7
    that is not merged yet, or a partial install)"""
    return getattr(_module(module), fn, None)


def request_settings(d):
    """Settings of a request (packing, part preview, issue map, rule-book panel, pre-check): the client's values with
    knapsack 7's pinned values on top (knapsack_v7.pin_settings: no learning, goal mix balanced, the pinned quality and
    search, no LOOSEN, no relaxed orientation). A learning folder or learned weights sent by the client do not count."""
    s = pc.Settings.from_dict({k: v for k, v in dict(v7.V7_DEFAULTS, **(d if isinstance(d, dict) else {})).items()
                               if k not in ("learn_dir", "learned_weights")})
    return v7.pin_settings(s)


def _qint(qs, k, default, lo=None, hi=None):
    """an integer query value (clipped to lo / hi where given); a malformed one answers 400"""
    v = qs.get(k, [""])[0]
    try:
        n = int(v) if v != "" else int(default)
    except ValueError:
        raise Refused(400, f"{k}: integer expected")
    n = n if lo is None else max(lo, n)
    return n if hi is None else min(hi, n)


def _qjson(qs, k):
    """a JSON object of a query (settings=<json>); {} when absent, 400 when it is not an object"""
    try:
        d = json.loads(qs.get(k, ["{}"])[0] or "{}")
    except ValueError as ex:
        raise Refused(400, f"{k}: bad JSON ({ex})")
    if not isinstance(d, dict):
        raise Refused(400, f"{k}: JSON object expected")
    return d


def job_audit(job):
    """knapsack_audit rows of the job's layout, run once and kept: the build report, the part reports and the consumer
    reports share them. None when the audit cannot run (each report then says why)."""
    if "audit_rows" not in job:
        try:
            kr = importlib.import_module("knapsack_report")
            job["audit_rows"] = kr.audit_rows(job["summary"], job["placed"], job["unplaced"], job["templates"],
                                              job["settings"])
        except Exception:
            job["log"].append(traceback.format_exc())
            job["audit_rows"] = None
    return job["audit_rows"]


def _takes(fn, name):
    try:
        return name in inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False


# ---------- consumers of the Parts step (GET /api/consumers) and the pre-check of the Run step (GET /api/precheck)
def consumers_json(material=None, mode="warn"):
    """the consumer table of the uploaded parts with a quantity > 0 (knapsack_consumers.consumer_table: code, colour,
    texture per consumer; the browser never computes them), the consumer key of every part (uid -> key or None) and,
    with the build's material, the material check of every part (uid -> {status, family, text})"""
    used = STATE.used_parts()
    rows = kc.consumer_table([(t.uid, Path(str(t.source)).name) for t in used])
    out = dict(consumers=rows, parts={}, notes=kc.summary_notes(rows), legend_note=kc.legend_note(rows),
               near_miss=0)
    for t in used:
        f = kn.consumer_of(t)
        out["parts"][t.uid] = f.consumer_key if f.recognised else None
        out["near_miss"] += 1 if f.near_miss else 0
    if material:
        out["material"] = {t.uid: kn.material_check(kn.consumer_of(t).material_token, material, mode)
                           for t in STATE.parts.values()}
    return out


def precheck_json(settings, mode="warn"):
    """the Run step's pre-check of the uploaded parts with a quantity > 0 (spec 3.7): the part types that fit the box
    in no turn about Z (knapsack_rulepanel.fits_any over the v7 turns of the operator's tilt), the part types that fit
    it only just ('tight': the packer's grid needs a few millimetres more and may leave them unplaced), the files whose
    name says another material than the build's and the files that look like consumer names but could not be read. A
    warning, never a block: Execute asks before it packs a build with unfit parts."""
    used = STATE.used_parts()
    rows = kc.consumer_table([(t.uid, Path(str(t.source)).name) for t in used])
    code = {k: r["code"] for r in rows for k in r["templates"]}
    fits_any = _capable("knapsack_rulepanel", "fits_any")
    out = dict(unfit=[] if fits_any else None, tight=[], material=[], near_miss=[])
    if fits_any is None:
        out["unfit_note"] = "the fit check is not available (knapsack_rulepanel.fits_any is missing)"
    for t in used:
        f = kn.consumer_of(t)
        label = f"{code.get(t.uid, kc.UNASSIGNED_CODE)} {f.part_label}"
        if fits_any is not None:
            B = pc.base_rotation(t.rules)
            fit = fits_any(t, np.eye(3) if B is None else np.asarray(B, float), settings)
            if not fit.get("any_turn", True):
                out["unfit"].append(dict(uid=t.uid, label=label, copies=int(t.qty), need_mm=fit.get("need_mm"),
                                         room_mm=fit.get("room_mm"), text=fit.get("text") or ""))
            elif fit.get("tight"):
                out["tight"].append(dict(uid=t.uid, label=label, copies=int(t.qty), text=fit.get("text") or ""))
        mc = kn.material_check(f.material_token, settings.material, mode)
        if mc["status"] == "mismatch":
            out["material"].append(dict(uid=t.uid, label=label, text=mc["text"], family=mc["family"]))
        if f.near_miss:
            out["near_miss"].append(dict(uid=t.uid, label=label, reason=f.near_miss))
    return out


# ---------- the consumer reports of a job (POST /api/job/<id>/export/consumers): one PDF per consumer, zipped. Which
# PDF belongs to which consumer is kept in <stem>_consumers.json next to the zip (the operator's work folder only), so
# a restarted app serves them again (load_jobs)
def consumer_index_read(path, folder):
    """<stem>_consumers.json -> {files: [{i, key, display, code, path}], skipped: [...]}; None when missing or
    unreadable. A file outside the job folder is not served."""
    try:
        d = json.loads(Path(path).read_text())
        files = []
        for r in d.get("files") or []:
            p = (Path(folder) / str(r["file"])).resolve()
            if Path(folder).resolve() in p.parents and p.is_file():
                files.append(dict(i=str(r["i"]), key=r.get("key"), display=r.get("display"), code=r.get("code"),
                                  path=str(p)))
        return dict(files=files, skipped=list(d.get("skipped") or []))
    except Exception:
        return None


def consumer_reports_json(reports):
    """what the Result step shows of the consumer reports: per written PDF its index, code and name, and the skipped
    consumers with the reason"""
    return dict(n=len(reports["files"]), files=[dict(i=r["i"], code=r.get("code"), display=r.get("display"))
                                                for r in reports["files"]],
                skipped=[dict(code=s.get("code"), display=s.get("display"), reason=s.get("reason"))
                         for s in reports["skipped"]])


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
            return self._json(self._config())
        if p == "/api/parts":
            return self._json([STATE.part_json(STATE.parts[u_]) for u_ in STATE.order])
        if p == "/api/consumers":
            mode = "off" if qs.get("material_check", ["warn"])[0] == "off" else "warn"
            return self._json(consumers_json(qs.get("material", [""])[0] or None, mode))
        if p == "/api/precheck":
            mode = "off" if qs.get("material_check", ["warn"])[0] == "off" else "warn"
            return self._json(precheck_json(request_settings(_qjson(qs, "settings")), mode))
        if p == "/api/branding/logo":
            lf = BRANDING / "logo.png"
            if not lf.is_file():
                return self._json({"error": "no logo"}, 404)
            return self._file(lf)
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
        m = re.match(r"^/api/part/([\w-]+)/rulebook$", p)
        if m:
            return self._part_rulebook(m.group(1), qs)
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
            return self._job_file(m.group(1), m.group(2))
        m = re.match(r"^/api/job/([\w-]+)/consumer/(\d+|u)\.pdf$", p)
        if m:                                       # one consumer report of the last zip export
            return self._job_file(m.group(1), f"consumer_{m.group(2)}")
        return self._json({"error": "not found"}, 404)

    def _config(self):
        """GET /api/config: what the browser needs to start - presets, defaults, the rule book, which optional modules
        are there (the PDF reports, the consumer reports, the rule-book panel) and knapsack 7's fixed values"""
        return dict(app="knapsack", version=VERSION, date=getattr(pc, "__date__", None), busy=bool(STATE.busy),
                    job=STATE.busy, presets=pc.BOX_PRESETS, rules=pc.HP_RULES,
                    emphasis_presets=pc.EMPHASIS_PRESETS, defaults=dict(dataclasses.asdict(pc.Settings()), **v7.V7_DEFAULTS),
                    work=str(STATE.work), rulebook=pr.rulebook_json(), settings_groups=SETTINGS_GROUPS,
                    floor_modes=FLOOR_MODES, run_times=RUN_TIMES, material_check=MATERIAL_CHECK, frames=FRAMES,
                    upload_cap=UPLOAD_CAP,
                    pdf=importlib.util.find_spec("knapsack_report") is not None,
                    parts_report=importlib.util.find_spec("knapsack_report") is not None,
                    nesting_check=hasattr(pc, "detangle_ok"),
                    rate=hasattr(pr, "rate_orientation"),
                    # knapsack 7
                    v7=True, pinned={k: v for k, v in v7.V7_PINNED.items() if k not in ("learned_weights",)},
                    pinned_text=v7.pinned_text(), turn_steps=dict(pr.V7_STEP),
                    # the same text per "Turns about Z" level: the browser shows the one of the step chosen now
                    pinned_texts={lvl: v7.pinned_text(pc.Settings(orient_level=lvl)) for lvl in pr.V7_STEP},
                    consumer_reports=_capable("knapsack_report_consumer", "write_consumer_reports") is not None,
                    rulebook_panel=_capable("knapsack_rulepanel", "panel") is not None,
                    fit_check=_capable("knapsack_rulepanel", "fits_any") is not None,
                    logo=(BRANDING / "logo.png").is_file(), logo_arg=bool(LOGO_ARG), company=company_name(),
                    company_arg=bool(COMPANY_ARG), build_id_max=v7.BUILD_ID_MAX,
                    build_id_message=kn.BUILD_ID_MESSAGE, consumer_unassigned=kc.UNASSIGNED_LEGEND,
                    consumer_none=[kc.UNASSIGNED_COLOR, kc.UNASSIGNED_COLOR_DARK], unique_consumers=kc.UNIQUE,
                    cage_source=pr.CAGE_SRC)

    def _job_file(self, job_id, kind):
        """GET /api/job/<id>/file/<kind> and /api/job/<id>/consumer/<i>.pdf: a file the job has written"""
        job = STATE.jobs.get(job_id)
        if job is None or not job.get("summary"):
            return self._json({"error": "no result"}, 404)
        f = job["summary"].get("files", {}).get(kind)
        if not f:
            return self._json({"error": "no such file"}, 404)
        return self._file(Path(f), None if kind == "glb" else Path(f).name)

    def _part_preview(self, uid, qs):
        """GET /api/part/<uid>/glb?settings=<json>&rules=<json>: the part in the operator's orientation (rules R),
        centred on the floor; X-Explain = explain_terms of that orientation. The rules of the query are used for this
        preview only (the part dialog previews before Apply)."""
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
            finally:
                t.rules = saved
        mm = t.mesh.copy(); T = np.eye(4); T[:3, :3] = R; mm.apply_transform(T)
        shift = -np.array([*(mm.bounds[0][:2] + mm.bounds[1][:2]) / 2, mm.bounds[0][2]])
        mm.apply_translation(shift)
        c = tuple(int(255 * x) for x in STATE.palette_of(t.uid)) + (255,)
        mm.visual = trimesh.visual.ColorVisuals(mm, face_colors=np.tile(c, (len(mm.faces), 1)))
        data = trimesh.Scene(mm).export(file_type="glb")
        ex = [[k, rid, round(v, 3), round(w, 3), round(c_, 3)] for k, rid, v, w, c_ in explain]
        return self._send(data, "model/gltf-binary", 200, {
            "X-HP-Penalty": f"{pen:.3f}", "X-HP-Terms": json.dumps(clean(terms)), "X-Explain": json.dumps(clean(ex)),
            "X-Extents": json.dumps([round(float(x), 1) for x in mm.extents]),
            "X-Rotation": json.dumps(np.round(R, 6).tolist()), "X-Translation": json.dumps(np.round(shift, 4).tolist()),
            "X-Classes": json.dumps(t.info.get("classes", []))})

    @staticmethod
    def _preview_args(t, qs):
        """settings and part rules of a preview query (settings=<json>&rules=<json>) and their cache key; the settings
        with knapsack 7's pinned values (request_settings), the rules coerced (part_rules)"""
        try:
            sd = json.loads(qs.get("settings", ["{}"])[0] or "{}")
            if not isinstance(sd, dict):
                raise ValueError("settings: JSON object expected")
            sd.setdefault("orient_level", v7.V7_DEFAULTS["orient_level"])
            rq = json.loads(qs.get("rules", ["null"])[0] or "null")
            rules = part_rules(rq if isinstance(rq, dict) else t.rules)
        except (ValueError, TypeError, AttributeError) as ex:
            raise Refused(400, f"bad preview query: {ex}")
        s = request_settings(sd)
        return s, rules, json.dumps([sd, rules], sort_keys=True, default=str)

    def _part_issues(self, uid, qs):
        """GET /api/part/<uid>/issues?orient=best|imported&settings=<json>&rules=<json> -> the issue map of the part in
        the operator's orientation (best) or as imported (mask: base64 uint16 per face of mesh.glb, R), its penalty and
        the problems of the whole part. Same query as the preview."""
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
        d.update(orient=orient, penalty=round(float(pen), 4), part=part_problems(explain), explain=ex,
                 top=ex[0] if ex and ex[0]["contribution"] > 0 else None)
        return self._json(d)

    def _part_rate(self, uid, qs):
        """GET /api/part/<uid>/rate?R=<9 numbers>&mask=0|1&xsec=0|1&settings=<json>&rules=<json> -> the rating of the
        part in rotation R (rate_json; R omitted: as imported), with the settings and rules of the query as the
        preview and the issue map take them. Kept for the API; the part dialog uses /rulebook."""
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

    def _part_rulebook(self, uid, qs):
        """GET /api/part/<uid>/rulebook?R=<9 numbers>&full=0|1&settings=<json> -> the rule-book panel of the part in
        rotation R (knapsack_rulepanel.panel: status, value and sources per rule, the tilt readout, the fit in the box,
        with full=1 the issue mask). R omitted: the part's own (rules R, else as imported). R is never put into the
        rules of the rating template (spec 3.4, engine risk R15): the template is cached per part and settings only,
        so turning the part costs no new analysis. 501 while knapsack_rulepanel is not there."""
        t0 = time.perf_counter()
        t = STATE.parts.get(uid)
        if t is None:
            return self._json({"error": "unknown part"}, 404)
        panel = _capable("knapsack_rulepanel", "panel")
        if panel is None:
            return self._json({"error": "the rule-book panel is not available (knapsack_rulepanel.panel is missing)"},
                              501)
        R = rot_query(qs)
        if R is None:
            B = pc.base_rotation(t.rules)
            R = np.eye(3) if B is None else np.asarray(B, float)
        full = bool(_qint(qs, "full", 1, lo=0, hi=1))
        sd = _qjson(qs, "settings")
        sd.setdefault("orient_level", v7.V7_DEFAULTS["orient_level"])
        s = request_settings(sd)
        rules = {k: v for k, v in part_rules(t.rules).items() if k != "R"}
        c = rate_part(t, s, rules, json.dumps(["panel", sd, rules], sort_keys=True, default=str))
        d = panel(c, np.asarray(R, float), s, full)
        d = dict(d, uid=uid)
        d.setdefault("R", np.round(np.asarray(R, float), 9).tolist())
        d["ms"] = round(1000 * (time.perf_counter() - t0), 1)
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
        if p == "/api/shutdown":                       # a newer start of knapsack 7 takes over the port
            if self.headers.get(MAJOR_HEADER) != MAJOR:  # a knapsack 6 start (or anything else) never stops this one
                return self._json({"error": f"only a knapsack {MAJOR} start may stop this window "
                                            f"(header {MAJOR_HEADER}: {MAJOR})"}, 403)
            if STATE.busy:
                return self._json({"error": "a packing job is running"}, 409)
            self._json(dict(ok=True))
            print("knapsack: another knapsack window took over - this one stops now.")
            threading.Thread(target=SERVER.shutdown, daemon=True).start()
            return
        if p == "/api/upload":
            name = Path(unquote(qs.get("name", ["part.stl"])[0])).name     # kept exactly: the consumer is read from it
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
                    t.rules = part_rules({})                 # as imported: upright, no R
                    STATE.add_part(t)
                    out.append(STATE.part_json(t))
            return self._json(out)
        if p == "/api/pack":
            return self._pack()
        m = re.match(r"^/api/job/([\w-]+)/export/(step|3mf|png|pdf|parts|measure|consumers)$", p)
        if m:
            return self._export(m.group(1), m.group(2))
        m = re.match(r"^/api/part/([\w-]+)/rules$", p)
        if m and m.group(1) in STATE.parts:                     # {orientation, R, grouping, qty?}: the part's settings
            d = self._jbody()
            t, rules = STATE.parts[m.group(1)], part_rules(d)
            try:
                qty = int(np.clip(int(d["qty"]), 0, 9999)) if d.get("qty") is not None else t.qty
            except (TypeError, ValueError):
                return self._json({"error": "qty: a whole number expected"}, 400)
            with STATE.preview_lock:                                # a preview sets the part's rules for a moment
                t.rules, t.qty = rules, qty
            why = v7.rotation_problem(d.get("R"))
            return self._json(dict(ok=True, rules=rules, qty=qty,
                                   **({"warning": f"R dropped ({why}): the part is packed as imported"} if why else {})))
        m = re.match(r"^/api/job/([\w-]+)/cancel$", p)
        if m and m.group(1) in STATE.jobs:
            STATE.jobs[m.group(1)]["cancel"] = True
            return self._json(dict(ok=True))
        if p == "/api/branding/logo":
            return self._logo_upload()
        return self._json({"error": "not found"}, 404)

    def _pack(self):
        """POST /api/pack {settings, parts: [{uid, qty, rules?}], meta: {build_id, printer, material_check, company},
        mesh_in_step} -> {id}. The build ID (default build_YYYYMMDD_HHMM, local time) becomes the job's name; 400 when it
        is not valid or contains a consumer's name or order number (it appears in every consumer's report)."""
        payload = self._jbody()
        meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
        used = [STATE.parts[p["uid"]] for p in payload.get("parts") or []
                if isinstance(p, dict) and p.get("uid") in STATE.parts and int(p.get("qty") or 0) > 0]
        build_id, err = build_id_of(payload, file_names(used))
        if err:
            return self._json({"error": err, "field": "build_id"}, 400)
        if "company" in meta and not COMPANY_ARG:              # Build > Advanced: kept for the next start
            set_company(meta.get("company"))
        job_id = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:4]
        name = re.sub(r"[^\w.-]+", "_", build_id)[:80] or "build"
        with STATE.lock:                                # one job at a time: check and claim in one step
            if STATE.busy:
                return self._json({"error": "a packing job is already running"}, 409)
            STATE.jobs[job_id] = new_job(name=name, meta=run_meta(payload, build_id))
            STATE.busy = job_id
        threading.Thread(target=run_job, args=(job_id, payload), daemon=True).start()
        return self._json(dict(id=job_id, frames_supported=FRAMES, build_id=build_id))

    def _logo_upload(self):
        """POST /api/branding/logo (body: a PNG or JPEG, at most 4 MB) -> stored as ~/.knapsack7/branding/logo.png for
        the reports' header (spec 5.12); an image matplotlib cannot read answers 400"""
        n = self._length(LOGO_CAP)
        data = self.rfile.read(n) if n else b""
        if len(data) < n or not data:
            return self._json({"error": "no image in the request"}, 400)
        try:
            import matplotlib.image as mpimg
            img = mpimg.imread(io.BytesIO(data), format="png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "jpg")
            if img.ndim not in (2, 3) or min(img.shape[:2]) < 8:
                raise ValueError("too small")
        except Exception as ex:
            return self._json({"error": f"the logo must be a PNG or JPEG image ({type(ex).__name__})"}, 400)
        BRANDING.mkdir(parents=True, exist_ok=True)
        tmp = BRANDING / "logo.tmp.png"
        mpimg.imsave(tmp, img)
        os.replace(tmp, BRANDING / "logo.png")
        return self._json(dict(ok=True, width=int(img.shape[1]), height=int(img.shape[0])))

    def _export(self, job_id, kind):
        """POST /api/job/<id>/export/<kind>: write a file of the job (STEP, 3MF, PNG, the operator report, the part
        reports, the consumer reports) once; later calls answer with the written file. 'incomplete' names the steps
        and sections the operator report was written without (they failed: knapsack_report's last_info)"""
        job = STATE.jobs.get(job_id)
        if job is None or not job.get("summary"):
            return self._json({"error": "no result"}, 404)
        files = job["summary"].setdefault("files", {})
        if files.get(kind) and Path(files[kind]).exists():
            d = dict(ok=True, url=f"/api/job/{job_id}/file/{kind}", seconds=0)
            if kind == "consumers":
                d.update(job["summary"].get("consumer_reports") or {})
            return self._json(d)
        if "placed" not in job:                         # restored jobs keep no placement (a live one may place none)
            return self._json({"error": "this result is no longer in memory (restored from disk or an older job) - "
                                        "pack again to export"}, 410)
        if not job["placed"] and kind not in REPORT_KINDS:
            return self._json({"error": f"no part was placed - nothing to export as {kind.upper()} "
                                        f"(the PDF report lists the unplaced parts)"}, 409)
        if kind == "consumers":
            return self._export_consumers(job_id, job)
        if kind in REPORT_KINDS:
            try:
                kr = importlib.import_module("knapsack_report")
                if kind != "pdf":
                    kr.write_part_report_pdf             # an older report module has no part reports
            except Exception as ex:
                return self._json({"error": f"{'PDF report' if kind == 'pdf' else 'part reports'} not available: "
                                            f"knapsack_report could not be loaded ({type(ex).__name__}: {ex})"}, 501)
        incomplete = []
        with job["export_lock"]:
            t0 = time.time()
            if kind in REPORT_KINDS:
                out = Path(job["out"])
                args = (job["summary"], job["placed"], job["unplaced"], job["templates"], job["settings"])
                try:
                    rows = job_audit(job)                 # the rule audit once for all reports
                    if kind == "pdf":
                        path = out.parent / (out.stem + "_report.pdf")
                        kw = dict(meta=report_meta(job)) if _takes(kr.write_report_pdf, "meta") else {}
                        f = {"pdf": kr.write_report_pdf(*args, str(path), audit=rows, title=job["name"], **kw) or str(path)}
                        # the report is written without the steps and sections that raised: say which
                        info = getattr(kr.write_report_pdf, "last_info", None) or {}
                        incomplete = [str(x) for x in info.get("failed") or []]
                        if incomplete:
                            job["log"].append("PDF report: written without " + ", ".join(incomplete)
                                              + " (they failed, see the server log)")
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
        return self._json(dict(ok=True, url=f"/api/job/{job_id}/file/{kind}", seconds=round(time.time() - t0, 1),
                               **(dict(incomplete=incomplete) if incomplete else {})))

    def _export_consumers(self, job_id, job):
        """the consumer reports (spec 3.9): one PDF per consumer of summary.consumers (and one for the files without a
        consumer name), zipped into <stem>_consumers.zip; files consumer_<i> (i = the row of summary.consumers, 'u' for
        Unassigned) and <stem>_consumers.json, which keeps which PDF is whose. A consumer whose report could not be
        written is in 'skipped' (the others are written); 500 only when none could be written. Exception texts stay in
        the server log: they can carry another consumer's part names."""
        write = _capable("knapsack_report_consumer", "write_consumer_reports")
        if write is None:
            return self._json({"error": "consumer reports not available (knapsack_report_consumer."
                                        "write_consumer_reports is missing)"}, 501)
        summary, files = job["summary"], job["summary"].setdefault("files", {})
        with job["export_lock"]:
            t0 = time.time()
            out = Path(job["out"])
            zp = out.parent / f"{out.stem}_consumers.zip"
            try:
                res = write(summary, job["placed"], job["unplaced"], job["templates"], job["settings"],
                            out_dir=out.parent / "consumers", build=job["name"], audit=job_audit(job),
                            meta=report_meta(job), zip_path=zp)
            except Exception as ex:
                job["log"].append(traceback.format_exc())
                return self._json({"error": f"consumer reports failed: {type(ex).__name__} (see the log)"}, 500)
            rows = summary.get("consumers") or []
            index = {r.get("key"): (str(i) if r.get("key") is not None else "u") for i, r in enumerate(rows)}
            by_key = {r.get("key"): r for r in rows}
            written = []
            for r in res.get("files") or []:
                pth = Path(str(r.get("path") or ""))
                if r.get("key") not in index or not pth.is_file():
                    continue
                written.append(dict(i=index[r["key"]], key=r.get("key"), display=r.get("display"), code=r.get("code"),
                                    file=os.path.relpath(pth, zp.parent), path=str(pth)))
            skipped = []
            for s in res.get("skipped") or []:
                row = by_key.get(s.get("key"), {})
                skipped.append(dict(key=s.get("key"), code=s.get("code") or row.get("code"),
                                    display=s.get("display") or row.get("display"), reason=s.get("reason")))
            if not written or not res.get("zip") or not Path(res["zip"]).is_file():
                return self._json({"error": "no consumer report could be written (see the log)",
                                   "skipped": consumer_reports_json(dict(files=[], skipped=skipped))["skipped"]}, 500)
            index_file = zp.with_name(f"{out.stem}_consumers.json")
            index_file.write_text(json.dumps(dict(files=[{k: w[k] for k in ("i", "key", "display", "code", "file")}
                                                         for w in written], skipped=skipped), indent=1))
            for k in [k for k in files if k.startswith("consumer_")]:
                files.pop(k)
            files["consumers"] = str(res["zip"])
            files.update({f"consumer_{w['i']}": w["path"] for w in written})
            reports = dict(files=written, skipped=skipped)
            summary["consumer_reports"] = consumer_reports_json(reports)
        return self._json(dict(ok=True, url=f"/api/job/{job_id}/file/consumers", seconds=round(time.time() - t0, 1),
                               **summary["consumer_reports"]))

    def _delete(self):
        p = urlparse(self.path).path
        if p == "/api/branding/logo":
            f = BRANDING / "logo.png"
            if f.exists():
                f.unlink()
            return self._json(dict(ok=True))
        m = re.match(r"^/api/part/([\w-]+)$", p)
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
    """Bind the port, else the next free one of PORT_SCAN. A knapsack 7 window that is idle on a busy port is asked to
    stop (POST /api/shutdown with X-Knapsack-Major: 7) and the port is taken over; a knapsack 6 window, a busy one or
    another program keeps its port, and the next one is tried. So a 7.x start never stops a 6.x window."""
    for p in range(port, port + PORT_SCAN):
        try:
            return ThreadingHTTPServer((host, p), Handler), p
        except OSError as ex:
            if ex.errno not in (errno.EADDRINUSE, 48, 98, 10048):
                raise
        other = _knapsack_at(host, p)
        same = bool(other) and str(other.get("version") or "").startswith(MAJOR + ".")
        if same and not other.get("busy"):
            import urllib.request
            try:
                urllib.request.urlopen(urllib.request.Request(f"http://{host}:{p}/api/shutdown", method="POST",
                                                              headers={CLIENT_HEADER: "1", MAJOR_HEADER: MAJOR}),
                                       timeout=3).read()
                for _ in range(30):
                    time.sleep(0.2)
                    try:
                        return ThreadingHTTPServer((host, p), Handler), p
                    except OSError:
                        pass
            except Exception:
                pass
        if other:
            v = other.get("version")
            print(f"knapsack: port {p} is used by another knapsack window "
                  f"({'version ' + v if v else 'older version'}{', packing' if other.get('busy') else ''}) - using the "
                  f"next port. Close that window to stop it.")
        else:
            print(f"knapsack: port {p} is used by another program - trying the next one.")
    raise SystemExit(f"knapsack: no free port between {port} and {port + PORT_SCAN - 1}")


def serve(work=None, host="127.0.0.1", port=DEFAULT_PORT):
    """set up the app state and bind the server: (server, port). The caller runs server.serve_forever() (the testbench
    and the tests use this for their in-process server; port 0 = any free port)."""
    global STATE, SERVER
    work = Path(work) if work else Path(tempfile.mkdtemp(prefix="knapsack7_"))
    STATE = State(work)
    if port == 0:
        srv = ThreadingHTTPServer((host, 0), Handler); port = srv.server_address[1]
    else:
        srv, port = bind(host, port)
    SERVER = srv
    return srv, port


def main():
    global LOGO_ARG, COMPANY_ARG
    ap = argparse.ArgumentParser(description="knapsack 7 browser interface")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT,
                    help=f"port (default {DEFAULT_PORT}; when busy the next free one up to {DEFAULT_PORT + PORT_SCAN - 1})")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--work", help="work folder for uploads and results (default: a temp folder)")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--logo", metavar="PNG", help="logo for the reports' header (PNG, transparent background, at least "
                                                   "1200 px wide); default: the one uploaded in the app")
    ap.add_argument("--company", help="company name for the PDF author and the consumer reports' footer; default: the "
                                      "one set in the app")
    a = ap.parse_args()
    if a.logo and not Path(a.logo).is_file():
        print(f"knapsack: --logo {a.logo}: no such file - the reports use the logo set in the app, if any")
    LOGO_ARG = a.logo if a.logo and Path(a.logo).is_file() else None
    COMPANY_ARG = (a.company or "").strip()[:COMPANY_MAX] or None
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
