"""Agent tasks: scheduling onto node runners, lifecycle, approvals, waiting, usage.

A task is one piece of delegated work for an agent (claude, codex) or a model (ollama) on some node.
The controller decides where it runs and what state it is in; the node's runner owns the process.
See docs/SPEC-agent-tasks.md for the lifecycle and permission modes, and its "Code layout" paragraph for the
task_* modules this file re-exports.

State changes are compare-and-swap (they only apply if the task is still in the expected state) and
everything that also touches a runner holds the task's lock, so approvals, messages, cancels and the
poller can't overwrite each other.
"""
import asyncio
import datetime
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from collections import defaultdict
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator, model_validator

from events import changed, emit, events_after, events_newest, last_event_id, snapshot
import budget
import decisions
import loopheal
import policy as fleet_policy
import presence
import usage as capacity_usage
import skills as fleet_skills
from lineage import (  # noqa: F401  (re-exported: the lineage helpers are part of this module's surface)
    CHAIN_LINKS, FAILURE_STATES, HANDOFF_KINDS, LINKS, OUTCOME_KINDS, RESOLUTION_KINDS, RUNNING, clock, display_status,
    failure_reason,
    parse_reset, provider_limit, resolution_targets, tail, valid_commit,
)
from lineage import _json as lineage_json
from store import db, task_root

import task_view as task_view_module
import task_state
import task_nodes
import task_git
import task_run
import task_admission

log = logging.getLogger(__name__)

# Re-exports: every name that moved out is still reachable as tasks.<name> (docs/SPEC-tasks-split.md S2).
from task_view import (  # noqa: F401
    task_view,
    DisplayContext,
    live_display,
    map_reason,
    derive_reason,
    approvable_tools,
    denied_tool_names,
    root_in,
    moved_to,
    WORK_COLUMNS,
    outcome_display,
    attempt_entries,
)
from task_state import (  # noqa: F401
    RUNNER_PORT,
    RUNNER_TOKEN,
    FLEET_DIR,
    LOCAL_RUNNER,
    MASTER_ID,
    POLL_SECONDS,
    MODES,
    DEFAULT_MODE,
    NEEDS_APPROVAL,
    AGENTS,
    ROLE_RE,
    ACTIVE,
    CONTINUATION_PROMPT_MAX,
    SETTLED,
    RESUMABLE,
    _locks,
    get_task,
    with_root,
    update,
    transition,
    lineage_rows,
    auto_resolve,
    close_run,
    iso_epoch,
    job_fields,
    outcome,
    gate_field,
    gate_failures,
)
from task_nodes import (  # noqa: F401
    rank,
    local_minute,
    effective_policy,
    runner_url,
    RunnerError,
    node_runner_token,
    relay_token,
    runner_call,
    runner_health,
    NODE_ID_RE,
    HEALTH_FIELDS,
    POSTURE_STATUS,
    POSTURE_BACKENDS,
    clean_firewall,
    clean_inventory,
    MAX_HEALTH_JOBS,
    JOB_ID_RE,
    ACTIVITY_SOURCES,
    _number_or_none,
    clean_jobs,
    clean_health,
    merge_health,
    health_age,
    node_rows,
    ceiling,
    eligible,
    HEARTBEAT_TTL,
    NODE_POLL_SECONDS,
    in_startup_grace,
    runner_offline,
    warm_models,
    warm_models_by_engine,
    ram,
    temporary_reason,
    stored_escalation_policy,
    _esc_view,
    LABEL_RE,
    PROFILE_RE,
    profile_support,
    signed_out,
    node_slots,
    usable,
    placement,
    accounts_of,
    pick_node,
    node_of,
    budget_support,
    local_engine,
    launch_tools,
    CONTINUE_RETRY,
    TRANSIENT_INELIGIBLE,
    node_hold,
)
from task_git import (  # noqa: F401
    AUTOSAVE_SUBJECT,
    CACHE_DIRS,
    _is_noise_path,
    _only_autosave_noise,
    _branch_merged_ex,
    _branch_ref_missing,
    _branch_merged,
)
from task_run import (  # noqa: F401
    _default_model_of,
    start,
    try_start,
    recover,
    poll_task,
    _profile_is_pinned,
    _earliest_limit_reset,
    requeue_limit_wait,
    UNREACHABLE_POLLS,
    UNREACHABLE_SINCE,
    clear_unreachable,
    _poll_task,
    _clip,
    CONTINUE_BACKOFF_BASE,
    CONTINUE_BACKOFF_MAX,
    CONTINUE_SWEEP_AGE,
    _CONTINUE_RETRY,
    continuation_depth,
    auto_continue,
    continuation_sweep,
    cost_source_of,
    record_usage,
    _SECRET_PATTERNS,
    redact_secrets,
    AUTO_APPROVE_ROUNDS,
    auto_approve_denials,
    poll_loop,
    refuse_if_moved,
    continuation,
    NotAdmitted,
    refuse_if_cost_capped,
    resume,
    _send_resume,
)
from task_admission import (  # noqa: F401
    REPLACE_REASONS,
    TaskIn,
    MessageIn,
    ModeIn,
    STAGE_RE,
    INDEPENDENT_KINDS,
    profile_slots,
    check_independence,
    allocate,
    _intel_view,
    auto_pick,
    _refusal_detail,
    MAP_MAX_FILES,
    MAP_PROMPT,
    map_submit_checks,
    create_task,
)

