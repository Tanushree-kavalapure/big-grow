"""Reference data for consent and data lineage.

This is configuration, not sample data: it declares the purposes PrivCart
processes personal data for, the places that data can live, and how it is
allowed to flow. Customer-specific footprints are discovered from real rows
(see modules/footprint.py); these declarations only describe what is possible.

`ensure_reference_data` is idempotent and runs on every start, so existing
Phase 1-4 databases are upgraded in place.
"""
import json
import os

# code -> (label, description shown to customers)
DATA_CATEGORIES = {
    "name": ("Name", "Your full name and preferred name."),
    "email": ("Email", "The email address you sign in with."),
    "phone": ("Phone", "Your phone number and the delivery phone on addresses."),
    "address": ("Address", "Saved addresses and the delivery address copied onto each order."),
    "location": ("Location", "Your delivery location while an order is on its way."),
    "purchase_history": ("Purchase history", "What you ordered, from which store, and when."),
    "shopping_preferences": ("Shopping preferences", "Favourite categories and dietary notes you choose to save."),
    "browsing_activity": ("Browsing activity", "Products you view and search for in the store."),
    "marketing_preferences": ("Marketing preferences", "Whether stores may send you offers."),
    "device_data": ("Device & sign-in data", "IP address, device and browser recorded when you sign in or browse."),
    "date_of_birth": ("Date of birth", "Used to confirm your age; children's data has extra protections."),
    "support_messages": ("Support messages", "What you write to us in support requests."),
    "health_information": ("Health information", "Health details you mention in free text, e.g. in a support request."),
    "cart_contents": ("Cart contents", "Items in your basket during a session."),
}

