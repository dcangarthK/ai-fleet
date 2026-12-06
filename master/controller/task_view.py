"""Display-only task views: the dashboard row, the live display and the work-list helpers.

Moved out of tasks.py unchanged; see "Code layout" in docs/SPEC-agent-tasks.md.
"""
import json
import logging
import time

import budget
import lineage
from lineage import (
    FAILURE_STATES,
    RUNNING,
    clock,
    display_status,
    failure_reason,
    parse_reset,
    resolution_targets,
    tail,
)
from lineage import _json as lineage_json
from store import db

log = logging.getLogger(__name__)


def task_view(row, ctx: "DisplayContext | None" = None) -> dict:
    t = dict(row)
    t["denials"] = json.loads(t["denials"] or "[]")
    t["approved_tools"] = json.loads(t.get("approved_tools") or "[]")
    t["gate_result"] = json.loads(t["gate_result"]) if t["gate_result"] else None
    t["policy"] = json.loads(t.get("policy") or "{}")
    t["skills"] = json.loads(t.get("skills") or "[]")
    try:
        t["review"] = json.loads(t["review"]) if t.get("review") else None
    except (TypeError, ValueError):
        log.warning("task %s has malformed review data", t.get("id"))
        t["review"] = None
    # A malformed stored value reads as "set, but unreadable": truthy, so the task still counts as settled.
    for field in ("resolution", "outcome"):
        value = lineage_json(t[field]) if t.get(field) else None
        t[field] = value if value is not None or not t.get(field) else {"kind": "unknown", "raw": t[field]}
    t["hidden"] = bool(t.get("hidden"))
    for field, fallback in (("usage", None), ("prompt_omitted", []), ("launch_extra", {}), ("limits_applied", None),
                            ("independence", None), ("placement", None), ("chain", None), ("stall", None),
                            ("cap", None), ("message_history", [])):
        try:
            t[field] = json.loads(t[field]) if t.get(field) else fallback
        except (TypeError, ValueError):
            t[field] = fallback
    # The typed brief stored at spawn (placement.brief), or null; cost provenance of the latest run, else the
    # usage blob's own, else null.
    brief = (t["placement"] or {}).get("brief") if isinstance(t["placement"], dict) else None
    t["brief"] = brief if isinstance(brief, dict) else None
    if ctx is not None and t["id"] in ctx.cost_loaded:
        latest_source = ctx.cost_sources.get(t["id"])
    else:
        with db() as c:
            latest = c.execute("SELECT cost_source FROM agent_usage WHERE task_id=? ORDER BY run DESC, id DESC LIMIT 1",
                               (t["id"],)).fetchone()
        latest_source = latest["cost_source"] if latest else None
    t["cost_source"] = latest_source or (
        t["usage"].get("cost_source") if isinstance(t["usage"], dict) else None) or None
    derive_reason(t)
    hint = lineage.MERGE_HINTS.get(t["id"])
    if hint:
        t["merge_hint"] = hint
    ctx = ctx or DisplayContext(time.time())
    t["display"] = live_display(t, ctx=ctx)
    # The same lookup the "Superseded by" label uses; the client reads this field, never the label text.
    t["superseded_by"] = ctx.superseded_by(t) if t.get("state") in ("failed", "interrupted", "blocked", "capped") \
        and not t.get("resolution") else None
    return t


