"""Durable, short-session controller leadership (Part G requirement 11)."""
import asyncio
import json
import math
import random
import re
import sqlite3
import time
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

import budget
import handoff
import tasks
from events import emit
from store import db

router = APIRouter()
MAX_PROMPT_BYTES = 4 * 1024
ACTIVE_STATUSES = {"open"}
STATUSES = ACTIVE_STATUSES | {"blocked", "pending_review", "review_queued", "done"}
OWNER_WAIT = re.compile(r"\bowner\b|waiting on|awaiting|needs you", re.IGNORECASE)
_lock = asyncio.Lock()


class PlanItemIn(BaseModel):
    work_item: str
    next_steps: list[str] = Field(default_factory=list)
    status: str = "open"
    revision: int | None = None
    contract: Any = None  # omitted or null keeps the stored contract; an object replaces it (C4)
    lead: bool | None = None  # U3: omitted keeps the stored flag; a new item defaults to false


class PlanIn(BaseModel):
    items: list[PlanItemIn] = Field(default_factory=list)


class PlanItemUpdateIn(BaseModel):
    next_steps: list[str] = Field(default_factory=list)
    status: str
    revision: int
    contract: Any = None
    lead: bool | None = None  # U3: omitted keeps the stored flag


class DecisionIn(BaseModel):
    text: str
    supersedes: int | None = None
    by: str | None = None


class HoldIn(BaseModel):
    until: float | None
    reason: str = ""


CONTRACT_STRING_KEYS = {"sources_of_truth": 20, "excluded": 20, "open_questions": 20}
CONTRACT_KEYS = {"goal", "repos"} | set(CONTRACT_STRING_KEYS)
CONTRACT_TEXT_MAX = 300
DECISION_TEXT_MAX = 500


def _text(value: Any, name: str, limit: int = CONTRACT_TEXT_MAX) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise HTTPException(400, f"contract.{name} must be a string of at most {limit} characters")
    return value


def _strip_separator(path: str) -> str:
    """Drop trailing separators but keep a root ("/" or a drive root such as "C:\\") absolute."""
    stripped = path.rstrip("/\\")
    if not stripped:
        return path[:1]
    if len(stripped) == 2 and stripped[1] == ":" and stripped[0].isalpha():
        return path[:3]
    return stripped


def _repo_entry(entry: Any) -> dict:
    if not isinstance(entry, dict) or set(entry) - {"repo", "target_branch"} or "repo" not in entry:
        raise HTTPException(400, "contract.repos entries need `repo` and may have `target_branch`, nothing else")
    path = _text(entry["repo"], "repos.repo")
    if not (PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute()):
        raise HTTPException(400, f"contract repo {path!r} must be an absolute path")
    out = {"repo": _strip_separator(path)}
    if "target_branch" in entry:
        branch = entry["target_branch"]
        if not isinstance(branch, str) or not 1 <= len(branch) <= 200:
            raise HTTPException(400, "contract.repos.target_branch must be 1 to 200 characters")
        out["target_branch"] = branch
    return out


def validate_contract(raw: Any) -> dict:
    """Normalise a work-item contract (docs/SPEC-controller-intelligence.md C4) or raise a 400."""
    if not isinstance(raw, dict):
        raise HTTPException(400, "contract must be an object")
    unknown = set(raw) - CONTRACT_KEYS
    if unknown:
        raise HTTPException(400, f"contract has unknown key(s): {', '.join(sorted(unknown))}")
    out: dict = {}
    if "goal" in raw:
        out["goal"] = _text(raw["goal"], "goal")
    if "repos" in raw:
        repos = raw["repos"]
        if not isinstance(repos, list) or len(repos) > 10:
            raise HTTPException(400, "contract.repos must be a list of at most 10 entries")
        out["repos"] = [_repo_entry(entry) for entry in repos]
        paths = [entry["repo"] for entry in out["repos"]]
        if len(set(paths)) != len(paths):
            raise HTTPException(400, "contract.repos lists the same repo twice")
    for key, cap in CONTRACT_STRING_KEYS.items():
        if key in raw:
            values = raw[key]
            if not isinstance(values, list) or len(values) > cap:
                raise HTTPException(400, f"contract.{key} must be a list of at most {cap} strings")
            out[key] = [_text(v, key) for v in values]
    return out


def _contract_json(item: PlanItemIn | PlanItemUpdateIn) -> str | None:
    return None if item.contract is None else json.dumps(validate_contract(item.contract))


def _check_item(item: PlanItemIn | PlanItemUpdateIn, work_item: str) -> None:
    if not work_item or len(work_item) > 128:
        raise HTTPException(400, "each plan item needs a work_item")
    if item.status not in STATUSES:
        raise HTTPException(400, f"status must be one of {sorted(STATUSES)}")
    if len(item.next_steps) > 50 or any(not isinstance(step, str) or len(step) > 1000 for step in item.next_steps):
        raise HTTPException(400, "next_steps must contain at most 50 short strings")


def _revision(c) -> int:
    row = c.execute("SELECT revision FROM plan_state WHERE id=1").fetchone()
    return row["revision"] if row else 0


