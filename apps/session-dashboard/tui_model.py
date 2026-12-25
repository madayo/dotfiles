"""What the terminal UI shows and allows, ported from web/app.js. Keep the two in step.

Everything here works on the rows of /api/sessions and takes the current time as an argument; nothing draws.
"""
from dataclasses import dataclass, field
from datetime import datetime
import math

HOUR = 3_600_000
DAY = 24 * HOUR
BATCH_LIMIT = 100
STALE_IDLE_MS = 2 * HOUR
DEFAULT_DAYS = 30
PROVIDERS = {"claude": "Claude Code", "codex": "Codex"}
PLACES = {"browser": "起動中(ブラウザ)", "cli": "起動中(CLI)", "stopped": "未起動"}
# status: (icon, name, category, description)
STATUSES = {
    "processing": ("◷", "処理中", "waiting", "AI が応答を作成中、または処理の完了を待っています。"),
    "permission": ("🔒", "承認待ち", "cli", "CUI で実行を承認または拒否してください。"),
    "awaiting_choice": ("☷", "選択待ち", "cli", "CUI で選択または回答してください。"),
    "idle": ("❯", "入力待ち", "idle", "AI の応答が終わり、CUI で次の指示を待っています。"),
    "history_only": ("▤", "未起動", "history", "CLI で起動していないセッションです。ローカル履歴から確認できます。"),
    "terminal_starting": ("◷", "起動中", "waiting",
                          "端末で起動しています。セッションの情報を取得できるまで、少しお待ちください。"),
    "terminal_exited": ("■", "終了済み", "cli", "端末の CLI が終了しました。出力を確認して、端末を終了してください。"),
    "history_pending": ("▤", "履歴未保存", "history",
                        "CUI で開いていないセッションで、会話履歴はまだ保存されていません。"
                        "保存されると履歴の操作が使えます。"),
}
CATEGORIES = {"waiting": ("青", "処理中"), "cli": ("赤", "CUI 対応"), "idle": ("琥珀色", "入力待ち"),
              "history": ("灰色", "未起動")}
# The order is the display order, and the keys must match SESSION_LABELS of app.py.
LABELS = {
    "delete_planned": ("🗑️", "削除予定", "もう使わないセッションです。整理のときに削除します。"),
    "release_waiting": ("⭐", "リリース待ち", "マージ済みで、デプロイやリリースを待っています。"),
    "reply_waiting": ("💬", "返信待ち", "レビュアーや依頼者など、人からの返事を待っています。"),
    "order_waiting": ("⏳", "順序待ち", "先に片付ける別の作業が終わるまで止めています。"),
    "needs_decision": ("🤔", "要判断", "AI が方針の承認や質問への回答を待っていて、自分が決めないと進みません。"),
    "needs_check": ("🧪", "要動作確認", "実装は済んでいて、自分の手で動作を確かめる必要があります。"),
    "archive": ("📦", "アーカイブ", "作業は終わっていて、見返すために残しています。"),
}
GROUPINGS = {"": "なし", "elapsed": "経過日数", "folder": "フォルダ"}
RUNNING = {"processing", "permission", "awaiting_choice", "idle", "terminal_starting", "terminal_exited"}
BUSY = {"processing", "permission", "awaiting_choice"}
ATTENTION = {"permission": 0, "awaiting_choice": 0, "terminal_exited": 0, "processing": 1,
             "terminal_starting": 1, "idle": 2}
# (lower bound of the used percentage, level, color name), from the highest
USAGE_LEVELS = ((80, "high", "赤"), (50, "medium", "琥珀色"), (20, "green", "緑"), (0, "low", "淡い緑"))


@dataclass
class Filters:
    query: str = ""
    providers: set = field(default_factory=lambda: set(PROVIDERS))
    places: set = field(default_factory=lambda: set(PLACES))
    labels: set = field(default_factory=lambda: set(LABELS))
    days: int = DEFAULT_DAYS


def key_for(row):
    return row["provider"], row["id"]


def place_for(row):
    if row.get("terminal"):
        return "browser"
    return "cli" if row["status"] in RUNNING else "stopped"


