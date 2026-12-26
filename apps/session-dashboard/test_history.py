"""Run from apps with python -m unittest session-dashboard.test_history."""
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from . import app, history, state


class CompactReplyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.enterContext(patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(root)))
        self.enterContext(patch.object(state, "ROOT", root))
        self.session = str(uuid4())
        self.path = root / "projects" / "project" / f"{self.session}.jsonl"
        self.path.parent.mkdir(parents=True)
        self.messages = [SimpleNamespace(type="user", uuid="summary")]
        sdk = SimpleNamespace(get_session_messages=lambda _: self.messages)
        self.enterContext(patch.dict(sys.modules, claude_agent_sdk=sdk))

    def append(self, uid, kind, parent=None, **fields):
        entry = dict(uuid=uid, sessionId=self.session, type=kind, parentUuid=parent,
                     timestamp="2026-01-01T00:00:00Z", **fields)
        with self.path.open("a") as stream:
            stream.write(json.dumps(entry) + "\n")

    def test_read_compacted_reply_then_receive_new_reply(self):
        self.append("reply", "assistant", message={"content": [{"type": "text", "text": "ok"}]})
        self.append("other", "assistant", message={"content": "different branch"})
        self.append("tool", "assistant", "reply", message={"content": [{"type": "tool_use"}]})
        self.append("boundary", "system", subtype="compact_boundary", logicalParentUuid="tool")
        self.append("summary", "user", "boundary")
        dashboard = app.Dashboard()
        row = {"provider": "claude", "id": self.session, "updated": 1}
        event = {"reply": 1}
        self.assertEqual(dashboard.reply(row, event), ("message:reply", 1767225600000))
        item = {"replyId": "message:reply"}
        dashboard.mark_read(row, item, event)
        with state.database() as conn:
            self.assertEqual(conn.execute("SELECT read_reply FROM preferences").fetchone()[0], item["replyId"])

        self.append("new", "assistant", "summary", message={"content": "new"})
        self.messages.append(SimpleNamespace(type="assistant", uuid="new", parent_tool_use_id=None,
                                             message={"content": "new"}))
        event["reply"] = 2
        self.assertEqual(dashboard.reply(row, event)[0], "message:new")
        with self.assertRaises(app.Conflict):
            dashboard.mark_read(row, item, event)

    def test_partial_last_line_does_not_hide_reply(self):
        self.append("reply", "assistant", message={"content": "ok"})
        self.append("boundary", "system", subtype="compact_boundary", logicalParentUuid="reply")
        self.append("summary", "user", "boundary")
        with self.path.open("ab") as stream:
            stream.write(b'{"uuid":')
        self.assertEqual(history.latest_reply("claude", self.session)[0], "message:reply")

    def test_hidden_messages_keep_parent_links_but_are_not_replies(self):
        for flags in ({"isMeta": True}, {"teamName": "team"}):
            with self.subTest(flags=flags):
                self.path.write_bytes(b"")
                self.append("reply", "assistant", message={"content": "ok"})
                self.append("hidden", "assistant", "reply", message={"content": "internal"}, **flags)
                self.append("boundary", "system", subtype="compact_boundary", logicalParentUuid="hidden")
                self.append("summary", "user", "boundary")
                self.assertEqual(history.latest_reply("claude", self.session)[0], "message:reply")

    def test_missing_or_disconnected_reply_stays_pending(self):
        self.append("other", "assistant", message={"content": "unrelated"})
        self.append("summary", "user", "boundary")
        self.assertEqual(history.latest_reply("claude", self.session), (None, None))
        self.append("boundary", "system", subtype="compact_boundary", logicalParentUuid="missing")
        self.assertEqual(history.latest_reply("claude", self.session), (None, None))
        self.append("missing", "system", "boundary")
        self.assertEqual(history.latest_reply("claude", self.session), (None, None))


class CodexListTests(unittest.TestCase):
    def listing(self, reviews, failure=None):
        def bridge(method, **params):
            self.assertEqual(method, "thread/list")
            if params.get("sourceKinds") == ["subAgentReview"]:
                if failure:
                    raise failure
                return {"data": reviews[params["archived"]], "nextCursor": None}
            return {"data": [{"id": "normal", "name": "n", "updatedAt": 1}] if not params["archived"] else [],
                    "nextCursor": None}
        return patch.object(history, "bridge", side_effect=bridge)

    def test_review_subagents_are_listed_with_a_mark_and_the_ordinary_ones_are_not(self):
        review = {"id": "review", "preview": "レビュー", "name": "", "updatedAt": 2, "parentThreadId": "parent",
                  "source": {"subAgent": "review"}}
        archived = {"id": "old-review", "preview": "古い", "name": "", "updatedAt": 3, "parentThreadId": "p2",
                    "source": {"subAgent": "review"}}
        with self.listing({False: [review], True: [archived]}):
            rows = {row["id"]: row for row in history.codex_list()}
        self.assertEqual(sorted(rows), ["normal", "old-review", "review"])
        self.assertNotIn("subagent", rows["normal"])
        self.assertEqual(rows["review"]["subagent"], "review")
        self.assertEqual(rows["review"]["title"], "レビュー")
        self.assertEqual(rows["old-review"]["subagent"], "review")

    def test_failing_to_list_review_subagents_keeps_the_ordinary_list_and_says_why(self):
        for failure in (RuntimeError("JSON-RPC -32600: unknown source kind"), TimeoutError("timed out"),
                        ValueError("bad json"), KeyError("data")):
            with self.subTest(failure=type(failure).__name__), self.listing({}, failure=failure):
                self.assertEqual([row["id"] for row in history.codex_list()], ["normal"])
                self.assertIn(type(failure).__name__, history.subagent_error)
        with self.listing({False: [], True: []}):
            list(history.codex_list())
        self.assertIsNone(history.subagent_error)

    def test_a_codex_that_ignores_the_kind_does_not_turn_ordinary_sessions_into_subagents(self):
        # The plain list comes back for the review query too, with no review source.
        plain = {"id": "normal", "name": "n", "updatedAt": 1, "source": "vscode"}
        other = {"id": "other", "name": "o", "updatedAt": 1, "source": "cli"}

        def bridge(method, **params):
            return {"data": [plain, other] if not params["archived"] else [], "nextCursor": None}
        with patch.object(history, "bridge", side_effect=bridge):
            rows = list(history.codex_list())
        self.assertFalse(any("subagent" in row for row in rows))
        self.assertEqual(sorted(row["id"] for row in rows), ["normal", "other"])

    def test_a_review_that_is_already_in_the_plain_list_is_not_listed_twice(self):
        review = {"id": "normal", "preview": "r", "updatedAt": 2, "source": {"subAgent": "review"}}
        with self.listing({False: [review], True: []}):
            rows = list(history.codex_list())
        self.assertEqual([row["id"] for row in rows], ["normal"])
        self.assertNotIn("subagent", rows[0])

    def test_an_ephemeral_review_subagent_is_not_listed(self):
        review = {"id": "temp", "preview": "x", "updatedAt": 2, "ephemeral": True, "source": {"subAgent": "review"}}
        with self.listing({False: [review], True: []}):
            self.assertEqual([row["id"] for row in history.codex_list()], ["normal"])
