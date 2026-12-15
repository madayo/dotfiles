import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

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
        dashboard.histories["codex"]["root"] = dict(item, nativeArchive=False, nativeActive=False)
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
        self.assertTrue(dashboard.mutate("archive", [item], 7)[0]["ok"])
