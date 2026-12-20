"""Demo data for local development and tests.

Demo credentials are for local use only and are printed in README.md.
Production config disables automatic seeding.
"""
import json
import random
from datetime import datetime, timedelta, timezone

from werkzeug.security import generate_password_hash

from database.reference_data import ensure_reference_data
from modules.consent import record_decision
from modules.identifiers import new_public_id, prefixed_code, random_code

DEMO_ACCOUNTS = [
    # email, password, role, full name, phone
    ("admin@privcart.local", "Admin@1234", "admin", "Asha Rao", "+91 90000 00001"),
    ("priya@privcart.local", "Customer@123", "customer", "Priya Sharma", "+91 98450 12345"),
    ("arjun@privcart.local", "Customer@123", "customer", "Arjun Mehta", "+91 98450 67890"),
    ("greenbasket@privcart.local", "Business@123", "business", "Kiran Patil", "+91 80 4000 1111"),
    ("dailyfresh@privcart.local", "Business@123", "business", "Fatima Khan", "+91 80 4000 2222"),
    ("ravi@privcart.local", "Delivery@123", "delivery", "Ravi Kumar", "+91 97400 11111"),
    ("meena@privcart.local", "Delivery@123", "delivery", "Meena Iyer", "+91 97400 22222"),
]

CATEGORIES = [
    ("Fruits", "fruits", "Seasonal and everyday fruit"),
    ("Vegetables", "vegetables", "Fresh vegetables and greens"),
    ("Dairy & Eggs", "dairy-eggs", "Milk, curd, paneer, butter and eggs"),
    ("Bakery", "bakery", "Breads, buns and baked goods"),
    ("Pantry", "pantry", "Rice, flour, pulses, oils and spices"),
    ("Beverages", "beverages", "Tea, coffee and drinks"),
    ("Snacks", "snacks", "Biscuits, chips and namkeen"),
    ("Household", "household", "Cleaning and home essentials"),
]

BUSINESSES = {
    "greenbasket@privcart.local": dict(
        business_name="Green Basket Market",
        description="Neighbourhood grocer focused on fresh produce from local farms.",
        phone="+91 80 4000 1111",
        address_line="12, 100 Feet Road, Indiranagar",
        city="Bengaluru",
        postal_code="560038",
    ),
    "dailyfresh@privcart.local": dict(
        business_name="Daily Fresh Grocers",
        description="Pantry staples, dairy and household essentials, delivered daily.",
        phone="+91 80 4000 2222",
        address_line="45, 4th Block, Koramangala",
        city="Bengaluru",
        postal_code="560034",
    ),
}

