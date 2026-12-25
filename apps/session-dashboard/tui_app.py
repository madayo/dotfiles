"""The session list of the terminal UI. It has the browser's features; the rules are in tui_model.py."""
import asyncio
import json
import os
from pathlib import Path
import sys
import time

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

import tui
import tui_client
import tui_model as model
from tui_screens import (LABEL_MARKS, Confirm, Errors, FilterEditor, LabelEditor, Launch, Prompt, Reader)

SESSION_REFRESH_SECONDS = 2
USAGE_REFRESH_SECONDS = 15
USAGE_STYLES = {"low": "green", "green": "green", "medium": "yellow", "high": "red"}
STATUS_STYLES = {"waiting": "blue", "cli": "red", "idle": "yellow", "history": "bright_black"}
BAR_WIDTH = 8
KEYS = """\
一覧
  Enter     開く・再開（整理の画面では選択）
  n         新規起動
  d         右の端末の表示を閉じる（セッションは動き続ける）
  x / X     端末を終了 / 表示中の端末をまとめて終了
  t / e     ラベル編集 / 名前変更
  Delete    削除（整理の画面では、選択した履歴を削除）
  m         直近のユーザーメッセージ
  ↑↓ Home End PageUp PageDown  移動

絞り込みと表示
  f         検索（Enter か Esc で一覧に戻る）
  o         製品・起動場所・ラベルの絞り込み
  a / c     ラベルを全選択 / 全解除
  g         グループ化（なし・経過日数・フォルダ）
  r         検索条件をリセット
  u         今すぐ更新

セッションの整理
  s         整理の画面を開く・戻る
  Space / * 選択 / すべて選択（最大100件）
  =         「最終更新から何日より古い」を変更

その他
  !         エラー
  ?         この説明
  F12       一覧と端末の切り替え
  F10       いまの側を最大化・元に戻す
  q         画面を閉じる（セッションは動き続ける）
"""


def help_text():
    lines = [KEYS, "状態"]
    for category, (color, name) in model.CATEGORIES.items():
        lines.append(f"  {color}: {name}")
        lines += [f"    {icon} {label}  {note}" for icon, label, group, note in model.STATUSES.values()
                  if group == category]
    lines += ["", "行の印", "  ● このダッシュボードの端末  ○ ほかの端末（CUI）で起動中",
              "  放置: 入力待ちが2時間以上  削除ロック: Codex が使用中で削除できない",
              "  二重起動: 同じ Claude Code のセッションが2つ以上起動中（Codex は検知しません）",
              "", "ラベル"]
    lines += [f"  {LABEL_MARKS[key]} {name}  {note}" for key, (_, name, note) in model.LABELS.items()]
    lines += ["", "利用枠の色（使用率）", "  緑: 50%未満（20%未満は薄い緑）  黄: 50%以上80%未満  赤: 80%以上"]
    return "\n".join(lines)


class Settings:
    """What the browser keeps in its storage: the grouping and the last directory."""

    def __init__(self, path):
        self.path = path
        try:
            self.values = dict(json.loads(path.read_text()))
        except (OSError, ValueError, TypeError):
            self.values = {}

    def get(self, key, default=""):
        value = self.values.get(key, default)
        return value if isinstance(value, str) else default

    def set(self, key, value):
        self.values[key] = value
        try:
            self.path.write_text(json.dumps(self.values))
        except OSError:
            pass


