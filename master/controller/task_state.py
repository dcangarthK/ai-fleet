"""Task state: shared constants, the per-task lock registry, and row reads and compare-and-swap writes.

Moved out of tasks.py unchanged; see "Code layout" in docs/SPEC-agent-tasks.md.
"""
import asyncio
import datetime
import json
import os
import re
import time
from collections import defaultdict

from fastapi import HTTPException

from events import emit
import loopheal
from lineage import FAILURE_STATES, failure_reason, parse_reset, resolution_targets, tail
from store import db, task_root

import task_view


RUNNER_PORT = 11436
RUNNER_TOKEN = os.environ.get("RUNNER_TOKEN", "")
FLEET_DIR = os.environ.get("FLEET_DIR")
LOCAL_RUNNER = os.environ.get("FLEET_LOCAL_RUNNER", f"http://127.0.0.1:{RUNNER_PORT}").rstrip("/")
MASTER_ID = "master"
POLL_SECONDS = float(os.environ.get("FLEET_TASK_POLL_SECONDS", "3"))

MODES = ["read-only", "supervised", "auto-edit", "full"]
DEFAULT_MODE = "auto-edit"
NEEDS_APPROVAL = {"supervised", "full"}
AGENTS = {"claude", "codex", "opencode", "ollama"}
ROLE_RE = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
ACTIVE = {"queued", "awaiting_approval", "starting", "working"}
CONTINUATION_PROMPT_MAX = 16384  # T2, 2026-12-05 Tandem audit: bytes
SETTLED = {"review", "failed", "blocked", "interrupted", "done", "cancelled", "capped"}  # capped: Part H, not a failure
RESUMABLE = {"review", "failed", "blocked", "interrupted", "capped"}
REVIEW_KINDS = {"review", "re_review", "final_review", "security_review"}
REVIEW_VERDICT_RE = re.compile(r"^\s*(?:[-*#>]\s*)?\**verdict\**\s*:\s*\**\s*"
                               r"(APPROVE[D]?|CHANGES|REQUEST_CHANGES|LGTM|REJECT)\s*$", re.I)
BARE_REVIEW_VERDICT_RE = re.compile(r"^\s*\**(APPROVE[D]?|CHANGES|REQUEST_CHANGES|LGTM|REJECT)\**\s*$", re.I)

_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


# ---------- task helpers ----------

def get_task(task_id: str) -> dict:
    with db() as c:
        row = c.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        raise HTTPException(404, f"unknown task {task_id}")
    return task_view.task_view(row)


def with_root(task: dict) -> dict:
    with db() as c:
        task["root_id"] = task_root(c, task["id"])
    return task


def update(task_id: str, **fields) -> None:
    fields["updated_at"] = time.time()
    cols = ", ".join(f"{k}=?" for k in fields)
    with db() as c:
        c.execute(f"UPDATE tasks SET {cols} WHERE id=?", (*fields.values(), task_id))


def transition(task: dict, expected: set[str], state: str, *, where_node: str | None = None, quiet: bool = False,
               **fields) -> bool:
    """Move the task to `state` only if it is still in one of `expected` (and, with `where_node`, still on that
    node: a start's lease, docs/SPEC-live-monitor.md 12.5). Returns whether it moved."""
    now = time.time()
    if state == "working":
        fields.setdefault("run_started_at", now)
    elif state in SETTLED:
        if task["state"] in ACTIVE:
            fields.setdefault("ended_at", now)
        if task.get("run_started_at") and "agent_seconds" not in fields:
            # Agent time counts only while a run is going, not while a human reviews.
            fields.update(close_run(task, now))
    if state in FAILURE_STATES:
        merged = {**task, **fields}
        explicit = fields.get("failure_reason")  # a caller that knows why (start_refused) is not second-guessed
        reason = explicit or task_view.map_reason(merged, failure_reason(merged, None, state))
        fields["failure_reason"] = reason
        if task.get("agent") == "opencode" and reason in ("auth", "credit") and task["state"] != state:
            emit(task["id"], "task.escalated", {"title": task["title"], "node": task.get("node_id"),
                                                "reason": "Zen: owner action needed (%s)" % reason})
        fields["resets_at"] = None
        if reason == "limit" and not explicit:
            text = f"{tail(merged.get('result'))}\n{tail(merged.get('error'))}"
            fields["resets_at"] = parse_reset(text, merged.get("ended_at") or now)
    else:
        fields.setdefault("failure_reason", None)
        fields.setdefault("resets_at", None)
    fields["updated_at"] = now
    cols = ", ".join(f"{k}=?" for k in fields)
    marks = ",".join("?" * len(expected))
    with db() as c:
        node_sql, node_args = (" AND node_id=?", (where_node,)) if where_node is not None else ("", ())
        moved = c.execute(f"UPDATE tasks SET state=?, {cols} WHERE id=? AND state IN ({marks}){node_sql}",
                          (state, *fields.values(), task["id"], *expected, *node_args)).rowcount == 1
    if moved and state != task["state"] and not quiet:  # quiet: the caller emits its own event (a stall nudge)
        data = {"title": task["title"], "from": task["state"], "node": task["node_id"], "agent": task["agent"]}
        if fields.get("failure_reason"):
            data["failure_reason"] = fields["failure_reason"]
        emit(task["id"], f"task.{state}", data)
    if moved and task["state"] in ACTIVE and state in SETTLED:
        record_review({**task, **fields})
    if moved and state in ("review", "done"):
        auto_resolve(task["id"])
    return moved