def _bump(c) -> int:
    c.execute("INSERT OR IGNORE INTO plan_state (id,revision) VALUES (1,0)")
    c.execute("UPDATE plan_state SET revision=revision+1 WHERE id=1")
    return _revision(c)


def _items() -> list[dict]:
    with db() as c:
        rows = c.execute("SELECT work_item,next_steps,status,updated_at,revision,contract,lead FROM plan_items "
                         "ORDER BY rowid").fetchall()
    out = []
    for row in rows:
        try:
            steps = json.loads(row["next_steps"])
        except (TypeError, ValueError):
            steps = []
        out.append({"work_item": row["work_item"], "next_steps": steps if isinstance(steps, list) else [],
                    "status": row["status"], "updated_at": row["updated_at"], "revision": row["revision"],
                    "contract": _load_contract(row["contract"]), "lead": bool(row["lead"])})
    return out


def _load_contract(raw: str | None) -> dict | None:
    try:
        value = json.loads(raw) if raw else None
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _decisions_in_force(c, work_item: str) -> tuple[list[dict], int]:
    """(decisions nobody supersedes, oldest first; total ever recorded for the item)."""
    rows = c.execute("SELECT id,at,by,text,supersedes FROM plan_decisions WHERE work_item=? ORDER BY id", (work_item,)).fetchall()
    replaced = {r["supersedes"] for r in rows if r["supersedes"] is not None}
    return [dict(r) for r in rows if r["id"] not in replaced], len(rows)


def item_view(work_item: str) -> dict | None:
    """One plan item with its contract, the decisions in force (oldest first) and `decisions_total`."""
    item = next((i for i in _items() if i["work_item"] == work_item), None)
    if item is None:
        return None
    with db() as c:
        decisions, total = _decisions_in_force(c, work_item)
    return item | {"decisions": decisions, "decisions_total": total}


def contract_view(work_item: str) -> dict | None:
    """The one read path for task admission (C5, C6): the contract keys plus `decisions` (in force, oldest first,
    each {id, text}) and `decisions_total`; None for an unknown work item."""
    view = item_view(work_item)
    if view is None:
        return None
    return {"work_item": work_item} | (view["contract"] or {}) | {
        "decisions": [{"id": d["id"], "text": d["text"]} for d in view["decisions"]],
        "decisions_total": view["decisions_total"]}


def record() -> dict | None:
    with db() as c:
        row = c.execute("SELECT account,model,since,session_task_id,not_before,plan_revision,halted,"
                        "lead_item,lead_item_revision,lead_log,cap_item,breakers,lead_creations,breaker_until,"
                        "hold_until,hold_reason FROM leader WHERE id=1").fetchone()
    return dict(row) if row else None


def plan_view() -> dict:
    with db() as c:
        revision = _revision(c)
    return {"revision": revision, "items": _items()}


def _owner_warnings(written: list[dict]) -> list[str]:
    """S1.2: an item that waits on the owner must be stored blocked; it is led only if it is set to lead."""
    return [f"{item['work_item']} is open but a next step names the owner; store it blocked; the leader may start a "
            "paid lead only if it is also set to lead"
            for item in written
            if item["status"] == "open" and any(OWNER_WAIT.search(step) for step in item["next_steps"])]


@router.get("/api/plan")
def get_plan(_: Request) -> dict:
    return plan_view()


@router.put("/api/plan")
def put_plan(body: PlanIn, _: Request) -> dict:
    """Upsert supplied items. Existing items need their revision; this never deletes unseen work."""
    if len(body.items) > 100:
        raise HTTPException(400, "at most 100 plan items")
    seen = set()
    written: list[dict] = []
    with db() as c:
        for item in body.items:
            work_item = item.work_item.strip()
            if work_item in seen:
                raise HTTPException(400, "each plan item needs a unique work_item")
            _check_item(item, work_item)
            contract = _contract_json(item)
            seen.add(work_item)
            old = c.execute("SELECT revision FROM plan_items WHERE work_item=?", (work_item,)).fetchone()
            if old and item.revision != old["revision"]:
                raise HTTPException(409, "plan item changed; GET /api/plan and retry with its revision")
            revision = (old["revision"] + 1) if old else 1
            lead = None if item.lead is None else int(item.lead)
            c.execute("INSERT INTO plan_items (work_item,next_steps,status,updated_at,revision,contract,lead) "
                      "VALUES (?,?,?,?,?,?,COALESCE(?,0)) "
                      "ON CONFLICT(work_item) DO UPDATE SET next_steps=excluded.next_steps,status=excluded.status,"
                      "updated_at=excluded.updated_at,revision=excluded.revision,"
                      "contract=COALESCE(excluded.contract,plan_items.contract),"
                      "lead=COALESCE(?,plan_items.lead)",
                      (work_item, json.dumps(item.next_steps), item.status, time.time(), revision, contract, lead, lead))
            written.append({"work_item": work_item, "next_steps": item.next_steps, "status": item.status})
        if body.items:
            _bump(c)
    reply = plan_view()
    reply["warnings"] = _owner_warnings(written)
    return reply


