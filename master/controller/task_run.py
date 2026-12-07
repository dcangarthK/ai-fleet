"""Runner lifecycle: start, recover, poll, limit requeue, continuations, usage and resume.

Moved out of tasks.py unchanged; see "Code layout" in docs/SPEC-agent-tasks.md.
"""
import asyncio
import json
import re
import time

from fastapi import HTTPException

from events import emit
import budget
import loopheal
import tokens
import usage as capacity_usage
from lineage import clock, display_status, provider_limit, tail
from store import db

import task_view
import task_state
import task_nodes


def _default_model_of(task: dict) -> str | None:
    """The kind default recorded at admission (placement.default_model). A row from before that key existed
    (key absent, not None) falls back to the kind's default."""
    placement = task.get("placement") or {}
    if "default_model" in placement:
        return placement["default_model"]
    return budget.default_model(task["agent"], task.get("kind"))


# D3a: a busy runner (429 at start) is a wait, held in memory. Task id -> {"since", "retry_at"}; nothing in the
# database changes (not_before / budget_wait stay NULL, so try_start, capacity.restart_requeued and
# capacity._waiting never see it). After a restart the map is empty and the task tries again at once.
BUSY_RETRY_S = 15
BUSY_GIVE_UP_S = 3600
BUSY_TEXT = "runner busy, retrying"
_busy: dict[str, dict] = {}


def _refuse_start(task: dict, error: str) -> None:
    """Fail a task whose start was refused; state and reason are written in one transition."""
    task_state.transition(task, {"starting"}, "failed", error=error, failure_reason="start_refused")


async def _retry_queued(task_id: str) -> None:
    try:
        async with task_state._locks[task_id]:
            task = task_state.get_task(task_id)
            if task["state"] != "queued":
                _busy.pop(task_id, None)
                return
            before = (_busy.get(task_id) or {}).get("retry_at")
            await try_start(task)
            held = _busy.get(task_id)
            # A real attempt that got 429 already scheduled its own retry (_runner_busy); only an early wake-up
            # (retry_at unchanged, no attempt made) needs rescheduling here.
            if held and held["retry_at"] == before and task_state.get_task(task_id)["state"] == "queued":
                remaining = held["retry_at"] - capacity_usage.now()
                if remaining > 0:  # woke early: without this the task would wait for ever
                    _schedule_retry(task_id, remaining)
    except Exception as exc:  # a wake-up must never raise into the loop; recover() and the next event retry
        print(f"busy retry of {task_id} failed: {exc!r}")


def _schedule_retry(task_id: str, delay: float) -> None:
    """One wake-up for the busy task: nothing else polls queued tasks, so without it the task waits for an event."""
    loop = asyncio.get_running_loop()
    loop.call_later(delay, lambda: loop.create_task(_retry_queued(task_id)))


def _runner_busy(task: dict) -> None:
    """The runner answered 429 (caller holds the task lock; the task is 'starting')."""
    now = capacity_usage.now()
    entry = _busy.setdefault(task["id"], {"since": now})
    if now - entry["since"] >= BUSY_GIVE_UP_S:
        _busy.pop(task["id"], None)
        _refuse_start(task, "could not start: runner busy for too long")
        return
    entry["retry_at"] = now + BUSY_RETRY_S
    if task_state.transition(task, {"starting"}, "queued", quiet=True, error=BUSY_TEXT):
        _schedule_retry(task["id"], BUSY_RETRY_S)


async def start(task: dict) -> None:
    """Start (or adopt) the runner job. Caller holds the task lock and has moved it to 'starting'."""
    node = task_nodes.node_of(task)
    policy = task["policy"]
    runner_policy = {name: policy[name] for name in ("filesystem", "tools", "network") if name in policy}
    if "task_minutes" in (policy.get("limits") or {}):
        runner_policy["limits"] = {"task_minutes": policy["limits"]["task_minutes"]}
    body = {"id": task["id"], "agent": task["agent"], "prompt": task["prompt"], "mode": task["mode"],
            "repo": task["repo"], "worktree": bool(task["worktree"]), "cwd": None,
            # Part H 3.7: the kind's default for a task that named a kind but no model (admitted on it).
            "model": task["model"] or _default_model_of(task),
            "gate": task["gate"], "allowed_tools": list(task.get("approved_tools") or []), "resume_session": None,
            "instructions": task["instructions"], "policy": runner_policy, "policy_hash": task["policy_hash"]}
    if task["agent"] == "ollama" and (task.get("engine") or "ollama") != "ollama":
        body["engine"] = task["engine"]  # omitted for plain ollama: older runners reject unknown job fields
    support = task_nodes.budget_support(node)
    extra = task.get("launch_extra") or {}
    if task_nodes.profile_support(node) and task["agent"] in budget.PAID_AGENTS:
        # Only the profile id: the runner maps it to a directory from its own config.
        if task.get("profile"):
            body["profile"] = task["profile"]
        if extra.get("base_branch"):
            body.update(base_branch=extra["base_branch"], source_job=extra.get("source_job"))
    if support:
        if task.get("kind"):
            body["kind"] = task["kind"]  # picks the runner's lean profile and caps (Part H)
        if task.get("effort"):
            body["effort"] = task["effort"]
        if isinstance(extra.get("tools"), list):  # an empty list is "no tools", not "unrestricted"
            body["tools"] = extra["tools"]
        if extra.get("max_turns"):
            body["max_turns"] = extra["max_turns"]
        if extra.get("max_cost_usd"):
            body["max_cost_usd"] = extra["max_cost_usd"]
        if extra.get("paths"):
            body["paths"] = extra["paths"]
        if extra.get("continue_job"):
            body["continue_job"] = extra["continue_job"]  # same worktree and branch as the capped task (Part H 3.3)
        if task.get("review_of"):
            # Review the build's worktree itself (read-only), so any file the reviewer opens is current.
            source = task_state.get_task(task["review_of"])
            if source.get("cwd"):
                body.update(repo=None, cwd=source["cwd"], worktree=False)
    try:
        job = await task_nodes.runner_call(node, "POST", "/jobs", body)
    except task_nodes.RunnerError as e:
        if e.status_code == 409:  # the runner already has it (e.g. we crashed mid-start): adopt it
            job = await task_nodes.runner_call(node, "GET", f"/jobs/{task['id']}")
        elif e.status_code == 502:
            task_state.update(task["id"], error=str(e.detail))  # stays 'starting'; recover() retries it
            return
        elif e.status_code == 429:
            _runner_busy(task)
            return
        else:
            _busy.pop(task["id"], None)
            _refuse_start(task, f"could not start: {e.detail}")
            return
    _busy.pop(task["id"], None)
    applied = {}
    if not support:
        applied["effort"] = None  # this runner can't pass effort to the CLI: record that, never fake it
    elif isinstance(job.get("limits_applied"), dict):
        applied["effort"] = job["limits_applied"].get("effort")
    task_state.transition(task, {"starting"}, "working", started_at=time.time(), runs=max(task["runs"] or 0, 1),
               **task_state.job_fields(job, task), **applied)