def record_review(task: dict) -> None:
    """Store a settled review on its reviewed task; the most recently settled review wins."""
    if task.get("kind") not in REVIEW_KINDS:
        return
    reviewed_id = task.get("review_of") or task.get("parent_id")
    if not isinstance(reviewed_id, str) or not reviewed_id:
        return
    verdict = review_verdict(task.get("result"))
    record = {"verdict": verdict, "by": task["id"], "commit": task.get("reviewed_commit")}
    with db() as c:
        c.execute("UPDATE tasks SET review=?, updated_at=? WHERE id=?", (json.dumps(record), time.time(), reviewed_id))


def review_verdict(result: object) -> str:
    """Map only the first non-empty review line to the merge guard's verdict vocabulary."""
    first = next((line for line in result.splitlines() if line.strip()), "") if isinstance(result, str) else ""
    found = REVIEW_VERDICT_RE.match(first) or BARE_REVIEW_VERDICT_RE.match(first)
    if not found:
        return "none"
    token = found.group(1).upper()
    return "APPROVE" if token in {"APPROVE", "APPROVED", "LGTM"} else "CHANGES"


def lineage_rows(c, root_id: str) -> dict[str, dict]:
    """Every task in the work item rooted at `root_id` (the root and all its descendants), keyed by id."""
    items: dict[str, dict] = {}
    frontier = [root_id]
    while frontier:
        marks = ",".join("?" * len(frontier))
        rows = c.execute(f"SELECT id,parent_id,link,title,state,resolution FROM tasks WHERE id IN ({marks}) "
                         f"OR parent_id IN ({marks})", (*frontier, *frontier)).fetchall()
        frontier = []
        for row in rows:
            if row["id"] not in items:
                items[row["id"]] = dict(row)
                frontier.append(row["id"])
    return items


def auto_resolve(task_id: str) -> None:
    """A task just ended well: mark the earlier failed attempts it supersedes as resolved by it."""
    with db() as c:
        items = lineage_rows(c, task_root(c, task_id))
        success = items.get(task_id)
        targets = resolution_targets(success, items) if success else []
        blob = json.dumps({"kind": "resolved_by", "task_id": task_id, "title": success["title"] if success else None,
                           "at": time.time()})
        targets = [t for t in targets
                   if c.execute("UPDATE tasks SET resolution=? WHERE id=? AND resolution IS NULL", (blob, t)).rowcount]
    for target in targets:
        emit(target, "task.resolved", {"title": items[target]["title"], "kind": "resolved_by", "by_task": task_id})


SUPERSEDABLE = ("failed", "interrupted", "blocked", "capped")  # dashboard spec D3d: what `supersedes` may name


def mark_superseded(c, target: str, task_id: str, title: str, at: float) -> bool:
    """Dashboard spec D3d: inside the caller's transaction, resolve `target` as resolved_by the task being created,
    only while it is still supersedable and unresolved. Returns whether it was written; the caller emits the event."""
    blob = json.dumps({"kind": "resolved_by", "task_id": task_id, "title": title, "at": at})
    marks = ",".join("?" * len(SUPERSEDABLE))
    return c.execute(f"UPDATE tasks SET resolution=?, updated_at=? WHERE id=? AND resolution IS NULL "
                     f"AND state IN ({marks})", (blob, at, target, *SUPERSEDABLE)).rowcount == 1


def close_run(task: dict, end: float) -> dict:
    """Fields that add the current run's duration to agent_seconds and mark the run closed."""
    start = task.get("run_started_at")
    return {"agent_seconds": (task.get("agent_seconds") or 0) + max(0, end - start), "run_started_at": None}


