#!/usr/bin/env python3
"""
packbox app - local browser interface for packbox.

    python packbox_app.py            -> opens http://127.0.0.1:8765 in your browser
    python packbox_app.py --port 9000 --no-browser

Step flow: drop STEP / STL / 3MF files (each part opens its settings popup), set up the build, press Execute. While the
engine packs, the build room shows the parts moving (live frames); the result has the downloads incl. the PDF report.
Everything runs locally on this PC; uploaded parts and results live in a temporary work folder (shown in the console).
"""
from __future__ import annotations

import argparse, base64, bisect, dataclasses, errno, importlib, importlib.util, inspect, ipaddress, json, math, mimetypes, re, \
    shutil, tempfile, threading, time, traceback, uuid, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

import numpy as np
import trimesh
import packbox_core as pc
import packbox_rules as pr

WEB = Path(__file__).parent / "web"
VERSION = pc.__version__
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
CLIENT_HEADER = "X-Packbox"
SIMPLE_TYPES = ("", "text/plain", "application/x-www-form-urlencoded", "multipart/form-data")
JSON_CAP = 32_000_000            # largest JSON request body (face roles with their face ids included)
UPLOAD_CAP = 1_000_000_000       # largest part file of an upload
FACE_ROLE_COLORS = {"cosmetic": "#ec4899", "datum": "#22c55e", "text_embossed": "#f59e0b", "text_debossed": "#8b5cf6",
                    "groove": "#06b6d4"}
FLOOR_MODES = {"auto": "Auto: floor first only when the volume is scarce", "always": "Always floor first",
               "off": "Off: no floor preference"}
