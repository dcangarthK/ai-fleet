"""S5 (docs/SPEC-session-audit-fixes-2026-12-06.md): PRAGMA quick_check at startup and every 6 hours; a result other
than ok emits fleet.db_integrity and the daily backup is skipped. Run:
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_db_integrity.py
Every test uses temp databases; none touches the real fleet.db."""
import asyncio
import io
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from collections import namedtuple
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

TMP = Path(tempfile.mkdtemp(prefix="fleet-integrity-"))
os.environ["FLEET_DB"] = str(TMP / "fleet.db")
os.environ.setdefault("FLEET_TASK_POLL_SECONDS", "0")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "master" / "controller"))

import disk_guard  # noqa: E402
import store  # noqa: E402

GB = 1024 ** 3
Usage = namedtuple("Usage", "total used free")
PLENTY = lambda _p: Usage(500 * GB, 0, 100 * GB)  # noqa: E731


def events(type_: str) -> list[dict]:
    with store.db() as c:
        return [json.loads(r["data"]) for r in c.execute("SELECT data FROM events WHERE type=? ORDER BY id", (type_,))]


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        store.init_db()
        with store.db() as c:
            c.execute("DELETE FROM events")
        disk_guard.reset()
        self.dir = Path(tempfile.mkdtemp(dir=TMP))
        self.db = self.dir / "fleet.db"
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE t (x)")
        c.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(50)])
        c.commit()
        c.close()

    def backups(self):
        return sorted(self.dir.glob("fleet.db.backup-*"))

    def test_ok_database_emits_nothing_and_backup_runs(self):
        self.assertTrue(disk_guard.integrity_if_due(self.db, now=1000.0))
        self.assertEqual(events("fleet.db_integrity"), [])
        with patch("disk_guard.shutil.disk_usage", PLENTY):
            self.assertTrue(disk_guard.backup_if_due(self.db, now=time.time()))
        self.assertEqual(len(self.backups()), 1)

    def test_bad_result_emits_event_and_skips_backup(self):
        with patch("disk_guard.quick_check", return_value="*** in database main ***\nPage 3: btreeInitPage error"):
            self.assertFalse(disk_guard.integrity_if_due(self.db, now=1000.0))
        got = events("fleet.db_integrity")
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["state"], "started")
        self.assertEqual(got[0]["reason"], "corrupt")
        self.assertIn("btreeInitPage", got[0]["result"])
        with patch("disk_guard.shutil.disk_usage", PLENTY):
            self.assertFalse(disk_guard.backup_if_due(self.db, now=time.time()))
            self.assertFalse(disk_guard.backup_if_due(self.db, now=time.time() + 60))
        self.assertEqual(self.backups(), [])
        skipped = events("fleet.backup_skipped")
        self.assertEqual([s["reason"] for s in skipped], ["integrity"])  # noted once, not every minute

    def test_really_corrupted_file_detected(self):
        bad = self.dir / "bad.db"
        data = bytearray(self.db.read_bytes())
        data[4096:8192] = b"\xff" * 4096  # trash page 2 (the table's b-tree page)
        bad.write_bytes(bytes(data))
        self.assertFalse(disk_guard.integrity_if_due(bad, now=1000.0))
        self.assertEqual(len(events("fleet.db_integrity")), 1)

    def test_check_that_raises_does_not_crash_and_counts_as_not_ok(self):
        with patch("disk_guard.quick_check", side_effect=sqlite3.DatabaseError("file is not a database")):
            self.assertFalse(disk_guard.integrity_if_due(self.db, now=1000.0))
        got = events("fleet.db_integrity")[0]
        self.assertIn("file is not a database", got["result"])
        self.assertEqual(got["reason"], "check_failed")

    def test_check_that_raises_every_pass_still_lets_the_backup_run(self):
        """A check that cannot run (locked, unreadable) alerts but must not stop backups for good."""
        with patch("disk_guard.quick_check", side_effect=sqlite3.OperationalError("database is locked")):
            for n in range(3):
                self.assertFalse(disk_guard.integrity_if_due(self.db, now=1.0 + n * 6 * 3600))
        self.assertEqual([e["state"] for e in events("fleet.db_integrity")], ["started"])
        with patch("disk_guard.shutil.disk_usage", PLENTY):
            self.assertTrue(disk_guard.backup_if_due(self.db, now=time.time()))
        self.assertEqual(len(self.backups()), 1)
        self.assertEqual(events("fleet.backup_skipped"), [])

    def test_repeated_failure_emits_one_started_event(self):
        with patch("disk_guard.quick_check", return_value="bad"):
            disk_guard.integrity_if_due(self.db, now=1.0)
            disk_guard.integrity_if_due(self.db, now=1.0 + 6 * 3600)
        self.assertEqual([e["state"] for e in events("fleet.db_integrity")], ["started"])

    def test_six_hour_schedule_with_fake_clock(self):
        calls = []
        with patch("disk_guard.quick_check", side_effect=lambda p: calls.append(p) or "ok"):
            disk_guard.integrity_if_due(self.db, now=0.0 + 1)
            disk_guard.integrity_if_due(self.db, now=5 * 3600)
            disk_guard.integrity_if_due(self.db, now=6 * 3600 + 1)
            disk_guard.integrity_if_due(self.db, now=7 * 3600)
        self.assertEqual(len(calls), 2)

    def test_recovery_emits_cleared_and_backup_resumes(self):
        with patch("disk_guard.quick_check", return_value="bad"):
            disk_guard.integrity_if_due(self.db, now=1.0)
        self.assertTrue(disk_guard.integrity_if_due(self.db, now=1.0 + 6 * 3600))
        self.assertEqual([e["state"] for e in events("fleet.db_integrity")], ["started", "cleared"])
        with patch("disk_guard.shutil.disk_usage", PLENTY):
            self.assertTrue(disk_guard.backup_if_due(self.db, now=time.time()))

    def test_loop_logs_sqlite_version_and_checks_at_startup(self):
        async def run():
            with patch("disk_guard.asyncio.sleep", side_effect=asyncio.CancelledError), \
                 patch("disk_guard.check"), patch("disk_guard.backup_if_due"), \
                 patch("disk_guard.quick_check", return_value="ok") as qc:
                with self.assertRaises(asyncio.CancelledError):
                    await disk_guard.loop()
                return qc.call_count
        out = io.StringIO()
        with redirect_stdout(out):
            n = asyncio.run(run())
        self.assertEqual(n, 1)
        self.assertIn(f"SQLite {sqlite3.sqlite_version}", out.getvalue())


class LiveAlertTests(unittest.TestCase):
    def setUp(self):
        store.init_db()
        with store.db() as c:
            c.execute("DELETE FROM events")

    def test_alert_open_then_resolved_when_cleared(self):
        import events
        import live
        events.emit(None, "fleet.db_integrity", {"state": "started", "result": "bad"})
        got = [a for a in live.alerts(include_resolved=True) if a["type"] == "fleet.db_integrity"]
        self.assertEqual([(a["state"], a["event_state"]) for a in got], [("open", "started")])
        events.emit(None, "fleet.db_integrity", {"state": "cleared", "result": "ok"})
        got = [a for a in live.alerts(include_resolved=True) if a["type"] == "fleet.db_integrity"]
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["state"], got[0]["resolved_by"]), ("resolved", "integrity_ok"))
        self.assertEqual([a for a in live.alerts() if a["type"] == "fleet.db_integrity"], [])


if __name__ == "__main__":
    unittest.main()