async def try_start(task: dict) -> bool:
    """Start one queued task if its stored snapshot currently admits it."""
    if task["state"] != "queued":
        _busy.pop(task["id"], None)
        return False
    held = _busy.get(task["id"])
    if held and capacity_usage.now() < held["retry_at"]:
        return False  # D3a: still waiting on a busy runner; no runner call, and the error text stays as it is
    node = task_nodes.node_of(task)
    why = task_nodes.eligible(node, task["agent"], task["model"], task["mode"], task["gate"], task["policy"],
                   engine=task.get("engine") or "ollama")
    why = why or task_nodes.temporary_reason(node, task["policy"])
    wait = None
    held_until = task.get("not_before")  # Part G req 4: a limit failure waits for its reset
    if not why and held_until and capacity_usage.now() < held_until:
        wait, why = "limit", task.get("error") or f"waiting for the usage limit reset at {budget.clock(held_until)}"
    if not why:
        wait, why = budget.start_wait(task, capacity_usage.now())
    if why:
        fields = {}
        if task.get("error") != why:
            fields["error"] = why
        if task.get("budget_wait") != wait:  # only a task waiting on the budget holds a place in its FIFO
            fields["budget_wait"] = wait
        if fields:
            task_state.update(task["id"], **fields)
        _busy.pop(task["id"], None)  # held for another reason: an older 429 no longer counts
        return False
    if (held_until or task.get("budget_wait") == "slot") and (task.get("runs") or 0) >= 1:
        # A re-queued limit failure or a continuation that waited for a slot continues its own session; a fresh
        # start would lose the session and its pre-approved tools (V4 HIGH).
        _busy.pop(task["id"], None)
        import capacity
        return await capacity.restart_requeued(task)
    # The lease: claimed only on the node this check was for; a re-placement in between wins (12.5).
    # While a busy entry exists the 15 s retries are quiet: only the first attempt emits task.starting.
    if not task_state.transition(task, {"queued"}, "starting", where_node=task["node_id"], quiet=task["id"] in _busy,
                                 error=None, budget_wait=None):
        _busy.pop(task["id"], None)
        return False
    await start(task_state.get_task(task["id"]))
    return True


async def recover() -> None:
    """After a controller restart: finish starting tasks that were mid-start or never started, and release
    handoff claims a crash left behind (those tasks wait for their reset instead)."""
    import handoff  # local import: handoff builds on this module
    await handoff.recover_claims()
    with db() as c:
        rows = list(c.execute(
            "SELECT id, not_before FROM tasks WHERE state IN ('queued','starting') ORDER BY created_at, rowid"))
    timed = [r["id"] for r in rows if r["not_before"] is not None]
    pending = [r["id"] for r in rows if r["not_before"] is None]

    async def one(task_id: str) -> None:
        async with task_state._locks[task_id]:
            task = task_state.get_task(task_id)
            if task["state"] == "queued":
                await try_start(task)
                return
            if task_state.get_task(task_id)["state"] == "starting":
                await start(task_state.get_task(task_id))

    # Timed queues drain by their established creation ordering when a reset makes several tasks eligible. Other
    # recovery work remains concurrent, so one slow runner cannot delay unrelated starts.
    for task_id in timed:
        try:
            await one(task_id)
        except Exception:
            continue
    await asyncio.gather(*(one(i) for i in pending), return_exceptions=True)


