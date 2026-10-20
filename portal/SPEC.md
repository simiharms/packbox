# knapsack order portal — specification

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