def iso_epoch(value) -> float | None:
    try:
        return datetime.datetime.fromisoformat(value).timestamp()
    except (TypeError, ValueError):
        return None


def job_fields(job: dict, task: dict | None = None) -> dict:
    # The runner's own error line (a Codex usage-limit message, say) is kept for a run that has ended, so the
    # failure reason and reset time can be read from it; a run in progress has none.
    error = job.get("error") if isinstance(job.get("error"), str) and job.get("state") != "running" else None
    fields = {"session_id": job.get("session_id"), "result": job.get("result"),
            "denials": json.dumps(job.get("denials") or []), "exit_code": job.get("exit_code"),
            "gate_result": gate_field(job, task),
            "branch": job.get("branch"), "cwd": job.get("cwd"), "error": error or None,
            # what the agent CLI reported for this run (runner 2.1); null when it reported nothing
            "usage": json.dumps(job["usage"]) if isinstance(job.get("usage"), dict) else None,
            "num_turns": job.get("num_turns") if isinstance(job.get("num_turns"), int) else None,
            "limits_applied": json.dumps(job["limits_applied"]) if isinstance(job.get("limits_applied"), dict) else None}
    if job.get("state") == "capped" and isinstance(job.get("cap"), dict):
        fields["cap"] = json.dumps(job["cap"])
    context = job.get("last_context")
    if isinstance(context, int) and not isinstance(context, bool) and context >= 0:
        fields["last_context"] = context  # kept when the runner (an older one) reports none
    # Which profile and account ran it, when the runner says (otherwise the stored default stays).
    if isinstance(job.get("profile"), str) and job["profile"]:
        fields["profile"] = job["profile"][:64]
    if isinstance(job.get("account_label"), str) and job["account_label"]:
        fields["account_label"] = job["account_label"][:64]
    return fields


# ---------- polling runners ----------

# Runner gate states for a gate that ended without a pass/fail verdict (docs/SPEC-controller-intelligence.md C10c/d).
GATE_ENDED_BADLY = ("timed_out", "error")


def outcome(task: dict, job: dict) -> str:
    """Map a runner job onto a task state."""
    state = job.get("state")
    if state == "running":
        return "working"
    if state == "cancelled":
        return "cancelled"
    if state == "capped" and loopheal.is_loop_cut(job):
        return loopheal.loop_outcome(task, job)  # Part G 5: failed(loop), or a verdict review settled
    if state == "capped":
        return "capped"  # hit its turn/context cap (Part H 3.2): settled, with a handoff summary; not a failure
    if state == "lost":
        return "interrupted"
    if job.get("denials") and task["mode"] != "read-only":
        return "blocked"
    if job.get("exit_code") != 0:
        return "failed"
    if not task["gate"]:
        return "review"
    gate = (job.get("gate") or {}).get("state")
    if gate in ("pending", "running"):
        return "working"
    if gate in GATE_ENDED_BADLY:
        return "review"  # C10d: the work is on the branch; the gate's own state says why it has no verdict
    return "review" if gate == "passed" else "failed"  # a requested gate must actually pass


def gate_field(job: dict, task: dict | None) -> str | None:
    """The gate_result to store: the runner's, or an explicit reason when no gate ran (never NULL for a task the
    caller names). A real result already stored is not replaced by a reason."""
    if job.get("gate"):
        return json.dumps(job["gate"])
    if task is None:
        return None
    current = task.get("gate_result")
    if isinstance(current, dict) and current.get("state") in ("passed", "failed", *GATE_ENDED_BADLY):
        return json.dumps(current)
    if not task.get("gate"):
        return json.dumps({"state": "no_gate", "reason": "the task named no gate command"})
    return json.dumps({"state": "not_run", "reason": "the task named a gate but the runner reported no result"})


def gate_failures(parent_id: str | None) -> int:
    """Gate rounds failed so far in the work item `parent_id` belongs to (failed attempts and resumed runs)."""
    if not parent_id:
        return 0
    with db() as c:
        ids = list(lineage_rows(c, task_root(c, parent_id)))
        if not ids:
            return 0
        marks = ",".join("?" * len(ids))
        failed = c.execute(f"SELECT COUNT(*) FROM tasks WHERE id IN ({marks}) AND failure_reason='gate_failed'",
                           ids).fetchone()[0]
        resumed = c.execute(f"SELECT data FROM events WHERE type='task.resumed' AND task_id IN ({marks})", ids).fetchall()
    return failed + sum(1 for r in resumed if (json.loads(r["data"] or "{}") or {}).get("failure_reason") == "gate_failed")