async def poll_task(task_id: str) -> None:
    settled = await _poll_task(task_id)
    if settled:
        # Outside the task lock: a handoff takes the work-item lock first (lock order: pipeline, work item, task).
        import handoff
        await handoff.after_settled(task_id)
        task = task_state.get_task(task_id)
        if task.get("failure_reason") == "limit" and task.get("resolution"):
            resolution = task["resolution"]
            if isinstance(resolution, dict) and resolution.get("kind") == "handed_off":
                emit(task_id, "task.rerouted", {"title": task["title"], "to": resolution.get("task_id"),
                                                  "reason": "usage limit; eligible account selected"})
        elif handoff.limit_failure(task) and not handoff.pipeline_owned(task_id):  # the pipeline parks its own
            reason = ("explicit profile is pinned; waiting for its reset" if _profile_is_pinned(task)
                      else "usage limit; no eligible account before the next reset")
            await requeue_limit_wait(task_id, reason)
    elif task_state.get_task(task_id)["state"] == "capped":
        await auto_continue(task_id)  # Part H 3.3: a capped build carries on in a fresh session


def _profile_is_pinned(task: dict) -> bool:
    """Whether the owner explicitly selected this task's paid-account profile."""
    placement = task.get("placement") or {}
    return bool(placement.get("profile"))


def _earliest_limit_reset(task: dict, now: float) -> float | None:
    """The earliest known future reset among usable accounts for this paid agent."""
    if _profile_is_pinned(task) and task.get("account"):
        accounts = [task["account"]]  # a pinned task can only use its own account's reset
    else:
        accounts = task_nodes.accounts_of(task_nodes.placement(task["agent"], None), task["agent"])
        if task.get("account"):
            accounts.insert(0, task["account"])
        accounts = list(dict.fromkeys(accounts))
    rules = budget.current_rules()
    ident = task.get("budget_identity") or budget.identity(task["agent"], task.get("model"))
    key = task.get("budget_key")
    ends = []
    for account in accounts:
        until, _why = budget.blocked_by(rules, budget.limit_snapshot(rules, now, account), task["agent"], key, ident)
        if until and until > now:
            ends.append(until)
    if task.get("resets_at") and task["resets_at"] > now:
        ends.append(task["resets_at"])
    return min(ends) if ends else None


async def requeue_limit_wait(task_id: str, reason: str, now: float | None = None) -> bool:
    """Keep a provider-limited task queued rather than blocked or left failed.

    Backstop: runs only after handoff.after_settled, and only when it parked nothing (no resume_schedule row,
    no resolution).  It never deletes or replaces a scheduled resume.
    """
    now = time.time() if now is None else now
    async with task_state._locks[task_id]:
        task = task_state.get_task(task_id)
        if task["state"] != "failed" or task.get("failure_reason") != "limit" or task.get("resolution"):
            return False
        with db() as c:  # backstop only: a resume the existing machinery scheduled is never touched
            if c.execute("SELECT 1 FROM resume_schedule WHERE task_id=?", (task_id,)).fetchone():
                return False
        reset = _earliest_limit_reset(task, now)
        if reset is None:
            reset = task.get("resets_at")
        if reset is None or reset <= now:
            return False
        if not task_state.transition(task, {"failed"}, "queued", not_before=reset, ended_at=None, budget_wait="limit",
                          error=reason, resolution=None):
            return False
    emit(task_id, "task.limit_wait", {"title": task["title"], "reason": reason, "not_before": reset})
    return True


# Consecutive GET /jobs/{id} polls per working task that the runner answered with an HTTP error
# (docs/SPEC-stall-reroute.md 3: 3 in a row while the runner's /health still answers is an "unreachable" job).
# Transport errors (the runner restarting, the network) never count. UNREACHABLE_SINCE holds when the run of
# failures began: only a /health report newer than that proves the runner itself is up. In memory: a restart
# starts counting again.
UNREACHABLE_POLLS: dict[str, int] = {}
UNREACHABLE_SINCE: dict[str, float] = {}
UNREACHABLE_EMITTED: set[str] = set()


def clear_unreachable(task_id: str) -> None:
    UNREACHABLE_POLLS.pop(task_id, None)
    UNREACHABLE_SINCE.pop(task_id, None)
    UNREACHABLE_EMITTED.discard(task_id)


async def _poll_task(task_id: str) -> bool:
    """Poll one working task; True when it just settled as failed or interrupted (both may be handed on)."""
    async with task_state._locks[task_id]:
        task = task_state.get_task(task_id)
        if task["state"] != "working":
            clear_unreachable(task_id)
            return False
        try:
            job = await task_nodes.runner_call(task_nodes.node_of(task), "GET", f"/jobs/{task_id}", timeout=5)
        except HTTPException as e:
            if getattr(e, "transport", False):
                clear_unreachable(task_id)  # the runner itself is unreachable: Part D's concern, not this job's
                if not task["error"]:
                    task_state.update(task_id, error=str(e.detail))
                    emit(task_id, "task.unreachable", {"title": task["title"], "node": task["node_id"]})
                return False
            UNREACHABLE_SINCE.setdefault(task_id, time.time())
            UNREACHABLE_POLLS[task_id] = UNREACHABLE_POLLS.get(task_id, 0) + 1
            if task_id not in UNREACHABLE_EMITTED:
                task_state.update(task_id, error=str(e.detail))
                emit(task_id, "task.unreachable", {"title": task["title"], "node": task["node_id"]})
                UNREACHABLE_EMITTED.add(task_id)
            return False
        clear_unreachable(task_id)
        new = task_state.outcome(task, job)
        fields = task_state.job_fields(job, task)
        if loopheal.is_loop_cut(job):
            fields.update(loopheal.loop_fields(new, job))
        agent_end = task_state.iso_epoch(job.get("ended_at"))
        if agent_end and task.get("run_started_at"):
            fields.update(task_state.close_run(task, agent_end))  # the gate's run time isn't agent time
        if new == "working":
            task_state.update(task_id, **fields)
        elif task_state.transition(task, {"working"}, new, **fields):
            clear_unreachable(task_id)
            if loopheal.is_loop_cut(job):
                emit(task_id, "task.loop_cut", {"title": task["title"], "reason": loopheal.loop_reason(job),
                                                "settled": new})
            record_usage(task_id)
            if new == "blocked":
                await auto_approve_denials(task_state.get_task(task_id))
            return new in ("failed", "interrupted")
    return False


