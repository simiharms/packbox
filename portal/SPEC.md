# knapsack order portal — specification

> **Version 0.6 (2026-11-08)** follows the owner's review of v0.5 (section 20, which **overrides** the sections it
> names): customers see only their own orders and less text, request additional project groups that an operator
> accepts or denies with one click, see their current and previous orders with a picture and *Order again*, read when
> and where to pick up at a glance, get the print service's messages in a panel that opens with the order; the
> workload is an internal page with PA12 and TPU as build unit height; operators see the customer's settings per part;
> uploads are hardened for Safari and browser errors are recorded.
>
> **Version 0.5 (2026-10-24)** makes ordering easier for customers and gives the operators the order history
> (section 19, which **overrides** the sections it names): login with a code by email instead of a password, guests
> who upload and order with TWINT without an account, a first screen with one way in, help before the upload, a
> simpler part card, *Order again*, the quote by email, a funnel page, and the operators' history filtered by period,
> material, customer and group, with a CSV export.
>
> **Version 0.3 (2026-10-21)** follows the owner's review of v0.2 (section 17, which **overrides** the sections it
> names): no knapsack packing in the portal for now (print jobs are made by hand after packing in netfabb, with a
> "Plan print" page, a netfabb download and the overflow of parts that did not fit into the next print job), an
> operator overview with the number of orders and parts per process step, every step stamped with who and when,
> and fixes for the upload page, the tutorial and the overlapping buttons.
>
> **Version 0.2 (2026-10-20)** adds the owner's 15 requests of 2026-10-20. They are listed in section 16, which
> **overrides** the sections it names (accounts by email domain instead of mandatory groups, Kostenstelle check
> against ETH's list, chat, QM measurement plan, 3D views, tutorial, countdown, ...).

A web order management system for our HP Multi Jet Fusion 5600 print service, built on knapsack 5.0 (this
repository, used as a library). Customers upload parts, get design suggestions from knapsack's rule book, see a
quote, pay (ETH Kostenstelle or TWINT), and follow their order; paid orders are packed into builds by knapsack's
engine automatically; operators review / edit the layout, release it to the printer, record QM, and the customer
gets a QM report. Status: version 0.1 (2026-10-19), written for the owner, Simon Harms.

Everything marked **[decision]** is a default the portal took where the brief leaves room; the owner can overrule
each one (the list is collected in section 13). Everything marked **[placeholder]** (prices, durations) must be
replaced by real numbers before going live.

## 1. Scope and non-goals

* In scope: the nine requests of the brief (accounts and groups, ordering, payment, automatic packing, design
  suggestions, workload, customer report, backend, "Our workflow" page).
* knapsack stays as it is: the portal lives in `portal/`, imports `knapsack_core`, `knapsack_rules`,
  `knapsack_edit`, `knapsack_report` from the repository root and changes none of them. knapsack's testbench and unit
  tests stay green.
* Not in scope: real ETH accounting APIs (the portal only exports a CSV; no ETH interface is invented), real TWINT
  credentials (the owner adds them), invoices with VAT numbers for external customers (a PDF receipt is a later step),
  shipping-label APIs.

## 2. Roles

| role | who | can |
|---|---|---|
| visitor | not logged in | home, "Our workflow", workload, register, log in, password reset |
| customer | every registered user (email verified) | own orders: upload, suggestions, quote, place, pay, track, reports; profile |
| group admin | a customer with the admin flag in their group's membership | everything a customer can, plus: see all orders of the group, approve / reject Kostenstelle orders of the group |
| operator | staff (site role) | backend: orders (check / reject), builds (pack, review, edit layout, release, advance states, exports), QM (notes, measurements, photos, pass / fail), reports, workload |
| admin | staff (site role) | everything an operator can, plus: groups, users and roles, prices, materials / finishes, settings, popup messages, accounting CSV |

A user has exactly one site role (`customer`, `operator`, `admin`). A customer belongs to at most one group at a
time (the brief: "every customer belongs to a group"); without a group they can upload and see quotes but not place
orders, and the page says so. **[decision]** Staff accounts need no group.

## 3. Groups

* A group is either a **startup** (kind `startup`) or an **ETH cost centre** (kind `eth`; "every Kostenstelle has a
  group": one group per Kostenstelle number, the number is unique and required for this kind).
* Fields: name, kind, Kostenstelle number (eth), payment method (`kostenstelle` or `twint`; eth groups default to
  `kostenstelle`, startups to `twint`), billing contact (name, email, address), invite code, active flag, approval
  required (Kostenstelle; default on), notes.
* Admins create, edit and **deactivate** groups (a deactivated group cannot place orders; its open orders continue;
  nothing is deleted). Admins assign users to groups and set / remove the group-admin flag.
* Joining: **[decision]** at registration a customer may enter the group's invite code (shown to admins and group
  admins); without a code the account waits until an admin assigns a group. Admins can regenerate a code.

## 4. Pages

Customer side (top menu: Orders · New order · Workload · Our workflow · account menu):

| page | content |
|---|---|
| `/` | home: what we print (PA12, TPU), how ordering works, links |
| `/register`, `/login`, `/logout`, `/verify/<token>`, `/password/forgot`, `/password/reset/<token>` | accounts |
| `/orders` | my orders (and, for a group admin, the group's), status, total, payment state |
| `/orders/new` | upload STEP / STL / 3MF (several), per part: analysis status, thumbnail-free part card with dimensions and classes, **design suggestions** per material and finish, settings (material, finish, quantity, goal, holes critical, keep copies together), live **quote**, optional desired date, comment, place order |
| `/orders/<id>` | status timeline, items with their copies and builds, payment / approval, suggestions, messages, QM report download |
| `/orders/<id>/pay` | starts the TWINT checkout (redirect to the provider's hosted page) |
| `/approvals` | group admin: Kostenstelle orders waiting for approval (approve / reject with a reason) |
| `/workload` | queue per material: copies waiting, builds planned, estimated lead time (also public) |
| `/workflow` | "Our workflow": the sketch of the print room (SVG) and the order's journey step by step |
| `/account` | name, email, password change, group |

After login every page shows **popup messages** that are active and targeted to the user and not yet marked seen
("Got it" stores the seen state).

Backend (`/admin/...`, operator and admin):

| page | content |
|---|---|
| dashboard | counts per state, builds in progress, workload, jobs of the worker |
| orders | filter by state / material / group; detail: items, files, analysis, check / reject, cancel, notes |
| builds | list per state; "Plan builds now"; detail: 3D view of the layout, figures (height, density, min gap, nest check), parts with order ids, **layout editor** (knapsack_edit), release, exports (3MF, STEP, knapsack PDF report), state buttons, QM |
| QM | per build: per order item pass / fail, measurements, notes, photos; "QM done" makes the reports |
| groups, users | create / edit / deactivate groups, assign users, group admins, site roles |
| prices | the price table (placeholder values) |
| materials / finishes | which finish goes with which material, notes shown to customers |
| settings | packing thresholds, durations for the lead-time estimate, capacity |
| popups | create / edit popup messages: title, text, from / until, all users or groups; seen counts |
| accounting | monthly Kostenstelle CSV export |

## 5. Data model (SQLAlchemy, SQLite by default, PostgreSQL via `PORTAL_DATABASE_URL`)

```
User(id, email unique, name, password_hash, role[customer|operator|admin], email_verified_at, active,
     created_at, last_login_at, failed_logins, locked_until)
Group(id, name, kind[startup|eth], cost_center unique null, payment_method[kostenstelle|twint], approval_required,
      billing_name, billing_email, billing_address, invite_code unique, active, notes, created_at)
Membership(id, user_id unique, group_id, is_group_admin, created_at)
Session(id, token_hash unique, user_id, csrf_token, created_at, last_seen_at, expires_at, ip, user_agent)
Token(id, user_id, kind[verify|reset], token_hash unique, expires_at, used_at)
Upload(id, user_id, original_name, stored_name, size, sha256, kind[step|stl|3mf], status[pending|analysing|ready|
       failed], error, analysis JSON, parts JSON, created_at)            # one file; a 3MF / multi-solid STEP may hold several parts
Order(id, number "P-2026-00042", user_id, group_id, status, payment_method, payment_status[pending|paid|approved|
      rejected|failed|not_required], cost_center, due_date, desired_date, comment, totals JSON (net, vat, gross,
      lines), currency, created_at, placed_at, checked_at, approved_by, approved_at, rejected_reason, paid_at,
      ready_at, shipped_at, cancelled_at, report_path, report_sent_at, accounting_exported_at)
OrderItem(id, order_id, upload_id, part_index, name, material[PA12|TPU], finishes JSON ["dyeing", "vapor_smoothing"],
          qty, goal[balanced|look|accuracy|mechanical], holes_critical, grouped, unit_price, line_total,
          analysis JSON (the part's knapsack analysis, suggestions), status, qm_status[open|pass|fail], qm_notes)
Payment(id, order_id, provider, provider_ref unique, amount_rappen, currency, status[created|pending|paid|failed|
        cancelled], redirect_url, raw JSON, created_at, updated_at)
PaymentEvent(id, provider, event_id unique, payment_id, payload JSON, received_at)      # webhook idempotency
Build(id, number "B-PA12-0007", material, status, reason[full|due|manual], settings JSON, summary JSON (knapsack),
      height_mm, density, n_copies, dir, files JSON, error, created_at, packed_at, released_at, printing_at,
      cooling_at, post_at, qm_at, done_at, operator_notes, printer, build_unit, edit_moves JSON)
BuildCopy(id, build_id, order_item_id, copy_no, knapsack_name, placed bool, R JSON, t JSON, lo JSON, hi JSON,
          nested_in, qm_status, measurements JSON)
QMRecord(id, build_id, order_item_id null, author_id, kind[note|measurement|photo|result], text, value, unit,
         nominal, tol, file_path, created_at)
Popup(id, title, body, starts_at, ends_at, target[all|groups], group_ids JSON, active, created_by, created_at)
PopupSeen(id, popup_id, user_id, seen_at)  unique(popup_id, user_id)
Setting(key, value JSON)                       # prices, materials / finishes, packing, durations
Job(id, kind[analyse|plan|pack|report|email], ref, status[queued|running|done|failed], attempts, payload JSON,
    result JSON, error, run_after, locked_by, locked_at, created_at, finished_at)
AuditLog(id, user_id, action, target, detail JSON, ip, created_at)
```

## 6. Order and item states

```
received ──(check: automatic or operator)──▶ checked ──(paid / approved)──▶ queued ──▶ packed ──▶ printing
   │                                                                                   (in a build)
   ├─▶ rejected (check failed, approval rejected)        cooling ──▶ post_processing ──▶ qm ──▶ ready ──▶ shipped
   └─▶ cancelled (by the customer before queued, or by staff)
```

* `received`: placed by the customer; the payment / approval runs in parallel (`payment_status`).
* `checked`: **[decision]** automatic when every part of the order passed the analysis without a blocking finding
  (the part fits the 5600 box with the clearances in some orientation, the mesh is closed / the volume is known);
  otherwise an operator checks it by hand (check or reject with a reason).
* `queued`: checked **and** (`paid` for TWINT, `approved` for Kostenstelle). Only queued copies are packed.
* `packed`: every copy of the order is in a build (an order spread over two builds becomes `packed` when the last
  copy is). Partial states are shown per item.
* `printing`, `cooling` (cooling / unpacking), `post_processing`, `qm`: follow the build(s) the copies lie in; an
  order shows the least advanced state of its items, an item the least advanced of its copies.
* `ready`: QM passed for every item → the QM report PDF is made and emailed; `shipped`: staff marks it shipped or
  picked up.
* Every change is written to `AuditLog` and shown in the order's timeline; the customer gets an email at placed,
  approved / paid, rejected, packed, ready, shipped (**[decision]** not for every intermediate state).

## 7. Payment

### ETH Kostenstelle
1. The group's payment method is `kostenstelle`; the order carries the group's Kostenstelle number.
2. The group admin approves (or rejects with a reason) on `/approvals`; they are emailed when an order waits.
   **[decision]** an order placed by a group admin of the group is approved by placing it; a group without approval
   (flag off) approves at once.
3. Accounting: `/admin/accounting` exports a **monthly CSV** (UTF-8 with BOM, `;` separated for Swiss Excel):
   order number, order date, completion date, Kostenstelle, group, orderer name / email, approver, items (material,
   finish, qty), net CHF. **[decision]** an order counts in the month it became `ready` (the service was delivered);
   cancelled / rejected orders never count; the export marks the orders as exported (re-export of a month is
   possible and flagged). No ETH API is used or invented.

### TWINT (external customers)
* Provider adapter (`orderportal/payments`): `create_checkout(order, amount, urls) -> (ref, redirect_url)`,
  `parse_webhook(headers, body) -> event`, `fetch_status(ref) -> status`.
* `mock` (development and tests): a local "hosted payment page" `/pay/mock/<ref>` with "Pay with TWINT (mock)" and
  "Cancel"; it sends an HMAC-signed webhook to `/payments/webhook/mock` like a real provider.
* `payrexx` (Payrexx Gateway style, TWINT as payment method): creates a gateway with amount in Rappen, currency CHF,
  `pm[]=twint`, success / cancel / failed URLs, reference = order number; the webhook is never trusted alone: the
  adapter fetches the gateway status from the provider before an order is marked paid. Configured with
  `PORTAL_PAYMENT_PROVIDER=payrexx`, `PAYREXX_INSTANCE`, `PAYREXX_API_SECRET`. **Not tested against the real API**
  (no credentials here); the owner adds credentials and runs the provider's test mode first. Datatrans / Wallee fit
  the same interface.
* Webhooks are idempotent (`PaymentEvent.event_id` unique), amounts are checked against the order, a paid order is
  never set back to unpaid by a late "cancelled" event.

## 8. Packer integration (knapsack)

> **v0.3: the packing part of this section is withdrawn** (the owner's decision, section 17): the portal no longer
> batches, packs, edits layouts or writes knapsack's exports. Print jobs are made by hand (section 17). What stays is
> the **analysis on upload** (first bullet), read-only with knapsack's learning switched off.

* **Analysis on upload** (worker job `analyse`): `knapsack_core.load_file` (a multi-solid STEP or a 3MF build is split
  into its parts), `knapsack_rules.analyze`, the rule-book best orientation (`Packer.best_orientation`) and
  `knapsack_rules.issue_map` in that orientation, per material (PA12 and TPU weights differ: `matsurf`). The result is
  stored as JSON on the upload; the meshes stay on disk.
* **Customer part settings → knapsack part rules**: goal → `priority` (balanced / look / accuracy / mechanical),
  "holes / threads critical" → `holes_critical`, "keep copies together" → `grouping: grouped`, otherwise
  `scattered`; orientation `auto`. **[decision]** face roles and load axes are not offered to customers (they need the
  3D picker of knapsack's app); an operator can add them in knapsack's own app if needed.
* **Batching** (worker job `plan`, every 5 minutes and after every order that becomes queued): per material, the
  queued copies not yet in a build, sorted by due date. A build is proposed when
  * **full**: the queued part volume reaches the fill target (**[placeholder]** 8 % of the 380 × 284 × 380 mm box =
    3.28 l of parts, HP56 p5's 8-12 % density measured on the whole box), or
  * **due**: the earliest due date minus the downstream time (print + cooling + post-processing + QM, from settings)
    is within the safety margin (default 1 working day), or
  * **manual**: an operator presses "Plan build now" (optionally per material).
  The candidate set is limited to about 14 % of the box volume (**[decision]**: above HP's 12 %, so the engine — not
  the portal — decides what fits); the packer then packs it. Copies that did not fit stay queued for the next build.
* **Packing** (worker job `pack`): `knapsack_core.pack` with the build settings (box 380 × 284 × 380, material, print
  profile balanced, gap 5 mm, run time Normal; tests use a fast profile), every copy's template named after its order
  item (`P2026-00042-1_bracket`), so every copy name in the STEP, 3MF, GLB, CSV / JSON and PDF carries the order
  number. The placement of every copy is stored in `BuildCopy` (rotation, translation, box, nested host) and the live
  layout is kept on disk (`layout.pkl`, written by the portal only) so the editor works after a restart.
* **Review and edit**: the build page shows knapsack's figures and a 3D view (knapsack's three.js, GLB); the layout
  editor uses `knapsack_edit.EditLayout` (moves in X / Y / Z, turns about Z, every move checked like knapsack's final
  check; save re-writes the outputs). Release is refused while the layout has invalid parts.
* **Release and exports**: release writes the 3MF (for HP SmartStream / the printer software) and the STEP and the
  knapsack PDF build report, exactly as knapsack does (`export_files`, `knapsack_report.write_report_pdf`). The build
  then follows `released → printing → cooling → post_processing → qm → done`, set by the operator.
* **Traceability**: each part copy keeps its order id through packing (template name), printing (3MF object name),
  QM (QM records per order item, per copy measurements) and the report.

## 9. Design suggestion maker

On upload the worker analyses every part; the order page shows per part, for the chosen material and finish:

* **Issues that could occur** with the rule-book orientation: stair-stepping, flat tops / capillarity, flat overhangs
  (thermal bleed), thin vertical walls (porosity), fine features facing up, holes / pins not vertical, warpage of flat
  panels and long thin parts, dense parts (sinks, elephant skin), enclosed cavities (trapped powder, hot spots), tall
  parts, ribs, tiger stripes do not apply (PA12S / PA12W only), TPU large horizontal sections — from knapsack's
  analysis, classes and `issue_map`, each with its rule id and source (HP56 page, or the HP partner document marked
  "excerpt").
* **Concrete suggestions** how to change the design (e.g. "add two escape holes of 5 mm to the enclosed cavity
  (HP56 p35-36)", "hollow the part with 2 mm walls and two 5 mm drain holes (HP56 p21)", "thicken walls below 2 mm",
  "split the 260 mm plate or add ribs on the underside").
* **Per finish**: dyeing (dye penetrates only a fraction of a mm: sharp edges and fine text may show grey after
  tumbling; parts are dyed black / dark only), vapor smoothing (rounds sharp edges and fine text, slight dimensional
  change, closes surface porosity; enclosed cavities need escape holes).
* Sources: only HP56, HP17, HPDG, FAM-TPU (as in knapsack's rule book) and the HP–AMT post-processing partnership for
  vapor smoothing; numbers HP does not give are labelled **"shop default"**. No non-HP shop handbook is cited or
  reconstructed.
* Blocking findings (part larger than the build box with its clearances, no closed volume) make the automatic check
  fail and are shown as such.

## 10. Materials and finishes

| material | dyeing | vapor smoothing | both |
|---|---|---|---|
| PA12 (HP 3D HR PA 12) | yes (black) | yes | yes (dye first, then smooth) |
| TPU (BASF Ultrasint TPU01) | **not offered** [decision] | yes | no |

* Vapor smoothing: the HP–AMT alliance lists HP 3D HR PA 12 and BASF Ultrasint TPU01 for AMT PostPro vapor smoothing
  (HP partner announcement, excerpt). Dyeing PA12 is the standard MJF finish (the grey parts take dark colours).
* TPU dyeing: partner sources show TPU can be dyed, but our TPU station has no dye bath — **[decision]**, the owner
  can switch it on in *Materials / finishes*. The UI shows the matrix and disables impossible choices with the reason.

## 11. Workload and lead time

Computed from the real queue on every request (cached 60 s): per material the queued copies and their part volume,
the builds planned (packing / review / released) and in progress, and the **estimated lead time**: a small simulation
of the room — one printer shared by both materials; a build needs a free build unit of its material (2 for PA12, 1
for TPU) for printing plus cooling; then the material's processing station (one each) for post-processing and QM.
The queue is split into builds of the fill target; durations are settings (**[placeholder]**: print 2 h + 1.1 h per
cm of build height, natural cooling as long as the print plus 50 % for warpage-prone builds, post-processing 1 day
per build, QM 0.5 day, plus the waiting time until a build is full or due).

## 12. Customer QM report (PDF)

Made when the order passes QM (worker job `report`), emailed to the orderer (PDF attached; the group admin in copy for
Kostenstelle orders) and downloadable on the order page. A4, knapsack's report style (`knapsack_report` primitives).

* Cover: order number, customer, group / Kostenstelle, dates (placed, approved / paid, printed, ready), items, status
  of QM, the build(s).
* Per item and copy: part id (`P2026-00042-1_bracket_2`), material, finish, quantity, orientation in the build (Euler
  angles and which side faced up), position in the build (box corner, height in the build), nested host if any.
* Build views (iso and top) with **only this order's parts in colour**, the other customers' parts as anonymous grey
  shapes (**[decision]** no names of other customers' parts).
* The build's checks from knapsack: every part inside the box and clearances, smallest gap against the required gap,
  detangling check (P-NEST), density, height, fused-area summary, process advice (material, profile, cooling).
* Process data: printer, build unit, material, print profile, build number, dates of printing / cooling /
  post-processing / QM.
* QM: operator notes, measurements (nominal, measured, tolerance, pass / fail), photos, QM result and the operator.
* Design suggestions given at upload, for the record.

## 13. Decisions the owner can overrule

1. Invite codes for joining a group; no group = no ordering. Staff need no group.
2. Automatic check when the analysis has no blocking finding; otherwise an operator checks.
3. A group admin's own Kostenstelle order is approved by placing it; groups can switch approval off.
4. Kostenstelle orders are charged in the month they became ready; CSV `;`-separated with BOM.
5. TPU + dyeing not offered by default; PA12 dyeing = black.
6. Prices are placeholders (CHF): see *Prices*. VAT 8.1 % for TWINT (external) orders, none for internal
   Kostenstelle orders.
7. Builds: fill target 8 % of the box volume, candidate cap 14 %, due-date margin 1 working day, plan every 5 min.
8. Standard due date = placed + 10 working days unless the customer asks for a later date (an earlier date is a
   request the operator sees, not a promise).
9. Emails at placed / approval needed / approved / paid / rejected / packed / ready / shipped only.
10. Customer reports show other customers' parts only as grey shapes, without names.
11. Customers set goal, holes critical and grouping; face roles / load axes stay in knapsack's app.
12. Uploads: STEP / STP, STL, 3MF; at most 100 MB per file, 20 files per order, 10 000 000 triangles per part.
13. Sessions: 8 h idle, 7 days absolute; lockout 15 min after 10 failed logins; reset links valid 1 h, verify links
    24 h.

## 14. Security

* Passwords: Argon2id (argon2-cffi defaults), minimum 10 characters, checked against the email and a short list of
  common passwords; rehash on login when parameters change.
* Sessions: random 32-byte token in an `HttpOnly`, `SameSite=Lax`, `Secure` (production) cookie; only its SHA-256 is
  stored; rotated at login; idle and absolute timeouts; logout deletes it.
* CSRF: a per-session synchronizer token in every form (`csrf_token`) and in the `X-CSRF-Token` header of fetch
  calls, compared in constant time; webhooks are exempt and verified by signature / status fetch instead.
* Email verification before ordering; password reset by single-use hashed tokens; the reset / register answers do not
  reveal whether an email exists.
* Rate limits (sliding window, per IP and per account): login 10 / 5 min, register 5 / h, forgot 5 / h, uploads 60 / h,
  quote 120 / min. **[decision]** in-process limiter; behind several processes put the limits in the reverse proxy
  too.
* Authorisation on every object: a customer sees only their own orders (a group admin also the group's), uploads and
  reports; staff routes check the role; ids in URLs are checked, never trusted.
* Uploads: extension allow-list, content check (STEP header `ISO-10303-21`, STL binary size formula or ASCII `solid`,
  3MF zip with `3D/3dmodel.model`, zip entry count / ratio / size limits against zip bombs), size limit, random stored
  names outside any served folder, parsed only by the worker, never executed; downloads with
  `Content-Disposition: attachment`.
* Headers: Content-Security-Policy (self only; the 3D view's module scripts are self-hosted), `X-Frame-Options: DENY`,
  `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, HSTS in production.
* Audit log of logins, role and group changes, approvals, payments, state changes.
* Secrets only from the environment (`PORTAL_SECRET_KEY`, SMTP, payment); production refuses to start with the
  development secret.

## 15. Technology

* Python 3.10+, FastAPI + Uvicorn, SQLAlchemy 2 (SQLite file by default, PostgreSQL by URL), Jinja2 server-rendered
  pages with small vanilla JS modules, knapsack's vendored three.js for 3D views, Argon2.
* Navy theme from knapsack's app (same tokens, WCAG AA contrast), light theme behind a toggle.
* Email: `console` (log), `file` (`data/mail/*.eml`, development default) or `smtp` (STARTTLS / SSL) backend.
* Worker: a job table in the database. `PORTAL_WORKER=thread` (default) runs it inside the web process; `external`
  runs it as `python -m orderportal.worker` (one process; packing runs one build at a time).
* Start: `./portal/start_portal.sh` (or `.command` / `.bat`): creates the venv (shared with knapsack's), installs, and
  starts on http://127.0.0.1:8770 with demo data on first start (`--seed`). Deployment behind HTTPS: `portal/README.md`.
* Tests: `pytest portal/tests` (unit, API, security), `pytest portal/tests/e2e` (Chromium flow: register → upload →
  suggestions → quote → pay mock TWINT and Kostenstelle approval → automatic build → release → QM → report email).


## 16. Version 0.2 — the owner's requests of 2026-10-20

| # | request | what the portal does (v0.2) | where |
|---|---|---|---|
| 1 | The analysis may intimidate new users | The order page shows only the **possible issues** (warnings, short, collapsed: "n possible issues in print - how to avoid them") or "✓ No issue expected". The full feedback (orientation, risk picture, every rule with its source) is on the separate **Design check** playground (`/design-check`, no prices, no order). Once an order is placed, the customer's order page and QM report show **no issues** any more (operators still see the analysis) | `order_new.js`, `design_check.html` |
| 2 | See the part, several parts listed, operators inspect it | Every uploaded part is listed with a **3D view** (turns by itself; drag to rotate, scroll / pinch to zoom, double-click to fit), on the customer's order page and on the operator's order page (with zoom and finish buttons). The 3D model (GLB) is made at the analysis, or on first view for older uploads | `part_view.js`, `/api/uploads/<id>/part/<k>.glb` |
| 3 | Cybersecurity, making a website | [SECURITY.md](SECURITY.md): hosting (an ETH VM or a Swiss cloud), domain, TLS, ETH SSO as the recommended next step, server hardening, backups, monitoring, dependency checks (`pip-audit`: no known vulnerability after pinning certifi), nDSG, a pentest before launch | `SECURITY.md`, `README.md` |
| 4 | A chat per order; several operators need to know what was done | **Messages** on every order page (customer ↔ print service; the customer is emailed on an answer, the assigned operator on a customer message), **internal notes** (staff only), an **assigned operator** ("Take it myself"), a **next step** handover note, the full history with the operator of every step; dashboard: *My orders*, *Unread messages*; order list filters *assigned to me* / *unread* | `chat.html`, `chat.js`, `services.post_message` |
| 5 | Verify the Kostenstelle; no waiting for approval | A **registry of ETH Kostenstellen** imported from ETH's list (Admin ▸ Kostenstellen: CSV upload with English or German headers, or a read-only SQL sync `PORTAL_KS_SQL_URL` / `PORTAL_KS_SQL_QUERY`). At ordering the number is checked live (name and unit shown, never the responsible person's email); a number in the list, active and not expired, is **accepted at once**. The responsible person gets an information email (switchable). The v0.1 group-admin approval stays available as an option (`kostenstelle.approval = group_admin`) | `costcenters.py` |
| 6/7 | Automatic emails: accepted, ready for pickup | Emails at placed, **accepted** (paid or Kostenstelle accepted, with the expected date), rejected / cancelled, **ready for pickup** (where, when, with the QM report), **picked up**, a new chat message, and the Kostenstelle information. The templates are editable (Admin ▸ Emails, placeholders) | `catalog.DEFAULTS["emails"]` |
| 8 | Setting the status | The status follows the builds (build page buttons: released → printing → cooling → post-processing → QM; QM passed → ready). Operators can also **set any status by hand** with a required reason (operator order page ▸ Handover); the customer sees a status line in the chat and gets the emails of accepted / ready / picked up / rejected / cancelled | `services.set_status` |
| 9 | Automated QM measurement | When a build reaches post-processing, every item gets a **measurement plan**: the customer's **critical dimensions** (entered at ordering, under *More options*) plus dimensions **picked at random** from the geometry (overall dimensions, hole diameters; reproducible, unpredictable for the operator), each with nominal, tolerance (shop default: the larger of 0.3 mm and 0.3 %), the copy to measure and how. The operator types the values on the build page; an item passes only when every planned dimension is measured (out of tolerance only with a note). The plan is in the QM report; all reports are listed under **QM reports** in the customer's account | `qm.py`, `Measurement` |
| 10 | Show the finished look | The 3D views have a **finish preview** (as printed, dyed, vapor smoothed, both) from physically based materials (grain, roughness, gloss) - an illustration, labelled as such. Next step (not built): train an appearance model on our own QM photos, which the portal already stores per item and finish | `part_view.js` `FINISH_LOOK` |
| 11 | The workflow as a 3D line drawing with a guided camera | "Our workflow" is a **3D fine-line drawing of the site** (three.js): bird's-eye view, then each step flies the camera to its station with a small animation (carriage sweep, build unit rolling to the cooling bay, the order's part travelling through the room); drag / zoom to look around; Play the tour. A **3D model of the real site** (GLB) can be uploaded later (Admin ▸ Settings ▸ Workflow model); the camera views are the `workflow` setting. The 2D sketch stays as the fallback without WebGL | `workflow3d.js` |
| 12 | No group needed with TWINT; ETH email addresses | Registration and ordering are open to **@ethz.ch and @student.ethz.ch** (and their subdomains; `PORTAL_ALLOWED_EMAIL_DOMAINS`; development also allows the demo data's example.org). **No group is needed**: the payment is chosen per order (TWINT, or a Kostenstelle from the list). Groups stay optional (invite codes, group admins) | `security.email_allowed`, `services.payment_choice` |
| i | Countdown to the next print | The menu shows **"Next print 1 d 03:12:45"** for everyone: the operator's **planned start** of a build (build page) or, without one, the estimate of the workload simulation (marked *est.*); "printing now" while a build prints | `workload.compute()["next_print"]`, `/api/next-print` |
| ii | Customer orientation with a lock | The 3D view shows the part **on the build plate in the rule-book orientation**; the customer can turn it (90° about X / Y / Z, or *Lay a face down* and click the face) and **lock** it (🔒). The portal shows the risks in that orientation and whether the rule book's is better. knapsack then packs the part **upright in that orientation** (its up side stays up; only turns about the vertical axis), B-rep and mesh turned together; the report and the operator pages show the copy in the customer's orientation | `analysis.rotate_template`, `issues_in` |
| iii | Interactive tutorial | **Our workflow ▸ Tutorial** (`/tutorial`): a sandbox of the order page with a sample part and a guided tour of 13 coach marks (upload, 3D view, orientation and lock, material, finish, quantity and price, critical dimensions, possible issues, payment, placing, after the order, the countdown); quotes and orientation checks use the real rules; nothing is saved. New customers get the offer once after login ("No thanks" or opening it ends it) | `tutorial.html`, `tutorial.js` |

Decisions of v0.2 the owner can overrule:

14. Accounts: ETH addresses and their subdomains (`d-mavt.ethz.ch` counts as `ethz.ch`).
15. A Kostenstelle in the registry is accepted without anyone's approval; its responsible person gets an information
    email (they can object). An unknown or inactive number is refused (the customer can pay with TWINT).
16. Kostenstelle numbers are compared without spaces, dots and dashes (`1-234 567` = `1234567`).
17. QM: 3 random dimensions per item (overall dimensions and hole diameters), tolerance max(0.3 mm, 0.3 %), each on a
    random copy; passing an item out of tolerance needs a note.
18. A locked orientation keeps its up side; the packer may still turn the part about the vertical axis (HP56 p9:
    rotation about Z keeps the quality; a fully fixed placement would pack much worse). The customer report shows
    the customer's orientation.
19. Countdown: the earliest planned start of a build in review / released, else the simulation's estimate.
20. Dates are stored in UTC and shown in `Europe/Zurich` (`PORTAL_TIMEZONE`).
21. The customer's QM report no longer lists design issues; the operators still see the analysis.

## 17. Version 0.3 — the owner's review of v0.2 (2026-10-21)

The owner's review: "buttons are overlapping, the tutorials do not work at all ... the streamline is not so clear for
the operator. How does he handle / register every step made? We print irregularly - whenever we have enough parts
that justify the workload - so a good overview of what is in which process step is needed ... the operator needs a
history ... it is not possible to upload any parts". Then, on knapsack: leave it for later, "I'd rather play it safe
and integrate once both the portal and knapsack do work well enough" (because of knapsack's learning environment);
today's workflow is netfabb, and the hard part is a build that is full: "we have to declare to the customer that
the order is in a different processed build and will take another day".

| # | finding / request | cause (v0.2) | what the portal does (v0.3) | where |
|---|---|---|---|---|
| 1 | Uploading is not possible | (a) The upload page's script imported the 3D view, which needed three.js through an **import map** (an inline script allowed by its hash in the CSP). Where a browser refused it, or three.js did not load, the whole page script stopped: choosing files did nothing. (b) Without WebGL the card of a part threw while being built. (c) Design check and New order shared **one list of at most 20 open files**, failed ones included: after some tries every upload was refused | No import map: the portal serves knapsack's three.js with its imports rewritten (`/vendor/...`), CSP `script-src 'self'`. The 3D view is **optional**: it loads in the background, and a part shows its **picture** when the browser cannot show 3D. **One WebGL context** for all views of a page (the browser's limit of ~16 lost the first views of a large order). Separate lists for Design check and New order ("Order these parts" moves them), failed files do not count, **Remove all**, a clear message at the limit. Tested in Chromium with and without WebGL, desktop and phone | `app.vendor_file`, `part_view.js`, `part_common.js`, `order_new.js` |
| 2 | The tutorials do not work | The same script failure (the sample part could not load), and the popup message lay over the tutorial page | No popups or tutorial offer on `/tutorial`; the tour works with and without WebGL (all 13 steps checked at 1440, 1280, 1024 and 390 px) | `tutorial.js`, `app.render` |
| 3 | Buttons overlap | The header kept one line (no wrapping) in a container of 1180 px, but brand, menu, countdown and account need about 1250 px: the menu ran into the countdown at most widths | The header **wraps** instead of overlapping (not sticky on phones), the backend's admin pages are one **Admin ▾** menu, the content is 1280 px wide. An automated test checks every main page at 390, 768, 1024, 1280 and 1440 px for overlapping controls and sideways scrolling | `portal.css`, `tests/e2e/test_layout.py` |
| 4 | How many orders are where | – | The backend's **process banner**: New · Waiting for print · Planned · Printing · Cooling · Post-processing · Quality check · Ready for pickup · Picked up (30 days), each with its number of **orders, parts and print jobs**, each a link to its orders. **Production** (the backend's start page): the banner, *Needs you* (to check, unread messages, overdue, due soon, finishing steps to tick, QM to do, ready to hand over), *Waiting for print* per material with a **fill meter**, the print jobs in progress and a **board** of the open orders per step (cards with customer, parts, due date, assignee, the next step, flags unread / overdue / split) | `production.pipeline`, `admin/dashboard.html` |
| 5 | A history: done at the bottom, not handled at the top | – | **Orders**: the open orders first, sorted by process step (new on top) and due date, with a small step bar, the next step and the print jobs per order; below them the **History** (picked up, rejected, cancelled; the latest first). Search by order number, customer, email or Kostenstelle | `admin/orders.html`, `production.sort_open` |
| 6 | Register every step | – | **Print jobs** with the steps *planned → printing → cooling / unpacking → post-processing → quality check → done*: one button for the next step with what to do, each step **stamped with the operator and the time**, an **undo** of the last step with a reason. Per item the **finishing steps** (unpacked & bead blasted; dyed and vapor smoothed where ordered) are ticked with name and time, one by one or for all parts of the job; the job goes to QM only when every step is ticked, and closes only when every item is passed or failed. The order page shows its steps with date and operator, the next step, its print jobs and a readable history | `production.py`, `admin/build.html`, `admin/order.html` |
| 7 | We print irregularly, when enough parts justify a build | v0.2 planned builds automatically (full or due) | **No automatic planning.** The operator decides: the fill meter compares the waiting parts' volume with a worthwhile build (Settings ▸ packing: 8 % of the build volume, HP's 8-12 % packing density), with the oldest waiting time and the earliest due date; *Needs you* warns before due dates | `production.waiting_summary` |
| 8 | knapsack: not now | – | The portal **does not pack** (no batching, layouts, editor or knapsack exports; `packing.py` and the build editor are removed - v0.2 is in the git history). knapsack's rule book stays, **read-only**, for the design check (learning off; `KNAPSACK_LEARN_DIR` points at an unused folder; a test fails if anything would read or write learning data) | `context.Portal`, `tests/test_flow.py` |
| 9 | Today's netfabb workflow, and a full build | – | **Plan print**: the waiting parts per material (the earliest due date first) with ticks and copies, a live total and fill. **Download for netfabb**: a zip with one STL per part named `<part id>_x<copies>_<material>[_dyed][_smoothed][_LOCKED]_<name>.stl` (a locked orientation is already turned), a `manifest.csv` (order, customer, finish, due date, critical dimensions) and a README; the download is noted on the parts (who, when). **Create the print job** with the parts that fit, with the print date (the countdown) and an email to the customers, or add them to a planned job. **Did not fit**: on the job's page enter the copies that did not fit and press *Move to the next print job* - it is made for the next workday when there is none - and the customers get an email: "the build of <date> is full, so <n> part(s) of your order will be printed in the next build on <date> ... ready around <date>". Orders split over jobs carry a **split** flag; the customer's order page shows each print date and the expected pickup date | `admin/plan.html`, `netfabb.py`, `production.move_copies` |

Data model: `builds` are print jobs (`status` planned … done, `stamps` per state, `created_by`; the v0.2 states of
an old database are mapped: review / released → planned, packing / failed → cancelled), `order_items.steps` (the
finishing steps and the netfabb download, with who and when), `uploads.purpose` (order | check). Order states are
unchanged; `queued` is shown as *Accepted · waiting for print* and `packed` as *Planned for printing*. New emails:
**planned** and **rescheduled** (editable under Admin ▸ Emails).

Decisions of v0.3 the owner can overrule:

22. Parts that did not fit go to the next planned print job of the material, or to a new one one workday after the
    full job (same time); the operator can change its date.
23. The print-date email goes out when a job is made with a date and its box is ticked (ticked by default); the
    "next build" email when parts move (ticked by default). Changing a job's date emails only when ticked.
24. "Did not fit" moves the highest copy numbers of the part.
25. A print job can be cancelled only while planned; its parts go back to waiting. A printing job is never cancelled
    in the portal (a failed print: undo to planned with a reason, or set the orders by hand).
26. Post-processing → quality check needs every finishing step ticked; closing the job needs a QM decision for every
    item in it.
27. The netfabb file is the part's 3D-view mesh (full resolution, mm, centred on its box) as STL; without one (a very
    large mesh) the uploaded file itself.
28. The countdown shows the operator's planned start whenever a planned job has one (the estimate only without).
29. Up to 20 files per page (New order, Design check), failed ones not counted.

## 18. Version 0.4 — knapsack under the operator's control (2026-10-21)

The owner's requests: "I do get this error '[Errno 48] error while attempting to bind on address ('127.0.0.1',
8770)' when trying to open the order portal. Why? Please fix. Also implement the new tour/tutorial tool and
implement knapsack as it was in v5 into the portal, but let the operator pull the orders from the portal into
knapsack so he has control over when to print what. Also implement it that the app says that for a print with half
the height at 5 percent packing density it is 'worth' it. Do not pre pack and review if anything from our tonight's
session has been left out."

| # | request | what the portal does (v0.4) | where |
|---|---|---|---|
| 1 | Errno 48 | **Why:** errno 48 is macOS' "address already in use": another program listened on port 8770 - nearly always the portal of an earlier start, still running in its Terminal window (closing the browser does not stop it), so the new start could not open the port and stopped. **Fix:** a start looks at the port first. An order portal there (any version: v0.4+ answers `/healthz` with its name and version, older ones are recognised by their page) is stopped - v0.4+ through a shutdown endpoint with a token from the data folder (`portal.pid`, readable by the user only), older ones by ending the process listening on the port when its command line is `run_portal.py` - and the new one takes the port. Another program keeps its port; the portal takes the next free one and says so. `--stop` (and `stop_portal.command` / `.bat`) stops a running portal; Ctrl+C, closing the window and SIGTERM stop it cleanly (knapsack too). Production: nothing is stopped (`--keep-old` does the same) | `launch.py`, `run_portal.py`, `app.control_shutdown` |
| 2 | The tour / tutorial tool | One coach-mark tool (`tour.js`) for the customer's **tutorial** (the sandbox order, 13 steps) and **"? Tour of this page"** on Production, Orders, Plan print, knapsack, Print jobs, a print job, an order (backend) and the home page, Orders, an order, New order and the Design check (customers). The backend's tours lead from one page to the next (Production → Orders → Plan print → knapsack → Print jobs, `?tour=1`); a step whose element is not on the page (nothing planned yet) is left out; a tour button pulses until its tour was seen once; no popup message lies over a tour. The home page shows the tutorial, the 3D site tour and the page tours | `static/tour.js`, `static/tutorial.js`, the templates' `tour` blocks |
| 3 | knapsack as in v5, the operator pulls the orders | knapsack's app (knapsack 5, **unchanged**) runs as its own program next to the portal: `run_portal.py` starts it (its own work folder `data/knapsack`, knapsack's usual learning folder, never the portal's environment) or uses one that runs already; it stops with the portal. The backend's **knapsack** page: knapsack's status (start it there), **1 Pull orders into knapsack** - the waiting parts per material grouped by order (tick an order or single parts and their copies; a live meter; *remove the parts knapsack holds first*) go into knapsack through its API as `<part id>_<name>.<ext>` (the uploaded STEP when it is a single part, else the part's mesh as STL, turned to a locked orientation) with the customer's settings (locked → upright, goal → priority, critical holes, keep together → grouped) and their copies; a part knapsack holds already gets the new number of copies; the pull is noted on the parts and on the orders' history. **2 Pack in knapsack** - knapsack's own page embedded in the portal page (or in its own tab): its settings, Pack, its 3D result, layout editor, exports, ratings - and its learning data, as in knapsack 5. **3 Take the result over** - knapsack's latest result appears by itself, mapped to the orders by the part ids in its copies' names: per part placed / did not fit / still waiting; the material must match; the copies that fit become a print job (`reason` knapsack, print date, the customers' email); the others stay waiting or go into the next print job (made for the next print day) and their customers get the "next build" email; each copy keeps its place in the layout (name, position, rotation - in the QM report); knapsack's **3MF** (for HP SmartStream) and its **report (PDF)** are saved with the job; the parts with nothing left waiting leave knapsack. Plan print has *Pull into knapsack instead*; Production, the order page and Print jobs link to the page | `knapsack_bridge.py`, `web_knapsack.py`, `admin/knapsack.html`, `admin/_knapsack_result.html`, `static/knapsack.js` |
| 4 | "Worth it": half the height at 5 % packing density | A build is **worth printing** when its parts fill half the build height at 5 % packing density: part volume ≥ `worth_density` (0.05) × `worth_height_share` (0.5) × build volume = **1025 cm³** in the 380 × 284 × 380 mm unit (Settings ▸ packing). The meters of Production, Plan print and knapsack compare the waiting / ticked parts with it; *Needs you* says "PA12: a build is worth printing"; knapsack's result gets the verdict - *✓ Worth printing* / *✗ Not worth printing yet* with its part volume against the rule, the used height and its share of the build height, the packing density of the used height and of the whole build - which the print job keeps. The workload estimate prints a build once it is worth it. (The same parts lower and denser, or the full height a little less dense, are as worth it: the part volume counts) | `production.worth_cm3`, `production.worth_rule`, `knapsack_bridge.verdict`, `macros.worth_box` |
| 5 | Do not pre-pack | The portal never asks knapsack to pack (a test fails if it would) and never plans builds by itself: the operator pulls, packs in knapsack and takes over. Pulling does not plan anything (the order stays *waiting for print* until the take-over) | `tests/test_v04.py` |
| 6 | (later the same night) "worth printing now" should keep the 7-day deadline of orders in mind and flag them 2 days before | A new order is due **7 days** after it is placed (`deadline_days`; a weekend moves it to the Monday; a later desired date wins). **2 days before** its due date (`flag_days`) an order is **flagged** and a build with it is **worth printing now, full or not**: *Needs you* says "PA12: print now - 1 waiting order due within 2 days (P-… due tomorrow)" (red when overdue), the material on Production gets *print now*, the board and the order lists show "due tomorrow" / "overdue", Plan print and knapsack mark the rows (⚑ … - print now) and tick them with *Tick the flagged ones*, knapsack's verdict says *⚑ Print now - for the due dates* with the orders, a planned order due within 2 days asks to start its print job, and the workload estimate prints the last build at the latest 2 days before its earliest due date | `production.urgency`, `production.waiting_summary`, `services.standard_due`, `knapsack_bridge.verdict` |
| 7 | (later the same night) the report shows where in the build unit the part was packed - without the other parts (an IP issue) | The customer's QM report has **Where your parts were in the build unit**: the build unit as a wire box with **only the customer's own copies**, each in its place from knapsack's layout (its placement matrix applied to the part's geometry as knapsack packed it, saved with the print job at the take-over), in an isometric view, a top view and a front view, labelled item.copy as in the table of positions. The other parts of the build are **not drawn at all** - no outlines, names or boxes - and other orders' part ids in knapsack's advice stay "another part" | `layout_view.py`, `reports.py` |

Data model: no new tables; `order_items.steps.knapsack` (who / when / copies / knapsack's part), `builds.summary`
keeps knapsack's numbers (`knapsack` job, settings, used height, density, the copies' places, `worth` verdict),
`builds.files` the saved 3MF / PDF and the parts' geometry (`geom`), `build_copies.knapsack_name` and `pose` (with
the placement matrix). Settings ▸ packing: `worth_density`, `worth_height_share`, `full_density` (what a full build
holds, for the workload estimate; it replaces `fill_target`), `deadline_days` (7; it replaces
`standard_lead_workdays`, 10 working days) and `flag_days` (2; it replaces `due_margin_days`).

### 18.1 The review: every request of the session

| request (when) | status in v0.4 |
|---|---|
| **v0.1 brief 1** accounts and groups: registration, login, secure hashing, email verification, password reset, sessions, CSRF, rate limits; groups (startups, one per Kostenstelle), admins manage groups and group admins | done (v0.1); TWINT customers need no group (v0.2 #12) |
| **brief 2** ordering: STEP / STL / 3MF, PA12 / TPU, quantity, finishes with their compatibility in the UI, quote with configurable placeholder prices, order, status received → … → ready / shipped | done |
| **brief 3** payment: Kostenstelle (group admin approves, monthly CSV) and TWINT (hosted payment adapter, webhook, env config, mock) | done; a Kostenstelle in ETH's list is accepted at once (v0.2 #5); the Payrexx adapter is untested against the live API |
| **brief 4** orders into the packer: by material, the customers' part settings, a build proposed when full enough or due, the operator reviews / edits the layout and releases, exports to the printer software, each copy keeps its order id | **v0.4**: superseded by the owner's later decisions (no automatic packing; the operator decides) - pulled into knapsack with the customers' settings; *Needs you* proposes a build when it is worth printing or a due date is close; knapsack's layout editor; the take-over is the release; knapsack's 3MF for the printer; the part id in every copy's name, the copy's place in the report |
| **brief 5** design suggestions from knapsack's rule book (HP and HP partner sources only) | done; on the order page only the possible issues, the full feedback on the Design check (v0.2 #1) |
| **brief 6** workload from the real queue | done; uses the worth-it rule (v0.4) |
| **brief 7** customer QM report (PDF): part ids, orientation and position in the build, the build's checks, process data, notes / measurements / photos; emailed and in the account | done; **v0.4** brings back the position and rotation of each copy and knapsack's numbers for print jobs packed with knapsack |
| **brief 8** backend: roles, orders, groups, users, builds, prices, materials / finishes, workload, reports, popup messages (period, target, seen) | done |
| **brief 9** "Our workflow" with a sketch of the print room (1 printer, 2 stations, 3 build units) and the order's journey | done (SVG in v0.1, the 3D fine-line site tour in v0.2); v0.4 texts name knapsack and the worth-it rule |
| **brief, how to work**: SPEC.md, summary, stack, one-command start and launcher, HTTPS deployment, tests (unit, API, browser flow, security), seed data, git rules, zip and screenshots | done for every version (commits by Simon Harms, branch `order-portal`, no pull request) |
| **v0.2 #1** a playground for preliminary feedback, only possible issues before ordering | done (Design check; New order shows only the possible issues) |
| **v0.2 #2** the uploaded parts visible and turning, several listed; operators turn / zoom to inspect | done (3D views on New order, the order page, the backend's order page; a picture without WebGL) |
| **v0.2 #3** cybersecurity, a website | SECURITY.md, README (HTTPS deployment) |
| **v0.2 #4** a chat per order; statuses so an operator who jumps in knows what was done | done (chat with internal notes; handover, next step, the stamped steps and the readable history) |
| **v0.2 #5** check the Kostenstelle against ETH's database, no waiting for the admin; automatic emails (accepted, ready for pickup) | done (registry with CSV import / SQL sync; the emails, editable) |
| **v0.2 #8** setting the status | done (the steps' buttons, undo, the status by hand with a reason) |
| **v0.2 #9** automated QM measurement: random dimensions plus the customer's critical ones, measured by the operator, in the report, in the account | done |
| **v0.2 #10** show the finished look (dyed, smoothed) before printing | done as an illustration from material presets (no photo-trained model) |
| **v0.2 #11** a 3D fine-line drawing of the production site with camera moves, a 3D model to attach later | done (3D tour; Settings ▸ workflow model upload) |
| **v0.2 #12** TWINT needs no group; only the email domain ethz.ch / student.ethz.ch | done |
| **v0.2 (i)** countdown to the next print in the menu | done (the planned start of the next print job, else the estimate) |
| **v0.2 (ii)** the customer turns and locks the orientation | done; v0.4: knapsack keeps a locked part upright |
| **v0.2 (iii)** an interactive tutorial | done; v0.4 on the shared tour tool |
| **v0.3** overlapping buttons, tutorials, uploads | fixed in v0.3 (layout test at five widths, tutorial and uploads with and without WebGL); still checked in v0.4 |
| **v0.3** the operator registers every step; how many are where; history with done at the bottom | done (v0.3) |
| **knapsack, 2026-10-21**: "a different header where knapsack is and you can pull selected files of the not-yet-processed / new orders list and pack them" | **v0.4**: the knapsack page in the backend bar |
| **netfabb overflow**: two print jobs in one session; the customer is told that the order is in another build and takes another day | done (v0.3 *Move to the next print job*; v0.4 the take-over's "next print job" with the same email) |
| **"don't integrate knapsack because of the learning environment"** | superseded by today's request; knapsack's learning data now stays exactly as in knapsack 5 (knapsack's own app keeps it; the portal process neither reads nor writes it, and never packs) |
| **v0.4** Errno 48, tours, knapsack with pull, worth-it rule, no pre-packing; the 7-day deadline with the flag 2 days before; where the parts were in the build unit without the others | the table above |

Decisions of v0.4 the owner can overrule:

30. A new start stops an older portal on the same port (development); production never stops one. The stop asks
    the older portal to shut down (token) and ends the process listening on the port only when it is `run_portal.py`.
31. knapsack starts with the portal by default (`PORTAL_KNAPSACK=auto`), on 127.0.0.1:8765 or the next free port, and
    stops with it; a knapsack that runs already is used and left running. In production it starts only when
    `PORTAL_KNAPSACK` is set.
32. The pull sends the uploaded STEP file when it holds just that part and no orientation is locked (knapsack's STEP
    export stays exact), else the part's mesh as STL; a locked part is turned and kept upright (turning about the
    vertical axis is allowed, as in the netfabb file).
33. The take-over uses knapsack's latest finished result; the copies knapsack placed beyond what still waits are
    left out; "did not fit" stays waiting by default (*the next print job* is one click).
34. Worth it = part volume ≥ 5 % × half the height of the build unit (1025 cm³); a print job is still made when it is
    not worth it (e.g. for a due date) - the page says so.
35. knapsack's page is embedded in the knapsack page (CSP `frame-src` for knapsack's address on that page only) and
    can be opened in its own tab; it works where the operator's browser reaches knapsack (the same computer).
36. Orders are due 7 calendar days after they are placed (a due date on a weekend moves to the Monday); a customer's
    later desired date wins. Orders of v0.3 keep their due dates.
37. An order is flagged 2 days (48 hours) before its due date; flagged or overdue waiting orders make their material
    "print now" whatever the fill; the portal only says so - it never plans or packs by itself.
38. The QM report draws only the customer's own copies in the build unit, from knapsack's layout; print jobs packed in
    netfabb have no recorded layout and show none. The operator's files (knapsack's 3MF and report of the whole
    build) stay in the backend.

## 19. Version 0.5 — easier for customers, the operators' history (2026-10-24)

The owner's requests: (a) "take a people/customer-oriented approach and think about what you could redesign to make
the process for customers less confusing until upload. easier to upload -> more revenue" (answered with eight
suggestions, text only), (b) "also for the operators a history of orders would be beneficial", then (c) "okay
implement those especially nr 2 and for nr 1 (but only no login is needed if they pay by twint). And the filter for
operators should also go for material, name and or groups".

| # | suggestion / request | what the portal does (v0.5) | where |
|---|---|---|---|
| 2 | **One step to an account, no password** (the owner: "especially nr 2") | **Log in** asks only for the ETH address and emails a **6-digit code and a link** (valid 15 minutes, single use). The code - or the link and one button press - logs the customer in; an address without an account gets one at that moment, already confirmed (the code proves the address), named from the address (*anna.muster@ethz.ch* → *Anna Muster*, changeable in Account). **Sign up** is the same with a name (a group's invite link carries its code). The password stays possible: *Log in with a password* (folded, for staff and for customers who set one in Account - *Set a password (optional)*), the registration with a password, the reset. A confirmation link of a password registration now logs in at once. After a login a customer without orders lands on New order (the upload), others on their orders, staff on Production | `email_login.py`, `web_auth.py`, `login.html`, `login_code.html`, `login_link.html`, `register.html`, `account.html` |
| 1 | **Upload and order without an account - only with TWINT** (the owner: "only no login is needed if they pay by twint") | New order, the Design check and the home page's drop zone work **without logging in**: the visitor gets a guest key (a random cookie, 24 hours), uploads, sees the parts, the tips and the price. Payment is **TWINT only**; *ETH Kostenstelle* is shown disabled with *log in to charge one* - a login (by code) takes the guest's uploads along. At the checkout the guest enters name and ETH address, gets an **order code** by email (code only, no link: it is typed into the order page), enters it and presses *Place order*: the code proves the address, the account is found or made (no password), the uploads move to it, the order is placed with TWINT, and the guest is **logged in** on the order page to pay and to follow the order. A wrong code leaves everything as it was (5 tries); a refused order leaves the code valid. Guest uploads nobody ordered are **deleted after 24 hours** | `guests.py`, `web_customer.py` (`uploader`, `own_upload`, `guest_code`, `guest_place`), `order_new.html`, `order_new.js`, `worker.housekeep` |
| 3 | The first screen: one way in | The home page leads with a big **drop zone** (*Drop STEP, STL or 3MF files here* / **Upload a part**): the files go up from there and New order shows them with their price. "No account needed" for guests; links to the Design check, How it works, Log in. A customer without orders gets popup messages as a **banner** above the page instead of a window in front of the first upload. The menu shows New order and the Design check to everyone. `/upload` is a short link to New order (posters, emails) | `home.html`, `home.js`, `base.html`, `app.first_order_ahead` |
| 5 | Help before the upload | Under every drop zone: **How do I get a STEP or STL file out of my CAD program?** (SolidWorks, Fusion, Inventor, Onshape, NX, CATIA, FreeCAD, Rhino, Blender; recipes for SLDPRT, F3D, IPT, IGES, Parasolid, OBJ). On the home page and an empty New order: **example prices** computed from the current price settings (a small bracket, a housing; plus the order fee), **usually ready within 7 days**, **private** (only the print service sees the files; a guest's are deleted after 24 h), **Try a sample part** (the tutorial) | `macros.export_help`, `macros.before_upload`, `catalog.examples` |
| 6 | A simpler part card | The orientation tools are **folded away** (*Print orientation: picked by our rule book - change it (optional)*; *locked by you* when locked); the material says what it is (*PA12 - stiff, strong*, *TPU - flexible*), each finish too (*deep black instead of grey*, *smooth, sealed, washable*); **one tip** at a glance (the most important possible issue's fix) above the folded list; the upload shows its **progress** in per cent | `order_new.js`, `portal.uploadWithProgress`, `catalog.MATERIALS` / `FINISHES` (`plain`) |
| 7 | Fewer steps for returning customers | **Order again** on an order: its files come back to New order as new uploads (analysed again), each part with its settings - material, finish, quantity, what matters most, holes, keep together, the locked orientation, the critical dimensions; parts of a file that were not ordered stay unticked. **✉ Email this quote** next to the total: the quote as a ready email (lines, order fee, total, VAT) to forward to a supervisor | `web_customer.order_again`, `uploads.prefill`, `order_new.js` (`mailQuote`) |
| 8 | Measure it | **Admin ▸ Funnel**: per day how often New order was opened, files were uploaded (by guests), codes were emailed, orders were placed (by guests) and TWINT orders paid, with uploads per view, orders per 10 uploads and the guests' share of the orders - for 30 or 90 days | `funnel_counts`, `services.count`, `admin/funnel.html` |
| 4 | (merge Design check into New order) | **Not done:** the owner asked for the Design check as its own playground (v0.2 #1); it stays, and it works for guests too | - |
| (b), (c) | **The operators' history**, filtered by **period, material, name and / or groups** | **Backend ▸ Orders:** the open orders on top, the **history** below (picked up, cancelled, rejected), both filtered together: free text, **customer** (name or email), **material**, **group** (or *no group - TWINT customers*), a **month** or **from / to**; with the step and status filters, *mine* and *unread*. The period means *placed* for open orders and *finished* (picked up, cancelled, rejected) for the history. The history shows 50 rows (*Show all* keeps the filters). **Export CSV** of the filtered history or of all orders: order, status, placed, finished, due, customer, email, group, payment, Kostenstelle, materials, parts, items, print jobs, net and gross CHF (semicolons, UTF-8 for Excel, no formulas) | `web_admin.order_filters`, `admin/orders.html`, `/admin/orders/export.csv` |

Data model: new tables `email_codes` (address, purpose *login* / *checkout*, the code's HMAC, the link's hash, name,
next page, invite code, tries, expiry, used) and `funnel_counts` (day, step, n); `uploads.guest_key` (the hash of a
guest's key) and `uploads.prefill` (*Order again*). The guests' uploads belong to a system user
`guest@portal.invalid` (role *guest*, inactive, never logs in, not listed under Users) until they are ordered or
adopted by a login. `orders.checked_at` is now also set by a rejection (its finish date in the history).

Decisions of v0.5 the owner can overrule:

39. A code is 6 digits, valid 15 minutes, single use, 5 tries; a new code replaces the older one. The link of a login
    email opens a page with a button (mail scanners that open links use nothing up). Codes go only to the allowed ETH
    domains; staff (operators, admins) never log in with a code - they get a hint to use their password.
40. An address without an account gets one with its first code (customer, confirmed, no password, the name from the
    address); a deactivated account gets no code (and the same page).
41. Guests order with TWINT only and are logged in after the order; a Kostenstelle needs a login. Guest uploads are
    kept 24 hours; 30 guest uploads per hour and network address, 400 per hour for all guests together.
42. *Order again* copies the files (the old order keeps its own) and analyses them again; the prices are today's.
43. The funnel counts page views and events per day, without names or addresses (no tracking cookie).
44. The history's period: open orders by their placing date, finished orders by their finish date; 50 rows unless
    *Show all*; the CSV has the gross and net totals of the order as quoted.

## 20. Version 0.6 — the owner's review of v0.5 (2026-11-08)

The owner's requests: "for the customer side less text more readability (they shouldnt see somebody else's orders if
thats still the case. (2) The customer should be able to request an additional project group which the operator then
can (with one click) accept or deny with one click. (3) the customer should also see his previous orders and should be
able to 'order again'. (5) I like the process bar that shows at which stage a specific order is currently at but it
should be more readable when to pick up and the feedback should be a popup or something attached or something that
opens up after opening the order. also orders should have a small picture of the first part. The workload should be
shown as build unit height for both pa12 and tpu separately. The layout of 'workload' should be simpler and only for
the operators (internal view). the loading of parts into the website didnt work in v5. The operator should also see
what advanced settings / constraints the customer used on a specific part/order." (A phone version: not for now.)

| # | request | what the portal does (v0.6) | where |
|---|---|---|---|
| 1a | Nobody else's orders | It was still the case for **group admins**: they saw their group's orders under Orders and QM reports, could open them, and got a copy of the "ready" email of Kostenstelle orders. Now **Orders, QM reports and the order pages show only the customer's own orders**. A group admin opens another member's order only **while it waits for their approval** (Approvals); the Approvals page lists what they approved themselves; no email copies. Staff see everything as before | `web_customer.visible_order`, `orders`, `reports`, `approvals`, `services.email_text` |
| 1b | Less text, more readable | The customer pages say less: the home page (one line under the title, four short steps), New order (no intro, a one-line guest note, short payment labels, "usually ready within 7 days"), the part card (short orientation notes, "N possible issues", one tip), the Design check, login and sign-up, Account (three short cards), QM reports, the chat | the customer templates, `order_new.js` |
| 2 | An additional project group, one click for the operator | **Account ▸ Project groups** lists the customer's groups and **Request a project group** (project or group name, Kostenstelle optional, a note). The request is matched to an existing group (by Kostenstelle, else by name). Operators see open requests on **Production** (*Needs you*) and under **/admin/requests**: who, what, whether the Kostenstelle is in ETH's list, "joins <group>" or "a new group is made" - and **Accept** / **Deny**, one click each. Accept adds the customer to the group (the main group if they had none, else an additional project group; a new group is made from the request when none matches: Kostenstelle → ETH group paid by Kostenstelle, else a startup paying TWINT; no group-admin approval since the group has no admin). The customer gets an email either way. With more than one group, **New order** asks for the **project group**: it sets the payment and the Kostenstelle, and the order belongs to that group (approval by its admins, its accounting) | `models.ProjectAccess`, `models.GroupRequest`, `services.request_group` / `decide_request` / `order_group`, `web_admin.requests_page` / `request_decide`, `admin/_requests.html`, `account.html` |
| 3 | Previous orders, order again | **Your orders** shows **Current** (with when to pick up) and **Previous** (picked up, cancelled, rejected), each with a small picture; previous orders have **Order again** in the row (the parts and their settings come back on New order, v0.5) | `orders.html` |
| 5a | When to pick up, readable | The order page leads with a box: **Ready for pickup** with the place and the hours (green), or **Ready around Tue 27.10.** with the place, or **Pay CHF … with TWINT to start** (the pay button), *Waiting for your group admin's approval*, *Picked up …*. The process bar has seven plain steps (Ordered, Accepted, Planned, Printing, Finishing, Ready, Picked up) with their dates - the print day under *Planned*, the expected pickup under *Ready* | `order.html`, `macros.customer_steps`, `production.when_text` / `ready_when` |
| 5b | The feedback opens with the order | The print service's messages are in a **panel** (✉ Messages, with their number) that **opens by itself when there is a new message** for the customer; the QM report is a button in the order's head; the history is folded | `order.html`, `order_page.js` |
| 5c | A small picture of the first part | Every order has a thumbnail (the analysis' picture of its first part in its material) on the customer's list and order page and on the backend's order list and order page | `/orders/{id}/thumb` |
| 6 | The workload as build unit height, simpler, internal | **Workload** is a backend page (customers: no menu entry, the countdown is no link, the page and its API need a staff login). Per material a **build unit** (380 mm) filled to the height the waiting parts take at 5 % packing density, the worth-it line at 190 mm ("N mm to go"), "1 full + … mm" beyond one unit, the due orders, the planned and running print jobs with their height (measured, or ≈ from their parts), the lead time estimate | `production.unit_heights`, `workload.html` |
| 7 | Uploads did not work | Not reproduced here: uploads work in Chromium as a customer and as a guest, also on a database made by v0.4 and opened by v0.5. On a Mac (Safari) three things could stop them and are fixed: the file picker's filter now names the types by extension **and** media type (Safari can grey out STEP / STL / 3MF files filtered by extension alone); a file dropped **anywhere** on New order, the Design check or the home page is uploaded (a drop beside the zone made the browser open the file instead); and every failed upload or script error in a visitor's browser is **recorded in the audit log** (`browser.error`: page, message, file name and size, browser) - so the next failure shows its reason | `templates`, `order_new.js`, `home.js`, `portal.report`, `/api/client-error` |
| 8 | The customer's settings for the operator | The backend's order page has **The customer's settings**: per part material and finish, quantity, what matters most, holes / threads critical, keep copies together, the locked orientation, the critical dimensions with their values; the desired date, the comment and the project group. Plan print and knapsack show the same per part as labels (only what differs from the defaults) | `admin/order.html`, `macros.customer_settings`, `admin/plan.html`, `admin/knapsack.html` |

Data model: new tables `project_access` (user, group, by, when) and `group_requests` (user, name, Kostenstelle,
note, matched group, status, result group, decided by / at). `User.groups` = the main group (membership) and the
project groups; `User.admin_of(group)`.

Decisions of v0.6 the owner can overrule:

45. Group admins see another member's order only while it waits for their approval; no email copies to them.
46. A request matches an existing group by its Kostenstelle (separators ignored), else by its exact name; accepting
    makes a new group otherwise (no group admin, no approval step: the Kostenstelle registry check applies at
    ordering). At most 5 open requests per customer. Operators and admins decide.
47. Only the main group can make a customer a group admin; project groups are plain memberships.
48. The thumbnail is the analysis' picture of the first part (print orientation, risk faces coloured lightly).
49. The messages panel opens by itself only for messages the customer has not read; reading them in the panel marks
    them read.
50. The workload's heights use the worth-it density (5 %); print jobs without a measured height show an estimate
    from their parts' volume.
51. Browser errors: at most 5 reports per page view and 20 per hour per network address go to the audit log.
52. A late order (its expected day already past) says "Ready soon - we email you" instead of a date; while some
    parts are in no print job, the expected day is not before the due date.
53. A request for the Kostenstelle (or name) of a deactivated group is refused; Accept refuses when the matched group
    was deactivated meanwhile - reactivate it under Groups, or deny.

### 20.1 The review of v0.6

Four independent reviewers (privacy and authorization, project groups, the customer pages, the workload and the
operators' views) read the v0.6 changes; two skeptics tried to refute each finding, mostly by reproducing it. 22
findings held (some found twice), one was refuted. All are fixed, each with a test (tests/test_v06.py): a group admin
could still open a member's cancelled or rejected order; the Approvals' *Decided* links led to "not found";
accepting the Kostenstelle of a deactivated group crashed or made a second group; project members were invisible and
could not be removed (and the member actions of Admin ▸ Groups failed, an older fault); without a main group the
project groups were ignored at ordering; messages polled while the panel was closed counted as read; the panel opened
at the oldest message and did not work without `<dialog>`; "Ready around" could name a past day or ignore unplanned
parts; browser error reports could be written into an order's history; an unusual project id caused a server error;
the workload drawing clipped its labels and hard-coded "2 days"; a missing tolerance read "± 0.0 mm"; the operators'
order list lost its row lines; the home tour still mentioned the workload.