@router.put("/api/plan/{work_item}")
def update_plan_item(work_item: str, body: PlanItemUpdateIn, _: Request) -> dict:
    work_item = work_item.strip()
    _check_item(body, work_item)
    contract = _contract_json(body)
    lead = None if body.lead is None else int(body.lead)
    with db() as c:
        changed = c.execute("UPDATE plan_items SET next_steps=?,status=?,updated_at=?,revision=revision+1,"
                            "contract=COALESCE(?,contract),lead=COALESCE(?,lead) WHERE work_item=? AND revision=?",
                            (json.dumps(body.next_steps), body.status, time.time(), contract, lead, work_item,
                             body.revision)).rowcount
        if changed != 1:
            raise HTTPException(409, "plan item changed; GET /api/plan and retry with its revision")
        _bump(c)
    reply = plan_view()
    reply["warnings"] = _owner_warnings([{"work_item": work_item, "next_steps": body.next_steps,
                                          "status": body.status}])
    return reply


@router.get("/api/plan/{work_item}")
def get_plan_item(work_item: str, _: Request) -> dict:
    view = item_view(work_item.strip())
    if view is None:
        raise HTTPException(404, f"unknown work item {work_item}")
    return view


@router.post("/api/plan/{work_item}/decisions")
def add_decision(work_item: str, body: DecisionIn, request: Request) -> dict:
    """Append one decision. Rows are never updated or deleted; a later decision may supersede one of this item."""
    work_item = work_item.strip()
    text = body.text.strip()
    if not 1 <= len(text) <= DECISION_TEXT_MAX:
        raise HTTPException(400, f"decision text must be 1 to {DECISION_TEXT_MAX} characters")
    by = (body.by or getattr(request.state, "actor", None) or "")[:100] or None
    with db() as c:
        if not c.execute("SELECT 1 FROM plan_items WHERE work_item=?", (work_item,)).fetchone():
            raise HTTPException(404, f"unknown work item {work_item}")
        if body.supersedes is not None:
            target = c.execute("SELECT work_item FROM plan_decisions WHERE id=?", (body.supersedes,)).fetchone()
            if not target or target["work_item"] != work_item:
                raise HTTPException(400, f"supersedes {body.supersedes} is not a decision of work item {work_item}")
            if c.execute("SELECT 1 FROM plan_decisions WHERE supersedes=?", (body.supersedes,)).fetchone():
                raise HTTPException(400, f"decision {body.supersedes} is already superseded")
        try:
            c.execute("INSERT INTO plan_decisions (work_item,at,by,text,supersedes) VALUES (?,?,?,?,?)",
                      (work_item, time.time(), by, text, body.supersedes))
        except sqlite3.IntegrityError:  # a concurrent append superseded the same decision first
            raise HTTPException(400, f"decision {body.supersedes} is already superseded") from None
        _bump(c)
    return item_view(work_item)


@router.get("/api/leader")
def get_leader() -> dict:
    return record() or {"account": None, "model": None, "since": None, "session_task_id": None,
                        "not_before": None, "plan_revision": 0, "halted": False}


@router.post("/api/leader/hold")
def set_hold(body: HoldIn, request: Request) -> dict:
    """U10: set (operate) or lift (admin) the owner's observation hold. Expiry is checked by tick, not here."""
    now = time.time()
    scope = getattr(request.state, "scope", "")  # auth.py sets this; a local request with no lower scope is admin
    current = record() or {}
    if body.until is None:
        if scope != "admin":
            raise HTTPException(403, "lifting the leader hold needs admin access")
        _write_record({"hold_until": None, "hold_reason": None, "breaker_until": None})
        return {"hold": None}
    if scope not in ("operate", "admin"):
        raise HTTPException(403, "setting the leader hold needs operate access")
    if not math.isfinite(body.until):
        raise HTTPException(400, "until must be a finite time")
    if body.until <= now:
        raise HTTPException(400, "until must be in the future")
    reason = body.reason.strip()
    if not reason:
        raise HTTPException(400, "reason must not be blank")
    active = current.get("hold_until") or 0
    if active > now and body.until < active and scope != "admin":
        raise HTTPException(403, "operate access cannot shorten an active leader hold")
    _write_record({"hold_until": body.until, "hold_reason": reason})
    return {"hold": {"until": body.until, "reason": reason}}


LEAD_QUIET_SECONDS = 30 * 60  # an item another session touched this recently stays with that session (M1)
LEAD_CAP = 3  # leads per item inside LEAD_CAP_WINDOW that did not end on a limit (M3)
LEAD_CAP_WINDOW = 3600
LEAD_LOG_MAX = 50

# docs/SPEC-session-audit-2026-12-05-fixes.md U1: one account's breaker and the whole leader's halt.
BREAKER_WINDOW = 10 * 60  # creations inside this window count toward one account's breaker
BREAKER_CHURN = 3  # creations on one account since its count was last reset, whatever the item, open its breaker
BREAKER_BASE = 15 * 60  # first wait; each reopening doubles it
BREAKER_MAX = 4 * 3600
BREAKER_LOG_MAX = 200
LEADER_BREAKER_WINDOW = 3600  # the whole leader halts when this many creations happen inside this window
LEADER_BREAKER_CREATIONS = 10