def _clip(text: str, limit: int) -> str:
    return text.encode("utf-8")[:limit].decode("utf-8", "ignore")


def continuation_prompt(task: dict, task_id: str) -> str:
    """Build T2's continuation brief, preserving the original task and owner messages before handoff text."""
    messages = [m for m in (task.get("message_history") or []) if isinstance(m, str)]
    intro = (f"Continue the work of capped task {task_id} on branch {task['branch']} (same worktree). Read "
             f"`git log` for what is committed, finish the remaining work, and commit.\n\n"
             f"Original task:\n{chain_root(task)['prompt']}\n\n")  # S3: the root's brief, never a wrapped one
    # T2.1: the original prompt and every message stay whole while they fit in the full cap (less the fixed
    # framing and the cut note); the handoff gets what remains and is cut first. Only if original + messages alone
    # overflow are the oldest messages dropped (noted), and if the original alone overflows it is clipped last.
    limit = task_state.CONTINUATION_PROMPT_MAX
    suffix = "Handoff summary:\n"
    cut_note = "Handoff summary was cut because the continuation prompt reached its limit.\n"
    framing = len(("Messages from the orchestrator:\n\n\n" + suffix + cut_note + "\n").encode())
    budget_left = limit - len(intro.encode()) - framing - 64  # 64: room for the drop note
    kept: list[str] = []
    for message in reversed(messages):
        size = len(message.encode()) + 2
        if size > budget_left:
            break
        kept.insert(0, message)
        budget_left -= size
    dropped = len(messages) - len(kept)
    owner_messages = "\n\n".join(kept)
    if dropped:
        owner_messages = f"({dropped} older message(s) dropped to fit the limit)\n\n" + owner_messages
    header = intro + f"Messages from the orchestrator:\n{owner_messages.strip() or '(none)'}\n\n"
    handoff = (task.get("result") or "").strip() or "(none was written)"
    remaining = limit - len(header.encode())
    if remaining <= len((suffix + cut_note + "\n").encode()):
        # The original prompt alone overflows the cap: omit the handoff and take the final bounded slice; the note
        # says so up front so dropped messages are never silent.
        note = (f"({len(messages)} message(s) and the handoff summary were dropped: the original task alone "
                f"reached the continuation limit)\n\n")
        return _clip(note + header, limit)
    if len((suffix + handoff + "\n").encode()) <= remaining:
        return header + suffix + handoff + "\n"
    summary = _clip(handoff, max(0, remaining - len((suffix + cut_note + "\n").encode())))
    return header + suffix + cut_note + summary + "\n"


CONTINUE_BACKOFF_BASE, CONTINUE_BACKOFF_MAX = 30, 600  # seconds between retries of a failed continuation
CONTINUE_SWEEP_AGE = 86400  # the sweep only picks up capped tasks settled within a day (never old history)
_CONTINUE_RETRY: dict[str, dict] = {}  # task id -> tries, next_at, reason; in memory: a restart retries at once


def continuation_depth(task: dict) -> int:
    """How many automatic continuations this lineage already has: the task and its ancestors that were started with
    continue_job (walks parent_id)."""
    depth, seen = 0, set()
    while task and task["id"] not in seen and (task.get("launch_extra") or {}).get("continue_job"):
        seen.add(task["id"])
        depth += 1
        try:
            task = task_state.get_task(task["parent_id"]) if task.get("parent_id") else None
        except HTTPException:
            break
    return depth


def chain_root(task: dict) -> dict:
    """S3: the first task of a continuation chain (walks parent_id while the task was started with continue_job)."""
    seen = set()
    while task["id"] not in seen and (task.get("launch_extra") or {}).get("continue_job") and task.get("parent_id"):
        seen.add(task["id"])
        try:
            task = task_state.get_task(task["parent_id"])
        except HTTPException:  # a missing parent ends the walk at the last task found
            break
    return task


def chain_tip(task_id: str) -> str:
    """S4: the newest continuation that took over this task's worktree (follows continue_job children)."""
    seen = {task_id}
    while True:
        with db() as c:
            rows = c.execute("SELECT id, launch_extra FROM tasks WHERE parent_id=? ORDER BY created_at DESC",
                             (task_id,)).fetchall()
        nxt = next((r["id"] for r in rows if (json.loads(r["launch_extra"] or "null") or {}).get("continue_job")
                    == task_id and r["id"] not in seen), None)
        if nxt is None:
            return task_id
        seen.add(nxt)
        task_id = nxt


