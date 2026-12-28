"""Drive the terminal UI with a fake API and fake terminals; needs textual (run with the venv's python)."""
from contextlib import contextmanager, nullcontext
from pathlib import Path
import sys
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import tui_app
    import tui_client
    import tui_model as model
    from textual.app import SuspendNotSupported
    from textual.widgets import Input, OptionList, SelectionList
except ImportError:
    tui_app = None


def row(ident, **values):
    now = int(time.time() * 1000)
    return {
        "id": ident, "provider": "claude", "title": f"title {ident}", "project": "/tmp", "branch": "main",
        "status": "history_only", "active": False, "nativeActive": False, "historyAvailable": True,
        "deleteLocked": False, "terminal": None, "labels": [], "created": now - 90 * 86_400_000,
        "updated": now - 60 * 86_400_000, **values,
    }


class FakeClient:
    def __init__(self):
        self.rows = [row("run", status="processing", active=True, terminal="t-run"), row("old"),
                     row("cui", status="idle", active=True), row("locked", deleteLocked=True),
                     row("sub", provider="codex", subagent="review",
                         updated=int(time.time() * 1000) - 86_400_000)]
        self.calls = []
        self.errors = {}
        self.terminals = []
        self.side_chats = []
        self.confirmed_side_chats = None

    def sessions(self, force=False):
        return {"sessions": [dict(r) for r in self.rows], "errors": self.errors, "terminals": self.terminals,
                "syncedAt": int(time.time() * 1000)}

    def preview(self, row):
        return "preview " + row["id"]

    def recent_messages(self, row):
        return ["newest", "older"]

    def delete_preview(self, row):
        return self.side_chats

    def act(self, action, rows, value=None):
        self.calls.append((action, [r["id"] for r in rows], value))
        if action == "delete":
            self.confirmed_side_chats = rows[0].get("savedSideChats")
        return [{"provider": r["provider"], "id": r["id"], "ok": True} for r in rows]


class FakeHost:
    def __init__(self):
        self.calls = []

    running = {}
    zoomed = False

    def zoom(self, wanted):
        self.calls.append(("zoom", wanted))
        previous, self.zoomed = self.zoomed, wanted
        return previous

    def terminals(self):
        return []

    def duplicates(self):
        return self.running

    def start(self, provider, cwd, resume=None):
        self.calls.append(("start", provider, cwd, resume))
        return "new-terminal"

    def exists(self, name):
        return True

    def __getattr__(self, name):
        return lambda *args: self.calls.append((name, *args))


