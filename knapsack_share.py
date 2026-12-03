"""
knapsack_share - opt-in sharing of flagged runs and labels with the knapsack team. Python standard library only.

Off by default. Sharing needs (1) a collection server set up for this install and (2) the user's consent for each
submission (the tick box of the Rate / flag dialog, or --yes on the command line). Nothing leaves the computer
without both. What a submission holds is listed in WHAT_IS_SENT and shown in the dialog.

Configuration (the first that sets a URL wins):
  1. environment variables KNAPSACK_SHARE_URL and KNAPSACK_SHARE_TOKEN
  2. <learning folder>/share.json   {"share_url": ..., "share_token": ...}   (knapsack_learn.py share config ...)
  3. knapsack_share.json next to this file (a build handed to users with the collection server set up)
<learning folder>/share.json {"enabled": false} switches sharing off whatever the other sources say. The URL must be
https:// (plain http only for 127.0.0.1 / localhost, for tests); the token is the server's submission token.

A submission is a zip (knapsack_collect checks it the same way before it is queued): manifest.json (format, install
id, consent, checksums), the job records, the part meshes and the labels of the shared jobs. It is written to
<learning folder>/outbox and sent from there; a failed send stays in the outbox and is retried with a growing delay
(1 min, 2, 4 ... 6 h); a submission the server refuses (REFUSED: bad content, too large) is kept as 'rejected' and is
not retried. Sent submissions leave a receipt in <learning folder>/sent (what was sent, the server's answer), so later
submissions send only what is new.
Provenance is a random id of this install (<learning folder>/install_id); no name, e-mail or computer name is sent.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import knapsack_collect as kc

CONSENT_VERSION = "share-consent-1"
WHAT_IS_SENT = (
    "the part geometry (the meshes of the parts in the run), the part names and the part settings (orientation "
    "rule, the face roles you picked, load axis ...)",
    "the job's name and settings (box, gaps, material, goals, quality ...)",
    "the layout: where every copy was placed and how it was turned, with the build figures (height, density, "
    "fused-area profile, build score)",
    "your labels of the run that were not sent yet: rating, reasons, comment, print feedback, layout edits, the "
    "orientations you turned parts to (a rating you saved without ticking this box stays on this computer)",
    "a random id of this installation (no name, no e-mail address, no computer name, no file paths)",
)
PROGRAM_FILE = Path(__file__).resolve().parent / "knapsack_share.json"
TIMEOUT = 60.0                   # s per send
BACKOFF = (60.0, 6 * 3600.0)     # first retry delay, longest delay
REFUSED = (400, 411, 413, 415, 422)   # the server refused the submission itself: kept as 'rejected', not retried.
#                                       Other answers (401 / 403 a wrong token, 404 a wrong address, 429, 5xx) and
#                                       network errors are retried: a fixed setting sends what waited
LOOPBACK = ("127.0.0.1", "localhost", "::1")
LOCAL_KINDS = ("adjustment",)    # label kinds never sent: the editors' adjustment trails stay on this computer
NOT_MERGED = ("jobs_conflict", "labels_unknown_job", "labels_foreign_job", "labels_bad_part")   # merge counts of the
#                                       server's answer: records it received but did not merge (a sent submission keeps
#                                       them as 'not_merged', status() counts such submissions as 'partial')
_LOCK = threading.Lock()         # one flush at a time in this process (the server ignores a repeated zip anyway)


class ShareError(Exception):
    pass


def _read_json(f):
    try:
        d = json.loads(Path(f).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(f, d):
    f = Path(f)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name(f.name + ".tmp")
    tmp.write_text(json.dumps(d, indent=1))
    os.replace(tmp, f)


def check_url(url):
    """the submit URL of a share_url, or ShareError: https, or http to this computer only (the token would travel in
    clear text otherwise)"""
    u = urllib.parse.urlparse(str(url or "").strip())
    if u.scheme not in ("https", "http") or not u.hostname:
        raise ShareError("share_url must be an https:// address")
    if u.scheme == "http" and u.hostname not in LOOPBACK:
        raise ShareError("share_url must use https:// (plain http only for 127.0.0.1 / localhost)")
    path = u.path.rstrip("/")
    if not path.endswith("/submit"):
        path += "/submit"
    return urllib.parse.urlunparse((u.scheme, u.netloc, path, "", "", ""))


def config(root):
    """the share settings in effect: dict(configured, enabled, url, token, source, error). configured = a URL and a
    token are set and sharing is not switched off; consent is still asked for every submission."""
    local = _read_json(Path(root) / "share.json")
    out = dict(configured=False, enabled=local.get("enabled", True) is not False, url="", token="", source="", error="")
    for src, d in (("env", dict(share_url=os.environ.get("KNAPSACK_SHARE_URL"),
                                share_token=os.environ.get("KNAPSACK_SHARE_TOKEN"))),
                   ("settings", local), ("program", _read_json(PROGRAM_FILE))):
        if d.get("share_url"):
            out.update(url=str(d["share_url"]).strip(), token=str(d.get("share_token") or "").strip(), source=src)
            break
    if out["url"]:
        try:
            check_url(out["url"])
        except ShareError as ex:
            out["error"] = str(ex)
        if not out["token"]:
            out["error"] = out["error"] or "share_token is missing"
    out["configured"] = bool(out["url"] and out["token"] and not out["error"] and out["enabled"])
    return out


def set_config(root, url=None, token=None, enabled=None):
    """write <learning folder>/share.json (the command line's 'share config / on / off')"""
    f = Path(root) / "share.json"
    d = _read_json(f)
    if url is not None:
        if url:
            check_url(url)
        d["share_url"] = url
    if token is not None:
        d["share_token"] = token
    if enabled is not None:
        d["enabled"] = bool(enabled)
    _write_json(f, d)
    return config(root)


def install_id(root, create=True):
    """the random id of this install (provenance on the collection server); created on first use"""
    f = Path(root) / "install_id"
    try:
        v = f.read_text().strip()
        if kc.INSTALL_RE.fullmatch(v):
            return v
    except OSError:
        pass
    if not create:
        return None
    v = secrets.token_hex(16)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(v + "\n")
    return v


# =========================================================================== what was sent
def _receipts(root):
    d = Path(root) / "sent"
    return [_read_json(f) for f in sorted(d.glob("*.json"))] if d.exists() else []


def sent_sets(root):
    """the label ids, job ids and mesh hashes of every submission sent so far"""
    labels, jobs, meshes = set(), set(), set()
    for r in _receipts(root):
        labels.update(r.get("labels") or []); jobs.update(r.get("jobs") or []); meshes.update(r.get("meshes") or [])
    return labels, jobs, meshes


def _queued_sets(root):
    labels, jobs = set(), set()
    for m in _outbox(root):
        if m.get("state") == "queued":
            labels.update(m.get("labels") or []); jobs.update(m.get("jobs") or [])
    return labels, jobs


def _labels(root):
    f = Path(root) / "labels.jsonl"
    out = []
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and isinstance(r.get("id"), str):
                out.append(r)
    return out


# =========================================================================== submissions
def build_submission(root, jobs=None, all_unsent=False, consent=False, app=None):
    """write a consented submission zip into the outbox: the given jobs (learning job ids) with their labels not sent
    yet, or (all_unsent) every label not sent yet with its job. Job records and meshes already sent are left out, and
    so are private labels (a flag saved while sharing was offered without consent: knapsack_learn.flag_run private)
    and the adjustment steps of the layout editors (kind 'adjustment', knapsack_learn.record_adjustment: recorded as
    the user works, without asking - they stay on this computer, of the Result step and of the training box alike).
    The zip passes knapsack_collect's checks before it is queued. Returns the outbox entry; ShareError when there is
    no consent or nothing new to send."""
    if consent is not True:
        raise ShareError("nothing is sent without the user's consent")
    root = Path(root)
    s_lab, s_job, s_mesh = sent_sets(root)
    q_lab, q_job = _queued_sets(root)
    done_lab = s_lab | q_lab
    labels = [r for r in _labels(root) if r["id"] not in done_lab and r.get("private") is not True
              and r.get("kind") not in LOCAL_KINDS]
    if all_unsent:
        want = {str(r.get("job")) for r in labels}
    else:
        want = {str(j) for j in (jobs or [])}
        labels = [r for r in labels if str(r.get("job")) in want]
    want = {j for j in want if kc.ID_RE.fullmatch(j) and (root / "jobs" / f"{j}.json").exists()}
    labels = [r for r in labels if str(r.get("job")) in want]
    recs = {}
    for j in sorted(want - s_job - q_job):                 # job records not sent yet
        try:
            recs[j] = (root / "jobs" / f"{j}.json").read_bytes()
        except OSError:
            continue
    if not recs and not labels:
        raise ShareError("nothing new to send")
    meshes = {}
    for j, b in recs.items():
        try:
            rec = json.loads(b)
        except ValueError:
            continue
        for p in rec.get("parts") or []:
            h = p.get("mesh") if isinstance(p, dict) else None
            f = root / "parts" / f"{h}.stl" if isinstance(h, str) and kc.MESH_RE.fullmatch(h) else None
            if f is not None and h not in s_mesh and h not in meshes and f.exists():
                meshes[h] = f.read_bytes()
    files = {f"jobs/{j}.json": b for j, b in recs.items()}
    files.update({f"parts/{h}.stl": b for h, b in meshes.items()})
    if labels:
        files["labels.jsonl"] = ("\n".join(json.dumps(r, separators=(",", ":")) for r in labels) + "\n").encode()
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    iid = install_id(root)
    manifest = dict(format=kc.FORMAT, version=kc.FORMAT_VERSION, created=now, install=iid,
                    app=app or {}, consent=dict(given=True, version=CONSENT_VERSION, time=now),
                    jobs=sorted(want), counts=dict(jobs=len(recs), parts=len(meshes), labels=len(labels)),
                    files={n: dict(sha256=hashlib.sha256(b).hexdigest(), size=len(b)) for n, b in files.items()})
    sid = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
    box = root / "outbox"
    box.mkdir(parents=True, exist_ok=True)
    zf = box / f"{sid}.zip"
    tmp = box / f"{sid}.zip.tmp"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, indent=1))
        for n, b in files.items():
            z.writestr(n, b)
    size = tmp.stat().st_size
    if size > kc.LIMITS["body"]:                           # the server's default limit (serve --max-mb)
        tmp.unlink()
        raise ShareError(f"this run is too large to share ({size / 1e6:.0f} MB; a submission holds at most "
                         f"{kc.LIMITS['body'] / 1e6:.0f} MB)")
    try:
        kc.load_source(tmp, strict=True)                   # the server's checks, here first
    except kc.Bad as ex:
        tmp.unlink()
        raise ShareError(f"this run cannot be shared: {ex}")
    os.replace(tmp, zf)
    data = zf.read_bytes()
    meta = dict(id=sid, created=now, state="queued", jobs=sorted(want), job_records=sorted(recs), labels=[r["id"] for r in labels],
                meshes=sorted(meshes), bytes=len(data), sha256=hashlib.sha256(data).hexdigest(),
                consent=manifest["consent"], attempts=0, next_try=0.0, last_try=None, last_error="")
    _write_json(box / f"{sid}.json", meta)
    return meta


