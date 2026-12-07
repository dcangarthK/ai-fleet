"""Controller single instance, disk guard and daily DB backup (docs/SPEC-tandem-audit-fixes-2026-12-05.md T3).

Stdlib only at import time, so `single_instance` can run before the DB is opened."""
import asyncio
import fcntl
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

CHECK_SECONDS = 60
BACKUP_EVERY = 20 * 3600
KEEP_BACKUPS = 3
INTEGRITY_EVERY = 6 * 3600  # S5 (docs/SPEC-session-audit-fixes-2026-12-06.md): quick_check at startup and every 6 h
# Kinds that write a worktree and grow disk; only these are refused below FLEET_STOP_FREE_GB. Reviews, audits and
# merges stay admitted so recovery work can run on a nearly full disk (T3 fix round, review HIGH 2026-12-06).
DISK_KINDS = frozenset({"build", "fix", "test", "benchmark"})
_lock_file = None  # held for the life of the process
_low = False
_last_backup = 0.0
_integrity_ok = True
_last_integrity: float | None = None
_backup_skip_noted = False
_corrupt = False  # S5: a real not-ok result; a check that could not run does not stop backups
_off_disk_noted = False  # U4: this process already sent `cleared` for the same-disk alert


def single_instance(db_path) -> None:
    """Take an exclusive flock on <db_path>.lock, waiting briefly for a prior controller to stop."""
    global _lock_file
    path = Path(f"{db_path}.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")
    try:
        wait_seconds = max(0, float(os.environ.get("FLEET_LOCK_WAIT_SECONDS", "25")))
    except ValueError:
        wait_seconds = 25
    deadline, waiting = time.monotonic() + wait_seconds, False
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if not waiting:
                print("waiting for the previous controller to exit", flush=True)
                waiting = True
            if time.monotonic() >= deadline:
                handle.close()
                print(f"another controller holds {db_path}; exiting", flush=True)
                raise SystemExit(3)
            time.sleep(min(1, max(0, deadline - time.monotonic())))
    _lock_file = handle


def reset() -> None:
    """Forget in-memory state (tests)."""
    global _low, _last_backup, _integrity_ok, _last_integrity, _backup_skip_noted, _corrupt, _off_disk_noted
    _low, _last_backup, _corrupt, _off_disk_noted = False, 0.0, False, False
    _integrity_ok, _last_integrity, _backup_skip_noted = True, None, False


def quick_check(db_path) -> str:
    """PRAGMA quick_check on its own read-only connection; 'ok' or the problem rows joined by newlines."""
    conn = sqlite3.connect(f"file:{Path(db_path)}?mode=ro", uri=True, timeout=30)
    try:
        return "\n".join(str(r[0]) for r in conn.execute("PRAGMA quick_check"))
    finally:
        conn.close()


def integrity_if_due(db_path, now: float | None = None) -> bool:
    """Run quick_check if 6 h have passed since the last (always on the first call). A result other than ok, or a
    check that raises, emits fleet.db_integrity (started); only a corrupt result (not a check that could not run) blocks the backup; recovery emits cleared. Never raises.
    Returns the current integrity state."""
    global _integrity_ok, _last_integrity, _backup_skip_noted, _corrupt
    now = time.time() if now is None else now
    if _last_integrity is not None and now - _last_integrity < INTEGRITY_EVERY:
        return _integrity_ok
    _last_integrity = now
    reason = "corrupt"
    try:
        result = quick_check(db_path)
    except Exception as exc:  # could not run (locked, unreadable): told apart from a real not-ok result
        result, reason = f"check raised: {exc!r}", "check_failed"
    ok = result.strip() == "ok"
    if not ok:
        print(f"fleet.db integrity check failed: {result[:500]}", file=sys.stderr, flush=True)
    if ok != _integrity_ok:  # one event per state change
        try:
            import events
            if not ok:
                events.emit(None, "fleet.db_integrity", {"state": "started", "reason": reason, "result": result[:500]})
            else:
                events.emit(None, "fleet.db_integrity", {"state": "cleared", "result": "ok"})
        except Exception as exc:  # a corrupt DB may refuse the event too; the stderr line above stays
            print(f"fleet.db_integrity event failed: {exc!r}", file=sys.stderr, flush=True)
    if ok:
        _backup_skip_noted = False
    # Only a real corrupt result skips backups; a check_failed after one keeps the skip until a clean result.
    _corrupt = (not ok) and (reason == "corrupt" or _corrupt)
    _integrity_ok = ok
    return ok