__all__ = [
    "task_view",
    "DisplayContext",
    "live_display",
    "map_reason",
    "derive_reason",
    "approvable_tools",
    "denied_tool_names",
    "root_in",
    "moved_to",
    "WORK_COLUMNS",
    "outcome_display",
    "attempt_entries",
    "RUNNER_PORT",
    "RUNNER_TOKEN",
    "FLEET_DIR",
    "LOCAL_RUNNER",
    "MASTER_ID",
    "POLL_SECONDS",
    "MODES",
    "DEFAULT_MODE",
    "NEEDS_APPROVAL",
    "AGENTS",
    "ROLE_RE",
    "ACTIVE",
    "CONTINUATION_PROMPT_MAX",
    "SETTLED",
    "RESUMABLE",
    "_locks",
    "get_task",
    "with_root",
    "update",
    "transition",
    "lineage_rows",
    "auto_resolve",
    "close_run",
    "iso_epoch",
    "job_fields",
    "outcome",
    "gate_field",
    "gate_failures",
    "rank",
    "local_minute",
    "effective_policy",
    "runner_url",
    "RunnerError",
    "node_runner_token",
    "relay_token",
    "runner_call",
    "runner_health",
    "NODE_ID_RE",
    "HEALTH_FIELDS",
    "POSTURE_STATUS",
    "POSTURE_BACKENDS",
    "clean_firewall",
    "clean_inventory",
    "MAX_HEALTH_JOBS",
    "JOB_ID_RE",
    "ACTIVITY_SOURCES",
    "_number_or_none",
    "clean_jobs",
    "clean_health",
    "merge_health",
    "health_age",
    "node_rows",
    "ceiling",
    "eligible",
    "HEARTBEAT_TTL",
    "NODE_POLL_SECONDS",
    "in_startup_grace",
    "runner_offline",
    "warm_models",
    "warm_models_by_engine",
    "ram",
    "temporary_reason",
    "stored_escalation_policy",
    "_esc_view",
    "LABEL_RE",
    "PROFILE_RE",
    "profile_support",
    "signed_out",
    "node_slots",
    "usable",
    "placement",
    "accounts_of",
    "pick_node",
    "node_of",
    "budget_support",
    "local_engine",
    "launch_tools",
    "CONTINUE_RETRY",
    "TRANSIENT_INELIGIBLE",
    "node_hold",
    "AUTOSAVE_SUBJECT",
    "CACHE_DIRS",
    "_is_noise_path",
    "_only_autosave_noise",
    "_branch_merged_ex",
    "_branch_ref_missing",
    "_branch_merged",
    "_default_model_of",
    "start",
    "try_start",
    "recover",
    "poll_task",
    "_profile_is_pinned",
    "_earliest_limit_reset",
    "requeue_limit_wait",
    "UNREACHABLE_POLLS",
    "UNREACHABLE_SINCE",
    "clear_unreachable",
    "_poll_task",
    "_clip",
    "CONTINUE_BACKOFF_BASE",
    "CONTINUE_BACKOFF_MAX",
    "CONTINUE_SWEEP_AGE",
    "_CONTINUE_RETRY",
    "continuation_depth",
    "auto_continue",
    "continuation_sweep",
    "cost_source_of",
    "record_usage",
    "_SECRET_PATTERNS",
    "redact_secrets",
    "AUTO_APPROVE_ROUNDS",
    "auto_approve_denials",
    "poll_loop",
    "refuse_if_moved",
    "continuation",
    "NotAdmitted",
    "refuse_if_cost_capped",
    "resume",
    "_send_resume",
    "REPLACE_REASONS",
    "TaskIn",
    "MessageIn",
    "ModeIn",
    "STAGE_RE",
    "INDEPENDENT_KINDS",
    "profile_slots",
    "check_independence",
    "allocate",
    "_intel_view",
    "auto_pick",
    "_refusal_detail",
    "MAP_MAX_FILES",
    "MAP_PROMPT",
    "map_submit_checks",
    "create_task",
]