def _outbox(root):
    d = Path(root) / "outbox"
    out = []
    if d.exists():
        for f in sorted(d.glob("*.json")):
            m = _read_json(f)
            if m.get("id") == f.stem:
                out.append(m)
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):                 # a redirect would carry the token to another address
        return None


def send_bytes(url, token, data, iid="", timeout=TIMEOUT):
    """POST a submission: (ok, http status or None, answer dict or error text)"""
    rq = urllib.request.Request(check_url(url), data=data, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/zip", "User-Agent": "knapsack-share/1",
        "X-Knapsack-Install": iid})
    handlers = [_NoRedirect]
    if urllib.parse.urlparse(rq.full_url).hostname in LOOPBACK:   # a local server: never through a proxy
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(rq, timeout=timeout) as r:
            body = r.read(1_000_000)
            try:
                d = json.loads(body)
            except ValueError:
                d = {}
            return bool(d.get("ok")), r.status, d
    except urllib.error.HTTPError as ex:
        try:
            msg = json.loads(ex.read(100_000)).get("error") or ex.reason
        except Exception:
            msg = ex.reason
        return False, ex.code, str(msg)
    except (urllib.error.URLError, OSError, ValueError) as ex:
        return False, None, f"{type(ex).__name__}: {getattr(ex, 'reason', ex)}"