async def auto_continue(task_id: str, now: float | None = None) -> str | None:
    """Part H 3.3 (docs/SPEC-token-budget.md req 3): a capped build/fix with a branch and worktree re-queues as a
    continuation (replaces=<capped id>, same branch/worktree/agent/node/profile). Admission may defer it: it then
    waits queued. Once per capped task: a resolved task is never continued again. A failure is retried with a
    backoff (by the sweep); past limits.max_continuations in one lineage it escalates to the owner instead.
    Returns the new task id."""
    import task_admission  # local: create_task -> try_start -> ... -> auto_continue cycles back here
    now = time.time() if now is None else now
    task = task_state.get_task(task_id)
    if (task["state"] != "capped" or task.get("kind") not in ("build", "fix") or not task.get("worktree")
            or not task.get("branch") or task.get("resolution")):
        return None
    retry = _CONTINUE_RETRY.get(task_id)
    if retry and now < retry["next_at"]:
        return None
    limit = int((budget.current_rules().get("limits") or {}).get("max_continuations", 3))
    if task.get("agent") == "opencode":
        limit = 0  # no automatic continuations for opencode (A16)
    depth = continuation_depth(task)
    if depth >= limit:
        reason = f"capped {depth + 1} times in a row (limit {limit} continuations); needs the owner"
        if task.get("error") != reason:
            task_state.update(task_id, error=reason)
            emit(task_id, "task.continuation_limit", {"title": task["title"], "depth": depth, "limit": limit})
            emit(task_id, "task.escalated", {"title": task["title"], "node": task.get("node_id"), "reason": reason})
        return None
    prompt = continuation_prompt(task, task_id)
    placed = task.get("placement") or {}  # the task's own layers: a continuation is never looser than its source
    try:
        created = await task_admission.create_task(task_admission.TaskIn(
            agent=task["agent"], model=task.get("model"), engine=task.get("engine"), mode=task["mode"],
            repo=task.get("repo"), worktree=True, gate=task.get("gate"), node=task["node_id"],
            profile=task["profile"] if (task.get("profile") or "fleet") != "fleet" else None,
            prompt=prompt, title=f"continue: {task['title']}"[:80],
            replaces=task_id, continue_job=task_id, kind=task.get("kind"), role=task.get("role"),
            stage=task.get("stage"), policy=placed.get("policy"), skills=list(placed.get("skills") or []),
            escalation=bool(placed.get("escalation")), effort=task.get("effort")), pipeline=True)
    except HTTPException as exc:
        reason = str(exc.detail)[:300]
        tries = (retry or {}).get("tries", 0) + 1
        if not retry or retry.get("reason") != reason:  # one event per distinct reason, not one per retry
            emit(task_id, "task.continuation_failed", {"title": task["title"], "reason": reason})
        _CONTINUE_RETRY[task_id] = {"tries": tries, "reason": reason, "next_at":
                                    now + min(CONTINUE_BACKOFF_BASE * 2 ** (tries - 1), CONTINUE_BACKOFF_MAX)}
        return None
    _CONTINUE_RETRY.pop(task_id, None)
    return created.get("id")


async def continuation_sweep(now: float | None = None) -> list[str]:
    """Startup and periodic pass: any recent unresolved capped build/fix whose continuation was never made (a
    restart, a refused create) gets one. Idempotent (auto_continue refuses resolved tasks)."""
    now = time.time() if now is None else now
    with db() as c:
        ids = [r[0] for r in c.execute(
            "SELECT id FROM tasks WHERE state='capped' AND resolution IS NULL AND worktree=1 AND kind IN ('build','fix') "
            "AND COALESCE(ended_at, updated_at) > ?", (now - CONTINUE_SWEEP_AGE,))]
    made = []
    for task_id in ids:
        try:
            async with task_state._locks[task_id]:
                new_id = await auto_continue(task_id, now)
        except Exception as exc:  # one bad task must not stop the sweep
            print(f"continuation sweep skipped {task_id}: {exc!r}")
            continue
        if new_id:
            made.append(new_id)
    return made


def cost_source_of(task: dict, usage: dict) -> str:
    """Provenance of a usage row's cost, never null. The runner's own words ("result", "transcript") stand; else
    a local model is "local" (no spend), tokens without a cost are "estimated", and nothing reported is "none"."""
    if usage.get("cost_source"):
        return usage["cost_source"]
    if task.get("agent") not in budget.PAID_AGENTS:
        return "local"
    if usage.get("cost_usd") is not None:
        return "reported"
    if any(usage.get(k) is not None for k in ("input", "output", "cached")):
        return "estimated"
    return "none"


