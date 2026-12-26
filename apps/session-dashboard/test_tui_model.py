"""The terminal UI's rules and API calls. The API is a throwaway local server; no real session is touched."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time
import unittest

from . import app, tui_client, tui_model as model

NOW = 1_800_000_000_000


def row(**values):
    return {
        "id": "a1", "provider": "claude", "title": "Title", "project": "/work/app", "branch": "main",
        "status": "history_only", "active": False, "historyAvailable": True, "deleteLocked": False,
        "terminal": None, "labels": [], "created": NOW - model.DAY, "updated": NOW - 40 * model.DAY, **values,
    }


def ids(rows):
    return [item["id"] for item in rows]


class FilterTest(unittest.TestCase):
    def test_labels_match_the_server(self):
        self.assertEqual(list(model.LABELS), list(app.SESSION_LABELS))

    def test_order_is_attention_first_and_stable(self):
        rows = [row(id="old"), row(id="idle", status="idle"), row(id="busy", status="processing"),
                row(id="ask", status="permission"), row(id="old2")]
        self.assertEqual(ids(model.visible(rows, model.Filters())),
                         ["ask", "busy", "idle", "old", "old2"])

    def test_search_provider_and_place(self):
        rows = [row(id="x", branch="Feature/CSV"), row(id="y", provider="codex"),
                row(id="z", terminal="t", status="idle")]
        self.assertEqual(ids(model.visible(rows, model.Filters(query=" feature/csv "))), ["x"])
        self.assertEqual(ids(model.visible(rows, model.Filters(providers={"codex"}))), ["y"])
        self.assertEqual(ids(model.visible(rows, model.Filters(places={"browser"}))), ["z"])

    def test_subagents_are_shown_only_when_asked_for(self):
        rows = [row(id="r", provider="codex", subagent="review"), row(id="n")]
        self.assertEqual(ids(model.visible(rows, model.Filters())), ["n"])
        self.assertEqual(sorted(ids(model.visible(rows, model.Filters(kinds={"subagents"})))), ["n", "r"])

    def test_old_subagents_are_picked_by_age_and_only_when_deletable(self):
        old = NOW - model.SUBAGENT_KEEP_DAYS * model.DAY
        rows = [row(id="exact", subagent="review", updated=old), row(id="young", subagent="review", updated=old + 1),
                row(id="undated", subagent="review", updated=0), row(id="plain", updated=old - model.DAY),
                row(id="running", subagent="review", updated=old - 1, active=True),
                row(id="locked", subagent="review", updated=old - 1, deleteLocked=True),
                row(id="nohistory", subagent="review", updated=old - 1, historyAvailable=False),
                row(id="older", subagent="review", updated=old - model.DAY)]
        self.assertEqual(ids(model.old_subagents(rows, NOW)), ["exact", "older"])

    def test_unlabeled_rows_need_every_label(self):
        rows = [row(id="none"), row(id="arch", labels=["archive"]),
                row(id="both", labels=["archive", "needs_check"])]
        some = model.Filters(labels=set(model.LABELS) - {"archive"})
        self.assertEqual(ids(model.visible(rows, some)), ["both"])
        self.assertEqual(model.visible(rows, model.Filters(labels=set())), [])

    def test_groups_follow_their_newest_row(self):
        rows = [row(id="a", project="/a"), row(id="b", project="/b", updated=NOW), row(id="c", project="")]
        self.assertEqual([name for name, _ in model.grouped(rows, "folder", NOW)], ["/b", "/a", "フォルダ不明"])
        self.assertEqual(model.grouped(rows, "elapsed", NOW)[0][0], "今日")


class RowTest(unittest.TestCase):
    def test_allowed_actions(self):
        self.assertTrue(model.can("delete", row()))
        self.assertFalse(model.can("delete", row(deleteLocked=True)))
        self.assertFalse(model.can("delete", row(active=True)))
        self.assertFalse(model.can("terminal", row(active=True)))
        self.assertTrue(model.can("terminal", row(active=True, terminal="t")))
        self.assertFalse(model.can("rename", row(historyAvailable=False)))


class Echo(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, self.headers["Origin"], self.headers["Content-Type"], body))
        self.reply(200, {"results": [{"provider": "claude", "id": "a1", "ok": True}]})

    def do_GET(self):
        self.reply(503, {"error": "止まっています。"})

    def reply(self, status, data):
        payload = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):
        pass


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Echo)
        self.server.seen = []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.client = tui_client.Client(port=self.server.server_port)

    def test_action_carries_its_origin_and_the_row_version(self):
        self.assertTrue(self.client.act("rename", [row()], "new")[0]["ok"])
        path, origin, content_type, body = self.server.seen[0]
        self.assertEqual(path, "/session-dashboard/api/actions")
        self.assertEqual(origin, self.client.origin)
        self.assertEqual(content_type, "application/json")
        self.assertEqual(body["value"], "new")
        self.assertEqual(body["items"], [{"provider": "claude", "id": "a1", "updated": row()["updated"],
                                          "replyId": None}])

    def test_error_keeps_the_server_message(self):
        with self.assertRaisesRegex(tui_client.ApiError, "503[\\s\\S]*止まっています"):
            self.client.sessions()

    def test_delete_carries_the_client_deadline(self):
        before = time.time()
        self.assertTrue(self.client.act("delete", [row()])[0]["ok"])
        deadline = self.server.seen[0][3]["deleteBefore"]
        self.assertGreaterEqual(deadline, before + self.client.timeout)
        self.assertLessEqual(deadline, time.time() + self.client.timeout)


if __name__ == "__main__":
    unittest.main()
