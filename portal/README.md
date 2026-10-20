# knapsack order portal

**Version 0.2** (2026-10-20): ETH-address accounts, Kostenstelle check against ETH's list, chat and handover, QM
measurement plan, 3D part views with finish preview and orientation lock, Design check, interactive tutorial, 3D
workflow tour and the countdown to the next print - see [SPEC.md, section 16](SPEC.md#16-version-02--the-owners-requests-of-2026-10-20).
Security and going live: **[SECURITY.md](SECURITY.md)**.

A web order management system for our HP Multi Jet Fusion 5600 print service, built on knapsack 5.0 (the packer in
this repository, used as a library and not changed). Customers upload STEP / STL / 3MF files and get design
suggestions from knapsack's rule book, a quote, and payment by ETH Kostenstelle (approved by the group admin) or
TWINT. Paid and approved orders are packed into builds automatically. Operators review and edit the layout, release
it to the printer, run QM, and the customer gets a QM report. The full specification, with every decision you can
overrule, is in **[SPEC.md](SPEC.md)**.

## Start (one command)

| system | how to start |
|---|---|
| macOS | double-click `portal/start_portal.command` |
| Windows | double-click `portal\start_portal.bat` |
| Linux | `./portal/start_portal.sh` |

The launcher uses knapsack's Python environment (`~/.knapsack/venv`, Windows `%LOCALAPPDATA%\knapsack\venv`),
installs knapsack's and the portal's packages on the first start, and opens **http://127.0.0.1:8770**. The first
start also creates demo data (groups, users, orders, two builds packed by knapsack, one of them through QM with its
report). Creating it takes about a minute.

Manual start: `python portal/run_portal.py` (options: `--port`, `--host`, `--no-seed`, `--seed-only`,
`--pack-profile normal|quick|test`, `--no-browser`).

**Demo logins.** Customers use the password `demo-portal-2026`, staff use `demo-staff-2026!`. The demo addresses
are on example.org, which only the development default allows. Demo customers are offered the tutorial once.

| login | role |
|---|---|
| `admin@print.example.org` | admin (everything) |
| `operator@print.example.org` | operator (orders, builds, QM) |
| `anna@pdl.example.org` | group admin of an ETH Kostenstelle group (approvals) |
| `ben@pdl.example.org`, `eva@space.example.org` | ETH members (Kostenstelle) |
| `clara@alpine.example.org`, `dana@flexgrip.example.org` | startups (TWINT, mock provider) |
| `new.customer@example.org` | not yet in a group |

Development emails are written to `portal/data/mail/*.eml` (the `file` backend), so verification and reset links
are found there. The data folder is `portal/data`; delete it to start over.

## Pages

* Customers:
  * **New order:** the parts as a list with their 3D views; orientation with lock; material and finish with a
    preview; quantity; critical dimensions; the possible issues; a live quote; payment by TWINT or a Kostenstelle
    (checked live).
  * **Design check:** the full design feedback, without ordering.
  * **Orders:** status timeline, payment, the parts in 3D, chat with the print service, QM report.
  * **QM reports**, and **Approvals** (only for groups in group-admin mode).
  * **Workload:** queue, builds and estimated lead time per material.
  * **Our workflow ▸ Production site tour (3D)** and **▸ Tutorial: how to order**.
  * The account page, and the **countdown to the next print** in the menu.
* Backend (`/admin`):
  * **Dashboard:** my orders, unread messages, orders to check, builds, workload, worker jobs.
  * **Orders:** handover (assigned operator, next step, status set by hand with a reason), chat with internal notes,
    the parts in 3D, check / reject, QM done, picked up.
  * **Builds & QM:** queues per material, *Plan a build now*, the 3D layout with knapsack's editor, planned print
    start, release, the build states, exports (3MF / STEP / knapsack PDF), and per item the **measurement plan**,
    notes and photos.
  * Admins also get: groups, users, **Kostenstellen** (CSV import / SQL sync), prices, materials & finishes,
    **emails**, settings (pickup, Kostenstelle policy, QM, packing, durations, room, workflow tour and its 3D model),
    popup messages, the accounting CSV and the audit log.

Screenshots (1440 × 900, navy theme): [docs/screenshots](docs/screenshots).

## Configuration (environment variables)

| variable | default | meaning |
|---|---|---|
| `PORTAL_ENV` | `development` | `production` enforces a real secret, a real payment provider and secure cookies |
| `PORTAL_SECRET_KEY` | dev value | at least 32 random characters in production (`python -c "import secrets; print(secrets.token_urlsafe(48))"`) |
| `PORTAL_BASE_URL` | `http://127.0.0.1:8770` | public URL, used in emails and payment return URLs (e.g. `https://print.example.org`) |
| `PORTAL_DATA_DIR` | `portal/data` | uploads, builds, reports, photos, mails, the SQLite database |
| `PORTAL_DATABASE_URL` | SQLite in the data folder | e.g. `postgresql+psycopg://portal:…@localhost/portal` (`pip install psycopg[binary]`) |
| `PORTAL_MAIL_BACKEND` | `file` | `console`, `file` or `smtp` |
| `PORTAL_MAIL_FROM` | `3D print service <print@example.org>` | sender |
| `PORTAL_SMTP_HOST` / `_PORT` / `_USER` / `_PASSWORD` / `_TLS` | – / 587 / – / – / `starttls` | SMTP (`starttls`, `ssl` or `none`) |
| `PORTAL_PAYMENT_PROVIDER` | `mock` | `mock` (development only) or `payrexx` |
| `PAYREXX_INSTANCE`, `PAYREXX_API_SECRET` | – | Payrexx credentials (owner adds them) |
| `PORTAL_PAYMENT_WEBHOOK_SECRET` | dev value | signs the mock provider's webhooks |
| `PORTAL_WORKER` | `thread` | `thread` (inside the web process), `external` (run `python -m orderportal.worker` from `portal/`), `off` |
| `PORTAL_PACK_PROFILE` | `normal` | knapsack run time for builds: `normal` (up to ~5 min, best layouts), `quick`, `test` (seconds; demos and tests) |
| `PORTAL_PLAN_INTERVAL_S` | 300 | how often the worker checks whether a build is full or due |
| `PORTAL_MAX_UPLOAD_MB` | 100 | largest upload |
| `PORTAL_ALLOWED_EMAIL_DOMAINS` | `ethz.ch,student.ethz.ch` (development: also `example.org`) | who may register and order (subdomains count); `*` = everyone |
| `PORTAL_KS_SQL_URL`, `PORTAL_KS_SQL_QUERY` | – | optional read-only connection to ETH's Kostenstellen database for the sync (Admin ▸ Kostenstellen) |
| `PORTAL_TIMEZONE` | `Europe/Zurich` | dates are shown in this zone (stored in UTC) |
| `PORTAL_TRUST_PROXY` | off | read `X-Forwarded-For` / `-Proto` (only behind your reverse proxy) |
| `PORTAL_SECURE_COOKIES` | on in production | `Secure` cookies (HTTPS only) |

Prices, materials and finishes, packing thresholds, durations and the room are edited in the backend (*Prices*,
*Materials & finishes*, *Settings*). The defaults are **placeholders** (SPEC section 13).

## TWINT with Payrexx

1. In Payrexx, create an instance, enable TWINT and create an API secret.
2. Set `PORTAL_PAYMENT_PROVIDER=payrexx`, `PAYREXX_INSTANCE=<instance>`, `PAYREXX_API_SECRET=<secret>`.
3. Set the webhook URL in Payrexx to `https://<your host>/payments/webhook/payrexx` (JSON).
4. Test in Payrexx's test mode first. The adapter (`orderportal/payments/payrexx.py`) follows Payrexx's Gateway API.
   It is **not tested against the live API**, because no credentials were available. A webhook is never trusted on
   its own: the portal asks Payrexx for the gateway's status before it marks an order paid. Datatrans or Wallee can
   be added behind the same interface (`payments/base.py`).

## Deployment behind HTTPS

The portal runs as one Uvicorn process with the worker inside it, or as a web process plus a separate worker. Put a
reverse proxy with TLS in front of it.

```
# /etc/systemd/system/print-portal.service
[Unit]
Description=knapsack order portal
After=network.target

[Service]
User=portal
WorkingDirectory=/opt/knapsack/portal
EnvironmentFile=/etc/print-portal.env          # PORTAL_ENV=production, PORTAL_SECRET_KEY=..., PORTAL_BASE_URL=https://print.example.org,
                                               # PORTAL_TRUST_PROXY=1, PORTAL_MAIL_BACKEND=smtp, PORTAL_SMTP_..., PORTAL_PAYMENT_PROVIDER=payrexx, PAYREXX_...
ExecStart=/opt/knapsack/venv/bin/python run_portal.py --no-seed --no-browser --host 127.0.0.1 --port 8770
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Caddy (automatic HTTPS certificates):

```
print.example.org {
    request_body max_size 110MB
    reverse_proxy 127.0.0.1:8770
}
```

nginx:

```
server {
    listen 443 ssl http2;
    server_name print.example.org;
    ssl_certificate     /etc/letsencrypt/live/print.example.org/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/print.example.org/privkey.pem;
    client_max_body_size 110m;
    location / {
        proxy_pass http://127.0.0.1:8770;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
        proxy_read_timeout 300s;
    }
    # optional extra rate limits at the proxy (the portal's limiter is per process)
}
server { listen 80; server_name print.example.org; return 301 https://$host$request_uri; }
```

Notes:

* With several web processes, run the worker once (`PORTAL_WORKER=external` on the web processes and
  `python -m orderportal.worker` as its own service). Use PostgreSQL, and add the login and upload rate limits at
  the proxy, because the portal's limiter is per process.
* Packing uses all CPU cores during a Normal run (up to ~5 min per build). A 4-core machine with 8 GB is enough for
  one printer.
* Backups: the database, and `PORTAL_DATA_DIR` (uploads, builds, reports, photos).
* The portal creates its tables on start. Schema changes in later versions need a migration step (Alembic is the
  natural next step; none is needed for 0.1).

## Tests

```
python -m pytest portal/tests                 # unit, API, security, v0.2 features and the packing flow (~3 min)
python -m pytest portal/tests/e2e             # the browser flow in Chromium (~2 min)
python portal/tools/screenshots.py            # screenshots of a running portal with demo data
```

* The browser flow covers:
  * register → confirm the email → popup;
  * upload of two parts with their 3D views → possible issues → TPU finish rules → turn and lock the orientation →
    critical dimension → quote;
  * TWINT through the mock provider → "accepted" email → chat;
  * a Kostenstelle order checked against the registry and accepted at once;
  * the operator: unread message, takes the order, answers, plans a build (knapsack packs it, the copies carry their
    order ids), sets the planned start (countdown), releases, takes it through the states, measures the plan, QM
    passed;
  * the "ready for pickup" email with the PDF, the report under QM reports;
  * the tutorial's guided tour to the simulated order.
* Security checks cover:
  * CSRF, open redirects, session cookie flags and rotation, lockout and rate limits;
  * user enumeration;
  * access to other customers' objects, and staff and admin roles;
  * upload content checks (fake STEP, exe, zip bomb, path traversal, size limits, random stored names);
  * forged and repeated webhooks;
  * formula injection in the accounting CSV.
* knapsack itself is unchanged, and its unit tests and testbench stay green.

## Known limits

* The Payrexx adapter is untested against the real API (see above). After a restart, the mock provider forgets its
  open checkouts (development only).
* A build layout is kept on disk for the editor. After a restart, STEP exports of B-rep (STEP) parts carry meshes
  instead of exact B-rep. The 3MF for the printer is unaffected.
* The workload estimate uses placeholder durations (*Settings*) until you set measured ones.
* Customers cannot pick face roles or load axes. These need knapsack's 3D picker; operators can use knapsack's own
  app for such parts. Customers can lock an orientation (v0.2).
* The finish preview is an illustration from material presets, not a photo-trained model (SPEC 16, request 10).
* The orientation lock keeps the up side; the packer may still turn the part about the vertical axis.
