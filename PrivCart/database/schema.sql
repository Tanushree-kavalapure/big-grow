-- PrivCart core schema (Phases 1–4)
--
-- Conventions
--   * Every table has an INTEGER primary key `id` used for joins.
--   * People-facing records also carry a stable, non-guessable `public_id`
--     (UUID) or a human-readable code (customer_code, order_number). These are
--     the identifiers other modules (consent, lineage, erasure, breach
--     analysis) should reference, so they never depend on row ids.
--   * Timestamps are UTC, stored as 'YYYY-MM-DD HH:MM:SS'.
--   * Money is stored as integer minor units (paise).
--   * Personal data lives in a small number of clearly named tables
--     (users, customer_profiles, addresses, and the delivery snapshot columns
--     on orders) so future privacy modules can find it.

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- Identity
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id       TEXT    NOT NULL UNIQUE,
    email           TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    password_hash   TEXT    NOT NULL,
    role            TEXT    NOT NULL CHECK (role IN ('customer', 'business', 'delivery', 'admin')),
    full_name       TEXT    NOT NULL,
    phone           TEXT,
    is_active       INTEGER NOT NULL DEFAULT 1,
    last_login_at   TEXT,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_users_role ON users(role);

CREATE TABLE IF NOT EXISTS customer_profiles (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    customer_code       TEXT    NOT NULL UNIQUE,      -- stable internal customer ID, e.g. CUS-7K2M9Q
    preferred_name      TEXT,
    preferred_contact   TEXT    NOT NULL DEFAULT 'email' CHECK (preferred_contact IN ('email', 'phone')),
    date_of_birth       TEXT,                         -- ISO date; drives children's-data rules
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS business_profiles (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    business_code   TEXT    NOT NULL UNIQUE,
    business_name   TEXT    NOT NULL,
    description     TEXT,
    phone           TEXT,
    address_line    TEXT,
    city            TEXT,
    postal_code     TEXT,
    is_open         INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS delivery_partners (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    partner_code    TEXT    NOT NULL UNIQUE,
    vehicle_type    TEXT    NOT NULL DEFAULT 'bike' CHECK (vehicle_type IN ('bike', 'scooter', 'car', 'van', 'bicycle')),
    vehicle_number  TEXT,
    is_available    INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS addresses (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    label           TEXT    NOT NULL DEFAULT 'Home',
    recipient_name  TEXT    NOT NULL,
    phone           TEXT    NOT NULL,
    line1           TEXT    NOT NULL,
    line2           TEXT,
    city            TEXT    NOT NULL,
    state           TEXT,
    postal_code     TEXT    NOT NULL,
    instructions    TEXT,
    is_default      INTEGER NOT NULL DEFAULT 0,
    is_deleted      INTEGER NOT NULL DEFAULT 0,   -- soft delete: orders keep their reference
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_addresses_user ON addresses(user_id);

-- ---------------------------------------------------------------------------
-- Catalogue
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS categories (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    name                    TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    slug                    TEXT    NOT NULL UNIQUE,
    description             TEXT,
    created_by_business_id  INTEGER REFERENCES business_profiles(id) ON DELETE SET NULL,  -- NULL = platform category
    is_active               INTEGER NOT NULL DEFAULT 1,
    created_at              TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS products (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id     INTEGER NOT NULL REFERENCES business_profiles(id) ON DELETE CASCADE,
    category_id     INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    sku             TEXT    NOT NULL,
    name            TEXT    NOT NULL,
    description     TEXT,
    unit            TEXT    NOT NULL DEFAULT '1 pc',
    price_cents     INTEGER NOT NULL CHECK (price_cents >= 0),
    is_available    INTEGER NOT NULL DEFAULT 1,
    image_url       TEXT,                             -- product picture (bundled illustration or NULL)
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (business_id, sku)
);
CREATE INDEX IF NOT EXISTS idx_products_business ON products(business_id);
CREATE INDEX IF NOT EXISTS idx_products_category ON products(category_id);

CREATE TABLE IF NOT EXISTS inventory (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id          INTEGER NOT NULL UNIQUE REFERENCES products(id) ON DELETE CASCADE,
    quantity            INTEGER NOT NULL DEFAULT 0 CHECK (quantity >= 0),
    low_stock_threshold INTEGER NOT NULL DEFAULT 5,
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- ---------------------------------------------------------------------------
-- Shopping
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS carts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status      TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'converted', 'abandoned')),
    created_at  TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_carts_one_active ON carts(customer_id) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS cart_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    cart_id     INTEGER NOT NULL REFERENCES carts(id) ON DELETE CASCADE,
    product_id  INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    quantity    INTEGER NOT NULL CHECK (quantity > 0),
    added_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (cart_id, product_id)
);

-- ---------------------------------------------------------------------------
-- Orders and fulfilment
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS orders (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    order_number        TEXT    NOT NULL UNIQUE,      -- public order ID, e.g. PC-261220-7K2M9Q
    checkout_ref        TEXT    NOT NULL,             -- groups orders split from one checkout
    customer_id         INTEGER NOT NULL REFERENCES users(id),
    business_id         INTEGER NOT NULL REFERENCES business_profiles(id),
    address_id          INTEGER REFERENCES addresses(id),
    status              TEXT    NOT NULL DEFAULT 'placed' CHECK (status IN (
                            'placed', 'accepted', 'rejected', 'preparing', 'ready_for_pickup',
                            'picked_up', 'out_for_delivery', 'delivered', 'cancelled')),
    -- Delivery snapshot taken at checkout (personal data: see modules/privacy.py)
    delivery_name       TEXT    NOT NULL,
    delivery_phone      TEXT    NOT NULL,
    delivery_line1      TEXT    NOT NULL,
    delivery_line2      TEXT,
    delivery_city       TEXT    NOT NULL,
    delivery_state      TEXT,
    delivery_postal     TEXT    NOT NULL,
    delivery_instructions TEXT,
    customer_notes      TEXT,
    subtotal_cents      INTEGER NOT NULL,
    delivery_fee_cents  INTEGER NOT NULL DEFAULT 0,
    total_cents         INTEGER NOT NULL,
    status_reason       TEXT,
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id);
CREATE INDEX IF NOT EXISTS idx_orders_business_status ON orders(business_id, status);

CREATE TABLE IF NOT EXISTS order_items (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id            INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_id          INTEGER REFERENCES products(id) ON DELETE SET NULL,
    product_name        TEXT    NOT NULL,
    unit                TEXT,
    unit_price_cents    INTEGER NOT NULL,
    quantity            INTEGER NOT NULL CHECK (quantity > 0),
    line_total_cents    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_id);

-- Every order status change, persisted with who made it.
CREATE TABLE IF NOT EXISTS order_status_history (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id        INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    from_status     TEXT,
    to_status       TEXT    NOT NULL,
    actor_user_id   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    actor_role      TEXT,
    note            TEXT,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_order_history_order ON order_status_history(order_id);

CREATE TABLE IF NOT EXISTS deliveries (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id            INTEGER NOT NULL UNIQUE REFERENCES orders(id) ON DELETE CASCADE,
    partner_id          INTEGER REFERENCES delivery_partners(id) ON DELETE SET NULL,
    status              TEXT    NOT NULL DEFAULT 'unassigned' CHECK (status IN (
                            'unassigned', 'assigned', 'accepted', 'picked_up', 'out_for_delivery', 'delivered')),
    assigned_at         TEXT,
    accepted_at         TEXT,
    picked_up_at        TEXT,
    out_for_delivery_at TEXT,
    delivered_at        TEXT,
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_deliveries_partner ON deliveries(partner_id, status);

-- ---------------------------------------------------------------------------
-- Privacy & security foundations (full engines arrive in later branches)
-- ---------------------------------------------------------------------------

-- Consent is deliberately kept apart from profile data. One row per decision;
-- a withdrawal is a new row, so the history is append-only.
CREATE TABLE IF NOT EXISTS consent_records (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id       TEXT    NOT NULL UNIQUE,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    purpose         TEXT    NOT NULL,            -- e.g. 'terms_of_service', 'marketing_email'
    status          TEXT    NOT NULL CHECK (status IN ('granted', 'withdrawn', 'denied')),
    lawful_basis    TEXT    NOT NULL DEFAULT 'consent'
                        CHECK (lawful_basis IN ('consent', 'contract', 'legal_obligation', 'legitimate_interest')),
    policy_version  TEXT    NOT NULL,
    source          TEXT    NOT NULL DEFAULT 'web',
    metadata        TEXT,                         -- JSON
    recorded_at     TEXT    NOT NULL DEFAULT (datetime('now')),
    expires_at      TEXT
);
CREATE INDEX IF NOT EXISTS idx_consent_user_purpose ON consent_records(user_id, purpose);

-- Structured, append-only audit trail. `details` is JSON and must not contain
-- raw personal data (see modules/audit.py).
CREATE TABLE IF NOT EXISTS audit_logs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id        TEXT    NOT NULL UNIQUE,
    actor_user_id   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    actor_role      TEXT,
    action          TEXT    NOT NULL,            -- dotted name, e.g. 'order.status_changed'
    entity_type     TEXT,
    entity_id       TEXT,
    outcome         TEXT    NOT NULL DEFAULT 'success' CHECK (outcome IN ('success', 'failure', 'denied')),
    details         TEXT,                         -- JSON
    ip_address      TEXT,
    user_agent      TEXT,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_logs(action);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_logs(entity_type, entity_id);

-- ===========================================================================
-- Phase 5: Consent Management Engine
-- ===========================================================================

-- What each piece of personal data is used for, and on what lawful basis.
-- Optional purposes (lawful_basis = 'consent') need an explicit opt-in;
-- required ones rest on the contract or a legitimate interest.
CREATE TABLE IF NOT EXISTS consent_purposes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    code            TEXT    NOT NULL UNIQUE,
    data_category   TEXT    NOT NULL,
    title           TEXT    NOT NULL,
    purpose         TEXT    NOT NULL,
    why_collected   TEXT    NOT NULL,
    withdraw_effect TEXT,
    lawful_basis    TEXT    NOT NULL CHECK (lawful_basis IN ('consent', 'contract', 'legal_obligation', 'legitimate_interest')),
    is_optional     INTEGER NOT NULL DEFAULT 0,
    is_visible      INTEGER NOT NULL DEFAULT 1,
    version         TEXT    NOT NULL DEFAULT '1.0',
    services        TEXT    NOT NULL DEFAULT '[]',   -- JSON list of data_inventory codes that use it
    retention       TEXT,
    sort_order      INTEGER NOT NULL DEFAULT 0,
    is_active       INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Tamper-evident consent history. Each row's hash covers its own fields and
-- the previous row's hash (SHA-256), so any edit or deletion breaks the chain.
CREATE TABLE IF NOT EXISTS consent_audit_logs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id            TEXT    NOT NULL UNIQUE,
    consent_record_id   INTEGER REFERENCES consent_records(id),
    user_id             INTEGER NOT NULL REFERENCES users(id),
    subject_ref         TEXT    NOT NULL,            -- users.public_id, stable across modules
    purpose_code        TEXT    NOT NULL,
    data_category       TEXT,
    action              TEXT    NOT NULL CHECK (action IN ('granted', 'withdrawn', 'recorded', 'imported')),
    previous_status     TEXT    NOT NULL,
    new_status          TEXT    NOT NULL,
    policy_version      TEXT    NOT NULL,
    lawful_basis        TEXT    NOT NULL,
    actor_user_id       INTEGER REFERENCES users(id),
    actor_role          TEXT,
    source              TEXT    NOT NULL DEFAULT 'web',
    created_at          TEXT    NOT NULL,
    prev_hash           TEXT    NOT NULL,
    hash                TEXT    NOT NULL UNIQUE
);
CREATE INDEX IF NOT EXISTS idx_consent_audit_user ON consent_audit_logs(user_id, purpose_code);

-- Consent history is append-only at the database level, whatever the caller.
CREATE TRIGGER IF NOT EXISTS trg_consent_records_no_update BEFORE UPDATE ON consent_records
BEGIN SELECT RAISE(ABORT, 'consent_records is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_consent_records_no_delete BEFORE DELETE ON consent_records
BEGIN SELECT RAISE(ABORT, 'consent_records is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_consent_audit_no_update BEFORE UPDATE ON consent_audit_logs
BEGIN SELECT RAISE(ABORT, 'consent_audit_logs is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_consent_audit_no_delete BEFORE DELETE ON consent_audit_logs
BEGIN SELECT RAISE(ABORT, 'consent_audit_logs is append-only'); END;

-- ---------------------------------------------------------------------------
-- Optional-processing stores. Each exists so that consent has something real
-- to switch on and off, and so the data footprint can find it.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS shopping_preferences (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id             INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    favourite_categories TEXT   NOT NULL DEFAULT '[]',   -- JSON list of category slugs
    dietary_notes       TEXT,
    created_at          TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Short-lived derived data (recommendations). Purged when consent is withdrawn.
CREATE TABLE IF NOT EXISTS cache_entries (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    cache_key       TEXT    NOT NULL UNIQUE,
    user_id         INTEGER REFERENCES users(id) ON DELETE CASCADE,
    data_category   TEXT    NOT NULL,
    purpose_code    TEXT    NOT NULL,
    payload         TEXT    NOT NULL,                 -- JSON, identifiers only
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    expires_at      TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cache_user ON cache_entries(user_id);

-- Customer-linked browsing events, written only with usage_analytics consent.
CREATE TABLE IF NOT EXISTS analytics_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER REFERENCES users(id) ON DELETE CASCADE,
    event_type      TEXT    NOT NULL CHECK (event_type IN ('product_view', 'search', 'add_to_cart')),
    product_id      INTEGER REFERENCES products(id) ON DELETE SET NULL,
    category_id     INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    search_term     TEXT,
    purpose_code    TEXT    NOT NULL DEFAULT 'usage_analytics',
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_analytics_user ON analytics_events(user_id);

CREATE TABLE IF NOT EXISTS notifications (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id       TEXT    NOT NULL UNIQUE,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    channel         TEXT    NOT NULL CHECK (channel IN ('in_app', 'email', 'sms')),
    category        TEXT    NOT NULL CHECK (category IN ('transactional', 'marketing')),
    purpose_code    TEXT    NOT NULL,
    data_category   TEXT    NOT NULL,
    subject         TEXT    NOT NULL,
    body            TEXT    NOT NULL,
    order_number    TEXT,
    campaign_ref    TEXT,
    sender_business_id INTEGER REFERENCES business_profiles(id) ON DELETE SET NULL,
    status          TEXT    NOT NULL DEFAULT 'sent' CHECK (status IN ('sent', 'read')),
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, created_at);

-- Data sent to (simulated) external processors.
CREATE TABLE IF NOT EXISTS third_party_shares (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    public_id       TEXT    NOT NULL UNIQUE,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    service_code    TEXT    NOT NULL,                 -- data_inventory code, e.g. 'maproute'
    data_category   TEXT    NOT NULL,
    purpose_code    TEXT    NOT NULL,
    reference       TEXT,                             -- order number / campaign ref
    fields_shared   TEXT    NOT NULL,                 -- JSON list of field names, never values
    status          TEXT    NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'revoked')),
    external_ref    TEXT,
    metadata        TEXT,                             -- JSON (e.g. ETA), no personal data
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_shares_user ON third_party_shares(user_id, service_code);

-- ===========================================================================
-- Phase 6: Data Footprint & Lineage
-- ===========================================================================

-- Registry of every place customer data can live or be processed.
CREATE TABLE IF NOT EXISTS data_inventory (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    code            TEXT    NOT NULL UNIQUE,
    name            TEXT    NOT NULL,
    kind            TEXT    NOT NULL CHECK (kind IN ('storage', 'service', 'third_party')),
    layer           TEXT    NOT NULL CHECK (layer IN ('primary_database', 'customer_profile', 'orders', 'deliveries',
                        'cache', 'analytics', 'notifications', 'dashboard', 'third_party', 'security',
                        'support', 'marketing', 'logs', 'exports', 'backups')),
    tier            INTEGER NOT NULL,                 -- graph column: 1 primary, 2 consumers, 3 connected services
    source_table    TEXT,
    dashboard       TEXT,                             -- related dashboard, if any
    description     TEXT    NOT NULL,
    retention       TEXT,
    retention_days  INTEGER,
    sort_order      INTEGER NOT NULL DEFAULT 0
);

-- Declared data flows between locations (the lineage model). The footprint
-- engine keeps only the flows that real records support for a customer.
CREATE TABLE IF NOT EXISTS data_lineage (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_code     TEXT    NOT NULL,                 -- 'customer' or a data_inventory code
    target_code     TEXT    NOT NULL REFERENCES data_inventory(code),
    data_category   TEXT    NOT NULL,
    purpose_code    TEXT    NOT NULL,
    relationship    TEXT    NOT NULL CHECK (relationship IN ('collects', 'copies', 'derives', 'reads', 'shares', 'logs')),
    description     TEXT    NOT NULL,
    UNIQUE (source_code, target_code, data_category, purpose_code)
);

-- Who actually touched a customer's data, through which service, and whether
-- it was allowed. Denied attempts are kept as 'unauthorised' evidence.
CREATE TABLE IF NOT EXISTS data_access_records (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    accessor_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    accessor_role   TEXT,
    service_code    TEXT    NOT NULL,
    location_code   TEXT    NOT NULL,
    data_category   TEXT    NOT NULL,
    purpose_code    TEXT,
    access_type     TEXT    NOT NULL CHECK (access_type IN ('read', 'write', 'share', 'metadata')),
    entity_type     TEXT,
    entity_id       TEXT,
    authorized      INTEGER NOT NULL DEFAULT 1,
    reason          TEXT,
    fields          TEXT,                             -- JSON list of field names actually returned/attempted
    is_simulated    INTEGER NOT NULL DEFAULT 0,       -- 1 = breach-simulation telemetry, never a real access
    simulation_id   INTEGER,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_access_subject ON data_access_records(subject_user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_access_service ON data_access_records(service_code);

-- ===========================================================================
-- Imported dataset (CodeBharat PS6 shop, datasets/). Records are kept with
-- every original field, linked to the PrivCart customer they belong to.
-- ===========================================================================

-- One row per imported file/table, with a checksum for provenance.
CREATE TABLE IF NOT EXISTS dataset_sources (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_code     TEXT    NOT NULL UNIQUE,          -- e.g. 'shop_db.orders', 'analytics_2026-01'
    location_code   TEXT    NOT NULL,                 -- data_inventory code the rows belong to
    file_path       TEXT    NOT NULL,                 -- path relative to the dataset folder
    file_sha256     TEXT    NOT NULL,
    record_count    INTEGER NOT NULL,
    linked_count    INTEGER NOT NULL DEFAULT 0,       -- records matched to a PrivCart customer
    imported_at     TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Original identifiers of imported customers (e.g. user_402).
CREATE TABLE IF NOT EXISTS external_identities (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    source_system   TEXT    NOT NULL,
    external_id     TEXT    NOT NULL,
    phone_normalised TEXT,
    source_created_at TEXT,
    credentials     TEXT    NOT NULL DEFAULT 'not_set' CHECK (credentials IN ('not_set', 'set')),
    erased_at       TEXT,                             -- tombstone: re-imports must not bring the person back
    imported_at     TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE (source_system, external_id),
    UNIQUE (user_id, source_system)
);

-- Copies of customer records outside the primary database (users backup).
CREATE TABLE IF NOT EXISTS legacy_user_records (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_code     TEXT    NOT NULL,
    user_id         INTEGER REFERENCES users(id) ON DELETE SET NULL,
    external_user_id TEXT   NOT NULL,
    name            TEXT, email TEXT, phone TEXT, dob TEXT, city TEXT, pincode TEXT, address TEXT,
    created_at      TEXT,
    UNIQUE (source_code, external_user_id)
);

-- Orders from shop.db and from the orders export file.
CREATE TABLE IF NOT EXISTS legacy_orders (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_code     TEXT    NOT NULL,
    source_order_id INTEGER NOT NULL,
    user_id         INTEGER REFERENCES users(id) ON DELETE SET NULL,
    external_user_id TEXT   NOT NULL,
    item            TEXT,
    amount          INTEGER,                          -- rupees, as in the source
    status          TEXT,
    ship_address    TEXT,
    ship_phone      TEXT,                             -- original format kept
    ship_phone_normalised TEXT,
    created_at      TEXT,
    UNIQUE (source_code, source_order_id)
);
CREATE INDEX IF NOT EXISTS idx_legacy_orders_user ON legacy_orders(user_id);

CREATE TABLE IF NOT EXISTS support_tickets (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_code     TEXT    NOT NULL,
    source_ticket_id INTEGER NOT NULL,
    user_id         INTEGER REFERENCES users(id) ON DELETE SET NULL,
    external_user_id TEXT   NOT NULL,
    subject         TEXT,
    message         TEXT,
    created_at      TEXT,
    pii_categories  TEXT    NOT NULL DEFAULT '[]',    -- personal data found inside the free text
    UNIQUE (source_code, source_ticket_id)
);
CREATE INDEX IF NOT EXISTS idx_tickets_user ON support_tickets(user_id);

CREATE TABLE IF NOT EXISTS legacy_marketing_list (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_code     TEXT    NOT NULL,
    row_number      INTEGER NOT NULL,
    user_id         INTEGER REFERENCES users(id) ON DELETE SET NULL,
    email           TEXT, name TEXT, phone TEXT, segment TEXT,
    match_method    TEXT    NOT NULL,                 -- how the row was linked to a customer
    UNIQUE (source_code, row_number)
);
CREATE INDEX IF NOT EXISTS idx_mkt_user ON legacy_marketing_list(user_id);

CREATE TABLE IF NOT EXISTS legacy_analytics_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_code     TEXT    NOT NULL,
    position        INTEGER NOT NULL,
    user_id         INTEGER REFERENCES users(id) ON DELETE SET NULL,
    external_user_id TEXT,
    event           TEXT, device TEXT, phone_hash_hint TEXT, city TEXT, ts TEXT,
    UNIQUE (source_code, position)
);
CREATE INDEX IF NOT EXISTS idx_legacy_analytics_user ON legacy_analytics_events(user_id);

CREATE TABLE IF NOT EXISTS legacy_session_cache (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_code     TEXT    NOT NULL,
    user_id         INTEGER REFERENCES users(id) ON DELETE SET NULL,
    external_user_id TEXT   NOT NULL,
    name            TEXT, email TEXT,
    cart            TEXT    NOT NULL,                 -- JSON list, as in the source
    UNIQUE (source_code, external_user_id)
);

-- Every line of app.log and access.log: parsed fields plus the raw line.
CREATE TABLE IF NOT EXISTS legacy_log_entries (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_code     TEXT    NOT NULL,
    line_number     INTEGER NOT NULL,
    logged_at       TEXT,
    level           TEXT,
    event           TEXT,
    user_id         INTEGER REFERENCES users(id) ON DELETE SET NULL,
    external_user_id TEXT,
    fields          TEXT    NOT NULL,                 -- JSON of every key=value on the line
    raw_line        TEXT    NOT NULL,
    pii_categories  TEXT    NOT NULL DEFAULT '[]',
    UNIQUE (source_code, line_number)
);
CREATE INDEX IF NOT EXISTS idx_legacy_log_user ON legacy_log_entries(user_id);

-- ===========================================================================
-- Erasure requests ("Delete My Data"). The request workflow is live; the
-- Automated Erasure Engine (Phases 7-8) will execute the stored plan. Until
-- then requests stay Pending and no data is changed.
-- ===========================================================================
CREATE TABLE IF NOT EXISTS erasure_requests (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    request_ref     TEXT    NOT NULL UNIQUE,          -- e.g. ER-261220-7K2M9Q
    user_id         INTEGER NOT NULL REFERENCES users(id),
    subject_ref     TEXT    NOT NULL,                 -- users.public_id at request time
    status          TEXT    NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'processing', 'completed', 'failed', 'cancelled')),
    engine_status   TEXT    NOT NULL DEFAULT 'pending_implementation',
    plan            TEXT    NOT NULL,                 -- JSON: what will be deleted / anonymised / retained, and why
    plan_version    TEXT    NOT NULL,
    reason          TEXT,
    reauthenticated_at TEXT NOT NULL,
    failure_reason  TEXT,
    access_token_hash TEXT,                           -- lets the customer track/download after their account closes
    attempts        INTEGER NOT NULL DEFAULT 0,
    requested_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    completed_at    TEXT
);
-- At most one active request per customer, enforced by the database.
CREATE UNIQUE INDEX IF NOT EXISTS idx_erasure_one_active ON erasure_requests(user_id)
    WHERE status IN ('pending', 'processing');

CREATE TABLE IF NOT EXISTS erasure_request_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id      INTEGER NOT NULL REFERENCES erasure_requests(id),
    from_status     TEXT,
    to_status       TEXT    NOT NULL,
    actor_user_id   INTEGER REFERENCES users(id),
    actor_role      TEXT,
    note            TEXT,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_erasure_events_request ON erasure_request_events(request_id);
CREATE TRIGGER IF NOT EXISTS trg_erasure_events_no_update BEFORE UPDATE ON erasure_request_events
BEGIN SELECT RAISE(ABORT, 'erasure_request_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_erasure_events_no_delete BEFORE DELETE ON erasure_request_events
BEGIN SELECT RAISE(ABORT, 'erasure_request_events is append-only'); END;

-- ===========================================================================
-- Phase 7: Automated Erasure Engine
-- ===========================================================================

-- One task per storage location per request; the engine runs, verifies and
-- retries each independently so a partial failure never reports success.
CREATE TABLE IF NOT EXISTS erasure_tasks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id      INTEGER NOT NULL REFERENCES erasure_requests(id),
    location_code   TEXT    NOT NULL,
    action          TEXT    NOT NULL CHECK (action IN ('delete', 'anonymise', 'retain', 'notify')),
    categories      TEXT    NOT NULL DEFAULT '[]',
    status          TEXT    NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'running', 'completed', 'failed', 'awaiting_third_party')),
    sequence        INTEGER NOT NULL DEFAULT 0,
    records_before  INTEGER,
    records_affected INTEGER,
    verified        INTEGER NOT NULL DEFAULT 0,
    verification    TEXT,                             -- JSON: counts only, never values
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT,                             -- error class/message without personal data
    legal_basis     TEXT,
    retention_until TEXT,
    started_at      TEXT,
    completed_at    TEXT,
    UNIQUE (request_id, location_code)
);

-- Deletion requests sent to (simulated) external processors.
CREATE TABLE IF NOT EXISTS processor_deletion_requests (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id      INTEGER NOT NULL REFERENCES erasure_requests(id),
    service_code    TEXT    NOT NULL,
    shares          INTEGER NOT NULL,
    processor_ref   TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'requested' CHECK (status IN ('requested', 'confirmed', 'failed')),
    requested_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    confirmed_at    TEXT,
    UNIQUE (request_id, service_code)
);

-- ===========================================================================
-- Phase 8: Erasure certificates and retention
-- ===========================================================================
CREATE TABLE IF NOT EXISTS erasure_certificates (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    certificate_id  TEXT    NOT NULL UNIQUE,          -- e.g. EC-261220-7K2M9Q
    request_id      INTEGER NOT NULL UNIQUE REFERENCES erasure_requests(id),
    issued_at       TEXT    NOT NULL,
    content         TEXT    NOT NULL,                 -- JSON summary (no personal data)
    content_sha256  TEXT    NOT NULL,
    pdf             BLOB    NOT NULL,
    pdf_sha256      TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS retention_policies (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    code            TEXT    NOT NULL UNIQUE,
    location_code   TEXT    NOT NULL,
    title           TEXT    NOT NULL,
    description     TEXT    NOT NULL,
    action          TEXT    NOT NULL CHECK (action IN ('delete', 'anonymise')),
    retention_days  INTEGER NOT NULL CHECK (retention_days >= 0),
    basis           TEXT    NOT NULL,                 -- which date the period counts from
    is_active       INTEGER NOT NULL DEFAULT 1,
    last_run_at     TEXT,
    updated_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_by      INTEGER REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS retention_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    policy_code     TEXT    NOT NULL,
    dry_run         INTEGER NOT NULL DEFAULT 0,
    eligible        INTEGER NOT NULL,
    affected        INTEGER NOT NULL,
    status          TEXT    NOT NULL CHECK (status IN ('completed', 'failed')),
    error           TEXT,
    triggered_by    TEXT    NOT NULL,                 -- 'scheduler' or 'admin:<public_id>' / 'cli'
    ran_at          TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_retention_runs_policy ON retention_runs(policy_code, ran_at);

-- Suppression list: keyed hashes (HMAC-SHA256) of an erased person's identifiers,
-- so imports and syncs can recognise and skip them without storing the values.
CREATE TABLE IF NOT EXISTS erasure_suppressions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    identifier_hash TEXT    NOT NULL UNIQUE,
    kind            TEXT    NOT NULL CHECK (kind IN ('external_id', 'email', 'phone')),
    request_id      INTEGER REFERENCES erasure_requests(id),
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- ===========================================================================
-- Phase 9: Breach Detection Engine
-- ===========================================================================

-- Every API / dashboard request (no bodies, no query strings). Feeds the
-- rate, out-of-role and repeated-failure detectors.
CREATE TABLE IF NOT EXISTS security_request_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER REFERENCES users(id) ON DELETE SET NULL,
    role            TEXT,
    ip_address      TEXT,
    method          TEXT    NOT NULL,
    path            TEXT    NOT NULL,
    endpoint        TEXT,
    status          INTEGER NOT NULL,
    records_returned INTEGER,
    is_simulated    INTEGER NOT NULL DEFAULT 0,
    simulation_id   INTEGER,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_reqlog_user ON security_request_log(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_reqlog_ip ON security_request_log(ip_address, created_at);
CREATE INDEX IF NOT EXISTS idx_reqlog_time ON security_request_log(created_at);

CREATE TABLE IF NOT EXISTS breach_simulations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    simulation_ref  TEXT    NOT NULL UNIQUE,          -- SIM-YYMMDD-XXXXXX
    scenario        TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'completed', 'failed')),
    parameters      TEXT,                             -- JSON
    started_by      INTEGER REFERENCES users(id) ON DELETE SET NULL,
    started_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    ended_at        TEXT
);

CREATE TABLE IF NOT EXISTS security_incidents (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    incident_ref    TEXT    NOT NULL UNIQUE,          -- INC-YYMMDD-XXXXXX
    title           TEXT    NOT NULL,
    severity        TEXT    NOT NULL CHECK (severity IN ('low', 'medium', 'high', 'critical')),
    status          TEXT    NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'contained', 'resolved')),
    is_simulated    INTEGER NOT NULL DEFAULT 0,
    simulation_id   INTEGER REFERENCES breach_simulations(id),
    summary         TEXT,
    opened_at       TEXT    NOT NULL DEFAULT (datetime('now')),
    contained_at    TEXT,
    resolved_at     TEXT,
    created_by      INTEGER REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS security_alerts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_ref       TEXT    NOT NULL UNIQUE,          -- SA-YYMMDD-XXXXXX
    rule            TEXT    NOT NULL,
    fingerprint     TEXT    NOT NULL,                 -- rule + source, used to group repeats
    severity        TEXT    NOT NULL CHECK (severity IN ('low', 'medium', 'high', 'critical')),
    status          TEXT    NOT NULL DEFAULT 'open'
                        CHECK (status IN ('open', 'acknowledged', 'contained', 'resolved', 'false_positive')),
    outcome         TEXT    NOT NULL DEFAULT 'attempted' CHECK (outcome IN ('exposed', 'blocked', 'attempted', 'mixed')),
    source_type     TEXT    NOT NULL,                 -- user | ip | legacy_staff
    source_ref      TEXT    NOT NULL,                 -- user public_id, IP, or staff id
    actor_user_id   INTEGER REFERENCES users(id) ON DELETE SET NULL,
    actor_role      TEXT,
    summary         TEXT    NOT NULL,
    details         TEXT,                             -- JSON: counts, resources, thresholds (no personal values)
    event_count     INTEGER NOT NULL DEFAULT 0,
    first_seen      TEXT    NOT NULL,
    last_seen       TEXT    NOT NULL,
    incident_id     INTEGER REFERENCES security_incidents(id),
    is_simulated    INTEGER NOT NULL DEFAULT 0,
    simulation_id   INTEGER REFERENCES breach_simulations(id),
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_alerts_fp ON security_alerts(fingerprint, status);

-- Exactly which events an alert is based on.
CREATE TABLE IF NOT EXISTS alert_evidence (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_id        INTEGER NOT NULL REFERENCES security_alerts(id),
    source          TEXT    NOT NULL CHECK (source IN ('access', 'request', 'audit')),
    source_id       INTEGER NOT NULL,
    UNIQUE (alert_id, source, source_id)
);

CREATE TABLE IF NOT EXISTS containment_actions (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    action_ref      TEXT    NOT NULL UNIQUE,
    incident_id     INTEGER REFERENCES security_incidents(id),
    alert_id        INTEGER REFERENCES security_alerts(id),
    action          TEXT    NOT NULL CHECK (action IN ('block_user', 'block_ip', 'revoke_sessions', 'rate_limit',
                        'mark_contained', 'mark_resolved', 'lift_block')),
    target_type     TEXT,
    target_ref      TEXT,
    automatic       INTEGER NOT NULL DEFAULT 0,
    note            TEXT,
    created_by      INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- Active blocks enforced on every request.
CREATE TABLE IF NOT EXISTS security_blocks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT    NOT NULL CHECK (kind IN ('user', 'ip')),
    target          TEXT    NOT NULL,                 -- user id or IP address
    reason          TEXT    NOT NULL,
    action_id       INTEGER REFERENCES containment_actions(id),
    is_simulated    INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
    expires_at      TEXT,                             -- NULL = until lifted
    lifted_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_blocks_target ON security_blocks(kind, target);

CREATE TABLE IF NOT EXISTS session_revocations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    revoked_at      TEXT    NOT NULL,
    action_id       INTEGER REFERENCES containment_actions(id)
);
CREATE INDEX IF NOT EXISTS idx_revocations_user ON session_revocations(user_id);

-- Tamper-evident security audit trail (SHA-256 chain, append-only).
CREATE TABLE IF NOT EXISTS security_audit_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id        TEXT    NOT NULL UNIQUE,
    event_type      TEXT    NOT NULL,
    entity_type     TEXT    NOT NULL,
    entity_ref      TEXT    NOT NULL,
    actor_user_id   INTEGER,
    actor_role      TEXT,
    details         TEXT,
    is_simulated    INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT    NOT NULL,
    prev_hash       TEXT    NOT NULL,
    hash            TEXT    NOT NULL UNIQUE
);
CREATE TRIGGER IF NOT EXISTS trg_security_audit_no_update BEFORE UPDATE ON security_audit_log
BEGIN SELECT RAISE(ABORT, 'security_audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_security_audit_no_delete BEFORE DELETE ON security_audit_log
BEGIN SELECT RAISE(ABORT, 'security_audit_log is append-only'); END;