def _jitter() -> float:
    """The additive 0-10% spread on a computed breaker wait; tests pin this to 0 for exact times."""
    return random.uniform(0, 0.1)


def _load_breakers(old: dict | None) -> dict:
    raw = (old or {}).get("breakers")
    try:
        value = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _load_creations(old: dict | None) -> list[dict]:
    """The creation log the whole-leader breaker counts. Separate from lead_log, which M3 prunes when an item closes."""
    raw = (old or {}).get("lead_creations")
    try:
        value = json.loads(raw) if raw else []
    except ValueError:
        return []
    if not isinstance(value, list):
        return []
    return [e for e in value if isinstance(e, dict) and e.get("id") and e.get("at")]


def _recent_creations(old: dict | None, creations: list[dict], now: float, window: float) -> list[dict]:
    """Lead creations inside `window`, from both logs, one per task id. lead_log wins: it carries account and reason."""
    found: dict[str, dict] = {}
    for entry in _load_log((old or {}).get("lead_log")):
        if entry["at"] > now - window:
            found[entry["id"]] = entry
    for entry in creations:
        if entry["at"] > now - window and entry["id"] not in found:
            found[entry["id"]] = entry
    return list(found.values())


def _account_churn(breakers: dict, old: dict | None, creations: list[dict], account: str,
                   now: float) -> list[dict]:
    """Every creation on one account inside the window, since its count was last reset (U1.2: whatever the item)."""
    entry = breakers.get(account) or {}
    since = entry["since"] if isinstance(entry.get("since"), (int, float)) else 0.0
    recent = _recent_creations(old, creations, now, BREAKER_WINDOW)
    return [e for e in recent if e.get("account") == account and e["at"] >= since]


def _last_known_reset(old: dict | None, creations: list[dict], account: str, now: float) -> float | None:
    """The latest still-future `resets_at` among this account's recent creations (U1.2: a known reset wins)."""
    for entry in sorted(_recent_creations(old, creations, now, BREAKER_WINDOW),
                        key=lambda e: e["at"], reverse=True):
        if entry.get("account") != account:
            continue
        try:
            row = tasks.get_task(entry["id"])
        except HTTPException:
            continue
        reset = row.get("resets_at")
        if reset and reset > now:
            return reset
    return None


def _items_worked_by_others(names: list[str], now: float) -> set[str]:
    """M1, one query for every candidate: items with a non-lead task that is active, or was created or ended
    inside the quiet window."""
    if not names:
        return set()
    active = ",".join("?" * len(tasks.ACTIVE))
    named = ",".join("?" * len(names))
    with db() as c:
        rows = c.execute(f"SELECT DISTINCT work_item FROM tasks WHERE work_item IN ({named}) AND COALESCE(kind,'')<>'lead' "
                         f"AND (state IN ({active}) OR MAX(COALESCE(created_at,0),COALESCE(ended_at,0))>?)",
                         (*names, *tasks.ACTIVE, now - LEAD_QUIET_SECONDS)).fetchall()
    return {row["work_item"] for row in rows}


def _items_held_by_recent_write(items: list[dict], now: float) -> set[str]:
    """S1.1: an item written inside the quiet window stays with its writer. A lead's own write does not count:
    while it ran, the item was already being led."""
    recent = {i["work_item"]: i["updated_at"] for i in items
              if i.get("updated_at") and i["updated_at"] > now - LEAD_QUIET_SECONDS}
    if not recent:
        return set()
    names = list(recent)
    marks = ",".join("?" * len(names))
    with db() as c:
        rows = c.execute(f"SELECT work_item,created_at,ended_at FROM tasks WHERE kind='lead' "
                         f"AND work_item IN ({marks})", names).fetchall()
    return {name for name, written_at in recent.items()
            if not any(row["work_item"] == name and (row["created_at"] or 0) <= written_at
                       and (row["ended_at"] is None or row["ended_at"] >= written_at) for row in rows)}


def _next_item(items: list[dict], now: float | None = None) -> dict | None:
    now = time.time() if now is None else now
    candidates = [i for i in items if i["status"] in ACTIVE_STATUSES and i["next_steps"] and i["lead"]]
    busy = (_items_worked_by_others([i["work_item"] for i in candidates], now)
            | _items_held_by_recent_write(candidates, now))
    return next((i for i in candidates if i["work_item"] not in busy), None)


def _load_log(raw: str | None) -> list[dict]:
    try:
        value = json.loads(raw) if raw else []
    except ValueError:
        return []
    if not isinstance(value, list):
        return []
    out = []
    for entry in value:
        if isinstance(entry, dict) and "id" in entry and "item" in entry and "at" in entry:
            # U1.1: rows written before the breaker carried no account or reason; they read as unknown.
            out.append(entry | {"account": entry.get("account") or "unknown",
                                "reason": entry.get("reason") or "unknown"})
    return out


