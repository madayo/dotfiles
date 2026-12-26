"""Run from apps with python -m unittest session-dashboard.test_terminal."""
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
import unittest.mock
from unittest.mock import patch

from . import app, state, terminal


class TerminalNameTests(unittest.TestCase):
    def test_only_names_made_by_the_dashboard_are_accepted(self):
        self.assertEqual(terminal.provider_of("sd-claude-0123abcd"), "claude")
        self.assertEqual(terminal.provider_of("sd-codex-0123abcd"), "codex")
        for name in ("claude", "sd-bash-0123abcd", "sd-claude-0123ABCD", "sd-claude-0123abcd ", "sd-claude-0123abcd:0", None, 5):
            with self.subTest(name=name), self.assertRaises(ValueError):
                terminal.provider_of(name)


class StartValidationTests(unittest.TestCase):
    def test_start_rejects_bad_requests_before_running_tmux(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(terminal, "tmux") as tmux:
            for provider, cwd, resume in (
                ("bash", directory, None),
                ("claude", "relative/path", None),
                ("claude", str(Path(directory) / "missing"), None),
                ("claude", directory, "-rf"),
                ("claude", directory, "a b"),
                ("codex", directory, "x;y"),
                ("codex", directory, ""),
            ):
                with self.subTest(provider=provider, cwd=cwd, resume=resume), self.assertRaises(ValueError):
                    terminal.start(provider, cwd, resume)
            tmux.assert_not_called()

    def test_start_and_resume_commands_by_product(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(terminal.shutil, "which", return_value="/bin/cli"), \
                patch.object(terminal, "sync_environment"), \
                patch.object(terminal, "tmux") as tmux:
            tmux.return_value.returncode = 0
            terminal.start("claude", directory, "abc-123")
            terminal.start("codex", directory, "abc-123")
            terminal.start("claude", directory)
            terminal.start("codex", directory)
        commands = [list(call.args[call.args.index("--") + 1:]) for call in tmux.call_args_list if "--" in call.args]
        self.assertEqual(commands, [
            ["claude", "--resume", "abc-123"],
            ["codex", "--no-daemon", "resume", "abc-123"],
            ["claude"],
            ["codex", "--no-daemon"],
        ])

    def test_a_resumed_terminal_remembers_which_session_it_runs(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(terminal.shutil, "which", return_value="/bin/cli"), \
                patch.object(terminal, "sync_environment"), \
                patch.object(terminal, "tmux") as tmux:
            tmux.return_value.returncode = 0
            name = terminal.start("claude", directory, "abc-123")
            terminal.start("claude", directory)
        remembered = [call.args for call in tmux.call_args_list if "@resume" in call.args]
        self.assertEqual(remembered, [("set-option", "-t", f"={name}:", "@resume", "abc-123")])

    def test_directory_is_the_clients_not_a_tmux_format(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(terminal.shutil, "which", return_value="/bin/cli"), \
                patch.object(terminal, "sync_environment"), \
                patch.object(terminal, "tmux") as tmux:
            tmux.return_value.returncode = 0
            terminal.start("claude", directory)
        self.assertNotIn("-c", tmux.call_args.args)
        self.assertEqual(tmux.call_args.kwargs["cwd"], directory)


class ListTests(unittest.TestCase):
    def result(self, returncode, stderr="", stdout=""):
        return unittest.mock.Mock(returncode=returncode, stderr=stderr, stdout=stdout)

    def test_no_server_means_no_terminals_but_other_failures_are_not_hidden(self):
        with patch.object(terminal.shutil, "which", return_value="/bin/tmux"):
            for message in ("no server running on /tmp/tmux-1000/session-dashboard", "error connecting to /tmp/x (No such file or directory)"):
                with patch.object(terminal, "tmux", return_value=self.result(1, message)):
                    self.assertEqual(terminal.terminals(), [])
            with patch.object(terminal, "tmux", return_value=self.result(1, "protocol version mismatch")), \
                    self.assertRaises(RuntimeError):
                terminal.terminals()

    def test_a_process_table_that_was_passed_in_is_used_and_not_read_again(self):
        listing = "sd-claude-0123abcd\t10\t5\t0\t\t\n"
        table = {10: (1, 100), 11: (10, 50)}
        with patch.object(terminal.shutil, "which", return_value="/bin/tmux"), \
                patch.object(terminal, "tmux", return_value=self.result(0, stdout=listing)), \
                patch.object(terminal, "process_table", side_effect=AssertionError("read again")), \
                patch.object(terminal.os, "readlink", return_value="/work"):
            (item,) = terminal.terminals((), table)
        self.assertEqual(item["memoryKb"], 150)

    def test_a_machine_without_tmux_has_no_terminals(self):
        with patch.object(terminal.shutil, "which", return_value=None):
            self.assertEqual(terminal.terminals(), [])

    def test_starting_without_tmux_says_so(self):
        with patch.object(terminal.subprocess, "run", side_effect=FileNotFoundError), \
                self.assertRaisesRegex(RuntimeError, "tmux"):
            terminal.tmux("list-sessions")


class EnvironmentTests(unittest.TestCase):
    def test_dashboard_and_launcher_settings_stay_out_of_terminals(self):
        environment = {"PATH": "/bin", "PYTHONPATH": "/app", "PYTHONDONTWRITEBYTECODE": "1", "CLAUDECODE": "1",
                       "CLAUDE_CODE_ENTRYPOINT": "cli", "CODEX_THREAD_ID": "t", "CLAUDE_CONFIG_DIR": "/c",
                       "SESSION_DASHBOARD_STATE_DIR": "/s"}
        with patch.dict(os.environ, environment, clear=True):
            self.assertEqual(terminal.clean_env(),
                             {"PATH": "/bin", "CLAUDE_CONFIG_DIR": "/c", "SESSION_DASHBOARD_STATE_DIR": "/s"})


@unittest.skipUnless(shutil.which("tmux") and shutil.which("setsid"), "tmux is not installed")
class RealTmuxTests(unittest.TestCase):
    """Run the real tmux against a throwaway server, with a fake CLI that shows its environment and echoes input."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        fake = self.root / "bin"
        fake.mkdir()
        cli = fake / "claude"
        cli.write_text('#!/bin/bash\nenv > "$FAKE_ENV_OUT"\n[ -n "$FAKE_FAIL" ] && { echo "boom"; exit "$FAKE_FAIL"; }\nexec cat\n')
        cli.chmod(cli.stat().st_mode | stat.S_IXUSR)
        self.enterContext(patch.object(terminal, "SERVER", f"sd-test-{os.getpid()}"))
        self.enterContext(patch.dict(os.environ, {
            "PATH": f"{fake}:{os.environ['PATH']}", "FAKE_ENV_OUT": str(self.root / "env.txt"),
            "PYTHONPATH": "/dashboard", "CLAUDECODE": "1", "TEST_MARKER": str(self.root / "marker"),
        }))
        self.addCleanup(lambda: terminal.tmux("kill-server"))

    def wait_for(self, condition, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.05)
        return False

    def test_a_path_with_tmux_formats_is_used_as_it_is(self):
        # A tmux format in the path would run this command, which creates the marker file.
        marker = self.root / "marker"
        work = self.root / "work#(touch $TEST_MARKER)#P"
        work.mkdir()
        name = terminal.start("claude", str(work))
        self.assertTrue(self.wait_for(lambda: terminal.terminals()))
        pane = terminal.tmux("list-panes", "-a", "-F", "#{pane_pid}").stdout.split()[0]
        self.assertEqual(os.readlink(f"/proc/{pane}/cwd"), str(work))
        self.assertFalse(marker.exists())
        self.assertTrue(terminal.exists(name))

    def test_the_cli_does_not_see_the_dashboards_environment(self):
        terminal.start("claude", str(self.root))
        self.assertTrue(self.wait_for((self.root / "env.txt").exists))
        self.assertTrue(self.wait_for(lambda: "FAKE_ENV_OUT" in (self.root / "env.txt").read_text()))
        shown = (self.root / "env.txt").read_text()
        self.assertNotIn("PYTHONPATH", shown)
        self.assertNotIn("CLAUDECODE", shown)

    def test_a_server_started_with_an_older_environment_gives_new_sessions_the_current_one(self):
        # A tmux server that the dashboard (or a CLI) started earlier keeps the environment it began with.
        subprocess.run(["tmux", "-L", terminal.SERVER, "-f", "/dev/null", "new-session", "-d", "-s", "old", "sleep", "60"],
                       check=True, env=os.environ.copy())
        self.assertIn("PYTHONPATH=/dashboard", terminal.tmux("show-environment", "-g").stdout)
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "/new-config"}):
            terminal.start("claude", str(self.root))
            self.assertTrue(self.wait_for(lambda: "FAKE_ENV_OUT" in ((self.root / "env.txt").read_text() if (self.root / "env.txt").exists() else "")))
        shown = (self.root / "env.txt").read_text()
        self.assertNotIn("PYTHONPATH", shown)
        self.assertNotIn("CLAUDECODE", shown)
        self.assertIn("CLAUDE_CONFIG_DIR=/new-config", shown)

    def test_a_path_with_tabs_and_newlines_does_not_hide_the_terminal(self):
        work = self.root / "a\tb\nc"
        work.mkdir()
        name = terminal.start("claude", str(work))
        self.assertTrue(self.wait_for(lambda: terminal.terminals()))
        (item,) = terminal.terminals()
        self.assertEqual((item["name"], item["cwd"], item["exited"]), (name, str(work), None))

    def test_a_cli_that_fails_stays_visible_until_it_is_ended(self):
        with patch.dict(os.environ, {"FAKE_FAIL": "3"}):
            name = terminal.start("claude", str(self.root), "abc-123")
        self.assertTrue(self.wait_for(lambda: any(item["exited"] is not None for item in terminal.terminals())))
        (item,) = terminal.terminals()
        self.assertEqual((item["name"], item["exited"], item["memoryKb"], item["resume"]), (name, 3, 0, "abc-123"))
        self.assertTrue(terminal.exists(name))
        terminal.kill(name)
        self.assertEqual(terminal.terminals(), [])

    def test_an_ended_terminal_is_gone(self):
        name = terminal.start("claude", str(self.root))
        self.assertTrue(terminal.exists(name))
        terminal.kill(name)
        self.assertFalse(terminal.exists(name))

    def test_a_resumed_terminal_reports_the_session_it_was_started_for(self):
        terminal.start("claude", str(self.root), "abc-123")
        self.assertTrue(self.wait_for(lambda: terminal.terminals()))
        self.assertEqual(terminal.terminals()[0]["resume"], "abc-123")


class DeleteErrorTests(unittest.TestCase):
    def test_an_attached_thread_is_explained_and_the_original_error_is_kept(self):
        original = RuntimeError("JSON-RPC -32600: cannot delete thread while attached thread 01a2-b exists; "
                                "delete the attached thread first")
        explained = app.explain_delete_error(original)
        self.assertIsInstance(explained, app.Conflict)
        self.assertIn("01a2-b", str(explained))
        self.assertIn("先に", str(explained))
        self.assertIn(str(original), str(explained))

    def test_other_errors_are_not_changed(self):
        original = RuntimeError("JSON-RPC -32603: something else")
        self.assertIs(app.explain_delete_error(original), original)


class SessionMemoryTests(unittest.TestCase):
    def test_memory_adds_the_process_and_its_descendants_and_keeps_the_larger_candidate(self):
        table = {1: (0, 10), 10: (1, 100), 11: (10, 50), 20: (1, 70), 30: (1, 5)}
        candidates = [("claude", "a", 10, 1), ("claude", "a", 20, 2), ("codex", "b", 30, 3), ("codex", "gone", 99, 4)]
        self.assertEqual(sorted(terminal.session_memory(candidates, table)),
                         [["claude", "a", 150], ["codex", "b", 5], ["codex", "gone", 0]])


class SessionMatchTests(unittest.TestCase):
    def test_process_tree_collects_descendants_only(self):
        table = {1: (0, 10), 10: (1, 20), 11: (10, 30), 12: (11, 40), 20: (1, 50)}
        self.assertEqual(terminal.process_tree(10, table), {10, 11, 12})

    def test_session_is_found_through_a_child_process(self):
        tree = {10, 11}
        candidates = [("claude", "old", 11, 5), ("claude", "current", 11, terminal.REGISTRY_RANK),
                      ("codex", "other-product", 11, 9), ("claude", "elsewhere", 99, 9)]
        self.assertEqual(terminal.match_session("claude", tree, candidates), "current")
        self.assertEqual(terminal.match_session("codex", tree, candidates), "other-product")
        self.assertIsNone(terminal.match_session("claude", {50}, candidates))

    def test_the_process_table_includes_this_process(self):
        table = terminal.process_table()
        self.assertIn(os.getpid(), terminal.process_tree(os.getppid(), table))
        self.assertGreater(table[os.getpid()][1], 0)


class DashboardTerminalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(state, "ROOT", Path(tmp.name)))
        self.runtime = {"open": [], "codexChoices": [], "codexDeletionLocks": [], "claudeSessions": [], "terminals": [], "memory": []}
        self.enterContext(patch.object(app.history, "bridge", return_value=self.runtime))
        self.dashboard = app.Dashboard()
        self.enterContext(patch.object(self.dashboard, "sync"))
        self.enterContext(patch.object(self.dashboard.loaded_codex, "snapshot", return_value=({}, None)))
        self.dashboard.histories["codex"]["s"] = {
            "id": "s", "provider": "codex", "title": "t", "project": "", "branch": None,
            "created": 1, "updated": 1, "nativeActive": False,
        }

    def test_a_review_subagent_row_keeps_its_mark_and_is_stopped_like_any_history(self):
        self.dashboard.histories["codex"]["r"] = {
            "id": "r", "provider": "codex", "title": "review", "project": "", "branch": None,
            "created": 1, "updated": 2, "nativeActive": False, "subagent": "review",
        }
        row = self.row("r")
        self.assertEqual(row["subagent"], "review")
        self.assertEqual(row["status"], "history_only")
        self.assertTrue(row["historyAvailable"])
        self.assertNotIn("subagent", self.row("s"))

    def test_a_failure_to_list_subagents_is_shown_as_a_notice_not_as_a_broken_codex(self):
        with patch.object(app.history, "subagent_error", "TimeoutError: timed out"):
            data = self.dashboard.rows()
        self.assertEqual(data["errors"]["codex-subagents"], "TimeoutError: timed out")
        self.assertNotIn("codex", data["errors"])
        self.assertNotIn("codex-subagents", self.dashboard.rows()["errors"])

    def test_a_row_knows_the_terminal_that_runs_it(self):
        terminals = [
            {"name": "sd-codex-0123abcd", "provider": "codex", "cwd": "/", "created": 1, "memoryKb": 10, "session": ["codex", "s"]},
            {"name": "sd-claude-0123abcd", "provider": "claude", "cwd": "/", "created": 2, "memoryKb": 20, "session": None},
        ]
        self.assertIsNone(self.row("s")["terminal"])
        self.runtime["terminals"] = terminals
        data = self.dashboard.rows()
        self.assertEqual(self.row("s")["terminal"], "sd-codex-0123abcd")
        self.assertEqual(self.row("s")["memoryKb"], 10)
        # A terminal whose session is not known yet is still listed.
        self.assertEqual(data["terminals"], terminals)

    def row(self, session_id):
        return next(row for row in self.dashboard.rows()["sessions"] if row["id"] == session_id)

    def test_a_terminal_without_a_session_row_gets_a_row_of_its_own(self):
        self.runtime["terminals"] = [
            {"name": "sd-claude-0123abcd", "provider": "claude", "cwd": "/work", "created": 5, "memoryKb": 20,
             "session": None, "exited": None},
            {"name": "sd-claude-4567abcd", "provider": "claude", "cwd": "", "created": 6, "memoryKb": 0,
             "session": None, "exited": 3},
        ]
        rows = {row["terminal"]: row for row in self.dashboard.rows()["sessions"] if row.get("terminalOnly")}
        self.assertEqual(rows["sd-claude-0123abcd"]["status"], "terminal_starting")
        self.assertEqual(rows["sd-claude-0123abcd"]["memoryKb"], 20)
        self.assertEqual(rows["sd-claude-4567abcd"]["status"], "terminal_exited")
        for row in rows.values():
            self.assertFalse(row["historyAvailable"])
            self.assertTrue(row["active"])
        # The session row itself is not a terminal-only row.
        self.assertFalse(self.row("s").get("terminalOnly"))

    def test_a_session_run_by_a_cli_shows_the_memory_of_its_process(self):
        self.runtime["memory"] = [["codex", "s", 4096], ["claude", "other", 1]]
        self.assertEqual(self.row("s")["memoryKb"], 4096)
        self.assertIsNone(self.row("s")["terminal"])
        del self.runtime["memory"]
        self.assertIsNone(self.row("s")["memoryKb"])

    def test_older_bridge_without_terminals_still_works(self):
        del self.runtime["terminals"]
        self.assertEqual(self.dashboard.rows()["terminals"], [])

    def test_rows_keep_their_terminal_while_the_list_is_unknown(self):
        self.runtime["terminals"] = [
            {"name": "sd-codex-0123abcd", "provider": "codex", "cwd": "/", "created": 1, "memoryKb": 10,
             "session": ["codex", "s"], "exited": None}]
        self.assertEqual(self.row("s")["terminal"], "sd-codex-0123abcd")
        self.runtime["terminals"] = None
        self.assertEqual(self.row("s")["terminal"], "sd-codex-0123abcd")
        self.runtime["terminals"] = []
        self.assertIsNone(self.row("s")["terminal"])

    def test_an_unknown_terminal_list_is_not_reported_as_empty(self):
        self.runtime["terminals"] = None
        self.assertIsNone(self.dashboard.rows()["terminals"])
        self.assertIsNone(self.dashboard.rows()["sessions"][0]["terminal"])


if __name__ == "__main__":
    unittest.main()