router = APIRouter()


@router.get("/api/tasks")
def list_tasks(state: str | None = None, parent_id: str | None = None, work_item: str | None = None,
               limit: int = 200) -> list[dict]:
    q, args = "SELECT * FROM tasks WHERE 1=1", []
    if work_item:
        q += " AND work_item=?"
        args.append(work_item)
    if state:
        q += f" AND state IN ({','.join('?' * len(state.split(',')))})"
        args += state.split(",")
    if parent_id:
        q += " AND parent_id=?"
        args.append(parent_id)
    ctx = task_view_module.DisplayContext()  # one load for every row's display
    with db() as c:
        rows = c.execute(q + " ORDER BY created_at DESC LIMIT ?", (*args, limit)).fetchall()
        ctx.load_cost_sources([r["id"] for r in rows])
        views = [task_view_module.task_view(r, ctx) for r in rows]
        parents = {r["id"]: r["parent_id"] for r in c.execute("SELECT id,parent_id FROM tasks")}
    for view in views:
        view["root_id"] = task_view_module.root_in(parents, view["id"])
    return views


@router.post("/api/tasks")
async def create_task_route(t: task_admission.TaskIn, request: Request) -> dict:
    return await task_admission.create_task(t, scope=getattr(request.state, "scope", "admin"))


@router.get("/api/tasks/{task_id}/propose-reviewer")
def propose_reviewer_route(task_id: str) -> dict:
    import reviewer
    return reviewer.propose(task_id)


@router.get("/api/tasks/wait")
async def wait(ids: str, request: Request, timeout: float = 300, mode: str = "all") -> dict:
    """Long-poll until all (or any) of the tasks leave the active states, or the timeout passes. A bridge session's
    open wait is shown on Live (docs/SPEC-live-monitor.md 2.4), from local or operate+ callers only."""
    wanted = [i for i in ids.split(",") if i]
    for i in wanted:
        task_state.get_task(i)
    counted = getattr(request.state, "scope", "admin") in ("operate", "admin")
    session = presence.session_of(request.headers) if counted else None
    presence.wait_started(session, wanted)
    try:
        return await _wait(wanted, timeout, mode)
    finally:
        presence.wait_ended(session, wanted)


async def _wait(wanted: list[str], timeout: float, mode: str) -> dict:
    deadline = time.monotonic() + min(max(timeout, 1), 1800)
    while True:
        since = snapshot()  # before reading state, so an event in between still wakes us
        tasks = [task_state.get_task(i) for i in wanted]
        n_settled = sum(t["state"] not in task_state.ACTIVE for t in tasks)
        done = n_settled > 0 if mode == "any" else n_settled == len(tasks)
        if done or events.shutting_down() or time.monotonic() >= deadline:
            return {"timed_out": not done,
                    "tasks": [{k: t[k] for k in ("id", "title", "state", "agent", "node_id", "exit_code", "error")}
                              | {"result": (t["result"] or "")[:2000]} for t in tasks]}
        await changed(since, min(30, deadline - time.monotonic()))


@router.get("/api/batch_report")
def batch_report_route(ids: str) -> dict:
    import batch_report
    wanted = [i for i in ids.split(",") if i][:100]
    return {"tasks": batch_report.report(wanted)}


@router.get("/api/tasks/{task_id}")
def read_task(task_id: str) -> dict:
    import handoff
    view = task_state.with_root(task_state.get_task(task_id))
    view["planned"] = handoff.planned_action(view)  # what happens to a limited task (docs/SPEC-limit-handoff.md 5)
    return view


@router.get("/api/tasks/{task_id}/log")
async def task_log(task_id: str, offset: int = 0) -> dict:
    task = task_state.get_task(task_id)
    if task["state"] in ("queued", "awaiting_approval", "starting"):
        return {"offset": 0, "text": ""}
    return await task_nodes.runner_call(task_nodes.node_of(task), "GET", f"/jobs/{task_id}/log?offset={offset}")


@router.get("/api/tasks/{task_id}/diff")
async def task_diff(task_id: str) -> dict:
    task = task_state.get_task(task_id)
    out = await task_nodes.runner_call(task_nodes.node_of(task), "GET", f"/jobs/{task_id}/diff")
    return _with_iac_warnings(out)


IAC_REVIEW_TEMPLATE = (
    "Possible state-migrating change. Prove the migration path from provider docs or source: is moved / import / "
    "removed supported for this type? Any destroy-then-create gap? A review that does not answer this is CHANGES.")


