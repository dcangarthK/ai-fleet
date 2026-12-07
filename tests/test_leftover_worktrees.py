"""V8 of docs/SPEC-audit-7e4448ff-fixes.md (audit rec 11): leftover worktrees show in fleet_status. Run:
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_leftover_worktrees.py
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "master" / "controller"))
from tests.test_controller import TMP  # noqa: E402,F401  (temp FLEET_DB and a fake runner, never ~/.ai-fleet)

import controller  # noqa: E402
import leftover  # noqa: E402
import store  # noqa: E402
import task_state  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        store.init_db()
        leftover.reset_cache()
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(os.path.realpath(self.tmp.name))
        self.root = self.base / "worktrees"
        self.root.mkdir()
        self.saved_fleet_dir = task_state.FLEET_DIR
        task_state.FLEET_DIR = str(self.base)

    def tearDown(self):
        task_state.FLEET_DIR = self.saved_fleet_dir
        self.tmp.cleanup()

    def add_task(self, task_id, state):
        with store.db() as c:
            c.execute("INSERT OR REPLACE INTO tasks (id,state,created_at,updated_at) VALUES (?,?,1,1)",
                      (task_id, state))

    def status(self):
        """The /api/fleet answer, with the budget view stubbed so this test stays about leftover worktrees."""
        with mock.patch.object(controller.budget, "status", return_value={}):
            return controller.get_fleet()


class LeftoverStatus(Base):
    def test_the_gap_done_cancelled_and_unknown_count_but_a_working_task_does_not(self):
        self.add_task("t-00000001", "done")
        self.add_task("t-00000002", "cancelled")
        self.add_task("t-00000003", "working")
        for name in ("t-00000001", "t-00000002", "t-00000003", "t-00000004"):
            (self.root / name).mkdir()
        out = self.status()["leftover_worktrees"]
        self.assertEqual(out, {"count": 3, "ids": ["t-00000001", "t-00000002", "t-00000004"]})

    def test_more_than_ten_leftovers_report_the_count_and_only_ten_ids(self):
        ids = [f"t-{n:08x}" for n in range(1, 13)]
        for task_id in ids:
            self.add_task(task_id, "done")
            (self.root / task_id).mkdir()
        out = self.status()["leftover_worktrees"]
        self.assertEqual(out["count"], 12)
        self.assertEqual(out["ids"], ids[:10])

    def test_files_and_directories_that_are_not_task_ids_are_ignored(self):
        self.add_task("t-00000001", "done")
        (self.root / "t-00000001").mkdir()
        (self.root / "t-0000000f").write_text("a file, not a worktree")
        (self.root / "wave1-int").mkdir()
        out = self.status()["leftover_worktrees"]
        self.assertEqual(out, {"count": 1, "ids": ["t-00000001"]})

    def test_a_missing_root_is_zero(self):
        task_state.FLEET_DIR = str(self.base / "absent")
        out = self.status()["leftover_worktrees"]
        self.assertEqual(out, {"count": 0, "ids": []})

    def test_an_unreadable_root_is_zero_and_one_warning(self):
        error = PermissionError(13, "Permission denied")
        with mock.patch.object(leftover.os, "scandir", side_effect=error):
            with self.assertLogs("leftover", level="WARNING") as logs:
                out = leftover.scan()
        self.assertEqual(out, {"count": 0, "ids": []})
        self.assertEqual(len(logs.records), 1)

    def test_a_database_that_cannot_be_opened_read_only_reports_nothing(self):
        self.add_task("t-00000001", "done")
        (self.root / "t-00000001").mkdir()
        with mock.patch.object(store, "DB_PATH", self.base / "missing.db"):
            with self.assertLogs("leftover", level="WARNING") as logs:
                out = leftover.scan()
        self.assertEqual(out, {"count": 0, "ids": []})
        self.assertEqual(len(logs.records), 1)

    def test_the_call_changes_nothing_under_the_root(self):
        self.add_task("t-00000001", "done")
        self.add_task("t-00000002", "cancelled")
        for task_id in ("t-00000001", "t-00000002"):
            (self.root / task_id).mkdir()
            (self.root / task_id / "work.txt").write_text(task_id)
        before = {str(p): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                  for p in sorted(self.root.rglob("*"))}
        self.status()
        after = {str(p): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                 for p in sorted(self.root.rglob("*"))}
        self.assertEqual(after, before)


class LeftoverCache(Base):
    def setUp(self):
        super().setUp()
        self.now = 0.0
        self.saved_clock = leftover.clock
        leftover.clock = lambda: self.now
        self.addCleanup(setattr, leftover, "clock", self.saved_clock)

    def test_two_calls_inside_the_window_scan_once_and_after_it_scan_again(self):
        self.add_task("t-00000001", "done")
        (self.root / "t-00000001").mkdir()
        with mock.patch.object(leftover.os, "scandir", wraps=leftover.os.scandir) as scandir:
            self.assertEqual(self.status()["leftover_worktrees"]["count"], 1)
            self.status()
            self.assertEqual(scandir.call_count, 1)
            self.now = leftover.CACHE_SECONDS + 1
            self.assertEqual(self.status()["leftover_worktrees"]["count"], 1)
            self.assertEqual(scandir.call_count, 2)


if __name__ == "__main__":
    unittest.main()
