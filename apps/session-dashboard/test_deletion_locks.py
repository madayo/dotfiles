from http import HTTPStatus
from importlib import import_module
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from . import app, codex_loaded, state


class DeletionLockTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, CODEX_HOME=tmp.name))
        self.enterContext(patch.object(state, "ROOT", self.home))

    def test_only_live_locks_propagate_to_ancestors(self):
        locks = self.home / "thread-writer-locks"
        locks.mkdir()
        (locks / "idle.lock").touch()
        child = locks / "child.lock"
        child.touch()
        stat = child.stat()
        key = f"{os.major(stat.st_dev):02x}:{os.minor(stat.st_dev):02x}:{stat.st_ino}"
        with patch.object(Path, "read_text", return_value=f"1: FLOCK ADVISORY WRITE 42 {key} 0 EOF") as proc:
            self.assertEqual(codex_loaded.deletion_locks(), {"child"})
            db = sqlite3.connect(self.home / "state_5.sqlite")
            self.addCleanup(db.close)
            with db:
                db.execute("CREATE TABLE thread_spawn_edges (parent_thread_id, child_thread_id)")
                db.execute("INSERT INTO thread_spawn_edges VALUES ('root','parent'), ('parent','child')")
            self.assertEqual(codex_loaded.deletion_locks(), {"root", "parent", "child"})
            proc.return_value = ""
            self.assertEqual(codex_loaded.deletion_locks(), set())

    def test_lock_acquired_after_display_prevents_delete(self):
        dashboard = app.Dashboard()
        item = {"provider": "codex", "id": "root", "updated": 1}
        dashboard.histories["codex"]["root"] = dict(item, nativeActive=False)
        runtime = {"open": [], "codexChoices": [], "codexDeletionLocks": []}
        self.enterContext(patch.object(app.history, "bridge", return_value=runtime))
        self.enterContext(patch.object(dashboard, "sync"))
        self.enterContext(patch.object(dashboard.loaded_codex, "snapshot", return_value=({}, None)))
        self.enterContext(patch.object(app, "flush_events", return_value=True))
        delete = self.enterContext(patch.object(app.history, "delete"))
        self.assertFalse(dashboard.rows()["sessions"][0]["deleteLocked"])
        runtime["codexDeletionLocks"] = ["root"]
        row = dashboard.rows()["sessions"][0]
        self.assertTrue(row["deleteLocked"])
        self.assertFalse(row["active"])
        self.assertIn("使用中", dashboard.mutate("delete", [item], None)[0]["error"])
        delete.assert_not_called()

    def attached_fixture(self):
        dashboard = app.Dashboard()
        item = {"provider": "codex", "id": "root", "updated": 1000}
        dashboard.histories["codex"]["root"] = dict(item, nativeActive=False)
        application = app.Application.__new__(app.Application)
        application.dashboard = dashboard
        self.enterContext(patch.object(dashboard, "sync"))
        self.enterContext(patch.object(app, "flush_events", return_value=True))
        threads = {
            side_id: {"id": side_id, "attachedToThreadId": "root", "forkedFromId": "root",
                      "threadSource": "tui_side_chat", "name": side_id, "updatedAt": 3}
            for side_id in ("open-side", "archived-side")
        }
        threads["root"] = {"id": "root", "updatedAt": 1}
        runtime = {"open": [], "codexChoices": [], "codexDeletionLocks": []}

        def response(method, **params):
            if method == "local/activity":
                return runtime
            if method == "thread/list":
                self.assertEqual(params["attachedToThreadId"], "root")
                if params["archived"]:
                    ids, cursor = ["archived-side"], None
                elif params["cursor"] is None:
                    ids, cursor = [], "next-page"
                else:
                    self.assertEqual(params["cursor"], "next-page")
                    ids, cursor = ["open-side"], None
                return {"data": [{"id": sid, "attachedToThreadId": "root", "updatedAt": threads[sid]["updatedAt"]}
                                 for sid in ids],
                        "nextCursor": cursor}
            if method == "thread/read":
                self.assertFalse(params["includeTurns"])
                return {"thread": threads[params["threadId"]]}
            self.assertEqual(method, "thread/delete")
            return {}

        bridge = self.enterContext(patch.object(app.history, "bridge", side_effect=response))
        return application, item, threads, runtime, bridge

    def test_confirmed_saved_side_chats_are_sent_in_one_delete(self):
        application, item, _, _, bridge = self.attached_fixture()
        with state.database() as conn:
            for session_id in ("root", "open-side", "archived-side", "unrelated"):
                key = ("codex", session_id)
                conn.execute("INSERT INTO activity (provider,id) VALUES (?,?)", key)
                conn.execute("INSERT INTO preferences (provider,id) VALUES (?,?)", key)
                conn.execute("INSERT INTO session_labels (provider,id,label) VALUES (?,?,'archive')", key)
                conn.execute("INSERT INTO codex_rollouts VALUES (?,'rollout')", (session_id,))
        request = Mock()
        application.get(request, "/api/delete-preview", "id=root")
        status, data = request.respond.call_args.args
        self.assertEqual(status, HTTPStatus.OK)
        self.assertEqual([chat["title"] for chat in data["savedSideChats"]], ["open-side", "archived-side"])
        self.assertFalse(any(entry.args[0] == "thread/delete" for entry in bridge.call_args_list))
        item["savedSideChats"] = {chat["id"]: chat["updated"] for chat in data["savedSideChats"]}
        result = application.dashboard.mutate("delete", [item], None)
        self.assertTrue(result[0]["ok"])
        deletes = [entry for entry in bridge.call_args_list if entry.args[0] == "thread/delete"]
        self.assertEqual(deletes, [call("thread/delete", threadId="root",
                                       savedSideChatIds=["open-side", "archived-side"])])
        with state.database() as conn:
            for table in ("activity", "preferences", "session_labels", "codex_rollouts"):
                self.assertEqual([row["id"] for row in conn.execute(f"SELECT id FROM {table}")], ["unrelated"])

    def test_stale_or_in_use_side_chat_prevents_delete(self):
        application, item, threads, runtime, bridge = self.attached_fixture()
        item["savedSideChats"] = {"open-side": 3}
        result = application.dashboard.mutate("delete", [item], None)
        self.assertIn("もう一度確認", result[0]["error"])
        item["savedSideChats"]["archived-side"] = 3
        threads["open-side"]["updatedAt"] = 4
        result = application.dashboard.mutate("delete", [item], None)
        self.assertIn("もう一度確認", result[0]["error"])
        item["savedSideChats"]["open-side"] = 4
        runtime["codexDeletionLocks"] = ["archived-side"]
        result = application.dashboard.mutate("delete", [item], None)
        self.assertIn("archived-side", result[0]["error"])
        self.assertIn("使用中", result[0]["error"])
        self.assertFalse(any(entry.args[0] == "thread/delete" for entry in bridge.call_args_list))

    def test_other_attached_thread_blocks_preview_and_delete(self):
        application, item, threads, _, bridge = self.attached_fixture()
        threads["archived-side"]["threadSource"] = "other"
        request = Mock()
        application.get(request, "/api/delete-preview", "id=root")
        status, data = request.respond.call_args.args
        self.assertEqual(status, HTTPStatus.CONFLICT)
        self.assertIn("archived-side", data["error"])
        result = application.dashboard.mutate("delete", [dict(item, savedSideChats={})], None)
        self.assertFalse(result[0]["ok"])
        self.assertIn("archived-side", result[0]["error"])
        self.assertFalse(any(entry.args[0] == "thread/delete" for entry in bridge.call_args_list))

    def test_rechecks_parent_version_after_attachment_reads(self):
        application, item, threads, _, bridge = self.attached_fixture()
        response = bridge.side_effect

        def change_parent(method, **params):
            if method == "thread/read" and params["threadId"] == "archived-side":
                threads["root"]["updatedAt"] = 2
            return response(method, **params)

        bridge.side_effect = change_parent
        item["savedSideChats"] = {"open-side": 3, "archived-side": 3}
        result = application.dashboard.mutate("delete", [item], None)
        self.assertIn("履歴が更新", result[0]["error"])
        self.assertFalse(any(entry.args[0] == "thread/delete" for entry in bridge.call_args_list))

    def test_rechecks_earlier_side_chat_after_attachment_reads(self):
        application, item, threads, _, bridge = self.attached_fixture()
        response = bridge.side_effect

        def change_side_chat(method, **params):
            if method == "thread/read" and params["threadId"] == "archived-side":
                threads["open-side"]["updatedAt"] = 4
            return response(method, **params)

        bridge.side_effect = change_side_chat
        item["savedSideChats"] = {"open-side": 3, "archived-side": 3}
        result = application.dashboard.mutate("delete", [item], None)
        self.assertIn("もう一度確認", result[0]["error"])
        self.assertFalse(any(entry.args[0] == "thread/delete" for entry in bridge.call_args_list))

    def test_rechecks_live_locks_acquired_during_attachment_reads(self):
        application, item, _, runtime, bridge = self.attached_fixture()
        response = bridge.side_effect

        def acquire_lock(method, **params):
            if method == "thread/read" and params["threadId"] == "archived-side":
                runtime["codexDeletionLocks"] = ["open-side"]
            return response(method, **params)

        bridge.side_effect = acquire_lock
        item["savedSideChats"] = {"open-side": 3, "archived-side": 3}
        result = application.dashboard.mutate("delete", [item], None)
        self.assertIn("open-side", result[0]["error"])
        self.assertIn("使用中", result[0]["error"])
        self.assertFalse(any(entry.args[0] == "thread/delete" for entry in bridge.call_args_list))

    def test_request_expiring_during_recheck_does_not_delete(self):
        application, item, _, _, bridge = self.attached_fixture()
        response = bridge.side_effect
        clock = self.enterContext(patch.object(app, "time", wraps=app.time))
        clock.time.return_value = 100

        def delayed_response(method, **params):
            if method == "thread/read" and params["threadId"] == "archived-side":
                clock.time.return_value = 102
            return response(method, **params)

        bridge.side_effect = delayed_response
        item["savedSideChats"] = {"open-side": 3, "archived-side": 3}
        payload = json.dumps({"action": "delete", "items": [item], "deleteBefore": 101}).encode()
        request = Mock(headers={"Content-Type": "application/json", "Content-Length": str(len(payload))},
                       rfile=BytesIO(payload))
        application.post(request, "/api/actions")
        status, data = request.respond.call_args.args
        self.assertEqual(status, HTTPStatus.OK)
        self.assertIn("受付期限", data["results"][0]["error"])
        self.assertFalse(any(entry.args[0] == "thread/delete" for entry in bridge.call_args_list))

    def test_bridge_checks_the_deadline_after_waiting_for_the_app_server(self):
        with patch.object(sys, "path", [str(Path(__file__).parent), *sys.path]):
            host = import_module(".host", __package__)
        codex = host.Codex()
        codex.process = Mock()
        codex.process.poll.return_value = None
        clock = self.enterContext(patch.object(host, "time", wraps=host.time))
        clock.time.return_value = 100
        codex.lock = self.enterContext(patch.object(codex, "lock", autospec=True))
        codex.lock.__enter__.side_effect = lambda: setattr(clock.time, "return_value", 102)
        exchange = self.enterContext(patch.object(codex, "exchange"))
        with self.assertRaisesRegex(RuntimeError, "受付期限"):
            codex.call("thread/delete", {"threadId": "root"}, delete_before=101)
        exchange.assert_not_called()
