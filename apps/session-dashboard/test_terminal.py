"""Run from apps with python -m unittest session-dashboard.test_terminal."""
from http import HTTPStatus
import fcntl
import io
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import struct
import subprocess
import tempfile
import termios
import threading
import time
import unittest
import unittest.mock
from unittest.mock import patch

from server import Handler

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

    def test_a_resumed_terminal_reports_the_session_it_was_started_for(self):
        terminal.start("claude", str(self.root), "abc-123")
        self.assertTrue(self.wait_for(lambda: terminal.terminals()))
        self.assertEqual(terminal.terminals()[0]["resume"], "abc-123")

    def test_input_reaches_the_cli_and_detaching_leaves_it_running(self):
        name = terminal.start("claude", str(self.root))
        dashboard, bridge = socket.socketpair()
        self.addCleanup(dashboard.close)
        self.addCleanup(bridge.close)
        worker = threading.Thread(target=terminal.relay, args=(bridge, name, 80, 24), daemon=True)
        worker.start()
        dashboard.settimeout(5)
        self.assertEqual(dashboard.recv(100), b'{"result": true}\n')
        terminal.send_input(dashboard, "hello-from-test\n")
        received = b""
        while b"hello-from-test" not in received:
            received += dashboard.recv(65536)
        dashboard.close()
        worker.join(5)
        self.assertFalse(worker.is_alive())
        self.assertTrue(terminal.exists(name))
        terminal.kill(name)
        self.assertFalse(terminal.exists(name))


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


class FrameTests(unittest.TestCase):
    def test_input_and_resize_frames_reach_the_terminal(self):
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        data = terminal.frame(b"I", b"ls\n") + terminal.frame(b"R", struct.pack(">HH", 100, 30))
        rest = terminal.apply_frames(data + terminal.frame(b"I", b"partial")[:-3], master)
        self.assertEqual(os.read(slave, 100), b"ls\n")
        rows, cols, _, _ = struct.unpack("HHHH", fcntl.ioctl(slave, termios.TIOCGWINSZ, b"\0" * 8))
        self.assertEqual((cols, rows), (100, 30))
        # The cut-off frame waits for the rest of its bytes.
        self.assertEqual(rest, terminal.frame(b"I", b"partial")[:-3])

    def test_oversized_frames_are_refused(self):
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        with self.assertRaises(ValueError):
            terminal.apply_frames(terminal.FRAME_HEADER.pack(b"I", terminal.MAX_FRAME + 1), master)

    def test_size_is_kept_in_range(self):
        self.assertEqual(terminal.window_size(0, 0), (10, 5))
        self.assertEqual(terminal.window_size(9999, 9999), (500, 200))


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


class StreamRegistryTests(unittest.TestCase):
    def test_unknown_streams_are_reported_and_removed_ones_closed(self):
        streams = app.TerminalStreams()
        closed = []

        class Connection:
            def close(self):
                closed.append(True)

        stream_id = streams.add(Connection())
        sent = []
        streams.send(stream_id, sent.append)
        self.assertEqual(len(sent), 1)
        streams.remove(stream_id)
        self.assertEqual(closed, [True])
        with self.assertRaises(FileNotFoundError):
            streams.send(stream_id, sent.append)
        streams.remove(stream_id)

    def test_a_failed_send_drops_the_connection_so_a_partial_frame_is_never_continued(self):
        streams = app.TerminalStreams()
        closed = []

        class Connection:
            def close(self):
                closed.append(True)

        stream_id = streams.add(Connection())

        def timeout(connection):
            raise TimeoutError

        with self.assertRaises(TimeoutError):
            streams.send(stream_id, timeout)
        self.assertEqual(closed, [True])
        with self.assertRaises(FileNotFoundError):
            streams.send(stream_id, lambda connection: None)


class FakeRequest:
    def __init__(self, payload, content_type="application/json", cookie=None):
        body = json.dumps(payload).encode()
        self.headers = {"Content-Type": content_type, "Content-Length": str(len(body))}
        if cookie:
            self.headers["Cookie"] = cookie
        self.rfile = io.BytesIO(body)
        self.responses = []

    def respond(self, status, data):
        self.responses.append((status, data))