# Each purpose covers exactly one use of one category. Optional purposes are
# off until the customer turns them on (privacy by default).
PURPOSES = [
    dict(code="account_identification", data_category="name", title="Account identification",
         purpose="Identify you on your account, orders and deliveries.",
         why_collected="Stores and riders need a name to hand the right order to the right person.",
         lawful_basis="contract", is_optional=0, services=["business_dashboard", "delivery_dashboard"],
         retention="While your account is open"),
    dict(code="account_communication", data_category="email", title="Account communication",
         purpose="Sign-in, receipts and order status notifications.",
         why_collected="We send order confirmations and status updates to your account.",
         lawful_basis="contract", is_optional=0, services=["notification_store"],
         retention="While your account is open"),
    dict(code="order_communication", data_category="phone", title="Order-related communication",
         purpose="Let your rider call you about a delivery in progress.",
         why_collected="Riders sometimes need to reach you at the door.",
         lawful_basis="contract", is_optional=0, services=["delivery_dashboard"],
         retention="Visible to riders only during an active delivery"),
    dict(code="grocery_delivery", data_category="address", title="Grocery delivery",
         purpose="Deliver your orders to the address you choose.",
         why_collected="Without an address we cannot deliver.",
         lawful_basis="contract", is_optional=0, services=["delivery_dashboard", "business_dashboard"],
         retention="Order copies kept 7 years for tax records"),
    dict(code="order_history", data_category="purchase_history", title="Order history",
         purpose="Show your orders, handle refunds and keep tax records.",
         why_collected="Stores need to fulfil orders and we must keep invoices.",
         lawful_basis="contract", is_optional=0, services=["business_dashboard", "store_analytics"],
         retention="7 years (tax records)"),
    dict(code="account_security", data_category="device_data", title="Account security",
         purpose="Detect suspicious sign-ins and keep an audit trail.",
         why_collected="Protecting your account and the platform.",
         lawful_basis="legitimate_interest", is_optional=0, services=["admin_console"],
         retention="12 months"),
    dict(code="delivery_tracking", data_category="location", title="Live delivery tracking",
         purpose="Share your delivery location with our maps provider to show a live ETA.",
         why_collected="Only needed if you want live tracking. Delivery works without it.",
         withdraw_effect="No live ETA; your location is no longer shared with the maps provider. Riders still see your address.",
         lawful_basis="consent", is_optional=1, services=["maproute", "delivery_dashboard"],
         retention="Shared for the duration of a delivery"),
    dict(code="personalised_recommendations", data_category="purchase_history", title="Personalised recommendations",
         purpose="Use your past orders to suggest products in the store.",
         why_collected="Only if you want suggestions based on what you buy.",
         withdraw_effect="Recommendations stop and the cached suggestions are deleted. Your order history is unaffected.",
         lawful_basis="consent", is_optional=1, services=["recommendation_cache"],
         retention="Cached suggestions expire after 24 hours"),
    dict(code="shopping_personalisation", data_category="shopping_preferences", title="Shopping preferences",
         purpose="Save favourite categories and use them to tailor suggestions.",
         why_collected="Only if you want to save preferences.",
         withdraw_effect="Saved preferences are no longer used and cannot be edited until you turn this back on.",
         lawful_basis="consent", is_optional=1, services=["recommendation_cache"],
         retention="Until you delete them or close your account"),
    dict(code="usage_analytics", data_category="browsing_activity", title="Browsing analytics",
         purpose="Record products you view and search for, linked to your account.",
         why_collected="Helps us improve the store. Entirely optional.",
         withdraw_effect="New browsing events are no longer recorded. Events already stored are restricted.",
         lawful_basis="consent", is_optional=1, services=["analytics_store"],
         retention="13 months"),
    dict(code="promotional_communication", data_category="marketing_preferences", title="Offers from stores",
         purpose="Let stores you have ordered from send you offers by email and in the app.",
         why_collected="Only if you want promotions.",
         withdraw_effect="Stores' promotions are no longer delivered to you or passed to our email provider.",
         lawful_basis="consent", is_optional=1, services=["notification_store", "mailbridge"],
         retention="Until you withdraw"),
    dict(code="age_verification", data_category="date_of_birth", title="Age verification",
         purpose="Confirm whether you are under 18 so children's-data rules apply.",
         why_collected="Under-18s cannot be tracked, profiled or sent marketing (DPDP Act, s.9).",
         lawful_basis="legal_obligation", is_optional=0, services=["admin_console"],
         retention="While your account is open"),
    dict(code="customer_support", data_category="support_messages", title="Customer support",
         purpose="Answer your support requests about orders, refunds and deliveries.",
         why_collected="We need what you tell us to resolve the request.",
         lawful_basis="contract", is_optional=0, services=["support_desk"],
         retention="Not defined in the source system"),
    dict(code="session_management", data_category="cart_contents", title="Shopping session",
         purpose="Keep your basket and sign-in session between pages.",
         why_collected="Needed for the store to work during a visit.",
         lawful_basis="contract", is_optional=0, services=["legacy_session_cache"],
         retention="Not defined in the source system"),
    dict(code="operational_logging", data_category="device_data", title="Operational logs",
         purpose="Record orders, support requests and failed sign-ins in application logs.",
         why_collected="Diagnosing problems and detecting attacks.",
         lawful_basis="legitimate_interest", is_optional=0, services=["legacy_app_log"],
         retention="Not defined in the source system"),
    # Agreement records from registration (Phase 1). Shown in history only.
    dict(code="terms_of_service", data_category="agreement", title="Terms of Service",
         purpose="Accept the PrivCart terms when creating an account.",
         why_collected="Required to provide the service.",
         lawful_basis="contract", is_optional=0, is_visible=0, services=[], retention="While your account is open"),
]

