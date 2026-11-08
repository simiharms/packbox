# Security and going live

This guide is for the owner. It covers how to turn the portal into a public website (section 1) and how to keep it
secure (sections 2-5). Section 6 lists what the portal itself already does and what is still open.

## 1. Making a website out of it

You need four things. Step-by-step commands are in [README.md, "Deployment behind HTTPS"](README.md#deployment-behind-https).

1. **A server.** A small Linux VM (Ubuntu LTS or Debian) is enough for one printer: 2-4 vCPU, 4-8 GB RAM and
   100 GB disk (the analysis of an upload takes seconds; the portal does not pack builds). Where to get it:
   * **At ETH (recommended).** Ask your department's IT support or ETH IT Services for a VM. This keeps customer
     files and Kostenstelle data inside ETH, with ETH's backups and network protection, and the internal accounting
     data never leaves ETH.
   * **A Swiss cloud provider.** Choose one with data centres in Switzerland and a data processing agreement, so the
     revised Swiss data protection act (nDSG / revDSG) is easy to meet.
2. **A name.** For example `print.<your-department>.ethz.ch`, from your department's IT, or a domain of your own.
3. **A TLS certificate.** Let's Encrypt (free, automatic with Caddy) or the certificate your IT provides. The portal
   only runs behind HTTPS in production: secure cookies, HSTS, and the payment provider requires it.
4. **The portal as a service.** It runs behind a reverse proxy (Caddy or nginx) with these settings:
   * `PORTAL_ENV=production` and a random `PORTAL_SECRET_KEY`;
   * `PORTAL_BASE_URL=https://print...`;
   * SMTP credentials of your mail server (`PORTAL_MAIL_BACKEND=smtp`);
   * the payment provider (`PORTAL_PAYMENT_PROVIDER=payrexx` plus your credentials);
   * `PORTAL_TRUST_PROXY=1`.

   With `PORTAL_ENV=production` the portal refuses to start with the development secret or the mock payment
   provider.

Before you announce the URL:

* switch on the real mail backend and send yourself a test order;
* import the Kostenstellen list (Admin ▸ Kostenstellen);
* replace the placeholder prices, durations and pickup place (Admin ▸ Prices / Settings);
* run the payment provider in test mode once;
* get a security review (section 5).

## 2. Accounts and login

* **ETH single sign-on is the strongest option.** It is not built yet; it is the recommended next step. Instead of
  the portal's own passwords, users would log in with their ETH account or SWITCH edu-ID through SAML / OpenID
  Connect. That proves the ETH affiliation better than the email domain rule, adds ETH's two-factor login, and
  removes password resets from the portal. Ask your IT for an SSO client registration; the portal then needs a small
  OIDC login module (about one to two days of work).
* **Until then:**
  * accounts are open only to `@ethz.ch` / `@student.ethz.ch` addresses (`PORTAL_ALLOWED_EMAIL_DOMAINS`), and the
    address must be confirmed;
  * **customers log in with a code by email (v0.5)**: 6 digits, valid 15 minutes, single use, 5 tries, a new code
    replaces the old one; codes and links are stored only as a keyed hash (HMAC with `PORTAL_SECRET_KEY`) and a
    SHA-256 hash; sending is limited per network address (10 an hour) and per address (5 an hour), checking to 30
    tries in 15 minutes; the page is the same whether an account exists or not. The link in the email opens a page
    with a button, so mail scanners that open links do not use it up. A login code is as strong as the mailbox
    behind it - as the password reset always was;
  * **staff never log in with a code**: operators and admins use their password (they get a hint instead of a code);
  * passwords (optional for customers) are stored with Argon2id;
  * accounts are locked for a while after 10 failed password logins, and logins are rate limited.
* **Staff accounts** (operator, admin): give them only to people who need them, use long unique passwords, and
  remove the role when someone leaves (Admin ▸ Users). Review Admin ▸ Audit log from time to time: every login,
  role change, approval, payment and status change is recorded.

## 3. Running the server safely

| what | how | how often |
|---|---|---|
| OS updates | `unattended-upgrades` (Debian / Ubuntu) for security patches; reboot for kernel updates | automatic, check monthly |
| Python packages | `pip-audit` in the portal's environment (see below); update and run the tests before you deploy | monthly, and when an advisory is published |
| Firewall | only ports 80 / 443 open to the internet; SSH only from the ETH network / VPN, keys only (no passwords) | once, and on every change |
| Least privilege | the portal runs as its own user (`portal`), not root; `/etc/print-portal.env` readable by root only (mode 600); the data folder owned by `portal` | once |
| Backups | the database (SQLite file or `pg_dump`) and `PORTAL_DATA_DIR` (uploads, builds, reports, photos), encrypted, kept in a second place; **test a restore** | daily backup, test the restore twice a year |
| Monitoring | an uptime check on `/healthz`, disk-space alerts (uploads and builds grow), the proxy's access log; optionally fail2ban on repeated login failures | continuous |
| Certificates | Caddy renews automatically; with nginx use certbot's timer | automatic |
| Data retention | delete old uploads and builds you no longer need (e.g. 12 months after pickup); keep the accounting exports as your rules require | yearly |

Dependency check (no known vulnerability on 2026-10-20 after pinning `certifi>=2026.10.19`):

```
~/.knapsack/venv/bin/pip install pip-audit
~/.knapsack/venv/bin/pip-audit -r portal/requirements.txt -r requirements.txt
```

## 4. Data protection (nDSG)

* **Personal data the portal stores:** name, email, group or Kostenstelle, orders, chat messages, the uploaded CAD
  files (which can be confidential designs) and QM photos.
* **Before going live:**
  * publish a privacy notice: what is stored, why, for how long, and who receives it (the payment provider, the
    email server and ETH accounting);
  * have a data processing agreement with every external provider;
  * keep the server in Switzerland.
* **Who sees uploads:** only the customer, staff, and, for group admins, their group's orders. The tutorial and the
  Design check never share files. The portal uses knapsack's rule book read-only for the design check and does
  not pack (v0.3): it never reads or writes knapsack's learning data (`learn_log=False`, `use_learned="off"`, and
  `KNAPSACK_LEARN_DIR` points at an unused folder inside the portal's data folder; a test checks it).

## 5. A review before launch

Ask ETH's IT security team (or an external tester) for a short web application test (a pentest) before the URL is
public, especially of the login, the uploads, the payment webhook and the admin area. Repeat it after large changes.
The portal's own security tests (`pytest portal/tests`) cover:

* CSRF, cookie flags, session rotation, lockout and rate limits;
* user enumeration and open redirects;
* access to other customers' orders, uploads and chats, and the staff and admin roles;
* upload content checks (fake STEP files, executables, zip bombs, path traversal, size limits);
* forged and repeated payment webhooks;
* formula injection in the accounting CSV.

## 6. What the portal does already, and what is open

**Done:**

* HTTPS-only cookies in production, `HttpOnly` and `SameSite`; only a hash of each session token is stored, and the
  session is rotated at login, with idle and absolute timeouts.
* CSRF tokens on every form and API call.
* Security headers: a strict Content-Security-Policy (`script-src 'self'`: no inline scripts or styles at all - since
  v0.3 the 3D library is loaded without an import map), `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`, and
  HSTS in production.
* Every object is checked against the logged-in user.
* Uploads: checked by content, stored under random names outside the web folder, and parsed only by the worker.
* Payment webhooks are never trusted alone: the status is fetched from the provider.
* An audit log, and secrets taken only from the environment.
* v0.4, the start: the shutdown endpoint that lets a new start stop an older portal answers only requests from this
  computer that carry the control token; the token is random per start and lies in the data folder (`portal.pid`,
  readable by the user only). Without it the endpoint does not exist (404). A process is ended only when it listens
  on the portal's port and its command line is `run_portal.py`; production never stops one.
* v0.4, knapsack: the portal talks to knapsack's app on this computer only (127.0.0.1, no proxy), with knapsack's
  own guard header; knapsack's address comes from the configuration, never from a request. Its page is embedded
  only on the knapsack page (CSP `frame-src` for that one address; every other page keeps `frame-src` closed and
  the portal itself can never be framed: `frame-ancestors 'none'`). Starting knapsack from the page is for staff
  (CSRF-checked) and runs a fixed command. knapsack's app trusts its own computer: anyone who can open
  127.0.0.1:8765 there can use it - as with knapsack by itself.
* v0.4, the customers' designs: a QM report shows only the customer's own parts - their place in the build unit is
  drawn from knapsack's layout without the other parts (not even their outlines), and other orders' part ids in
  knapsack's advice read "another part". knapsack's 3MF and report of the whole build, and the parts' geometry kept
  for the pictures, are files of the print job for staff only (the backend, `PORTAL_DATA_DIR/builds`).

* v0.5, guests: a guest's uploads are tied to a random key in an `HttpOnly` cookie (24 hours); only its hash is
  stored, and every upload, picture, 3D view, quote and order checks it - another visitor gets "not found". Guests
  upload at most 30 files an hour per network address and 400 an hour all together, and their files are deleted
  after 24 hours unless ordered. An order needs the code sent to the ETH address (so nobody orders in someone else's
  name); it is paid with TWINT, and only then is the guest logged in (a new session, the guest key dropped). A
  Kostenstelle is never charged without a login. The guests' system user (`guest@portal.invalid`) is inactive and
  cannot log in.
* v0.5, the history export: staff only; cells that would start a formula are quoted (as in the accounting CSV); the
  export is in the audit log.

* v0.6, customers' privacy: a customer sees only their own orders, reports and order pictures; a group admin opens
  another member's order only while it waits for their approval, and gets no copies of other members' emails.
* v0.6, project groups: a customer can only ask; an operator decides. Accepting adds the customer to exactly the
  group shown on the request (or makes it); every request and answer is in the audit log.
* v0.6, browser error reports: `/api/client-error` takes CSRF-checked reports (at most 20 an hour per network address,
  each cut to a few hundred characters) into the audit log - no cookies, no file content.

**Open:**

* **SSO and two-factor login** (section 2).
* **Shared rate limits:** the limits are kept per process; with several web processes, add them at the proxy too.
* **Virus scan of uploads:** optional, e.g. ClamAV in the worker. CAD files are not executed, but scanning
  documents the check.
* **Schema migrations:** the portal adds new columns itself between minor versions; for larger changes, introduce
  Alembic.
