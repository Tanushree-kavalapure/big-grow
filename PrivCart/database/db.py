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

def _migrate(conn):
    """Bring databases created by earlier versions up to the current schema."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "customer_profiles" in tables:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(customer_profiles)")}
        if "date_of_birth" not in cols:
            conn.execute("ALTER TABLE customer_profiles ADD COLUMN date_of_birth TEXT")
    for table, column, ddl in (("erasure_requests", "access_token_hash", "TEXT"),
                               ("erasure_requests", "attempts", "INTEGER NOT NULL DEFAULT 0"),
                               ("external_identities", "erased_at", "TEXT"),
                               ("data_access_records", "fields", "TEXT"),
                               ("data_access_records", "is_simulated", "INTEGER NOT NULL DEFAULT 0"),
                               ("data_access_records", "simulation_id", "INTEGER"),
                               ("products", "image_url", "TEXT")):
        if table in tables and column not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    if "erasure_requests" in tables:
        # Requests made before the engine existed are queued for it now.
        conn.execute("UPDATE erasure_requests SET engine_status = 'queued'"
                     " WHERE engine_status = 'pending_implementation' AND status = 'pending'")
    if "data_inventory" in tables:
        ddl = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'data_inventory'").fetchone()[0]
        if "'backups'" not in ddl:
            # Pure reference tables: rebuilt from database/reference_data.py.
            conn.execute("DROP TABLE IF EXISTS data_lineage")
            conn.execute("DROP TABLE data_inventory")
    conn.commit()


def init_schema(conn):
    _migrate(conn)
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
        dataset_dir = app.config.get("DATASET_DIR")
        if (app.config.get("AUTO_IMPORT_DATASET") and dataset_dir and os.path.exists(os.path.join(dataset_dir, "shop.db"))
                and conn.execute("SELECT 1 FROM dataset_sources WHERE source_code = 'shop_db.users'").fetchone() is None):
            from database.dataset_import import import_dataset
            report = import_dataset(conn, dataset_dir, app.config.get("SECRET_KEY"))
            app.logger.info("Imported dataset: %s", {s["source"]: s["records"] for s in report["sources"]})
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

    @app.cli.command("import-dataset")
    @click.option("--path", "dataset_dir", default=None, help="Dataset folder (default: config DATASET_DIR).")
    def import_dataset_command(dataset_dir):
        """Import the PS6 shop dataset (idempotent)."""
        from database.dataset_import import import_dataset
        conn = connect(app.config["DATABASE"])
        try:
            init_schema(conn)
            report = import_dataset(conn, dataset_dir or app.config["DATASET_DIR"], app.config.get("SECRET_KEY"))
        finally:
            conn.close()
        for s in report["sources"]:
            click.echo(f"  {s['source']:<28} {s['records']:>5} records  {s['linked']:>5} linked  -> {s['location']}")
        click.echo(f"Customers created: {report['customers_created']}  Warnings: {len(report['warnings'])}")
        for w in report["warnings"][:20]:
            click.echo(f"  ! {w}")

    @app.cli.command("process-erasures")
    def process_erasures_command():
        """Run the erasure worker once (queued, waiting, failed and processor confirmations)."""
        from modules.erasure_engine import run_queue
        with app.app_context():
            done = run_queue()
        click.echo(f"Processed {len(done)} request(s): {', '.join(done) or '-'}")

    @app.cli.command("run-retention")
    @click.option("--dry-run", is_flag=True, help="Report eligible rows without changing anything.")
    def run_retention_command(dry_run):
        """Apply all active retention policies."""
        from modules.retention import run_all
        with app.app_context():
            for r in run_all(dry_run=dry_run, triggered_by="cli"):
                click.echo(f"  {r['policy']:<26} eligible {r['eligible']:>5}  affected {r['affected']:>5}  {r['status']}")

    @app.cli.command("set-password")
    @click.argument("ref")
    @click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True)
    def set_password_command(ref, password):
        """Set a password for an imported customer (by source id like user_402, or email)."""
        from database.dataset_import import set_password
        from modules.authentication import password_problems
        problems = password_problems(password)
        if problems:
            raise click.ClickException("Password needs " + ", ".join(problems) + ".")
        conn = connect(app.config["DATABASE"])
        try:
            set_password(conn, ref, password)
        except LookupError as exc:
            raise click.ClickException(str(exc))
        finally:
            conn.close()
        click.echo(f"Password set for {ref}.")
