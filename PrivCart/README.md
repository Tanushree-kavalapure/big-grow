# PrivCart

**Privacy-first grocery ecosystem** for the biggrow project.
*Your Data. Your Consent. Your Control.*

PrivCart connects customers, neighbourhood stores, delivery partners and an Admin/Security console through one Flask backend. Every party sees only the personal data it needs. Consent controls what optional processing happens, and customers can trace where their data lives and have it erased with a verified certificate. Security teams can detect, contain and analyse breaches.

| Phase | Module | Where |
|---|---|---|
| 1–4 | Core grocery app: auth, RBAC, customer / business / delivery dashboards, real-time orders | `modules/`, `dashboards/` |
| 5 | Consent Management Engine: granular purposes, server-side enforcement, hash-chained history | `modules/consent.py` |
| 6 | Data Footprint & Lineage: discovery across every storage location, interactive graph | `modules/footprint.py` |
| — | Imported dataset (CodeBharat PS6 shop: 5,736 real records) | `database/dataset_import.py` |
| 7 | Automated Erasure Engine: per-location tasks, verification, retries, processors | `modules/erasure_engine.py` |
| 8 | Erasure certificates (PDF) and retention policies with scheduled checks | `modules/certificates.py`, `modules/retention.py` |
| 9 | Breach Detection Engine: detectors, alerts, incidents, containment, simulation | `modules/breach.py` |
| 10 | Blast-Radius Visualizer and incident report drafts | `modules/blast_radius.py` |
| 11 | Unified Admin/Security Dashboard (8 sections, searchable tamper-evident audit logs) | `modules/admin_dashboard.py`, `dashboards/admin/` |
| 12 | Full-system integration tests across all four dashboards | `tests/test_full_system.py` |

## Installation

Requires **Python 3.10+** (developed on 3.14). No database server: SQLite is built into Python.

```bash
git clone <repository-url> big-grow
cd big-grow/PrivCart
python -m venv .venv
# Windows: .venv\Scripts\activate     macOS/Linux: source .venv/bin/activate
python -m pip install -r requirements.txt
```

Dependencies are Flask, Flask-SocketIO, simple-websocket, Werkzeug and pytest.

**Product pictures:** the 28 grocery products come with original flat illustrations in `static/images/products/` (SVG, one per SKU, e.g. `gb-apl.svg`). They're bundled with the app, so they need no network and have no licensing restrictions. On start-up, products without a picture get the illustration matching their SKU (`products.image_url`). Products a store adds without a matching file show an initials tile instead. The Socket.IO browser client is vendored in `static/js/vendor/`, so the UI works offline. PDFs are produced by a built-in writer (`modules/pdf.py`) with no extra packages.

## Configuration

Settings live in `config.py` (`development`, `testing`, `production`). Choose one with `PRIVCART_ENV`; environment variables override individual values:

| Variable | Default | Purpose |
|---|---|---|
| `PRIVCART_ENV` | `development` | `development`, `testing` or `production` (secure cookies, no demo seed or demo panel) |
| `PRIVCART_SECRET_KEY` | random, saved to `instance/secret_key` | Session signing and the erasure suppression-list HMAC. **Set it in production and keep it stable.** |
| `PRIVCART_DATABASE` | `instance/privcart.db` | SQLite file |
| `PRIVCART_SECURE_COOKIES` | `0` | `1` to send cookies over HTTPS only |
| `PRIVCART_DATASET_DIR` | `datasets/` | Location of the PS6 dataset |
| `PRIVCART_AUTO_IMPORT_DATASET` | `1` | Import the dataset automatically on first start |
| `PRIVCART_BACKGROUND_JOBS` | `1` | In-process worker: erasure queue, processor confirmations, breach detection, retention |
| `PRIVCART_ERASURE_WORKER_INTERVAL` | `30` | Seconds between worker runs |
| `PRIVCART_RETENTION_INTERVAL` | `3600` | Seconds between scheduled retention checks |
| `PRIVCART_PROCESSOR_ACK_DELAY` | `60` | Seconds before the simulated processors confirm deletion |
| `PORT` | `5000` | Port for `python app.py` |

Detection thresholds are in `Config.BREACH_RULES` (see the Phase 9 section), and erasure retry limits are in `ERASURE_RETRY_AFTER_SECONDS` / `ERASURE_MAX_ATTEMPTS`.

## Database initialisation

