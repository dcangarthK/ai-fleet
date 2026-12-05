"""Plan 2.4: a task whose branch was merged into main closes itself (complete + cleanup) instead of waiting for
the orchestrator. Runs as a pass of stall.sweep (itself a pass of live.sweep_once): no thread of its own.

Only tasks in state review are looked at. A task closes only on positive proof (`merged_proof`, dashboard D4a):
- its kind is a build-like one (read-only reviews and checks never own commits, so their branch tip is trivially
  "merged": review, re_review, final_review, security_review, audit, check are skipped, as is anything with review_of),
- and either the branch has commits of its own (the tip differs from the commit the branch was created at, the
  oldest reflog entry; no reflog means it can't be proven) and its tip is an ancestor of main,
- or the branch ref is gone and main's first-parent history has a `Merge fleet/<id>` commit for this exact id.
An unmerged, missing or uncheckable branch is left untouched. Never pushes; never deletes main (tasks.cleanup
refuses main/master, and `git branch -d` refuses a checked-out branch). Pipeline-owned tasks are left to the
pipeline. State and ownership are re-checked under the task lock before the task is completed.

Each sweep also publishes `lineage.MERGE_HINTS` (D4c): a fresh dict assigned in one statement, so a reader never
sees a half-built map. A closed task's root gets a `merged` outcome when nothing else in its chain is open (D9).
"""
import asyncio
import json
import os
import re
import subprocess
import time

import handoff
import lineage
import task_git
import task_state
import tasks
from events import emit
from store import db, task_root

_failed_seen: set[str] = set()  # tasks whose auto_close_failed was already emitted (once per task, per process)
PROTECTED = {"main", "master"}
READ_ONLY_KINDS = {"review", "re_review", "final_review", "security_review", "audit", "check"}
HISTORY_LIMIT = 2000  # first-parent commits of main read per repository per sweep
HINT_LIMIT = 300  # review and gate-failed tasks that get a merge hint per sweep, newest first
WAITING_HINT_LIMIT = 300  # blocked / awaiting_approval tasks that get a hint per sweep, newest first
OPEN_STATES = task_state.ACTIVE | {"review", "blocked"}  # a chain member in one of these still needs a decision


def has_own_commits(repo: str | None, branch: str) -> bool:
    """True when the branch tip is not the commit the branch started from (oldest reflog entry). Any failure or a
    missing reflog counts as False: no proof, no close."""
    def run(*args):
        return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=30)
    try:
        log = run("reflog", "show", "--format=%H", f"refs/heads/{branch}")
        tip = run("rev-parse", "--verify", "-q", f"refs/heads/{branch}")
    except (OSError, subprocess.SubprocessError):
        return False
    entries = log.stdout.split()
    if log.returncode or tip.returncode or not entries:
        return False
    return tip.stdout.strip() != entries[-1]


def _failed(task_id: str, task: dict | None, stage: str, exc) -> None:
    if task_id in _failed_seen:
        return
    _failed_seen.add(task_id)
    print(f"auto close of {task_id} failed at {stage}: {exc!r}")
    emit(task_id, "task.auto_close_failed", {"title": (task or {}).get("title"), "stage": stage,
                                             "error": str(exc)[:300]})


def _build_like(task: dict, task_id: str) -> bool:
    return (task.get("kind") not in READ_ONLY_KINDS and not task.get("review_of")
            and not handoff.pipeline_owned(task_id))


def _eligible(task: dict, task_id: str) -> bool:
    return task["state"] == "review" and _build_like(task, task_id)


# ---------- proof ----------

