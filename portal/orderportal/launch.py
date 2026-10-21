"""starting the portal (run_portal.py): the port, an older portal still running on it, and knapsack's app next to it.

"[Errno 48] error while attempting to bind on address ('127.0.0.1', 8770): address already in use" (macOS; 98 on
Linux, 10048 on Windows) means another program listens on the port - nearly always the order portal of an earlier
start that still runs in its window. A start therefore:

1. finds what answers on the port: an order portal (any version) or something else;
2. stops an order portal there - v0.4 and later through its control token (in the data folder), earlier versions by
   ending the process that listens on the port, only if its command line is run_portal.py - and takes the port;
3. otherwise uses the next free port (and says so).

knapsack (knapsack_app.py, unchanged) runs as its own program next to the portal, as when it is started by itself:
its own work folder, its own learning folder. A knapsack already running is used as it is."""
from __future__ import annotations

import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from . import __version__

PORT_TRIES = 20
KNAPSACK_PORT = 8765


# ------------------------------------------------------------------ the port
def port_free(host, port):
    """True when nothing listens on host:port (a connection is refused and the port can be bound)"""
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return False                                # something answers
    except OSError:
        pass
    s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name != "nt":                             # as uvicorn binds: closed connections (TIME_WAIT) do not count
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


# this computer's programs are asked directly, never through a proxy of the environment (HTTP_PROXY ...)
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _get(url, timeout=2.0):
    with LOCAL.open(url, timeout=timeout) as r:
        return r.read(), r.headers


def portal_at(host, port):
    """the order portal answering on host:port as {version, control, ...}, or None (nothing, or another program)"""
    base = f"http://{host}:{port}"
    try:
        body, _ = _get(base + "/healthz")
        d = json.loads(body)
    except Exception:
        return None
    if isinstance(d, dict) and d.get("app") == "order-portal":
        return d
    if d == {"ok": True}:                               # v0.1 - v0.3: their pages carry the portal's title
        try:
            page, _ = _get(base + "/")
            if b"HP MJF order portal" in page or b"print<b>\xc2\xb7</b>room" in page:
                return {"app": "order-portal", "version": "0.3 or older", "control": False}
        except Exception:
            pass
    return None


def listening_pids(port):
    """the process ids listening on a TCP port (lsof / ss on macOS and Linux, netstat on Windows); [] if unknown"""
    pids = set()
    try:
        if os.name == "nt":
            out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=10).stdout
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 5 and parts[3].upper() == "LISTENING" and parts[1].rsplit(":", 1)[-1] == str(port):
                    pids.add(int(parts[4]))
        else:
            try:
                out = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"], capture_output=True,
                                     text=True, timeout=10).stdout
                pids.update(int(x) for x in out.split() if x.isdigit())
            except FileNotFoundError:
                out = subprocess.run(["ss", "-ltnpH", f"sport = :{port}"], capture_output=True, text=True,
                                     timeout=10).stdout
                pids.update(int(x) for x in re.findall(r"pid=(\d+)", out))
    except Exception:
        pass
    pids.discard(os.getpid())
    return sorted(pids)


def command_line(pid):
    try:
        if os.name == "nt":
            out = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"],
                                 capture_output=True, text=True, timeout=15).stdout
        else:
            out = subprocess.run(["ps", "-o", "command=", "-p", str(int(pid))], capture_output=True, text=True,
                                 timeout=10).stdout
        return out.strip()
    except Exception:
        return ""


def is_portal_process(pid):
    cmd = command_line(pid)
    return "run_portal.py" in cmd or "orderportal" in cmd