@unittest.skipIf(tui_app is None, "textual is not installed")
class AppTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.client, self.host = FakeClient(), FakeHost()
        self.settings = tui_app.Settings(Path(directory.name) / "s.json")
        self.app = tui_app.Dashboard(self.client, self.host, self.settings)

    async def settle(self, pilot):
        await pilot.pause(0.4)

    def ids(self):
        return [value["id"] for value in self.app.entries.values()]

    async def go(self, pilot, ident):
        listing = self.app.query_one("#sessions", OptionList)
        listing.highlighted = self.ids().index(ident)
        await self.settle(pilot)

    async def test_list_and_detail(self):
        title = "一覧の幅を超える長いタイトルでも詳細欄では最後まで読めることを確認する"
        session = next(r for r in self.client.rows if r["id"] == "cui")
        session.update(title=title, project="/work/tools", labels=["needs_check"], memoryKb=2048)
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            self.assertEqual(self.ids(), ["run", "cui", "old", "locked"])
            self.assertIn("preview run", str(self.app.query_one("#detail-text").render()))
            await self.go(pilot, "cui")
            listing = self.app.row_text(self.app.current_row(), self.app.now()).plain
            for item in ("○", "入力待ち", "Claude", tui_app.LABEL_MARKS["needs_check"], "[放置]", "2 MB", "main"):
                self.assertIn(item, listing)
            self.assertEqual(str(self.app.query_one("#detail-text").render()).splitlines(), [
                title, "preview cui",
                f"開始 {model.format_date(session['created'])}  最終更新 {model.format_date(session['updated'])}",
                "フォルダ /work/tools",
            ])

    def test_label_marks_are_set_apart_from_the_title(self):
        now = time.time() * 1000
        first_line = lambda **values: self.app.row_text(row("x", **values), now).plain.split("\n")[0]
        marks = f"{tui_app.LABEL_MARKS['archive']} {tui_app.LABEL_MARKS['needs_check']}"
        self.assertIn(f"Claude {marks} title x", first_line(labels=["archive", "needs_check"]))
        self.assertIn("Claude title x", first_line())

    def test_the_product_is_named_in_full_and_claude_is_orange(self):
        now = time.time() * 1000

        def styled(provider):
            text = self.app.row_text(row("x", provider=provider), now)
            return [(text.plain[span.start:span.end], str(span.style)) for span in text.spans]

        self.assertIn(("Claude ", "#e08a50"), styled("claude"))
        self.assertIn(("Codex ", "cyan"), styled("codex"))

    async def test_duplicate_session_is_marked(self):
        self.host.running = {"run": [(11, "t-run", "/dev/pts/1"), (22, None, "/dev/pts/2")]}
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            self.assertIn("二重起動 1 件", str(self.app.query_one("#banner").render()))
            detail = str(self.app.query_one("#detail-text").render())
            self.assertIn("PID 22 · 別のターミナル", detail)
            self.assertIn("この画面の端末（t-run）", detail)
            self.host.running = {}
            await pilot.press("u")
            await self.settle(pilot)
            self.assertFalse(self.app.query_one("#banner").display)

    async def test_detail_puts_what_needs_an_action_before_the_message(self):
        self.host.running = {"run": [(11, "t-run", "/dev/pts/1"), (22, None, "/dev/pts/2")]}
        self.client.terminals = [{"name": "t-run", "exited": 2}]
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            lines = str(self.app.query_one("#detail-text").render()).splitlines()
            marks = ["二重に起動", "PID 22", "CLI が終了しました（コード 2）", "preview run", "開始 ", "フォルダ "]
            positions = [next(i for i, line in enumerate(lines) if mark in line) for mark in marks]
            self.assertEqual(positions, sorted(positions))
            self.assertEqual(len(set(positions)), len(marks))

    async def test_open_attach_refuse_and_resume(self):
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            await pilot.press("enter")
            await self.settle(pilot)
            self.assertIn(("show", "t-run"), self.host.calls)
            await self.go(pilot, "cui")
            await pilot.press("enter")
            await self.settle(pilot)
            await self.go(pilot, "old")
            await pilot.press("enter")
            await self.settle(pilot)
            # The focus starts on cancel.
            await pilot.press("enter")
            await self.settle(pilot)
            self.assertNotIn("start", [call[0] for call in self.host.calls])
            await pilot.press("enter")
            await self.settle(pilot)
            await pilot.press("tab", "enter")
            await self.settle(pilot)
            self.assertIn(("start", "claude", "/tmp", "old"), self.host.calls)

    async def test_rename_label_and_delete(self):
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            await self.go(pilot, "old")
            await pilot.press("e")
            await self.settle(pilot)
            self.app.screen.query_one(Input).value = "renamed"
            await pilot.press("enter")
            await self.settle(pilot)
            await pilot.press("t")
            await self.settle(pilot)
            await pilot.press("space", "ctrl+s")
            await self.settle(pilot)
            await pilot.press("delete")
            await self.settle(pilot)
            await pilot.press("tab", "enter")
            await self.settle(pilot)
            self.assertEqual(self.client.calls, [
                ("rename", ["old"], "renamed"), ("label", ["old"], ["delete_planned"]), ("delete", ["old"], None)])
            for ident in ("locked", "cui"):
                await self.go(pilot, ident)
                await pilot.press("delete")
                await self.settle(pilot)
                self.assertEqual(len(self.app.screen_stack), 1)

    async def test_dialogs_repeat_the_row_of_the_list(self):
        self.client.rows = [row("old", labels=["archive"], memoryKb=120 * 1024, conversationEmpty=True)]
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            listed = self.app.query_one("#sessions", OptionList).get_option_at_index(0).prompt.plain
            for shown in ("未起動", "Claude ", "📦 title old", "[やり取りなし]", "90日経過 · 120 MB · tmp · main"):
                self.assertIn(shown, listed)
            for key in ("delete", "enter"):
                await pilot.press(key)
                await self.settle(pilot)
                self.assertIn(listed, self.app.screen.body.plain)
                await pilot.press("escape")
                await self.settle(pilot)

    async def test_codex_delete_confirms_the_saved_side_chat(self):
        self.client.rows = [row("root", provider="codex")]
        self.client.side_chats = [{"id": "side", "title": "side title", "updated": 3}]
        preview_requests = []
        release = Event()

        def delayed_preview(row):
            preview_requests.append(row["id"])
            self.assertTrue(release.wait(5))
            return self.client.side_chats

        self.client.delete_preview = delayed_preview
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            try:
                await pilot.press("delete")
                await self.settle(pilot)
                self.assertEqual(preview_requests, ["root"])
                await pilot.press("delete")
                await self.settle(pilot)
                self.assertEqual(preview_requests, ["root"])
            finally:
                release.set()
            await self.settle(pilot)
            self.assertIn("付随する会話 · side title（side）", self.app.screen.body)
            await pilot.press("escape")
            await self.settle(pilot)
            self.assertEqual(self.client.calls, [])
            self.assertEqual(len(self.app.screen_stack), 1)
            await pilot.press("delete")
            await self.settle(pilot)
            await pilot.press("tab", "enter")
            await self.settle(pilot)
            self.assertEqual(self.client.calls, [("delete", ["root"], None)])
            self.assertEqual(self.client.confirmed_side_chats, {"side": 3})

    async def test_search_filters_and_reset(self):
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            await pilot.press("f", "o", "l", "d", "enter")
            await self.settle(pilot)
            self.assertEqual(self.ids(), ["old"])
            await pilot.press("r", "c")
            await self.settle(pilot)
            self.assertEqual(self.ids(), [])
            await pilot.press("a", "o")
            await self.settle(pilot)
            self.app.screen.query_one("#places", SelectionList).deselect("stopped")
            # A key of the list must not act behind the dialog.
            await pilot.press("s")
            await pilot.press("escape")
            await self.settle(pilot)
            self.assertEqual(self.app.sort, "")
            self.assertEqual(self.ids(), ["run", "cui"])
            await pilot.press("r")
            await self.settle(pilot)
            self.assertEqual(len(self.ids()), 4)

    def dated_rows(self):
        now, day = int(time.time() * 1000), 86_400_000
        return [row("run", status="processing", active=True, terminal="t-run", created=now - 3 * day,
                    updated=now - 3 * day),
                row("old", created=now - 10 * day, updated=now - 2 * day),
                row("cui", status="idle", active=True, created=now - day, updated=now - 5 * day),
                row("locked", deleteLocked=True, created=now - 20 * day, updated=now - 8 * day)]

    async def test_sort_cycles_is_saved_and_reset(self):
        self.client.rows = self.dated_rows()
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            self.assertEqual(self.ids(), ["run", "cui", "old", "locked"])
            summary = str(self.app.query_one("#summary").render())
            self.assertEqual([name for name in model.SORTS.values() if name in summary], ["状態順"])
            for sort, order in (("created", ["cui", "run", "old", "locked"]),
                                ("updated", ["old", "run", "cui", "locked"]),
                                ("created_asc", ["locked", "old", "run", "cui"])):
                await pilot.press("s")
                await self.settle(pilot)
                self.assertEqual(self.app.sort, sort)
                self.assertEqual(self.ids(), order)
                self.assertEqual(self.settings.get("sort"), sort)
                self.assertIn(model.SORTS[sort], str(self.app.query_one("#summary").render()))
            await pilot.press("s")
            await self.settle(pilot)
            self.assertEqual((self.app.sort, self.ids()), ("", ["run", "cui", "old", "locked"]))
            self.assertIn("状態順", str(self.app.query_one("#summary").render()))
            await pilot.press("s", "r")
            await self.settle(pilot)
            self.assertEqual((self.app.sort, self.settings.get("sort")), ("", ""))
            self.assertEqual(self.ids(), ["run", "cui", "old", "locked"])

    async def test_saved_sort_is_restored_and_a_bad_one_is_ignored(self):
        self.client.rows = self.dated_rows()
        self.settings.set("sort", "created")
        app = tui_app.Dashboard(self.client, self.host, tui_app.Settings(self.settings.path))
        self.assertEqual(app.sort, "created")
        self.settings.set("sort", "folder")
        self.assertEqual(tui_app.Dashboard(self.client, self.host, tui_app.Settings(self.settings.path)).sort, "")

    async def test_subagents_are_hidden_until_the_filter_includes_them(self):
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            self.assertNotIn("sub", self.ids())
            await pilot.press("o")
            await self.settle(pilot)
            self.app.screen.query_one("#kinds", SelectionList).select("subagents")
            await pilot.press("escape")
            await self.settle(pilot)
            self.assertIn("sub", self.ids())
            sub = next(r for r in self.app.rows if r["id"] == "sub")
            self.assertIn("[サブエージェント]", self.app.row_text(sub, time.time() * 1000).plain)
            self.assertIn("絞り込み中", str(self.app.query_one("#summary").render()))
            await pilot.press("r")
            await self.settle(pilot)
            self.assertNotIn("sub", self.ids())

    async def test_labels_are_spaced_apart_from_each_other_and_from_the_title(self):
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            now = time.time() * 1000

            def first_line(**values):
                return self.app.row_text(row("lab", title="タイトル", **values), now).plain.split("\n")[0]

            marks = tui_app.LABEL_MARKS
            self.assertTrue(first_line(labels=["archive"]).endswith(f"{marks['archive']} タイトル"))
            self.assertTrue(first_line(labels=["delete_planned", "archive", "needs_check"]).endswith(
                f"{marks['delete_planned']} {marks['archive']} {marks['needs_check']} タイトル"))
            # A row without labels gets no extra space before the title.
            self.assertTrue(first_line(labels=[]).endswith("Claude タイトル"))

    def add_old_subagents(self, count, **values):
        old = int(time.time() * 1000) - 50 * 86_400_000
        self.client.rows += [row(f"sub{index}", provider="codex", subagent="review", updated=old - index, **values)
                             for index in range(count)]

    async def test_old_subagents_are_deleted_in_batches_after_a_confirmation(self):
        self.add_old_subagents(23)
        self.client.rows.append(row("young-sub", provider="codex", subagent="review",
                                    updated=int(time.time() * 1000) - 86_400_000))
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            self.assertNotIn("sub0", self.ids())  # hidden, but still a target
            await pilot.press("p")
            await self.settle(pilot)
            await pilot.press("escape")
            await self.settle(pilot)
            self.assertEqual(self.client.calls, [])
            await pilot.press("p")
            await self.settle(pilot)
            await pilot.press("tab", "enter")
            await self.settle(pilot)
            deletes = [ids for action, ids, _ in self.client.calls if action == "delete"]
            self.assertEqual([len(batch) for batch in deletes], [10, 10, 3])
            self.assertEqual(sorted(sum(deletes, [])), sorted(f"sub{index}" for index in range(23)))

    async def test_a_lost_answer_is_settled_by_looking_at_the_list_again(self):
        self.add_old_subagents(3)
        deleted = {"sub1"}

        def act(action, rows, value=None):
            raise tui_client.ApiError("timed out")

        def sessions(force=False):
            return {"sessions": [r for r in self.client.rows if r["id"] not in deleted], "errors": {},
                    "terminals": [], "syncedAt": int(time.time() * 1000)}
        self.client.act, self.client.sessions = act, sessions
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            await pilot.press("p")
            await self.settle(pilot)
            await pilot.press("tab", "enter")
            await self.settle(pilot)
            detail = next(iter(self.app.errors))[1]
            self.assertIn("sub0", detail)
            self.assertIn("sub2", detail)
            self.assertNotIn("sub1", detail)  # it is gone, so it counts as deleted

    async def purge_with_a_lost_answer(self, errors, gone):
        """Delete 3 old subagents while the answer is lost. The list read after that lacks `gone` and carries `errors`.

        Return what the error panel reports about the deletion ("" when it reports none).
        """
        self.add_old_subagents(3)
        asked = []

        def act(action, rows, value=None):
            asked.append(action)
            raise tui_client.ApiError("timed out")

        def sessions(force=False):
            # Before the deletion was asked for, all the rows are there, so all of them are targets.
            return {"sessions": [r for r in self.client.rows if not asked or r["id"] not in gone],
                    "errors": errors if asked else {}, "terminals": [], "syncedAt": int(time.time() * 1000)}
        self.client.act, self.client.sessions = act, sessions
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            await pilot.press("p")
            await self.settle(pilot)
            await pilot.press("tab", "enter")
            await self.settle(pilot)
            return next((detail for title, detail in self.app.errors if title == "古いサブエージェントの削除"), "")

    async def test_a_list_without_the_subagents_does_not_settle_a_lost_answer(self):
        # When Codex could not list the subagents, they are missing from the list without having been deleted.
        detail = await self.purge_with_a_lost_answer({"codex-subagents": "TimeoutError: timed out"},
                                                     {"sub0", "sub1", "sub2"})
        for ident in ("sub0", "sub1", "sub2"):
            self.assertIn(ident, detail)
        self.assertIn("結果を確認できません", detail)

    async def test_a_list_without_codex_does_not_settle_a_lost_answer(self):
        detail = await self.purge_with_a_lost_answer({"codex": "RuntimeError: bridge is down"},
                                                     {"sub0", "sub1", "sub2"})
        for ident in ("sub0", "sub1", "sub2"):
            self.assertIn(ident, detail)
        self.assertIn("結果を確認できません", detail)

    async def test_an_error_of_another_provider_does_not_stop_settling_a_lost_answer(self):
        detail = await self.purge_with_a_lost_answer({"claude": "OSError: no history"}, {"sub1"})
        self.assertNotIn("sub1", detail)  # gone from a list that could be read in full: deleted
        self.assertNotIn("結果を確認できません", detail)
        self.assertIn("sub0", detail)

    async def test_the_counts_of_the_filter_dialog_follow_the_subagent_setting(self):
        self.add_old_subagents(2)
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            await pilot.press("o")
            await self.settle(pilot)
            providers = self.app.screen.query_one("#providers", SelectionList)
            before = str(providers.get_option_at_index(1).prompt)
            self.app.screen.query_one("#kinds", SelectionList).select("subagents")
            await self.settle(pilot)
            after = str(self.app.screen.query_one("#providers", SelectionList).get_option_at_index(1).prompt)
            self.assertNotEqual(before, after)

    async def test_nothing_old_means_no_dialog_and_no_call(self):
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            await pilot.press("p")
            await self.settle(pilot)
            self.assertEqual(len(self.app.screen_stack), 1)
            self.assertEqual(self.client.calls, [])

    async def test_failed_deletions_are_counted_and_reported_together(self):
        self.add_old_subagents(3)
        original = self.client.act

        def act(action, rows, value=None):
            results = original(action, rows, value)
            results[0] = {**results[0], "ok": False, "error": "Conflict: 使用中"}
            return results
        self.client.act = act
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            await pilot.press("p")
            await self.settle(pilot)
            await pilot.press("tab", "enter")
            await self.settle(pilot)
            self.assertEqual(len(self.app.errors), 1)
            self.assertIn("使用中", next(iter(self.app.errors))[1])

    async def test_processing_is_quiet_while_waiting_for_input_stays_loud(self):
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            now = time.time() * 1000

            def status_style(ident):
                found = next(r for r in self.app.rows if r["id"] == ident)
                text = self.app.row_text(found, now)
                # The status is the first span after the place mark: "<icon> <name> ".
                return next(str(s.style) for s in text.spans if text.plain[s.start:s.end].startswith(("◷", "❯", "▤")))

            self.assertEqual(status_style("run"), tui_app.WAITING_STYLE)
            self.assertEqual(status_style("cui"), "yellow")
            self.assertEqual(status_style("old"), tui_app.SUB_STYLE)
            self.assertNotIn(tui_app.WAITING_STYLE, {"blue", "red", "yellow", tui_app.SUB_STYLE})

    async def test_new_filters_recent_folders_before_selecting_a_path(self):
        folder = "/archive/app "
        self.client.rows = [row(ident, project=project) for ident, project in (
            ("latest", "/work/tools"), ("first", "/work/App one"),
            ("second", folder), ("duplicate", "/work/App one"),
        )]
        async with self.app.run_test(size=(60, 24)) as pilot:
            await self.settle(pilot)
            await pilot.press("n", "tab", "z", "enter")
            cwd = self.app.screen.query_one("#cwd", Input)
            self.assertEqual(cwd.value, "/work/tools")
            await pilot.press("backspace", "a", "p", "p")
            listing = self.app.screen.query_one("#folders", OptionList)
            self.assertEqual([option.id for option in listing.options], ["/work/App one", folder])
            await pilot.press("tab", "down", "enter")
            self.assertEqual(cwd.value, folder)
            self.assertNotIn("start", [call[0] for call in self.host.calls])
            await pilot.press("enter")
            await self.settle(pilot)
            self.assertIn(("start", "claude", folder, None), self.host.calls)

    async def test_new_ctrl_t_selects_a_path_and_can_be_cancelled(self):
        folder = "/work/a folder "
        self.host.pick_folder = Mock(side_effect=[None, folder])
        async with self.app.run_test(size=(60, 24)) as pilot:
            await self.settle(pilot)
            await pilot.press("n")
            cwd = self.app.screen.query_one("#cwd", Input)
            with patch.object(self.app, "suspend", side_effect=nullcontext):
                await pilot.press("ctrl+t")
                self.assertEqual(cwd.value, "/tmp")
                await pilot.press("tab", "ctrl+t")
                self.assertEqual(cwd.value, folder)
            self.assertNotIn("start", [call[0] for call in self.host.calls])
            await pilot.press("enter")
            await self.settle(pilot)
            self.assertIn(("start", "claude", folder, None), self.host.calls)

    async def test_new_searches_every_recent_folder(self):
        folders = [f"/work/project-{index:02}" for index in range(40)]
        self.client.rows = [row(f"s{index}", project=folder) for index, folder in enumerate(folders)]
        async with self.app.run_test(size=(60, 24)) as pilot:
            await self.settle(pilot)
            await pilot.press("n", "tab", *"project-39")
            listing = self.app.screen.query_one("#folders", OptionList)
            self.assertEqual([option.id for option in listing.options], [folders[39]])

    async def test_new_resumes_the_screen_when_picking_a_folder_fails(self):
        resumed = []

        @contextmanager
        def suspend():
            # Like Textual's, which resumes only when the block ends without an exception.
            yield
            resumed.append(True)

        self.host.pick_folder = Mock(side_effect=[ValueError("boom"), RuntimeError("fzf が見つかりません。")])
        async with self.app.run_test(size=(60, 24)) as pilot:
            await self.settle(pilot)
            await pilot.press("n")
            with patch.object(self.app, "suspend", side_effect=suspend), \
                    patch.object(self.app, "notify") as notify:
                await pilot.press("ctrl+t", "ctrl+t")
                self.assertEqual(resumed, [True, True])
                self.assertEqual([call.args[0] for call in notify.call_args_list],
                                 ["boom", "fzf が見つかりません。"])
                with patch.object(self.app, "suspend", side_effect=SuspendNotSupported("no")):
                    await pilot.press("ctrl+t")
                self.assertIn("fzf を起動できません", notify.call_args.args[0])
            self.assertTrue(self.app.is_running)
            self.assertIsInstance(self.app.screen, tui_app.Launch)

    async def test_new_preserves_saved_path_and_trims_manual_input(self):
        folder = "/work/saved "
        self.settings.set("launch_cwd", folder)
        async with self.app.run_test(size=(60, 24)) as pilot:
            await self.settle(pilot)
            await pilot.press("n", "enter")
            await self.settle(pilot)
            self.assertIn(("start", "claude", folder, None), self.host.calls)
            await pilot.press("n")
            self.app.screen.query_one("#cwd", Input).value = "  /work/manual  "
            await pilot.press("enter")
            await self.settle(pilot)
            self.assertIn(("start", "claude", "/work/manual", None), self.host.calls)

    async def test_new_stop_detach_messages_help_errors_quit(self):
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            await pilot.press("X")
            await self.settle(pilot)
            await pilot.press("tab", "enter")
            await self.settle(pilot)
            self.assertIn(("kill", "t-run"), self.host.calls)
            # One terminal ends without asking.
            self.host.calls.clear()
            await self.go(pilot, "run")
            await pilot.press("x")
            await self.settle(pilot)
            self.assertEqual(len(self.app.screen_stack), 1)
            self.assertIn(("kill", "t-run"), self.host.calls)
            await pilot.press("n")
            await self.settle(pilot)
            await pilot.press("enter")
            await self.settle(pilot)
            self.assertIn(("start", "claude", "/tmp", None), self.host.calls)
            for key in ("m", "question_mark"):
                await pilot.press(key)
                await self.settle(pilot)
                self.assertEqual(len(self.app.screen_stack), 2)
                self.assertEqual(self.host.calls[-1], ("zoom", True))
                await pilot.press("escape")
                await self.settle(pilot)
                self.assertEqual(self.host.calls[-1], ("zoom", False))
            # A zoom made with F10 stays after a dialog closes.
            self.host.zoomed = True
            await pilot.press("question_mark")
            await self.settle(pilot)
            await pilot.press("escape")
            await self.settle(pilot)
            self.assertTrue(self.host.zoomed)
            self.client.errors = {"codex": "boom"}
            await pilot.press("u")
            await self.settle(pilot)
            self.assertEqual(len(self.app.screen_stack), 2)
            await pilot.press("d")
            await self.settle(pilot)
            self.assertEqual(self.app.errors, {})
            await pilot.press("d", "q")
            self.assertIn(("detach",), self.host.calls)
            self.assertIn(("quit",), self.host.calls)


if __name__ == "__main__":
    unittest.main()
