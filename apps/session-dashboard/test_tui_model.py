"""The terminal UI's rules and API calls. The API is a throwaway local server; no real session is touched."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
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
        self.assertEqual(ids(model.visible(rows, model.Filters(), False, NOW)),
                         ["ask", "busy", "idle", "old", "old2"])

    def test_search_provider_and_place(self):
        rows = [row(id="x", branch="Feature/CSV"), row(id="y", provider="codex"),
                row(id="z", terminal="t", status="idle")]
        self.assertEqual(ids(model.visible(rows, model.Filters(query=" feature/csv "), False, NOW)), ["x"])
        self.assertEqual(ids(model.visible(rows, model.Filters(providers={"codex"}), False, NOW)), ["y"])
        self.assertEqual(ids(model.visible(rows, model.Filters(places={"browser"}), False, NOW)), ["z"])

    def test_unlabeled_rows_need_every_label(self):
        rows = [row(id="none"), row(id="arch", labels=["archive"]),
                row(id="both", labels=["archive", "needs_check"])]
        some = model.Filters(labels=set(model.LABELS) - {"archive"})
        self.assertEqual(ids(model.visible(rows, some, False, NOW)), ["both"])
        self.assertEqual(model.visible(rows, model.Filters(labels=set()), False, NOW), [])

    def test_cleanup_candidates(self):
        rows = [row(id="old"), row(id="new", updated=NOW - model.DAY), row(id="open", active=True),
                row(id="unsaved", historyAvailable=False)]
        # The place filter does not apply while cleaning up.
        self.assertEqual(ids(model.visible(rows, model.Filters(places=set()), True, NOW)), ["old"])
        self.assertEqual(model.visible(rows, model.Filters(days=0), True, NOW), [])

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
        self.assertFalse(model.can("label", row(), cleaning=True))

    def test_formats(self):
        self.assertEqual(model.format_memory(512 * 1024), "512 MB")
        self.assertEqual(model.format_memory(1536 * 1024), "1.5 GB")
        self.assertTrue(model.is_stale(row(status="idle", updated=NOW - 2 * model.HOUR), NOW))
        self.assertEqual(model.remaining_percent(33.33), 66.6)
        self.assertEqual([model.usage_level(used) for used in (0, 20, 50, 80)], ["low", "green", "medium", "high"])
        self.assertEqual(model.remaining_time(25 * model.HOUR), "あと1日1時間")
        self.assertEqual(model.remaining_time(10), "あと1時間未満")

    def test_usage_window(self):
        later = NOW // 1000 + 7200
        self.assertEqual(model.usage_window({"usedPercent": 10, "resetsAt": later}, NOW)["percent"], 90)
        self.assertEqual(model.usage_window({"usedPercent": 10, "resetsAt": NOW // 1000 - 1}, NOW)["state"],
                         "expired")
        self.assertEqual(model.usage_window(None, NOW)["state"], "unknown")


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


if __name__ == "__main__":
    unittest.main()
