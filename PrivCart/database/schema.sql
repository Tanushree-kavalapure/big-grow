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