def _write_record(fields: dict) -> None:
    """The one place the leader row is written (U2.2). Tests patch this to simulate a failed write."""
    allowed = {"account", "model", "since", "session_task_id", "not_before", "plan_revision", "halted",
               "lead_item", "lead_item_revision", "lead_log", "cap_item", "breakers", "lead_creations",
               "breaker_until", "hold_until", "hold_reason"}
    data = {key: value for key, value in fields.items() if key in allowed}
    with db() as c:
        c.execute("INSERT OR IGNORE INTO leader (id) VALUES (1)")
        if data:
            c.execute(f"UPDATE leader SET {', '.join(f'{key}=?' for key in data)} WHERE id=1", list(data.values()))


def _prune_log(old: dict | None, items: list[dict]) -> None:
    """Forget leads of an item that is no longer open: a status change or removal resets its count (M3). The
    whole-leader breaker keeps its own creation log, so nothing it counts is lost here."""
    if not old or not old.get("lead_log"):
        return
    log = _load_log(old["lead_log"])
    open_items = {i["work_item"] for i in items if i["status"] in ACTIVE_STATUSES}
    kept = [e for e in log if e["item"] in open_items]
    if len(kept) != len(log):
        with db() as c:
            c.execute("UPDATE leader SET lead_log=? WHERE id=1", (json.dumps(kept),))
        old["lead_log"] = json.dumps(kept)


def _counted_leads(old: dict | None, work_item: str, now: float, replaced: str | None) -> list[dict]:
    """Leads for the item inside the window that did not end on a limit (a limit replacement is not a new try)."""
    log = [e for e in _load_log((old or {}).get("lead_log")) if e["item"] == work_item and e["at"] > now - LEAD_CAP_WINDOW
           and e["id"] != replaced]
    if not log:
        return []
    marks = ",".join("?" * len(log))
    with db() as c:
        limited = {r["id"] for r in c.execute(f"SELECT id FROM tasks WHERE failure_reason='limit' AND id IN ({marks})",
                                               [e["id"] for e in log])}
    return [e for e in log if e["id"] not in limited]


def _adopt_successor(old: dict | None, old_task: dict, work_item: str, now: float,
                     breakers: dict | None = None) -> dict | None:
    """M5: a lead that a handoff already made for the limited one is the leader; a second would double the spend.
    It is logged once against the item, so its own outcome counts toward the cap like a lead the tick made, and once
    in the breaker's creation log, so closing the item cannot drop it from the account and whole-leader windows (U1)."""
    marks = ",".join("?" * len(tasks.ACTIVE))
    with db() as c:
        row = c.execute(f"SELECT id,account,model FROM tasks WHERE kind='lead' AND parent_id=? AND state IN ({marks}) "
                        "ORDER BY created_at LIMIT 1", (old_task["id"], *tasks.ACTIVE)).fetchone()
        if row:
            item = (old or {}).get("lead_item") or work_item
            log = [e for e in _load_log((old or {}).get("lead_log")) if e["at"] > now - LEAD_CAP_WINDOW]
            if all(e["id"] != row["id"] for e in log):
                log = (log + [{"id": row["id"], "item": item, "at": now,
                               "account": row["account"] or "unknown", "reason": "account_limited",
                               "adopted": True}])[-LEAD_LOG_MAX:]
            creations = [e for e in _load_creations(old) if e["at"] > now - LEADER_BREAKER_WINDOW]
            if all(e["id"] != row["id"] for e in creations):
                creations = (creations + [{"id": row["id"], "account": row["account"] or "unknown", "at": now,
                                           "item": item,
                                           "revision": (old or {}).get("lead_item_revision")}])[-BREAKER_LOG_MAX:]
            fields = {"session_task_id": row["id"], "account": row["account"], "model": row["model"],
                      "not_before": None, "halted": 0, "lead_log": json.dumps(log),
                      "lead_creations": json.dumps(creations)}
            if breakers is not None:
                fields["breakers"] = json.dumps(breakers)
            _write_record(fields)
    return dict(row) if row else None


def _waits(row: dict, now: float, kind: str = "lead") -> bool:
    """A near-limit account would only queue the task (budget.start_wait, as normal placement)."""
    probe = {"id": "", "created_at": now, "agent": row["agent"], "model": row["concrete_model"], "kind": kind,
             "budget_key": row.get("model"), "budget_identity": budget.identity(row["agent"], row["concrete_model"]),
             "account": row["account"]}
    return budget.start_wait(probe, now)[0] == "limit"


def _ready_lead_slots(now: float) -> list[dict]:
    """Free lead slots that would start at once (held accounts are never free in resources)."""
    return [row for row in _lead_slots(now, ready_only=True)]


def _lead_slots(now: float, ready_only: bool = False) -> list[dict]:
    rows = handoff.resources(now=now)
    candidates = [row for row in rows if row["state"] == "free" and row.get("concrete_model")
                  and "lead" in row.get("allowed_kinds", []) and budget.lead_allowed(row["agent"], row["concrete_model"])]
    ready = [row for row in candidates if not _waits(row, now)]
    candidates = ready if ready_only else (ready or candidates)  # when every slot would wait, the lead queues on the best one
    return sorted(candidates, key=lambda row: (0 if row["agent"] == "codex" else 1 if "opus" in row["concrete_model"].lower() else 2,
                                                row["account"] or ""))


LEAD_LIMIT_BACKOFF = 15 * 60  # seconds an account that refused the lead on a limit is left out when no reset is known


