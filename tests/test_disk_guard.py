"""T3 (docs/SPEC-tandem-audit-fixes-2026-12-05.md): single instance lock, disk guard, daily DB backup. Run:
uv run -q --with fastapi --with uvicorn --with httpx python -m unittest tests/test_disk_guard.py
Every test uses a temp FLEET_DB; none touches the real fleet.db."""
import json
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
os.environ.pop("FLEET_BACKUP_DIR", None)  # only the tests that want a second destination set it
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


class SecondBackupTests(unittest.TestCase):
    """U4 (docs/SPEC-session-audit-2026-12-05-fixes.md): a second, off-disk backup destination."""

    def setUp(self):
        store.init_db()
        with store.db() as c:
            c.execute("DELETE FROM events")
        self.dir = Path(tempfile.mkdtemp(dir=TMP))
        self.db = self.dir / "fleet.db"
        c = sqlite3.connect(self.db)
        c.execute("CREATE TABLE t (x)")
        c.execute("INSERT INTO t VALUES (1)")
        c.commit()
        c.close()
        disk_guard.reset()

    def names(self, where: Path | None = None) -> list[str]:
        return sorted(p.name for p in (where or self.dir).glob("fleet.db.backup-*"))

    def events(self, kind: str) -> list[dict]:
        with store.db() as c:
            return [json.loads(r["data"]) for r in c.execute(
                "SELECT data FROM events WHERE type=? ORDER BY id", (kind,))]

    def st_dev_where(self, second: Path, second_dev: int):
        """st_dev as the guard sees it: `second_dev` for the second directory, this test's dir otherwise."""
        own = self.dir.stat().st_dev
        return lambda path: second_dev if Path(path) == second else own

    def test_second_copy_is_written_and_rotated_to_three_off_device(self):
        second = Path(tempfile.mkdtemp(dir=TMP))
        with patch.dict(os.environ, {"FLEET_BACKUP_DIR": str(second)}), \
                patch("disk_guard._st_dev", side_effect=self.st_dev_where(second, 1234567)), \
                patch("disk_guard.shutil.disk_usage", usage(100)):
            for day in range(1, 5):
                self.assertTrue(disk_guard.backup_if_due(self.db, now=at(day)))
        expected = ["fleet.db.backup-2026-12-02", "fleet.db.backup-2026-12-03", "fleet.db.backup-2026-12-04"]
        self.assertEqual(self.names(), expected)
        self.assertEqual(self.names(second), expected)
        copy = sqlite3.connect(second / expected[-1])
        try:
            self.assertEqual(copy.execute("SELECT x FROM t").fetchone()[0], 1)
        finally:
            copy.close()

    def test_same_device_emits_one_event_per_daily_pass_and_keeps_local_backup(self):
        second = Path(tempfile.mkdtemp(dir=TMP))
        with patch.dict(os.environ, {"FLEET_BACKUP_DIR": str(second)}), \
                patch("disk_guard._st_dev", side_effect=self.st_dev_where(second, self.dir.stat().st_dev)), \
                patch("disk_guard.shutil.disk_usage", usage(100)):
            disk_guard.backup_if_due(self.db, now=at(5, 3))
            disk_guard.backup_if_due(self.db, now=at(5, 9))  # not due: no second pass, no second event
            disk_guard.reset()  # a restart inside the day must not repeat the event (today's mtime still bounds it)
            disk_guard.backup_if_due(self.db, now=at(5, 12))
            disk_guard.backup_if_due(self.db, now=at(6, 3))
        got = self.events("fleet.backup_same_disk")
        self.assertEqual([e["reason"] for e in got], ["same_device", "same_device"])
        self.assertEqual(self.names(), ["fleet.db.backup-2026-12-05", "fleet.db.backup-2026-12-06"])
        self.assertEqual(self.names(second), [])

    def test_off_disk_pass_clears_after_a_restart_and_only_once_per_process(self):
        second = Path(tempfile.mkdtemp(dir=TMP))
        with patch.dict(os.environ, {"FLEET_BACKUP_DIR": str(second)}), \
                patch("disk_guard._st_dev", side_effect=self.st_dev_where(second, self.dir.stat().st_dev)), \
                patch("disk_guard.shutil.disk_usage", usage(100)):
            disk_guard.backup_if_due(self.db, now=at(5, 3))  # same device: one started event
        self.assertEqual([e["state"] for e in self.events("fleet.backup_same_disk")], ["started"])
        disk_guard.reset()  # a restart after FLEET_BACKUP_DIR was pointed off-disk
        with patch.dict(os.environ, {"FLEET_BACKUP_DIR": str(second)}), \
                patch("disk_guard._st_dev", side_effect=self.st_dev_where(second, 1234567)), \
                patch("disk_guard.shutil.disk_usage", usage(100)):
            self.assertTrue(disk_guard.backup_if_due(self.db, now=at(6, 3)))
            self.assertTrue(disk_guard.backup_if_due(self.db, now=at(7, 3)))
        states = [e["state"] for e in self.events("fleet.backup_same_disk")]
        self.assertEqual(states, ["started", "cleared"])  # the second off-disk pass sends no second cleared

    def test_off_disk_pass_clears_a_same_disk_alert_in_the_same_process(self):
        second = Path(tempfile.mkdtemp(dir=TMP))
        with patch.dict(os.environ, {"FLEET_BACKUP_DIR": str(second)}), \
                patch("disk_guard._st_dev", side_effect=self.st_dev_where(second, self.dir.stat().st_dev)), \
                patch("disk_guard.shutil.disk_usage", usage(100)):
            disk_guard.backup_if_due(self.db, now=at(5, 3))  # same device: one started event
        with patch.dict(os.environ, {"FLEET_BACKUP_DIR": str(second)}), \
                patch("disk_guard._st_dev", side_effect=self.st_dev_where(second, 1234567)), \
                patch("disk_guard.shutil.disk_usage", usage(100)):
            self.assertTrue(disk_guard.backup_if_due(self.db, now=at(6, 3)))
        self.assertEqual([e["state"] for e in self.events("fleet.backup_same_disk")], ["started", "cleared"])

    def test_a_success_after_a_failure_emits_a_second_cleared(self):
        second = Path(tempfile.mkdtemp(dir=TMP))
        missing = Path(tempfile.mkdtemp(dir=TMP)) / "gone"  # a path that is never created: a missing mount
        with patch.dict(os.environ, {"FLEET_BACKUP_DIR": str(second)}), \
                patch("disk_guard._st_dev", side_effect=self.st_dev_where(second, 1234567)), \
                patch("disk_guard.shutil.disk_usage", usage(100)):
            self.assertTrue(disk_guard.backup_if_due(self.db, now=at(5)))  # success: cleared, flag set
            os.environ["FLEET_BACKUP_DIR"] = str(missing)  # the mount disappears before the next due pass
            self.assertTrue(disk_guard.backup_if_due(self.db, now=at(6)))  # missing mount: fleet.backup_failed
            os.environ["FLEET_BACKUP_DIR"] = str(second)  # the destination is fixed before the next due pass
            self.assertTrue(disk_guard.backup_if_due(self.db, now=at(7)))  # success must clear the failure again
        with store.db() as c:
            got = [(r["type"], json.loads(r["data"]).get("state")) for r in c.execute(
                "SELECT type, data FROM events WHERE type IN ('fleet.backup_same_disk','fleet.backup_failed') ORDER BY id")]
        self.assertEqual(got, [("fleet.backup_same_disk", "cleared"), ("fleet.backup_failed", None),
                               ("fleet.backup_same_disk", "cleared")])

    def test_unset_destination_emits_one_event_per_daily_pass(self):
        with patch.dict(os.environ, {}, clear=False), \
                patch("disk_guard.shutil.disk_usage", usage(100)):
            os.environ.pop("FLEET_BACKUP_DIR", None)
            disk_guard.backup_if_due(self.db, now=at(5, 3))
            disk_guard.backup_if_due(self.db, now=at(5, 9))
            disk_guard.backup_if_due(self.db, now=at(6, 3))
        got = self.events("fleet.backup_same_disk")
        self.assertEqual([e["reason"] for e in got], ["unset", "unset"])
        self.assertEqual(self.names(), ["fleet.db.backup-2026-12-05", "fleet.db.backup-2026-12-06"])

    def test_missing_destination_emits_failure_and_keeps_local_backup(self):
        missing = self.dir / "fleet-backup-not-mounted"
        with patch.dict(os.environ, {"FLEET_BACKUP_DIR": str(missing)}), \
                patch("disk_guard.shutil.disk_usage", usage(100)):
            self.assertTrue(disk_guard.backup_if_due(self.db, now=at(5, 3)))
        self.assertFalse(missing.exists(), "a missing mount point must not be replaced by a new folder")
        self.assertEqual(self.names(), ["fleet.db.backup-2026-12-05"])
        got = self.events("fleet.backup_failed")
        self.assertEqual([e["reason"] for e in got], ["missing"])

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_unwritable_destination_keeps_existing_copies_and_the_local_backup(self):
        second = Path(tempfile.mkdtemp(dir=TMP))
        older = second / "fleet.db.backup-2026-12-01"
        older.write_bytes(b"keep me")
        second.chmod(0o500)
        try:
            with patch.dict(os.environ, {"FLEET_BACKUP_DIR": str(second)}), \
                    patch("disk_guard._st_dev", side_effect=self.st_dev_where(second, 1234567)), \
                    patch("disk_guard.shutil.disk_usage", usage(100)):
                self.assertTrue(disk_guard.backup_if_due(self.db, now=at(5, 3)))
        finally:
            second.chmod(0o700)
        self.assertEqual(older.read_bytes(), b"keep me")
        self.assertEqual(self.names(second), ["fleet.db.backup-2026-12-01"])
        self.assertEqual(self.names(), ["fleet.db.backup-2026-12-05"])
        self.assertEqual(len(self.events("fleet.backup_failed")), 1)


if __name__ == "__main__":
    unittest.main()