# code, name, kind, layer, tier, source_table, dashboard, description, retention, retention_days
INVENTORY = [
    ("users", "Customer accounts", "storage", "primary_database", 1, "users", "Customer",
     "Primary account record: name, email, phone.", "While the account is open", None),
    ("customer_profiles", "Customer profiles", "storage", "customer_profile", 1, "customer_profiles", "Customer",
     "Preferred name and contact preference.", "While the account is open", None),
    ("addresses", "Saved addresses", "storage", "primary_database", 1, "addresses", "Customer",
     "Delivery addresses saved by the customer.", "Until deleted by the customer", None),
    ("shopping_preferences", "Shopping preferences", "storage", "customer_profile", 1, "shopping_preferences",
     "Customer", "Favourite categories and dietary notes.", "Until deleted or account closed", None),
    ("consent_records", "Consent records", "storage", "primary_database", 1, "consent_records", "Customer",
     "Append-only consent decisions.", "Kept as proof of consent", None),
    ("orders", "Orders", "storage", "orders", 1, "orders", "Business",
     "Orders with a snapshot of the delivery name, phone and address.", "7 years (tax records)", 2555),
    ("order_items", "Order items", "storage", "orders", 1, "order_items", "Business",
     "Products and quantities on each order.", "7 years (tax records)", 2555),
    ("deliveries", "Delivery records", "storage", "deliveries", 1, "deliveries", "Delivery",
     "Delivery assignment and timestamps for each order.", "7 years with the order", 2555),
    ("audit_logs", "Security audit log", "storage", "security", 1, "audit_logs", "Admin",
     "Sign-in and change events with IP address and browser.", "12 months", 365),
    ("recommendation_cache", "Recommendation cache", "storage", "cache", 2, "cache_entries", "Customer",
     "Short-lived product suggestions derived from orders and preferences.", "24 hours", 1),
    ("analytics_store", "Analytics events", "storage", "analytics", 2, "analytics_events", "Admin",
     "Customer-linked product views and searches.", "13 months", 395),
    ("notification_store", "Notifications", "storage", "notifications", 2, "notifications", "Customer",
     "Order updates and store promotions sent to the customer.", "12 months", 365),
    ("business_dashboard", "Business dashboard", "service", "dashboard", 2, None, "Business",
     "Stores see a short name, customer reference, delivery area and items.", "No copy kept", None),
    ("delivery_dashboard", "Delivery dashboard", "service", "dashboard", 2, None, "Delivery",
     "Riders see name, phone and address only during an active delivery.", "No copy kept", None),
    ("store_analytics", "Store analytics", "service", "analytics", 3, None, "Business",
     "Aggregated order counts and revenue per store. No customer details.", "Aggregates only", None),
    ("admin_console", "Admin console", "service", "dashboard", 3, None, "Admin",
     "Account status, identifiers and data-location metadata. No raw personal data.", "No copy kept", None),
    ("maproute", "MapRoute (simulated maps provider)", "third_party", "third_party", 3, "third_party_shares",
     "Delivery", "Receives the delivery postcode and street to compute a live ETA.", "Deleted 30 days after delivery", 30),
    ("mailbridge", "MailBridge (simulated email provider)", "third_party", "third_party", 3, "third_party_shares",
     "Business", "Delivers promotional emails on behalf of stores.", "Deleted 30 days after sending", 30),
    # Imported from the PS6 shop dataset (datasets/). The source defines no retention.
    ("legacy_orders", "Imported orders (shop.db)", "storage", "orders", 1, "legacy_orders", "Customer",
     "Orders from the PS6 shop database: item, amount, status, shipping address and phone.",
     "Not defined in the source system", None),
    ("support_desk", "Support tickets (shop.db)", "storage", "support", 1, "support_tickets", "Admin",
     "Free-text support requests; often contain phone numbers, emails, addresses or health details.",
     "Not defined in the source system", None),
    ("legacy_marketing_list", "Marketing list (shop.db)", "storage", "marketing", 2, "legacy_marketing_list", "Admin",
     "Imported mailing list: name, email, phone and segment. Carries no proof of consent.",
     "Not defined in the source system", None),
    ("legacy_app_log", "Application log (app.log)", "storage", "logs", 2, "legacy_log_entries", "Admin",
     "Flat log of orders, support tickets and failed sign-ins with names, phones, emails and IPs.",
     "Not defined in the source system", None),
    ("legacy_analytics", "Analytics files (data/analytics)", "storage", "analytics", 2, "legacy_analytics_events",
     "Admin", "Monthly event files with device, city and an unhashed phone number.",
     "Not defined in the source system", None),
    ("legacy_session_cache", "Session cache (data/cache)", "storage", "cache", 2, "legacy_session_cache", "Customer",
     "Session cache with name, email and basket.", "Not defined in the source system", None),
    ("legacy_orders_export", "Orders export (data/exports)", "storage", "exports", 2, "legacy_orders", "Admin",
     "Full export of every order, including shipping address and phone.", "Not defined in the source system", None),
    ("legacy_users_backup", "Users backup (data/backups)", "storage", "backups", 2, "legacy_user_records", "Admin",
     "Full backup of customer records taken 2026-10-31.", "Not defined in the source system", None),
    ("legacy_staff_console", "PS6 staff console", "service", "dashboard", 3, None, "Admin",
     "Staff accounts that read individual customer records (access.log). The source had no access control.",
     "No copy kept", None),
]