def _refused_until(old: dict | None, old_task: dict | None, now: float) -> float | None:
    """When the previous lead's account may be tried again, if that lead failed on a limit and the time is still ahead
    (docs/SPEC-lead-loop-limit.md L2). Read from the stored rows only, so it holds across a controller restart."""
    if not old_task or old_task.get("failure_reason") != "limit" or old_task.get("state") in tasks.ACTIVE:
        return None
    until = old_task.get("resets_at")
    if not until:
        until = (old_task.get("ended_at") or old_task.get("updated_at") or now) + LEAD_LIMIT_BACKOFF
    return until if until > now and (old_task.get("account") or (old or {}).get("account")) else None


def _earliest_reset(now: float) -> float | None:
    ends = []
    for row in handoff.resources(now=now):
        if (budget.lead_allowed(row.get("agent"), row.get("concrete_model")) and
                row.get("state") in ("limited", "at_budget") and row.get("until") and row["until"] > now):
            ends.append(row["until"])
    return min(ends) if ends else None


def _brief(work_item: str) -> str:
    """Only the selected work item's bounded state; unrelated task results never enter a lead prompt."""
    with db() as c:
        rows = c.execute("SELECT id,title,state,result,error FROM tasks WHERE id=? OR parent_id=? "
                         "ORDER BY updated_at DESC LIMIT 8", (work_item, work_item)).fetchall()
    return "\n".join(f"{row['id']} {row['state']}: {(row['title'] or '')} "
                     f"{' '.join((row['result'] or row['error'] or '').split())[:240]}".strip() for row in rows)


def _lead_location(work_item: str) -> tuple[str | None, bool]:
    """A lead may edit only inside the repo already attached to its plan work item."""
    try:
        source = tasks.get_task(work_item)
    except HTTPException:
        return None, False
    repo = source.get("repo")
    return (repo, bool(repo)) if isinstance(repo, str) and repo else (None, False)


def prompt(item: dict, plan_revision: int) -> str:
    """One item and one next step fit below 4 KB without truncating JSON or omitting other plan records."""
    body = ("You are the controller lead for one capped session. Execute this one stored step, then update only this "
            "item with PUT /api/plan/{work_item} and its revision. Do not approve, unblock, push, or set budget "
            "overrides. If Codex builds work, add/update that build task's plan item as pending_review.\n\n"
            + json.dumps({"plan_revision": plan_revision, "work_item": item["work_item"], "revision": item["revision"],
                          "status": item["status"], "next_step": item["next_steps"][0]}, separators=(",", ":"))
            + "\n\nState brief:\n" + _brief(item["work_item"]))
    return body.encode()[:MAX_PROMPT_BYTES].decode("utf-8", "ignore")


def _mark_review_queued(item: dict) -> None:
    with db() as c:
        changed = c.execute("UPDATE plan_items SET status='review_queued',updated_at=?,revision=revision+1 "
                            "WHERE work_item=? AND revision=? AND status='pending_review'",
                            (time.time(), item["work_item"], item["revision"])).rowcount
        if changed:
            _bump(c)


def _unresolved_review(work_item: str) -> bool:
    """A pending-review item owns at most one non-terminal linked review task."""
    with db() as c:
        row = c.execute("SELECT 1 FROM tasks WHERE review_of=? AND state NOT IN ('done','cancelled','failed') LIMIT 1",
                        (work_item,)).fetchone()
    return row is not None


async def _queue_pending_reviews(now: float) -> None:
    for item in _items():
        if item["status"] != "pending_review":
            continue
        try:
            source = tasks.get_task(item["work_item"])
            if source["state"] in tasks.ACTIVE:
                continue
            # A prior successful create can race with the plan CAS below.  Reuse it instead of
            # issuing another paid review when the item is still pending on the next tick.
            if _unresolved_review(source["id"]):
                _mark_review_queued(item)
                continue
            fits = [row for row in handoff.resources(now=now) if row["state"] == "free" and row["agent"] == "claude"
                    and row["node"] == source["node_id"] and "review" in row.get("allowed_kinds", [])
                    and budget.lead_allowed("claude", row.get("concrete_model"))]
            slot = next((row for row in fits if not _waits(row, now, "review")), None) or (fits[0] if fits else None)
            if not slot:
                continue
            await tasks.create_task(tasks.TaskIn(agent="claude", model=slot["concrete_model"], profile=slot["profile"],
                                                  kind="review", mode="read-only", worktree=False, review_of=source["id"],
                                                  parent_id=source["id"], link="review", title="Claude review for Codex build",
                                                  prompt="Review the completed Codex work item for correctness and regressions."), scope="operate")
            _mark_review_queued(item)
        except Exception as exc:
            # One unavailable account or budget refusal must not stop leader continuity for other work.
            print(f"leader review queue skipped {item['work_item']}: {exc!r}")
            emit(item["work_item"], "leader.review_skipped", {"work_item": item["work_item"], "reason": str(exc)[:300]})


