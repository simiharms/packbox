"""a stand-in for knapsack's app (knapsack_app.py) with the API the portal uses: parts, rules, results, exports. The
tests set a packing result with pack(); the real app is tested in test_v04_knapsack_app.py."""
from __future__ import annotations

import json
import re
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse


class Fake:
    def __init__(self):
        self.parts = {}                   # uid -> {uid, name, source, qty, rules, data, query}
        self.order = []
        self.jobs = {}                    # id -> {status, name, summary}
        self.latest = None
        self.busy = False
        self.requests = []                # (method, path, headers)
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), self.handler())
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()

    def pack(self, placed, unplaced=None, height=190.0, volume=None, density=0.05, material="PA12", extra_rows=()):
        """a finished result: placed / unplaced {part uid: copies}; returns its id"""
        rows, per = [], []
        unplaced = unplaced or {}
        for j, uid in enumerate(self.order):
            p = self.parts[uid]
            n, u = placed.get(uid, 0), unplaced.get(uid, 0)
            for k in range(n):                     # side by side along x, one row of parts per template
                t = [40.0 + 70.0 * k, 50.0 + 90.0 * j, 30.0]
                rows.append(dict(part=f"{p['name']}_{k + 1}", source=p["source"], placed=True, tx=t[0], ty=t[1],
                                 tz=t[2], matrix=[[1.0, 0.0, 0.0, t[0]], [0.0, 1.0, 0.0, t[1]], [0.0, 0.0, 1.0, t[2]]]))
            rows += [dict(part=f"{p['name']}_{n + k + 1}", source=p["source"], placed=False) for k in range(u)]
            per.append(dict(name=p["name"], requested=n + u, placed=n))
        rows += list(extra_rows)
        box = [380.0, 284.0, 380.0]
        vol = volume if volume is not None else density * box[0] * box[1] * height / 1000.0
        jid = "20301001_080000_" + uuid.uuid4().hex[:4]
        s = dict(settings=dict(box=box, material=material, gap=5.0), requested=sum(r["requested"] for r in per),
                 placed=sum(r["placed"] for r in per), unplaced=[r["part"] for r in rows if not r["placed"]],
                 used_height_mm=height, part_volume_cm3=vol, fill_ratio=vol * 1000 / (box[0] * box[1] * box[2]),
                 density=dict(used=vol * 1000 / (box[0] * box[1] * height) if height else 0.0,
                              box=vol * 1000 / (box[0] * box[1] * box[2])),
                 per_part=per, parts=rows, runtime_s=1.0,
                 templates=[dict(key=u, name=self.parts[u]["name"], color="#3366cc") for u in self.order])
        self.jobs[jid] = dict(status="done", name="build", summary=s)
        self.latest = jid
        return jid

    def handler(self):
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, obj, code=200):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def do_GET(self):
                fake.requests.append(("GET", self.path, dict(self.headers)))
                p = urlparse(self.path).path
                if p == "/api/config":
                    return self._json(dict(app="knapsack", version="5.0", busy=fake.busy, work="/tmp/fake", presets={}))
                if p == "/api/parts":
                    return self._json([{k: v for k, v in fake.parts[u].items() if k not in ("data", "query")}
                                       for u in fake.order])
                if p == "/api/jobs/latest":
                    j = fake.jobs.get(fake.latest)
                    return self._json(dict(id=fake.latest, summary=j["summary"]) if j else dict(id=None, summary=None))
                m = re.match(r"^/api/job/([\w-]+)$", p)
                if m and m.group(1) in fake.jobs:
                    j = fake.jobs[m.group(1)]
                    return self._json(dict(id=m.group(1), status=j["status"], summary=j["summary"], name=j["name"]))
                m = re.match(r"^/api/job/([\w-]+)/geom/([\w-]+)\.glb$", p)
                if m and m.group(1) in fake.jobs and m.group(2) in fake.parts:   # the part as knapsack packed it
                    import io
                    import trimesh
                    t = fake.parts[m.group(2)]
                    try:
                        mesh = trimesh.load(io.BytesIO(t["data"]), file_type="stl", force="mesh")
                    except Exception:
                        mesh = trimesh.creation.box((60.0, 40.0, 40.0))
                    body = mesh.export(file_type="glb")
                    self.send_response(200)
                    self.send_header("Content-Type", "model/gltf-binary")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)
                m = re.match(r"^/api/job/([\w-]+)/file/(\w+)$", p)
                if m and m.group(1) in fake.jobs:
                    body = f"{m.group(2)} of {m.group(1)}".encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    return self.wfile.write(body)
                return self._json({"error": "not found"}, 404)

            def do_POST(self):
                fake.requests.append(("POST", self.path, dict(self.headers)))
                if self.headers.get("X-Knapsack") != "1":
                    return self._json({"error": "a POST request needs the header X-Knapsack: 1"}, 403)
                u = urlparse(self.path)
                p, qs = u.path, parse_qs(u.query)
                body = self._body()
                if p == "/api/upload":
                    name = Path(unquote(qs.get("name", ["part.stl"])[0])).name
                    uid = uuid.uuid4().hex[:10]
                    fake.parts[uid] = dict(uid=uid, name=Path(name).stem, source=name, qty=1,
                                           rules=dict(orientation="auto", critical=False), data=body,
                                           query={k: v[0] for k, v in qs.items()})
                    fake.order.append(uid)
                    return self._json([{k: v for k, v in fake.parts[uid].items() if k not in ("data", "query")}])
                m = re.match(r"^/api/part/([\w-]+)/rules$", p)
                if m and m.group(1) in fake.parts:
                    d = json.loads(body or b"{}")
                    t = fake.parts[m.group(1)]
                    t["qty"] = int(d.pop("qty", t["qty"]))
                    t["rules"] = d
                    return self._json(dict(ok=True, rules=d, qty=t["qty"]))
                m = re.match(r"^/api/job/([\w-]+)/export/(\w+)$", p)
                if m and m.group(1) in fake.jobs:
                    return self._json(dict(ok=True, url=f"/api/job/{m.group(1)}/file/{m.group(2)}"))
                return self._json({"error": "not found"}, 404)

            def do_DELETE(self):
                fake.requests.append(("DELETE", self.path, dict(self.headers)))
                m = re.match(r"^/api/part/([\w-]+)$", urlparse(self.path).path)
                if m and m.group(1) in fake.parts:
                    fake.parts.pop(m.group(1))
                    fake.order.remove(m.group(1))
                    return self._json(dict(ok=True))
                return self._json({"error": "not found"}, 404)
        return H
