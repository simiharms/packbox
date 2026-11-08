# knapsack order portal

**Version 0.6** (2026-11-08): the owner's review of v0.5. Customers see **only their own orders**, with **less
text**. They **request project groups** - an operator accepts or denies with **one click** on Production - and pick
the project group when they order. **Your orders** shows current and previous orders with a **picture of the first
part** and **Order again**; the order page leads with **when and where to pick up**, a plain process bar with dates, and
the print service's **messages in a panel** that opens by itself when something new came. The **workload** is an
internal page: PA12 and TPU as **build unit height**. Operators see **the customer's settings** per part. Uploads are
hardened for Safari (file filter, drop anywhere) and **browser errors are recorded** in the audit log. See
[SPEC.md, section 20](SPEC.md#20-version-06--the-owners-review-of-v05-2026-11-08).

Version 0.5 (2026-10-24): login with a code, guests order with TWINT, the first screen, Order again, the funnel, the
operators' history filters and CSV ([section 19](SPEC.md#19-version-05--easier-for-customers-the-operators-history-2026-10-24)).
Version 0.4 (2026-10-21): knapsack 5 under the operator's control (the backend's knapsack page pulls the waiting
orders you choose into knapsack's own app; the portal never packs by itself), the worth-it rule (half the build
height at 5 % packing density, 1025 cm³), the 7-day deadline with the flag 2 days before, the QM report's picture of
the build unit with only the customer's parts, guided tours, no more *"[Errno 48] address already in use"*:
[section 18](SPEC.md#18-version-04--knapsack-under-the-operators-control-2026-10-21), with the review of every
request of that session. Version 0.3: [section 17](SPEC.md#17-version-03--the-owners-review-of-v02-2026-10-21),
0.2: [section 16](SPEC.md#16-version-02--the-owners-requests-of-2026-10-20). Security and going live:
**[SECURITY.md](SECURITY.md)**.

A web order management system for our HP Multi Jet Fusion 5600 print service, in the knapsack 5.0 repository.
Customers upload STEP / STL / 3MF files, get design feedback (knapsack's rule book, used read-only, with knapsack
unchanged), a quote, and pay by ETH Kostenstelle (checked against ETH's list) or TWINT. Accepted orders wait for
print. When enough parts justify a build, an operator pulls them into knapsack (or downloads them for netfabb), packs
them, makes the print job and takes it through printing, cooling, post-processing and QM, and the customer gets a QM
report. The full specification, with every decision you can overrule, is in **[SPEC.md](SPEC.md)**.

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
`--no-browser`, `--no-knapsack`, `--keep-old`, `--stop`).

**"[Errno 48] error while attempting to bind on address ('127.0.0.1', 8770): address already in use"** (macOS; 98 on
Linux, 10048 on Windows) meant that another program already listened on port 8770 - nearly always the portal of an
earlier start, still running in its Terminal window (closing the browser tab does not stop it). Since 0.4 a start
handles it: an order portal on the port (any version) is stopped and the new one takes its place, so the version in
the folder you started is the one that opens; another program keeps its port and the portal uses the next free one
(it says which). To stop the portal: press Ctrl+C in its window, close the window, or double-click
`stop_portal.command` (Windows `stop_portal.bat`; or `python portal/run_portal.py --stop`). In production
(`PORTAL_ENV=production`) nothing is stopped: the next free port is used.

**knapsack next to the portal.** The start also starts knapsack's app (knapsack 5, unchanged: its own work folder
`portal/data/knapsack`, its usual learning folder) on http://127.0.0.1:8765, for the backend's knapsack page - or
uses a knapsack that runs already (started with `start_knapsack`, for example). It stops with the portal. Without
it: `--no-knapsack` or `PORTAL_KNAPSACK=off`; the page can start it later.

**Updating from 0.3:** nothing to do (the database gets the new settings on start). From 0.2: the portal changes its
database on start (new columns; v0.2 builds in review / released become planned print jobs, unfinished packings are
cancelled). To start fresh with the new demo data, delete `portal/data`.

**Demo logins.** Customers use the password `demo-portal-2026`, staff use `demo-staff-2026!`. The demo addresses
are on example.org, which only the development default allows. Demo customers are offered the tutorial once.

| login | role |
|---|---|
| `admin@print.example.org` | admin (everything) |
| `operator@print.example.org`, `olga@print.example.org` | operators (orders, Plan print, knapsack, print jobs, QM) |
| `anna@pdl.example.org` | group admin of an ETH Kostenstelle group (approvals) |
| `ben@pdl.example.org`, `eva@space.example.org` | ETH members (Kostenstelle) |
| `clara@alpine.example.org`, `dana@flexgrip.example.org` | startups (TWINT, mock provider) |
| `new.customer@example.org` | not yet in a group |

Development emails are written to `portal/data/mail/*.eml` (the `file` backend), so verification and reset links
are found there. The data folder is `portal/data`; delete it to start over.

## Pages

* Customers:
  * **Home:** the drop zone (the files go up, New order shows them with their price), example prices from the price
    settings, the time, privacy, how to export from the CAD programs, the tutorial with a sample part.
  * **Log in / Sign up:** the ETH address (and a name to sign up) → a 6-digit code and a link by email → logged in;
    an address without an account gets one. *Log in with a password* (folded) for staff and for customers who set
    one (Account ▸ *Set a password (optional)*). Account: the name, the optional password, the group's invite code.
  * **New order** (also **without an account**: TWINT only, the order code at the checkout; a login brings the
    guest's parts along): the parts as a list with their 3D views (or their picture where a browser cannot show
    3D); the orientation with lock, folded away; material and finish in plain words with a preview; quantity;
    critical dimensions; one tip and the possible issues; a live quote, **✉ Email this quote**; payment by TWINT or
    a Kostenstelle (checked live). *Remove all* clears the list. `/upload` leads here.
  * **Design check** (also without an account): the full design feedback, without ordering; *Order these parts*
    moves them to New order.
  * **Your orders:** current (when to pick up) and previous orders, each with a picture of its first part; *Order
    again* on previous ones. An order: when and where to pick up, the steps with their dates, payment, the parts in 3D,
    ✉ Messages (a panel; it opens by itself for a new message), the QM report, Order again; only one's own orders.
  * **QM reports**, and **Approvals** (only for groups in group-admin mode).
  * **Our workflow ▸ Production site tour (3D)** and **▸ Tutorial: how to order** (also on the home page).
  * **Account:** name, project groups (*Request a project group*: the print service accepts or denies), the optional
    password; the **countdown to the next print** in the menu.
  * **? Tour of this page** on the home page, Orders, an order, New order and the Design check.
* Backend (`/admin`), the bar under the menu:
  * Every page has **? Tour of this page**; the tours of Production, Orders, Plan print, knapsack and Print jobs lead
    from one to the next (start at Production).
  * **Production:** the process banner (orders, parts and print jobs per step - a step is a link to its orders),
    *Needs you* (with "a build is worth printing" and "print now" for orders due within 2 days), *Waiting for print*
    per material with a meter towards a build worth printing and the flagged orders, the print jobs in progress, the
    board of open orders (flags: unread, due in 2 days, overdue, split), *Assigned to me*, the background jobs.
  * **Orders:** open orders first (by step, new on top), the history below (picked up, cancelled, rejected); the
    filters work on both together: text, **customer**, **material**, **group** (or no group: TWINT customers), a
    **month** or **from / to** (open orders by their placing date, the history by its finish date), step, status,
    mine, unread; **Export CSV** of the filtered history or of all orders. The order page: its
    steps with date and operator, the next step, its print jobs, the finishing steps per item, handover, chat with
    internal notes, the history.
  * **Plan print:** tick waiting parts, **Download for netfabb** (zip), **Create the print job** (with the print date
    and an email to the customers) or add to a planned one - or *Pull into knapsack instead*.
  * **knapsack:** whether knapsack runs (start it here), the parts it holds; **1 Pull orders into knapsack** (tick
    whole orders or single parts and copies; the meter of the ticked parts; the parts go in with the customer's
    settings: locked orientation upright, goal, critical holes, keep together); **2 Pack in knapsack** - knapsack's
    own page in the portal (or its own tab): material, settings, Pack, the layout in 3D, the layout editor, exports,
    ratings for its learning; **3 Take the result over**: the verdict (worth printing or not yet: its parts against
    half the build height at 5 % packing density, the used height, the packing density), the parts that fit
    become the print job with its print date, the others wait or go into the next print job (their customers get an
    email with that date); knapsack's 3MF (for HP SmartStream) and its report are saved with the job.
  * **Workload** (v0.6, staff only): PA12 and TPU each as a build unit filled to the height of the waiting parts at
    5 % packing density, the worth-it line, the planned print jobs with their height.
  * **Project group requests:** on Production (*Needs you*) and under `/admin/requests` - Accept / Deny, one click.
  * **Print jobs:** in progress and history. A job's page: knapsack's layout (3MF, report, verdict) when it came from
    knapsack, the steps with who and when, one button for the next step with what to do, undo, the print date,
    *Did not fit → Move to the next print job*, the finishing steps, QM with the measurement plan, notes.
  * **Admin ▾** (admins): groups, users, **Kostenstellen** (CSV import / SQL sync), prices, materials & finishes,
    **emails**, settings (pickup, Kostenstelle policy, QM, packing - the worth-it rule `worth_height_share` 0.5 and
    `worth_density` 0.05, the deadline `deadline_days` 7 and the flag `flag_days` 2 -, durations, room, workflow tour
    and its 3D model), popup messages, the accounting CSV, the **funnel** (per day: New order opened, uploads, codes,
    orders, payments - by guests too) and the audit log.

Screenshots (1440 × 900, navy theme): [docs/screenshots](docs/screenshots). Sample QM reports from the demo data:
[a print job packed in netfabb](docs/sample_qm_report.pdf) and
[one packed with knapsack](docs/sample_qm_report_knapsack.pdf) (with *Where your parts were in the build unit* -
only the customer's parts).

## Configuration (environment variables)

| variable | default | meaning |
|---|---|---|
| `PORTAL_ENV` | `development` | `production` enforces a real secret, a real payment provider and secure cookies |
| `PORTAL_HOST`, `PORTAL_PORT` | `127.0.0.1`, `8770` | where the portal listens (`--host`, `--port`) |
| `PORTAL_KNAPSACK` | `auto` | `auto`: start knapsack's app next to the portal or use one that runs on this computer (127.0.0.1:8765 …; in production only when set); `off`; or knapsack's URL, e.g. `http://127.0.0.1:8765` |
| `PORTAL_KNAPSACK_PUBLIC_URL` | – | where the operator's browser opens knapsack (default: knapsack's URL when the portal is opened on the same computer) |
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
* knapsack is a local, single-user app: it answers only on its own computer (127.0.0.1). On a server, the portal's
  knapsack page works where knapsack runs next to the portal and the operator's browser reaches it - typically the
  print room PC that runs both (the default start). For a portal on a server: run knapsack on the server
  (`PORTAL_KNAPSACK=auto` or its URL) and give the operator a tunnel (e.g. `ssh -L 8765:127.0.0.1:8765 server`,
  then `PORTAL_KNAPSACK_PUBLIC_URL=http://127.0.0.1:8765`), or use Plan print and netfabb.
* Backups: the database, and `PORTAL_DATA_DIR` (uploads, builds, reports, photos).
* The portal creates its tables on start. Schema changes in later versions need a migration step (Alembic is the
  natural next step; none is needed for 0.1).

## Tests

```
python -m pytest portal/tests --ignore=portal/tests/e2e   # unit, API, security, v0.2 - v0.6 features, real knapsack (~4 min)
python -m pytest portal/tests/e2e             # the browser flow, layout check, tutorial, uploads, tours, knapsack page, guests (~12 min)
PORTAL_RATE_LIMITS=0 python portal/run_portal.py --no-browser &
python portal/tools/screenshots.py            # screenshots of the running portal with the demo data
```

* The browser flow covers:
  * sign up with a group's invite link → the code from the email → logged in → popup;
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
* v0.4: the worth-it rule (the owner's example: half the build height at 5 % packing density is worth it); the 7-day
  deadline and the flag 2 days before (Production, Plan print, knapsack, the board, knapsack's verdict "print now");
  the QM report's picture of the build unit with only the customer's own copies; pulling
  orders into knapsack (file names, the customer's settings, the locked part turned, a STEP as it was uploaded,
  pulled again = new copies, the portal never asks knapsack to pack); knapsack's result mapped to the orders, a
  wrong material refused, the take-over with the next print job and the emails, knapsack's 3MF and report saved, the
  taken parts removed from knapsack; the knapsack page and its frame (CSP `frame-src` on this page only); against a
  stand-in of knapsack's API and **against knapsack 5's real app** (pull, Quick pack, take over, 3MF, its learning
  data in its own folder); the tours (every step's element is on its page, the chain of the backend's tours) and in
  Chromium at desktop and phone widths; the start: a second start replaces the first, `--stop`, another program on
  the port means the next port, a v0.3 portal is recognised, the shutdown needs the token.
* v0.5: login with a code (the account made with the first code, named from the address; codes used up, 5 tries, a
  new code replaces the old one; the link's page needs a press; the same page for known and unknown addresses; no code
  for other domains, for staff or for a deactivated account; a group's invite code; the confirmation link logs in;
  the optional password); guests (the guest key, TWINT only, the order code, the account and the login made with
  the order, the uploads moved to it; another visitor sees nothing of them; no cookie → reload; deleted after 24 h; a
  login takes them along; the system user not listed); the first screen and the help; popups as a banner before the
  first order; *Order again* with the settings; the funnel counts; the history's filters combined and the CSV export
  (no formulas, customers cannot export). In Chromium, at desktop and phone width: a guest drops a part on the home
  page and orders it with TWINT.
* v0.6: only one's own orders (a group admin: only what waits for their approval; no email copy); project group
  requests (matched by Kostenstelle or name, accept / deny once, a new group made, the customer's emails, ordering on
  the project with its Kostenstelle, a wrong project refused); current / previous orders and thumbnails; the order
  page's pickup box and messages panel; the workload's build unit heights and staff-only access; the customer's
  settings on the backend's order page and Plan print; browser error reports. In Chromium: a file dropped beside the
  zone is uploaded, a project request accepted with one click and used for an order, a new message opens with the
  order, the thumbnails load, the workload's build units.
* knapsack's learning data: the portal process never reads or writes it (a test fails if it would, or if it would
  pack). knapsack's own app keeps its learning data as in knapsack 5.
* knapsack itself is unchanged, and its unit tests and testbench stay green.

## Known limits

* knapsack's page in the portal needs knapsack on the operator's computer (see Deployment). knapsack's own page
  sits in a frame of the portal page; parts pulled while it is open show after *Reload knapsack*.
* The take-over reads knapsack's latest finished result. A layout edited in knapsack after the take-over is not
  followed: pack and take over again (or move parts on the job's page). Parts are matched by their file names
  (`<part id>_…`), so parts that came into knapsack another way (a file of the netfabb download) match too; parts
  without a part id stay out of the print job.
* Tested in Chromium only (with and without WebGL); please try Safari and Firefox.
* The login codes come by email: the portal needs a working mail server (see Configuration) before customers can log
  in without a password. ETH single sign-on would replace the codes for ETH members (SECURITY.md, section 2).
* *Order again* needs the files of the old order; the portal keeps them, but files removed by hand cannot come back.
* The Payrexx adapter is untested against the real API (see above). After a restart, the mock provider forgets its
  open checkouts (development only).
* The workload estimate and the expected pickup dates use placeholder durations (*Settings*) until you set
  measured ones.
* Customers cannot pick face roles or load axes. Customers can lock an orientation (v0.2); the netfabb file comes
  turned into it (keep that side up; turning about the vertical axis is fine).
* The finish preview is an illustration from material presets, not a photo-trained model (SPEC 16, request 10).
* Where a browser cannot show 3D (no WebGL), parts show their picture and cannot be turned for the orientation lock.
