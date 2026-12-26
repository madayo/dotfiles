"""Local web application. Model inference is outside this server's interface."""
from http import HTTPStatus
import json
import logging
import re
import sqlite3
import threading
import time
from urllib.parse import parse_qs

from . import history, maintenance
from .events import flush_events
from .state import ROOT, database

PROVIDERS = ("claude", "codex")
SESSION_ACTIONS = {"read", "rename", "delete", "label"}
# Fixed labels the user attaches by hand, in display order. Keep in sync with sessionLabels in web/app.js.
SESSION_LABELS = ("delete_planned", "release_waiting", "reply_waiting", "order_waiting", "needs_decision", "needs_check", "archive")
RATE_LIMIT_POLL_SECONDS = 120
REPLY_SYNC_GRACE_SECONDS = 60


class Conflict(Exception):
    pass


class Forbidden(Exception):
    pass


def read_payload(request):
    """Read a JSON request body that only this page can send."""
    if request.headers.get("Content-Type") != "application/json":
        raise Forbidden
    length = int(request.headers.get("Content-Length", 0))
    if not 0 < length <= 131_072:
        raise ValueError("リクエスト本文は 1〜131072 バイトで指定してください。")
    return json.loads(request.rfile.read(length))


def error_detail(error):
    name = type(error).__name__
    code = getattr(error, "sqlite_errorcode", None)
    if code is not None:
        name += f" [{error.sqlite_errorname} ({code})]"
    return f"{name}: {error}" if str(error) else name


ATTACHED_THREAD = re.compile(r"cannot delete thread while attached thread (\S+) exists")


def explain_delete_error(error):
    """Say in plain words why Codex refused to delete a session; other errors are left as they are."""
    found = ATTACHED_THREAD.search(str(error))
    if not found:
        return error
    return Conflict(
        f"このセッションには、付随するスレッド（{found.group(1)}）が残っているため、削除できません。"
        "先に、そのスレッドを Codex 側で削除してください。\n元のエラー: " + str(error))


def message_preview(text):
    compact = " ".join(text.split())
    return compact[:80] + ("…" if len(compact) > 80 else "")


class RateLimits:
    def __init__(self):
        self.lock = threading.Lock()
        self.codex_checked_at = float("-inf")
        self.codex = None
        self.codex_error = None

    def read(self, force):
        requested_at = time.monotonic()
        errors = {}
        windows = {}
        for duration in ("5h", "1w"):
            path = ROOT / f"claude-rate-limit-{duration}.json"
            try:
                windows[duration] = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as error:
                errors["claude"] = f"{path.name}: {error_detail(error)}"
        claude = {"windows": windows} if windows else None
        with self.lock:
            if requested_at - self.codex_checked_at >= (0 if force else RATE_LIMIT_POLL_SECONDS):
                try:
                    self.codex = history.bridge("local/rate-limits")
                    self.codex_error = None
                except (OSError, RuntimeError, ValueError) as error:
                    self.codex_error = error_detail(error)
                self.codex_checked_at = time.monotonic()
            if self.codex_error:
                errors["codex"] = self.codex_error
            return {"claude": claude, "codex": self.codex, "errors": errors}


class LoadedCodexSessions:
    def __init__(self):
        self.lock = threading.Lock()
        self.rows = {}
        self.error = None
        self.checked_at = float("-inf")
        self.refreshing = False

    def snapshot(self, force=False):
        with self.lock:
            if not self.refreshing and (force or time.monotonic() - self.checked_at >= 10):
                self.refreshing = True
                threading.Thread(target=self.refresh, daemon=True).start()
            return self.rows, self.error

    def refresh(self):
        try:
            rows = history.codex_loaded()
            error = None
        except Exception as failure:
            logging.warning("Codex loaded sessions: %s", type(failure).__name__)
            rows = {}
            error = error_detail(failure)
        with self.lock:
            self.rows = rows
            self.error = error
            self.checked_at = time.monotonic()
            self.refreshing = False