# business email -> [(sku, name, category slug, unit, price in rupees, stock, description)]
PRODUCTS = {
    "greenbasket@privcart.local": [
        ("GB-APL", "Shimla Apples", "fruits", "1 kg", 180, 40, "Crisp, sweet apples from Himachal Pradesh."),
        ("GB-BAN", "Robusta Bananas", "fruits", "1 dozen", 60, 60, "Ripe bananas, ideal for breakfast."),
        ("GB-MNG", "Alphonso Mangoes", "fruits", "1 kg", 450, 12, "Ratnagiri Alphonso, hand-picked."),
        ("GB-POM", "Pomegranate", "fruits", "500 g", 120, 25, "Deep red arils, rich in flavour."),
        ("GB-TOM", "Tomatoes", "vegetables", "1 kg", 40, 80, "Firm, ripe tomatoes."),
        ("GB-ONI", "Onions", "vegetables", "1 kg", 35, 100, "Everyday red onions."),
        ("GB-POT", "Potatoes", "vegetables", "1 kg", 30, 100, "Versatile, all-purpose potatoes."),
        ("GB-SPN", "Spinach", "vegetables", "250 g bunch", 25, 30, "Tender spinach leaves, washed."),
        ("GB-CAP", "Green Capsicum", "vegetables", "500 g", 45, 4, "Crunchy bell peppers."),
        ("GB-COR", "Coriander", "vegetables", "100 g bunch", 15, 50, "Fresh coriander with roots."),
        ("GB-MLK", "Farm Fresh Milk", "dairy-eggs", "1 L", 62, 50, "Pasteurised toned milk."),
        ("GB-EGG", "Free-range Eggs", "dairy-eggs", "6 pcs", 72, 30, "Eggs from free-range hens."),
        ("GB-PNR", "Malai Paneer", "dairy-eggs", "200 g", 95, 20, "Soft, fresh cottage cheese."),
        ("GB-SRD", "Sourdough Loaf", "bakery", "400 g", 160, 8, "Slow-fermented sourdough, baked daily."),
    ],
    "dailyfresh@privcart.local": [
        ("DF-RCE", "Sona Masoori Rice", "pantry", "5 kg", 420, 30, "Aged, lightweight everyday rice."),
        ("DF-ATA", "Whole Wheat Atta", "pantry", "5 kg", 260, 30, "Stone-ground whole wheat flour."),
        ("DF-DAL", "Toor Dal", "pantry", "1 kg", 165, 40, "Unpolished pigeon peas."),
        ("DF-OIL", "Cold-pressed Groundnut Oil", "pantry", "1 L", 290, 18, "Wood-pressed groundnut oil."),
        ("DF-TUR", "Turmeric Powder", "pantry", "200 g", 70, 45, "Single-origin turmeric."),
        ("DF-TEA", "Assam Tea", "beverages", "500 g", 240, 25, "Strong, malty CTC tea."),
        ("DF-COF", "Filter Coffee Powder", "beverages", "250 g", 210, 3, "80:20 coffee-chicory blend."),
        ("DF-JUC", "Orange Juice", "beverages", "1 L", 130, 20, "No added sugar."),
        ("DF-BIS", "Digestive Biscuits", "snacks", "250 g", 55, 60, "Whole wheat digestive biscuits."),
        ("DF-NMK", "Bhujia Namkeen", "snacks", "400 g", 99, 35, "Crispy gram-flour bhujia."),
        ("DF-BTR", "Salted Butter", "dairy-eggs", "100 g", 58, 40, "Creamy table butter."),
        ("DF-BRD", "Multigrain Bread", "bakery", "400 g", 55, 0, "Soft multigrain sandwich bread."),
        ("DF-DSH", "Dishwash Liquid", "household", "500 ml", 110, 30, "Lemon dishwash gel."),
        ("DF-DET", "Laundry Detergent", "household", "1 kg", 199, 22, "Front- and top-load compatible."),
    ],
}

DELIVERY_PARTNERS = {
    "ravi@privcart.local": ("bike", "KA01 AB 1234"),
    "meena@privcart.local": ("scooter", "KA05 CD 5678"),
}

ADDRESSES = {
    "priya@privcart.local": [
        dict(label="Home", recipient_name="Priya Sharma", phone="+91 98450 12345",
             line1="Flat 302, Lakeview Apartments", line2="8th Main, HAL 2nd Stage",
             city="Bengaluru", state="Karnataka", postal_code="560008",
             instructions="Ring the bell once. Leave with security if not home.", is_default=1),
        dict(label="Work", recipient_name="Priya Sharma", phone="+91 98450 12345",
             line1="WeWork Galaxy, 43 Residency Road", line2="4th Floor",
             city="Bengaluru", state="Karnataka", postal_code="560025",
             instructions="Call on arrival.", is_default=0),
    ],
    "arjun@privcart.local": [
        dict(label="Home", recipient_name="Arjun Mehta", phone="+91 98450 67890",
             line1="22, 5th Cross, Jayanagar 4th Block", line2=None,
             city="Bengaluru", state="Karnataka", postal_code="560011",
             instructions=None, is_default=1),
    ],
}