# source, target, category, purpose, relationship, description
LINEAGE = [
    ("customer", "users", "name", "account_identification", "collects", "Entered at registration"),
    ("customer", "users", "email", "account_communication", "collects", "Entered at registration"),
    ("customer", "users", "phone", "order_communication", "collects", "Entered at registration or in profile"),
    ("customer", "users", "device_data", "account_security", "collects", "Captured with each signed-in action"),
    ("customer", "customer_profiles", "name", "account_identification", "collects", "Preferred name"),
    ("customer", "addresses", "address", "grocery_delivery", "collects", "Saved in profile or checkout"),
    ("customer", "addresses", "phone", "order_communication", "collects", "Delivery phone on an address"),
    ("customer", "shopping_preferences", "shopping_preferences", "shopping_personalisation", "collects",
     "Saved in the Privacy Centre"),
    ("customer", "consent_records", "marketing_preferences", "promotional_communication", "collects",
     "Consent decisions"),
    ("customer", "analytics_store", "browsing_activity", "usage_analytics", "collects", "Product views and searches"),
    ("users", "audit_logs", "device_data", "account_security", "logs", "IP and browser on audit events"),
    ("addresses", "orders", "address", "grocery_delivery", "copies", "Address snapshot taken at checkout"),
    ("addresses", "orders", "phone", "order_communication", "copies", "Delivery phone snapshot"),
    ("addresses", "orders", "name", "account_identification", "copies", "Recipient name snapshot"),
    ("customer", "orders", "purchase_history", "order_history", "collects", "Placed at checkout"),
    ("orders", "order_items", "purchase_history", "order_history", "copies", "Line items"),
    ("orders", "deliveries", "address", "grocery_delivery", "derives", "Delivery created when order is ready"),
    ("orders", "business_dashboard", "name", "account_identification", "reads", "Short name only"),
    ("orders", "business_dashboard", "address", "grocery_delivery", "reads", "Delivery area only"),
    ("order_items", "business_dashboard", "purchase_history", "order_history", "reads", "Pack list"),
    ("orders", "store_analytics", "purchase_history", "order_history", "derives", "Aggregated daily totals"),
    ("deliveries", "delivery_dashboard", "name", "account_identification", "reads", "During active delivery"),
    ("deliveries", "delivery_dashboard", "phone", "order_communication", "reads", "During active delivery"),
    ("deliveries", "delivery_dashboard", "address", "grocery_delivery", "reads", "During active delivery"),
    ("deliveries", "maproute", "location", "delivery_tracking", "shares", "Postcode and street for live ETA"),
    ("order_items", "recommendation_cache", "purchase_history", "personalised_recommendations", "derives",
     "Suggestions from past orders"),
    ("shopping_preferences", "recommendation_cache", "shopping_preferences", "shopping_personalisation", "derives",
     "Favourite categories boost suggestions"),
    ("orders", "notification_store", "email", "account_communication", "derives", "Order status updates"),
    ("consent_records", "notification_store", "marketing_preferences", "promotional_communication", "derives",
     "Store promotions to opted-in customers"),
    ("notification_store", "mailbridge", "email", "promotional_communication", "shares",
     "Promotional email delivery"),
    ("users", "admin_console", "name", "account_identification", "reads", "Account management"),
    # Imported dataset flows
    ("customer", "customer_profiles", "date_of_birth", "age_verification", "collects", "Imported date of birth"),
    ("customer", "legacy_orders", "purchase_history", "order_history", "collects", "Orders in the PS6 shop"),
    ("addresses", "legacy_orders", "address", "grocery_delivery", "copies", "Shipping address on each order"),
    ("users", "legacy_orders", "phone", "order_communication", "copies", "Shipping phone, mixed formats"),
    ("customer", "support_desk", "support_messages", "customer_support", "collects", "Support requests"),
    ("customer", "support_desk", "phone", "customer_support", "collects", "Phone typed into a ticket"),
    ("customer", "support_desk", "email", "customer_support", "collects", "Email typed into a ticket"),
    ("customer", "support_desk", "address", "customer_support", "collects", "Address typed into a ticket"),
    ("customer", "support_desk", "health_information", "customer_support", "collects", "Health detail in a ticket"),
    ("users", "legacy_marketing_list", "name", "promotional_communication", "copies", "Copied into mailing list"),
    ("users", "legacy_marketing_list", "email", "promotional_communication", "copies", "Copied into mailing list"),
    ("users", "legacy_marketing_list", "phone", "promotional_communication", "copies", "Copied, +91 format"),
    ("users", "legacy_marketing_list", "marketing_preferences", "promotional_communication", "copies",
     "Segment (offers / new arrivals / festive)"),
    ("legacy_orders", "legacy_app_log", "name", "operational_logging", "logs", "order_created lines"),
    ("legacy_orders", "legacy_app_log", "phone", "operational_logging", "logs", "order_created lines"),
    ("legacy_orders", "legacy_app_log", "address", "operational_logging", "logs", "order_created lines"),
    ("legacy_orders", "legacy_app_log", "purchase_history", "operational_logging", "logs", "Order totals"),
    ("support_desk", "legacy_app_log", "email", "operational_logging", "logs", "ticket_opened lines"),
    ("support_desk", "legacy_app_log", "support_messages", "operational_logging", "logs", "Full ticket text"),
    ("support_desk", "legacy_app_log", "health_information", "operational_logging", "logs", "Ticket text"),
    ("customer", "legacy_app_log", "device_data", "operational_logging", "logs", "login_failed IP addresses"),
    ("customer", "legacy_analytics", "browsing_activity", "usage_analytics", "collects", "Page views, carts, offers"),
    ("customer", "legacy_analytics", "device_data", "usage_analytics", "collects", "Device type"),
    ("users", "legacy_analytics", "phone", "usage_analytics", "copies", "Unhashed phone in phone_hash_hint"),
    ("users", "legacy_analytics", "address", "usage_analytics", "copies", "City"),
    ("users", "legacy_session_cache", "name", "session_management", "copies", "Session profile"),
    ("users", "legacy_session_cache", "email", "session_management", "copies", "Session profile"),
    ("customer", "legacy_session_cache", "cart_contents", "session_management", "collects", "Basket"),
    ("legacy_orders", "legacy_orders_export", "purchase_history", "order_history", "copies", "Monthly export"),
    ("legacy_orders", "legacy_orders_export", "address", "grocery_delivery", "copies", "Monthly export"),
    ("legacy_orders", "legacy_orders_export", "phone", "order_communication", "copies", "Monthly export"),
    ("users", "legacy_users_backup", "name", "account_identification", "copies", "Full backup"),
    ("users", "legacy_users_backup", "email", "account_communication", "copies", "Full backup"),
    ("users", "legacy_users_backup", "phone", "order_communication", "copies", "Full backup"),
    ("users", "legacy_users_backup", "address", "grocery_delivery", "copies", "Full backup"),
    ("users", "legacy_users_backup", "date_of_birth", "age_verification", "copies", "Full backup"),
    ("users", "legacy_staff_console", "name", "account_identification", "reads", "Staff record lookups"),
    ("users", "legacy_staff_console", "email", "account_communication", "reads", "Staff record lookups"),
    ("users", "legacy_staff_console", "phone", "order_communication", "reads", "Staff record lookups"),
    ("customer_profiles", "legacy_staff_console", "date_of_birth", "age_verification", "reads", "Staff record lookups"),
    ("addresses", "legacy_staff_console", "address", "grocery_delivery", "reads", "Staff record lookups"),
]