async def _cancel_old(old_task: dict) -> bool:
    if old_task["state"] not in tasks.ACTIVE:
        return True
    try:
        await tasks.cancel(old_task["id"])
    except HTTPException:
        return False
    return tasks.get_task(old_task["id"])["state"] not in tasks.ACTIVE


async def tick(now: float | None = None) -> dict | None:
    now = time.time() if now is None else now
    async with _lock:
        old = record()
        if old and old.get("hold_until") and old["hold_until"] > now:  # U10: the owner's observation hold
            return {"held": {"until": old["hold_until"], "reason": old.get("hold_reason")}}
        await _queue_pending_reviews(now)
        plan = plan_view()
        _prune_log(old, plan["items"])
        breakers = _load_breakers(old)
        creations = _load_creations(old)
        if old and old.get("breaker_until") and old["breaker_until"] > now:  # U1.3: the whole leader is halted
            return {"halted": "breaker"}
        item = _next_item(plan["items"], now)
        if not item:  # blocked, pending-review and other sessions' items must not keep paid leaders alive
            return None
        old_task = None
        if old and old.get("session_task_id"):
            try:
                old_task = tasks.get_task(old["session_task_id"])
            except HTTPException:
                pass
        if old_task and old_task["state"] not in tasks.ACTIVE:
            # U1.2: one account's breaker. A probe is the single lead allowed after a wait; its outcome decides whether
            # the breaker closes (and the count resets) or reopens with a doubled wait.
            account = old_task.get("account") or (old or {}).get("account")
            entry = breakers.get(account) if account else None
            if entry and entry.get("probe") == old_task["id"]:
                if old_task.get("failure_reason") == "limit":
                    wait = min(max(int(entry.get("wait") or BREAKER_BASE), BREAKER_BASE) * 2, BREAKER_MAX)
                    breakers[account] = {"wait": wait,
                                         "until": old_task.get("resets_at") or now + wait * (1 + _jitter()),
                                         "probe": None, "since": entry.get("since", 0)}
                else:
                    breakers[account] = {"wait": 0, "until": 0, "probe": None, "since": now}
                _write_record({"breakers": json.dumps(breakers)})
        moved = False
        old_limited = bool(old and any(row.get("account") == old.get("account") and row.get("concrete_model") == old.get("model")
                                       and row.get("state") in ("limited", "at_budget") for row in handoff.resources(now=now)))
        if old_task and old_task["state"] == "queued" and not old_limited:
            better = old_task.get("budget_wait") and [row for row in _ready_lead_slots(now)
                                                       if row["account"] != old.get("account")]
            moved = bool(better and await _cancel_old(old_task))  # a ready slot elsewhere: re-place the queued lead
            if not moved:
                return {"waiting": old_task.get("budget_wait") or old_task.get("error") or "lead task queued"}
            old_task = tasks.get_task(old_task["id"])
        scoped = bool(old and old.get("lead_item"))  # rows from before M2 have no item and compare the whole plan
        same_item = bool(scoped and old["lead_item"] == item["work_item"] and old.get("lead_item_revision") == item["revision"])
        unchanged = same_item if scoped else bool(old and old.get("plan_revision") == plan["revision"])
        if old and old.get("halted") and old_task and old_task["state"] in tasks.ACTIVE:
            with db() as c:  # a continuation put the halted lead back to work: the flag is stale (M5)
                c.execute("UPDATE leader SET halted=0 WHERE id=1")
            old["halted"] = 0
        if old and old.get("halted") and unchanged:
            return {"halted": True}
        if old_task and old_task["state"] in tasks.ACTIVE and not old_limited:
            return None
        is_limit = bool(old_limited or moved or (old_task and old_task.get("failure_reason") == "limit"))
        if old_task and not is_limit and old_task["state"] not in tasks.ACTIVE and unchanged:
            with db() as c:
                c.execute("UPDATE leader SET halted=1 WHERE id=1")
            emit(old_task["id"], "leader.escalated", {"reason": "lead settled without plan progress"})
            return {"halted": True}
        if old_task and old_task["state"] in tasks.ACTIVE and old_limited and not await _cancel_old(old_task):
            return {"waiting": "old leader could not be cancelled"}
        adopted = _adopt_successor(old, old_task, item["work_item"], now, breakers) if old_task and is_limit else None
        if adopted:
            return None
        replace = old_task["id"] if old_task and is_limit else None
        counted = _counted_leads(old, item["work_item"], now, replace)
        if len(counted) >= LEAD_CAP:
            if (old or {}).get("cap_item") != item["work_item"]:
                with db() as c:
                    c.execute("UPDATE leader SET cap_item=? WHERE id=1", (item["work_item"],))
                emit(counted[-1]["id"], "leader.escalated", {"reason": f"{LEAD_CAP} leads in an hour on {item['work_item']}"})
            return {"halted": True}
        slots = _lead_slots(now)
        refused_until = _refused_until(old, old_task, now)
        if refused_until:
            refused = (old_task.get("account") or old.get("account"))
            slots = [row for row in slots if row.get("account") != refused]
        blocked = {acct for acct, state in breakers.items()
                   if isinstance(state, dict) and state.get("until") and state["until"] > now}
        slots = [row for row in slots if row.get("account") not in blocked]
        if not slots:
            reset = _earliest_reset(now)
            waits = [refused_until] + [state["until"] for acct, state in breakers.items()
                                       if isinstance(state, dict) and state.get("until", 0) > now]
            for until in waits:
                if until:
                    reset = until if reset is None else min(reset, until)
            with db() as c:
                c.execute("INSERT INTO leader (id,not_before,plan_revision,halted) VALUES (1,?,?,0) "
                          "ON CONFLICT(id) DO UPDATE SET not_before=excluded.not_before", (reset, plan["revision"]))
            return {"waiting_until": reset}
        slot = slots[0]
        repo, worktree = _lead_location(item["work_item"])
        if not replace:  # S1: a plan PUT may have committed since the choice; re-read the item just before the create
            fresh = [i for i in _items() if i["work_item"] == item["work_item"]]
            if not _next_item(fresh, now):
                return None
        task = await tasks.create_task(tasks.TaskIn(agent=slot["agent"], model=slot["concrete_model"], profile=slot["profile"],
                                                     node=slot["node"], kind="lead", effort="medium", mode="auto-edit",
                                                     repo=repo, worktree=worktree, title="Controller lead",
                                                     prompt=prompt(item, plan["revision"]), replaces=replace,
                                                     work_item=item["work_item"]), scope="operate")
        account = task.get("account") or slot.get("account")
        reason = "plan_started" if not old else "account_limited" if is_limit else ("capacity_available"
                 if not old.get("session_task_id") else "plan_progressed")
        entry = dict(breakers.get(account) or {})
        was_limit = bool(old_task and old_task.get("failure_reason") == "limit"
                         and (old_task.get("account") or (old or {}).get("account")) == account)
        if was_limit or (entry.get("until") and entry["until"] <= now):
            # U1.2: this is the probe after a wait. The next tick settles whether the breaker closes or doubles.
            entry.setdefault("wait", BREAKER_BASE)
            entry.update({"probe": task["id"], "until": 0, "since": entry.get("since", 0)})
            breakers[account] = entry
        log_entry = {"id": task["id"], "item": item["work_item"], "at": now, "account": account,
                     "reason": reason, "revision": item["revision"]}
        log = [e for e in _load_log((old or {}).get("lead_log")) if e["at"] > now - LEAD_CAP_WINDOW]
        log = (log + [log_entry])[-LEAD_LOG_MAX:]
        creations = [e for e in creations if e["at"] > now - LEADER_BREAKER_WINDOW]
        creations = (creations + [{"id": task["id"], "account": account, "at": now,
                                   "item": item["work_item"], "revision": item["revision"]}])[-BREAKER_LOG_MAX:]
        if not entry.get("until"):
            churn = _account_churn(breakers, old, creations, account, now)
            if len(churn) >= BREAKER_CHURN:
                wait = entry.get("wait") or BREAKER_BASE
                entry.update({"wait": wait, "probe": entry.get("probe"),
                              "until": _last_known_reset(old, creations, account, now) or now + wait * (1 + _jitter()),
                              "since": entry.get("since", 0)})
                breakers[account] = entry
        recent = _recent_creations(old, creations, now, LEADER_BREAKER_WINDOW)
        counts: dict[str, int] = {}
        for created in recent:
            name = created.get("account") or "unknown"
            counts[name] = counts.get(name, 0) + 1
        halt_until = now + LEADER_BREAKER_WINDOW if len(recent) >= LEADER_BREAKER_CREATIONS else None
        current = {"account": account, "model": task.get("model"), "since": now,
                   "session_task_id": task["id"], "not_before": None, "plan_revision": plan["revision"], "halted": False}
        try:
            _write_record({"account": account, "model": task.get("model"), "since": now,
                           "session_task_id": task["id"], "not_before": None,
                           "plan_revision": plan["revision"], "halted": 0,
                           "lead_item": item["work_item"], "lead_item_revision": item["revision"],
                           "lead_log": json.dumps(log), "cap_item": None, "breakers": json.dumps(breakers),
                           "lead_creations": json.dumps(creations), "breaker_until": halt_until})
        except Exception:  # U2.2: the task exists but the record does not; cancel it and let the next tick retry
            cancelled = False
            try:  # cancel first: emit writes to the database that just failed, so it may fail too
                cancelled = await _cancel_old(task)
            except Exception as exc:
                print(f"leader record_failed: could not cancel {task['id']}: {exc!r}")
            try:
                emit(task["id"], "leader.record_failed", {"task_id": task["id"], "cancelled": cancelled})
            except Exception as exc:  # never leave tick because the failure could not be reported
                print(f"leader record_failed: could not emit for {task['id']}: {exc!r}")
            return {"record_failed": task["id"]}
        if halt_until:
            emit(task["id"], "leader.breaker", {"counts": counts, "until": halt_until})
        emit(task["id"], "leader.assigned", {"from": old if old and old.get("session_task_id") else None,
                                                "to": current, "reason": reason})
        return current


async def loop() -> None:
    import loopstats
    while True:
        with loopstats.measure("leader", 3):
            try:
                await tick()
            except Exception as exc:
                print(f"leader tick failed: {exc!r}")
        await asyncio.sleep(3)
