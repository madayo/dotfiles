"""Tests of how the terminal UI opens a session; they start no tmux server and read no real session."""
import os
from pathlib import Path
import pty
import subprocess
import sys
import termios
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


def python(code):
    return [sys.executable, "-I", "-c", code]


class AttachTest(unittest.TestCase):
    """attach() runs the tmux client; these use a stand-in that leaves the tty raw, on a pty and not the real tty."""

    RAW = "import tty; tty.setraw(0)"
    RAW_AND_KILLED = "import os, signal, tty; tty.setraw(0); os.kill(os.getpid(), signal.SIGKILL)"

    def setUp(self):
        master, self.slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, self.slave)
        self.before = termios.tcgetattr(self.slave)

    def test_stand_in_really_leaves_the_tty_raw(self):
        subprocess.run(python(self.RAW), stdin=self.slave)
        self.assertNotEqual(termios.tcgetattr(self.slave), self.before)

    def test_puts_the_settings_back_after_the_client_leaves_them_raw(self):
        self.assertEqual(tui.attach(python(self.RAW), os.environ, tty=self.slave), 0)
        self.assertEqual(termios.tcgetattr(self.slave), self.before)

    def test_puts_the_settings_back_after_the_client_is_killed(self):
        self.assertEqual(tui.attach(python(self.RAW_AND_KILLED), os.environ, tty=self.slave), -9)
        self.assertEqual(termios.tcgetattr(self.slave), self.before)

    def test_passes_the_exit_code_through(self):
        self.assertEqual(tui.attach(python("raise SystemExit(3)"), os.environ, tty=self.slave), 3)

    def test_runs_without_a_tty(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)
        self.assertEqual(tui.attach(python("raise SystemExit(5)"), os.environ, tty=reader), 5)


if __name__ == "__main__":
    unittest.main()
