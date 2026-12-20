# PrivCart

**Privacy-first grocery ecosystem** for the biggrow project.
*Your Data. Your Consent. Your Control.*

PrivCart connects customers, neighbourhood stores and delivery partners through
one Flask backend. Each party sees only the personal data it needs to do its
job. This is the core application (Phases 1–4); later branches add the privacy
and security engines on top of it.

## What's included

| Area | Features |
|---|---|
| **Foundation** | Flask app factory, SQLite schema (15 core tables plus order history), session auth with Werkzeug password hashing, four roles with separate permissions, CSRF protection, security headers, structured audit log |
| **Customer** | Registration, login, store with categories and search, product details, cart with live totals, checkout with saved addresses, order IDs (`PC-YYMMDD-XXXXXX`), current and past orders, live tracking timeline, profile, addresses, password change, Privacy Centre foundation |
| **Business** | Overview KPIs, incoming orders (accept, reject, prepare, mark ready), order details with minimal customer data, inventory (add/edit products, stock, prices, availability), categories, analytics (daily orders, revenue, popular products, inventory status) |
| **Delivery** | Online/offline toggle, automatic assignment, accept/decline, open pool with claim, pickup → out for delivery → delivered, delivery history with timestamps |
| **Admin** | Platform KPIs, user management (activate/deactivate), businesses, delivery partners, products and orders, system activity, and placeholder navigation for future modules |
| **Real time** | Flask-SocketIO pushes order and delivery events to the right rooms; pages refresh the affected sections in place, and fall back to polling if the socket drops |

## Quick start

```bash
cd PrivCart
python -m pip install -r requirements.txt
python app.py                      # http://127.0.0.1:5000
```

The database (`instance/privcart.db`) is created and seeded on first run.
To reset it:

```bash
flask --app app init-db --reset          # recreate with demo data
flask --app app init-db --reset --no-seed
```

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

Set `PRIVCART_ENV=production` to turn off demo seeding and the demo-account
panel, and to require secure cookies.

### Try the full workflow

Open three browser profiles (or one normal and two private windows):

1. **Customer** (Priya): add items, check out, open the order page.
2. **Business** (Green Basket): the order appears instantly. Accept it, start preparing, then mark it ready.
3. **Delivery** (Ravi): the assignment appears. Accept, confirm pickup, start delivery, mark delivered.

The customer's tracking timeline updates at every step without a reload.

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
python -m pytest
```

The suite (128 tests) covers breach detection, containment, simulation, blast radius, reports, the erasure engine, partial failures and retries, processors, certificates, retention, the dataset import (every record and field compared with the source files), plus consent granting, withdrawal and enforcement, tamper detection, footprint discovery, lineage and filters, plus registration and login for every role, invalid
credentials, CSRF, role restrictions and ownership checks, catalogue, cart,
checkout and stock, business order handling and inventory, delivery
assignment, decline, claim and status flow, data minimisation for businesses
and partners, admin pages, and a full end-to-end lifecycle that checks each
Socket.IO event reaches the right customer, business and partner, and no one
else.

## Not yet implemented (later branches)

The Unified Admin/Security Dashboard. The navigation entries and placeholder pages for
these already exist.