def _with_iac_warnings(out: dict) -> dict:
    """C8: warn about Terraform state-migrating changes. A warning and a review template only; it blocks nothing,
    and a classifier failure leaves the diff intact with no warnings."""
    import iac_guard
    try:
        warnings = iac_guard.classify(out.get("diff") or "")
    except Exception as exc:
        log.error("iac_guard.classify failed: %r", exc)
        warnings = []
    out = {**out, "iac_warnings": warnings}
    if warnings:
        out["iac_review_template"] = IAC_REVIEW_TEMPLATE
    return out


@router.post("/api/tasks/{task_id}/message")
async def message(task_id: str, m: task_admission.MessageIn) -> dict:
    async with task_state._locks[task_id]:
        task = task_state.get_task(task_id)
        task_run.refuse_if_moved(task)
        if task["state"] in task_state.ACTIVE:
            raise HTTPException(409, f"{task_id} is {task['state']}: wait_tasks until it settles, then message it, "
                                     "or cancel_task")
        if task["state"] not in task_state.RESUMABLE:
            raise HTTPException(409, f"can't message a task that is {task['state']}")
        # resume() applies the continuation admission (docs/SPEC-limit-handoff.md 4.5): a defer or refusal is a 409.
        await task_run.resume(task, m.text, [], reset_auto_approvals=True, record_message=True)
    return task_state.get_task(task_id)


@router.post("/api/tasks/{task_id}/approve")
async def approve(task_id: str) -> dict:
    """User-only (dashboard): start an awaiting task, or grant a blocked task the tools it was denied."""
    async with task_state._locks[task_id]:
        task = task_state.get_task(task_id)
        task_run.refuse_if_moved(task)
        if task["state"] == "awaiting_approval":
            if task_state.transition(task, {"awaiting_approval"}, "queued", ended_at=None, auto_approvals=0):
                emit(task_id, "task.approved", {"title": task["title"]})
                await task_run.try_start(task_state.get_task(task_id))
        elif task["state"] == "blocked":
            tools = task_view_module.denied_tool_names(task)
            # Approving tools never bypasses admission: a limited or busy account, or the node's policy, gives 409.
            await task_run.resume(task, "The user approved the tools you were denied: " + ", ".join(tools)
                         + ". Continue the task.", tools, reset_auto_approvals=True)
            emit(task_id, "task.approved", {"title": task["title"], "tools": tools})
        else:
            raise HTTPException(409, f"nothing to approve: task is {task['state']}")
    return task_state.get_task(task_id)


@router.post("/api/tasks/{task_id}/reject")
async def reject(task_id: str) -> dict:
    async with task_state._locks[task_id]:
        task = task_state.get_task(task_id)
        if not task_state.transition(task, {"awaiting_approval", "blocked"}, "cancelled", error="rejected by user"):
            raise HTTPException(409, f"nothing to reject: task is {task['state']}")
    return task_state.get_task(task_id)


@router.post("/api/tasks/{task_id}/cancel")
async def cancel(task_id: str) -> dict:
    async with task_state._locks[task_id]:
        task = task_state.get_task(task_id)
        if task["state"] in ("done", "cancelled"):
            return task
        fields = {}
        was_running = task["state"] in ("starting", "working")
        if was_running:
            try:
                job = await task_nodes.runner_call(task_nodes.node_of(task), "POST", f"/jobs/{task_id}/cancel")
                if isinstance(job.get("usage"), dict):
                    fields["usage"] = json.dumps(job["usage"])
            except HTTPException as e:
                if e.status_code != 404:
                    raise
        if task_state.transition(task, task_state.ACTIVE | task_state.RESUMABLE, "cancelled", **fields) and was_running:
            task_run.record_usage(task_id)
        task_run.clear_unreachable(task_id)
    return task_state.get_task(task_id)


class CompleteIn(BaseModel):
    accept_partial: bool = False
    reason: str = ""


# Settled states with no accepted result: completing one needs accept_partial and a reason (controller spec C1).
NO_RESULT_STATES = {"capped", "failed", "blocked", "interrupted"}
PARTIAL_REASON_MAX = 300


