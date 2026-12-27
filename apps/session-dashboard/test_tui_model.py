"""The terminal UI's rules and API calls. The API is a throwaway local server; no real session is touched."""
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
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


class SelectOptions(HTMLParser):
    """The (value, text) pairs of the options of the <select> with the given id."""

    def __init__(self, select_id):
        super().__init__()
        self.select_id, self.options = select_id, []
        self.inside, self.value, self.text = False, None, ""

    def handle_starttag(self, tag, attrs):
        if tag == "select":
            self.inside = dict(attrs).get("id") == self.select_id
        elif tag == "option" and self.inside:
            self.value, self.text = dict(attrs).get("value", ""), ""

    def handle_data(self, data):
        if self.value is not None:
            self.text += data

    def handle_endtag(self, tag):
        if tag == "option" and self.value is not None:
            self.options.append((self.value, self.text.strip()))
            self.value = None
        elif tag == "select":
            self.inside = False


class FilterTest(unittest.TestCase):
    def test_labels_match_the_server(self):
        self.assertEqual(list(model.LABELS), list(app.SESSION_LABELS))

    def test_sort_options_match_the_page(self):
        # The browser's pull-down and the terminal UI's key cycle through the same choices, in the same order.
        parser = SelectOptions("sort")
        parser.feed((Path(__file__).resolve().parent / "web" / "index.html").read_text(encoding="utf-8"))
        self.assertEqual(parser.options, list(model.SORTS.items()))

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

    def order(self, rows, sort):
        return ids(model.visible(rows, model.Filters(), sort))

    def test_sort_orders(self):
        rows = [row(id="a", status="idle", created=NOW - 3 * model.DAY, updated=NOW - 3 * model.DAY),
                row(id="b", created=NOW - model.DAY, updated=NOW - 2 * model.DAY),
                row(id="c", status="processing", created=NOW - 2 * model.DAY, updated=NOW - model.DAY),
                row(id="none", created=None, updated=0)]
        self.assertEqual(self.order(rows, ""), ["c", "a", "b", "none"])
        self.assertEqual(self.order(rows, "created"), ["b", "c", "a", "none"])
        self.assertEqual(self.order(rows, "updated"), ["c", "b", "a", "none"])
        self.assertEqual(self.order(rows, "created_asc"), ["a", "c", "b", "none"])
        self.assertEqual(self.order(rows, "no-such-sort"), self.order(rows, ""))
        self.assertEqual(list(model.SORTS), ["", "created", "updated", "created_asc"])

    def test_sort_uses_the_update_while_the_creation_is_unknown(self):
        rows = [row(id="known", created=NOW - 3 * model.DAY), row(id="unknown", created=None, updated=NOW - model.DAY)]
        self.assertEqual(self.order(rows, "created"), ["unknown", "known"])
        self.assertEqual(self.order(rows, "created_asc"), ["known", "unknown"])

    def test_sort_keeps_the_server_order_of_ties(self):
        rows = [row(id=name, created=NOW - model.DAY, updated=NOW - model.DAY) for name in ("p", "q", "r")]
        for sort in model.SORTS:
            self.assertEqual(self.order(rows, sort), ["p", "q", "r"], sort)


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
