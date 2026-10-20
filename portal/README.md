# knapsack order portal

**Version 0.3** (2026-10-21): the operator's overview (orders and parts per process step, a board, open orders on
top and the history below), print jobs made by hand with every step stamped (who, when), the **Plan print** page
for netfabb (zip download, the print job, parts that did not fit moved into the next job with an email to the
customer), and fixes for uploading, the tutorial and the overlapping buttons. **knapsack's packing is not
integrated** for now (the owner's decision) - see [SPEC.md, section 17](SPEC.md#17-version-03--the-owners-review-of-v02-2026-10-21).
Version 0.2: [section 16](SPEC.md#16-version-02--the-owners-requests-of-2026-10-20). Security and going live:
**[SECURITY.md](SECURITY.md)**.

A web order management system for our HP Multi Jet Fusion 5600 print service, in the knapsack 5.0 repository.
Customers upload STEP / STL / 3MF files, get design feedback (knapsack's rule book, used read-only, with knapsack
unchanged), a quote, and pay by ETH Kostenstelle (checked against ETH's list) or TWINT. Accepted orders wait for
print. When enough parts justify a build, an operator ticks them on Plan print, downloads them for netfabb, makes
the print job and takes it through printing, cooling, post-processing and QM, and the customer gets a QM report.
The full specification, with every decision you can overrule, is in **[SPEC.md](SPEC.md)**.

## Start (one command)

| system | how to start |
|---|---|
| macOS | double-click `portal/start_portal.command` |
| Windows | double-click `portal\start_portal.bat` |
| Linux | `./portal/start_portal.sh` |

The launcher uses knapsack's Python environment (`~/.knapsack/venv`, Windows `%LOCALAPPDATA%\knapsack\venv`),
installs knapsack's and the portal's packages on the first start, and opens **http://127.0.0.1:8770**. The first
start also creates demo data: groups, users, orders in every step, print jobs (one done with QM and its report, one
printing, two planned, with two parts that did not fit moved into the next job), parts waiting for print, and a
popup. Creating it takes about 30 seconds.

Manual start: `python portal/run_portal.py` (options: `--port`, `--host`, `--no-seed`, `--seed-only`,
`--no-browser`).

**Updating from 0.2:** the portal changes its database on start (new columns; v0.2 builds in review / released become
planned print jobs, unfinished packings are cancelled). To start fresh with the new demo data, delete `portal/data`.

**Demo logins.** Customers use the password `demo-portal-2026`, staff use `demo-staff-2026!`. The demo addresses
are on example.org, which only the development default allows. Demo customers are offered the tutorial once.

| login | role |
|---|---|
| `admin@print.example.org` | admin (everything) |
| `operator@print.example.org`, `olga@print.example.org` | operators (orders, Plan print, print jobs, QM) |
| `anna@pdl.example.org` | group admin of an ETH Kostenstelle group (approvals) |
| `ben@pdl.example.org`, `eva@space.example.org` | ETH members (Kostenstelle) |
| `clara@alpine.example.org`, `dana@flexgrip.example.org` | startups (TWINT, mock provider) |
| `new.customer@example.org` | not yet in a group |

Development emails are written to `portal/data/mail/*.eml` (the `file` backend), so verification and reset links
are found there. The data folder is `portal/data`; delete it to start over.

## Pages

* Customers:
  * **New order:** the parts as a list with their 3D views (or their picture where a browser cannot show 3D);
    orientation with lock; material and finish with a preview; quantity; critical dimensions; the possible issues;
    a live quote; payment by TWINT or a Kostenstelle (checked live). *Remove all* clears the list.
  * **Design check:** the full design feedback, without ordering; *Order these parts* moves them to New order.
  * **Orders:** the steps, payment, the print date(s) and the expected pickup date, the parts in 3D, chat with the
    print service, QM report.
  * **QM reports**, and **Approvals** (only for groups in group-admin mode).
  * **Workload:** waiting parts, print jobs and estimated lead time per material.
  * **Our workflow ▸ Production site tour (3D)** and **▸ Tutorial: how to order**.
  * The account page, and the **countdown to the next print** in the menu.
* Backend (`/admin`), the bar under the menu:
  * **Production:** the process banner (orders, parts and print jobs per step - a step is a link to its orders),
    *Needs you*, *Waiting for print* per material with a fill meter, the print jobs in progress, the board of open
    orders, *Assigned to me*, the background jobs.
  * **Orders:** open orders first (by step, new on top), the history below; search and filters. The order page: its
    steps with date and operator, the next step, its print jobs, the finishing steps per item, handover, chat with
    internal notes, the history.
  * **Plan print:** tick waiting parts, **Download for netfabb** (zip), **Create the print job** (with the print date
    and an email to the customers) or add to a planned one.
  * **Print jobs:** in progress and history. A job's page: the steps with who and when, one button for the next step
    with what to do, undo, the print date, *Did not fit → Move to the next print job*, the finishing steps, QM with
    the measurement plan, notes.
  * **Admin ▾** (admins): groups, users, **Kostenstellen** (CSV import / SQL sync), prices, materials & finishes,
    **emails**, settings (pickup, Kostenstelle policy, QM, packing fill, durations, room, workflow tour and its 3D
    model), popup messages, the accounting CSV and the audit log.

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
| `PORTAL_RATE_LIMITS` | on | login, registration and upload limits per address (switch off only for local tests) |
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
* The analysis of an upload takes seconds (the portal does not pack builds). 2-4 cores and 4-8 GB are enough.
* Backups: the database, and `PORTAL_DATA_DIR` (uploads, builds, reports, photos).
* The portal creates its tables on start. Schema changes in later versions need a migration step (Alembic is the
  natural next step; none is needed for 0.1).

## Tests

```
python -m pytest portal/tests --ignore=portal/tests/e2e   # unit, API, security, v0.2 / v0.3 features, the production flow (~1 min)
python -m pytest portal/tests/e2e             # the browser flow and the layout check in Chromium (~4 min)
PORTAL_RATE_LIMITS=0 python portal/run_portal.py --no-browser &
python portal/tools/screenshots.py            # screenshots of the running portal with the demo data
```

* The browser flow covers:
  * register → confirm the email → popup;
  * upload of two parts with their 3D views → possible issues → TPU finish rules → turn and lock the orientation →
    critical dimension → quote;
  * TWINT through the mock provider → "accepted" email → chat;
  * a Kostenstelle order checked against the registry and accepted at once;
  * the operator: *Needs you* and the process banner, takes the order, answers; **Plan print**: ticks the waiting
    parts, downloads the zip for netfabb (the locked part comes turned), creates the print job with a date
    (countdown); a part that did not fit goes to the next print job (the customer's email); the steps of the job
    with the operator's name; QM is refused before the finishing steps are ticked; the measurement plan; QM passed;
    the job closed; the order in the history;
  * the "ready for pickup" email with the PDF, the report under QM reports;
  * the tutorial's guided tour to the simulated order.
* The layout check: every main page (customer and backend) at 390, 768, 1024, 1280 and 1440 px - no control overlaps
  another, no page scrolls sideways, no console error, the part views (3D or picture) appear.
* Also checked by hand for v0.3 (scripts in the review notes): uploads and the tutorial in Chromium **with and without
  WebGL**, at desktop and phone widths.
* Security checks cover:
  * CSRF, open redirects, session cookie flags and rotation, lockout and rate limits;
  * user enumeration;
  * access to other customers' objects, and staff and admin roles (also for Plan print and the print jobs);
  * upload content checks (fake STEP, exe, zip bomb, path traversal, size limits, random stored names);
  * the three.js files (no import map, `script-src 'self'`, no path traversal);
  * forged and repeated webhooks;
  * formula injection in the accounting CSV and the netfabb manifest.
* knapsack's learning data stays untouched (a test fails if the portal would read or write it, or pack).
* knapsack itself is unchanged, and its unit tests and testbench stay green.

## Known limits

* knapsack's packing is not integrated (the owner's decision for v0.3): builds are packed in netfabb. The v0.2
  integration (automatic batching, layout editor, 3MF / STEP / PDF exports) is in the git history (commit 7ad87af)
  for when both are ready.
* The Payrexx adapter is untested against the real API (see above). After a restart, the mock provider forgets its
  open checkouts (development only).
* The workload estimate and the expected pickup dates use placeholder durations (*Settings*) until you set
  measured ones.
* Customers cannot pick face roles or load axes. Customers can lock an orientation (v0.2); the netfabb file comes
  turned into it (keep that side up; turning about the vertical axis is fine).
* The finish preview is an illustration from material presets, not a photo-trained model (SPEC 16, request 10).
* Where a browser cannot show 3D (no WebGL), parts show their picture and cannot be turned for the orientation lock.