class Dashboard(App):
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    Screen { background: #000000; }
    Screen #sessions, Screen #search, Screen #detail { background: #000000; }
    /* The keyboard is on the other side of the window. */
    Screen.away, Screen.away #sessions, Screen.away #search, Screen.away #detail { background: #303030; }
    Screen.away #usage, Screen.away #search, Screen.away #summary, Screen.away #banner,
    Screen.away #sessions, Screen.away #detail-text { text-opacity: 40%; }
    #usage { height: auto; }
    #search { height: 1; border: none; padding: 0 1; }
    #summary, #banner { height: auto; }
    #banner { background: $error; }
    #sessions { height: 1fr; border: none; padding: 0; text-wrap: nowrap; text-overflow: ellipsis; }
    #detail { height: 11; border-top: solid $accent; }
    """
    BINDINGS = [
        Binding("n", "new", "新規"), Binding("d", "detach", "右を閉じる"),
        Binding("x", "stop", "終了"), Binding("X", "stop_visible", "まとめて終了"),
        Binding("t", "label", "ラベル"), Binding("e", "rename", "名前変更"), Binding("delete", "delete", "削除"),
        Binding("m", "messages", "メッセージ"),
        Binding("f", "search", "検索"), Binding("o", "filters", "絞り込み"),
        Binding("a", "labels(True)", "全選択"), Binding("c", "labels(False)", "全解除"),
        Binding("g", "grouping", "グループ"), Binding("r", "reset", "リセット"), Binding("u", "refresh", "更新"),
        Binding("s", "cleanup", "整理"), Binding("space", "toggle_selected", "選択"),
        Binding("asterisk", "select_all", "すべて選択"), Binding("equals_sign", "days", "日数"),
        Binding("exclamation_mark", "errors", "エラー"), Binding("question_mark", "help", "説明"),
        Binding("escape", "to_list", "一覧へ"), Binding("q", "quit", "閉じる"),
    ]

    def __init__(self, client, host, settings, clock=time.time):
        super().__init__()
        self.client, self.host, self.settings, self.clock = client, host, settings, clock
        self.filters = model.Filters()
        self.grouping = settings.get("grouping")
        if self.grouping not in model.GROUPINGS:
            self.grouping = ""
        self.cleaning = False
        self.rows, self.terminals, self.limits = [], [], {}
        self.selected, self.open_groups = set(), set()
        self.synced_at, self.loaded = None, False
        self.errors = {}
        self.sync_errors, self.usage_errors = {}, {}
        self.previews = {}
        self.duplicates = {}
        self.entries = {}
        self.signature = None
        self.loading = self.usage_loading = self.opening = False

    def now(self):
        return int(self.clock() * 1000)

    def compose(self) -> ComposeResult:
        yield Static(id="usage")
        yield Input(placeholder="f: タイトル・プロジェクトを検索", id="search")
        yield Static(id="summary")
        yield Static(id="banner")
        yield OptionList(id="sessions")
        with VerticalScroll(id="detail"):
            yield Static(id="detail-text")

    def on_mount(self):
        self.query_one("#banner").display = False
        self.query_one("#sessions").focus()
        self.refresh_sessions()
        self.refresh_usage()
        self.set_interval(SESSION_REFRESH_SECONDS, self.refresh_sessions)
        self.set_interval(USAGE_REFRESH_SECONDS, self.refresh_usage)

    def check_action(self, action, parameters):
        # The list's keys must not act behind an open dialog; Textual's own actions (such as Tab) still must.
        own = {binding.action.partition("(")[0] for binding in self.BINDINGS}
        return len(self.screen_stack) == 1 or action not in own

    # tmux reports when the keyboard moves between the two panes.
    def on_app_blur(self):
        self.screen_stack[0].add_class("away")

    def on_app_focus(self):
        self.screen_stack[0].remove_class("away")

    # ---- data ----

    def report(self, title, detail, reveal=False):
        key = (title, detail)
        fresh = key not in self.errors
        self.errors[key] = self.clock() if fresh or reveal else self.errors[key]
        self.draw_banner()
        if reveal and len(self.screen_stack) == 1:
            self.action_errors()

    def report_providers(self, errors, previous, activity, reveal):
        for provider, detail in errors.items():
            if reveal or previous.get(provider) != detail:
                if provider == "codex-unsaved":
                    title = "Codex の未保存セッションの取得"
                elif provider in model.PROVIDERS:
                    title = f"{model.PROVIDERS[provider]} の{activity}"
                else:
                    title = activity
                self.report(title, detail, reveal)
        return dict(errors)

    @work
    async def refresh_sessions(self, force=False, notify=False):
        if self.loading and not force:
            return
        while self.loading:
            await asyncio.sleep(0.25)
        self.loading = True
        try:
            data = await asyncio.to_thread(self.client.sessions, force)
            self.rows, self.synced_at, self.loaded = data["sessions"], data["syncedAt"], True
            # None means that the list of terminals is unknown, not that there are none.
            if isinstance(data.get("terminals"), list):
                self.terminals = data["terminals"]
            keys = {model.key_for(row) for row in self.rows}
            self.previews = {} if notify else {k: v for k, v in self.previews.items() if k in keys}
            self.sync_errors = self.report_providers(data["errors"], self.sync_errors, "履歴同期", notify)
            if notify and not self.sync_errors:
                self.notify("履歴を更新しました。")
        except tui_client.ApiError as error:
            self.synced_at = None
            self.sync_errors = self.report_providers(
                {"connection": str(error)}, self.sync_errors, "履歴同期", notify)
        finally:
            self.loading = False
        await self.check_duplicates()
        self.draw()

    async def check_duplicates(self):
        try:
            found = await asyncio.to_thread(self.host.duplicates)
        except Exception as error:
            self.report("二重起動の確認", str(error))
            return
        for session_id in found.keys() - self.duplicates.keys():
            title = next((row["title"] for row in self.rows if row["id"] == session_id), session_id)
            self.notify(f"「{title}」が二重に起動しています。片方を終了してください。",
                        severity="error", timeout=15, markup=False)
        self.duplicates = found
        self.draw_banner()

    def duplicated(self, row):
        return self.duplicates.get(row["id"], []) if row["provider"] == "claude" else []

    @work
    async def refresh_usage(self, force=False):
        if self.usage_loading and not force:
            return
        self.usage_loading = True
        try:
            self.limits = await asyncio.to_thread(self.client.rate_limits, force)
            self.usage_errors = self.report_providers(
                self.limits.get("errors", {}), self.usage_errors, "利用枠の取得", force)
        except tui_client.ApiError as error:
            self.usage_errors = self.report_providers(
                {"connection": str(error)}, self.usage_errors, "利用枠の取得", force)
        finally:
            self.usage_loading = False
        self.draw_usage()

    # ---- drawing ----

    def shown(self):
        return model.visible(self.rows, self.filters, self.cleaning, self.now())

    def draw_banner(self):
        for banner in self.query("#banner"):
            lines = []
            if self.duplicates:
                lines.append(f"二重起動 {len(self.duplicates)} 件（[二重起動] の行を確認）")
            if self.errors:
                lines.append(f"エラー {len(self.errors)} 件（! で表示）")
            banner.display = bool(lines)
            banner.update(Text("\n".join(lines)))

    def draw_usage(self):
        text, now = Text(), self.now()
        for provider, name in model.PROVIDERS.items():
            info = self.limits.get(provider) or {}
            windows = info.get("windows") or {}
            observed = max([info.get("observedAt") or 0] + [(w or {}).get("observedAt") or 0 for w in windows.values()])
            text.append(name, "bold")
            if observed:
                text.append(f"  最終取得 {time.strftime('%m/%d %H:%M', time.localtime(observed))}", "bright_black")
            if provider in self.usage_errors or "connection" in self.usage_errors:
                text.append("  取得エラー", "red")
            text.append("\n")
            for duration in ("5h", "1w"):
                window = model.usage_window(windows.get(duration), now)
                text.append(f" {duration} ")
                if window["state"] == "available":
                    style = USAGE_STYLES[window["level"]]
                    filled = round(min(100, window["used"]) / 100 * BAR_WIDTH)
                    text.append("█" * filled, style)
                    text.append("░" * (BAR_WIDTH - filled), "bright_black")
                    text.append(" 残り ")
                    text.append(f"{window['percent']:g}", f"bold {style}")
                    text.append("%")
                else:
                    text.append("更新待ち" if window["state"] == "expired" else "残り未取得")
                if window["reset"]:
                    stamp = time.strftime("%m/%d %H:%M", time.localtime(window["reset"] / 1000))
                    if window["countdown"]:
                        text.append(f"  {window['countdown']}（{stamp}）", "bright_black")
                    else:
                        text.append(f"  前回のリセット予定 {stamp}", "bright_black")
                text.append("\n")
        text.rstrip()
        self.query_one("#usage", Static).update(text)

    def row_text(self, row, now):
        text = Text()
        if self.cleaning:
            text.append("[x] " if model.key_for(row) in self.selected else "[ ] ")
        place = model.place_for(row)
        text.append({"browser": "● ", "cli": "○ ", "stopped": "  "}[place])
        icon, status, category, _ = model.STATUSES.get(row["status"], ("?", row["status"], "history", ""))
        text.append(f"{icon} {status} ", STATUS_STYLES[category])
        text.append("Cl " if row["provider"] == "claude" else "Cx ", "magenta" if row["provider"] == "claude" else "cyan")
        text.append("".join(LABEL_MARKS.get(label, "") for label in row["labels"]))
        text.append(" ".join(str(row["title"]).split()), "bold")
        text.append("\n      " if self.cleaning else "\n  ")
        # The line is cut at the right edge, so what must be seen comes before the folder and the branch.
        if self.duplicated(row):
            text.append("[二重起動] ", "bold red")
        for flag, on_row in (("放置", model.is_stale(row, now)), ("やり取りなし", row.get("conversationEmpty")),
                             ("削除ロック", row.get("deleteLocked"))):
            if on_row:
                text.append(f"[{flag}] ", "yellow")
        facts = []
        elapsed = model.elapsed_days(row, now)
        if self.cleaning:
            facts.append(f"最終更新から {int((now - row['updated']) // model.DAY)} 日経過")
        elif elapsed is not None:
            facts.append(f"{elapsed}日経過")
        if row.get("memoryKb"):
            facts.append(model.format_memory(row["memoryKb"]))
        facts += [Path(row["project"]).name if row.get("project") else "", row.get("branch") or ""]
        text.append(" · ".join(fact for fact in facts if fact), "bright_black")
        return text

    def draw(self):
        now, rows = self.now(), self.shown()
        entries, options = {}, []
        for name, group in model.grouped(rows, self.grouping, now):
            if name is not None:
                ident = "group:" + name
                entries[ident] = ("group", name)
                mark = "▼" if name in self.open_groups else "▶"
                options.append((ident, Text(f"{mark} {name}  {len(group)} 件", "bold")))
                if name not in self.open_groups:
                    continue
            for row in group:
                ident = "row:" + json.dumps(model.key_for(row))
                entries[ident] = ("row", row)
                options.append((ident, self.row_text(row, now)))
        self.entries = entries
        listing = self.query_one("#sessions", OptionList)
        # Rebuild only on a change, so that reading and scrolling are not disturbed every two seconds.
        signature = [(ident, text.markup) for ident, text in options]
        if signature != self.signature:
            current, index = self.current_id(), listing.highlighted
            offset = listing.scroll_offset.y
            listing.clear_options()
            listing.add_options([Option(text, id=ident) for ident, text in options])
            self.signature = signature
            if options:
                ids = [ident for ident, _ in options]
                listing.highlighted = ids.index(current) if current in ids else min(index or 0, len(ids) - 1)
                listing.scroll_to(y=offset, animate=False)
                listing.scroll_to_highlight()
        memory = sum(row.get("memoryKb") or 0 for row in rows)
        parts = [("セッションの整理（{}日より古い）".format(self.filters.days) if self.cleaning else "一覧"),
                 f"{len(rows)} 件"]
        if memory:
            parts.append("合計 " + model.format_memory(memory))
        if self.grouping:
            parts.append(model.GROUPINGS[self.grouping] + "別")
        if (self.filters.providers != set(model.PROVIDERS) or self.filters.labels != set(model.LABELS)
                or (not self.cleaning and self.filters.places != set(model.PLACES))):
            parts.append("絞り込み中")
        if self.cleaning and self.selected:
            parts.append(f"選択 {len(self.selected)} 件")
        parts.append(time.strftime("%H:%M:%S", time.localtime(self.synced_at / 1000)) + " 更新"
                     if self.synced_at else "更新できませんでした" if self.loaded or self.errors else "読み込み中…")
        if not rows and self.loaded:
            parts.append("削除候補はありません" if self.cleaning else "表示するセッションはありません")
        self.query_one("#summary", Static).update(Text(" · ".join(parts)))
        self.draw_detail()

    def current_id(self):
        listing = self.query_one("#sessions", OptionList)
        if listing.highlighted is None or listing.highlighted >= listing.option_count:
            return None
        return listing.get_option_at_index(listing.highlighted).id

    def current_row(self):
        kind, value = self.entries.get(self.current_id(), (None, None))
        return value if kind == "row" else None

    def draw_detail(self):
        row, detail = self.current_row(), self.query_one("#detail-text", Static)
        if row is None:
            detail.update("")
            return
        now = self.now()
        icon, status, _, note = model.STATUSES.get(row["status"], ("?", row["status"], "", ""))
        text = Text(" ".join(str(row["title"]).split()) + "\n", "bold")
        place = model.PLACES[model.place_for(row)]
        text.append(f"{model.PROVIDERS[row['provider']]} · {icon} {status} · {place}\n")
        if running := self.duplicated(row):
            text.append("二重に起動しています。両方に指示を送らず、残すほうを決めて、他方を /exit で終了してください。\n",
                        "bold red")
            for pid, name, tty in running:
                where = f"この画面の端末（{name}）" if name else "別のターミナル"
                text.append(f"  PID {pid} · {where} · {tty}\n", "red")
        preview = self.previews.get(model.key_for(row))
        if row.get("historyAvailable"):
            if preview is None or preview[0] != row["updated"]:
                self.load_preview(row)
            if preview is None:
                text.append("メッセージを読み込み中…\n", "bright_black")
            else:
                text.append((preview[1] or "テキストメッセージなし") + "\n", "green")
        else:
            text.append(note + "\n", "bright_black")
        text.append(f"開始 {model.format_date(row.get('created'))}  最終更新 {model.format_date(row.get('updated'))}\n")
        if row.get("project"):
            text.append(f"フォルダ {row['project']}\n")
        if row.get("branch"):
            text.append(f"ブランチ {row['branch']}\n")
        if row["labels"]:
            text.append("ラベル " + " ".join(f"{LABEL_MARKS[k]}{model.LABELS[k][1]}" for k in row["labels"]) + "\n")
        if row.get("memoryKb"):
            text.append(f"メモリ {model.format_memory(row['memoryKb'])}\n")
        shown = next((t for t in self.terminals if t["name"] == row.get("terminal")), None)
        if shown and shown.get("exited") is not None:
            text.append(f"CLI が終了しました（コード {shown['exited']}）。出力を確認し、x で端末を終了してください。\n", "red")
        if model.is_stale(row, now):
            text.append("入力待ちが2時間以上続いています。\n", "yellow")
        detail.update(text)

    @work(group="preview", exclusive=True)
    async def load_preview(self, row):
        # Moving through the list quickly must not fetch every row passed.
        await asyncio.sleep(0.2)
        try:
            text = await asyncio.to_thread(self.client.preview, row)
        except tui_client.ApiError as error:
            self.report(f"{model.PROVIDERS[row['provider']]} のメッセージ取得", str(error))
            text = "メッセージを取得できません（u で再取得）"
        self.previews[model.key_for(row)] = (row["updated"], text)
        self.draw_detail()

    # ---- events ----

    @on(OptionList.OptionHighlighted, "#sessions")
    def highlighted(self):
        self.draw_detail()

    @on(OptionList.OptionSelected, "#sessions")
    def chosen(self, event):
        kind, value = self.entries.get(event.option.id, (None, None))
        if kind == "group":
            self.open_groups ^= {value}
            self.draw()
        elif kind == "row":
            if self.cleaning:
                self.action_toggle_selected()
            else:
                self.open_session(value)

    @on(Input.Changed, "#search")
    def searched(self, event):
        if event.value != self.filters.query:
            self.filters.query = event.value
            self.selected.clear()
            self.draw()

    @on(Input.Submitted, "#search")
    def search_done(self):
        self.action_to_list()

    def on_key(self, event):
        # Esc leaves the search box; the list's keys are letters, which the box would otherwise take.
        if event.key == "escape" and isinstance(self.focused, Input) and len(self.screen_stack) == 1:
            event.stop()
            self.action_to_list()

    # ---- actions ----

    def refuse(self, message):
        self.notify(message, severity="warning")

    def allowed(self, action, message):
        row = self.current_row()
        if row is None:
            return None
        if not model.can(action, row, self.cleaning):
            self.refuse("整理の画面では使えません。" if self.cleaning else message)
            return None
        return row

    def action_to_list(self):
        self.query_one("#sessions").focus()

    def action_search(self):
        self.query_one("#search").focus()

    def action_help(self):
        self.push_screen(Reader("キーと表示の説明", help_text()))

    def action_errors(self):
        if not self.errors:
            self.notify("エラーはありません。")
            return
        self.push_screen(Errors(self.errors), lambda _: self.draw_banner())

    def action_refresh(self):
        self.refresh_sessions(True, True)
        self.refresh_usage(True)

    def action_detach(self):
        self.host.detach()

    async def action_quit(self):
        self.host.quit()
        self.exit()

    def action_grouping(self):
        names = list(model.GROUPINGS)
        self.grouping = names[(names.index(self.grouping) + 1) % len(names)]
        self.settings.set("grouping", self.grouping)
        self.open_groups.clear()
        self.notify("グループ化: " + model.GROUPINGS[self.grouping])
        self.draw()

    def filters_changed(self):
        # Rows that a filter hides must not stay selected.
        self.selected.clear()
        self.open_groups.clear()
        self.draw()

    def action_labels(self, checked):
        self.filters.labels = set(model.LABELS) if checked else set()
        self.filters_changed()

    def action_reset(self):
        self.filters = model.Filters()
        self.grouping = ""
        self.settings.set("grouping", "")
        self.query_one("#search", Input).value = ""
        self.filters_changed()

    def action_filters(self):
        def apply(chosen):
            for name, values in chosen.items():
                setattr(self.filters, name, values)
            self.filters_changed()

        self.push_screen(FilterEditor(self.filters, self.rows, self.cleaning), apply)

    def action_cleanup(self):
        self.cleaning = not self.cleaning
        self.host.zoom(self.cleaning)
        self.filters_changed()

    @work
    async def action_days(self):
        if not self.cleaning:
            return
        value = await self.push_screen_wait(Prompt("最終更新から何日より古い履歴を対象にしますか（1〜3650）",
                                                   str(self.filters.days), 4))
        if value is None:
            return
        if not (value.isdecimal() and 1 <= int(value) <= 3650):
            self.refuse("1〜3650 の日数を入力してください。")
            return
        self.filters.days = int(value)
        self.selected.clear()
        self.draw()

    def action_toggle_selected(self):
        row = self.current_row()
        if self.cleaning and row is not None:
            self.selected ^= {model.key_for(row)}
            self.draw()

    def action_select_all(self):
        if not self.cleaning:
            return
        keys = {model.key_for(row) for row in self.shown()[:model.BATCH_LIMIT]}
        self.selected = set() if keys <= self.selected else keys
        self.draw()

    @work
    async def action_messages(self):
        row = self.current_row()
        if row is None or not row.get("historyAvailable"):
            return
        try:
            messages = await asyncio.to_thread(self.client.recent_messages, row)
        except tui_client.ApiError as error:
            self.report("メッセージの取得 · " + row["title"], str(error), reveal=True)
            return
        body = "\n\n".join(f"── {'最新' if not index else f'{index}件前'} ──\n{text}"
                           for index, text in enumerate(messages))
        await self.push_screen_wait(Reader(f"直近のユーザーメッセージ · {row['title']}",
                                           body or "テキストメッセージがありません。"))

    async def act(self, action, rows, value=None):
        try:
            results = await asyncio.to_thread(self.client.act, action, rows, value)
        except tui_client.ApiError as error:
            self.report("セッション操作", str(error), reveal=True)
            results = None
        if results is not None:
            failed = [result for result in results if not result["ok"]]
            for result in results:
                if result["ok"]:
                    self.selected.discard((result["provider"], result["id"]))
            for result in failed:
                title = next((row["title"] for row in rows if model.key_for(row) == model.key_for(result)),
                             result["id"])
                self.report("セッション操作 · " + title, result["error"], reveal=True)
            if not failed:
                self.notify(f"{len(rows)} 件の履歴を削除しました。" if action == "delete" else "更新しました。")
        self.refresh_sessions(True)

    @work
    async def action_rename(self):
        row = self.allowed("rename", "会話履歴のあるセッションだけ、名前を変更できます。")
        if row is None:
            return
        value = await self.push_screen_wait(Prompt("新しいタイトル", row["title"][:200]))
        if value is not None:
            await self.act("rename", [row], value)

    @work
    async def action_label(self):
        row = self.allowed("label", "会話履歴のあるセッションだけ、ラベルを付けられます。")
        if row is None:
            return
        value = await self.push_screen_wait(LabelEditor(row["title"], row["labels"]))
        if value is not None:
            await self.act("label", [row], value)

    @work
    async def action_delete(self):
        if self.cleaning:
            rows = model.deletable([row for row in self.shown() if model.key_for(row) in self.selected])
            if not rows:
                self.refuse("削除できる履歴が選択されていません。")
                return
            if len(rows) > model.BATCH_LIMIT:
                self.report("履歴の削除", f"一度に削除できるのは {model.BATCH_LIMIT} 件です。", reveal=True)
                return
        else:
            row = self.allowed("delete", "起動中、削除ロック中、または会話履歴のないセッションは削除できません。")
            if row is None:
                return
            rows = [row]
        body = "選択した履歴と、関連するサブエージェントの履歴を完全に削除します。\n\n" + "\n".join(
            f"・{model.PROVIDERS[row['provider']]} · {row['title']}" for row in rows)
        if await self.push_screen_wait(Confirm("履歴を完全に削除", body, "完全に削除", danger=True)):
            await self.act("delete", rows)

    async def end_terminals(self, rows):
        if not rows:
            self.refuse("この画面の端末で動いているセッションがありません。")
            return
        busy = sum(1 for row in rows if row["status"] in model.BUSY)
        body = (f"{len(rows)} 件の端末のセッションを終了します。\n\n"
                + "\n".join(f"・{model.PROVIDERS[row['provider']]} · {row['title']}" for row in rows)
                + (f"\n\nうち {busy} 件は、処理中または対応待ちです。" if busy else "")
                + "\n\n実行中の処理も止まり、再開するときは会話を読み込み直します。")
        if not await self.push_screen_wait(Confirm("セッションを終了", body, "終了する", danger=True)):
            return
        failed = []
        for row in rows:
            try:
                await asyncio.to_thread(self.host.kill, row["terminal"])
            except Exception as error:
                failed.append(f"{row['title']}: {error}")
        if failed:
            self.report("セッションの終了", "\n".join(failed), reveal=True)
        else:
            self.notify(f"{len(rows)} 件のセッションを終了しました。")
        self.refresh_sessions(True)

    @work
    async def action_stop(self):
        row = self.allowed("stop", "この画面の端末で動いているセッションだけ、終了できます。")
        if row is not None:
            await self.end_terminals([row])

    @work
    async def action_stop_visible(self):
        if not self.cleaning:
            await self.end_terminals([row for row in self.shown() if row.get("terminal")])

    @work
    async def open_session(self, row):
        if self.opening:
            return
        self.opening = True
        try:
            action, value = tui.open_plan(row, await asyncio.to_thread(self.host.terminals))
            if action == "resume":
                if not await self.push_screen_wait(Confirm(
                        "端末で再開", f"「{row['title']}」を再開します。\n会話を読み込み直すため、トークンを使います。",
                        "再開する")):
                    return
                # Ask again just before starting, so that a session opened meanwhile is not resumed twice.
                data = await asyncio.to_thread(self.client.sessions, True)
                row = next((r for r in data["sessions"] if model.key_for(r) == model.key_for(row)), None)
                if row is None:
                    self.refuse("セッションが見つかりません。")
                    return
                action, value = tui.open_plan(row, await asyncio.to_thread(self.host.terminals))
                if action == "resume":
                    value = await asyncio.to_thread(self.host.start, row["provider"], row["project"], row["id"])
                    action = "attach"
            if action == "refuse":
                self.refuse(value)
            elif not await asyncio.to_thread(self.host.exists, value):
                self.refuse("端末は終了しています。")
            else:
                self.host.show(value)
                self.refresh_sessions(True)
        except Exception as error:
            self.report("端末の起動", str(error), reveal=True)
        finally:
            self.opening = False

    @work
    async def action_new(self):
        folders = list(dict.fromkeys(row["project"] for row in self.rows if row.get("project")))[:30]
        chosen = await self.push_screen_wait(Launch(folders, self.settings.get("launch_cwd")))
        if chosen is None:
            return
        provider, cwd = chosen
        cwd = os.path.expanduser(cwd)
        try:
            name = await asyncio.to_thread(self.host.start, provider, cwd)
        except Exception as error:
            self.report("端末の起動", str(error), reveal=True)
            return
        self.settings.set("launch_cwd", cwd)
        self.host.show(name)
        self.refresh_sessions(True)


def main(args):
    state = Path(os.environ.get("SESSION_DASHBOARD_STATE_DIR")
                 or Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "session-dashboard")
    Dashboard(tui_client.Client(), tui.Host(os.environ.get("TMUX_PANE", ""), args[0]),
              Settings(state / "tui-settings.json")).run()


if __name__ == "__main__":
    main(sys.argv[1:])
