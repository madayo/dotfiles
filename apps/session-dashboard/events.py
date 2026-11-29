"""Persist hook events before attempting to update SQLite."""
from contextlib import contextmanager
import fcntl
import json
import logging
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from uuid import uuid4

if __package__:
    from .state import ROOT, cli_process, database, record_event
else:
    from state import ROOT, cli_process, database, record_event

PENDING = ROOT / "pending-events"
BATCH_SIZE = 64
TEXT_FIELDS = ("cwd", "transcript_path", "tool_name", "tool_use_id", "call_id")


@contextmanager
def consumer_lock():
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (ROOT / "event-consumer.lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True


def database_busy(error):
    return (getattr(error, "sqlite_errorcode", 0) & 255) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def enqueue(provider, payload, event):
    if payload.get("agent_id") or payload.get("agent_type") == "subagent":
        return False
    session_id = payload.get("session_id")
    if not isinstance(session_id, str) or not 1 <= len(session_id) <= 200:
        return False
    saved = {key: payload[key] for key in TEXT_FIELDS if isinstance(payload.get(key), str)}
    saved.update(session_id=session_id, background_tasks=bool(payload.get("background_tasks")))
    pid, process_start = cli_process(provider)
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    PENDING.mkdir(mode=0o700, exist_ok=True)
    # A consumer sees each event whole and in the order in which it was queued.
    with (ROOT / "event-publisher.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        timestamp = time.time_ns()
        record = dict(provider=provider, payload=saved, event=event, timestamp=timestamp,
                      pid=pid, process_start=process_start)
        target = PENDING / f"{timestamp:020d}-{uuid4().hex}.json"
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", dir=PENDING, prefix=".event-", delete=False) as stream:
                temporary_path = Path(stream.name)
                json.dump(record, stream)
                stream.flush()
                os.fsync(stream.fileno())
            temporary_path.replace(target)
            fd = os.open(PENDING, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
    return True


def has_pending():
    return next(PENDING.glob("*.json"), None) is not None


def flush_events():
    if not has_pending():
        return True
    with consumer_lock() as acquired:
        if not acquired:
            return not has_pending()
        with (ROOT / "event-publisher.lock").open("ab") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            paths = sorted(PENDING.glob("*.json"))[:BATCH_SIZE]
        if not paths:
            return not has_pending()
        records = []
        for path in paths:
            try:
                records.append((path, json.loads(path.read_text())))
            except (json.JSONDecodeError, UnicodeDecodeError):
                path.rename(path.with_suffix(".invalid"))
                logging.warning("Dashboard hook event has invalid JSON; kept in pending-events")
        if records:
            try:
                with database() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    for _, record in records:
                        record_event(conn, **record)
            except sqlite3.OperationalError as error:
                if database_busy(error):
                    return False
                raise
        for path, _ in records:
            path.unlink()
    return not has_pending()