def _read_history(repo: str) -> list[tuple[str, str]] | None:
    """(sha, subject) of main's first-parent history, newest first. None when git can't say."""
    try:
        out = subprocess.run(["git", "-C", repo, "log", "--first-parent", "-n", str(HISTORY_LIMIT),
                              "--format=%H%x09%s", "main"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode:
        return None
    rows = []
    for line in out.stdout.splitlines():
        sha, _tab, subject = line.partition("\t")
        rows.append((sha, subject))
    return rows


def _history(repo: str, cache: dict | None) -> list[tuple[str, str]] | None:
    """The repository's history, read once per repository when a sweep passes its cache."""
    if cache is None:
        return _read_history(repo)
    if repo not in cache:
        cache[repo] = _read_history(repo)
    return cache[repo]


def _merge_commit(repo: str, task_id: str, cache: dict | None) -> str | None:
    """Short sha of the newest `Merge fleet/<id>` commit on main's first-parent history. The id must end there:
    a following id character (so t-ab12 is not t-ab12cd34) means a different task."""
    pattern = re.compile(r"Merge fleet/" + re.escape(task_id) + r"(?![\w-])")
    for sha, subject in _history(repo, cache) or []:
        if pattern.match(subject):
            return sha[:7]
    return None


def _tip_sha(repo: str, branch: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", repo, "rev-parse", "--short=7", "--verify", "-q", f"refs/heads/{branch}"],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None if out.returncode == 0 else None


def _checkable(task: dict, task_id: str) -> tuple[str, str] | None:
    """(repo, branch) for a task whose work could be on main; None when nothing can be said about it."""
    if not _build_like(task, task_id):
        return None
    repo = task.get("repo")
    if not repo or not os.path.isdir(repo):
        return None
    branch = task.get("branch") or "fleet/" + task_id
    return None if branch in PROTECTED else (repo, branch)


def _proof(task: dict, task_id: str, cache: dict | None) -> str | None:
    target = _checkable(task, task_id)
    if not target:
        return None
    repo, branch = target
    if task_git._branch_ref_missing(repo, branch):
        return _merge_commit(repo, task_id, cache)
    if not has_own_commits(repo, branch):
        return None
    merged, _reason = tasks._branch_merged(repo, branch)
    return _tip_sha(repo, branch) if merged else None


def merged_proof(task: dict, histories: dict | None = None) -> str | None:
    """Short sha proving this task's work is on main, or None. Blocking git: call it through asyncio.to_thread.
    Answers only for a build-like task (the task's state is the caller's business). `histories` is the per-sweep
    cache of main's first-parent history; without it the history is read when needed."""
    return _proof(task, task["id"], histories)


def _hint(task: dict, cache: dict | None, proofs: dict | None = None) -> str | None:
    """D4c: "merged" (work proven on main: a review, gate_failed, blocked or awaiting_approval task), "no_branch"
    (a review, blocked or awaiting_approval task whose repo or branch is gone with no merge proof), or
    "merged_unproven" (a review task only), else None; a task with no repo set never had a branch, so it gets None.
    Blocking git."""
    task_id = task["id"]
    if not _build_like(task, task_id):
        return None
    review = task["state"] == "review"
    # Hint only, never closed (spec E3). The runner reports `branch` only when it made a worktree branch and the
    # controller stores it when the job starts, so a row without one never had a branch to lose.
    waiting = task["state"] in ("blocked", "awaiting_approval") and bool(task.get("branch"))
    repo = task.get("repo")
    if not repo:
        return None
    if not os.path.isdir(repo):
        return "no_branch" if review else None
    target = _checkable(task, task_id)
    if not target:
        return None
    proved = proofs[task_id] if proofs is not None and task_id in proofs else _proof(task, task_id, cache)
    if proved:
        return "merged"
    if not (review or waiting):
        return None
    branch = target[1]
    if task_git._branch_ref_missing(repo, branch):
        return "no_branch" if _history(repo, cache) is not None else None
    if review and not has_own_commits(repo, branch) and tasks._branch_merged(repo, branch)[0]:
        return "merged_unproven"
    return None


# ---------- merged outcome (D9) ----------

def record_merged_outcome(task: dict, sha: str) -> bool:
    """Write {"kind": "merged", "commit": sha, "at": now} on the task's root. Only when the root has no outcome yet
    and the closing task is the root, or no other task of its chain is active, in review or blocked: a root outcome
    of merged makes every settled attempt read "Merged", which would hide a sibling that still needs a decision."""
    with db() as c:
        root = task_root(c, task["id"])
        row = c.execute("SELECT title, outcome FROM tasks WHERE id=?", (root,)).fetchone()
        if not row or row["outcome"]:
            return False
        if root != task["id"]:
            chain = task_state.lineage_rows(c, root)
            if any(i != task["id"] and r["state"] in OPEN_STATES for i, r in chain.items()):
                return False
        value = json.dumps({"kind": "merged", "commit": sha, "at": time.time()})
        moved = c.execute("UPDATE tasks SET outcome=?, updated_at=? WHERE id=? AND (outcome IS NULL OR outcome='')",
                          (value, time.time(), root)).rowcount == 1
    if moved:
        emit(root, "task.outcome", {"title": row["title"], "kind": "merged", "commit": sha, "actor": "auto-close"})
    return moved


# ---------- close ----------

async def close_if_merged(task_id: str, histories: dict | None = None, proofs: dict | None = None) -> bool:
    """Close one review task if its work is proven on main. True when closed. `proofs`, when given, receives the
    proof found (None for no proof) so the sweep's hint pass does not run it again."""
    task = tasks.get_task(task_id)
    if not _eligible(task, task_id):
        return False
    repo = task.get("repo")
    if not repo or not os.path.isdir(repo):
        return False  # nothing to check: no repo, no close, no event
    branch = task.get("branch") or "fleet/" + task_id
    sha = await asyncio.to_thread(_proof, task, task_id, histories)
    if proofs is not None:
        proofs[task_id] = sha
    if not sha:
        return False
    async with tasks._locks[task_id]:
        task = tasks.get_task(task_id)  # re-check under the lock: the state may have moved while git ran
        if not _eligible(task, task_id) or not tasks.transition(task, {"review"}, "done"):
            return False
    try:
        record_merged_outcome({**task, "id": task_id}, sha)
    except Exception as exc:  # the task is closed; only the root's mark is missing
        _failed(task_id, task, "outcome", exc)
    try:
        await tasks.cleanup(task_id)
    except Exception as exc:  # completed but not cleaned: the owner can still clean up by hand
        _failed(task_id, task, "cleanup", exc)
        return True
    emit(task_id, "task.auto_closed", {"title": task["title"], "branch": branch, "cleaned": True})
    return True


async def sweep() -> list[str]:
    """One pass over the review tasks; returns the ids closed. Then publishes the merge hints."""
    with db() as c:
        ids = [r[0] for r in c.execute("SELECT id FROM tasks WHERE state='review' ORDER BY updated_at, rowid")]

        def hint_rows(where: str, limit: int) -> list[str]:
            """Newest ids matching `where`, capped at `limit`, with the filters every hint row shares."""
            return [r[0] for r in c.execute(
                "SELECT id FROM tasks WHERE " + where + " AND review_of IS NULL "
                "AND (kind IS NULL OR kind NOT IN (" + ",".join("?" * len(READ_ONLY_KINDS)) + ")) "
                "ORDER BY updated_at DESC, rowid DESC LIMIT ?", (*sorted(READ_ONLY_KINDS), limit))]

        # Review and gate-failed rows keep HINT_LIMIT; blocked / awaiting rows (spec E3, hint-only, never closed) get
        # WAITING_HINT_LIMIT of their own, so neither group can push the other out of the hint set however many rows
        # the other has. Both newest first.
        hint_ids = hint_rows(
            "(state='review' OR (state='failed' AND failure_reason='gate_failed' "
            "AND (resolution IS NULL OR resolution='')))", HINT_LIMIT)
        hint_ids += hint_rows("state IN ('blocked','awaiting_approval')", WAITING_HINT_LIMIT)
    histories: dict = {}
    proofs: dict = {}
    closed = []
    for task_id in ids:
        try:
            if await close_if_merged(task_id, histories, proofs):
                closed.append(task_id)
        except Exception as exc:  # one task must not stop the others
            _failed(task_id, None, "check", exc)
    hints: dict[str, str] = {}
    for task_id in hint_ids:
        if task_id in closed:
            continue
        try:
            hint = await asyncio.to_thread(_hint, tasks.get_task(task_id), histories, proofs)
        except Exception as exc:
            _failed(task_id, None, "hint", exc)
            continue
        if hint:
            hints[task_id] = hint
    lineage.MERGE_HINTS = hints
    return closed