@router.post("/api/tasks/{task_id}/complete")
async def complete(task_id: str, body: CompleteIn | None = None, request: Request = None) -> dict:
    """review -> done. done -> 200 with nothing written. capped/failed/blocked/interrupted -> 409 unless the body
    has accept_partial=true and a reason of 1 to 300 characters; that records the acceptance (task.accepted_partial)."""
    async with task_state._locks[task_id]:
        task = task_state.get_task(task_id)
        state = task["state"]
        if state == "done":
            return task
        if state == "review":
            if not task_state.transition(task, {"review"}, "done"):
                raise HTTPException(409, f"can't complete a task that is {task_state.get_task(task_id)['state']}")
        elif state in NO_RESULT_STATES:
            if not (body and body.accept_partial):
                raise HTTPException(409, f"{task_id} is {state}: it has no accepted result. Pass accept_partial=true "
                                         "with a reason to close it anyway, or message it to continue")
            reason = body.reason.strip()
            if not 1 <= len(reason) <= PARTIAL_REASON_MAX:
                raise HTTPException(400, f"reason must be 1 to {PARTIAL_REASON_MAX} characters when accept_partial is true")
            if not task_state.transition(task, {state}, "done"):
                raise HTTPException(409, f"can't complete a task that is {task_state.get_task(task_id)['state']}")
            # A resolution owned by a limit handoff (or any other) is never overwritten: only a task with none gets one.
            with db() as c:
                c.execute("UPDATE tasks SET resolution=? WHERE id=? AND (resolution IS NULL OR resolution='')",
                          (json.dumps({"kind": "accepted_partial", "from_state": state, "reason": reason,
                                       "at": time.time()}), task_id))
            emit(task_id, "task.accepted_partial", {"title": task["title"], "from_state": state, "reason": reason,
                                                    "actor": getattr(getattr(request, "state", None), "actor", None)})
        else:
            raise HTTPException(409, f"can't complete a task that is {state}")
    return task_state.get_task(task_id)


RESOLVABLE = {"failed", "interrupted", "blocked", "cancelled", "review", "capped"}


class ResolveIn(BaseModel):
    kind: str
    commit: str | None = None
    by: str | None = None
    note: str | None = None


class OutcomeIn(BaseModel):
    kind: str
    commit: str | None = None


@router.post("/api/tasks/{task_id}/resolve")
async def resolve(task_id: str, body: ResolveIn, request: Request) -> dict:
    """Admin only: record that a settled task no longer needs attention. Never changes the task's state,
    so a blocked task stays blocked (it only stops being listed as needing attention)."""
    async with task_state._locks[task_id]:
        task = task_state.get_task(task_id)
        if body.kind not in ("dismissed", "done_elsewhere"):
            raise HTTPException(400, "kind must be dismissed or done_elsewhere")
        by = (body.by or "").strip()[:120]
        commit = (body.commit or "").strip()
        if commit and not valid_commit(commit):
            raise HTTPException(400, "commit must be 7 to 40 hex characters")
        if body.kind == "done_elsewhere" and not by:
            raise HTTPException(400, "done_elsewhere needs 'by' (who finished it)")
        if task["state"] not in RESOLVABLE:
            raise HTTPException(409, f"can't resolve a task that is {task['state']}")
        if (task.get("resolution") or {}).get("kind") in HANDOFF_KINDS:
            raise HTTPException(409, "a limit handoff owns this task's resolution")
        resolution: dict = {"kind": body.kind, "at": time.time()}
        if by:
            resolution["by"] = by
        if commit:
            resolution["commit"] = commit
        if body.note and body.note.strip():
            resolution["note"] = body.note.strip()[:500]
        # Conditional: a handoff claim written since the read above (it doesn't take this task lock) wins.
        marks = ",".join("?" * len(HANDOFF_KINDS))
        with db() as c:
            moved = c.execute(f"UPDATE tasks SET resolution=?, updated_at=? WHERE id=? AND (resolution IS NULL OR "
                              f"json_extract(resolution, '$.kind') IS NULL OR "
                              f"json_extract(resolution, '$.kind') NOT IN ({marks}))",
                              (json.dumps(resolution), time.time(), task_id, *HANDOFF_KINDS)).rowcount
        if moved != 1:
            raise HTTPException(409, "a limit handoff owns this task's resolution")
    emit(task_id, "task.resolved", {"title": task["title"], "kind": body.kind, "by": by or None,
                                    "commit": commit or None, "actor": getattr(request.state, "actor", None)})
    return task_state.with_root(task_state.get_task(task_id))


@router.post("/api/tasks/{task_id}/outcome")
async def set_outcome(task_id: str, body: OutcomeIn, request: Request) -> dict:
    """Admin only: record how a work item ended. Only on a root task. Marks a settled root done for merged/done,
    but never moves a blocked or awaiting-approval task."""
    async with task_state._locks[task_id]:
        task = task_state.get_task(task_id)
        if task["parent_id"]:
            raise HTTPException(400, "an outcome belongs on the root task of the work item")
        if body.kind not in OUTCOME_KINDS:
            raise HTTPException(400, f"kind must be one of {list(OUTCOME_KINDS)}")
        commit = (body.commit or "").strip()
        if (body.kind == "merged" or commit) and not valid_commit(commit):
            raise HTTPException(400, "commit must be 7 to 40 hex characters" + (" (required for merged)" if body.kind == "merged" else ""))
        outcome_value = {"kind": body.kind, "at": time.time()}
        if commit:
            outcome_value["commit"] = commit
        task_state.update(task_id, outcome=json.dumps(outcome_value))
        if body.kind in ("merged", "done"):
            task_state.transition(task, {"review", "failed", "interrupted", "capped"}, "done")
    emit(task_id, "task.outcome", {"title": task["title"], "kind": body.kind, "commit": commit or None,
                                   "actor": getattr(request.state, "actor", None)})
    return task_state.with_root(task_state.get_task(task_id))