On first start the app:

1. creates the schema (`database/schema.sql`);
2. loads reference data (consent purposes, storage inventory, data lineage, retention policies);
3. seeds the demo accounts and history;
4. imports the PS6 dataset.

Existing databases from any earlier phase are **upgraded in place**: new tables and columns are added and existing records are kept.

```bash
flask --app app init-db                 # create/upgrade, seed if empty
flask --app app init-db --reset         # delete and recreate with demo data
flask --app app init-db --reset --no-seed
flask --app app import-dataset          # (re)import datasets/ (idempotent; erased people are never re-imported)
flask --app app set-password user_402   # give an imported customer a password so they can sign in
flask --app app process-erasures        # run the erasure worker once
flask --app app run-retention [--dry-run]
```

## Starting the application

```bash
cd PrivCart
python app.py                   # http://127.0.0.1:5000 (Socket.IO + background jobs)
```

`python app.py` runs the Socket.IO development server with the background worker. For production, run behind a reverse proxy over HTTPS with `PRIVCART_ENV=production` and a fixed `PRIVCART_SECRET_KEY`. Either keep `PRIVCART_BACKGROUND_JOBS=1` on a single process, or set it to `0` and schedule `process-erasures` and `run-retention` with cron.

### Access from other devices

To open PrivCart from other laptops on the same Wi-Fi, or from anywhere over a temporary HTTPS Cloudflare Tunnel, use `python serve.py --lan` / `scripts\windows\start-lan.bat` or `scripts\windows\start-tunnel.bat`. These always run with debug off, use a demo-only database and generate random passwords. See **[docs/EXTERNAL_ACCESS.md](docs/EXTERNAL_ACCESS.md)** for setup, shutdown and troubleshooting.

### Demo accounts (local development only)

| Role | Email | Password |
|---|---|---|
| Customer | `priya@privcart.local` | `Customer@123` |
| Customer | `arjun@privcart.local` | `Customer@123` |
| Business | `greenbasket@privcart.local` | `Business@123` |
| Business | `dailyfresh@privcart.local` | `Business@123` |
| Delivery | `ravi@privcart.local` | `Delivery@123` |
| Delivery | `meena@privcart.local` | `Delivery@123` |
| Admin | `admin@privcart.local` | `Admin@1234` |

Imported customers (e.g. `user_402`, Ananya Kulkarni) have no password until you set one with `set-password`.

### Try the whole ecosystem

1. **Customer:** register (or use Priya), set permissions in the Privacy Centre, shop, check out.
2. **Business** (Green Basket): accept, prepare and mark ready. Optionally send a promotion; only opted-in customers receive it.
3. **Delivery** (Ravi): accept, pick up, deliver. The customer sees each step live, with an ETA if location sharing is on.
4. **Customer:** withdraw a permission and watch the matching feature stop. Then **Delete My Data**, keep the tracking link, and download the certificate when erasure is verified.
5. **Admin:** the dashboard at `/admin/` shows all of this. Run a breach simulation in Breach Monitoring, open its incident to see the blast radius, and search the Audit Logs.

## Admin/Security Dashboard (Phase 11)

`/admin/` is one dashboard with eight sections. Each shows live figures from the database and links to its full page:

| Section | Page | What it shows and does |
|---|---|---|
| 1. System overview | `/admin/` | Active users (15 min / 24 h), customers, businesses, partners, orders by state, requests, imported records |
| 2. Consent monitoring | `/admin/consent` | Grants, withdrawals and never-set per purpose; customer lookup; hash-chained history |
| 3. Data footprint | `/admin/footprint` | Storage locations, distribution, categories, access relationships; lineage graph per customer |
| 4. Erasure management | `/admin/erasure` | Requests, task progress, failed operations with retry, process now, certificates |
| 5. Retention management | `/admin/retention` | Policies (edit period, on/off), records eligible now, next expiry, dry runs, scheduled runs |
| 6. Breach monitoring | `/admin/security` | Alerts by severity and outcome, incidents, active blocks, rules, simulations |
| 7. Blast-radius analysis | `/admin/blast-radius` | Incidents with affected customers, exposed fields, services; each opens its graph and reports |
| 8. Audit logs | `/admin/audit` | Search across general, security, consent and erasure trails by text, role, outcome, dates and simulation; chain verification; CSV export |

