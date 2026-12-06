"""T3 (docs/SPEC-tandem-audit-fixes-2026-12-05.md): single instance lock, disk guard, daily DB backup. Run:
uv run -q --with fastapi --with uvicorn --with httpx python -m unittest tests/test_disk_guard.py
Every test uses a temp FLEET_DB; none touches the real fleet.db."""
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from collections import namedtuple
from pathlib import Path
from unittest.mock import patch

TMP = Path(tempfile.mkdtemp(prefix="fleet-disk-"))
os.environ["FLEET_DB"] = str(TMP / "fleet.db")
os.environ.setdefault("FLEET_TASK_POLL_SECONDS", "0")
CTL_DIR = Path(__file__).resolve().parent.parent / "master" / "controller"
sys.path.insert(0, str(CTL_DIR))

import disk_guard  # noqa: E402
import store  # noqa: E402
from fastapi import HTTPException  # noqa: E402

GB = 1024 ** 3
Usage = namedtuple("Usage", "total used free")


def usage(free_gb: float):
    return lambda _path: Usage(500 * GB, 0, int(free_gb * GB))


def event_types() -> list[str]:
    with store.db() as c:
        return [r["type"] for r in c.execute("SELECT type FROM events ORDER BY id")]


def at(day: int, hour: int = 3) -> float:
    return time.mktime((2026, 12, day, hour, 0, 0, 0, 0, -1))


class SingleInstanceTests(unittest.TestCase):
    HOLDER = ("import sys, time; sys.path.insert(0, %r); import disk_guard; "
              "disk_guard.single_instance(sys.argv[1]); print('held', flush=True); time.sleep(30)")
    SECOND = "import sys; sys.path.insert(0, %r); import disk_guard; disk_guard.single_instance(sys.argv[1])"

    def run_second(self, db_path: Path) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-c", self.SECOND % str(CTL_DIR), str(db_path)],
                              capture_output=True, text=True, timeout=20, env=os.environ | {"FLEET_LOCK_WAIT_SECONDS": "0"})

    def test_second_process_on_same_path_exits_3_other_path_starts(self):
        db_path = Path(tempfile.mkdtemp(dir=TMP)) / "a.db"
        holder = subprocess.Popen([sys.executable, "-c", self.HOLDER % str(CTL_DIR), str(db_path)],
                                  stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            same = self.run_second(db_path)
            self.assertEqual(same.returncode, 3)
            self.assertIn("another controller holds", same.stdout + same.stderr)
            self.assertFalse(db_path.exists(), "must exit before the DB is opened")
            other = self.run_second(Path(tempfile.mkdtemp(dir=TMP)) / "b.db")
            self.assertEqual(other.returncode, 0, other.stderr)
        finally:
            holder.kill()
            holder.wait()
            holder.stdout.close()


class DiskGuardTests(unittest.TestCase):
    def setUp(self):
        store.init_db()
        with store.db() as c:
            c.execute("DELETE FROM events")
        disk_guard.reset()

    def test_low_emits_once_per_crossing_and_clears(self):
        with patch("disk_guard.shutil.disk_usage", usage(4)):
            disk_guard.check()
            disk_guard.check()
        self.assertEqual(event_types().count("fleet.disk_low"), 1)
        with patch("disk_guard.shutil.disk_usage", usage(50)):
            disk_guard.check()
        with patch("disk_guard.shutil.disk_usage", usage(3)):
            disk_guard.check()
        self.assertEqual(event_types().count("fleet.disk_low"), 3)  # started, cleared, started

    def test_stop_threshold_refuses_admission(self):
        with patch("disk_guard.shutil.disk_usage", usage(1.5)):
            with self.assertRaises(HTTPException) as cm:
                disk_guard.admission_check()
        self.assertEqual(cm.exception.status_code, 409)
        self.assertIn("disk nearly full (1.5 GB free); free space first", cm.exception.detail)

    def test_review_and_merge_admitted_under_stop_threshold_build_refused(self):
        with patch("disk_guard.shutil.disk_usage", usage(1)):
            for kind in ("review", "re_review", "final_review", "security_review", "audit", "merge"):
                disk_guard.admission_check(kind)
            with self.assertRaises(HTTPException):
                disk_guard.admission_check("build")

    def test_between_thresholds_admits(self):
        with patch("disk_guard.shutil.disk_usage", usage(3)):
            disk_guard.admission_check()

    def test_thresholds_from_env(self):
        with patch.dict(os.environ, {"FLEET_STOP_FREE_GB": "10"}), patch("disk_guard.shutil.disk_usage", usage(8)):
            with self.assertRaises(HTTPException):
                disk_guard.admission_check()


class BackupTests(unittest.TestCase):
    def setUp(self):
        store.init_db()
        self.dir = Path(tempfile.mkdtemp(dir=TMP))
        self.db = self.dir / "fleet.db"
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE t (x)")
        c.execute("INSERT INTO t VALUES (1)")
        c.commit()
        c.close()
        disk_guard.reset()

    def names(self):
        return sorted(p.name for p in self.dir.glob("fleet.db.backup-*"))

    def test_writes_backup_then_not_again_within_20h(self):
        with patch("disk_guard.shutil.disk_usage", usage(100)):
            self.assertTrue(disk_guard.backup_if_due(self.db, now=at(5, 3)))
            self.assertFalse(disk_guard.backup_if_due(self.db, now=at(5, 12)))
        self.assertEqual(self.names(), ["fleet.db.backup-2026-12-05"])
        copy = sqlite3.connect(self.dir / self.names()[0])
        self.assertEqual(copy.execute("SELECT x FROM t").fetchone()[0], 1)
        copy.close()

    def test_not_repeated_after_restart_when_fresh_backup_exists(self):
        with patch("disk_guard.shutil.disk_usage", usage(100)):
            self.assertTrue(disk_guard.backup_if_due(self.db, now=at(5, 3)))
            disk_guard.reset()  # simulated restart: in-memory timer gone
            self.assertFalse(disk_guard.backup_if_due(self.db, now=at(5, 12)))
            self.assertTrue(disk_guard.backup_if_due(self.db, now=at(6, 3)))
        self.assertEqual(self.names(), ["fleet.db.backup-2026-12-05", "fleet.db.backup-2026-12-06"])

    def test_rotation_keeps_three(self):
        with patch("disk_guard.shutil.disk_usage", usage(100)):
            for day in range(1, 6):
                disk_guard.backup_if_due(self.db, now=at(day))
        self.assertEqual(self.names(), ["fleet.db.backup-2026-12-03", "fleet.db.backup-2026-12-04",
                                        "fleet.db.backup-2026-12-05"])

    def test_skipped_with_event_when_disk_low(self):
        with store.db() as c:
            c.execute("DELETE FROM events")
        with patch("disk_guard.shutil.disk_usage", usage(4)):
            self.assertFalse(disk_guard.backup_if_due(self.db, now=time.time()))
        self.assertEqual(self.names(), [])
        self.assertIn("fleet.backup_skipped", event_types())


if __name__ == "__main__":
    unittest.main()
