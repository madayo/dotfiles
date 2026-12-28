"""Dialogs of the terminal UI. Each one returns its answer through dismiss(); Esc cancels."""
from datetime import datetime

from rich.text import Text
from textual import on
from textual.app import ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, RadioButton, RadioSet, SelectionList, Static
from textual.widgets.option_list import Option
from textual.widgets.selection_list import Selection

import tui_model as model

# 🗑️ needs a variation selector, which terminals and tmux measure differently, so a plain wide emoji stands in.
LABEL_MARKS = {key: emoji for key, (emoji, _, _) in model.LABELS.items()} | {"delete_planned": "🚮"}


class Dialog(ModalScreen):
    BINDINGS = [Binding("escape", "cancel", "閉じる")]
    DEFAULT_CSS = """
    Dialog { align: center middle; }
    Dialog > Vertical { width: 90%; max-width: 100; height: auto; max-height: 90%;
                        border: round $accent; background: $surface; padding: 0 1; }
    Dialog .title { text-style: bold; margin-bottom: 1; }
    Dialog VerticalScroll { height: auto; max-height: 30; }
    Dialog Horizontal { height: auto; margin-top: 1; }
    Dialog Button { margin-right: 2; }
    Dialog SelectionList, Dialog OptionList { height: auto; max-height: 12; }
    """

    def on_mount(self):
        # The list's pane is narrow, so a dialog takes the whole window while it is open.
        self.was_zoomed = self.app.host.zoom(True)

    def on_unmount(self):
        if len(self.app.screen_stack) == 1:
            # Keep a zoom that the user made with F10.
            self.app.host.zoom(self.was_zoomed)

    def action_cancel(self):
        self.dismiss(None)


class Confirm(Dialog):
    """Ask before doing something. The focus starts on cancel."""

    def __init__(self, title, body, yes, danger=False):
        super().__init__()
        self.heading, self.body, self.yes, self.danger = title, body, yes, danger

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(Text(self.heading), classes="title")
            with VerticalScroll():
                yield Static(Text(self.body) if isinstance(self.body, str) else self.body)
            with Horizontal():
                yield Button("キャンセル", id="no")
                yield Button(self.yes, id="yes", variant="error" if self.danger else "primary")

    def on_mount(self):
        self.query_one("#no").focus()

    @on(Button.Pressed)
    def answer(self, event):
        self.dismiss(event.button.id == "yes")


class Prompt(Dialog):
    def __init__(self, title, value="", max_length=200):
        super().__init__()
        self.heading, self.value, self.max_length = title, value, max_length

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(Text(self.heading), classes="title")
            yield Input(self.value, max_length=self.max_length)
            yield Static("Enter で保存、Esc でキャンセル")

    @on(Input.Submitted)
    def submit(self, event):
        if event.value.strip():
            self.dismiss(event.value.strip())


class LabelEditor(Dialog):
    BINDINGS = [Binding("ctrl+s", "save", "保存")]

    def __init__(self, title, current):
        super().__init__()
        self.heading, self.current = title, set(current)

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(Text(f"ラベルを編集: {self.heading}"), classes="title")
            yield SelectionList(*[
                Selection(Text(f"{LABEL_MARKS[key]} {name}  {note}"), key, key in self.current)
                for key, (_, name, note) in model.LABELS.items()])
            yield Static("Space で切り替え、Ctrl+S で保存、Esc でキャンセル")
            with Horizontal():
                yield Button("キャンセル", id="no")
                yield Button("保存", id="yes", variant="primary")

    def action_save(self):
        chosen = set(self.query_one(SelectionList).selected)
        self.dismiss([key for key in model.LABELS if key in chosen])

    @on(Button.Pressed)
    def answer(self, event):
        if event.button.id == "yes":
            self.action_save()
        else:
            self.dismiss(None)


class FilterEditor(Dialog):
    """Check boxes for product, place and label, each with its number of rows."""

    BINDINGS = [Binding("a", "labels(True)", "全選択"), Binding("c", "labels(False)", "全解除")]

    def __init__(self, filters, rows):
        super().__init__()
        self.filters, self.rows = filters, rows

    def rows_for(self, kinds):
        """The rows the list would show for the subagent setting; the counts leave the hidden subagents out."""
        return [row for row in self.rows if not row.get("subagent") or "subagents" in kinds]

    def build_options(self, name, shown, selected):
        def count(test):
            return sum(1 for row in shown if test(row))

        if name == "providers":
            return [Selection(f"{label}  {count(lambda row: row['provider'] == key)}", key, key in selected)
                    for key, label in model.PROVIDERS.items()]
        if name == "places":
            return [Selection(f"{label}  {count(lambda row: model.place_for(row) == key)}", key, key in selected)
                    for key, label in model.PLACES.items()]
        return [Selection(f"{LABEL_MARKS[key]} {label}  {count(lambda row: key in row['labels'])}", key, key in selected)
                for key, (_, label, _) in model.LABELS.items()]

    def compose(self) -> ComposeResult:
        shown = self.rows_for(self.filters.kinds)
        with Vertical():
            yield Static("絞り込み（Tab で移動、Space で切り替え）", classes="title")
            with VerticalScroll():
                yield Static("製品")
                yield SelectionList(*self.build_options("providers", shown, self.filters.providers), id="providers")
                yield Static("起動場所")
                yield SelectionList(*self.build_options("places", shown, self.filters.places), id="places")
                yield Static("種類")
                yield SelectionList(*[
                    Selection(f"{name}  {sum(1 for row in self.rows if row.get('subagent'))}", key,
                              key in self.filters.kinds)
                    for key, name in model.KINDS.items()], id="kinds")
                yield Static("ラベル（a: 全選択、c: 全解除）")
                yield SelectionList(*self.build_options("labels", shown, self.filters.labels), id="labels")
            with Horizontal():
                yield Button("適用", id="yes", variant="primary")

    @on(SelectionList.SelectedChanged, "#kinds")
    def recount(self):
        # The counts follow the subagent setting at once, as the browser's do.
        shown = self.rows_for(set(self.query_one("#kinds", SelectionList).selected))
        for name in ("providers", "places", "labels"):
            listing = self.query_one(f"#{name}", SelectionList)
            selected = set(listing.selected)
            listing.clear_options()
            listing.add_options(self.build_options(name, shown, selected))

    def action_labels(self, checked):
        labels = self.query_one("#labels", SelectionList)
        labels.select_all() if checked else labels.deselect_all()

    def action_cancel(self):
        # Closing keeps what is checked, as the browser applies each box at once.
        self.dismiss({name: set(self.query_one(f"#{name}", SelectionList).selected)
                      for name in ("providers", "places", "kinds", "labels")})

    @on(Button.Pressed)
    def apply(self):
        self.action_cancel()