class DisplayContext:
    """What live_display needs from the database, loaded once per request and shared by every row: the work-item
    tree (two queries: tasks and limit runs), then limit snapshots per account on demand. The count of queries does
    not depend on how many rows are shown (docs/SPEC-dashboard-truth.md 5, batch performance)."""

    def __init__(self, now: float | None = None):
        self.now = time.time() if now is None else now
        with db() as c:
            rows = c.execute("SELECT id,parent_id,link,state,resolution,outcome,hidden,created_at,rowid AS rid FROM tasks").fetchall()
            self.limit_tasks = {r[0] for r in c.execute("SELECT DISTINCT task_id FROM agent_usage WHERE outcome='limit'")}
        # Latest run's cost_source, only for the tasks a list returns (load_cost_sources); others query singly.
        self.cost_sources: dict[str, str | None] = {}
        self.cost_loaded: set[str] = set()
        self.items = {r["id"]: dict(r) for r in rows}
        self.retry_child: dict[str, str] = {}
        for r in sorted(rows, key=lambda r: (r["created_at"] or 0, r["rid"])):
            if r["link"] == "retry" and r["parent_id"]:
                self.retry_child[r["parent_id"]] = r["id"]  # the newest retry child wins
        parents = {r["id"]: r["parent_id"] for r in rows}
        self.roots = {i: root_in(parents, i) for i in parents}
        self._by_root: dict[str, dict[str, dict]] = {}
        for i, item in self.items.items():
            self._by_root.setdefault(self.roots[i], {})[i] = item
        self._rules: dict | None = None
        self._snapshots: dict[str, dict] = {}

    def load_cost_sources(self, ids: list[str]) -> None:
        """Latest run's cost_source for `ids` (chunked IN query; rows are in run order, the last one wins)."""
        with db() as c:
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                marks = ",".join("?" * len(chunk))
                for r in c.execute(f"SELECT task_id, cost_source FROM agent_usage WHERE task_id IN ({marks}) "
                                   "ORDER BY run, id", chunk):
                    self.cost_sources[r[0]] = r[1]
        self.cost_loaded.update(ids)

    def hidden(self, task_id: str) -> bool:
        """The task, or the root of its work item, is hidden."""
        root = self.items.get(self.roots.get(task_id, task_id))
        return bool((self.items.get(task_id) or {}).get("hidden") or (root and root.get("hidden")))

    def root_outcome(self, task_id: str) -> dict | None:
        root = self.items.get(self.roots.get(task_id, task_id))
        value = lineage_json(root["outcome"]) if root else None
        return value if isinstance(value, dict) else None

    def superseded_by(self, t: dict) -> str | None:
        """Row 5: the first later successful attempt in the same work item that follows on from `t`."""
        group = self._by_root.get(self.roots.get(t["id"], t["id"]), {})
        me = group.get(t["id"])
        if not me:
            return None
        for item in sorted(group.values(), key=lambda r: (r["created_at"] or 0, r["rid"])):
            if item["state"] in ("review", "done") and (item["created_at"] or 0, item["rid"]) > (me["created_at"] or 0, me["rid"]) \
                    and t["id"] in resolution_targets(item, group):
                return item["id"]
        return None

    def limit_until(self, t: dict) -> float | None:
        if self._rules is None:
            self._rules = budget.current_rules()
        account = budget.task_account(t)
        if account not in self._snapshots:
            self._snapshots[account] = budget.limit_snapshot(self._rules, self.now, account)
        ident = t.get("budget_identity") or budget.identity(t["agent"], t.get("model"))
        return budget.limited_for(self._snapshots[account], t["agent"], ident, self._rules)[0]