@router.get("/api/work")
def work_items(limit: int = 50, include_hidden: int = 0) -> list[dict]:
    """One entry per root task (a piece of work), newest activity first, with every attempt in order."""
    limit = max(1, min(limit, 500))
    # Every task with the root of its work item. An orphan (parent missing) is its own root.
    tree = ("WITH RECURSIVE tree(id, root) AS ("
            "SELECT id, id FROM tasks WHERE parent_id IS NULL OR parent_id NOT IN (SELECT id FROM tasks) "
            "UNION ALL SELECT t.id, tree.root FROM tasks t JOIN tree ON t.parent_id = tree.id)")
    with db() as c:
        # Newest `limit` work items by latest activity across the whole item (an outcome bumps updated_at too).
        hidden = "" if include_hidden else "WHERE r.hidden = 0 "
        roots = [r[0] for r in c.execute(
            f"{tree} SELECT tree.root FROM tree JOIN tasks t ON t.id = tree.id JOIN tasks r ON r.id = tree.root "
            f"{hidden}GROUP BY tree.root ORDER BY MAX(t.updated_at) DESC, tree.root LIMIT ?", (limit,))]
        if not roots:
            return []
        marks = ",".join("?" * len(roots))
        scoped = (f"WITH RECURSIVE tree(id, root) AS (SELECT id, id FROM tasks WHERE id IN ({marks}) "
                  "UNION ALL SELECT t.id, tree.root FROM tasks t JOIN tree ON t.parent_id = tree.id)")
        rows = [dict(r) for r in c.execute(
            f"{scoped} SELECT {task_view_module.WORK_COLUMNS} FROM tasks WHERE id IN (SELECT id FROM tree) ORDER BY created_at, rowid",
            roots)]
        resumed: dict[str, list[dict]] = defaultdict(list)
        for r in c.execute(f"{scoped} SELECT task_id, ts, data FROM events WHERE type='task.resumed' "
                           "AND task_id IN (SELECT id FROM tree) ORDER BY id", roots):
            resumed[r["task_id"]].append({"ts": r["ts"], "data": json.loads(r["data"] or "{}")})
    ctx = task_view_module.DisplayContext()
    by_id = {r["id"]: r for r in rows}
    parents = {r["id"]: r["parent_id"] for r in rows}
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        r["resolution"] = json.loads(r["resolution"]) if r["resolution"] else None
        task_view_module.derive_reason(r)
        groups[task_view_module.root_in(parents, r["id"])].append(r)
    items = []
    for root_id, members in groups.items():
        root = by_id[root_id]
        if root["hidden"] and not include_hidden:
            continue
        attempts = []
        for index, member in enumerate(members):
            if member["hidden"] and not include_hidden:
                continue
            for part in task_view_module.attempt_entries(member, resumed.get(member["id"], []), ctx):
                attempts.append((part["at"], index, part["run"], part))
        attempts.sort(key=lambda item: item[:3])
        shown = [{k: v for k, v in part.items() if k not in ("at", "created_at")} for *_, part in attempts]
        outcome_value = json.loads(root["outcome"]) if root["outcome"] else None
        display = task_view_module.outcome_display(outcome_value) if outcome_value else (shown[-1]["display"] if shown else display_status(root))
        activity = max([m["updated_at"] or 0 for m in members] + [(outcome_value or {}).get("at") or 0])
        items.append({"root_id": root_id, "title": root["title"], "outcome": outcome_value, "display": display,
                      "updated_at": activity, "attempts": shown})
    items.sort(key=lambda item: item["updated_at"], reverse=True)
    return items


