"""Leftover worktrees: a read-only count for the fleet status answer.

V8 of docs/SPEC-audit-7e4448ff-fixes.md (audit rec 11): a worktree whose task is `done` or `cancelled`, or whose
task row is gone, is leftover disk. The status answer names them so the owner can clean up; nothing here deletes,
moves or writes anything.

The root is the controller's own fleet directory setting (FLEET_DIR), as the runner uses: <fleet dir>/worktrees.
Only directories named like a task id count, so an integration branch checkout such as `wave1-int` is not mistaken
for a task's leftover worktree.
"""
import logging
import os
import re
from pathlib import Path

import task_state
from store import db

log = logging.getLogger(__name__)

LEFTOVER_STATES = {"done", "cancelled"}
ID_LIMIT = 10
# Task ids are "t-" + secrets.token_hex(4) (task_admission.py, handoff.py), e.g. t-6d0be5ec.
TASK_ID_RE = re.compile(r"^t-[0-9a-f]{8}$")


def worktrees_root() -> Path:
    """<fleet dir>/worktrees, with the same default fleet dir the rest of the controller uses."""
    base = Path(task_state.FLEET_DIR).expanduser() if task_state.FLEET_DIR else Path.home() / ".ai-fleet"
    return base / "worktrees"


def scan(root: str | Path | None = None) -> dict:
    """{"count": N, "ids": [first ten ids, sorted]}. A missing root is 0; an unreadable root is 0 and one
    warning, never an error for the route."""
    root = Path(root) if root is not None else worktrees_root()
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
    leftovers = [name for name in sorted(names) if states.get(name) in LEFTOVER_STATES or name not in states]
    return {"count": len(leftovers), "ids": leftovers[:ID_LIMIT]}


def _task_states(names: list[str]) -> dict[str, str]:
    """id -> state for the names that still have a task row. Chunked: SQLite caps the number of parameters."""
    states: dict[str, str] = {}
    if not names:
        return states
    with db() as c:
        for start in range(0, len(names), 500):
            chunk = names[start:start + 500]
            rows = c.execute(f"SELECT id, state FROM tasks WHERE id IN ({','.join('?' * len(chunk))})", chunk)
            states.update({row["id"]: row["state"] for row in rows})
    return states