def _gb(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def free_gb() -> float:
    import store
    return shutil.disk_usage(store.DB_PATH.parent).free / 1024 ** 3


def check() -> float:
    """One pass: emit fleet.disk_low on each crossing of FLEET_MIN_FREE_GB (started, then cleared)."""
    global _low
    import events
    free = free_gb()
    low = free < _gb("FLEET_MIN_FREE_GB", 5)
    if low != _low:
        _low = low
        events.emit(None, "fleet.disk_low", {"state": "started" if low else "cleared", "free_gb": round(free, 1)})
    return free


def admission_check(kind: str = "build") -> None:
    """Refuse new disk-growing tasks (DISK_KINDS) below FLEET_STOP_FREE_GB. Running tasks are not touched."""
    if kind not in DISK_KINDS:
        return
    from fastapi import HTTPException
    free = free_gb()
    if free < _gb("FLEET_STOP_FREE_GB", 2):
        raise HTTPException(409, f"disk nearly full ({free:.1f} GB free); free space first (refused kinds: {', '.join(sorted(DISK_KINDS))})")


def _st_dev(path) -> int:
    """The filesystem id of a path (one call, so tests can stub it)."""
    return os.stat(path).st_dev


def _emit_backup_event(kind: str, data: dict) -> None:
    """Emit a backup event; a DB that refuses the event must not stop the backup or the loop."""
    try:
        import events
        events.emit(None, kind, data)
    except Exception as exc:
        print(f"{kind} event failed: {exc!r}", file=sys.stderr, flush=True)


def _note_same_disk(reason: str) -> None:
    global _off_disk_noted
    _off_disk_noted = False  # a newer started event needs its own cleared
    _emit_backup_event("fleet.backup_same_disk", {"state": "started", "reason": reason})


def _second_destination(db_path: Path, local_backup: Path) -> None:
    """Mirror today's backup into FLEET_BACKUP_DIR, same name and rotation of KEEP_BACKUPS (U4). Never raises.

    One `fleet.backup_same_disk` per day: this runs only on a due pass, and the local backup's mtime (written above)
    keeps the next pass 20 h away, also across a restart, so no extra timer is needed."""
    global _off_disk_noted
    raw = os.environ.get("FLEET_BACKUP_DIR", "").strip()
    if not raw:
        _note_same_disk("unset")
        return
    dest = Path(raw).expanduser()
    if not dest.is_dir():  # a missing mount point is never replaced by a folder on the system disk
        _off_disk_noted = False  # a later successful copy must send its own cleared for this failure
        _emit_backup_event("fleet.backup_failed", {"reason": "missing", "dir": str(dest)})
        return
    try:
        same_device = _st_dev(dest) == _st_dev(db_path.parent)
    except OSError as exc:
        _off_disk_noted = False
        _emit_backup_event("fleet.backup_failed", {"reason": "unreadable", "dir": str(dest), "error": exc.strerror})
        return
    if same_device:
        _note_same_disk("same_device")
        return
    part = dest / (local_backup.name + ".part")
    try:  # .part + os.replace: a failed copy never touches the local backup or the existing second copies
        shutil.copyfile(local_backup, part)
        os.replace(part, dest / local_backup.name)
        for old in sorted(dest.glob(f"{db_path.name}.backup-????-??-??"))[:-KEEP_BACKUPS]:
            old.unlink()
    except OSError as exc:
        try:
            part.unlink(missing_ok=True)
        except OSError as cleanup:  # a read-only directory can refuse the cleanup too; the event still goes out
            print(f"cannot remove {part}: {cleanup!r}", file=sys.stderr, flush=True)
        _off_disk_noted = False  # the next successful copy must send cleared again
        _emit_backup_event("fleet.backup_failed", {"reason": "unwritable", "dir": str(dest), "error": exc.strerror})
        return
    if not _off_disk_noted:  # clear even after a restart; the 20 h due gate bounds it to one per day
        _off_disk_noted = True
        _emit_backup_event("fleet.backup_same_disk", {"state": "cleared"})


def backup_if_due(db_path, now: float | None = None) -> bool:
    """Write <db_path>.backup-<date> via sqlite backup() if over 20 h since the last; keep the newest 3."""
    global _last_backup
    now = time.time() if now is None else now
    db_path = Path(db_path)
    existing = sorted(db_path.parent.glob(f"{db_path.name}.backup-????-??-??"))
    # Due-ness from the newest backup file's mtime, so a restart does not back up again at once (review MED).
    newest = max([_last_backup] + [p.stat().st_mtime for p in existing])
    if now - newest < BACKUP_EVERY:
        return False
    global _backup_skip_noted
    if _corrupt:  # S5: keep the last good backups; do not rotate them out with a copy of a bad DB
        if not _backup_skip_noted:
            _backup_skip_noted = True
            import events
            events.emit(None, "fleet.backup_skipped", {"reason": "integrity"})
        return False
    free = free_gb()
    if free < _gb("FLEET_MIN_FREE_GB", 5):
        import events
        events.emit(None, "fleet.backup_skipped", {"reason": "disk low", "free_gb": round(free, 1)})
        return False
    target = db_path.with_name(f"{db_path.name}.backup-{time.strftime('%Y-%m-%d', time.localtime(now))}")
    tmp = target.with_name(target.name + ".part")
    src, dst = sqlite3.connect(db_path), sqlite3.connect(tmp)
    try:
        src.backup(dst)
    except Exception:
        dst.close()
        tmp.unlink(missing_ok=True)
        raise
    finally:
        src.close()
    dst.close()
    os.replace(tmp, target)
    os.utime(target, (now, now))
    _last_backup = now
    for old in sorted(db_path.parent.glob(f"{db_path.name}.backup-????-??-??"))[:-KEEP_BACKUPS]:
        old.unlink()
    try:  # U4: a second copy must never change the local backup's result or raise out of here
        _second_destination(db_path, target)
    except Exception as exc:
        print(f"second backup copy failed: {exc!r}", file=sys.stderr, flush=True)
    return True


async def loop() -> None:
    import store
    import loopstats
    print(f"SQLite {sqlite3.sqlite_version} (python sqlite3 module)", flush=True)  # S5: logged at startup
    while True:
        with loopstats.measure("disk_guard", CHECK_SECONDS):
            try:
                await asyncio.to_thread(integrity_if_due, store.DB_PATH)  # off the loop; never raises
            except Exception as exc:
                print(f"integrity check failed: {exc!r}", file=sys.stderr)
            try:
                await asyncio.to_thread(check)
                await asyncio.to_thread(backup_if_due, store.DB_PATH)
            except Exception as exc:  # keep guarding whatever happens
                print(f"disk guard failed: {exc!r}", file=sys.stderr)
        await asyncio.sleep(CHECK_SECONDS)