def live_display(t: dict, now: float | None = None, ctx: DisplayContext | None = None) -> dict:
    """The one place a task's label and tone are derived (docs/SPEC-dashboard-truth.md 2.1). display_status holds the
    rows that need only the task; this adds what only the database knows: a merged work item (row 1), a later
    successful attempt (row 5), a retry child (row 6) and the account's current limit state (rows 9-10).
    Pass one `ctx` for a batch of rows."""
    now = time.time() if now is None else now
    shown = display_status(t, now=now, merge_hint=lineage.MERGE_HINTS.get(t.get("id")))
    state = t.get("state")
    if state == "capped" and not t.get("resolution") and isinstance(t.get("cap"), dict):
        label = cap_label(t["cap"])
        if label:
            shown = {"tone": "attention", "label": label}
    ctx = ctx or DisplayContext(now)
    # Row 1 wins for every state: a finished attempt of a merged work item reads Merged too. A running attempt
    # is still running.
    if state not in RUNNING:
        merged = ctx.root_outcome(t["id"])
        if merged and merged.get("kind") == "merged":
            return outcome_display(merged)
    if state not in ("failed", "interrupted", "blocked", "capped"):
        return shown  # running, review, done, awaiting_approval, cancelled: no failure to rescue
    if t.get("resolution"):
        return shown
    later = ctx.superseded_by(t)
    if later:
        return {"tone": "muted", "label": f"Superseded by {later}"}
    child = ctx.retry_child.get(t["id"])
    if child:
        return {"tone": "resolved", "label": f"Retried as {child}"}
    own_limit = (t.get("failure_reason") == "limit" and t.get("agent") in budget.PAID_AGENTS and t["id"] in ctx.limit_tasks)
    if not own_limit or (t.get("resets_at") is not None and t["resets_at"] <= now):
        return shown  # no provider limit on record for this run, or its reset has passed: as before
    until = ctx.limit_until(t)
    if until:
        return {"tone": "paused", "label": f"Paused: limit, resets {clock(until)}"}
    return {"tone": "attention", "label": "Limit cleared: resume or hand off"}


def cap_label(cap: dict) -> str | None:
    """A compact runner-cap explanation for the task row."""
    reason = cap.get("reason")
    if not isinstance(reason, str) or not reason:
        return None
    used = cap.get(reason)
    if used is None and reason == "max_turns":
        used = cap.get("turns")
    limit = cap.get(f"{reason}_limit", cap.get("limit"))
    if isinstance(used, (int, float)) and not isinstance(used, bool) and isinstance(limit, (int, float)) and not isinstance(limit, bool):
        return f"Capped: {reason} {_cap_number(used)} / {_cap_number(limit)}"
    return f"Capped: {reason}"


def _cap_number(value: int | float) -> str:
    if abs(value) >= 1000:
        return f"{value / 1000:g}k"
    return f"{value:g}"


def map_reason(task: dict, reason: str | None) -> str | None:
    """A map run that changed the worktree fails as `wrote_files` (docs/SPEC-opencode-map.md M5). lineage.py has no
    such reason, so it is recognised here from the runner's error text."""
    if task.get("kind") == "map" and str(task.get("error") or "").startswith("opencode_wrote_files"):
        return "wrote_files"
    return reason


def derive_reason(t: dict) -> dict:
    """Read-path only: a failed task stored before lineage has no failure_reason; work it out from its text.
    The database is not rewritten."""
    if t.get("state") in FAILURE_STATES and not t.get("failure_reason"):
        t["failure_reason"] = map_reason(t, failure_reason(t))
        if t["failure_reason"] == "limit" and t.get("resets_at") is None:
            ended = t.get("ended_at") or t.get("updated_at")
            if ended:
                t["resets_at"] = parse_reset(f"{tail(t.get('result'))}\n{tail(t.get('error'))}", ended)
    return t


def approvable_tools(task: dict, tools) -> list[str]:
    """Return a stable tool list without anything the task's policy permanently denies."""
    denied = set((((task.get("policy") or {}).get("tools") or {}).get("claude_deny") or []))
    return sorted({tool for tool in tools if isinstance(tool, str) and tool and tool not in denied})


def denied_tool_names(task: dict) -> list[str]:
    return approvable_tools(task, (denial.get("tool_name") or denial.get("tool")
                                   for denial in task["denials"]))


def root_in(parents: dict, task_id: str) -> str:
    seen = {task_id}
    while parents.get(task_id) in parents and parents[task_id] not in seen:
        task_id = parents[task_id]
        seen.add(task_id)
    return task_id


def moved_to(task: dict) -> str | None:
    """Why the task's work can't continue here: it was handed off (or is being handed off) to another attempt."""
    resolution = task.get("resolution") or {}
    if isinstance(resolution, str):
        try:
            resolution = json.loads(resolution)
        except ValueError:
            resolution = {}
    if resolution.get("kind") == "handed_off":
        return f"work moved to {resolution.get('task_id') or 'another task'}"
    if resolution.get("kind") == "handing_off":
        return "work moved to a handoff in progress"
    return None


