"""portal configuration: everything from the environment (PORTAL_*), with development defaults.

Production (PORTAL_ENV=production) refuses to start with the development secret and sets secure cookies.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

PORTAL_DIR = Path(__file__).resolve().parent.parent          # portal/
REPO_DIR = PORTAL_DIR.parent                                  # the knapsack repository (library)
if str(REPO_DIR) not in sys.path:
    sys.path.insert(0, str(REPO_DIR))

DEV_SECRET = "dev-secret-change-me"


def _bool(v, default=False):
    if v is None or v == "":
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Config:
    env: str = "development"
    secret_key: str = DEV_SECRET
    data_dir: Path = PORTAL_DIR / "data"
    database_url: str = ""
    base_url: str = "http://127.0.0.1:8770"
    mail_backend: str = "file"                 # console | file | smtp
    mail_from: str = "3D print service <print@example.org>"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_tls: str = "starttls"                 # starttls | ssl | none
    payment_provider: str = "mock"             # mock | payrexx
    payment_webhook_secret: str = "dev-webhook-secret"
    payrexx_instance: str = ""
    payrexx_api_secret: str = ""
    payrexx_base: str = "https://api.payrexx.com/v1.0"
    worker: str = "thread"                     # thread | external | off (tests drive it by hand)
    max_upload_mb: int = 100
    max_files_per_order: int = 20
    max_triangles: int = 10_000_000
    secure_cookies: bool = False
    trust_proxy: bool = False                  # read X-Forwarded-For / -Proto (behind a reverse proxy only)
    rate_limits: bool = True
    # who may register and order (decision 12: the ETH email domains; subdomains such as d-mavt.ethz.ch count too)
    allowed_email_domains: tuple = ("ethz.ch", "student.ethz.ch")
    timezone: str = "Europe/Zurich"              # dates are stored in UTC and shown in this zone
    ks_sql_url: str = ""                        # optional: ETH's Kostenstellen database (read-only), for the sync
    ks_sql_query: str = ""
    # knapsack 5's app next to the portal (v0.4, the backend's knapsack page): auto = the one run_portal.py started or
    # found on this computer (127.0.0.1:8765...), off, or its URL; the public URL is the one the operator's browser
    # opens it at (default: knapsack's URL with the host name of the portal page)
    knapsack: str = "auto"
    knapsack_public_url: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def production(self):
        return self.env == "production"

    @property
    def db_url(self):
        return self.database_url or f"sqlite:///{self.data_dir / 'portal.db'}"


def load(**over) -> Config:
    e = os.environ.get
    c = Config(
        env=e("PORTAL_ENV", "development"),
        secret_key=e("PORTAL_SECRET_KEY", DEV_SECRET),
        data_dir=Path(e("PORTAL_DATA_DIR") or (PORTAL_DIR / "data")),
        database_url=e("PORTAL_DATABASE_URL", ""),
        base_url=e("PORTAL_BASE_URL", "http://127.0.0.1:8770").rstrip("/"),
        mail_backend=e("PORTAL_MAIL_BACKEND", "file"),
        mail_from=e("PORTAL_MAIL_FROM", "3D print service <print@example.org>"),
        smtp_host=e("PORTAL_SMTP_HOST", ""), smtp_port=int(e("PORTAL_SMTP_PORT", "587")),
        smtp_user=e("PORTAL_SMTP_USER", ""), smtp_password=e("PORTAL_SMTP_PASSWORD", ""),
        smtp_tls=e("PORTAL_SMTP_TLS", "starttls"),
        payment_provider=e("PORTAL_PAYMENT_PROVIDER", "mock"),
        payment_webhook_secret=e("PORTAL_PAYMENT_WEBHOOK_SECRET", "dev-webhook-secret"),
        payrexx_instance=e("PAYREXX_INSTANCE", ""), payrexx_api_secret=e("PAYREXX_API_SECRET", ""),
        payrexx_base=e("PAYREXX_BASE_URL", "https://api.payrexx.com/v1.0"),
        worker=e("PORTAL_WORKER", "thread"),
        max_upload_mb=int(e("PORTAL_MAX_UPLOAD_MB", "100")),
        secure_cookies=_bool(e("PORTAL_SECURE_COOKIES"), e("PORTAL_ENV") == "production"),
        trust_proxy=_bool(e("PORTAL_TRUST_PROXY")),
        rate_limits=_bool(e("PORTAL_RATE_LIMITS"), True),
        # production: ETH only; development also allows the demo data's example.org
        allowed_email_domains=tuple(x.strip().lower().lstrip("@") for x in e(
            "PORTAL_ALLOWED_EMAIL_DOMAINS",
            "ethz.ch,student.ethz.ch" if e("PORTAL_ENV") == "production" else "ethz.ch,student.ethz.ch,example.org")
            .split(",") if x.strip()),
        timezone=e("PORTAL_TIMEZONE", "Europe/Zurich"),
        ks_sql_url=e("PORTAL_KS_SQL_URL", ""),
        ks_sql_query=e("PORTAL_KS_SQL_QUERY", ""),
        knapsack=(e("PORTAL_KNAPSACK", "auto") or "auto").strip().rstrip("/"),
        knapsack_public_url=(e("PORTAL_KNAPSACK_PUBLIC_URL", "") or "").strip().rstrip("/"),
    )
    for k, v in over.items():
        setattr(c, k, Path(v) if k == "data_dir" else v)
    if c.production:
        if c.secret_key == DEV_SECRET or len(c.secret_key) < 32:
            raise SystemExit("PORTAL_SECRET_KEY must be set to a random value of at least 32 characters in production")
        if c.payment_provider == "mock":
            raise SystemExit("the mock payment provider is for development only (PORTAL_PAYMENT_PROVIDER)")
        if c.payment_webhook_secret == "dev-webhook-secret" and c.payment_provider == "mock":
            raise SystemExit("PORTAL_PAYMENT_WEBHOOK_SECRET must be set in production")
    for sub in ("uploads", "reports", "photos", "mail"):
        (c.data_dir / sub).mkdir(parents=True, exist_ok=True)
    return c
