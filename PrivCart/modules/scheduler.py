"""Background jobs: the erasure worker and scheduled retention checks.

Runs in a daemon thread inside the app process (development and simple
deployments). Disabled in tests; the same jobs can be run from the CLI
(`flask --app app process-erasures`, `flask --app app run-retention`) or
from cron in production.
"""
import threading
import time

_started = False
_lock = threading.Lock()


def start(app):
    global _started
    with _lock:
        if _started or not app.config.get("BACKGROUND_JOBS"):
            return
        _started = True
    threading.Thread(target=_loop, args=(app,), name="privcart-jobs", daemon=True).start()


def run_once(app, include_retention=False):
    """One scheduler iteration: erasure queue, processor confirmations, breach detection, retention."""
    done = {}
    with app.app_context():
        try:
            from modules.erasure_engine import run_queue
            done["erasures"] = run_queue()
        except Exception:
            app.logger.exception("Erasure worker iteration failed")
        try:
            from modules.breach import run_detection
            done["alerts"] = run_detection()
        except Exception:
            app.logger.exception("Breach detection iteration failed")
        if include_retention:
            try:
                from modules.retention import run_all
                done["retention"] = run_all(triggered_by="scheduler")
            except Exception:
                app.logger.exception("Retention check failed")
        from database.db import close_db
        close_db()
    return done


def _loop(app):
    worker_every = int(app.config.get("ERASURE_WORKER_INTERVAL_SECONDS", 30))
    retention_every = int(app.config.get("RETENTION_CHECK_INTERVAL_SECONDS", 3600))
    last_retention = time.monotonic()  # first retention check after one full interval
    while True:
        time.sleep(worker_every)
        due = time.monotonic() - last_retention >= retention_every
        if due:
            last_retention = time.monotonic()
        run_once(app, include_retention=due)
