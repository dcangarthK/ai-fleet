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
# Kinds that write a worktree and grow disk; only these are refused below FLEET_STOP_FREE_GB. Reviews, audits and
# merges stay admitted so recovery work can run on a nearly full disk (T3 fix round, review HIGH 2026-12-06).
DISK_KINDS = frozenset({"build", "fix", "test", "benchmark"})
_lock_file = None  # held for the life of the process
_low = False
_last_backup = 0.0


def single_instance(db_path) -> None:
    """Take an exclusive non-blocking flock on <db_path>.lock; exit 3 if another controller holds it."""
    global _lock_file
    path = Path(f"{db_path}.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        print(f"another controller holds {db_path}; exiting", flush=True)
        raise SystemExit(3)
    _lock_file = handle


def reset() -> None:
    """Forget in-memory state (tests)."""
    global _low, _last_backup
    _low, _last_backup = False, 0.0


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
    return True


async def loop() -> None:
    import store
    while True:
        try:
            await asyncio.to_thread(check)
            await asyncio.to_thread(backup_if_due, store.DB_PATH)
        except Exception as exc:  # keep guarding whatever happens
            print(f"disk guard failed: {exc!r}", file=sys.stderr)
        await asyncio.sleep(CHECK_SECONDS)
