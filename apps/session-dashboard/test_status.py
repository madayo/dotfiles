"""Run from apps with python -m unittest session-dashboard.test_status."""
import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from . import app, state


class StatusTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(state, "ROOT", Path(tmp.name)))
        self.runtime = {"open": [], "codexChoices": [], "codexDeletionLocks": [], "claudeSessions": []}
        self.enterContext(patch.object(app.history, "bridge", return_value=self.runtime))
        self.enterContext(patch.object(app.history, "latest_reply", return_value=("reply", 2)))
        self.dashboard = app.Dashboard()
        self.enterContext(patch.object(self.dashboard, "sync"))
        self.enterContext(patch.object(self.dashboard.loaded_codex, "snapshot", return_value=({}, None)))
        self.dashboard.histories["codex"]["s"] = {
            "id": "s", "provider": "codex", "title": "t", "project": "", "branch": None,
            "created": 1, "updated": 1, "nativeActive": False,
        }

    def activity(self, phase=None, open_=1, reply=0):
        with state.database() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO activity (provider,id,phase,open,changed,reply) VALUES ('codex','s',?,?,1,?)",
                (phase, open_, reply),
            )

    def status(self):
        return self.dashboard.rows()["sessions"][0]["status"]

    def test_status_follows_cli_only(self):
        self.activity(reply=5)
        self.assertEqual(self.status(), "history_only")
        self.runtime["open"] = [["codex", "s"]]
        self.assertEqual(self.status(), "idle")
        with state.database() as conn:
            conn.execute("INSERT INTO preferences (provider,id,read_reply) VALUES ('codex','s','reply')")
        self.assertEqual(self.status(), "idle")
        self.activity(phase="permission")
        self.assertEqual(self.status(), "permission")

    def test_codex_turn_without_hooks_is_processing(self):
        self.dashboard.histories["codex"]["s"]["nativeActive"] = True
        self.assertEqual(self.status(), "processing")
        self.activity(phase="permission")
        self.runtime["open"] = [["codex", "s"]]
        self.assertEqual(self.status(), "permission")

    def test_turn_running_on_the_loaded_app_server_is_processing(self):
        loaded = dict(self.dashboard.histories["codex"]["s"], nativeActive=True, conversationEmpty=False)
        self.enterContext(patch.object(self.dashboard.loaded_codex, "snapshot", return_value=({"s": loaded}, None)))
        row = self.dashboard.rows()["sessions"][0]
        self.assertEqual(row["status"], "processing")
        self.assertTrue(row["active"])

    def test_labels_are_replaced_in_display_order_and_removed_with_the_session(self):
        item = {"provider": "codex", "id": "s", "updated": 1}
        self.enterContext(patch.object(app, "flush_events", return_value=True))
        delete = self.enterContext(patch.object(app.history, "delete"))
        self.assertTrue(self.dashboard.mutate("label", [item], ["archive", "delete_planned"])[0]["ok"])
        self.assertEqual(self.dashboard.rows()["sessions"][0]["labels"], ["delete_planned", "archive"])
        self.assertTrue(self.dashboard.mutate("label", [item], ["needs_check"])[0]["ok"])
        self.assertEqual(self.dashboard.rows()["sessions"][0]["labels"], ["needs_check"])
        self.assertTrue(self.dashboard.mutate("delete", [item], None)[0]["ok"])
        delete.assert_called_once()
        self.assertEqual(self.dashboard.labels(), {})

    def test_archive_fields_are_gone(self):
        row = self.dashboard.rows()["sessions"][0]
        self.assertNotIn("archived", row)
        self.assertNotIn("archivedUntil", row)


class ArchiveMigrationTests(unittest.TestCase):
    def test_archive_column_is_dropped_and_read_state_kept(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(state, "ROOT", Path(tmp)):
            with sqlite3.connect(Path(tmp) / "dashboard.sqlite") as conn:
                conn.execute(
                    "CREATE TABLE preferences (provider TEXT NOT NULL, id TEXT NOT NULL, read_reply TEXT,"
                    " archived_until INTEGER, PRIMARY KEY (provider, id))"
                )
                conn.execute("INSERT INTO preferences VALUES ('claude','s','r',99)")
            conn.close()
            with state.database() as conn:
                columns = [column["name"] for column in conn.execute("PRAGMA table_info(preferences)")]
                rows = [tuple(row) for row in conn.execute("SELECT * FROM preferences")]
            self.assertEqual(columns, ["provider", "id", "read_reply"])
            self.assertEqual(rows, [("claude", "s", "r")])


if __name__ == "__main__":
    unittest.main()
