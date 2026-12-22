"""Run from apps with python -m unittest session-dashboard.test_terminal."""
from http import HTTPStatus
import fcntl
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import termios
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

    def test_resume_command_differs_by_product(self):
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(terminal.shutil, "which", return_value="/bin/cli"), \
                patch.object(terminal, "tmux") as tmux:
            tmux.return_value.returncode = 0
            terminal.start("claude", directory, "abc-123")
            terminal.start("codex", directory, "abc-123")
            terminal.start("claude", directory)
        commands = [list(call.args[call.args.index("--") + 1:]) for call in tmux.call_args_list]
        self.assertEqual(commands, [["claude", "--resume", "abc-123"], ["codex", "resume", "abc-123"], ["claude"]])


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
        self.runtime = {"open": [], "codexChoices": [], "codexDeletionLocks": [], "claudeSessions": [], "terminals": []}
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
        self.assertIsNone(self.dashboard.rows()["sessions"][0]["terminal"])
        self.runtime["terminals"] = terminals
        data = self.dashboard.rows()
        self.assertEqual(data["sessions"][0]["terminal"], "sd-codex-0123abcd")
        # A terminal whose session is not known yet is still listed.
        self.assertEqual(data["terminals"], terminals)

    def test_older_bridge_without_terminals_still_works(self):
        del self.runtime["terminals"]
        self.assertEqual(self.dashboard.rows()["terminals"], [])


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


class FakeRequest:
    def __init__(self, payload, content_type="application/json"):
        body = json.dumps(payload).encode()
        self.headers = {"Content-Type": content_type, "Content-Length": str(len(body))}
        self.rfile = io.BytesIO(body)
        self.responses = []

    def respond(self, status, data):
        self.responses.append((status, data))


class TerminalPostTests(unittest.TestCase):
    def setUp(self):
        self.application = app.Application.__new__(app.Application)
        self.application.dashboard = unittest.mock.MagicMock()
        self.application.streams = app.TerminalStreams()
        self.bridge = self.enterContext(patch.object(app.history, "bridge", return_value={"name": "sd-claude-0123abcd"}))

    def post(self, payload, **options):
        request = FakeRequest(payload, **options)
        self.application.terminal_post(request)
        return request.responses[0]

    def test_resume_starts_in_the_sessions_own_directory(self):
        self.application.dashboard.lookup.return_value = {"project": "/work/app"}
        status, data = self.post({"action": "start", "provider": "claude", "resume": "abc-1", "cwd": "/etc"})
        self.assertEqual((status, data), (HTTPStatus.OK, {"name": "sd-claude-0123abcd"}))
        self.application.dashboard.lookup.assert_called_once_with("claude", "abc-1")
        self.bridge.assert_called_once_with("term/start", provider="claude", cwd="/work/app", resume="abc-1")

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


if __name__ == "__main__":
    unittest.main()