@router.post("/api/tasks/{task_id}/cleanup")
async def cleanup(task_id: str, force: bool = False) -> dict:
    """Remove the task's worktree. The branch is only deleted when merged into main; otherwise it is kept.
    force=true keeps the old behaviour: no merge check and no branch deletion. S4: a task whose worktree a
    continuation took over is cleaned up through the newest task of its chain; both ids are reported."""
    requested, task_id = task_id, task_run.chain_tip(task_id)
    async with task_state._locks[task_id]:
        task = task_state.get_task(task_id)
        if task["state"] in task_state.ACTIVE:
            raise HTTPException(409, "task is still active")
        if task["state"] == "capped" and task.get("kind") in ("build", "fix") and task.get("worktree") and task.get("branch") and not task.get("resolution") and task.get("agent") != "opencode" and (task.get("ended_at") or task.get("updated_at") or 0) > time.time() - task_run.CONTINUE_SWEEP_AGE and task_run.continuation_depth(task) < int((budget.current_rules().get("limits") or {}).get("max_continuations", 3)):  # noqa: E501
            raise HTTPException(409, "a continuation is pending for this capped task; it needs the worktree")  # mirrors auto_continue/sweep
        import merge_close
        merged_sha = None
        if task["state"] == "review" and not force:  # D4b: read the proof before the worktree and branch go
            try:
                merged_sha = await asyncio.to_thread(merge_close.merged_proof, task)
            except Exception as exc:  # not proven; the cleanup itself carries on
                log.error("cleanup of %s: merged proof failed: %r", task_id, exc)
        job = out = await task_nodes.runner_call(task_nodes.node_of(task), "POST", f"/jobs/{task_id}/cleanup")
        if not force:
            import subprocess
            branch = task.get("branch") or "fleet/" + task_id
            merged, reason, force_delete = await asyncio.to_thread(task_git._branch_merged_ex, task.get("repo"), branch)
            out = dict(out)
            if branch in ("main", "master"):  # never delete the trunk, whatever the task row says
                out.update({"branch_kept": True, "reason": "protected branch"})
            elif await asyncio.to_thread(task_git._branch_ref_missing, task.get("repo"), branch):
                out.update({"branch_kept": False, "reason": "branch already deleted"})
            elif merged:
                done = await asyncio.to_thread(
                    subprocess.run, ["git", "-C", task["repo"], "branch", "-D" if force_delete else "-d", branch],
                    capture_output=True, text=True, timeout=30)
                if done.returncode:
                    out.update({"branch_kept": True, "reason": "delete failed: " + done.stderr.strip()[:200]})
                else:
                    out["branch_kept"] = False
            else:
                out.update({"branch_kept": True, "reason": reason})
        # The task row records the cleanup itself; the event is emitted only the first time, so a manual cleanup
        # followed by the retention sweep (which skips rows with cleaned_at) is one event.
        # Complete only on proof of merge AND a clean cleanup: the runner may have autosaved leftover files onto the
        # branch (tip moved, no longer merged), in which case the branch is kept and the task stays in review.
        if merged_sha and not force and out.get("branch_kept") is False and task_state.transition(task, {"review"}, "done"):
            try:
                merge_close.record_merged_outcome({**task, "id": task_id}, merged_sha)
            except Exception as exc:  # the task is closed; only the root's mark is missing
                log.error("cleanup of %s: could not record the merged outcome: %r", task_id, exc)
        first_time = not task.get("cleaned_at")
        recorded = True
        try:
            with db() as c:
                c.execute("UPDATE tasks SET cleaned_at=? WHERE id=? AND cleaned_at IS NULL", (time.time(), task_id))
        except sqlite3.OperationalError as e:
            # The runner already removed the worktree; failing the call now would hide that. The row is bookkeeping.
            recorded = False
            log.error("cleanup of %s: could not record cleaned_at: %r", task_id, e)
    if first_time and recorded:  # unrecorded: the next cleanup would see first_time again and emit twice
        emit(task_id, "task.cleaned_up", {"title": task["title"]})
    # The controller's task view, with the runner's answer under `job`; the MCP cleanup_task tool reads
    # branch_kept and reason at the top level.
    view = dict(task_state.get_task(task_id))
    view["job"] = job
    view["cleaned_at_recorded"] = recorded
    view["cleanup_of"] = {"requested": requested, "acted_on": task_id}
    view.update({k: out[k] for k in ("branch_kept", "reason") if k in out})
    return view


@router.get("/api/inbox")
def inbox() -> list[dict]:
    """Everything waiting on a human: approvals to start, and blocked tasks with denied permissions."""
    return list_tasks(state="awaiting_approval,blocked")


@router.post("/api/nodes/{node}/ceiling")
def set_ceiling(node: str, m: task_admission.ModeIn) -> dict:
    if m.mode not in task_state.MODES:
        raise HTTPException(400, f"mode must be one of {task_state.MODES}")
    with db() as c:
        if c.execute("UPDATE nodes SET ceiling=? WHERE id=? OR name=?", (m.mode, node, node)).rowcount != 1:
            raise HTTPException(404, f"unknown or ambiguous node {node}")
    emit(None, "node.ceiling", {"node": node, "mode": m.mode})
    return {"node": node, "ceiling": m.mode}