Customers appear in admin views only by internal reference (`CUS-…`); staff are shown by email. APIs: `GET /api/admin/dashboard`, `/api/admin/blast-radius`, `/api/admin/audit?q=&source=&role=&outcome=&from=&to=&simulated=`.

## Consent management (Phase 5)

Customers manage each optional purpose separately in **Privacy Centre → Optional permissions**.
Optional purposes are off until switched on.

| Data category | Purpose | Basis | Customer can switch off? |
|---|---|---|---|
| Name, Email, Phone, Address | Identification, account and order communication, delivery | Contract | No (needed for the service) |
| Purchase history | Order history and tax records | Contract | No |
| Device & sign-in data | Account security | Legitimate interest | No |
| Location | Live delivery tracking via MapRoute (simulated) | Consent | Yes |
| Purchase history | Personalised recommendations | Consent | Yes |
| Shopping preferences | Saved favourite categories | Consent | Yes |
| Browsing activity | Customer-linked analytics | Consent | Yes |
| Marketing preferences | Offers from stores (in-app and MailBridge email) | Consent | Yes |

**Enforcement is server-side.** Every optional feature calls `consent.is_permitted()` /
`ensure_permitted()` before it runs:

- **Promotions.** `POST /api/business/promotions` checks each recipient at send time. Customers without consent get nothing, and nothing is passed to MailBridge. Stores see only totals.
- **Recommendations.** `GET /api/recommendations` returns `403 consent_required` without consent. Withdrawing deletes the cached suggestions.
- **Shopping preferences.** Saving needs consent. After withdrawal, saved data is kept but not used.
- **Location.** The MapRoute share and the live ETA need consent. Withdrawing revokes active shares straight away, and the rider's view updates live. The delivery itself continues, because riders see the address under the contract basis.
- **Analytics.** Browsing events are only written with consent.

A purpose whose policy version has changed counts as not granted until the customer consents again.
Consent never widens role-based access: stores and riders still see only what `modules/privacy.py` allows.

**Tamper-evident history.** `consent_records` and `consent_audit_logs` are append-only. SQLite
triggers reject any `UPDATE` or `DELETE`, and the API has no edit route (it answers `405`). Each
audit entry stores the previous and new status, purpose, policy version, actor and timestamp. It also
stores `hash = SHA-256(prev_hash | entry)`. `GET /api/admin/consent/verify` recomputes the chain and
reports the first entry that was changed or removed.

## Data footprint & lineage (Phase 6)

`modules/footprint.py` queries every location in `data_inventory` for rows that hold a given
customer's data:

- users, profiles and addresses (including soft-deleted ones)
- preferences and consent records
- orders, order items and deliveries
- the audit log (IP address and browser)
- the recommendation cache, analytics events and notifications
- shares with the simulated third parties

It keeps the declared flows from `data_lineage` only where real records support them, and overlays
actual accesses from `data_access_records`. Store and rider views, admin lookups and third-party
shares are all recorded there, and denied attempts are kept.

Statuses come only from records:

| Status | When it appears |
|---|---|
| Stored | Rows exist and nothing is actively using them |
| Active Processing | An active order or delivery, a live cache entry or an active share |
| Restricted | Rows exist but the purpose's consent is withdrawn, so processing has stopped |
| Unauthorised Access | A denied access attempt is on record |

Pending Erasure and Erased are defined but not shown until the erasure engine creates records for
them. Withdrawing consent never marks data as erased.

The interactive SVG graph (`static/js/lineage.js`) appears in the customer's Privacy Centre and in
**Admin → Data Footprint**. Nodes and edges are clickable, connections highlight on hover, details
expand, and there are filters by data category and storage layer. Admins search by internal customer
ID (`CUS-…`) and see counts, categories, purposes and statuses, never personal values. Each lookup is
itself recorded. **Admin → Consent Monitoring** shows active and withdrawn permissions, changes,
per-purpose breakdowns, customer history and the chain status.

### New APIs