def flush(root, force=False, now=None, log=None):
    """send the queued submissions that are due (all with force). Returns dict(configured, sent, failed, rejected,
    waiting, not_merged {submission: {count: n}} - sent submissions of which the server merged only a part: a job id
    it holds from another install, labels about jobs it does not take). Not configured: nothing is sent."""
    root = Path(root)
    cfg = config(root)
    res = dict(configured=cfg["configured"], sent=[], failed=[], rejected=[], waiting=0, not_merged={})
    if not cfg["configured"]:
        res["waiting"] = sum(1 for m in _outbox(root) if m.get("state") == "queued")
        return res
    with _LOCK:
        iid = install_id(root)
        now = time.time() if now is None else now
        for m in _outbox(root):
            if m.get("state") != "queued":
                continue
            if not force and float(m.get("next_try") or 0) > now:
                res["waiting"] += 1
                continue
            zf = root / "outbox" / f"{m['id']}.zip"
            try:
                data = zf.read_bytes()
            except OSError:
                m.update(state="rejected", last_error="the submission file is missing")
                _write_json(root / "outbox" / f"{m['id']}.json", m)
                continue
            ok, code, ans = send_bytes(cfg["url"], cfg["token"], data, iid)
            m["attempts"] = int(m.get("attempts") or 0) + 1
            m["last_try"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            if ok:
                ans = ans if isinstance(ans, dict) else {}
                mg = ans.get("merged") if isinstance(ans.get("merged"), dict) else {}
                lost = {k: mg[k] for k in NOT_MERGED if isinstance(mg.get(k), int) and mg[k] > 0}
                m.update(state="sent", sent=m["last_try"], server=ans, last_error="", not_merged=lost)
                if lost:
                    res["not_merged"][m["id"]] = lost
                    if log:
                        log(f"knapsack: the server merged {m['id']} only in part (" +
                            ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in lost.items()) + ")")
                _write_json(root / "sent" / f"{m['id']}.json", m)
                (root / "outbox" / f"{m['id']}.json").unlink(missing_ok=True)
                zf.unlink(missing_ok=True)
                res["sent"].append(m["id"])
                if log:
                    log(f"knapsack: shared {m['id']} ({m['bytes'] / 1e6:.1f} MB)")
                continue
            err = ans if isinstance(ans, str) else (ans or {}).get("error") or f"HTTP {code}"
            m["last_error"] = f"{code or 'network'}: {err}"[:300]
            if code in REFUSED:
                m["state"] = "rejected"                     # the server refused it: retrying would not help
                res["rejected"].append(m["id"])
            else:
                # the exponent is capped: 2 ** 1024 does not fit a float, and an outbox entry may wait for months
                delay = min(BACKOFF[1], BACKOFF[0] * 2 ** min(m["attempts"] - 1, 30))
                m["next_try"] = now + delay
                res["failed"].append(m["id"])
                res["waiting"] += 1
            _write_json(root / "outbox" / f"{m['id']}.json", m)
            if log:
                log(f"knapsack: sharing {m['id']} failed ({m['last_error']})")
    return res


