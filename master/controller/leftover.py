"""Leftover worktrees: a read-only count for the fleet status answer.

V8 of docs/SPEC-audit-7e4448ff-fixes.md (audit rec 11): a worktree whose task is `done` or `cancelled`, or whose
task row is gone, is leftover disk. The status answer names them so the owner can clean up; nothing here deletes,
moves or writes anything.

The root is the controller's own fleet directory setting (FLEET_DIR), as the runner uses: <fleet dir>/worktrees.
Only directories named like a task id count, so an integration branch checkout such as `wave1-int` is not mistaken
for a task's leftover worktree.

`/api/fleet` is polled constantly, so the answer is cached for CACHE_SECONDS per root: inside that window a call
does no filesystem or database work. The task-state query uses a read-only SQLite connection (store.db() switches
the journal to WAL, which writes to the database).
"""
import logging
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

import store
import task_state

log = logging.getLogger(__name__)

LEFTOVER_STATES = {"done", "cancelled"}
ID_LIMIT = 10
CACHE_SECONDS = 60.0
# Task ids are "t-" + secrets.token_hex(4) (task_admission.py, handoff.py), e.g. t-6d0be5ec.
TASK_ID_RE = re.compile(r"^t-[0-9a-f]{8}$")

clock = time.monotonic  # tests replace this so the cache window is not a sleep
_cache: dict[str, tuple[float, dict]] = {}
_cache_lock = threading.Lock()


def worktrees_root() -> Path:
    """<fleet dir>/worktrees, with the same default fleet dir the rest of the controller uses."""
    base = Path(task_state.FLEET_DIR).expanduser() if task_state.FLEET_DIR else Path.home() / ".ai-fleet"
    return base / "worktrees"


def reset_cache() -> None:
    """Drop every cached answer: tests, and a caller that needs the current state at once."""
    with _cache_lock:
        _cache.clear()


def scan(root: str | Path | None = None) -> dict:
    """{"count": N, "ids": [first ten ids, sorted]}. A missing root is 0; an unreadable root is 0 and one
    warning, never an error for the route. Cached for CACHE_SECONDS per root; reset_cache() drops it."""
    root = Path(root) if root is not None else worktrees_root()
    key = str(root)
    with _cache_lock:
        cached = _cache.get(key)
        if cached is not None and clock() < cached[0]:
            return {"count": cached[1]["count"], "ids": list(cached[1]["ids"])}
        result = _scan(root)
        _cache[key] = (clock() + CACHE_SECONDS, result)
        return {"count": result["count"], "ids": list(result["ids"])}


def _scan(root: Path) -> dict:
    try:
        entries = list(os.scandir(root))
    except FileNotFoundError:
        return {"count": 0, "ids": []}
    except OSError as exc:
        log.warning("leftover worktrees: cannot read %s: %s", root, exc)
        return {"count": 0, "ids": []}
    names = set()
    for entry in entries:
        if not TASK_ID_RE.fullmatch(entry.name):
            continue
        try:
            if entry.is_dir():
                names.add(entry.name)
        except OSError:
            continue  # an entry that vanished or cannot be read is not a leftover we can name
    states = _task_states(sorted(names))
    if states is None:
        return {"count": 0, "ids": []}  # unknown states must not read as "every task row is gone"
    leftovers = [name for name in sorted(names) if states.get(name) in LEFTOVER_STATES or name not in states]
    return {"count": len(leftovers), "ids": leftovers[:ID_LIMIT]}


def _task_states(names: list[str]) -> dict[str, str] | None:
    """id -> state for the names that still have a task row. None when the database cannot be read read-only."""
    if not names:
        return {}
    try:
        conn = sqlite3.connect(_read_only_uri(store.DB_PATH), uri=True, timeout=10)
    except sqlite3.Error as exc:
        log.warning("leftover worktrees: cannot open %s read-only: %s", store.DB_PATH, exc)
        return None
    try:
        conn.row_factory = sqlite3.Row
        states: dict[str, str] = {}
        for start in range(0, len(names), 500):  # chunked: SQLite caps the number of parameters
            chunk = names[start:start + 500]
            rows = conn.execute(f"SELECT id, state FROM tasks WHERE id IN ({','.join('?' * len(chunk))})", chunk)
            states.update({row["id"]: row["state"] for row in rows})
        return states
    except sqlite3.Error as exc:
        log.warning("leftover worktrees: cannot read tasks from %s read-only: %s", store.DB_PATH, exc)
        return None
    finally:
        conn.close()


def _read_only_uri(path: str | Path) -> str:
    return Path(path).expanduser().resolve().as_uri() + "?mode=ro"
