"""Role-scoped views of customer personal data.

All code that shows customer data to someone other than the customer goes
through these functions, so the rule for each audience is written once:

* Business  - what is needed to pack the order: a short display name, the
              customer reference and the delivery area. No phone, email or
              street address.
* Delivery  - full name, phone, address and instructions, but only while the
              partner is actively handling that delivery. Once delivered,
              contact details are masked in their history.
* Delivery pool (unaccepted offers) - pickup store and delivery area only.

Future privacy modules (data footprint, erasure, breach blast radius) can use
PERSONAL_DATA_FIELDS to know where personal data lives.
"""

PERSONAL_DATA_FIELDS = {
    "users": ["email", "full_name", "phone", "last_login_at"],
    "customer_profiles": ["preferred_name", "preferred_contact"],
    "addresses": ["recipient_name", "phone", "line1", "line2", "city", "state", "postal_code", "instructions"],
    "orders": ["delivery_name", "delivery_phone", "delivery_line1", "delivery_line2", "delivery_city",
               "delivery_state", "delivery_postal", "delivery_instructions", "customer_notes"],
    "delivery_partners": ["vehicle_number"],
    "audit_logs": ["ip_address", "user_agent"],
}

ACTIVE_DELIVERY_STATUSES = ("assigned", "accepted", "picked_up", "out_for_delivery")


def short_name(full_name):
    """'Priya Sharma' -> 'Priya S.'"""
    parts = (full_name or "").split()
    if not parts:
        return "Customer"
    if len(parts) == 1:
        return parts[0]
    return f"{parts[0]} {parts[-1][0]}."


def mask_phone(phone):
    digits = [c for c in (phone or "") if c.isdigit()]
    if len(digits) < 4:
        return "••••"
    return "•••• " + "".join(digits[-4:])


def delivery_area(order):
    return f"{order['delivery_city']} {order['delivery_postal']}".strip()


def business_customer_view(order, customer_code=None):
    return {
        "customer_ref": customer_code,
        "display_name": short_name(order["delivery_name"]),
        "delivery_area": delivery_area(order),
        "customer_notes": order["customer_notes"],
    }


def delivery_customer_view(order, delivery_status):
    if delivery_status in ACTIVE_DELIVERY_STATUSES:
        return {
            "name": order["delivery_name"],
            "phone": order["delivery_phone"],
            "address_lines": [line for line in (order["delivery_line1"], order["delivery_line2"]) if line],
            "city": order["delivery_city"],
            "state": order["delivery_state"],
            "postal_code": order["delivery_postal"],
            "instructions": order["delivery_instructions"],
            "masked": False,
        }
    return {
        "name": short_name(order["delivery_name"]),
        "phone": mask_phone(order["delivery_phone"]),
        "address_lines": [],
        "city": order["delivery_city"],
        "state": None,
        "postal_code": order["delivery_postal"],
        "instructions": None,
        "masked": True,
    }


def pool_view(order):
    return {"delivery_area": delivery_area(order)}
