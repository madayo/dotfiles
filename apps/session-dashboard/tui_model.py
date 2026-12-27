"""What the terminal UI shows and allows, ported from web/app.js. Keep the two in step.

Everything here works on the rows of /api/sessions and takes the current time as an argument; nothing draws.
"""
from dataclasses import dataclass, field
from datetime import datetime
import math

HOUR = 3_600_000
DAY = 24 * HOUR
STALE_IDLE_MS = 2 * HOUR
PROVIDERS = {"claude": "Claude Code", "codex": "Codex"}
PLACES = {"browser": "起動中(ダッシュボード)", "cli": "起動中(CLI)", "stopped": "未起動"}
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
CATEGORIES = {"waiting": ("淡い青", "処理中"), "cli": ("赤", "CUI 対応"), "idle": ("琥珀色", "入力待ち"),
              "history": ("灰色", "未起動")}
# The order is the display order, and the keys must match SESSION_LABELS of app.py.
LABELS = {
    "delete_planned": ("🗑️", "削除予定", "もう使わないセッションです。あとで削除します。"),
    "release_waiting": ("⭐", "リリース待ち", "マージ済みで、デプロイやリリースを待っています。"),
    "reply_waiting": ("💬", "返信待ち", "レビュアーや依頼者など、人からの返事を待っています。"),
    "order_waiting": ("⏳", "順序待ち", "先に片付ける別の作業が終わるまで止めています。"),
    "needs_decision": ("🤔", "要判断", "AI が方針の承認や質問への回答を待っていて、自分が決めないと進みません。"),
    "needs_check": ("🧪", "要動作確認", "実装は済んでいて、自分の手で動作を確かめる必要があります。"),
    "archive": ("📦", "アーカイブ", "作業は終わっていて、見返すために残しています。"),
}
# Review subagents of Codex are left out of the list unless they are asked for.
KINDS = {"subagents": "サブエージェントを含める"}
# The keys must match the option values of #sort in web/index.html. "" is the default order.
SORTS = {"": "状態順", "created": "作成日の新しい順", "updated": "最終更新の新しい順",
         "created_asc": "作成日の古い順"}
RUNNING = {"processing", "permission", "awaiting_choice", "idle", "terminal_starting", "terminal_exited"}
BUSY = {"processing", "permission", "awaiting_choice"}
ATTENTION = {"permission": 0, "awaiting_choice": 0, "terminal_exited": 0, "processing": 1,
             "terminal_starting": 1, "idle": 2}


@dataclass
class Filters:
    query: str = ""
    providers: set = field(default_factory=lambda: set(PROVIDERS))
    places: set = field(default_factory=lambda: set(PLACES))
    labels: set = field(default_factory=lambda: set(LABELS))
    kinds: set = field(default_factory=set)


def key_for(row):
    return row["provider"], row["id"]


def place_for(row):
    if row.get("terminal"):
        return "browser"
    return "cli" if row["status"] in RUNNING else "stopped"


def started_at(row):
    """When the session began; its last update stands in while the creation time is unknown. 0 means unknown."""
    return row.get("created") or row.get("updated") or 0


def sorted_rows(rows, sort):
    """Order the rows. Rows that tie keep the server's newest-first order, and rows without a time come last."""
    if sort == "created":
        return sorted(rows, key=started_at, reverse=True)
    if sort == "created_asc":
        return sorted(rows, key=lambda row: (not started_at(row), started_at(row)))
    if sort == "updated":
        return sorted(rows, key=lambda row: row.get("updated") or 0, reverse=True)
    return sorted(rows, key=lambda row: ATTENTION.get(row["status"], 3))


def visible(rows, filters, sort=""):
    """Filter and order the rows. By default they follow their status, then the server's newest-first order."""
    query = filters.query.strip().lower()

    def matches(row):
        if row["provider"] not in filters.providers:
            return False
        if row.get("subagent") and "subagents" not in filters.kinds:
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
        return place_for(row) in filters.places

    return sorted_rows([row for row in rows if matches(row)], sort)


def calendar_day(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000).date().toordinal()


def can(action, row):
    """Whether a row allows an action, as the browser enables its buttons."""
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


# Only the terminal UI cleans up old subagents; the browser has no counterpart of this.
SUBAGENT_KEEP_DAYS = 45


def old_subagents(rows, now):
    """Subagent rows that were last updated at least SUBAGENT_KEEP_DAYS ago and may be deleted.

    A row without a date is kept, because its age is unknown. Whether the list shows subagents does not matter.
    """
    limit = now - SUBAGENT_KEEP_DAYS * DAY
    return [row for row in rows
            if row.get("subagent") and 0 < row.get("updated", 0) <= limit and can("delete", row)]


def is_stale(row, now):
    return row["status"] == "idle" and row.get("updated", 0) > 0 and now - row["updated"] >= STALE_IDLE_MS


def format_memory(kib):
    mib = kib / 1024
    return f"{mib / 1024:.1f} GB" if mib >= 1024 else f"{int(mib + 0.5)} MB"


def format_date(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000).strftime("%Y/%m/%d %H:%M") if milliseconds else "—"


def elapsed_days(row, now):
    return max(0, calendar_day(now) - calendar_day(row["created"])) if row.get("created") else None