WORK_COLUMNS = ("id,parent_id,link,title,agent,model,state,failure_reason,resets_at,resolution,outcome,hidden,"
                "created_at,updated_at,started_at,ended_at,runs,gate,gate_result,exit_code,error,kind,account_label,"
                "launch_extra,node_id,account,budget_identity,review_of,"
                # The end of the output is where a usage-limit message sits (same slice derive_reason uses).
                "CASE WHEN failure_reason IS NULL AND state IN ('failed','blocked','interrupted','cancelled') "
                "THEN substr(result,-4000) END AS result")


def outcome_display(value: dict) -> dict:
    kind = value.get("kind")
    if kind == "merged":
        commit = f" · {value['commit'][:7]}" if value.get("commit") else ""
        return {"tone": "ok", "label": f"Merged{commit}"}
    if kind == "done":
        return {"tone": "ok", "label": "Done"}
    return {"tone": "muted", "label": "Abandoned"}


def _superseded_by(row: dict, ctx: "DisplayContext | None") -> str | None:
    """The same rule as the task row in `task_view`: only an unresolved failed/interrupted/blocked/capped task."""
    if ctx is None or row.get("state") not in ("failed", "interrupted", "blocked", "capped") or row.get("resolution"):
        return None
    return ctx.superseded_by(row)


def attempt_entries(row: dict, resumed: list[dict], ctx: "DisplayContext | None" = None) -> list[dict]:
    """One entry per run of a task: earlier runs come from task.resumed events, the last from the row.

    `current` is True only on the last entry (the row's own state). Only a current run can need the owner; the console
    must not count resumed history (docs/SPEC-dashboard-fixes-2.md E7)."""
    try:
        extra = json.loads(row.get("launch_extra") or "{}") or {}
    except (TypeError, ValueError):
        extra = {}
    handed_off = ((row.get("resolution") or {}) if isinstance(row.get("resolution"), dict) else {}).get("kind") == "handed_off"

    def entry(**kw) -> dict:
        # Earlier runs were resumed, so they never need the owner: resolution and superseded_by stay null for them.
        return {"resolution": None, "superseded_by": None, "id": row["id"], "title": row["title"], "agent": row["agent"], "model": row["model"],
                "link": row["link"], "created_at": row["created_at"], "kind": row.get("kind"),
                "account_label": row.get("account_label"),
                # a limit handoff: this attempt continues another's checkpoint / this attempt's work moved on
                "handoff": bool(extra.get("source_job")), "handed_off": handed_off} | kw

    at = row["created_at"]
    out, started = [], row["started_at"] or at
    for number, event in enumerate(resumed, start=1):
        data = event["data"]
        # An earlier run is judged by what happened after it, not by how it stopped: it was resumed.
        merged = ctx.root_outcome(row["id"]) if ctx else None
        if merged and merged.get("kind") == "merged":
            shown = outcome_display(merged)
        elif data.get("auto_approved"):
            shown = {"tone": "muted", "label": "Auto-approved and resumed"}
        elif data.get("from") in ("blocked", "awaiting_approval"):
            shown = {"tone": "muted", "label": "Approved and resumed"}
        else:
            shown = {"tone": "muted", "label": "Resumed"}
        out.append(entry(state=data.get("from"), display=shown,
                         failure_reason=data.get("failure_reason"), started_at=started, ended_at=data.get("ended_at"),
                         run=number, at=at, current=False))
        at = started = event["ts"]
    out.append(entry(state=row["state"], display=live_display(row, ctx=ctx), failure_reason=row["failure_reason"],
                     started_at=started if resumed else row["started_at"], ended_at=row["ended_at"],
                     run=len(resumed) + 1, at=at, current=True,
                     resolution=row.get("resolution") or None, superseded_by=_superseded_by(row, ctx)))
    return out
