"""State shared by the host hooks and the dashboard container."""
import contextlib
import os
from pathlib import Path
import sqlite3

DEFAULT_ROOT = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
ROOT = Path(os.environ.get("SESSION_DASHBOARD_STATE_DIR") or DEFAULT_ROOT / "session-dashboard")

SCHEMA = """
CREATE TABLE IF NOT EXISTS dashboard (
    key TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS activity (
    provider TEXT NOT NULL,
    id TEXT NOT NULL,
    phase TEXT,
    open INTEGER NOT NULL DEFAULT 0,
    changed INTEGER NOT NULL DEFAULT 0,
    reply INTEGER NOT NULL DEFAULT 0,
    pid INTEGER,
    process_start TEXT,
    tool_id TEXT,
    cwd TEXT,
    PRIMARY KEY (provider, id)
);
CREATE TABLE IF NOT EXISTS preferences (
    provider TEXT NOT NULL,
    id TEXT NOT NULL,
    read_reply TEXT,
    PRIMARY KEY (provider, id)
);
CREATE TABLE IF NOT EXISTS session_labels (
    provider TEXT NOT NULL,
    id TEXT NOT NULL,
    label TEXT NOT NULL,
    PRIMARY KEY (provider, id, label)
);
CREATE TABLE IF NOT EXISTS codex_rollouts (
    id TEXT PRIMARY KEY,
    path TEXT NOT NULL
);
"""


def drop_archive_column(conn):
    # The dashboard no longer archives sessions; stored deadlines are discarded.
    if any(column["name"] == "archived_until" for column in conn.execute("PRAGMA table_info(preferences)")):
        try:
            conn.execute("ALTER TABLE preferences DROP COLUMN archived_until")
        except sqlite3.OperationalError:
            # Another process may have dropped it first, or the database is busy; the next connection retries.
            pass


@contextlib.contextmanager
def database():
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(ROOT / "dashboard.sqlite", timeout=1.5)) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript(SCHEMA)
        drop_archive_column(conn)
        with conn:
            yield conn


def start_time(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
    except (OSError, IndexError):
        return None


def cli_process(provider):
    pid = os.getppid()
    while pid > 1:
        try:
            status = dict(
                line.split(":", 1)
                for line in Path(f"/proc/{pid}/status").read_text().splitlines()
                if ":" in line
            )
            if status["Name"].strip() == provider:
                return pid, start_time(pid)
            pid = int(status["PPid"])
        except (OSError, KeyError, ValueError):
            break
    return None, None


def phase_for(provider, event, payload, previous, tool_id):
    if event in {"SessionStart", "SessionEnd", "Interrupt"}:
        return None
    if event == "UserPromptSubmit":
        return "processing"
    if payload.get("tool_name") in {"AskUserQuestion", "request_user_input"}:
        if event in {"PreToolUse", "PermissionRequest"}:
            return "awaiting_choice"
    if event == "PermissionRequest":
        return "permission"
    if event in {"PostToolUse", "PostToolUseFailure", "PermissionDenied"}:
        if previous and previous["phase"] in {"permission", "awaiting_choice"}:
            if previous["tool_id"] and previous["tool_id"] != tool_id:
                return previous["phase"]
        return "processing"
    if event == "Stop":
        if provider == "claude" and payload.get("background_tasks"):
            return "processing"
        return None
    raise ValueError("Unsupported event")


def record_event(conn, provider, payload, event, timestamp, pid, process_start):
    session_id = payload["session_id"]
    tool_id = payload.get("tool_use_id") or payload.get("call_id")
    previous = conn.execute(
        "SELECT * FROM activity WHERE provider=? AND id=?", (provider, session_id)
    ).fetchone()
    if previous and previous["changed"] >= timestamp:
        return
    rollout = payload.get("transcript_path")
    if provider == "codex" and isinstance(rollout, str) and rollout:
        conn.execute(
            "INSERT INTO codex_rollouts VALUES (?,?) ON CONFLICT(id) DO UPDATE SET path=excluded.path",
            (session_id, rollout),
        )
    phase = phase_for(provider, event, payload, previous, tool_id)
    reply = previous["reply"] if previous else 0
    if event == "Stop" and phase is None:
        reply = timestamp
    if previous and phase in {"permission", "awaiting_choice"} and event in {
        "PostToolUse", "PostToolUseFailure", "PermissionDenied"
    }:
        tool_id = previous["tool_id"]
    conn.execute(
        """
        INSERT INTO activity
        (provider,id,phase,open,changed,reply,pid,process_start,tool_id,cwd)
        VALUES (?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(provider,id) DO UPDATE SET
          phase=excluded.phase, open=excluded.open, changed=excluded.changed,
          reply=excluded.reply, pid=excluded.pid, process_start=excluded.process_start,
          tool_id=excluded.tool_id, cwd=COALESCE(excluded.cwd, activity.cwd)
        """,
        (provider, session_id, phase, event != "SessionEnd", timestamp, reply,
         pid, process_start, tool_id, payload.get("cwd")),
    )