def _ts(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def seed_demo_data(conn, terms_version="2026.1"):
    ensure_reference_data(conn)
    cur = conn.cursor()
    user_ids = {}
    for email, password, role, name, phone in DEMO_ACCOUNTS:
        cur.execute(
            "INSERT INTO users (public_id, email, password_hash, role, full_name, phone) VALUES (?,?,?,?,?,?)",
            (new_public_id(), email, generate_password_hash(password), role, name, phone),
        )
        uid = cur.lastrowid
        user_ids[email] = uid
        if role == "customer":
            cur.execute(
                "INSERT INTO customer_profiles (user_id, customer_code, preferred_name) VALUES (?,?,?)",
                (uid, prefixed_code("CUS"), name.split()[0]),
            )
        user = cur.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        record_decision(conn, user, "terms_of_service", "granted", source="seed")

    category_ids = {}
    for name, slug, desc in CATEGORIES:
        cur.execute("INSERT INTO categories (name, slug, description) VALUES (?,?,?)", (name, slug, desc))
        category_ids[slug] = cur.lastrowid

    business_ids = {}
    for email, data in BUSINESSES.items():
        cur.execute(
            "INSERT INTO business_profiles (user_id, business_code, business_name, description, phone,"
            " address_line, city, postal_code) VALUES (?,?,?,?,?,?,?,?)",
            (user_ids[email], prefixed_code("BIZ"), data["business_name"], data["description"],
             data["phone"], data["address_line"], data["city"], data["postal_code"]),
        )
        business_ids[email] = cur.lastrowid

    product_rows = {}
    for email, items in PRODUCTS.items():
        for sku, name, cat, unit, price, stock, desc in items:
            cur.execute(
                "INSERT INTO products (business_id, category_id, sku, name, description, unit, price_cents)"
                " VALUES (?,?,?,?,?,?,?)",
                (business_ids[email], category_ids[cat], sku, name, desc, unit, price * 100),
            )
            pid = cur.lastrowid
            cur.execute("INSERT INTO inventory (product_id, quantity) VALUES (?,?)", (pid, stock))
            product_rows.setdefault(email, []).append((pid, name, unit, price * 100))

    partner_ids = {}
    for email, (vehicle, number) in DELIVERY_PARTNERS.items():
        cur.execute(
            "INSERT INTO delivery_partners (user_id, partner_code, vehicle_type, vehicle_number) VALUES (?,?,?,?)",
            (user_ids[email], prefixed_code("DLV"), vehicle, number),
        )
        partner_ids[email] = cur.lastrowid

    address_ids = {}
    for email, addrs in ADDRESSES.items():
        for a in addrs:
            cur.execute(
                "INSERT INTO addresses (user_id, label, recipient_name, phone, line1, line2, city, state,"
                " postal_code, instructions, is_default) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (user_ids[email], a["label"], a["recipient_name"], a["phone"], a["line1"], a["line2"],
                 a["city"], a["state"], a["postal_code"], a["instructions"], a["is_default"]),
            )
            address_ids.setdefault(email, []).append(cur.lastrowid)

    from database.reference_data import ensure_product_images
    ensure_product_images(conn)
    _seed_order_history(cur, user_ids, business_ids, partner_ids, address_ids, product_rows)
    _seed_consent_choices(conn, user_ids)
    conn.commit()


def _seed_consent_choices(conn, user_ids):
    """Demo opt-ins, so the Privacy Centre and monitoring have history to show.

    Priya opts in to most optional purposes; Arjun tries promotions and then
    withdraws. Everything goes through the same hash-chained engine.
    """
    now = datetime.now(timezone.utc).replace(microsecond=0)
    plan = [
        ("priya@privcart.local", "personalised_recommendations", "granted", 5),
        ("priya@privcart.local", "delivery_tracking", "granted", 5),
        ("priya@privcart.local", "promotional_communication", "granted", 4),
        ("priya@privcart.local", "usage_analytics", "granted", 3),
        ("arjun@privcart.local", "promotional_communication", "granted", 4),
        ("arjun@privcart.local", "promotional_communication", "withdrawn", 2),
    ]
    for email, purpose, status, days_ago in plan:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_ids[email],)).fetchone()
        record_decision(conn, user, purpose, status, source="seed",
                        created_at=_ts(now - timedelta(days=days_ago)))


