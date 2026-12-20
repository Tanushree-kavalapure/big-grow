"""SQLite connection management, schema setup and CLI commands."""
import os
import sqlite3

import click
from flask import current_app, g

SCHEMA_PATH = os.path.join(os.path.dirname(__file__), "schema.sql")


def connect(path):
    conn = sqlite3.connect(path, detect_types=sqlite3.PARSE_DECLTYPES, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def get_db():
    """Return the request-scoped connection, opening it on first use."""
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


# Small helpers so modules don't repeat cursor boilerplate --------------------

def query_all(sql, params=()):
    return get_db().execute(sql, params).fetchall()


def query_one(sql, params=()):
    return get_db().execute(sql, params).fetchone()


def query_value(sql, params=(), default=None):
    row = get_db().execute(sql, params).fetchone()
    if row is None or row[0] is None:
        return default
    return row[0]


def execute(sql, params=()):
    return get_db().execute(sql, params)


def row_to_dict(row):
    return dict(row) if row is not None else None


def rows_to_dicts(rows):
    return [dict(r) for r in rows]


# Schema ----------------------------------------------------------------------

def init_schema(conn):
    with open(SCHEMA_PATH, encoding="utf-8") as fh:
        conn.executescript(fh.read())
    conn.commit()
    # Purposes, storage inventory and declared data flows (idempotent upgrade).
    from database.reference_data import ensure_reference_data
    ensure_reference_data(conn)


def ensure_database(app):
    """Create the database file and schema if needed; seed demo data once."""
    path = app.config["DATABASE"]
    if path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = connect(path)
    try:
        init_schema(conn)
        empty = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        if empty and app.config.get("AUTO_SEED_DEMO"):
            from database.seed import seed_demo_data
            seed_demo_data(conn)
    finally:
        conn.close()


def register_db(app):
    app.teardown_appcontext(close_db)

    @app.cli.command("init-db")
    @click.option("--reset", is_flag=True, help="Delete the existing database first.")
    @click.option("--no-seed", is_flag=True, help="Do not load demo data.")
    def init_db_command(reset, no_seed):
        """Create tables (and demo data unless --no-seed)."""
        path = app.config["DATABASE"]
        if reset and os.path.exists(path):
            os.remove(path)
            click.echo(f"Removed {path}")
        conn = connect(path)
        try:
            init_schema(conn)
            empty = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
            if empty and not no_seed:
                from database.seed import seed_demo_data
                seed_demo_data(conn)
                click.echo("Loaded demo data.")
        finally:
            conn.close()
        click.echo(f"Database ready at {path}")