def record_usage(task_id: str, outcome_name: str | None = None) -> None:
    """One agent_usage row per settled run: the tokens the CLI reported (null when it reported none). `outcome_name`
    overrides the derived outcome (a stall nudge's run is "nudged", not an error)."""
    forced = outcome_name
    t = task_state.get_task(task_id)
    if not t.get("started_at"):
        return  # never ran
    usage = t.get("usage") or {}
    reported_cost = usage.get("cost_usd")
    estimate = None
    if t.get("agent") == "codex" and reported_cost is None:
        estimate = budget.estimate_codex_cost(usage.get("model") or t.get("model"), usage.get("input"),
                                              usage.get("cached"), usage.get("output"))
    if t["state"] in ("review", "done"):
        outcome_name = "ok"
    elif t.get("failure_reason") == "limit" and provider_limit(t):
        outcome_name = "limit"  # only the provider's own message counts, never a report that discusses limits
    elif t["state"] == "cancelled":
        outcome_name = "cancelled"
    else:
        outcome_name = "error"
    outcome_name = forced or outcome_name
    run = t.get("runs") or 1
    prompt_bytes = t.get("run_prompt_bytes") or t.get("prompt_bytes")
    row = {"ts": time.time(), "task_id": task_id, "run": run, "agent": t["agent"],
           "model": usage.get("model") or t.get("model"), "kind": t.get("kind"), "input": usage.get("input"),
           "output": usage.get("output"), "cached": usage.get("cached"),
           "cost_usd": reported_cost if reported_cost is not None else estimate,
           "cost_source": "estimate" if estimate is not None else cost_source_of(t, usage),
           "prompt_bytes": prompt_bytes, "effort": t.get("effort"), "outcome": outcome_name,
           "num_turns": t.get("num_turns"), "identity": t.get("budget_identity") or budget.identity(t["agent"], t.get("model")),
           "resets_at": t.get("resets_at") if outcome_name == "limit" else None,
           "account": budget.task_account(t) if t["agent"] in budget.PAID_AGENTS else None,
           "account_label": t.get("account_label") if t["agent"] in budget.PAID_AGENTS else None}
    with db() as c:
        # The agent CLIs report a session total, not this run's share, so a second run of the same task repeats
        # everything the first already cost. Tokens come per run; cost does not. Store the delta, so summing the
        # column (the budget page, usage grouping) gives the real spend instead of a running total counted again
        # at every run. See docs/TOKEN-AUDIT-2026-11-16.md 1.3.
        if row["cost_usd"] is not None:
            spent = (c.execute("SELECT SUM(cost_usd) AS spent FROM agent_usage WHERE task_id=?",
                               (task_id,)).fetchone()["spent"]) or 0
            # A report below what the task has already cost is not a session total (a retry on a fresh session
            # reports only its own): take it as it stands rather than clamping it to zero.
            if row["cost_usd"] >= spent:
                row["cost_usd"] -= spent
        inserted = c.execute(f"INSERT OR IGNORE INTO agent_usage ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                             tuple(row.values())).rowcount
    if inserted and outcome_name == "limit":
        # The provider's own limit message (docs/SPEC-live-monitor.md 4.2 alerts).
        emit(task_id, "budget.limit", {"agent": t["agent"], "model": row["model"], "account": row["account"],
                                       "label": row["account_label"], "resets_at": row["resets_at"],
                                       "title": t.get("title")})
    if inserted and t.get("failure_reason") == "limit" and outcome_name != "limit":
        # Shown as a limit but not the provider's own message: say so once per run, so a new wording can be added.
        text = f"{tail(t.get('result'))}\n{tail(t.get('error'))}".strip()
        emit(task_id, "budget.limit_unrecognised", {"agent": t["agent"], "model": row["model"], "run": run,
                                                    "text": redact_secrets(text)[:200]})


_SECRET_PATTERNS = (
    re.compile(r"\b(?:sk|pk|rk|ghp|gho|ghs|xox[a-z])[-_][A-Za-z0-9_-]{12,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd|authorization)(\s*[=:]\s*)\S+"),
    re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}"),
)


def redact_secrets(text: str) -> str:
    """Text with anything key-like replaced (the runner's error_line patterns), whitespace collapsed."""
    text = " ".join(str(text or "").split())
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda m: (m.group(1) + m.group(2) + "[redacted]") if m.lastindex == 2 else "[redacted]",
                           text)
    return text


AUTO_APPROVE_ROUNDS = 3


async def auto_approve_denials(task: dict) -> None:
    """If the task's policy pre-approves denied tools for its agent, resume with them (a few rounds at most)."""
    if task.get("mode") == "supervised":
        return  # supervised: only the owner's explicit grant after a denial
    auto = (task.get("policy") or {}).get("auto_approve") or {}
    if not (auto.get("denied_tools") and task["agent"] in (auto.get("agents") or [])):
        return
    tools = task_view.denied_tool_names(task)
    if not tools:
        return
    if (task.get("auto_approvals") or 0) >= AUTO_APPROVE_ROUNDS:
        emit(task["id"], "task.auto_approve_exhausted", {"title": task["title"], "rounds": AUTO_APPROVE_ROUNDS})
        return
    rounds = task.get("auto_approvals") or 0
    task_state.update(task["id"], auto_approvals=rounds + 1)
    try:
        await resume(task_state.get_task(task["id"]), "Policy pre-approves the tools you were denied: " + ", ".join(tools)
                     + ". Continue the task.", tools, auto_approved=True)
    except NotAdmitted as exc:
        # A refusal keeps the task blocked for the owner; a deferral is a queue, not a decision (V4.1). The round
        # isn't spent either way.
        task_state.update(task["id"], auto_approvals=rounds, error=str(exc.detail))
        verdict = exc.verdict or {}
        wait = verdict.get("wait")
        if wait in ("limit", "slot") and (wait == "slot" or (verdict.get("until") or 0) > time.time()):
            # A usage limit holds the task queued until the reset; a full slot queues it with no time (V4.1, V4.2).
            # Either way keep the pre-approved tools so the start path resumes it.
            until = verdict.get("until") if wait == "limit" else None
            current = task_state.get_task(task["id"])
            kept = task_view.approvable_tools(current, [*(current.get("approved_tools") or []), *tools])
            if task_state.transition(current, {current["state"]}, "queued", not_before=until, budget_wait=wait,
                          ended_at=None, approved_tools=json.dumps(kept), error=str(exc.detail)):
                emit(task["id"], "task.auto_approve_held", {"title": task["title"], "tools": tools,
                                                            "reason": str(exc.detail), "queued_until": until})
                return
        emit(task["id"], "task.auto_approve_held", {"title": task["title"], "tools": tools,
                                                    "reason": str(exc.detail)})
        return
    emit(task["id"], "task.auto_approved", {"title": task["title"], "tools": tools, "agent": task["agent"]})