def terminate(pid):
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(int(pid)), "/T", "/F"], capture_output=True, timeout=15)
        else:
            os.kill(int(pid), signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def wait_free(host, port, seconds=12.0):
    t0 = time.time()
    while time.time() - t0 < seconds:
        if port_free(host, port):
            return True
        time.sleep(0.25)
    return False


def pid_file(data_dir):
    return Path(data_dir) / "portal.pid"


def read_pid_file(data_dir):
    try:
        return json.loads(pid_file(data_dir).read_text())
    except Exception:
        return {}


def stop_portal(host, port, data_dir, log=print):
    """stop the order portal on host:port: through its control token (v0.4+, same data folder), else by ending the
    process listening on the port when it is run_portal.py. True when the port is free afterwards."""
    info = read_pid_file(data_dir)
    if info.get("port") == port and info.get("token"):
        try:
            req = urllib.request.Request(f"http://{host}:{port}/api/control/shutdown", method="POST", data=b"",
                                         headers={"X-Portal-Control": info["token"]})
            LOCAL.open(req, timeout=5).read()
            if wait_free(host, port):
                return True
        except Exception:
            pass
    for pid in listening_pids(port):
        if is_portal_process(pid):
            log(f"order portal: stopping the older order portal (process {pid}) ...")
            terminate(pid)
    return wait_free(host, port)


def choose_port(host, port, data_dir, replace=True, log=print):
    """the port to start on: the asked one, after stopping an order portal on it (replace), else the next free one"""
    if port_free(host, port):
        return port
    other = portal_at(host, port)
    if other is not None and replace:
        log(f"order portal: an order portal (version {other.get('version', '?')}) is still running on port {port} - "
            f"probably the window of an earlier start. It is stopped now; version {__version__} starts instead.")
        if stop_portal(host, port, data_dir, log):
            return port
        log(f"order portal: the older portal on port {port} could not be stopped (close its window).")
    elif other is not None:
        log(f"order portal: another order portal runs on port {port}.")
    else:
        log(f"order portal: port {port} is used by another program.")
    for p in range(port + 1, port + PORT_TRIES):
        if port_free(host, p):
            log(f"order portal: using port {p} instead.")
            return p
    raise SystemExit(f"order portal: no free port between {port} and {port + PORT_TRIES - 1}")


def write_pid_file(data_dir, host, port):
    token = secrets.token_urlsafe(32)
    f = pid_file(data_dir)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(pid=os.getpid(), host=host, port=port, version=__version__, token=token,
                                   started=time.strftime("%Y-%m-%d %H:%M:%S"))))
    try:
        os.chmod(tmp, 0o600)                             # the control token: only this user reads it
    except OSError:
        pass
    tmp.replace(f)
    return token


def remove_pid_file(data_dir):
    info = read_pid_file(data_dir)
    if info.get("pid") == os.getpid():
        pid_file(data_dir).unlink(missing_ok=True)


# ------------------------------------------------------------------ knapsack's app next to the portal
def knapsack_at(url, timeout=1.5):
    """knapsack's /api/config at url (its app, any version) or None"""
    try:
        body, _ = _get(url.rstrip("/") + "/api/config", timeout)
        d = json.loads(body)
        return d if isinstance(d, dict) and "presets" in d else None
    except Exception:
        return None


def find_knapsack(host="127.0.0.1", port=KNAPSACK_PORT, tries=PORT_TRIES, work=None):
    """the URL of a knapsack app running on host:port..port+tries-1 (with work: the one using that work folder)"""
    for p in range(port, port + tries):
        url = f"http://{host}:{p}"
        d = knapsack_at(url, timeout=0.6)
        if d is not None and (work is None or Path(str(d.get("work", ""))).resolve() == Path(work).resolve()):
            return url
    return None


def start_knapsack(repo_dir, work_dir, env, log_path, host="127.0.0.1", port=KNAPSACK_PORT, wait_s=120.0):
    """start knapsack_app.py (unchanged) as its own program; (process, url) - url None when it did not come up"""
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    logf = open(log_path, "ab")
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen([sys.executable, str(Path(repo_dir) / "knapsack_app.py"), "--no-browser", "--host", host,
                             "--port", str(port), "--work", str(work_dir)], cwd=str(repo_dir), stdout=logf,
                            stderr=subprocess.STDOUT, env=env, **kw)
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if proc.poll() is not None:
            return proc, None
        url = find_knapsack(host, port, work=work_dir)
        if url:
            return proc, url
        time.sleep(0.5)
    return proc, None


def stop_child(proc, timeout=8.0):
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
