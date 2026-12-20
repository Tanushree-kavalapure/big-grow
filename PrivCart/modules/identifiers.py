"""Identifier generation shared by every module.

Internal joins use integer row ids; anything that leaves the database
(URLs, events, logs, future erasure certificates) uses one of these.
"""
import secrets
import uuid
from datetime import datetime, timezone

# Crockford-style alphabet: no I, L, O, U, so codes are easy to read aloud.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def new_public_id():
    return str(uuid.uuid4())


def random_code(length=6):
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


def prefixed_code(prefix, length=6):
    return f"{prefix}-{random_code(length)}"


def new_order_number():
    return f"PC-{datetime.now(timezone.utc):%y%m%d}-{random_code(6)}"


def unique_code(conn, table, column, factory, attempts=20):
    """Generate a code with ``factory`` that is not yet used in table.column."""
    for _ in range(attempts):
        code = factory()
        if conn.execute(f"SELECT 1 FROM {table} WHERE {column} = ?", (code,)).fetchone() is None:
            return code
    raise RuntimeError(f"Could not generate a unique value for {table}.{column}")


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