async def poll_loop() -> None:
    import loopstats
    recovering: asyncio.Task | None = None
    while True:
        with loopstats.measure("poll", task_state.POLL_SECONDS):
            try:
                # Recovery retries can wait on unreachable runners; run them beside polling, one round at a time.
                if recovering is None or recovering.done():
                    recovering = asyncio.create_task(recover())
                with db() as c:
                    ids = [r[0] for r in c.execute("SELECT id FROM tasks WHERE state='working'")]
                    finished = {r[0] for r in c.execute("SELECT id FROM tasks WHERE state IN ('done','cancelled')")}
                await asyncio.gather(*(poll_task(i) for i in ids), return_exceptions=True)
                import capacity
                await capacity.tick()
                await continuation_sweep()  # Part H 3.3: a capped build whose continuation was missed or refused
                import loopheal
                loopheal.kick()  # background: a restart can take a minute and must not hold up polling
                for task_id in [i for i in list(task_state._locks) if i in finished and not task_state._locks[i].locked()]:
                    task_state._locks.pop(task_id, None)
            except Exception as e:  # keep polling whatever happens
                print(f"task poll failed: {e!r}")
        await asyncio.sleep(task_state.POLL_SECONDS)


def refuse_if_moved(task: dict) -> None:
    moved = task_view.moved_to(task)
    if moved:
        raise HTTPException(409, moved)


def _first_run(task_id: str) -> dict | None:
    """The account and identity the task's first recorded run ran on (agent_usage), or None."""
    with db() as c:
        row = c.execute("SELECT account, identity FROM agent_usage WHERE task_id=? ORDER BY run, id LIMIT 1",
                        (task_id,)).fetchone()
    return dict(row) if row else None


def resume_not_new_admission(task: dict) -> bool:
    """C10a (docs/SPEC-controller-intelligence.md): a scheduled resume of this task continues work already
    admitted, so the model guard's refusal does not apply, when the task resumes the same session on the same
    account and model its first run used and the model's rule still allows its kind. Everything else (limits,
    slots, the daily hard budget, rule 0, the node's policy) is still checked."""
    agent, kind = task.get("agent"), task.get("kind") or "draft"
    if agent not in budget.PAID_AGENTS or not task.get("session_id") or not task.get("account"):
        return False
    first = _first_run(task["id"])
    ident = budget.identity(agent, task.get("model"))
    if not first or first["account"] != budget.task_account(task) or first["identity"] != ident:
        return False
    if task.get("budget_identity") and task["budget_identity"] != ident:
        return False
    rules = budget.current_rules()
    key = budget.match_key(rules, agent, task.get("model"))
    if key is None or kind == "check" or budget.rule0_blocks(agent, task.get("model"), kind) \
            or budget.rule0_blocks(agent, key, kind):
        return False
    return budget.kind_allowed(budget.entry_for(rules, key, agent), kind)


def _guard_refusal(task: dict, verdict: dict) -> bool:
    """Whether admission refused only on the model guard (the paid-model rule an automatic continuation hit on
    2026-12-04: "fable is paid: refused (owner override only)", now budget.FABLE_RULE)."""
    if verdict["outcome"] != "refuse" or task.get("agent") != "claude":
        return False
    rules = budget.current_rules()
    key = budget.match_key(rules, "claude", task.get("model"))
    guard = budget.model_guard("claude", task.get("model"), task.get("kind") or "draft", None, rules) \
        or budget.model_guard("claude", key, task.get("kind") or "draft", None, rules)
    return bool(guard) and verdict["reason"] == guard


CONTEXT_CAPPED = ("context_capped: this session is at its context cap; start a fresh task seeded with its report "
                  "or handoff")
CONTEXT_CAPPED_SHARE = 0.8


def context_capped(task: dict) -> str | None:
    """CONTEXT_CAPPED when the task's session already holds at least 80% of its kind's context cap (the runner
    records `last_context` on every run), else None. Resuming such a session passes the cap on its first turn
    (docs/SPEC-review-caps-2026-12-05.md R2). A task with no recorded context is never refused."""
    last, cap = task.get("last_context"), tokens.context_cap(task.get("kind"))
    if task.get("kind") not in budget.REVIEW_KINDS:
        return None  # builds and fixes resume as before (pipeline fix rounds)
    if isinstance(last, int) and not isinstance(last, bool) and cap and last >= CONTEXT_CAPPED_SHARE * cap:
        return CONTEXT_CAPPED
    return None


