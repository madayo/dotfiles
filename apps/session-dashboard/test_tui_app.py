"""Drive the terminal UI with a fake API and fake terminals; needs textual (run with the venv's python)."""
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import tui_app
    import tui_client
    import tui_model as model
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
                     row("cui", status="idle", active=True), row("locked", deleteLocked=True)]
        self.calls = []
        self.errors = {}

    def sessions(self, force=False):
        return {"sessions": [dict(r) for r in self.rows], "errors": self.errors, "terminals": [],
                "syncedAt": int(time.time() * 1000)}

    def rate_limits(self, force=False):
        return {"claude": {"windows": {"5h": {"usedPercent": 40, "resetsAt": int(time.time()) + 3600}}},
                "codex": None, "errors": {}}

    def preview(self, row):
        return "preview " + row["id"]

    def recent_messages(self, row):
        return ["newest", "older"]

    def act(self, action, rows, value=None):
        self.calls.append((action, [r["id"] for r in rows], value))
        return [{"provider": r["provider"], "id": r["id"], "ok": True} for r in rows]


class FakeHost:
    def __init__(self):
        self.calls = []

    running = {}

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
        self.app = tui_app.Dashboard(self.client, self.host, tui_app.Settings(Path(directory.name) / "s.json"))

    async def settle(self, pilot):
        await pilot.pause(0.4)

    def ids(self):
        return [value["id"] for kind, value in self.app.entries.values() if kind == "row"]

    async def go(self, pilot, ident):
        listing = self.app.query_one("#sessions", OptionList)
        listing.highlighted = self.ids().index(ident)
        await self.settle(pilot)

    async def test_list_detail_and_usage(self):
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            self.assertEqual(self.ids(), ["run", "cui", "old", "locked"])
            self.assertIn("preview run", str(self.app.query_one("#detail-text").render()))
            self.assertIn("残り 60%", str(self.app.query_one("#usage").render()))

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

    async def test_cleanup_selects_and_skips_locked_rows(self):
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            await pilot.press("s")
            await self.settle(pilot)
            self.assertEqual(self.ids(), ["old", "locked"])
            self.assertIn(("zoom", True), self.host.calls)
            await pilot.press("asterisk", "delete")
            await self.settle(pilot)
            await pilot.press("tab", "enter")
            await self.settle(pilot)
            self.assertEqual(self.client.calls, [("delete", ["old"], None)])
            await pilot.press("equals_sign")
            await self.settle(pilot)
            self.app.screen.query_one(Input).value = "100"
            await pilot.press("enter")
            await self.settle(pilot)
            self.assertEqual(self.ids(), [])
            await pilot.press("s")
            self.assertIn(("zoom", False), self.host.calls)

    async def test_search_filters_grouping_and_reset(self):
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
            self.assertFalse(self.app.cleaning)
            self.assertEqual(self.ids(), ["run", "cui"])
            await pilot.press("r", "g")
            await self.settle(pilot)
            self.assertEqual(self.ids(), [])
            await pilot.press("enter")
            await self.settle(pilot)
            self.assertEqual(len(self.ids()), 4)

    async def test_new_stop_detach_messages_help_errors_quit(self):
        async with self.app.run_test(size=(60, 45)) as pilot:
            await self.settle(pilot)
            await pilot.press("X")
            await self.settle(pilot)
            await pilot.press("tab", "enter")
            await self.settle(pilot)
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