def _seed_order_history(cur, user_ids, business_ids, partner_ids, address_ids, product_rows):
    """A week of delivered orders so analytics and histories are not empty."""
    rng = random.Random(42)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    customers = ["priya@privcart.local", "arjun@privcart.local"]
    partners = list(partner_ids)
    plan = [(6, "greenbasket@privcart.local"), (5, "dailyfresh@privcart.local"), (4, "greenbasket@privcart.local"),
            (3, "greenbasket@privcart.local"), (2, "dailyfresh@privcart.local"), (1, "greenbasket@privcart.local"),
            (1, "dailyfresh@privcart.local"), (0, "greenbasket@privcart.local")]
    for i, (days_ago, biz_email) in enumerate(plan):
        cust = customers[i % 2]
        partner_email = partners[i % 2]
        addr_id = address_ids[cust][0]
        addr = cur.execute("SELECT * FROM addresses WHERE id = ?", (addr_id,)).fetchone()
        placed = now - timedelta(days=days_ago, hours=rng.randint(2, 6), minutes=rng.randint(0, 59))
        items = rng.sample(product_rows[biz_email], 3)
        lines = [(pid, name, unit, price, rng.randint(1, 3)) for pid, name, unit, price in items]
        subtotal = sum(p * q for _, _, _, p, q in lines)
        fee = 0 if subtotal >= 50000 else 3000
        order_number = f"PC-{placed:%y%m%d}-{random_code(6)}"
        cur.execute(
            "INSERT INTO orders (order_number, checkout_ref, customer_id, business_id, address_id, status,"
            " delivery_name, delivery_phone, delivery_line1, delivery_line2, delivery_city, delivery_state,"
            " delivery_postal, delivery_instructions, subtotal_cents, delivery_fee_cents, total_cents,"
            " created_at, updated_at) VALUES (?,?,?,?,?,'delivered',?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (order_number, f"CHK-{random_code(8)}", user_ids[cust], business_ids[biz_email], addr_id,
             addr["recipient_name"], addr["phone"], addr["line1"], addr["line2"], addr["city"], addr["state"],
             addr["postal_code"], addr["instructions"], subtotal, fee, subtotal + fee,
             _ts(placed), _ts(placed + timedelta(minutes=55))),
        )
        oid = cur.lastrowid
        for pid, name, unit, price, qty in lines:
            cur.execute(
                "INSERT INTO order_items (order_id, product_id, product_name, unit, unit_price_cents, quantity,"
                " line_total_cents) VALUES (?,?,?,?,?,?,?)",
                (oid, pid, name, unit, price, qty, price * qty),
            )
        steps = [(None, "placed", 0, cust), ("placed", "accepted", 3, biz_email),
                 ("accepted", "preparing", 5, biz_email), ("preparing", "ready_for_pickup", 20, biz_email),
                 ("ready_for_pickup", "picked_up", 30, partner_email),
                 ("picked_up", "out_for_delivery", 32, partner_email),
                 ("out_for_delivery", "delivered", 55, partner_email)]
        roles = {cust: "customer", biz_email: "business", partner_email: "delivery"}
        for frm, to, minutes, actor in steps:
            cur.execute(
                "INSERT INTO order_status_history (order_id, from_status, to_status, actor_user_id, actor_role,"
                " created_at) VALUES (?,?,?,?,?,?)",
                (oid, frm, to, user_ids[actor], roles[actor], _ts(placed + timedelta(minutes=minutes))),
            )
        t = lambda m: _ts(placed + timedelta(minutes=m))  # noqa: E731
        cur.execute(
            "INSERT INTO deliveries (order_id, partner_id, status, assigned_at, accepted_at, picked_up_at,"
            " out_for_delivery_at, delivered_at, created_at, updated_at)"
            " VALUES (?,?,'delivered',?,?,?,?,?,?,?)",
            (oid, partner_ids[partner_email], t(20), t(22), t(30), t(32), t(55), t(20), t(55)),
        )
        cur.execute(
            "INSERT INTO audit_logs (event_id, actor_user_id, actor_role, action, entity_type, entity_id, details,"
            " created_at) VALUES (?,?,?,?,?,?,?,?)",
            (new_public_id(), user_ids[cust], "customer", "order.placed", "order", order_number,
             json.dumps({"source": "seed"}), _ts(placed)),
        )
