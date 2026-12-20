"""Application configuration.

Values can be overridden with environment variables prefixed ``PRIVCART_``.
"""
import os
import secrets
from datetime import timedelta

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
INSTANCE_DIR = os.path.join(BASE_DIR, "instance")


def _load_secret_key():
    """Use PRIVCART_SECRET_KEY, else a random key persisted in instance/.

    Persisting the key keeps sessions valid across development restarts
    without ever committing a secret to the repository.
    """
    env_key = os.environ.get("PRIVCART_SECRET_KEY")
    if env_key:
        return env_key
    os.makedirs(INSTANCE_DIR, exist_ok=True)
    key_path = os.path.join(INSTANCE_DIR, "secret_key")
    if os.path.exists(key_path):
        with open(key_path, encoding="utf-8") as fh:
            return fh.read().strip()
    key = secrets.token_hex(32)
    with open(key_path, "w", encoding="utf-8") as fh:
        fh.write(key)
    return key


class Config:
    APP_NAME = "PrivCart"
    TAGLINE = "Your Data. Your Consent. Your Control."

    SECRET_KEY = None  # resolved in create_app so tests never touch instance/
    DATABASE = os.environ.get("PRIVCART_DATABASE", os.path.join(INSTANCE_DIR, "privcart.db"))

    # Session security
    SESSION_COOKIE_NAME = "privcart_session"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("PRIVCART_SECURE_COOKIES", "0") == "1"
    PERMANENT_SESSION_LIFETIME = timedelta(hours=8)

    CSRF_ENABLED = True

    # Commerce settings (amounts in paise)
    CURRENCY_SYMBOL = "₹"
    DELIVERY_FEE_CENTS = 3000
    FREE_DELIVERY_THRESHOLD_CENTS = 50000

    # Versioned so consent records can say which terms were accepted.
    TERMS_VERSION = "2026.1"

    # Seed demo data automatically when the database is first created.
    AUTO_SEED_DEMO = True
    SHOW_DEMO_ACCOUNTS = True

    SOCKETIO_ASYNC_MODE = "threading"
    SOCKETIO_CORS_ORIGINS = None         # None = same-origin only (checked against Host / X-Forwarded-*)
    TRUST_LOCAL_PROXY = False

    # CodeBharat PS6 dataset (see database/dataset_import.py).
    DATASET_DIR = os.environ.get("PRIVCART_DATASET_DIR", os.path.join(BASE_DIR, "datasets"))
    AUTO_IMPORT_DATASET = os.environ.get("PRIVCART_AUTO_IMPORT_DATASET", "1") == "1"

    # Erasure engine and retention (Phases 7-8)
    BACKGROUND_JOBS = os.environ.get("PRIVCART_BACKGROUND_JOBS", "1") == "1"
    ERASURE_WORKER_INTERVAL_SECONDS = int(os.environ.get("PRIVCART_ERASURE_WORKER_INTERVAL", 30))
    RETENTION_CHECK_INTERVAL_SECONDS = int(os.environ.get("PRIVCART_RETENTION_INTERVAL", 3600))
    PROCESSOR_ACK_DELAY_SECONDS = int(os.environ.get("PRIVCART_PROCESSOR_ACK_DELAY", 60))
    ERASURE_RETRY_AFTER_SECONDS = 900
    ERASURE_MAX_ATTEMPTS = 5
    ERASURE_FAULT_INJECTION = set()      # location codes to fail on purpose (tests / drills)
    ERASURE_PROCESSOR_FAILURES = set()   # simulated processors that report failure

    # Breach detection (Phase 9)
    BREACH_DETECTION_ENABLED = True
    BREACH_RULES = {}                    # overrides for modules.breach.rules() defaults


class DevelopmentConfig(Config):
    DEBUG = True


class ExternalConfig(Config):
    """Serving to other devices (LAN / Cloudflare Tunnel). Debug off, demo database, no demo credentials shown."""
    DEBUG = False
    SHOW_DEMO_ACCOUNTS = False
    TRUST_LOCAL_PROXY = True             # honour X-Forwarded-* only from cloudflared on this machine
    DATABASE = os.environ.get("PRIVCART_DATABASE", os.path.join(INSTANCE_DIR, "external-demo.db"))
    AUTO_SEED_DEMO = True
    AUTO_IMPORT_DATASET = False          # never put imported customer records on an exposed server


class TestingConfig(Config):
    TESTING = True
    SECRET_KEY = "test-secret-key"
    AUTO_SEED_DEMO = True
    AUTO_IMPORT_DATASET = False  # tests import explicitly
    BACKGROUND_JOBS = False      # tests drive the engine directly
    BREACH_RULES = {"rate_limit_per_minute": 5000}  # tests opt in to lower thresholds
    PROCESSOR_ACK_DELAY_SECONDS = 0


class ProductionConfig(Config):
    SESSION_COOKIE_SECURE = True
    SHOW_DEMO_ACCOUNTS = False
    AUTO_SEED_DEMO = False


CONFIGS = {
    "development": DevelopmentConfig,
    "testing": TestingConfig,
    "production": ProductionConfig,
    "external": ExternalConfig,
}


def resolve_secret_key(config_obj):
    return config_obj.get("SECRET_KEY") or _load_secret_key()