class Dashboard:
    def __init__(self):
        self.lock = threading.RLock()
        self.histories = {provider: {} for provider in PROVIDERS}
        self.loaded_codex = LoadedCodexSessions()
        self.pending_replies = {provider: {} for provider in PROVIDERS}
        self.empty_cache = {}
        self.errors = {}
        self.last_sync = 0
        self.reply_cache = {}
        # Which terminal runs which session, as last seen. It stands in while the list of terminals is unknown.
        self.last_terminal_names = {}
        with database() as conn:
            conn.execute("INSERT OR IGNORE INTO dashboard VALUES ('created',?)", (time.time_ns(),))
            self.created = conn.execute("SELECT value FROM dashboard WHERE key='created'").fetchone()[0]

    def sync(self, force=False):
        if not force and time.monotonic() - self.last_sync < 10:
            return
        for provider in PROVIDERS:
            try:
                records = history.list_sessions(provider)
                if provider == "claude":
                    records = [self.claude_empty(record) for record in records]
                self.histories[provider] = {record["id"]: record for record in records}
                self.errors.pop(provider, None)
            except Exception as error:
                logging.warning("%s history: %s", provider, type(error).__name__)
                self.errors[provider] = error_detail(error)
        self.last_sync = time.monotonic()
        self.reply_cache = {
            key: value for key, value in self.reply_cache.items() if key[1] in self.histories[key[0]]
        }
        self.empty_cache = {
            key: value for key, value in self.empty_cache.items() if key in self.histories["claude"]
        }

    def claude_empty(self, record):
        record = record.copy()
        candidate = record.pop("emptyCandidate", False)
        if not candidate:
            return record
        cached = self.empty_cache.get(record["id"])
        if cached and cached[0] == record["updated"]:
            empty = cached[1]
        else:
            try:
                empty = history.claude_conversation_empty(record["id"])
            except Exception as error:
                # One unreadable file must not fail the whole history list.
                logging.warning("Claude conversation check: %s", type(error).__name__)
                empty = False
            self.empty_cache[record["id"]] = (record["updated"], empty)
        record["conversationEmpty"] = empty
        return record

    def state(self):
        with database() as conn:
            events = {(r["provider"], r["id"]): r for r in conn.execute("SELECT * FROM activity")}
            preferences = {
                (r["provider"], r["id"]): r for r in conn.execute("SELECT * FROM preferences")
            }
        live_activity_error = None
        deletion_locks = set()
        try:
            runtime = history.bridge("local/activity")
            opened = {tuple(key) for key in runtime["open"]}
            choices = set(runtime["codexChoices"])
            deletion_locks = {("codex", uid) for uid in runtime.get("codexDeletionLocks", [])}
            claude_live = {record["sessionId"]: record for record in runtime.get("claudeSessions", [])}
            # None means the bridge could not list them, which is not the same as having none.
            terminals = runtime.get("terminals", [])
            memory = {(provider, session_id): used for provider, session_id, used in runtime.get("memory", [])}
        except (OSError, ValueError, RuntimeError) as error:
            live_activity_error = error
            opened = {key for key, record in events.items() if record["open"]}
            choices = set()
            claude_live = {}
            terminals = None
            memory = {}
        return events, preferences, opened, choices, claude_live, deletion_locks, terminals, live_activity_error, memory

    def reply(self, row, event):
        key = (row["provider"], row["id"])
        version = (row["updated"], event["reply"] if event else 0)
        cached = self.reply_cache.get(key)
        if cached and cached[0] == version:
            return cached[1]
        try:
            reply = history.latest_reply(*key)
        except (FileNotFoundError, RuntimeError, OSError, ValueError):
            # A completion hook can arrive just before the history is flushed.
            return (f"event:{version[1]}" if version[1] else None, None)
        if reply[0] is not None:
            if (cached and cached[1][0] == reply[0] and cached[0][1] < version[1]
                    and time.time_ns() - version[1] < 10_000_000_000):
                return f"event:{version[1]}", None
            self.reply_cache[key] = (version, reply)
            return reply
        return (f"event:{version[1]}" if version[1] else None, None)

    def retain_replies(self, provider, records, events):
        now = time.monotonic()
        pending = {}
        for session_id, row in records.items():
            event = events.get((provider, session_id))
            if session_id not in self.histories[provider] and event and event["reply"]:
                pending[session_id] = (row, event["reply"], now + REPLY_SYNC_GRACE_SECONDS)
        # A closed session can leave the live list before the history list sees its reply.
        for session_id, entry in self.pending_replies[provider].items():
            row, reply_at, expires_at = entry
            event = events.get((provider, session_id))
            if session_id not in records and now < expires_at and event and event["reply"] == reply_at:
                records[session_id] = {**row, "nativeActive": False}
                pending[session_id] = entry
        self.pending_replies[provider] = pending

    @staticmethod
    def labels():
        labels = {}
        with database() as conn:
            for record in conn.execute("SELECT provider, id, label FROM session_labels"):
                labels.setdefault((record["provider"], record["id"]), set()).add(record["label"])
        return {key: [label for label in SESSION_LABELS if label in found] for key, found in labels.items()}

    def rows(self, force=False):
        codex_loaded, codex_loaded_error = self.loaded_codex.snapshot(force)
        with self.lock:
            self.sync(force)
            events, preferences, opened, choices, claude_live, deletion_locks, terminals, _, memory = self.state()
            if terminals is None:
                terminal_names = self.last_terminal_names
            else:
                terminal_names = self.last_terminal_names = {
                    tuple(item["session"]): item["name"] for item in terminals if item["session"]}
            terminal_memory = {item["name"]: item["memoryKb"] for item in terminals or []}
            labels = self.labels()
            rows = []
            for provider in PROVIDERS:
                records = self.histories[provider].copy()
                if provider == "codex":
                    for session_id, row in codex_loaded.items():
                        records.setdefault(session_id, row)
                else:
                    for session_id, live in claude_live.items():
                        if session_id not in records:
                            records[session_id] = self.claude_live_row(live, events.get(("claude", session_id)))
                for key in opened:
                    if key[0] == provider and key[1] not in records and key in events:
                        event = events[key]
                        records[key[1]] = {
                            "id": key[1], "provider": provider, "title": "新しいセッション",
                            "project": event["cwd"] or "", "branch": None, "created": None, "updated": 0,
                            "nativeActive": False,
                        }
                self.retain_replies(provider, records, events)
                for key_id, row in records.items():
                    key = (provider, key_id)
                    history_available = key_id in self.histories[provider]
                    loaded_codex_row = codex_loaded.get(key_id) if provider == "codex" else None
                    loaded = loaded_codex_row is not None or (provider == "claude" and key_id in claude_live)
                    event = events.get(key)
                    pref = preferences.get(key)
                    phase = event["phase"] if event and key in opened else None
                    if provider == "codex" and key_id in choices and phase == "processing":
                        phase = "awaiting_choice"
                    reply_at = event["reply"] if event else 0
                    read_reply = pref["read_reply"] if pref else None
                    track_reply = reply_at > 0 or row["updated"] > self.created // 1_000_000 or read_reply
                    reply_id = None
                    if track_reply and not phase and history_available:
                        reply_id, reply_time = self.reply(row, event)
                        if reply_time and reply_time < self.created // 1_000_000 and not reply_at and not read_reply:
                            reply_id = None
                    if not reply_id and reply_at:
                        reply_id = f"event:{reply_at}"
                    # The history list and the loaded threads come from different Codex App Servers, so a turn
                    # running on either one counts.
                    native_active = row["nativeActive"] or bool(loaded_codex_row and loaded_codex_row["nativeActive"])
                    active = key in opened or native_active
                    # The status follows the CLI only. A running Claude Code process is open even before its hooks
                    # are recorded, while Codex keeps loaded threads after the CLI closes. Codex can also run a turn
                    # without hooks (such as a subagent), so its own active flag counts as processing.
                    cli_open = active or (provider == "claude" and key_id in claude_live)
                    status = phase or (
                        "processing" if native_active else
                        "idle" if cli_open else
                        "history_pending" if loaded and not history_available else "history_only"
                    )
                    conversation_empty = bool(row.get("conversationEmpty"))
                    if loaded_codex_row is not None and history_available:
                        conversation_empty = (
                            loaded_codex_row["conversationEmpty"] and loaded_codex_row["updated"] >= row["updated"]
                            and not (native_active or reply_id or read_reply)
                        )
                    rows.append({
                        **row, "status": status, "active": active, "replyId": reply_id,
                        "updated": max(row["updated"], event["changed"] // 1_000_000 if phase else 0),
                        "historyAvailable": history_available,
                        "deleteLocked": key in deletion_locks,
                        "conversationEmpty": conversation_empty and not (phase or reply_at),
                        "labels": labels.get(key, []),
                        "terminal": terminal_names.get(key),
                        "memoryKb": terminal_memory.get(terminal_names.get(key), memory.get(key)),
                    })
            # A terminal that no session row claims is still shown, so that it can be seen and ended: one that was
            # just started and is not matched yet, or one whose CLI failed and was kept on screen.
            claimed = {row["terminal"] for row in rows if row["terminal"]}
            for item in terminals or []:
                if item["name"] in claimed:
                    continue
                exited = item.get("exited") is not None
                rows.append({
                    "id": f"terminal:{item['name']}", "provider": item["provider"],
                    "title": "CLI は終了しました" if exited else "起動中の端末",
                    "project": item["cwd"], "branch": None, "created": item["created"], "updated": item["created"],
                    "nativeActive": False, "status": "terminal_exited" if exited else "terminal_starting",
                    "active": True, "replyId": None, "historyAvailable": False, "deleteLocked": False,
                    "conversationEmpty": False, "labels": [], "terminal": item["name"], "terminalOnly": True,
                    "memoryKb": item["memoryKb"],
                })
            rows.sort(key=lambda row: row["updated"], reverse=True)
            errors = self.errors.copy()
            if codex_loaded_error:
                errors["codex-unsaved"] = codex_loaded_error
            if history.subagent_error:
                errors["codex-subagents"] = history.subagent_error
            return {"sessions": rows, "errors": errors, "terminals": terminals,
                    "syncedAt": int(time.time() * 1000)}

    @staticmethod
    def claude_live_row(live, event):
        named = live.get("name") and live.get("nameSource") != "derived"
        started_at = live.get("startedAt")
        created = started_at if isinstance(started_at, int) else None
        return {
            "id": live["sessionId"], "provider": "claude",
            "title": live["name"] if named else "新しいセッション",
            "project": live.get("cwd") or "", "branch": None,
            "created": created, "updated": created or 0,
            "nativeActive": False,
            # Without a file, emptiness needs both the idle process and a quiet hook record.
            # A file written before the next history sync means a prompt may have been saved.
            "conversationEmpty": bool(
                live.get("status") == "idle" and event and not event["reply"] and not event["phase"]
                and not any(history.claude_transcripts(live["sessionId"]))
            ),
        }

    def lookup(self, provider, session_id):
        if provider not in PROVIDERS or not isinstance(session_id, str) or not 1 <= len(session_id) <= 200:
            raise ValueError("セッションの指定が不正です。")
        if provider in self.errors:
            raise Conflict(self.errors[provider])
        row = self.histories[provider].get(session_id)
        if row is None:
            raise FileNotFoundError("セッションが見つかりません。")
        return row

    def mark_read(self, row, item, event):
        key = (row["provider"], row["id"])
        reply_id, _ = self.reply(row, event)
        if not reply_id or reply_id.startswith("event:") or reply_id != item.get("replyId"):
            raise Conflict("新しい返信が届きました。もう一度確認してください。")
        with database() as conn:
            conn.execute("BEGIN IMMEDIATE")
            activity = conn.execute("SELECT reply FROM activity WHERE provider=? AND id=?", key).fetchone()
            if activity and (not event or activity["reply"] != event["reply"]):
                raise Conflict("新しい返信が届きました。もう一度確認してください。")
            conn.execute("""
                INSERT INTO preferences (provider,id,read_reply) VALUES (?,?,?)
                ON CONFLICT(provider,id) DO UPDATE SET read_reply=excluded.read_reply
            """, (*key, reply_id))

    def check_delete(self, item, row, events, opened, deletion_locks, side_ids=()):
        provider, session_id = item["provider"], item["id"]
        with database() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for target_id in (session_id, *side_ids):
                key = (provider, target_id)
                is_parent = target_id == session_id
                in_use = f"付随するスレッド（{target_id}）は使用中のため削除できません。"
                if key in deletion_locks:
                    raise Conflict("Codex がこのセッションまたは関連するサブエージェントを使用中のため削除できません。"
                                   if is_parent else in_use)
                activity = conn.execute("SELECT * FROM activity WHERE provider=? AND id=?", key).fetchone()
                newly_open = activity and activity["open"] and (
                    key not in events or activity["changed"] != events[key]["changed"])
                if key in opened or newly_open or (is_parent and row["nativeActive"]):
                    raise Conflict("CUI で開いているセッションです。" if is_parent else in_use)
            if item.get("updated") != row["updated"]:
                raise Conflict("履歴が更新されました。もう一度確認してください。")

    def recheck_codex_delete(self, item):
        session_id = item["id"]
        confirmed = item["savedSideChats"]
        side_chats = history.codex_saved_side_chats(session_id)
        current = {chat["id"]: chat["updated"] for chat in side_chats}
        changed = "削除対象の付随する会話が変わりました。もう一度確認してください。"
        if current != confirmed:
            raise Conflict(changed)
        if current:
            # Recheck together after the individual reads, which may span several RPCs.
            latest = history.codex_attached_threads(session_id)
            if {side_id: thread["updatedAt"] for side_id, thread in latest.items()} != confirmed:
                raise Conflict(changed)
            for side_id, thread in latest.items():
                if (thread.get("status") or {}).get("type") == "active":
                    raise Conflict(f"付随するスレッド（{side_id}）は使用中のため削除できません。")
        parent = history.codex_row(history.codex_read(session_id))
        if not flush_events():
            raise Conflict("セッション状態を同期中です。もう一度お試しください。")
        events, _, opened, _, _, deletion_locks, _, error, _ = self.state()
        if error is not None:
            raise Conflict("Codex の使用状態を確認できません。もう一度お試しください。")
        self.check_delete(item, parent, events, opened, deletion_locks, current)
        return tuple(current)

    def mutate(self, action, items, value, *, delete_before=None):
        with self.lock:
            if not flush_events():
                return [{**item, "ok": False, "error": "セッション状態を同期中です。もう一度お試しください。"}
                        for item in items]
            self.sync(force=True)
            events, _, opened, _, _, deletion_locks, _, _, _ = self.state()
            result = []
            for item in items:
                provider, session_id = item["provider"], item["id"]
                try:
                    row = self.lookup(provider, session_id)
                    key = (provider, session_id)
                    if action == "rename":
                        history.rename(*key, value)
                    elif action == "delete":
                        self.check_delete(item, row, events, opened, deletion_locks)
                        try:
                            side_ids = ()
                            if provider == "codex" and item.get("savedSideChats") is not None:
                                side_ids = self.recheck_codex_delete(item)
                            if delete_before is not None and time.time() >= delete_before:
                                raise Conflict("削除の受付期限を過ぎました。もう一度確認してください。")
                            history.delete(*key, saved_side_chat_ids=side_ids, delete_before=delete_before)
                        except RuntimeError as failure:
                            raise explain_delete_error(failure) from failure
                        removed = [(provider, thread_id) for thread_id in (session_id, *side_ids)]
                        with database() as conn:
                            conn.executemany("DELETE FROM activity WHERE provider=? AND id=?", removed)
                            conn.executemany("DELETE FROM preferences WHERE provider=? AND id=?", removed)
                            conn.executemany("DELETE FROM session_labels WHERE provider=? AND id=?", removed)
                            if provider == "codex":
                                conn.executemany("DELETE FROM codex_rollouts WHERE id=?",
                                                 [(thread_id,) for _, thread_id in removed])
                    elif action == "read":
                        self.mark_read(row, item, events.get(key))
                    elif action == "label":
                        with database() as conn:
                            conn.execute("DELETE FROM session_labels WHERE provider=? AND id=?", key)
                            conn.executemany(
                                "INSERT INTO session_labels (provider,id,label) VALUES (?,?,?)",
                                [(*key, label) for label in value],
                            )
                    result.append({"provider": provider, "id": session_id, "ok": True})
                except (Conflict, RuntimeError, ValueError, OSError, sqlite3.Error) as error:
                    result.append({"provider": provider, "id": session_id, "ok": False, "error": error_detail(error)})
            self.sync(force=True)
            return result


class Application:
    title = "セッションダッシュボード"
    def __init__(self):
        self.dashboard = Dashboard()
        self.rate_limits = RateLimits()
        threading.Thread(target=maintenance.run, args=(self.dashboard.lock,), daemon=True).start()

    def get(self, request, path, query):
        params = parse_qs(query)
        if path == "/api/sessions":
            try:
                rows = self.dashboard.rows(params.get("refresh") == ["1"])
            except Exception as error:
                logging.exception("Dashboard history request failed")
                return request.respond(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": error_detail(error)})
            return request.respond(HTTPStatus.OK, rows)
        if path in {"/api/user-message", "/api/user-messages"}:
            return self.user_message(request, params, multiple=path == "/api/user-messages")
        if path == "/api/delete-preview":
            return self.delete_preview(request, params.get("id", [""])[0])
        if path == "/api/rate-limits":
            limits = self.rate_limits.read(params.get("refresh") == ["1"])
            return request.respond(HTTPStatus.OK, limits)
        return request.not_found()

    def delete_preview(self, request, session_id):
        try:
            with self.dashboard.lock:
                self.dashboard.sync()
                self.dashboard.lookup("codex", session_id)
            side_chats = history.codex_saved_side_chats(session_id)
        except ValueError as error:
            return request.respond(HTTPStatus.BAD_REQUEST, {"error": error_detail(error)})
        except FileNotFoundError as error:
            return request.respond(HTTPStatus.NOT_FOUND, {"error": error_detail(error)})
        except (Conflict, OSError, RuntimeError) as error:
            return request.respond(HTTPStatus.CONFLICT, {"error": error_detail(error)})
        return request.respond(HTTPStatus.OK, {"savedSideChats": side_chats})

    def user_message(self, request, params, multiple=False):
        provider = params.get("provider", [""])[0]
        session_id = params.get("id", [""])[0]
        try:
            with self.dashboard.lock:
                self.dashboard.sync()
                self.dashboard.lookup(provider, session_id)
            if multiple:
                messages = history.recent_user_messages(provider, session_id, limit=3)
                full = params.get("full") == ["1"]
                data = {"messages": [{"id": key, "text": text if full else message_preview(text)}
                                     for key, text in messages]}
            else:
                message_id = params.get("messageId", [None])[0]
                if message_id is None:
                    text = history.latest_user_message(provider, session_id)
                else:
                    text = history.user_message_by_id(provider, session_id, message_id)
                    if text is None:
                        raise FileNotFoundError("指定したメッセージが見つかりません。")
                if text is not None and params.get("preview") == ["1"]:
                    text = message_preview(text)
                data = {"text": text}
        except ValueError as error:
            return request.respond(HTTPStatus.BAD_REQUEST, {"error": error_detail(error)})
        except FileNotFoundError as error:
            return request.respond(HTTPStatus.NOT_FOUND, {"error": error_detail(error)})
        except (Conflict, OSError, RuntimeError) as error:
            return request.respond(HTTPStatus.SERVICE_UNAVAILABLE, {"error": error_detail(error)})
        except Exception as error:
            logging.exception("Dashboard message request failed")
            return request.respond(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": error_detail(error)})
        return request.respond(HTTPStatus.OK, data)

    def post(self, request, path):
        if path != "/api/actions":
            return request.not_found()
        try:
            payload = read_payload(request)
            action, items = payload["action"], payload["items"]
            if not isinstance(action, str) or action not in SESSION_ACTIONS:
                raise ValueError("未対応のセッション操作です。")
            if not isinstance(items, list) or not 1 <= len(items) <= 100:
                raise ValueError("対象を 1〜100 件指定してください。")
            if action != "delete" and len(items) != 1:
                raise ValueError("一括操作できるのは削除です。")
            if any(not isinstance(i.get("provider"), str) or not isinstance(i.get("id"), str) for i in items):
                raise ValueError("製品とセッション ID を指定してください。")
            value = payload.get("value")
            delete_before = payload.get("deleteBefore") if action == "delete" else None
            if delete_before is not None and (
                type(delete_before) not in (int, float) or not 0 < delete_before < float("inf")
            ):
                raise ValueError("削除の受付期限が不正です。")
            if action == "rename" and (
                not isinstance(value, str) or not 1 <= len(value.strip()) <= 200 or
                any(ord(character) < 32 for character in value)
            ):
                raise ValueError("名前は 1〜200 文字で指定してください。")
            if action == "label" and (
                not isinstance(value, list) or len(set(value)) != len(value) or
                any(label not in SESSION_LABELS for label in value)
            ):
                raise ValueError("ラベルの指定が不正です。")
        except Forbidden:
            return request.respond(HTTPStatus.FORBIDDEN, {"error": "この操作はローカル画面から実行してください。"})
        except (ValueError, AttributeError, KeyError, TypeError) as error:
            return request.respond(HTTPStatus.BAD_REQUEST, {"error": error_detail(error)})
        try:
            results = self.dashboard.mutate(action, items, value, delete_before=delete_before)
        except Exception as error:
            logging.exception("Dashboard action request failed")
            return request.respond(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": error_detail(error)})
        return request.respond(HTTPStatus.OK, {"results": results})