def is_cleanup_candidate(row, days, now):
    return bool(1 <= days <= 3650 and row.get("historyAvailable") and not row.get("active")
                and row.get("updated", 0) > 0 and row["updated"] < now - days * DAY)


def visible(rows, filters, cleaning, now):
    """Filter and order the rows. Within one rank they keep the server's newest-first order."""
    query = filters.query.strip().lower()

    def matches(row):
        if row["provider"] not in filters.providers:
            return False
        if query and not any(query in str(row.get(name) or "").lower()
                             for name in ("title", "project", "branch", "id")):
            return False
        # A row without labels is shown only while every label is checked.
        if row["labels"]:
            if not any(label in filters.labels for label in row["labels"]):
                return False
        elif len(filters.labels) < len(LABELS):
            return False
        if cleaning:
            return is_cleanup_candidate(row, filters.days, now)
        return place_for(row) in filters.places

    found = [row for row in rows if matches(row)]
    if not cleaning:
        found.sort(key=lambda row: ATTENTION.get(row["status"], 3))
    return found


def calendar_day(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000).date().toordinal()


def grouped(rows, grouping, now):
    """Return [(name, rows)], or [(None, rows)] without grouping. The newest group comes first."""
    if not grouping:
        return [(None, rows)]
    groups = {}
    for row in rows:
        name = "最終更新日不明"
        if grouping == "folder":
            name = row.get("project") or "フォルダ不明"
        elif row.get("updated"):
            elapsed = max(0, calendar_day(now) - calendar_day(row["updated"]))
            name = f"{elapsed}日前" if elapsed else "今日"
        groups.setdefault(name, []).append(row)
    return sorted(groups.items(), key=lambda item: -max(row.get("updated") or 0 for row in item[1]))


def can(action, row, cleaning=False):
    """Whether a row allows an action, as the browser enables its buttons."""
    if cleaning:
        return False
    history = bool(row.get("historyAvailable"))
    if action == "terminal":
        return bool(row.get("terminal")) or (history and not row.get("active"))
    if action == "stop":
        return bool(row.get("terminal"))
    if action in ("label", "rename"):
        return history
    if action == "delete":
        return history and not row.get("deleteLocked") and not row.get("active")
    raise ValueError(action)


def deletable(rows):
    return [row for row in rows if not row.get("deleteLocked")]


def is_stale(row, now):
    return row["status"] == "idle" and row.get("updated", 0) > 0 and now - row["updated"] >= STALE_IDLE_MS


def format_memory(kib):
    mib = kib / 1024
    return f"{mib / 1024:.1f} GB" if mib >= 1024 else f"{int(mib + 0.5)} MB"


def format_date(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000).strftime("%Y/%m/%d %H:%M") if milliseconds else "—"


def elapsed_days(row, now):
    return max(0, calendar_day(now) - calendar_day(row["created"])) if row.get("created") else None


def remaining_percent(used):
    # Count in tenths so that the remainder is never shown larger than it is.
    return max(0, 1000 - math.ceil(used * 10)) / 10


def usage_level(used):
    return next(level for lower, level, _ in USAGE_LEVELS if used >= lower)


def remaining_time(milliseconds):
    hours = int(milliseconds // HOUR)
    if not hours:
        return "あと1時間未満"
    days, rest = divmod(hours, 24)
    return "あと" + (f"{days}日" if days else "") + (f"{rest}時間" if rest else "")


def usage_window(window, now):
    """Describe one rate limit window; `reset` is in milliseconds, `percent` is what is left."""
    used = (window or {}).get("usedPercent")
    resets = (window or {}).get("resetsAt")
    reset = resets * 1000 if isinstance(resets, (int, float)) and resets > 0 else None
    expired = reset is not None and reset <= now
    available = isinstance(used, (int, float)) and used >= 0 and not expired
    return {
        "state": "expired" if expired else "available" if available else "unknown",
        "used": used if available else None,
        "percent": remaining_percent(used) if available else None,
        "level": usage_level(used) if available else None,
        "reset": reset,
        "countdown": remaining_time(reset - now) if reset is not None and not expired else None,
    }