| Method & path | Who | Purpose |
|---|---|---|
| `GET /api/consent` | Customer | Current preferences, with purpose, status, version and timestamp |
| `POST /api/consent/<purpose>/grant` · `/withdraw` | Customer | Change one optional purpose |
| `GET /api/consent/history` | Customer | Own hash-chained history |
| `GET /api/consent/permissions` · `/check/<purpose>` | Customer | Processing permission checks |
| `GET /api/privacy/footprint?category=&layer=` · `/api/privacy/lineage` | Customer | Own footprint and lineage |
| `GET/PUT /api/preferences`, `GET /api/recommendations`, `GET /api/orders/<n>/tracking` | Customer | Consent-gated features |
| `GET /api/notifications`, `POST /api/notifications/read` | Customer | Inbox |
| `GET/POST /api/business/promotions` | Business | Consent-gated promotions |
| `GET /api/admin/consent/summary` · `/history?customer=` · `/customer/<ref>` · `/check` · `/verify` | Admin | Consent monitoring |
| `GET /api/admin/footprint?customer=&category=&layer=` · `/api/admin/lineage` · `/api/admin/storage-locations?layer=&kind=` | Admin | Footprint, lineage and storage filters |

New tables: `consent_purposes`, `consent_audit_logs`, `data_inventory`, `data_lineage`,
`data_access_records`, plus the stores that make optional processing real: `shopping_preferences`,
`cache_entries`, `analytics_events`, `notifications` and `third_party_shares`. Existing databases are
upgraded in place on start-up, and pre-existing consent records are chained into the audit log.

## Imported dataset (CodeBharat PS6 shop)

`datasets/` holds a separate shop application's data: 500 customers and every place their data
spread to. `database/dataset_import.py` imports **every record with every field**. Each record is
linked to the PrivCart customer it belongs to, and a SHA-256 checksum of each source file is kept in
`dataset_sources`. Nothing is invented. PrivCart doesn't generate a business, password or consent
decision the source never had. The source files are only read, never modified.

| Source | Records | Stored in PrivCart | Notes |
|---|---|---|---|
| `shop.db` users | 500 | `users` + `customer_profiles` (date of birth) + `addresses`; `external_identities` keeps `user_NNN` and the original `created_at` | Native customers; searchable by `user_402` |
| `shop.db` orders | 1,037 | `legacy_orders` (`shop_db.orders`) | Original phone format kept, plus a normalised copy |
| `shop.db` tickets | 191 | `support_tickets` | Personal data found inside the free text is tagged (phone, email, address, health) |
| `shop.db` marketing_list | 361 | `legacy_marketing_list` | Linked by email. **Not treated as consent**: no proof of opt-in |
| `logs/app.log` | 1,289 lines | `legacy_log_entries` (parsed fields + raw line) | 61 `login_failed` lines also go to `audit_logs` (IP only) |
| `logs/access.log` | 300 lines | `legacy_log_entries` | Each staff read also goes to `data_access_records` (5 categories each) |
| `data/analytics/*.json` | 440 events | `legacy_analytics_events` | `phone_hash_hint` is an unhashed phone; flagged as phone data |
| `data/exports/*.json` | 1,037 | `legacy_orders` (`orders_export_2026-11`) | A second copy of every order |
| `data/cache/*.json` | 81 | `legacy_session_cache` | |
| `data/backups/*.json` | 500 | `legacy_user_records` | A second copy of every customer |

The same person appears in four phone formats (`9999912402`, `+91 99999 12402`, `099999-12402`,
`+91-9999912402`). Records are linked by source user id, then email, then normalised phone, and each
link is checked against the customer's own number. All 5,736 records link with no mismatches.

**What the data now does in PrivCart:**
- **Footprint:** each source is its own storage location (orders, support, marketing, logs, analytics, cache, exports, backups, staff console). A customer's footprint shows all of them with real counts.
- **Marketing list:** copies held without consent show as **Restricted**.
- **Staff reads:** the PS6 staff reads in `access.log` appear as access relationships.
- **Children's data:** 45 imported customers are under 18. Optional purposes (tracking, profiling, analytics, marketing) are blocked for them and can't be granted, in line with DPDP Act s.9. Verifiable parental consent is not implemented.
- **Customer view:** imported customers see their PS6 orders and support requests in their own dashboard.

```bash
flask --app app import-dataset                      # idempotent; also runs automatically on first start
flask --app app set-password user_402               # imported accounts have no password until you set one
```

Set `PRIVCART_AUTO_IMPORT_DATASET=0` to skip the automatic import.

## Delete My Data & Automated Erasure Engine (Phases 7–8)

### Requesting erasure
In Privacy Centre, **Delete My Data**:

1. Shows a plan built from the customer's real footprint, with each location marked deleted, anonymised, kept (legal basis and retention date) or "processor asked to delete".
2. Asks for an acknowledgement, the typed phrase `DELETE MY DATA` and the password again. Five failures in 15 minutes are throttled.
3. Creates a request `ER-YYMMDD-XXXXXX`. A partial unique index allows only one active request per customer.
4. Shows a **one-time tracking link** whose token is stored only as SHA-256. After erasure closes the account, that link still shows progress and serves the certificate.

### Engine (`modules/erasure_engine.py`)
A background worker, also available as `flask --app app process-erasures` and from the admin console:

1. Waits while the customer has orders in progress, because riders still need the address.
2. Re-discovers the customer's data with the lineage module and creates one `erasure_tasks` row per storage location.
3. Runs each location inside a **savepoint**, so a failure rolls back that location only. The account itself (`users`, `customer_profiles`) is anonymised last, and only after everything else succeeds, so retries stay possible.
4. **Verifies** each location: rows remaining, placeholder checks, dangling foreign keys and a leak scan for the person's own identifiers. Only counts are stored.
5. Asks the simulated processors (MapRoute, MailBridge) to delete. The request stays **awaiting third party** until they confirm; a processor failure fails the request.
6. Retries failed requests automatically (`ERASURE_RETRY_AFTER_SECONDS`, `ERASURE_MAX_ATTEMPTS`) or on admin demand. Completed tasks are not re-run.
7. On verified completion it does three things:
   - issues the certificate and sends a completion notice;
   - writes a **suppression list** of HMAC-SHA256 hashes of the person's source ID, emails and phones, so re-importing the dataset can't bring them back;
   - closes the account, which ends existing sessions.

| Action | Locations |
|---|---|
| Delete | saved addresses (orders are detached first), preferences, recommendation cache, analytics, notifications, imported export/backup/tickets/marketing list/analytics/session cache |
| Anonymise | account, profile, orders (kept 7 years for tax), imported orders, app.log lines, audit-log IP/browser |
| Retain | order items, deliveries, consent records (optional consents are withdrawn through the hash chain) |
| Notify | MapRoute, MailBridge |

### Certificates (`modules/certificates.py`)
A PDF certificate (no extra dependencies) is issued **only after every location is verified**. It contains:
- the request ID, certificate ID and completion date
- the pseudonymous customer and subject references
- the data categories affected
- each location with its counts and verification result
- processor confirmations
- exceptions, with legal basis and retention date
- a content SHA-256

It never contains personal values. Admins can check a certificate with `GET /api/admin/certificates/<id>/verify`.

### Retention (`modules/retention.py`)
There are 11 policies (cache expiry, analytics 13 months, inbox 12 months, audit IP 12 months, order delivery details after 7 years, closed processor shares, and imported log/analytics/cache/backup/export copies). Admins can change periods and switch policies on or off; order data can't go below 7 years.

- Each policy shows how many records are in scope and eligible now, plus the next expiry date.
- The scheduler checks hourly (`RETENTION_CHECK_INTERVAL_SECONDS`), or run `flask --app app run-retention [--dry-run]`.
- Every run is recorded in `retention_runs` and the audit log.

**Admin → Erasure & Retention** shows requests, failed operations with retry, and process-now. It also lists certificates, retention policies (edit, dry run, apply) and run history.

## Breach detection & blast radius (Phases 9–10)

### Detection (`modules/breach.py`)
Every API and dashboard request is logged to `security_request_log` (method, path without query string, status, actor, IP, records returned). `data_access_records` now also stores the **exact fields** returned or attempted. List endpoints that return customer data (`/api/business/orders`, `/api/admin/users`) record one access per customer actually returned.

| Rule | Trigger (configurable in `BREACH_RULES`) | Outcome |
|---|---|---|
| Bulk access | ≥ 20 customers' personal data read in 10 min (critical at 2×) | exposed |
| Bulk export | one response returns ≥ 50 customers | exposed |
| Excessive requests | ≥ 120 requests/min, checked inline: 429 and an automatic 30-min rate limit | blocked |
| Restricted access | refused reads of another customer's data (high at 3) | blocked |
| Out of role | ≥ 3 refused requests into another role's area | blocked |
| Repeated suspicious | ≥ 10 failed requests (401/404), including failed sign-ins | blocked |

**Alerts.** Alerts group repeats by rule and source and link their exact evidence (`alert_evidence`), so exposed data is always kept separate from blocked attempts. High and critical alerts open an incident.

