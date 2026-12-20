"""Authentication: registration, login, logout and session handling.

Passwords are hashed with Werkzeug (scrypt). Sessions are signed,
HTTP-only cookies; the user is re-loaded from the database on every request
so deactivated accounts lose access immediately.
"""
import re
from urllib.parse import urlparse

from flask import (Blueprint, current_app, flash, g, redirect, render_template, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from database.db import get_db, query_one
from modules.api import EMAIL_RE, PHONE_RE, ApiError, Validator, json_body, ok
from modules.audit import log_event, mask_email
from modules.authorization import ROLE_LABELS, home_endpoint, login_required
from modules.identifiers import new_public_id, prefixed_code, unique_code, utc_now

bp = Blueprint("auth", __name__)

SELF_REGISTER_ROLES = ("customer", "business", "delivery")
VEHICLE_TYPES = ("bike", "scooter", "car", "van", "bicycle")

# Used so a login attempt for an unknown email costs the same as a real one.
_DUMMY_HASH = generate_password_hash("not-a-real-password")


def password_problems(password):
    problems = []
    if len(password or "") < 8:
        problems.append("at least 8 characters")
    if not re.search(r"[A-Za-z]", password or ""):
        problems.append("a letter")
    if not re.search(r"\d", password or ""):
        problems.append("a number")
    return problems


# Session ---------------------------------------------------------------------

def load_current_user():
    g.user = None
    user_id = session.get("user_id")
    if user_id is None:
        return
    user = query_one("SELECT * FROM users WHERE id = ?", (user_id,))
    if user is None or not user["is_active"] or user["public_id"] != session.get("user_public_id"):
        session.clear()
        return
    g.user = user


def login_user(user):
    csrf = session.get("_csrf")
    session.clear()  # drop anything from the anonymous session
    if csrf:
        session["_csrf"] = csrf
    session.permanent = True
    session["user_id"] = user["id"]
    session["user_public_id"] = user["public_id"]
    session["role"] = user["role"]
    db = get_db()
    db.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (utc_now(), user["id"]))
    db.commit()
    g.user = user


def logout_user():
    session.clear()
    g.user = None


# Services --------------------------------------------------------------------

def authenticate(email, password):
    """Return the user row for valid credentials, else raise ApiError."""
    email = (email or "").strip().lower()
    user = query_one("SELECT * FROM users WHERE email = ?", (email,)) if email else None
    if user is None:
        check_password_hash(_DUMMY_HASH, password or "")
        log_event("auth.login_failed", "user", None, {"email": mask_email(email), "reason": "unknown_email"},
                  outcome="failure", actor=None)
        raise ApiError("Invalid email or password.", 401, "invalid_credentials")
    if not check_password_hash(user["password_hash"], password or ""):
        log_event("auth.login_failed", "user", user["public_id"], {"reason": "bad_password"},
                  outcome="failure", actor=None)
        raise ApiError("Invalid email or password.", 401, "invalid_credentials")
    if not user["is_active"]:
        log_event("auth.login_failed", "user", user["public_id"], {"reason": "inactive"},
                  outcome="denied", actor=None)
        raise ApiError("This account has been deactivated. Contact support.", 403, "account_inactive")
    return user


def validate_registration(data):
    v = Validator(data)
    v.string("full_name", max_len=100, min_len=2, label="Full name")
    v.string("email", max_len=254, pattern=EMAIL_RE, message="Enter a valid email address.", label="Email")
    v.string("phone", required=False, max_len=20, pattern=PHONE_RE, message="Enter a valid phone number.",
             label="Phone")
    v.choice("role", SELF_REGISTER_ROLES, required=False, label="Account type")
    role = v.clean.get("role") or "customer"
    if role == "business":
        v.string("business_name", max_len=120, min_len=2, label="Business name")
        v.string("business_city", max_len=60, label="City")
        v.string("business_address", required=False, max_len=200, label="Business address")
        v.string("business_postal", required=False, max_len=10, label="Postal code")
    if role == "delivery":
        v.choice("vehicle_type", VEHICLE_TYPES, label="Vehicle type")
        v.string("vehicle_number", required=False, max_len=20, label="Vehicle number")
    password = data.get("password") or ""
    problems = password_problems(password)
    if problems:
        v.errors["password"] = "Password needs " + ", ".join(problems) + "."
    if data.get("confirm_password") is not None and data.get("confirm_password") != password:
        v.errors["confirm_password"] = "Passwords do not match."
    accepted = str(data.get("accept_terms", "")).lower() in ("1", "true", "on", "yes")
    if not accepted:
        v.errors["accept_terms"] = "You must accept the terms to create an account."
    clean = v.validate()
    clean["role"] = role
    clean["email"] = clean["email"].lower()
    clean["password"] = password
    if query_one("SELECT 1 FROM users WHERE email = ?", (clean["email"],)):
        raise ApiError("Please correct the highlighted fields.", 422, "validation_error",
                       {"email": "An account with this email already exists."})
    return clean