class Launch(Dialog):
    BINDINGS = [Binding("ctrl+t", "pick_folder", "fzf でフォルダ選択", priority=True)]
    DEFAULT_CSS = """
    Launch > Vertical { height: 27; }
    Launch #folders { height: 1fr; }
    """

    def __init__(self, folders, saved):
        super().__init__()
        self.folders = folders
        self.prefilled_folder = saved or (folders[0] if folders else "")

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("新規起動", classes="title")
            with RadioSet(id="provider"):
                for index, (key, name) in enumerate(model.PROVIDERS.items()):
                    yield RadioButton(name, value=not index, name=key)
            yield Static("ディレクトリ（Enter で起動 · Ctrl+T で参照）")
            yield Input(self.prefilled_folder, id="cwd")
            yield Input(placeholder="最近のフォルダを検索", id="folder-search")
            yield OptionList(id="folders")

    def on_mount(self):
        self.show_folders("")
        self.query_one("#cwd").focus()

    def show_folders(self, query):
        listing = self.query_one("#folders", OptionList)
        listing.set_options(Option(Text(folder), id=folder) for folder in self.folders
                            if query in folder.casefold())
        listing.highlighted = 0 if listing.option_count else None

    @on(Input.Changed, "#folder-search")
    def filter_folders(self, event):
        self.show_folders(event.value.strip().casefold())

    @on(Input.Submitted, "#folder-search")
    def select_match(self):
        self.query_one("#folders", OptionList).action_select()

    @on(OptionList.OptionSelected, "#folders")
    def choose(self, event):
        self.set_folder(event.option.id)

    def set_folder(self, folder):
        self.prefilled_folder = folder
        cwd = self.query_one("#cwd", Input)
        cwd.value = folder
        cwd.focus()

    def action_pick_folder(self):
        folder = error = None
        try:
            with self.app.suspend():
                # suspend() does not resume the screen when an exception leaves the block, so nothing may leave it.
                try:
                    folder = self.app.host.pick_folder()
                except KeyboardInterrupt:
                    return
                except Exception as caught:
                    error = caught
        except SuspendNotSupported:
            error = RuntimeError("この環境では fzf を起動できません。")
        if error is not None:
            self.app.notify(str(error) or type(error).__name__, severity="warning")
        elif folder is not None:
            self.set_folder(folder)

    @on(Input.Submitted, "#cwd")
    def submit(self, event):
        cwd = event.value.strip()
        if not cwd:
            return
        if event.value == self.prefilled_folder:
            cwd = self.prefilled_folder
        button = self.query_one(RadioSet).pressed_button
        self.dismiss((button.name, cwd))


class Reader(Dialog):
    """Show long text: messages and help."""

    BINDINGS = [Binding("q", "cancel", "閉じる")]

    def __init__(self, title, body):
        super().__init__()
        self.heading, self.body = title, body

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static(Text(self.heading), classes="title")
            with VerticalScroll():
                yield Static(Text(self.body))
            yield Static("Esc で閉じる")

    def on_mount(self):
        self.query_one(VerticalScroll).focus()


class Errors(Dialog):
    """The errors that stay until they are closed, newest last."""

    BINDINGS = [Binding("y", "copy", "コピー"), Binding("d", "discard", "閉じる（1件）")]

    def __init__(self, errors):
        super().__init__()
        self.errors = errors

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Static("エラー（y: コピー、d: この1件を消す、Esc: 戻る）", classes="title")
            yield OptionList()

    def on_mount(self):
        self.fill()
        self.query_one(OptionList).focus()

    def fill(self):
        listing = self.query_one(OptionList)
        listing.clear_options()
        for (title, detail), occurred in self.errors.items():
            stamp = datetime.fromtimestamp(occurred).strftime("%Y/%m/%d %H:%M:%S")
            listing.add_option(Text(f"{title}\n発生日時 {stamp}\n{detail}\n"))
        if self.errors:
            listing.highlighted = len(self.errors) - 1

    def current(self):
        index = self.query_one(OptionList).highlighted
        keys = list(self.errors)
        return keys[index] if index is not None and index < len(keys) else None

    def action_copy(self):
        if key := self.current():
            self.app.copy_to_clipboard(key[1])
            self.notify("コピーしました。")

    def action_discard(self):
        if key := self.current():
            del self.errors[key]
            self.fill()
            if not self.errors:
                self.dismiss(None)