**Containment.**
- Actions: block account, block IP, revoke sessions, mark contained or resolved, lift block.
- Blocks are enforced on every request, and revoked sessions end immediately.
- Critical bulk access/export and excessive requests are auto-contained. **Admins are never auto-blocked**; they get the alert.

**Audit.** Every alert, incident change, containment step and report download goes to `security_audit_log` (SHA-256 chain, append-only triggers) and is mirrored to `audit_logs`.

**Simulation mode** has 5 scenarios: bulk export, credential stuffing, cross-store probe, API flood and privilege escalation.
- It injects telemetry tagged `is_simulated` from a documentation-range IP (203.0.113.0/24) against real customer records.
- It runs the same detectors in an isolated scope.
- It never blocks real accounts, and never counts as real access in the footprint, monitoring or real alert counts.

### Blast radius (`modules/blast_radius.py`)
Computed only from an incident's evidence:
- affected customers (exposed) vs customers targeted but protected
- exposed vs blocked categories and fields
- storage locations, dashboards and APIs involved
- **connected (not accessed)** downstream copies from the data lineage
- **unaffected** systems
- the timeline and containment status

The interactive graph reuses the lineage component (Source → Entry points → Storage locations → Connected / unaffected). Customers appear only by internal reference.

Customer notification drafts (only for customers whose data was actually exposed) and a regulator incident-report draft (DPDP Act s.8(6) / CERT-In style) download as **PDF, Markdown or JSON**. Simulated incidents are stamped "SIMULATION – DO NOT SEND".

Admin → **Breach Detection** shows alerts (real / simulated / all), incidents, blocks, rules, simulations and the audit chain. Each incident page shows its blast radius, containment actions and reports. Admin role only.

## Order lifecycle

```
placed ─► accepted ─► preparing ─► ready_for_pickup ─► picked_up ─► out_for_delivery ─► delivered
  │  └─► rejected (business, stock released)
  └────► cancelled (customer, while still "placed")
```

`modules/orders.py` is the only place order status changes. Each change is
checked against the allowed transitions and the actor's role, then written
with a row in `order_status_history` and an audit event. Only after that is
it broadcast over Socket.IO. When an order becomes `ready_for_pickup`, a
`deliveries` row is created and offered to the available partner with the
fewest active jobs. If nobody is online it goes to the open pool.

## Who sees what

| Viewer | Customer data they get |
|---|---|
| Customer | Everything they own |
| Business | Customer reference (`CUS-…`), first name and last initial, delivery area (city and postcode), order note. **No phone, email or street address.** |
| Delivery partner | Full name, phone, address and instructions, **only while the delivery is assigned to them and active**. Masked in their history after delivery. The open pool shows only the delivery area. |
| Admin | Account details and order references for operations |

These rules live in `modules/privacy.py`. Every query that a business or
delivery user can trigger is scoped to their own business or partner ID.
Another party's records return `404`, so their existence isn't revealed.

## Project structure

```
PrivCart/
├── app.py                 app factory, error handlers, template helpers, dev server
├── config.py              environment configs (development / testing / production)
├── requirements.txt
├── database/
│   ├── schema.sql         all tables, indexes and constraints
│   ├── db.py              connection handling, query helpers, `init-db` CLI
│   └── seed.py            demo data
├── modules/
│   ├── authentication.py  register / login / logout / sessions / password change
│   ├── authorization.py   roles, permission table, decorators, ownership scopes
│   ├── security.py        CSRF and security headers
│   ├── api.py             JSON response envelope, errors, field validation
│   ├── audit.py           structured audit logging
│   ├── privacy.py         role-scoped views of customer data
│   ├── identifiers.py     UUIDs, customer / order / business codes
│   ├── catalog.py         products, inventory, categories
│   ├── cart.py            cart and totals
│   ├── orders.py          checkout and the order state machine
│   ├── deliveries.py      assignment and partner workflow
│   └── realtime.py        Socket.IO rooms and events
├── dashboards/
│   ├── customer/routes.py   pages + /api/catalog, /api/cart, /api/orders, /api/profile, /api/addresses
│   ├── business/routes.py   pages + /api/business/*
│   ├── delivery/routes.py   pages + /api/delivery/*
│   └── admin/routes.py      pages + /api/admin/*
├── templates/             Jinja templates (one folder per dashboard)
├── static/css/app.css     shared design system
├── static/js/app.js       declarative API bindings, live regions, Socket.IO client
└── tests/                 pytest suite
```