def continuation(task: dict, *, effort: str | None = None, now: float | None = None, resume: bool = False) -> dict:
    """The one admission for more work on an existing task (a message, an approval, an automatic tool approval,
    a scheduled resume, a pipeline fix round): the budget (kinds, the account's limit, concurrency, hard budget)
    and the node's policy. {"outcome": "admit"|"defer"|"refuse", "until", "reason", "wait"}.
    resume=True (a scheduled limit resume, C10a): the model guard is skipped when resume_not_new_admission holds."""
    now = time.time() if now is None else now
    full = context_capped(task)
    if full:
        return {"outcome": "refuse", "until": None, "reason": full, "wait": None}
    verdict = budget.admission(task, now, effort=effort)
    if resume and _guard_refusal(task, verdict) and resume_not_new_admission(task):
        # The guard yields only to an override, which admit() also lets past the kind check: that was re-checked
        # above. Limits, slots and the hard budget are never lifted by it.
        verdict = budget.admission({**task, "budget_override": "scheduled resume (C10a)"}, now, effort=effort)
    if verdict["outcome"] != "admit":
        return verdict
    try:
        node = task_nodes.node_of(task)
    except HTTPException as exc:
        return {"outcome": "refuse", "until": None, "reason": str(exc.detail), "wait": None}
    return task_nodes.node_hold(node, task["agent"], task.get("model"), task["mode"], task.get("gate"),
                     task.get("policy") or {}, now, task.get("engine") or "ollama") or verdict


class NotAdmitted(HTTPException):
    """A continuation that admission deferred or refused (409); `verdict` says which, why and until when."""
    def __init__(self, verdict: dict):
        # Only a limit wait carries a provider reset worth quoting. A slot or node deferral retries shortly, so
        # it gets no time: "waiting for a codex slot", never "(try again after ...)" (V4.2).
        when = (f" (try again after {clock(verdict['until'])})"
                if verdict.get("until") and verdict.get("wait") == "limit" else "")
        super().__init__(409, f"{verdict['reason']}{when}")
        self.verdict = verdict


def refuse_if_cost_capped(task: dict) -> None:
    """opencode's max_cost_usd is per task, not per launch (docs/SPEC-opencode-builder.md A16): a resume is refused
    once the cost recorded over all its runs has reached the cap."""
    if task.get("agent") != "opencode":
        return
    extra = task.get("launch_extra") or {}
    cap = extra.get("max_cost_usd") if isinstance(extra, dict) else None
    if not cap:
        return
    with db() as c:
        spent = c.execute("SELECT COALESCE(SUM(cost_usd), 0) AS s FROM agent_usage WHERE task_id=?",
                          (task["id"],)).fetchone()["s"]
    if spent >= cap:
        raise HTTPException(409, f"opencode_cost_cap: this task has already cost ${spent:.4f} of its ${cap} cap; "
                                 "start a new task instead")


async def resume(task: dict, text: str, allowed_tools: list[str], *, reset_auto_approvals: bool = False,
                 effort: str | None = None, auto_approved: bool = False, scheduled: bool = False,
                 record_message: bool = False) -> None:
    """Caller holds the task lock. `scheduled=True` (only handoff._run_one, C10a) is the controller's own
    scheduled resume; every other caller gets normal admission.`effort` (pipelines' fix rounds) is sent only to runners that understand it.
    Every continuation passes admission here, before the runner hears of it, and holds its slot on the account
    until the task is working (raises NotAdmitted otherwise)."""
    refuse_if_moved(task)  # two writers never share one branch: the handoff attempt owns this work now
    refuse_if_cost_capped(task)
    verdict = continuation(task, effort=effort, resume=scheduled)
    if verdict["outcome"] != "admit":
        raise NotAdmitted(verdict)
    # Admission and the reservation happen with no await between them, so no other coroutine can be admitted to
    # the same last slot (the account's or the node's) in between.
    paid = task["agent"] in budget.PAID_AGENTS and task.get("budget_key")
    budget.RESERVED[task["id"]] = (task["budget_key"] if paid else None,
                                   budget.task_account(task) if paid else None, task.get("node_id"))
    try:
        await _send_resume(task, text, allowed_tools, reset_auto_approvals=reset_auto_approvals, effort=effort,
                           auto_approved=auto_approved, record_message=record_message)
    finally:
        budget.RESERVED.pop(task["id"], None)


async def _send_resume(task: dict, text: str, allowed_tools: list[str], *, reset_auto_approvals: bool,
                       effort: str | None, auto_approved: bool = False, record_message: bool = False) -> None:
    tools = task_view.approvable_tools(task, [*(task.get("approved_tools") or []), *allowed_tools])
    if tools != task.get("approved_tools"):
        task_state.update(task["id"], approved_tools=json.dumps(tools))
    node = task_nodes.node_of(task)
    message_body = {"text": text, "allowed_tools": tools, "mode": None}
    if effort and task_nodes.budget_support(node):
        message_body["effort"] = effort
    await task_nodes.runner_call(node, "POST", f"/jobs/{task['id']}/message", message_body)
    history = list(task.get("message_history") or [])
    if record_message:  # only message_task's text is an orchestrator message (not approvals or fix rounds)
        history.append(text)
    fields = {"runs": (task["runs"] or 0) + 1, "ended_at": None, "denials": "[]", "error": None,
              "failure_reason": None, "resets_at": None, "resolution": None,
              "run_prompt_bytes": len(text.encode()), "usage": None, "num_turns": None,
              "message_history": json.dumps(history)}
    if effort and task_nodes.budget_support(node):
        fields["effort"] = effort
    if reset_auto_approvals:
        fields["auto_approvals"] = 0
    if task_state.transition(task, task_state.RESUMABLE, "working", **fields):
        # The earlier run's story lives in the event log: how it ended, shown without any later resolution.
        emit(task["id"], "task.resumed", {
            "title": task["title"], "run": fields["runs"], "from": task["state"], "ended_at": task.get("ended_at"),
            "failure_reason": task.get("failure_reason"), "display": display_status({**task, "resolution": None}),
            "auto_approved": auto_approved})
