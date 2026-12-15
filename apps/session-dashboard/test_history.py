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
