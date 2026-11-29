"""Local web application. Model inference is outside this server's interface."""
from http import HTTPStatus
import json
import logging
import sqlite3
import threading
import time
from urllib.parse import parse_qs

from . import history, maintenance
from .events import flush_events
from .state import ROOT, database

PROVIDERS = ("claude", "codex")
DAY_MS = 86_400_000
SESSION_ACTIONS = {"read", "rename", "delete", "archive", "restore"}
RATE_LIMIT_POLL_SECONDS = 120


class Conflict(Exception):
    pass


def error_detail(error):
    name = type(error).__name__
    code = getattr(error, "sqlite_errorcode", None)
    if code is not None:
        name += f" [{error.sqlite_errorname} ({code})]"
    return f"{name}: {error}" if str(error) else name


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


class Dashboard:
    def __init__(self):
        self.lock = threading.RLock()
        self.histories = {provider: {} for provider in PROVIDERS}
        self.errors = {}
        self.last_sync = 0
        self.reply_cache = {}
        with database() as conn:
            conn.execute("INSERT OR IGNORE INTO dashboard VALUES ('created',?)", (time.time_ns(),))
            self.created = conn.execute("SELECT value FROM dashboard WHERE key='created'").fetchone()[0]

    def sync(self, force=False):
        if not force and time.monotonic() - self.last_sync < 10:
            return
        for provider in PROVIDERS:
            try:
                records = history.list_sessions(provider)
                self.histories[provider] = {record["id"]: record for record in records}
                self.errors.pop(provider, None)
            except Exception as error:
                logging.warning("%s history: %s", provider, type(error).__name__)
                self.errors[provider] = error_detail(error)
        self.last_sync = time.monotonic()
        self.reply_cache = {
            key: value for key, value in self.reply_cache.items() if key[1] in self.histories[key[0]]
        }

    def state(self):
        with database() as conn:
            events = {(r["provider"], r["id"]): r for r in conn.execute("SELECT * FROM activity")}
            preferences = {
                (r["provider"], r["id"]): r for r in conn.execute("SELECT * FROM preferences")
            }
        try:
            runtime = history.bridge("local/activity")
            opened = {tuple(key) for key in runtime["open"]}
            choices = set(runtime["codexChoices"])
        except (OSError, ValueError, RuntimeError):
            opened = {key for key, record in events.items() if record["open"]}
            choices = set()
        return events, preferences, opened, choices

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

    def rows(self, force=False):
        with self.lock:
            self.sync(force)
            events, preferences, opened, choices = self.state()
            rows = []
            for provider in PROVIDERS:
                records = self.histories[provider].copy()
                for key in opened:
                    if key[0] == provider and key[1] not in records and key in events:
                        event = events[key]
                        records[key[1]] = {
                            "id": key[1], "provider": provider, "title": "新しいセッション",
                            "project": event["cwd"] or "", "branch": None, "updated": 0,
                            "nativeArchive": False, "nativeActive": False,
                        }
                for key_id, row in records.items():
                    key = (provider, key_id)
                    event = events.get(key)
                    pref = preferences.get(key)
                    phase = event["phase"] if event and key in opened else None
                    if provider == "codex" and key_id in choices and phase == "processing":
                        phase = "awaiting_choice"
                    reply_at = event["reply"] if event else 0
                    archived_until = pref["archived_until"] if pref else None
                    archived = archived_until is not None or row["nativeArchive"]
                    read_reply = pref["read_reply"] if pref else None
                    track_reply = reply_at > 0 or row["updated"] > self.created // 1_000_000 or read_reply
                    reply_id = None
                    if track_reply and not phase and key_id in self.histories[provider] and not archived:
                        reply_id, reply_time = self.reply(row, event)
                        if reply_time and reply_time < self.created // 1_000_000 and not reply_at and not read_reply:
                            reply_id = None
                    if not reply_id and reply_at:
                        reply_id = f"event:{reply_at}"
                    status = phase or (
                        "archived" if archived else
                        "read" if reply_id and reply_id == read_reply else
                        "unread" if reply_id else "history_only"
                    )
                    active = key in opened or row["nativeActive"]
                    rows.append({
                        **row, "status": status, "active": active, "replyId": reply_id,
                        "archived": archived, "archivedUntil": archived_until,
                        "updated": max(row["updated"], event["changed"] // 1_000_000 if phase else 0),
                        "historyAvailable": key_id in self.histories[provider],
                    })
            rows.sort(key=lambda row: row["updated"], reverse=True)
            return {"sessions": rows, "errors": self.errors.copy(),
                    "syncedAt": int(time.time() * 1000)}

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

    def mutate(self, action, items, value):
        with self.lock:
            if not flush_events():
                return [{**item, "ok": False, "error": "セッション状態を同期中です。もう一度お試しください。"}
                        for item in items]
            self.sync(force=True)
            events, _, opened, _ = self.state()
            result = []
            for item in items:
                provider, session_id = item["provider"], item["id"]
                try:
                    row = self.lookup(provider, session_id)
                    key = (provider, session_id)
                    if action == "rename":
                        history.rename(*key, value)
                    elif action == "delete":
                        now = time.time_ns() // 1_000_000
                        with database() as conn:
                            conn.execute("BEGIN IMMEDIATE")
                            activity = conn.execute(
                                "SELECT * FROM activity WHERE provider=? AND id=?", key
                            ).fetchone()
                            prefs = conn.execute(
                                "SELECT archived_until FROM preferences WHERE provider=? AND id=?", key
                            ).fetchone()
                            if (key in opened or row["nativeActive"] or
                                (activity and activity["open"] and
                                 (key not in events or activity["changed"] != events[key]["changed"]))):
                                raise Conflict("CUI で開いているセッションです。")
                            if prefs and (prefs["archived_until"] or 0) > now:
                                raise Conflict("アーカイブの保存期限内です。")
                            if item.get("updated") != row["updated"]:
                                raise Conflict("履歴が更新されました。もう一度確認してください。")
                        history.delete(*key)
                        with database() as conn:
                            conn.execute("DELETE FROM activity WHERE provider=? AND id=?", key)
                            conn.execute("DELETE FROM preferences WHERE provider=? AND id=?", key)
                            if provider == "codex":
                                conn.execute("DELETE FROM codex_rollouts WHERE id=?", (session_id,))
                    elif action == "read":
                        self.mark_read(row, item, events.get(key))
                    elif action in {"archive", "restore"}:
                        if action == "restore" and row["nativeArchive"]:
                            history.bridge("thread/unarchive", threadId=session_id)
                        if action == "archive":
                            event = events.get(key)
                            if row["nativeActive"] or (key in opened and event and event["phase"]):
                                raise Conflict("処理が終わったあとでアーカイブできます。")
                            if key in opened and (event is None or not event["open"]):
                                raise Conflict("CUI で開いているセッションの状態を確認できません。")
                        deadline = time.time_ns() // 1_000_000 + value * DAY_MS if action == "archive" else None
                        with database() as conn:
                            conn.execute("""
                                INSERT INTO preferences (provider,id,archived_until) VALUES (?,?,?)
                                ON CONFLICT(provider,id) DO UPDATE SET archived_until=excluded.archived_until
                            """, (*key, deadline))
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
        if path == "/api/rate-limits":
            limits = self.rate_limits.read(params.get("refresh") == ["1"])
            return request.respond(HTTPStatus.OK, limits)
        return request.not_found()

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
        if request.headers.get("Content-Type") != "application/json":
            return request.respond(HTTPStatus.FORBIDDEN, {"error": "この操作はローカル画面から実行してください。"})
        try:
            length = int(request.headers.get("Content-Length", 0))
            if not 0 < length <= 131_072:
                raise ValueError("リクエスト本文は 1〜131072 バイトで指定してください。")
            payload = json.loads(request.rfile.read(length))
            action, items = payload["action"], payload["items"]
            if not isinstance(action, str) or action not in SESSION_ACTIONS:
                raise ValueError("未対応のセッション操作です。")
            if not isinstance(items, list) or not 1 <= len(items) <= 100:
                raise ValueError("対象を 1〜100 件指定してください。")
            if action != "delete" and len(items) != 1:
                raise ValueError("一括操作できるのは削除だけです。")
            if any(not isinstance(i.get("provider"), str) or not isinstance(i.get("id"), str) for i in items):
                raise ValueError("製品とセッション ID を指定してください。")
            value = payload.get("value")
            if action == "rename" and (
                not isinstance(value, str) or not 1 <= len(value.strip()) <= 200 or
                any(ord(character) < 32 for character in value)
            ):
                raise ValueError("名前は 1〜200 文字で指定してください。")
            if action == "archive" and (type(value) is not int or not 1 <= value <= 3650):
                raise ValueError("保護期間は 1〜3650 日で指定してください。")
        except (ValueError, AttributeError, KeyError, TypeError) as error:
            return request.respond(HTTPStatus.BAD_REQUEST, {"error": error_detail(error)})
        try:
            results = self.dashboard.mutate(action, items, value)
        except Exception as error:
            logging.exception("Dashboard action request failed")
            return request.respond(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": error_detail(error)})
        return request.respond(HTTPStatus.OK, {"results": results})