@router.post("/api/nodes/{node}/posture/check")
async def posture_check(node: str) -> dict:
    """"Check now" (docs/SPEC-networking.md 5.2): asks the node's runner to re-read its firewall posture. The runner
    only runs allowlisted read-only commands; nothing here or there applies a change."""
    with db() as c:
        found = c.execute("SELECT * FROM nodes WHERE id=? OR name=?", (node, node)).fetchone()
    if not found:
        raise HTTPException(404, f"unknown node {node}")
    row = dict(found)
    firewall = task_nodes.clean_firewall(await task_nodes.runner_call(row, "POST", "/posture/check", {}, timeout=15))
    with db() as c:
        current = c.execute("SELECT runner FROM nodes WHERE id=?", (row["id"],)).fetchone()
        try:
            stored = json.loads(current["runner"]) if current and current["runner"] else None
        except (ValueError, TypeError):
            stored = None
        if not isinstance(stored, dict):
            stored = {}  # no poll has stored health yet: keep the fresh posture instead of dropping it
        stored["firewall"] = firewall
        stored["firewall_seen_at"] = time.time()  # this controller's clock; live.firewall_view ages from it
        c.execute("UPDATE nodes SET runner=? WHERE id=?", (json.dumps(stored), row["id"]))
    return {"node": row["id"], "firewall": firewall}


@router.get("/api/usage")
def usage(days: int = 1) -> dict:
    """Tasks and agent run time per node and agent (time waiting on humans isn't counted), for tasks created in the
    stated window [since, until] (`window_days` days back from now). `failed` counts unsettled failures only: a failed
    or interrupted task that is settled (resolution done_elsewhere, handed_off, dismissed, resolved_by; a retry; or a
    work item that merged) is not a failure. Settled is decided by display_status/live_display (docs/SPEC-dashboard-truth
    req 1), the same helpers every other page uses."""
    now = time.time()
    since = now - days * 86400
    with db() as c:
        rows = [dict(r) for r in c.execute("""SELECT node_id, agent, COUNT(*) AS tasks,
                                   SUM(state='working') AS running,
                                   0 AS failed,
                                   CAST(SUM(COALESCE(agent_seconds, 0)
                                            + CASE WHEN state='working' THEN ? - COALESCE(run_started_at, ?) ELSE 0 END)
                                        AS INTEGER) AS seconds
                            FROM tasks WHERE created_at >= ? GROUP BY node_id, agent ORDER BY tasks DESC""",
                         (now, now, since)).fetchall()]
        by_key = {(r["node_id"], r["agent"]): r for r in rows}
        candidates = c.execute("SELECT * FROM tasks WHERE created_at >= ? AND state IN ('failed','interrupted')",
                               (since,)).fetchall()
        merged_roots: dict[str, bool] = {}
        unsettled = []
        for row in candidates:
            root = task_root(c, row["id"])
            if root not in merged_roots:
                outcome = c.execute("SELECT outcome FROM tasks WHERE id=?", (root,)).fetchone()["outcome"]
                try:
                    merged_roots[root] = (json.loads(outcome) or {}).get("kind") == "merged" if outcome else False
                except (TypeError, ValueError):
                    merged_roots[root] = False
            if not merged_roots[root]:
                unsettled.append(row)
    for row in unsettled:
        if task_view_module.task_view(row)["display"]["tone"] not in ("resolved", "muted"):
            by_key[(row["node_id"], row["agent"])]["failed"] += 1
    return {"window_days": days, "since": since, "until": now, "rows": rows}


@router.get("/api/events")
async def event_stream(request: Request, after: int | None = None) -> StreamingResponse:
    """Server-sent events: the dashboard listens here instead of polling."""
    cursor = last_event_id() if after is None else after

    async def gen():
        nonlocal cursor
        yield "retry: 3000\n\n"
        while not events.shutting_down() and not await request.is_disconnected():
            since = snapshot()
            for e in events_after(cursor):
                cursor = e["id"]
                yield f"id: {e['id']}\ndata: {json.dumps(e)}\n\n"
            await changed(since, 15)
            if events.shutting_down():
                break
            yield ": keepalive\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


@router.get("/api/events/list")
def event_list(after: int | None = None, before: int | None = None, limit: int = 200) -> list[dict]:
    """`after=<id>` alone: ascending, for incremental consumers (unchanged). Otherwise newest first; `before=<id>` pages."""
    limit = max(1, min(limit, 1000))
    if after is not None and before is None:
        return events_after(after, limit)
    return events_newest(limit, before, after or 0)
