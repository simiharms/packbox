#!/usr/bin/env python3
"""
packbox app - local browser interface for packbox.

    python packbox_app.py            -> opens http://127.0.0.1:8765 in your browser
    python packbox_app.py --port 9000 --no-browser

Drop STEP / STL / 3MF files, set quantities and sliders, press "Pack". Everything runs locally on this PC;
uploaded parts and results live in a temporary work folder (shown in the console).
"""
from __future__ import annotations

import argparse, errno, json, math, mimetypes, os, re, shutil, tempfile, threading, time, traceback, uuid, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse, parse_qs, unquote

import numpy as np
import trimesh
import packbox_core as pc

WEB = Path(__file__).parent / "web"
VERSION = pc.__version__
SERVER = None
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("model/gltf-binary", ".glb")


class State:
    def __init__(self, work: Path):
        self.work = work
        (work / "uploads").mkdir(parents=True, exist_ok=True)
        (work / "jobs").mkdir(parents=True, exist_ok=True)
        self.parts: dict[str, pc.Template] = {}
        self.order: list[str] = []
        self.jobs: dict[str, dict] = {}
        self.lock = threading.Lock()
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
                                                     ("png", stem + "_preview.png")) if (d / f).exists()}
                summ["files"] = files
                self.jobs[d.name] = dict(status="done", log=[], cancel=False, t0=rep.stat().st_mtime, summary=summ)
            except Exception:
                pass

    def part_json(self, t: pc.Template):
        i = {k: v for k, v in t.info.items() if not k.startswith("_")}
        return dict(uid=t.uid, name=t.name, source=Path(t.source).name, qty=t.qty, rules=t.rules, info=i,
                    color=self.color_of(t.uid))

    def color_of(self, uid):
        idx = self.order.index(uid) if uid in self.order else 0
        c = pc.PALETTE[idx % len(pc.PALETTE)]
        return "#%02x%02x%02x" % tuple(int(255 * x) for x in c)


STATE: State = None
PART_RULE_KEYS = ("orientation", "critical", "priority", "emphasis", "quality", "gap", "holes_critical", "cosmetic")


def part_rules(p):
    """per-part settings from the browser; empty / 'build' values fall back to the build settings"""
    r = dict(orientation=p.get("orientation", "auto") or "auto", critical=bool(p.get("critical", False)))
    if p.get("priority") and p["priority"] != "build":
        r["priority"] = p["priority"]
        if p["priority"] == "custom" and isinstance(p.get("emphasis"), dict):
            r["emphasis"] = {g: float(p["emphasis"].get(g, 0)) for g in pc.GOALS}
    if p.get("quality") not in (None, "", "build"):
        r["quality"] = float(p["quality"])
    if p.get("gap") not in (None, "", 0, "0"):
        r["gap"] = float(p["gap"])
    if p.get("holes_critical"):
        r["holes_critical"] = True
    if p.get("cosmetic"):
        r["cosmetic"] = [[float(x) for x in n] for n in p["cosmetic"]][:6]
    return r


def clean(o):
    """JSON for the browser: no NaN / Infinity (JSON.parse rejects them)"""
    if isinstance(o, float):
        return o if math.isfinite(o) else None
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, (np.floating, np.integer)):
        return clean(o.item())
    return o


def run_job(job_id, payload):
    job = STATE.jobs[job_id]
    try:
        settings = pc.Settings.from_dict(payload.get("settings", {}))
        templates = []
        for p in payload.get("parts", []):
            t = STATE.parts.get(p["uid"])
            if t is None or int(p.get("qty", 0)) <= 0:
                continue
            t.qty = int(p["qty"])
            t.rules = part_rules(p)
            templates.append(t)
        # palette order = table order, so viewer colours match the table
        templates.sort(key=lambda t: STATE.order.index(t.uid))
        if not templates:
            raise ValueError("no parts with quantity > 0")
        out = STATE.work / "jobs" / job_id / payload.get("name", "build")

        def log(msg):
            job["log"].append(msg)
            del job["log"][:-400]

        def progress(d):
            job["progress"] = d

        mis = payload.get("mesh_in_step", "tessellated")
        # only the 3D view and the reports now; STEP / 3MF / preview image are made when their download is pressed
        summary, placed, unplaced = pc.pack(templates, settings, out, mis, preview=False, log=log, progress=progress,
                                            cancel=lambda: job["cancel"], formats=())
        tlist, ids = [], set()
        for t in list(templates) + [p.template for p in placed]:   # table order first, then e.g. the generated cage
            if id(t) not in ids:
                ids.add(id(t)); tlist.append(t)
        job.update(placed=placed, templates=tlist, settings=settings, out=out, mesh_in_step=mis, export_lock=threading.Lock())
        # keep colours consistent with the parts table
        summary["colors"] = {t.name: STATE.color_of(t.uid) for t in templates}
        job["summary"] = json.loads(json.dumps(summary, default=float))
        job["status"] = "done"
    except pc.Cancelled:
        job["status"] = "cancelled"
    except Exception as ex:
        job["status"] = "error"
        job["error"] = f"{type(ex).__name__}: {ex}"
        job["log"].append(traceback.format_exc())
    finally:
        STATE.busy = None