def ensure_reference_data(conn):
    for i, p in enumerate(PURPOSES):
        conn.execute(
            """INSERT INTO consent_purposes (code, data_category, title, purpose, why_collected, withdraw_effect,
                   lawful_basis, is_optional, is_visible, version, services, retention, sort_order)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(code) DO UPDATE SET data_category = excluded.data_category, title = excluded.title,
                   purpose = excluded.purpose, why_collected = excluded.why_collected,
                   withdraw_effect = excluded.withdraw_effect, lawful_basis = excluded.lawful_basis,
                   is_optional = excluded.is_optional, is_visible = excluded.is_visible,
                   services = excluded.services, retention = excluded.retention, sort_order = excluded.sort_order""",
            (p["code"], p["data_category"], p["title"], p["purpose"], p["why_collected"], p.get("withdraw_effect"),
             p["lawful_basis"], p["is_optional"], p.get("is_visible", 1), p.get("version", "1.0"),
             json.dumps(p["services"]), p.get("retention"), i))
    for i, row in enumerate(INVENTORY):
        conn.execute(
            """INSERT INTO data_inventory (code, name, kind, layer, tier, source_table, dashboard, description,
                   retention, retention_days, sort_order) VALUES (?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(code) DO UPDATE SET name = excluded.name, kind = excluded.kind, layer = excluded.layer,
                   tier = excluded.tier, source_table = excluded.source_table, dashboard = excluded.dashboard,
                   description = excluded.description, retention = excluded.retention,
                   retention_days = excluded.retention_days, sort_order = excluded.sort_order""",
            (*row, i))
    for row in LINEAGE:
        conn.execute(
            """INSERT INTO data_lineage (source_code, target_code, data_category, purpose_code, relationship,
                   description) VALUES (?,?,?,?,?,?)
               ON CONFLICT(source_code, target_code, data_category, purpose_code)
               DO UPDATE SET relationship = excluded.relationship, description = excluded.description""", row)
    conn.commit()
    from modules.retention import ensure_policies
    ensure_policies(conn)
    ensure_product_images(conn)
    # Older databases: chain any consent records that predate the audit log.
    from modules.consent import backfill_audit_chain
    backfill_audit_chain(conn)


PRODUCT_IMAGE_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "images",
                                 "products")


def ensure_product_images(conn):
    """Give products without a picture the bundled illustration that matches their SKU."""
    if not os.path.isdir(PRODUCT_IMAGE_DIR):
        return 0
    available = {f[:-4] for f in os.listdir(PRODUCT_IMAGE_DIR) if f.endswith(".svg")}
    n = 0
    for row in conn.execute("SELECT id, sku FROM products WHERE image_url IS NULL").fetchall():
        key = row[1].lower()
        if key in available:
            conn.execute("UPDATE products SET image_url = ? WHERE id = ?", (f"/static/images/products/{key}.svg", row[0]))
            n += 1
    conn.commit()
    return n
