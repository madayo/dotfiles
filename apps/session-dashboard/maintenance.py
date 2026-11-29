"""Background recovery and space reclamation for the dashboard database."""
import logging
import shutil
import sqlite3
import time

from .events import consumer_lock, database_busy, flush_events, has_pending
from .state import ROOT, database

CHECK_INTERVAL = 60 * 60
RETRY_INTERVAL = 60
POLL_INTERVAL = 2
MIN_FREE_BYTES = 8 * 1024 * 1024
MIN_FREE_PERCENT = 25
CHECK_KEY = "vacuum_checked_at"


def check_vacuum():
    """Return the time until the next check after inspecting the local DB."""
    with database() as conn:
        now = int(time.time())
        last = conn.execute("SELECT value FROM dashboard WHERE key=?", (CHECK_KEY,)).fetchone()
        if last and 0 <= now - last[0] < CHECK_INTERVAL:
            return CHECK_INTERVAL - (now - last[0])

        conn.execute("BEGIN")
        pages = conn.execute("PRAGMA page_count").fetchone()[0]
        free_pages = conn.execute("PRAGMA freelist_count").fetchone()[0]
        page_size = conn.execute("PRAGMA page_size").fetchone()[0]
        conn.commit()
        free_bytes = free_pages * page_size
        if free_bytes >= MIN_FREE_BYTES and 100 * free_pages >= MIN_FREE_PERCENT * pages:
            if shutil.disk_usage(ROOT).free >= 2 * pages * page_size:
                conn.execute("VACUUM")
                logging.info("Dashboard SQLite vacuum completed (reusable space before: %d bytes)", free_bytes)
            else:
                logging.warning("Dashboard SQLite vacuum skipped: insufficient disk space")

        conn.execute("""
            INSERT INTO dashboard (key,value) VALUES (?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, (CHECK_KEY, int(time.time())))
    return CHECK_INTERVAL


def run(dashboard_lock):
    next_check = 0
    while True:
        delay = POLL_INTERVAL
        try:
            drained = flush_events()
            if drained and time.monotonic() >= next_check and dashboard_lock.acquire(blocking=False):
                try:
                    with consumer_lock() as acquired:
                        if acquired and not has_pending():
                            try:
                                next_check = time.monotonic() + check_vacuum()
                            except sqlite3.OperationalError as error:
                                if not database_busy(error):
                                    raise
                                next_check = time.monotonic() + RETRY_INTERVAL
                finally:
                    dashboard_lock.release()
        except (OSError, sqlite3.Error, ValueError) as error:
            logging.warning("Dashboard SQLite maintenance: %s", type(error).__name__)
            delay = RETRY_INTERVAL
        time.sleep(delay)