def register_user(clean):
    """Create the user, their role profile and the terms-of-service consent record."""
    db = get_db()
    try:
        cur = db.execute(
            "INSERT INTO users (public_id, email, password_hash, role, full_name, phone) VALUES (?,?,?,?,?,?)",
            (new_public_id(), clean["email"], generate_password_hash(clean["password"]), clean["role"],
             clean["full_name"], clean.get("phone")),
        )
        user_id = cur.lastrowid
        role = clean["role"]
        if role == "customer":
            db.execute(
                "INSERT INTO customer_profiles (user_id, customer_code, preferred_name) VALUES (?,?,?)",
                (user_id, unique_code(db, "customer_profiles", "customer_code", lambda: prefixed_code("CUS")),
                 clean["full_name"].split()[0]),
            )
        elif role == "business":
            db.execute(
                "INSERT INTO business_profiles (user_id, business_code, business_name, phone, address_line, city,"
                " postal_code) VALUES (?,?,?,?,?,?,?)",
                (user_id, unique_code(db, "business_profiles", "business_code", lambda: prefixed_code("BIZ")),
                 clean["business_name"], clean.get("phone"), clean.get("business_address"),
                 clean["business_city"], clean.get("business_postal")),
            )
        elif role == "delivery":
            db.execute(
                "INSERT INTO delivery_partners (user_id, partner_code, vehicle_type, vehicle_number)"
                " VALUES (?,?,?,?)",
                (user_id, unique_code(db, "delivery_partners", "partner_code", lambda: prefixed_code("DLV")),
                 clean["vehicle_type"], clean.get("vehicle_number")),
            )
        # Foundation for the Consent Management Engine: accepting the terms is
        # recorded separately from the profile, with the policy version.
        db.execute(
            "INSERT INTO consent_records (public_id, user_id, purpose, status, lawful_basis, policy_version, source)"
            " VALUES (?,?,?,?,?,?,?)",
            (new_public_id(), user_id, "terms_of_service", "granted", "contract",
             current_app.config["TERMS_VERSION"], "registration"),
        )
        user = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        log_event("auth.register", "user", user["public_id"], {"role": role}, actor=user, commit=False)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return user


def change_password(user, current_password, new_password):
    if not check_password_hash(user["password_hash"], current_password or ""):
        raise ApiError("Please correct the highlighted fields.", 422, "validation_error",
                       {"current_password": "Current password is incorrect."})
    problems = password_problems(new_password)
    if problems:
        raise ApiError("Please correct the highlighted fields.", 422, "validation_error",
                       {"new_password": "Password needs " + ", ".join(problems) + "."})
    db = get_db()
    db.execute("UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
               (generate_password_hash(new_password), utc_now(), user["id"]))
    log_event("auth.password_changed", "user", user["public_id"], commit=False)
    db.commit()


def public_user(user):
    """The subset of a user row that is safe to return to its owner."""
    return {
        "public_id": user["public_id"],
        "email": user["email"],
        "full_name": user["full_name"],
        "phone": user["phone"],
        "role": user["role"],
        "role_label": ROLE_LABELS[user["role"]],
    }


def safe_next(target):
    """Only allow same-site relative redirects after login."""
    if not target:
        return None
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc or not target.startswith("/") or target.startswith("//"):
        return None
    return target


def _home_for(user):
    return url_for(home_endpoint(user["role"]))


def _role_allows(user, path):
    prefix = {"customer": "/customer", "business": "/business", "delivery": "/delivery", "admin": "/admin"}
    return path.startswith(prefix[user["role"]])


# Pages -----------------------------------------------------------------------

@bp.route("/")
def index():
    if g.user:
        return redirect(_home_for(g.user))
    return redirect(url_for("auth.login"))


@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user and request.method == "GET":
        return redirect(_home_for(g.user))
    error = None
    email = ""
    if request.method == "POST":
        email = request.form.get("email", "")
        try:
            user = authenticate(email, request.form.get("password"))
        except ApiError as exc:
            error = exc.message
        else:
            login_user(user)
            log_event("auth.login", "user", user["public_id"])
            nxt = safe_next(request.args.get("next") or request.form.get("next"))
            return redirect(nxt if nxt and _role_allows(user, nxt) else _home_for(user))
    return render_template("auth/login.html", error=error, email=email,
                           next=request.args.get("next", "")), (401 if error else 200)


@bp.route("/register", methods=["GET", "POST"])
def register():
    if g.user and request.method == "GET":
        return redirect(_home_for(g.user))
    errors, form = {}, {}
    if request.method == "POST":
        form = request.form.to_dict()
        try:
            clean = validate_registration(form)
            user = register_user(clean)
        except ApiError as exc:
            errors = exc.fields or {"_form": exc.message}
        else:
            login_user(user)
            flash("Welcome to PrivCart. Your account is ready.", "success")
            return redirect(_home_for(user))
    return render_template("auth/register.html", errors=errors, form=form,
                           vehicle_types=VEHICLE_TYPES), (422 if errors else 200)


@bp.route("/logout", methods=["POST"])
def logout():
    if g.user:
        log_event("auth.logout", "user", g.user["public_id"])
    logout_user()
    flash("You have been signed out.", "info")
    return redirect(url_for("auth.login"))


# JSON API --------------------------------------------------------------------

@bp.route("/api/auth/register", methods=["POST"])
def api_register():
    clean = validate_registration(json_body())
    user = register_user(clean)
    login_user(user)
    return ok({"user": public_user(user), "redirect": _home_for(user)}, 201)


@bp.route("/api/auth/login", methods=["POST"])
def api_login():
    data = json_body()
    user = authenticate(data.get("email"), data.get("password"))
    login_user(user)
    log_event("auth.login", "user", user["public_id"])
    return ok({"user": public_user(user), "redirect": _home_for(user)})


@bp.route("/api/auth/logout", methods=["POST"])
def api_logout():
    if g.user:
        log_event("auth.logout", "user", g.user["public_id"])
    logout_user()
    return ok({"redirect": url_for("auth.login")})


@bp.route("/api/auth/me")
@login_required
def api_me():
    return ok({"user": public_user(g.user)})


@bp.route("/api/account/password", methods=["POST"])
@login_required
def api_change_password():
    data = json_body()
    change_password(g.user, data.get("current_password"), data.get("new_password"))
    return ok({"message": "Password updated."})