def share_jobs(root, jobs=None, all_unsent=False, consent=False, app=None, send=True, log=None):
    """queue a consented submission (build_submission) and, with send, try to send the outbox now. Returns
    dict(state queued | sent | nothing | error, submission, error, flush)"""
    try:
        meta = build_submission(root, jobs, all_unsent, consent, app)
    except ShareError as ex:
        st = "nothing" if "nothing new" in str(ex) else "error"
        return dict(state=st, submission=None, error=str(ex))
    out = dict(state="queued", submission=meta["id"], error="", bytes=meta["bytes"])
    if send:
        f = flush(root, log=log)
        out["flush"] = f
        if meta["id"] in f["sent"]:
            out["state"] = "sent"
            if meta["id"] in f["not_merged"]:
                out["not_merged"] = f["not_merged"][meta["id"]]
        elif meta["id"] in f["rejected"]:
            out["state"] = "rejected"
    return out


def status(root):
    """what the dialog and the Learning view show: configured?, the outbox, what was sent"""
    root = Path(root)
    cfg = config(root)
    box = _outbox(root)
    rec = _receipts(root)
    host = urllib.parse.urlparse(cfg["url"]).hostname if cfg["url"] else ""
    return dict(configured=cfg["configured"], enabled=cfg["enabled"], source=cfg["source"], server=host or "",
                error=cfg["error"], install_id=install_id(root, create=False),
                outbox=[{k: m.get(k) for k in ("id", "created", "state", "jobs", "bytes", "attempts", "last_try",
                                               "last_error", "next_try")} for m in box],
                waiting=sum(1 for m in box if m.get("state") == "queued"),
                rejected=sum(1 for m in box if m.get("state") == "rejected"),
                sent=len(rec), last_sent=max((r.get("sent") or "" for r in rec), default="") or None,
                partial=sum(1 for r in rec if r.get("not_merged")),
                sent_labels=len(sent_sets(root)[0]), what_is_sent=list(WHAT_IS_SENT), consent_version=CONSENT_VERSION)


def clear(root, rejected_only=False):
    """discard the outbox (or only the rejected submissions); returns how many were removed"""
    n = 0
    for m in _outbox(root):
        if rejected_only and m.get("state") != "rejected":
            continue
        for ext in (".zip", ".json"):
            (Path(root) / "outbox" / f"{m['id']}{ext}").unlink(missing_ok=True)
        n += 1
    return n