class TerminalPostTests(unittest.TestCase):
    def setUp(self):
        self.application = app.Application.__new__(app.Application)
        self.application.dashboard = unittest.mock.MagicMock()
        self.application.dashboard.lookup.return_value = {"project": "/work/app", "nativeActive": False}
        self.application.dashboard.state.return_value = ({}, {}, set(), set(), {}, set(), [], None, {})
        self.application.streams = app.TerminalStreams()
        self.application.resuming = {}
        self.application.resuming_lock = threading.Lock()
        self.bridge = self.enterContext(patch.object(app.history, "bridge", return_value={"name": "sd-claude-0123abcd"}))
        self.authorized = self.enterContext(patch.object(app, "terminal_authorized", return_value=True))

    def post(self, payload, **options):
        request = FakeRequest(payload, **options)
        self.application.terminal_post(request)
        return request.responses[0]

    def test_resume_starts_in_the_sessions_own_directory(self):
        status, data = self.post({"action": "start", "provider": "claude", "resume": "abc-1", "cwd": "/etc"})
        self.assertEqual((status, data), (HTTPStatus.OK, {"name": "sd-claude-0123abcd"}))
        self.application.dashboard.lookup.assert_called_once_with("claude", "abc-1")
        self.bridge.assert_called_once_with("term/start", provider="claude", cwd="/work/app", resume="abc-1")

    def test_a_session_that_is_open_or_starting_is_not_resumed_again(self):
        self.application.dashboard.state.return_value = ({}, {}, {("claude", "abc-1")}, set(), {}, set(), [], None, {})
        self.assertEqual(self.post({"action": "start", "provider": "claude", "resume": "abc-1"})[0],
                         HTTPStatus.SERVICE_UNAVAILABLE)
        self.application.dashboard.state.return_value = ({}, {}, set(), set(), {}, set(), [], None, {})
        self.application.dashboard.lookup.return_value = {"project": "/work/app", "nativeActive": True}
        self.assertEqual(self.post({"action": "start", "provider": "claude", "resume": "abc-1"})[0],
                         HTTPStatus.SERVICE_UNAVAILABLE)
        self.application.dashboard.lookup.return_value = {"project": "/work/app", "nativeActive": False}
        self.assertEqual(self.post({"action": "start", "provider": "claude", "resume": "abc-1"})[0], HTTPStatus.OK)
        # The first one is still starting: a double click must not start a second CLI.
        self.assertEqual(self.post({"action": "start", "provider": "claude", "resume": "abc-1"})[0],
                         HTTPStatus.SERVICE_UNAVAILABLE)
        self.assertEqual(self.bridge.call_count, 1)

    def test_a_session_already_running_in_a_terminal_is_not_resumed_again(self):
        running = {"name": "sd-claude-0123abcd", "provider": "claude", "resume": "abc-1"}
        self.application.dashboard.state.return_value = ({}, {}, set(), set(), {}, set(), [running], None, {})
        self.assertEqual(self.post({"action": "start", "provider": "claude", "resume": "abc-1"})[0],
                         HTTPStatus.SERVICE_UNAVAILABLE)
        self.assertEqual(self.post({"action": "start", "provider": "codex", "resume": "abc-1"})[0], HTTPStatus.OK)
        self.assertEqual(self.bridge.call_count, 1)

    def test_a_failed_start_can_be_tried_again(self):
        self.bridge.side_effect = RuntimeError("no tmux")
        self.assertEqual(self.post({"action": "start", "provider": "claude", "resume": "abc-1"})[0],
                         HTTPStatus.SERVICE_UNAVAILABLE)
        self.bridge.side_effect = None
        self.bridge.return_value = {"name": "sd-claude-0123abcd"}
        self.assertEqual(self.post({"action": "start", "provider": "claude", "resume": "abc-1"})[0], HTTPStatus.OK)

    def test_new_session_uses_the_requested_directory(self):
        status, _ = self.post({"action": "start", "provider": "codex", "cwd": "/work/app"})
        self.assertEqual(status, HTTPStatus.OK)
        self.bridge.assert_called_once_with("term/start", provider="codex", cwd="/work/app", resume=None)

    def test_bad_requests_are_refused_without_reaching_the_bridge(self):
        self.assertEqual(self.post({"action": "start", "provider": "claude", "cwd": "/"}, content_type="text/plain")[0],
                         HTTPStatus.FORBIDDEN)
        self.assertEqual(self.post({"action": "shell"})[0], HTTPStatus.BAD_REQUEST)
        self.assertEqual(self.post({"action": "kill", "name": "sd-bash-0123abcd"})[0], HTTPStatus.BAD_REQUEST)
        self.assertEqual(self.post({"action": "input", "stream": "s", "data": 5})[0], HTTPStatus.BAD_REQUEST)
        self.assertEqual(self.post({"action": "input", "stream": "missing", "data": "x"})[0], HTTPStatus.NOT_FOUND)
        self.bridge.assert_not_called()

    def test_without_the_token_cookie_nothing_runs(self):
        self.authorized.return_value = False
        status, data = self.post({"action": "start", "provider": "claude", "cwd": "/work/app"})
        self.assertEqual(status, HTTPStatus.UNAUTHORIZED)
        self.assertIn("トークン", data["error"])
        self.bridge.assert_not_called()


class TokenTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(patch.object(app.dashboard_state, "ROOT", self.root))

    def request(self, cookie=None):
        return FakeRequest({}, cookie=cookie)

    def test_there_is_no_access_without_a_token_file(self):
        self.assertFalse(app.terminal_authorized(self.request(f"{app.TOKEN_COOKIE}=x")))
        (self.root / app.TOKEN_FILE).write_text("\n")
        self.assertFalse(app.terminal_authorized(self.request(f"{app.TOKEN_COOKIE}=")))

    def test_only_the_cookie_with_the_right_token_is_accepted(self):
        (self.root / app.TOKEN_FILE).write_text("secret-token\n")
        self.assertTrue(app.terminal_authorized(self.request(f"a=b; {app.TOKEN_COOKIE}=secret-token")))
        for cookie in (None, "", "a=b", f"{app.TOKEN_COOKIE}=secret-token2", f"{app.TOKEN_COOKIE}=Secret-Token", "\x00=\x01;;="):
            with self.subTest(cookie=cookie):
                self.assertFalse(app.terminal_authorized(self.request(cookie)))

    def test_cookies_of_other_local_servers_do_not_lock_the_dashboard_out(self):
        (self.root / app.TOKEN_FILE).write_text("secret-token\n")
        for others in ("x=a b", "a[b]=1", "=1", "Path=/", 'x={"a":1}', "expires=Wed, 01 Jan 2031 00:00:00 GMT", "x"):
            for cookie in (f"{others}; {app.TOKEN_COOKIE}=secret-token", f"{app.TOKEN_COOKIE}=secret-token; {others}"):
                with self.subTest(cookie=cookie):
                    self.assertTrue(app.terminal_authorized(self.request(cookie)))

    def test_login_sets_a_strict_http_only_cookie_and_redirects(self):
        (self.root / app.TOKEN_FILE).write_text("secret-token\n")
        application = app.Application.__new__(app.Application)

        class Request:
            def __init__(self):
                self.sent = []

            def send_response(self, status):
                self.sent.append(("status", status))

            def send_header(self, name, value):
                self.sent.append((name, value))

            def end_headers(self):
                self.sent.append(("end", None))

            def respond(self, status, data):
                self.sent.append(("respond", status))

        wrong = Request()
        application.terminal_login(wrong, {"token": ["nope"]})
        self.assertEqual(wrong.sent, [("respond", HTTPStatus.FORBIDDEN)])
        right = Request()
        application.terminal_login(right, {"token": ["secret-token"]})
        sent = dict(right.sent)
        self.assertEqual(sent["status"], HTTPStatus.SEE_OTHER)
        self.assertEqual(sent["Location"], "/session-dashboard/")
        for part in (f"{app.TOKEN_COOKIE}=secret-token", "HttpOnly", "SameSite=Strict", "Path=/session-dashboard/"):
            self.assertIn(part, sent["Set-Cookie"])


class ContentSecurityPolicyTests(unittest.TestCase):
    def policy(self, path, apps):
        handler = unittest.mock.Mock(path=path, server=unittest.mock.Mock(apps=apps))
        return Handler.content_security_policy(handler)

    def test_only_an_app_that_asks_for_it_may_use_inline_styles(self):
        apps = {"session-dashboard": (None, app.Application.__new__(app.Application)), "other": (None, object())}
        self.assertIn("style-src 'self' 'unsafe-inline'", self.policy("/session-dashboard/app.css", apps))
        self.assertNotIn("unsafe-inline", self.policy("/other/", apps))
        self.assertNotIn("unsafe-inline", self.policy("/", apps))
        self.assertNotIn("unsafe-inline", self.policy("/missing/x", apps))


if __name__ == "__main__":
    unittest.main()