class Handler(BaseHTTPRequestHandler):
    server_version = "packbox/2"

    def log_message(self, fmt, *args):
        pass

    # ---------- helpers
    def _json(self, obj, code=200):
        body = json.dumps(clean(obj), default=float).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path, download_name=None):
        if not path.exists():
            return self._json({"error": "not found"}, 404)
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(str(path))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if download_name:
            self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length", 0))
        return self.rfile.read(n) if n else b""

    # ---------- routes
    def do_GET(self):
        u = urlparse(self.path); p = u.path; qs = parse_qs(u.query)
        if p in ("/", "/index.html"):
            return self._file(WEB / "index.html")
        if p.startswith("/web/"):
            f = (WEB / unquote(p[5:])).resolve()
            if WEB.resolve() in f.parents:
                return self._file(f)
            return self._json({"error": "forbidden"}, 403)
        if p == "/api/config":
            return self._json(dict(app="packbox", version=VERSION, busy=bool(STATE.busy), presets=pc.BOX_PRESETS, priorities=pc.PRIORITY_LABELS, orient_rules=pc.ORIENT_RULES, rules=pc.HP_RULES,
                                   goals=pc.GOAL_LABELS, emphasis_presets=pc.EMPHASIS_PRESETS,
                                   defaults=pc.Settings().__dict__, work=str(STATE.work)))
        if p == "/api/parts":
            return self._json([STATE.part_json(STATE.parts[u_]) for u_ in STATE.order])
        m = re.match(r"^/api/part/([\w-]+)/glb$", p)
        if m:
            t = STATE.parts.get(m.group(1))
            if t is None:
                return self._json({"error": "unknown part"}, 404)
            prio = qs.get("priority", ["balanced"])[0]
            emph = {g: float(qs.get(g, [50])[0]) for g in pc.GOALS}
            pr = json.loads(qs.get("rules", ["{}"])[0] or "{}")
            t.rules = part_rules(pr) if pr else dict(t.rules, orientation=qs.get("orientation", ["auto"])[0])
            rule = t.rules.get("orientation", "auto")
            s = pc.Settings.from_dict(dict(priority=prio, emphasis=emph, orient_level="normal"))
            if rule in ("auto", "upright"):
                R, (pen, terms) = pc.best_orientation(t, s)
            else:
                R = np.eye(3); pen, terms = pc.hp_penalty(t, R, pc.part_weights(t, s))
            mm = t.mesh.copy(); T = np.eye(4); T[:3, :3] = R; mm.apply_transform(T)
            mm.apply_translation(-np.array([*(mm.bounds[0][:2] + mm.bounds[1][:2]) / 2, mm.bounds[0][2]]))
            c = tuple(int(255 * x) for x in pc.PALETTE[STATE.order.index(t.uid) % len(pc.PALETTE)]) + (255,)
            fc = np.tile(c, (len(mm.faces), 1))
            if t.rules.get("cosmetic"):
                mm.unmerge_vertices()                     # crisp face colours (no bleeding onto neighbours)
            for n in t.rules.get("cosmetic") or []:            # marked cosmetic faces in a highlight colour
                nn = np.array(n, float) / np.linalg.norm(n)
                fc[(t.mesh.face_normals @ nn) > 0.985] = (236, 72, 153, 255)
            mm.visual = trimesh.visual.ColorVisuals(mm, face_colors=fc)
            data = trimesh.Scene(mm).export(file_type="glb")
            self.send_response(200)
            self.send_header("Content-Type", "model/gltf-binary")
            self.send_header("X-HP-Penalty", f"{pen:.3f}")
            self.send_header("X-HP-Terms", json.dumps(terms))
            self.send_header("X-Extents", json.dumps([round(float(x), 1) for x in mm.extents]))
            self.send_header("X-Rotation", json.dumps(np.round(R, 6).tolist()))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return self.wfile.write(data)
        if p == "/api/jobs/latest":
            done = [(k, j) for k, j in STATE.jobs.items() if j.get("status") == "done" and j.get("summary")]
            if not done:
                return self._json(dict(id=None, summary=None))
            k, j = max(done, key=lambda kj: kj[1]["t0"])
            return self._json(dict(id=k, summary=j["summary"]))
        m = re.match(r"^/api/job/([\w-]+)$", p)
        if m:
            job = STATE.jobs.get(m.group(1))
            if job is None:
                return self._json({"error": "unknown job"}, 404)
            since = int(qs.get("since", ["0"])[0])
            return self._json(dict(id=m.group(1), status=job["status"], progress=job.get("progress"), t_start=job["t0"],
                                   log=job["log"][since:], log_len=len(job["log"]), summary=job.get("summary"),
                                   error=job.get("error"), elapsed=round(time.time() - job["t0"], 1)))
        m = re.match(r"^/api/job/([\w-]+)/file/(\w+)$", p)
        if m:
            job = STATE.jobs.get(m.group(1))
            if job is None or not job.get("summary"):
                return self._json({"error": "no result"}, 404)
            f = job["summary"]["files"].get(m.group(2))
            if not f:
                return self._json({"error": "no such file"}, 404)
            return self._file(Path(f), None if m.group(2) == "glb" else Path(f).name)
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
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
            data = self._body()
            folder = STATE.work / "uploads" / uuid.uuid4().hex[:8]
            folder.mkdir(parents=True)
            path = folder / name
            path.write_bytes(data)
            try:
                ts = pc.load_file(path, 1, qs.get("step_mode", ["solid"])[0])
            except Exception as ex:
                return self._json({"error": f"{name}: {ex}"}, 400)
            out = []
            with STATE.lock:
                for t in ts:
                    t.uid = uuid.uuid4().hex[:10]
                    t.rules = dict(orientation="auto", critical=False)
                    STATE.parts[t.uid] = t; STATE.order.append(t.uid)
                    out.append(STATE.part_json(t))
            return self._json(out)
        if p == "/api/pack":
            if STATE.busy:
                return self._json({"error": "a packing job is already running"}, 409)
            payload = json.loads(self._body() or b"{}")
            job_id = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:4]
            STATE.jobs[job_id] = dict(status="running", log=[], cancel=False, t0=time.time())
            STATE.busy = job_id
            threading.Thread(target=run_job, args=(job_id, payload), daemon=True).start()
            return self._json(dict(id=job_id))
        m = re.match(r"^/api/job/([\w-]+)/export/(step|3mf|png)$", p)
        if m:
            job = STATE.jobs.get(m.group(1)); kind = m.group(2)
            if job is None or not job.get("summary"):
                return self._json({"error": "no result"}, 404)
            files = job["summary"].setdefault("files", {})
            if files.get(kind) and Path(files[kind]).exists():
                return self._json(dict(ok=True, url=f"/api/job/{m.group(1)}/file/{kind}", seconds=0))
            if not job.get("placed"):
                return self._json({"error": "this result was restored from disk - pack again to export"}, 410)
            with job["export_lock"]:
                t0 = time.time()
                f = pc.export_files(job["placed"], job["templates"], job["settings"], job["out"], job["summary"], [kind],
                                    job["mesh_in_step"], log=lambda m: job["log"].append(m))
                if not f.get(kind):
                    return self._json({"error": f"{kind} could not be written (see log)"}, 500)
                files.update(f)
            return self._json(dict(ok=True, url=f"/api/job/{m.group(1)}/file/{kind}", seconds=round(time.time() - t0, 1)))
        m = re.match(r"^/api/part/([\w-]+)/rules$", p)
        if m and m.group(1) in STATE.parts:
            STATE.parts[m.group(1)].rules = part_rules(json.loads(self._body() or b"{}"))
            return self._json(dict(ok=True, rules=STATE.parts[m.group(1)].rules))
        m = re.match(r"^/api/job/([\w-]+)/cancel$", p)
        if m and m.group(1) in STATE.jobs:
            STATE.jobs[m.group(1)]["cancel"] = True
            return self._json(dict(ok=True))
        return self._json({"error": "not found"}, 404)

    def do_DELETE(self):
        m = re.match(r"^/api/part/([\w-]+)$", urlparse(self.path).path)
        if m and m.group(1) in STATE.parts:
            with STATE.lock:
                STATE.parts.pop(m.group(1)); STATE.order.remove(m.group(1))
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
                urllib.request.urlopen(urllib.request.Request(f"http://{host}:{p}/api/shutdown", method="POST"), timeout=3).read()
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


def main():
    global STATE
    ap = argparse.ArgumentParser(description="packbox browser interface")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--work", help="work folder for uploads and results (default: a temp folder)")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    work = Path(a.work) if a.work else Path(tempfile.mkdtemp(prefix="packbox_"))
    STATE = State(work)
    global SERVER
    srv, port = bind(a.host, a.port)
    SERVER = srv
    url = f"http://{a.host}:{port}/"
    print(f"packbox {VERSION} running at {url}   (work folder: {work})   Ctrl+C or close this window to stop")
    if not a.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("bye")


if __name__ == "__main__":
    main()