RULE_PRIORITIES = {"hp": "HP guide first (HP56)", "shop": "Shop handbook first (SH)"}
# which settings belong to which step / block of the browser flow (DESIGN 4.2)
SETTINGS_GROUPS = {
    "build": ["box", "material", "print_profile", "gap", "wall_xy", "wall_z", "wall_top", "dense_gap", "priority",
              "emphasis", "rule_priority", "floor_mode", "quality", "grouping", "zstagger_mm", "diag_finish", "diag_min",
              "diag_max", "cage_small", "cage_volume", "cage_bar", "cage_gap", "dense_wall", "big_part_mm", "thin_wall_mm"],
    "run": ["orient_level", "search", "attempts", "optimizer_time", "compact", "compact_time", "cross_section",
            "cs_extra_height", "cs_time", "workers", "mesh_in_step"],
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
        self.orient_cache: dict[tuple, tuple] = {}       # (uid, orient, settings + rules) -> orientation, penalty, terms
        self.busy = None
        self.load_jobs()

    def load_jobs(self):
        """finished jobs of an earlier session in the same work folder (python packbox_app.py --work DIR)"""
        for rep in sorted((self.work / "jobs").glob("*/*_report.json")):
            try:
                summ = json.loads(rep.read_text())
                stem = rep.name[:-len("_report.json")]
                d = rep.parent
                files = {k: str(d / f) for k, f in (("step", stem + ".step"), ("3mf", stem + ".3mf"), ("glb", stem + "_view.glb"),
                                                     ("csv", stem + "_report.csv"), ("json", stem + "_report.json"),
                                                     ("png", stem + "_preview.png"), ("pdf", stem + "_report.pdf"))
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
PART_RULE_KEYS = ("orientation", "critical", "priority", "emphasis", "quality", "gap", "holes_critical", "grouping",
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


def part_rules(p):
    """per-part settings from the browser; empty / 'build' values fall back to the build settings"""
    r = dict(orientation=p.get("orientation", "auto") or "auto", critical=bool(p.get("critical", False)))
    if r["orientation"] not in pc.ORIENT_RULES:
        r["orientation"] = "auto"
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
    geometry, issue map); older ones keep summary, log and files, like a job restored from disk"""
    done = sorted((j for j in list(STATE.jobs.values()) if j["status"] != "running"), key=lambda j: j["t0"])
    for j in done[:-KEEP_JOBS]:
        with j.get("export_lock") or threading.Lock():      # an export or issue map being made finishes first
            for k in ("placed", "unplaced", "templates", "out", "issues"):
                j.pop(k, None)
            j["tmap"], j["geom"] = {}, {}
        with j["flock"]:
            j["frames"], j["n_layout"] = [], 0


def run_job(job_id, payload):
    job = STATE.jobs[job_id]
    try:
        settings = pc.Settings.from_dict(payload.get("settings", {}))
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
    """orientation of the part preview: the rule book's best one (auto / upright), else as imported; with its
    penalty, the terms and their explanation (rule ids, weights, contributions)"""
    prio = pc.part_weights(t, settings)
    if t.rules.get("orientation", "auto") in ("auto", "upright"):
        R, pen, terms = pc.Packer(settings).best_orientation(t)
    else:
        R = np.eye(3)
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


# ---------- issue map (packbox_rules.issue_map): a bit per problem and face. The face order is the one of the part's
# mesh, i.e. of /api/part/<uid>/mesh.glb and /api/job/<id>/geom/<key>.glb; the mask travels as base64 of uint16 (LE).
FACE_TERMS = ("stair", "top", "first", "bleed", "thinwall", "smallup", "cyl", "faces", "tiger")   # terms the map colours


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
    d = pr.issue_map(t, R, settings)
    return dict(faces=int(len(d["mask"])), mask=mask_b64(d["mask"]), issues=clean(d["issues"]), precedence=d["precedence"],
                R=np.round(np.asarray(R, float), 6).tolist())


def job_issues(job):
    """the issue map of every placed part in its build orientation: per template key the distinct orientations
    (variants: mask, problem shares, part problems), per copy {name, key, v, m}; the cage stays neutral (no variants)"""
    s = job["settings"]
    tmpl, copies = {}, []
    for p in job["placed"]:
        t = p.template
        key = t.uid or t.name
        e = tmpl.setdefault(key, dict(name=t.name, faces=int(len(t.mesh.faces)), area=round(float(t.mesh.area), 2), variants=[],
                                      _idx={}))
        m = np.eye(4); m[:3, :3] = p.R; m[:3, 3] = p.t
        v = None
        if "cage" not in (t.info.get("classes") or []):
            rk = np.round(np.asarray(p.R, float), 3).tobytes()
            v = e["_idx"].get(rk)
            if v is None:
                prio = pc.part_weights(t, s)
                pen, terms = pc.hp_penalty(t, p.R, prio, with_xsec=True)
                d = issue_json(t, p.R, s)
                d.update(penalty=round(float(pen), 4), part=part_problems(pc.explain_terms(terms, prio)))
                v = e["_idx"][rk] = len(e["variants"])
                e["variants"].append(d)
        copies.append(dict(name=p.name, key=key, v=v, m=_round_m(m)))
    for e in tmpl.values():
        e.pop("_idx")
    return dict(templates=tmpl, placed=copies)


class Refused(Exception):
    """a request answered with an HTTP error code (bad Host / origin, body too large ...) instead of a 500"""
    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


class Handler(BaseHTTPRequestHandler):
    server_version = "packbox/3"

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
        bound to all interfaces). Cross-site requests: a POST / DELETE needs the X-Packbox header or a non-simple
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
            raise Refused(403, f"unknown host {host!r}: open packbox at http://127.0.0.1:{port}/")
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
            return self._json(dict(app="packbox", version=VERSION, busy=bool(STATE.busy), job=STATE.busy, presets=pc.BOX_PRESETS,
                                   priorities=pc.PRIORITY_LABELS, orient_rules=pc.ORIENT_RULES, rules=pc.HP_RULES,
                                   goals=pc.GOAL_LABELS, emphasis_presets=pc.EMPHASIS_PRESETS,
                                   defaults=dataclasses.asdict(pc.Settings()), work=str(STATE.work),
                                   rulebook=pr.rulebook_json(), settings_groups=SETTINGS_GROUPS,
                                   face_role_colors=FACE_ROLE_COLORS, floor_modes=FLOOR_MODES,
                                   rule_priorities=RULE_PRIORITIES, frames=FRAMES, upload_cap=UPLOAD_CAP,
                                   pdf=importlib.util.find_spec("packbox_report") is not None))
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
            since = int(qs.get("since", ["0"])[0])                 # log lines are numbered from the job's start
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
        m = re.match(r"^/api/job/([\w-]+)/issues$", p)
        if m:
            return self._job_issues(m.group(1))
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
            return self._file(Path(f), None if m.group(2) == "glb" else Path(f).name)
        return self._json({"error": "not found"}, 404)

    def _part_preview(self, uid, qs):
        """GET /api/part/<uid>/glb?settings=<json>&rules=<json>: the part in its rule-book orientation, centred on the
        floor; X-Explain = explain_terms of that orientation. The rules of the query are used for this preview only
        (the part popup previews before Confirm); v2 queries (priority, look, accuracy, mechanical) still work."""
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
            h = FACE_ROLE_COLORS.get(role, "#ec4899")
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
            "X-Classes": json.dumps(t.info.get("classes", []))})

    @staticmethod
    def _preview_args(t, qs):
        """settings and part rules of a preview query (settings=<json>&rules=<json>; v2: priority, look, accuracy,
        mechanical, orientation) and their cache key"""
        sd = json.loads(qs.get("settings", ["{}"])[0] or "{}")
        if not sd:
            sd = dict(priority=qs.get("priority", ["balanced"])[0], emphasis={g: float(qs.get(g, [50])[0]) for g in pc.GOALS})
        sd.setdefault("orient_level", "normal")
        rq = json.loads(qs.get("rules", ["null"])[0] or "null")
        rules = part_rules(rq) if isinstance(rq, dict) else dict(t.rules, orientation=qs.get("orientation", [t.rules.get("orientation", "auto")])[0])
        return pc.Settings.from_dict(sd), rules, json.dumps([sd, rules], sort_keys=True, default=str)

    def _part_issues(self, uid, qs):
        """GET /api/part/<uid>/issues?orient=best|imported&settings=<json>&rules=<json> -> the issue map of the part in
        the rule-book orientation or as imported (mask: base64 uint16 per face of mesh.glb, R), its penalty and the
        problems of the whole part. Same query as the preview: the popup shows the state before Confirm."""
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
        d.update(orient=orient, penalty=round(float(pen), 4), part=part_problems(explain))
        return self._json(d)

    def _job_issues(self, job_id):
        """GET /api/job/<id>/issues -> job_issues of the finished job (computed once, on the first request)"""
        job = STATE.jobs.get(job_id)
        if job is None or not job.get("summary"):
            return self._json({"error": "no result"}, 404)
        if "placed" not in job:                         # restored jobs keep no placement (a live one may place none)
            return self._json({"error": "this result is no longer in memory (restored from disk or an older job) - "
                                        "pack again to see its issue map"}, 410)
        with job["export_lock"]:
            if job.get("issues") is None:
                job["issues"] = json.dumps(clean(job_issues(job)), separators=(",", ":")).encode()
        return self._send(job["issues"], "application/json")

    def _frames(self, job_id, qs):
        """GET /api/job/<id>/frames?since=N -> {frames, next, more, status, supported}; N = the "next" of the last call"""
        job = STATE.jobs.get(job_id)
        if job is None:
            return self._json({"error": "unknown job"}, 404)
        since = int(qs.get("since", ["0"])[0])
        limit = int(np.clip(int(qs.get("limit", [FRAME_PAGE])[0]), 1, 2000))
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
        if p == "/api/shutdown":                       # a newer start of packbox takes over the port
            if STATE.busy:
                return self._json({"error": "a packing job is running"}, 409)
            self._json(dict(ok=True))
            print("packbox: another packbox window took over - this one stops now.")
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
        m = re.match(r"^/api/job/([\w-]+)/export/(step|3mf|png|pdf)$", p)
        if m:
            return self._export(m.group(1), m.group(2))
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
        return self._json({"error": "not found"}, 404)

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
        files = job["summary"].setdefault("files", {})
        if files.get(kind) and Path(files[kind]).exists():
            return self._json(dict(ok=True, url=f"/api/job/{job_id}/file/{kind}", seconds=0))
        if "placed" not in job:                         # restored jobs keep no placement (a live one may place none)
            return self._json({"error": "this result is no longer in memory (restored from disk or an older job) - "
                                        "pack again to export"}, 410)
        if not job["placed"] and kind != "pdf":
            return self._json({"error": f"no part was placed - nothing to export as {kind.upper()} "
                                        f"(the PDF report lists the unplaced parts)"}, 409)
        if kind == "pdf":
            try:
                write_pdf = importlib.import_module("packbox_report").write_report_pdf
            except Exception as ex:
                return self._json({"error": f"PDF report not available: packbox_report could not be loaded "
                                            f"({type(ex).__name__}: {ex})"}, 501)
        with job["export_lock"]:
            t0 = time.time()
            if kind == "pdf":
                path = Path(job["out"]).parent / (Path(job["out"]).stem + "_report.pdf")
                try:
                    f = {"pdf": write_pdf(job["summary"], job["placed"], job["unplaced"], job["templates"], job["settings"],
                                          str(path), title=job["name"]) or str(path)}
                except Exception as ex:
                    job["log"].append(traceback.format_exc())
                    return self._json({"error": f"PDF report failed: {type(ex).__name__}: {ex}"}, 500)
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


def _packbox_at(host, port):
    """config of a packbox already running on that port, or None"""
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/config", timeout=1.5) as r:
            d = json.loads(r.read())
            return d if "presets" in d else None
    except Exception:
        return None


def bind(host, port):
    """Bind the port. If an idle packbox (2.1+) already runs there, it is asked to stop and the port is taken over;
    an older packbox or another program keeps its port and the next free one is used."""
    for p in range(port, port + 20):
        try:
            return ThreadingHTTPServer((host, p), Handler), p
        except OSError as ex:
            if ex.errno not in (errno.EADDRINUSE, 48, 98, 10048):
                raise
        other = _packbox_at(host, p)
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
            print(f"packbox: port {p} is used by another packbox window "
                  f"({'version ' + other['version'] if other.get('version') else 'older version'}"
                  f"{', packing' if other.get('busy') else ''}) - using the next port. Close that window to stop it.")
        else:
            print(f"packbox: port {p} is used by another program - trying the next one.")
    raise SystemExit(f"packbox: no free port between {port} and {port + 19}")


def serve(work=None, host="127.0.0.1", port=8765):
    """set up the app state and bind the server: (server, port). The caller runs server.serve_forever() (the testbench
    uses this for its in-process API test; port 0 = any free port)."""
    global STATE, SERVER
    work = Path(work) if work else Path(tempfile.mkdtemp(prefix="packbox_"))
    STATE = State(work)
    if port == 0:
        srv = ThreadingHTTPServer((host, 0), Handler); port = srv.server_address[1]
    else:
        srv, port = bind(host, port)
    SERVER = srv
    return srv, port


def main():
    ap = argparse.ArgumentParser(description="packbox browser interface")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--work", help="work folder for uploads and results (default: a temp folder)")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    srv, port = serve(a.work, a.host, a.port)
    url = f"http://{a.host}:{port}/"
    print(f"packbox {VERSION} running at {url}   (work folder: {STATE.work})   Ctrl+C or close this window to stop")
    if not a.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("bye")


if __name__ == "__main__":
    main()
