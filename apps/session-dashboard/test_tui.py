"""Tests of how the terminal UI opens a session; they start no tmux server and read no real session."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tui  # noqa: E402


def row(**values):
    return {
        "id": "a1", "provider": "claude", "title": "題名", "project": "/work/app", "status": "history_only",
        "active": False, "nativeActive": False, "historyAvailable": True, "terminal": None, **values,
    }


class OpenPlanTest(unittest.TestCase):
    def test_attaches_to_own_terminal(self):
        self.assertEqual(tui.open_plan(row(terminal="t", active=True), []), ("attach", "t"))

    def test_refuses_session_open_elsewhere(self):
        self.assertEqual(tui.open_plan(row(active=True), [])[0], "refuse")
        self.assertEqual(tui.open_plan(row(nativeActive=True), [])[0], "refuse")

    def test_attaches_instead_of_resuming_twice(self):
        listed = [{"name": "t", "provider": "claude", "resume": "a1"}]
        self.assertEqual(tui.open_plan(row(), listed), ("attach", "t"))

    def test_resumes_only_with_history(self):
        self.assertEqual(tui.open_plan(row(), []), ("resume", None))
        self.assertEqual(tui.open_plan(row(historyAvailable=False), [])[0], "refuse")


if __name__ == "__main__":
    unittest.main()