### Architecture notes for future branches

- **Authentication and authorization are separate**: `authentication.py` decides who you are; `authorization.py` decides what you can do (`PERMISSIONS`, `permission_required`, `protect_blueprint`, `current_business`, `current_partner`).
- **Stable identifiers**: users have a `public_id` UUID, customers a `customer_code`, orders an `order_number`, checkouts a `checkout_ref`. Use these, not row IDs, in events, logs and certificates.
- **Consent is separate from profiles**: `consent_records` is append-only (one row per decision, with policy version and lawful basis). Registration records acceptance of the terms of service, and the Consent Management Engine builds on this table.
- **Audit trail**: `modules/audit.log_event(action, entity_type, entity_id, details)` records actor, role, outcome, IP and user agent. Details hold identifiers and facts, never raw personal data. Failed logins store a masked email.
- **Personal-data map**: `privacy.PERSONAL_DATA_FIELDS` lists every column that holds personal data, as a starting point for the footprint, erasure and blast-radius modules.
- **Orders snapshot the delivery address** at checkout, and addresses are soft-deleted, so history stays consistent. The erasure engine will need to handle both copies.
- **APIs** return `{"ok": true, "data": …}` or `{"ok": false, "error": {"code", "message", "fields"}}`. State-changing requests need the `X-CSRF-Token` header.

## Tests

```bash
cd PrivCart
python -m pytest          # 142 tests
```

| Area | Files |
|---|---|
| Core app, roles, dashboards, real-time lifecycle | `test_auth`, `test_customer`, `test_business`, `test_delivery`, `test_integration` |
| Consent, footprint, dataset import | `test_consent`, `test_footprint`, `test_dataset_import` |
| Erasure requests, engine, certificates, retention | `test_erasure`, `test_erasure_engine`, `test_retention` |
| Breach detection, containment, simulation, blast radius, reports | `test_breach` |
| Whole system | `test_full_system` |

`test_full_system` covers:
- one continuous journey: HTML registration → order → store → rider → live tracking → consent withdrawal → promotion suppression → breach detection, containment and blast radius → erasure with processor confirmation and certificate → scheduled retention → audit search
- an RBAC matrix that calls **every API route** as every other role and as an anonymous user
- a navigation crawl of every dashboard
- dashboard figures checked against direct database counts
- checks that admin views never show customer contact details

Dataset tests are skipped if `datasets/` is absent.

## Known limitations and unresolved issues

- **Simulated external services.** MapRoute (maps), MailBridge (email) and the processor deletion confirmations are simulated. The completion email is recorded as an event, not sent.
- **Reports are drafts.** Customer breach notices and regulator reports are generated for review, never sent automatically.
- **Retention acts automatically.** With background jobs on, eligible data is deleted or anonymised about an hour after start-up. On the imported dataset this already includes the 2026-10-31 users backup and app.log lines older than 90 days. Review or switch off policies in Retention Management first, or set `PRIVCART_BACKGROUND_JOBS=0`.
- **Single-process background worker.** Jobs run in a thread inside the web process. With several processes, disable it and use cron.
- **SQLite.** This suits a single node; concurrent writers are serialised. Moving to PostgreSQL would need the SQLite-specific SQL reviewed (JSON functions, triggers, partial indexes).
- **Request log growth.** `security_request_log` has no retention policy yet.
- **Rate limiting uses the database.** Fine at this scale; heavy traffic needs an in-memory store.
- **Client IP.** Breach detection trusts `X-Forwarded-For`. Behind a proxy, configure it to set the header itself so clients cannot spoof it.
- **Admin bulk views.** Listing all users through `/api/admin/users` raises a bulk-export alert (never an automatic block for admins). Mark it a false positive if legitimate.
- **Children's data.** Optional processing is blocked for under-18s (from date of birth). Verifiable parental consent is not implemented.
- **Erased accounts leave an anonymous stub.** Internal customer ID, account ID, anonymised orders and consent history remain for tax and accountability.
- **Imported orders** have no store, so they appear only in the customer's history, not in any store dashboard.
- **Sessions are signed cookies**, so they can't be listed. Revocation works by comparing the sign-in time to a revocation timestamp.
- **Accessibility and browser support** were checked manually in Chrome; there is no formal WCAG audit yet.
