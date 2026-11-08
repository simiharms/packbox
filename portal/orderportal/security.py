"""passwords (Argon2id), tokens, rate limits, upload content checks (SPEC section 14)"""
from __future__ import annotations

import hashlib
import hmac
import io
import re
import secrets
import threading
import time
import zipfile
from collections import defaultdict, deque

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_ph = PasswordHasher()
COMMON = {"password", "password1", "passwort", "123456789", "1234567890", "qwertzuiop", "qwertyuiop", "letmein123",
          "iloveyou12", "admin12345", "welcome123", "sommer2024", "summer2024", "0123456789", "abcdefghij"}
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,253}\.[A-Za-z]{2,63}$")


def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(stored: str, pw: str) -> tuple[bool, bool]:
    """(ok, needs_rehash)"""
    try:
        _ph.verify(stored, pw)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False, False
    return True, _ph.check_needs_rehash(stored)


_DUMMY = None


def burn_time(pw: str):
    """same work as a real check, for unknown emails (no user enumeration by timing)"""
    global _DUMMY
    if _DUMMY is None:
        _DUMMY = _ph.hash(secrets.token_hex(8))
    verify_password(_DUMMY, pw)


def password_problem(pw: str, email: str = "", name: str = "") -> str | None:
    if len(pw) < 10:
        return "The password needs at least 10 characters."
    if len(pw) > 256:
        return "The password is too long (256 characters at most)."
    low = pw.lower()
    if low in COMMON or len(set(pw)) < 4:
        return "This password is too common or too simple."
    local = email.split("@")[0].lower() if email else ""
    if local and len(local) >= 4 and local in low:
        return "The password must not contain your email address."
    return None


def valid_email(e: str) -> bool:
    return bool(EMAIL_RE.match(e or "")) and len(e) <= 254


def email_allowed(email: str, domains) -> bool:
    """the address belongs to one of the domains or a subdomain of one ('*' or an empty list: every domain)"""
    if not domains or "*" in domains:
        return True
    dom = (email or "").rsplit("@", 1)[-1].lower()
    return any(dom == d or dom.endswith("." + d) for d in domains)


def new_token(n=32) -> str:
    return secrets.token_urlsafe(n)


def token_hash(tok: str) -> str:
    return hashlib.sha256(tok.encode("utf-8")).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(str(a or "").encode(), str(b or "").encode())


def sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class RateLimiter:
    """sliding-window counters per key, in process (behind several processes: limit in the reverse proxy too)"""

    def __init__(self):
        self.hits = defaultdict(deque)
        self.lock = threading.Lock()
        self.enabled = True

    def hit(self, key: str, limit: int, window_s: float) -> bool:
        """record a hit; False when the limit is exceeded"""
        if not self.enabled:
            return True
        now = time.monotonic()
        with self.lock:
            q = self.hits[key]
            while q and q[0] <= now - window_s:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self.hits) > 50_000:                       # bound memory
                for k in list(self.hits)[:10_000]:
                    if not self.hits[k]:
                        del self.hits[k]
            return True

    def reset(self):
        with self.lock:
            self.hits.clear()


LIMITS = {
    "login": (10, 300), "login_account": (10, 300), "register": (5, 3600), "forgot": (5, 3600),
    "upload": (60, 3600), "quote": (120, 60), "webhook": (300, 60), "verify": (20, 3600),
    "code_send": (10, 3600), "code_email": (5, 3600), "code_check": (30, 900),      # login codes (v0.5)
    "guest_upload": (30, 3600), "guest_upload_all": (400, 3600),                   # uploads without an account
    "client_error": (20, 3600),                                                     # browser error reports (v0.6)
}

# ---------------------------------------------------------------- upload checks
ALLOWED = {".step": "step", ".stp": "step", ".stl": "stl", ".3mf": "3mf"}
ZIP_MAX_ENTRIES = 2000
ZIP_MAX_UNPACKED = 1_500_000_000
ZIP_MAX_RATIO = 200


class UploadRejected(ValueError):
    pass


def safe_name(name: str) -> str:
    base = re.split(r"[\\/]", name or "")[-1]
    base = re.sub(r"[^A-Za-z0-9._ -]+", "_", base).strip(" .")[:120]
    return base or "part"


def check_upload(name: str, head: bytes, path, size: int, max_bytes: int, max_triangles: int) -> str:
    """the kind of an uploaded file after checking extension and content; UploadRejected otherwise.
    head: the first bytes; path: the stored file (for zip / binary STL checks)"""
    ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
    kind = ALLOWED.get(ext)
    if kind is None:
        raise UploadRejected("Only STEP (.step, .stp), STL and 3MF files are accepted.")
    if size <= 0:
        raise UploadRejected("The file is empty.")
    if size > max_bytes:
        raise UploadRejected(f"The file is larger than {max_bytes // 1_000_000} MB.")
    if kind == "step":
        if not head.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"ISO-10303-21"):
            raise UploadRejected("This is not a STEP file (no ISO-10303-21 header).")
    elif kind == "stl":
        if size >= 84:
            n = int.from_bytes(head[80:84], "little") if len(head) >= 84 else -1
            if n >= 0 and 84 + 50 * n == size:
                if n > max_triangles:
                    raise UploadRejected(f"The mesh has {n:,} triangles; at most {max_triangles:,} are accepted.")
                if n == 0:
                    raise UploadRejected("The STL file has no triangles.")
                return kind
        if head.lstrip()[:5].lower() != b"solid" or b"\x00" in head:
            raise UploadRejected("This is not a valid STL file.")
        if b"facet" not in head and not _ascii_has_facet(path):
            raise UploadRejected("The STL file has no triangles.")
    elif kind == "3mf":
        try:
            with zipfile.ZipFile(path) as z:
                infos = z.infolist()
                if len(infos) > ZIP_MAX_ENTRIES:
                    raise UploadRejected("The 3MF file has too many entries.")
                total = sum(i.file_size for i in infos)
                packed = sum(max(i.compress_size, 1) for i in infos)
                if total > ZIP_MAX_UNPACKED or total / packed > ZIP_MAX_RATIO:
                    raise UploadRejected("The 3MF file unpacks to too much data.")
                names = {i.filename.lower() for i in infos}
                if not any(n.endswith(".model") and n.startswith("3d/") for n in names):
                    raise UploadRejected("This is not a 3MF file (no 3D/3dmodel.model).")
                for i in infos:
                    if i.filename.startswith("/") or ".." in i.filename.split("/"):
                        raise UploadRejected("The 3MF file contains unsafe paths.")
        except zipfile.BadZipFile:
            raise UploadRejected("This is not a 3MF file (not a zip archive).")
    return kind


def _ascii_has_facet(path):
    try:
        with open(path, "rb") as f:
            return b"facet" in f.read(1_000_000)
    except OSError:
        return False
