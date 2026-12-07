"""Part D: the Live page's data, self-reported activity, chains, the owner's limit reset, runner heartbeats, the
liveness sweep and failover (docs/SPEC-live-monitor.md, including §12 and §13).

Nothing here starts work, changes admission or reads prompts beyond titles. /api/live is view scope and built from
state the controller already holds (node polls, heartbeats, the database): it makes no runner calls.
"""
import asyncio
import collections
import hashlib
import hmac
import json
import re
import secrets
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.responses import Response

import budget
import handoff
import leader
import presence
import redaction
import stall
import tasks
from events import emit
from store import db, task_root

router = APIRouter()

STARTED_AT = time.time()  # the startup grace for heartbeat expiry runs from here (12.2)
SWEEP_SECONDS = 5
DAY = 86400

# ---------- in-memory state (reset_state() for tests) ----------

ACTIVITY_POSTS: dict[str, collections.deque] = collections.defaultdict(collections.deque)  # actor -> post times
HEARTBEAT_ACCEPTED: dict[str, float] = {}  # node -> when its last heartbeat was stored
HEARTBEAT_FAILURES: dict[str, collections.deque] = collections.defaultdict(collections.deque)  # source -> times
LIVENESS: dict[str, bool] = {}  # node -> offline, as the sweep last saw it
WARNINGS: dict[tuple[str, str], bool] = {}  # (node, event type) -> active


def reset_state() -> None:
    for store in (ACTIVITY_POSTS, HEARTBEAT_ACCEPTED, HEARTBEAT_FAILURES, LIVENESS, WARNINGS):
        store.clear()
    stall.reset_state()


def _rate(bucket: collections.deque, limit: int, window: float, now: float) -> bool:
    """True when another event fits in the window (and records it)."""
    while bucket and bucket[0] <= now - window:
        bucket.popleft()
    if len(bucket) >= limit:
        return False
    bucket.append(now)
    return True


# ---------- accounts and labels ----------

def all_slots() -> list[dict]:
    """Every paid slot on every approved node with a runner, usable or not."""
    flags = tasks.signed_out()
    return [s for n in tasks.node_rows() if n["status"] == "approved" and n.get("runner")
            for agent in sorted(budget.PAID_AGENTS) if ((n["runner"].get("agents") or {}).get(agent))
            for s in tasks.node_slots(n, agent, flags)]


def known_labels() -> set[str]:
    return {s["label"] for s in all_slots() if s["label"]}


def known_accounts() -> dict[str, dict]:
    """account key -> {account, agent, label}: from the runners' slots, plus accounts that ran fleet work."""
    out = {s["account"]: {"account": s["account"], "agent": s["agent"], "label": s["label"]} for s in all_slots()}
    with db() as c:
        for r in c.execute("SELECT DISTINCT account, agent, account_label FROM agent_usage WHERE account IS NOT NULL "
                           "AND agent IN ('claude','codex','opencode')"):
            out.setdefault(r["account"], {"account": r["account"], "agent": r["agent"], "label": r["account_label"]})
    return out


def note_presence(request: Request) -> None:
    """auth's presence hook: bridge headers from local or operate+ callers (2.4)."""
    if "x-fleet-session" in request.headers:
        presence.note(request.headers, getattr(request.state, "scope", "view"), known_labels)


async def record_spawn_session(request: Request, call_next):
    """After a bridge POST /api/tasks is accepted, tie the created task to the session that spawned it (V6). A
    refused POST has a non-200 status and a dry run has no task id, so neither records anything. Other paths and
    the authenticated request itself are untouched."""
    response = await call_next(request)
    if request.method != "POST" or request.url.path != "/api/tasks" or response.status_code != 200:
        return response
    session = presence.session_of(request.headers)
    body_iterator = getattr(response, "body_iterator", None)
    if not session or body_iterator is None:
        return response
    body = b"".join([chunk async for chunk in body_iterator])
    headers = {name: value for name, value in response.headers.items()
               if name.lower() != "content-length"}
    rebuilt = Response(content=body, status_code=response.status_code, headers=headers,
                       media_type=response.media_type)
    try:
        created = json.loads(body)
    except (TypeError, ValueError):
        return rebuilt
    if isinstance(created, dict) and isinstance(created.get("id"), str) and not created.get("dry_run"):
        root_id = created.get("root_id")
        work_item = created.get("work_item")
        presence.note_spawn(session, created["id"],
                            root_id=root_id if isinstance(root_id, str) else None,
                            work_item=work_item if isinstance(work_item, str) else None)
    return rebuilt


# ---------- §2.3 self-reported activity ----------

ACTIVITY_KINDS = set(budget.KINDS) | {"orchestrator", "hints", "subagent"}
ACTIVITY_STATUSES = ("running", "done", "failed")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
TASK_ID_RE = re.compile(r"^t-[0-9a-f]{8}$")
TEXT_CAP = 300


class ActivityIn(BaseModel):
    id: str | None = None
    title: str | None = None
    kind: str | None = None
    account_label: str | None = None
    model: str | None = None
    work_item: str | None = None
    status: str | None = None
    tokens: dict | None = None
    note: str | None = None


def _text(value: str | None) -> str | None:
    if value is None:
        return None
    return " ".join(redaction.redact(value, strict=True).split())[:TEXT_CAP] or None


def _tokens(value: dict | None) -> str | None:
    if value is None:
        return None
    out = {}
    for key in ("input", "output", "cached"):
        found = value.get(key)
        if found is None:
            continue
        if not isinstance(found, int) or isinstance(found, bool) or found < 0:
            raise HTTPException(400, f"tokens.{key} must be a whole number of tokens")
        out[key] = found
    return json.dumps(out)


def activity_view(row) -> dict:
    out = dict(row)
    out["tokens"] = json.loads(out["tokens"]) if out.get("tokens") else None
    out["self_reported"] = True
    return out


@router.post("/api/activity")
def report_activity(body: ActivityIn, request: Request) -> dict:
    """Operate scope. A record of paid work that couldn't run as a fleet task: labelled "self-reported" everywhere,
    never used for enforcement, outcomes, pipelines or independence."""
    # The token's unique id (labels aren't unique): rate limits and record ownership key on it (Codex review).
    actor = getattr(request.state, "actor_id", None) or getattr(request.state, "actor", None) or "local"
    session = presence.session_of(request.headers)
    now = time.time()
    if not _rate(ACTIVITY_POSTS[actor], 60, 60, now):  # 60 a minute per actor, in total (Fable's note a)
        raise HTTPException(429, "too many activity reports: at most 60 a minute")
    if body.status is not None and body.status not in ACTIVITY_STATUSES:
        raise HTTPException(400, f"status must be one of {list(ACTIVITY_STATUSES)}")
    if body.kind is not None and body.kind not in ACTIVITY_KINDS:
        raise HTTPException(400, f"kind must be one of {sorted(ACTIVITY_KINDS)}")
    if body.account_label is not None and body.account_label not in known_labels() | set(known_accounts()):
        valid = sorted(known_labels() | set(known_accounts()))
        raise HTTPException(400, f"unknown account label {body.account_label}; valid labels are "
                                 f"{', '.join(valid) or 'none known yet'}")
    if body.model is not None and not MODEL_RE.fullmatch(body.model):
        raise HTTPException(400, "model must be a model name")
    if body.work_item is not None:
        if not TASK_ID_RE.fullmatch(body.work_item):
            raise HTTPException(400, "work_item must be a task id")
        with db() as c:
            if not c.execute("SELECT 1 FROM tasks WHERE id=?", (body.work_item,)).fetchone():
                raise HTTPException(400, f"unknown task {body.work_item}")
    fields = {"title": _text(body.title), "kind": body.kind, "account_label": body.account_label,
              "model": body.model, "work_item": body.work_item, "status": body.status, "tokens": _tokens(body.tokens),
              "note": _text(body.note)}
    fields = {k: v for k, v in fields.items() if v is not None}
    if body.status in ("done", "failed"):
        fields["ended_at"] = now
    if body.id:
        with db() as c:
            row = c.execute("SELECT * FROM activity WHERE id=?", (body.id,)).fetchone()
            if not row or row["actor"] != actor:
                raise HTTPException(404, f"unknown activity {body.id}")
            fields["updated_at"] = now
            c.execute(f"UPDATE activity SET {', '.join(k + '=?' for k in fields)} WHERE id=?",
                      (*fields.values(), body.id))
            row = c.execute("SELECT * FROM activity WHERE id=?", (body.id,)).fetchone()
    else:
        missing = [k for k in ("title", "kind", "account_label", "status") if not fields.get(k)]
        if missing:
            raise HTTPException(400, f"a new activity needs {', '.join(missing)}")
        record = {"id": "a-" + secrets.token_hex(4), "ts": now, "updated_at": now, "actor": actor,
                  "session": session} | fields
        with db() as c:
            c.execute(f"INSERT INTO activity ({', '.join(record)}) VALUES ({', '.join('?' * len(record))})",
                      tuple(record.values()))
            row = c.execute("SELECT * FROM activity WHERE id=?", (record["id"],)).fetchone()
    view = activity_view(row)
    # In the timeline of its work item (if any), clearly self-reported.
    emit(view.get("work_item"), "activity.self_reported", {"title": view["title"], "status": view["status"],
                                                          "kind": view["kind"], "label": view["account_label"],
                                                          "self_reported": True})
    return view


# ---------- §3 chains and stages ----------

class ChainIn(BaseModel):
    stages: list[dict] = Field(default_factory=list)


@router.put("/api/work/{root_id}/chain")
def set_chain(root_id: str, body: ChainIn) -> dict:
    """Operate scope. A descriptive chain on a work item's root: it never starts anything or affects admission."""
    with db() as c:
        if not c.execute("SELECT 1 FROM tasks WHERE id=?", (root_id,)).fetchone():
            raise HTTPException(404, f"unknown task {root_id}")
        if task_root(c, root_id) != root_id:
            raise HTTPException(400, "a chain goes on the work item's root task")
    if len(body.stages) > 20:
        raise HTTPException(400, "at most 20 stages")
    chain = []
    for stage in body.stages:
        name, agent = stage.get("stage"), stage.get("agent")
        if not isinstance(name, str) or not tasks.STAGE_RE.fullmatch(name):
            raise HTTPException(400, "each stage needs a name of 1-24 lowercase letters, digits or dashes")
        if agent not in tasks.AGENTS:
            raise HTTPException(400, f"agent must be one of {sorted(tasks.AGENTS)}")
        entry = {"stage": name, "agent": agent}
        if stage.get("model") is not None:
            if not isinstance(stage["model"], str) or not MODEL_RE.fullmatch(stage["model"]):
                raise HTTPException(400, "model must be a model name")
            entry["model"] = stage["model"]
        if stage.get("profile") is not None:
            if not isinstance(stage["profile"], str) or not tasks.PROFILE_RE.fullmatch(stage["profile"]):
                raise HTTPException(400, "profile must be a runner profile id")
            entry["profile"] = stage["profile"]
        chain.append(entry)
    tasks.update(root_id, chain=json.dumps(chain))
    return {"root_id": root_id, "chain": chain}


def batch_item_chain(root_id: str, build: dict, review: dict) -> dict:
    """Live label for one batch item, through the existing chain writer. Descriptive only (spec batch 9)."""
    return set_chain(root_id, ChainIn(stages=[
        {"stage": "build", "agent": build["agent"], "model": build.get("model")},
        {"stage": "review", "agent": review["agent"], "model": review.get("model")}]))


def attempt_state(t: dict) -> str:
    if t.get("resolution"):
        return "superseded"
    if t["state"] in tasks.ACTIVE:
        return "current"
    if t["state"] in ("review", "done"):
        return "done"
    return "failed"


def chain_view(chain: list[dict], members: list[dict]) -> list[dict]:
    """§3.2: per chain stage, the latest attempt with that stage decides its state; a repeat shows its count."""
    out = []
    for stage in chain:
        tries = [m for m in members if m.get("stage") == stage["stage"]]
        latest = tries[-1] if tries else None
        # `state` stays for the chip's shape; `display` is the label and tone (same as /api/work and /api/tasks).
        out.append(stage | {"state": attempt_state(latest) if latest else "next", "tasks": len([m for m in tries if not m.get("hidden")]),
                            "task_id": latest["id"] if latest else None,
                            "display": latest.get("display") if latest else None})
    return out


def pipeline_strip(p: dict) -> list[dict]:
    """§3.1: a pipeline's stages from its own history (gate and fix rounds included)."""
    names: list[str] = []
    for entry in p.get("history") or []:
        state = entry.get("state")
        if state == "building":
            names += ["fix" if "build" in names else "build"] + (["gate"] if p.get("gate") else [])
        elif state in ("reviewing", "review_waiting"):
            if not names or names[-1] != "review":
                names.append("review")
        elif state in ("ready", "merged", "failed", "escalated", "cancelled"):
            names.append(state)
    terminal = p.get("state") in ("ready", "merged", "failed", "escalated", "cancelled")
    strip = [{"stage": n, "state": "done"} for n in names]
    if strip:
        if not terminal:
            strip[-1]["state"] = "current"
        elif p.get("state") == "cancelled":
            strip[-1]["state"] = "superseded"  # not a failure: a cancelled pipeline reads Cancelled, muted
            strip[-1]["display"] = {"tone": "muted", "label": "Cancelled"}
        elif p.get("state") in ("failed", "escalated"):
            strip[-1]["state"] = "failed"
            strip[-1]["display"] = {"tone": "attention", "label": p["state"].capitalize()}
    return strip


# ---------- §4.2 /api/live ----------

WORKER_FIELDS = ("id, title, agent, model, account_label, profile, kind, effort, stage, node_id, branch, started_at, "
                 "independence, state, created_at, budget_wait, error, account, budget_identity, not_before")


def _json(value):
    try:
        return json.loads(value) if value else None
    except (TypeError, ValueError):
        return None


def workers(now: float, nodes: list[dict]) -> list[dict]:
    with db() as c:
        running = [dict(r) for r in c.execute(
            f"SELECT {WORKER_FIELDS} FROM tasks WHERE state IN ('starting','working') ORDER BY started_at, rowid")]
        roots = {r["id"]: task_root(c, r["id"]) for r in running}
        last_end = {(r["node_id"], r["agent"], r["profile"]): r["ended"] for r in c.execute(
            "SELECT node_id, agent, COALESCE(profile,'fleet') AS profile, MAX(ended_at) AS ended FROM tasks "
            "WHERE ended_at IS NOT NULL GROUP BY node_id, agent, COALESCE(profile,'fleet')")}
    beats = {}  # task id -> the runner's last stored tool_heartbeat (set by the heartbeat endpoint, 12.1)
    for node in nodes:
        for job in ((node.get("runner") or {}).get("jobs") or []):
            if isinstance(job, dict) and isinstance(job.get("tool_heartbeat"), dict):
                beats[job.get("id")] = job["tool_heartbeat"]
    rows = []
    for r in running:
        waiver = _json(r["independence"])
        rows.append({"task_id": r["id"], "title": r["title"], "agent": r["agent"], "model": r["model"],
                     "account_label": r["account_label"], "profile": r["profile"], "kind": r["kind"],
                     "effort": r["effort"], "stage": r["stage"], "work_item": roots[r["id"]], "node": r["node_id"],
                     "branch": r["branch"], "started_at": r["started_at"],
                     "elapsed_s": round(now - r["started_at"]) if r["started_at"] else None,
                     "independence": "waived" if (waiver or {}).get("waived") else None,
                     "waiver_reason": (waiver or {}).get("reason")})
        if r["id"] in beats:
            rows[-1]["tool_heartbeat"] = beats[r["id"]]
    busy = {(r["node"], r["agent"], r["profile"] if r["agent"] in budget.PAID_AGENTS else None) for r in rows}
    # Idle rows: one per (node, agent, profile) with nothing running, sharing Part C's Resources helper.
    limited: dict[tuple, float] = {}
    for res in handoff.resources(nodes=nodes, now=now):
        if res["state"] in ("limited", "at_budget") and res["until"]:
            key = (res["node"], res["agent"], res["profile"])
            limited[key] = max(limited.get(key, 0), res["until"])
    flags = tasks.signed_out()
    codex_seen = False
    for node in nodes:
        if node["status"] != "approved" or not node.get("runner"):
            continue
        agents = node["runner"].get("agents") or {}
        for agent in ("claude", "codex", "ollama"):
            if not agents.get(agent):
                continue
            slots = tasks.node_slots(node, agent, flags) if agent in budget.PAID_AGENTS else [{"profile": None, "label": None}]
            for slot in slots:
                codex_seen = codex_seen or agent == "codex"
                key = (node["id"], agent, slot["profile"])
                if key in busy:
                    continue
                rows.append({"task_id": None, "agent": agent, "node": node["id"], "node_name": node.get("name"),
                             "profile": slot["profile"], "account_label": slot.get("label"),
                             "idle_since": last_end.get((node["id"], agent, slot["profile"] or "fleet")),
                             "limited_until": limited.get(key),
                             "signed_in": not slot.get("signed_out", False),
                             "offline": tasks.runner_offline(node, now)})
    if not codex_seen and not any(r["agent"] == "codex" for r in rows):
        rows.append({"task_id": None, "agent": "codex", "node": None, "profile": None, "account_label": None,
                     "idle_since": None, "limited_until": None, "signed_in": None, "offline": "no node has Codex"})
    return rows


def queue(now: float) -> list[dict]:
    with db() as c:
        rows = [dict(r) for r in c.execute(
            f"SELECT {WORKER_FIELDS} FROM tasks WHERE state IN ('queued','awaiting_approval') "
            "ORDER BY created_at, rowid")]
    rules = budget.current_rules()
    out = []
    for r in rows:
        until = None
        if r["state"] == "awaiting_approval":
            wait, reason = "approval", "needs your approval"
        elif r["budget_wait"] in ("limit", "slot"):
            wait, reason = r["budget_wait"], r["error"]
            if r.get("not_before") and r["not_before"] > now:
                until = r["not_before"]
            if wait == "limit" and r["agent"] in budget.PAID_AGENTS:
                snap = budget.limit_snapshot(rules, now, budget.task_account(r))
                ident = r["budget_identity"] or budget.identity(r["agent"], r["model"])
                limited_until = budget.limited_for(snap, r["agent"], ident, rules)[0]
                until = limited_until or until
        elif r["error"]:
            wait, reason = "node", r["error"]
        else:
            wait, reason = "starting", None
        out.append({"task_id": r["id"], "title": r["title"], "agent": r["agent"], "model": r["model"],
                    "account_label": r["account_label"], "kind": r["kind"], "stage": r["stage"], "node": r["node_id"],
                    "wait": wait, "reason": (reason or "")[:200] or None, "until": until,
                    "queued_s": round(now - r["created_at"])})
    return out


def chains(now: float, ctx: "tasks.DisplayContext | None" = None) -> list[dict]:
    out = []
    ctx = ctx or tasks.DisplayContext(now)
    with db() as c:
        pipelines = [dict(r) for r in c.execute(
            "SELECT id, title, state, round, gate, history FROM pipelines WHERE state NOT IN "
            "('ready','failed','escalated','cancelled','merged') OR updated_at>? ORDER BY updated_at DESC LIMIT 20",
            (now - DAY,))]
        recent = [r[0] for r in c.execute("SELECT id FROM tasks WHERE updated_at>? ORDER BY updated_at DESC LIMIT 300",
                                          (now - DAY,))]  # newest activity first, bounded
        roots = list(dict.fromkeys(task_root(c, i) for i in recent))[:30]
        members_by_root: dict[str, list[dict]] = {}
        for root in roots:
            # Full task views: each stage's label and tone come from the one display (tasks.live_display).
            tree_rows = c.execute(
                "WITH RECURSIVE tree(id) AS (SELECT ? UNION ALL SELECT t.id FROM tasks t JOIN tree ON t.parent_id=tree.id) "
                "SELECT * FROM tasks WHERE id IN (SELECT id FROM tree) ORDER BY created_at, rowid", (root,)).fetchall()
            ctx.load_cost_sources([r["id"] for r in tree_rows])
            tree = [tasks.task_view(r, ctx) for r in tree_rows]
            members_by_root[root] = tree
    for p in pipelines:
        p["history"] = _json(p["history"]) or []
        out.append({"pipeline_id": p["id"], "title": p["title"], "state": p["state"], "stages": pipeline_strip(p)})
    for root, members in members_by_root.items():
        if not members or members[0]["id"] != root or members[0]["hidden"]:
            continue
        chain = members[0]["chain"]  # task_view parsed it
        if chain is None:
            # No declared chain: the attempts themselves, by stage (or link) in order.
            chain = [{"stage": s} for s in dict.fromkeys(m.get("stage") or m.get("link") or "task" for m in members)]
            for m in members:
                m["stage"] = m.get("stage") or m.get("link") or "task"
        out.append({"root_id": root, "title": members[0]["title"], "declared": members[0]["chain"] is not None,
                    "stages": chain_view(chain, members)})
    return out


def accounts(now: float) -> list[dict]:
    rules = budget.current_rules()
    out = []
    with db() as c:
        for acct in sorted(known_accounts().values(), key=lambda a: a["account"]):
            account = acct["account"]
            last = c.execute("SELECT ts, resets_at FROM agent_usage WHERE account=? AND outcome='limit' "
                             "ORDER BY ts DESC LIMIT 1", (account,)).fetchone()
            reset = c.execute("SELECT MAX(at) FROM limit_resets WHERE account=?", (account,)).fetchone()[0]
            since = last["ts"] if last else now - 5 * 3600
            fleet = c.execute("SELECT SUM(input), SUM(output), SUM(cached) FROM agent_usage WHERE account=? AND ts>?",
                              (account, since)).fetchone()
            mine = {"input": 0, "output": 0, "cached": 0}
            if acct["label"]:
                for r in c.execute("SELECT tokens FROM activity WHERE account_label=? AND ts>? AND tokens IS NOT NULL",
                                   (acct["label"], since)):
                    for key, value in (_json(r[0]) or {}).items():
                        if key in mine and isinstance(value, int):
                            mine[key] += value
            today = c.execute("SELECT SUM(COALESCE(input,0)+COALESCE(output,0)), SUM(cost_usd) FROM agent_usage "
                              "WHERE account=? AND ts>=?", (account, budget.local_midnight(now))).fetchone()
            running = c.execute(f"SELECT COUNT(*) FROM tasks WHERE state IN ('starting','working') AND "
                                f"{budget.ACCOUNT_SQL}=?", (account,)).fetchone()[0]
            snap = budget.limit_snapshot(rules, now, account)
            until, scope, _subject = budget.limit_detail(snap, acct["agent"], acct["agent"], rules, None)
            limited_model = None
            if until and scope == "model":
                # A model-scope limit is on that model, not the account: name the model that is limited.
                held = [(u, m) for m, u in snap["models"].items() if m.partition(":")[0] == acct["agent"]]
                limited_model = max(held)[1].partition(":")[2] or None if held else None
            if until and scope == "model":
                status = f"{limited_model or acct['agent']} limited until {budget.clock(until)}"
            elif until:
                status = f"limited until {budget.clock(until)}"
            elif reset and (not last or reset >= last["ts"]):
                status = f"reset by owner at {budget.clock(reset)}"
            elif last and now - last["ts"] < 5 * 3600:
                status = "limit hit less than 5 h ago (reset passed)"
            else:
                status = "no recent limit"
            out.append(acct | {"last_limit": {"at": last["ts"], "resets_at": last["resets_at"]} if last else None,
                               "limited_until": until, "limit_scope": scope, "limited_model": limited_model, "reset_at": reset, "since": since,
                               "tokens_since": {"input": fleet[0], "output": fleet[1], "cached": fleet[2]},
                               "self_reported_tokens": mine, "running": running, "status": status,
                               "tokens_today": today[0] or 0, "cost_today_usd": today[1]})
    return out


SWAP_GB, SWAP_SHARE, DISK_GB, LOAD_FACTOR, METRICS_STALE = 4.0, 0.25, 10.0, 2.0, 60.0
METRIC_KEYS = ("mem_total_gb", "mem_used_gb", "swap_used_gb", "disk_free_gb", "load5", "cores")


FIREWALL_STALE = 600.0  # a posture observation older than this (by this controller's clock) shows as unknown


def firewall_view(runner: dict, seen: float, now: float) -> dict:
    """The runner's posture with its age on this controller's clock; stale or absent observations read "unknown"."""
    fw = tasks.clean_firewall(runner.get("firewall"))
    own = fw["age_s"]
    checked = runner.get("firewall_seen_at")  # set by "check now"; newer than the last poll or heartbeat
    if isinstance(checked, (int, float)) and checked > (seen or 0):
        seen = checked
    age = (now - seen + own) if seen and own is not None else None
    if age is None or age > FIREWALL_STALE:
        fw = dict(fw, status="unknown")
    return dict(fw, age_s=round(age) if age is not None else None)


def failure_domains(node: dict, offline, firewall: dict, ollama_up, engines: dict) -> list[str]:
    """Why a machine is not serving, split so the owner knows where to look: "runner_network" (the runner is
    unreachable: network, host firewall or the runner itself), "firewall" (reachable but the posture failed) and
    "engine" (the runner answers but its local engine does not)."""
    if offline:
        return ["runner_network"]
    out = []
    if firewall["status"] == "fail":
        out.append("firewall")
    engine_up = ollama_up is True or any(isinstance(e, dict) and e.get("reachable") is True for e in engines.values())
    if node.get("engine") and ollama_up is False and not engine_up:
        out.append("engine")
    return out


def machine_row(node: dict, now: float) -> dict:
    runner = node.get("runner") or {}
    metrics = runner.get("metrics") if isinstance(runner.get("metrics"), dict) else {}
    seen = max([t for t in (node.get("heartbeat_at"), node.get("polled_at")) if t] or [0])
    runner_age = node.get("runner_age_s")
    if runner_age is None:
        runner_age = metrics.get("age_s") if isinstance(metrics.get("age_s"), (int, float)) else 0
    age = (now - seen + (runner_age or 0)) if seen else None
    unknown = not metrics or age is None or age > METRICS_STALE
    values = {k: metrics.get(k) if isinstance(metrics.get(k), (int, float)) else None for k in METRIC_KEYS}
    warnings = []
    if not unknown:
        swap, total = values["swap_used_gb"], values["mem_total_gb"]
        if swap is not None and (swap > SWAP_GB or (total and swap > SWAP_SHARE * total)):
            warnings.append("swap")
        if values["disk_free_gb"] is not None and values["disk_free_gb"] < DISK_GB:
            warnings.append("disk")
        if values["load5"] is not None and values["cores"] and values["load5"] > LOAD_FACTOR * values["cores"]:
            warnings.append("load")
    ollama = metrics.get("ollama") if isinstance(metrics.get("ollama"), dict) else {}
    beat = node.get("heartbeat_at")
    heartbeat = None
    if beat:
        heartbeat = "ok" if now - beat <= tasks.HEARTBEAT_TTL else "lost, polling"
    engines = runner.get("engines") if isinstance(runner.get("engines"), dict) else {}
    offline = tasks.runner_offline(node, now)
    firewall = firewall_view(runner, seen, now)
    failures = failure_domains(node, offline, firewall, ollama.get("up"), engines)
    return {"node": node["id"], "name": node.get("name"), "age_s": round(age) if age is not None else None,
            "unknown": unknown, **values, "ollama_up": ollama.get("up"),
            "loaded": [m for m in ollama.get("loaded") or [] if isinstance(m, str)],
            "engines": engines, "firewall": firewall, "failures": failures,
            "failure": failures[0] if failures else None,
            "warm": sorted(tasks.warm_models(node, now)), "warnings": warnings,
            "offline": offline, "heartbeat": heartbeat}


ALERT_TYPES = ("task.awaiting_approval", "task.blocked", "task.failed", "budget.limit", "budget.rules_invalid",
               "budget.limit_unrecognised", "node.swap_high", "node.disk_low", "node.runner_offline",
               "task.escalated", "task.overrun", "task.stall_alert",
               "service.alert", "service.restart_failed",
               "fleet.disk_low", "fleet.db_integrity", "fleet.backup_same_disk", "fleet.backup_failed", "fleet.orchestrator_stale", "leader.breaker")  # S5 db_integrity; T3 (docs/SPEC-tandem-audit-fixes-2026-12-05.md); Part E: a stall left for the owner; a run past 80% of its time; U1.3: the leader halt; U4: no off-disk backup; MED (review t-ff14717a): the second backup failed; V6: the orchestrator that spawned a live item is gone


def _live_roots() -> list:
    """The work-item roots that have live work, and those items' live/resume flags. Starts from the live tasks, not
    the whole task table (V6 review)."""
    with db() as c:
        live_ids = [r["id"] for r in c.execute(
            "SELECT t.id FROM tasks t LEFT JOIN resume_schedule rs ON rs.task_id=t.id "
            "WHERE t.state IN ('queued','working','review') OR rs.state='scheduled'")]
        roots = sorted({task_root(c, task_id) for task_id in live_ids})
        if not roots:
            return []
        marks = ",".join("?" * len(roots))
        return c.execute(
            f"WITH RECURSIVE tree(id, root) AS (SELECT id, id FROM tasks WHERE id IN ({marks}) "
            "UNION ALL SELECT t.id, tree.root FROM tasks t JOIN tree ON t.parent_id = tree.id) "
            "SELECT tree.root AS root, "
            "MAX(CASE WHEN t.state IN ('queued','working','review') THEN 1 ELSE 0 END) AS live, "
            "MAX(CASE WHEN rs.state='scheduled' THEN 1 ELSE 0 END) AS resumed "
            "FROM tree JOIN tasks t ON t.id=tree.id LEFT JOIN resume_schedule rs ON rs.task_id=t.id "
            "GROUP BY tree.root", roots).fetchall()


def _last_orchestrator_events() -> dict[str, dict]:
    """The latest `fleet.orchestrator_stale` event per work item, from the event store so a controller restart
    neither repeats an open `started` nor loses a `cleared` (V6 review)."""
    with db() as c:
        rows = c.execute(
            "SELECT e.ts, e.data FROM events e JOIN (SELECT MAX(id) AS id FROM events "
            "WHERE type='fleet.orchestrator_stale' GROUP BY json_extract(data,'$.work_item')) newest "
            "ON newest.id=e.id").fetchall()
    out: dict[str, dict] = {}
    for row in rows:
        data = _json(row["data"]) or {}
        item = data.get("work_item")
        if isinstance(item, str) and item not in out:
            out[item] = {**data, "ts": row["ts"]}
    return out


def open_orchestrator_stale() -> list[dict]:
    """The open stale-orchestrator alerts, for `/api/fleet` (V6: Live's alert and fleet_status agree)."""
    return [{"type": "fleet.orchestrator_stale", "work_item": item, "session": data.get("session"),
             "last_seen": data.get("last_seen"), "ts": data.get("ts"), "state": "open"}
            for item, data in _last_orchestrator_events().items() if data.get("state") == "started"]


def orchestrator_stale(now: float | None = None, *, emit_events: bool = True) -> dict:
    """V6: every work item with live work (a queued, working or review task, or a scheduled resume) whose spawning
    orchestrator session has not been seen for FLEET_ORCH_STALE_MINUTES (default 30).

    An item's session is the one whose bridge POST /api/tasks created one of its tasks (presence.session_for_item).
    A task the controller creates itself (leader, pipeline, fix round, handoff) has no such record, so its item is
    never tied to an unrelated session; with no recorded spawner there is no judgement. The previous state comes
    from the latest `fleet.orchestrator_stale` event per item, so a restart neither duplicates `started` nor loses
    `cleared`. One event per state change: `started` when it goes stale, `cleared` when the session is seen again or
    the item has no live work. The returned dict is the current view (root -> {session, last_seen, stale})."""
    now = time.time() if now is None else now
    limit = presence.orch_stale_seconds()
    current: dict[str, dict] = {}
    for r in _live_roots():
        if not (r["live"] or r["resumed"]):
            continue
        session = presence.session_for_item(r["root"])
        if not session:
            continue  # no recorded spawner: nothing to judge
        last = presence.seen_at(session)
        current[r["root"]] = {"session": session, "last_seen": last,
                              "stale": last is None or now - last > limit}
    previous = _last_orchestrator_events()
    for root, found in current.items():
        was = previous.get(root, {}).get("state") == "started"
        if not emit_events:
            continue
        if found["stale"] and not was:
            emit(None, "fleet.orchestrator_stale", {"work_item": root, "session": found["session"],
                                                    "state": "started", "last_seen": found["last_seen"],
                                                    "minutes": round(limit / 60)})
        elif not found["stale"] and was:
            emit(None, "fleet.orchestrator_stale", {"work_item": root, "session": found["session"],
                                                    "state": "cleared", "reason": "orchestrator_seen"})
    for root, data in previous.items():
        if root not in current and data.get("state") == "started" and emit_events:
            emit(None, "fleet.orchestrator_stale", {"work_item": root, "state": "cleared",
                                                    "reason": "no_live_work"})
    return current


TASK_ALERT_STATE = {"task.failed": "failed", "task.blocked": "blocked", "task.awaiting_approval": "awaiting_approval",
                    "task.escalated": "failed", "task.overrun": "working",
                    "task.stall_alert": "working"}


def _task_alert_resolution(ctx: "tasks.DisplayContext", task_id: str | None, kind: str) -> str | None:
    """None while the task alert is open; else why it is resolved: `settled` (a resolution, an outcome, a merged work
    item, a hidden task, or the task moved on from the reported state) or `superseded` (a later attempt in the work
    item got through, or the task was retried). The settled test is the one in docs/SPEC-dashboard-truth.md 2.1."""
    t = ctx.items.get(task_id) if task_id else None
    if not t or ctx.hidden(task_id):  # the task or its work item's root is hidden
        return "settled"
    if t["resolution"]:
        return "superseded" if (_json(t["resolution"]) or {}).get("kind") == "resolved_by" else "settled"
    if t["outcome"]:
        return "settled"
    merged = ctx.root_outcome(task_id)
    if merged and merged.get("kind") == "merged":
        return "settled"
    # The shared test (tasks.live_display): a later attempt that follows on from this one, or a retry child.
    if ctx.superseded_by(t) or ctx.retry_child.get(task_id):
        return "superseded"
    return None if t["state"] == TASK_ALERT_STATE[kind] else "settled"


OPEN_CAP, RESOLVED_CAP = 10, 20


def alerts(include_resolved: bool = False, ctx: "tasks.DisplayContext | None" = None) -> list[dict]:
    """Alerts are computed, not stored (docs/SPEC-dashboard-truth.md req 4): each call rebuilds them from `events`,
    checking a task alert against the task's current state, budget.limit against the account's current limit state
    and a node alert against the node's later recovery. Every alert gets `state` open|resolved and `resolved_by`
    (settled, superseded, limit_reset, node_recovered, rules_valid; null while open). Resolved ones only with
    `include_resolved`. One alert per task (the latest) and per (type, node) or account, and per type for
    budget.rules_invalid."""
    marks = ",".join("?" * len(ALERT_TYPES))
    now = time.time()
    rules, rules_error = budget.resolve_rules()  # one read: the rules in force and why the stored ones aren't
    stored_version = None  # the stored version, read once and only when a budget.rules_invalid alert needs it
    ctx = ctx or tasks.DisplayContext(now)
    out, seen, snaps = [], set(), {}
    n_open = n_resolved = 0
    with db() as c:
        rows = c.execute(f"SELECT id, ts, task_id, type, data FROM events WHERE type IN ({marks}) "
                         "ORDER BY id DESC LIMIT 500", ALERT_TYPES).fetchall()
        online = {}  # node -> id of its newest node.runner_online event
        for r in c.execute("SELECT json_extract(data,'$.node') AS node, MAX(id) AS last FROM events "
                           "WHERE type='node.runner_online' GROUP BY node"):
            if isinstance(r["node"], str):
                online[r["node"]] = r["last"]
        restarted = {}  # (node, service) -> id of its newest service.restarted or service.recovered event
        for r in c.execute("SELECT id, data FROM events WHERE type IN ('service.restarted','service.recovered') ORDER BY id"):
            d = _json(r["data"]) or {}
            restarted[(d.get("node"), d.get("service"))] = r["id"]
        backup_ok_id = 0  # id of the newest fleet.backup_same_disk cleared event: a backup that succeeded
        for r in rows:
            data = _json(r["data"]) or {}
            if r["type"] == "fleet.backup_same_disk" and data.get("state") == "cleared":
                backup_ok_id = r["id"]
            by = None
            if r["type"] in TASK_ALERT_STATE:
                if r["task_id"] in seen:
                    continue
                seen.add(r["task_id"])
                by = _task_alert_resolution(ctx, r["task_id"], r["type"])
            elif r["type"] == "budget.limit":
                account = data.get("account")
                if not isinstance(account, str) or ("limit", account) in seen:
                    continue
                seen.add(("limit", account))
                if account not in snaps:
                    snaps[account] = budget.limit_snapshot(rules, now, account)
                agent = data.get("agent") if isinstance(data.get("agent"), str) else ""
                model = data.get("model") if isinstance(data.get("model"), str) and data.get("model") else None
                ident = f"{agent}:{model}" if model else agent
                if not budget.limited_for(snaps[account], agent, ident, rules)[0]:
                    by = "limit_reset"
            elif r["type"].startswith("service."):  # Part G 7: open until the service is restarted healthy later
                node = data.get("node") if isinstance(data.get("node"), str) else None
                key = (r["type"], node, data.get("service"))
                if key in seen:
                    continue
                seen.add(key)
                if restarted.get((node, data.get("service")), 0) > r["id"]:
                    by = "service_restarted"
            elif r["type"] == "budget.rules_invalid":  # open while the stored rules are invalid and this is their version
                if ("rules_invalid",) in seen:
                    continue
                seen.add(("rules_invalid",))
                if stored_version is None:
                    stored_version = budget.rules_row()["version"]
                if rules_error is not None and data.get("version") == stored_version:
                    pass  # the stored rules are invalid now, and this event is for that version
                else:
                    by = "rules_valid"
            elif r["type"] == "leader.breaker":  # U1.3: open while the halt is ahead, resolved once it expires or is lifted
                if ("leader.breaker",) in seen:
                    continue
                seen.add(("leader.breaker",))
                until = data.get("until")
                halt = (leader.record() or {}).get("breaker_until")
                if not isinstance(until, (int, float)) or now > until or not halt or halt <= now:
                    by = "breaker_expired"
            elif r["type"] == "fleet.orchestrator_stale":  # V6: open until the spawner is seen or the item has no live work
                item = data.get("work_item") if isinstance(data.get("work_item"), str) else None
                if not item or ("orchestrator", item) in seen:
                    continue
                seen.add(("orchestrator", item))
                if data.get("state") == "cleared":
                    by = data.get("reason") if data.get("reason") in ("orchestrator_seen", "no_live_work") \
                        else "orchestrator_seen"
            elif r["type"] in ("fleet.disk_low", "fleet.db_integrity", "fleet.backup_same_disk"):  # T3/S5/U4: open until the guard reports it cleared
                if (r["type"],) in seen:
                    continue
                seen.add((r["type"],))
                if data.get("state") == "cleared":
                    by = {"fleet.disk_low": "disk_recovered", "fleet.db_integrity": "integrity_ok",
                          "fleet.backup_same_disk": "backup_off_disk"}[r["type"]]
            elif r["type"] == "fleet.backup_failed":  # MED (t-ff14717a): open until a later backup succeeds
                if (r["type"],) in seen:
                    continue
                seen.add((r["type"],))
                if backup_ok_id > r["id"]:  # the guard clears this with a later fleet.backup_same_disk cleared
                    by = "backup_succeeded"
            elif r["type"].startswith("node."):
                node = data.get("node") if isinstance(data.get("node"), str) else None
                if (r["type"], node) in seen:
                    continue
                seen.add((r["type"], node))
                if data.get("state") == "cleared" or (r["type"] == "node.runner_offline" and online.get(node, 0) > r["id"]):
                    by = "node_recovered"
            if by:
                if not include_resolved or n_resolved >= RESOLVED_CAP:
                    continue
                n_resolved += 1
            else:
                if n_open >= OPEN_CAP:
                    continue
                n_open += 1
            # Titles and node ids only: never result, log or limit-message text.
            out.append({"id": r["id"], "ts": r["ts"], "task_id": r["task_id"], "type": r["type"],
                        "title": data.get("title") if isinstance(data.get("title"), str) else None,
                        "node": data.get("node") if isinstance(data.get("node"), str) else None,
                        "work_item": data.get("work_item") if isinstance(data.get("work_item"), str) else None,
                        "event_state": data.get("state") if isinstance(data.get("state"), str) else None,
                        "state": "resolved" if by else "open", "resolved_by": by})
    return out


def self_reported(now: float) -> list[dict]:
    with db() as c:
        rows = c.execute("SELECT * FROM activity WHERE status='running' OR ended_at>? ORDER BY ts DESC LIMIT 50",
                         (now - DAY,)).fetchall()
    return [{k: v for k, v in activity_view(r).items() if k != "actor"} for r in rows]


def _leader_hold(now: float) -> dict | None:
    """U10: only the active observation hold is exposed, never any other part of the leader row."""
    row = leader.record() or {}
    until = row.get("hold_until")
    return {"until": until, "reason": row.get("hold_reason")} if until and until > now else None


@router.get("/api/live")
def live_view(include_resolved: int = 0) -> dict:
    """View scope: who is doing what, where, on which account, right now (docs/SPEC-live-monitor.md 4.2)."""
    now = time.time()
    nodes = tasks.node_rows()
    ctx = tasks.DisplayContext(now)  # one load of the task tree for the chains and the alerts
    return {"generated_at": now, "orchestrator": presence.sessions(now), "workers": workers(now, nodes),
            "queue": queue(now), "chains": chains(now, ctx), "accounts": accounts(now),
            "self_reported": self_reported(now),
            "leader": {"hold": _leader_hold(now)},
            "machines": [machine_row(n, now) for n in nodes if n["status"] == "approved" and n.get("runner")],
            "alerts": alerts(bool(include_resolved), ctx)}


# ---------- §13 (b) the owner's limit reset ----------

class ResetIn(BaseModel):
    account: str


@router.post("/api/budget/accounts/reset")
def reset_limit(body: ResetIn, request: Request) -> dict:
    """Admin only (auth.ADMIN_PATHS): the owner reset this account's limits by hand. Limits on it up to now stop
    counting for enforcement and display; a newer limit counts again."""
    if body.account not in known_accounts():
        raise HTTPException(404, f"unknown account {body.account}")
    now = time.time()
    actor = getattr(request.state, "actor", None) or "local"
    with db() as c:
        c.execute("INSERT INTO limit_resets (account, at, actor) VALUES (?,?,?)", (body.account, now, actor))
    emit(None, "budget.limit_reset", {"account": body.account, "by": actor})
    return {"account": body.account, "at": now}


# ---------- §12.1 heartbeats ----------

HEARTBEAT_MAX_BYTES = 64 * 1024
HEARTBEAT_SKEW = 60
HEARTBEAT_MIN_GAP = 2.0
HEARTBEAT_FAIL_LIMIT, HEARTBEAT_FAIL_WINDOW = 30, 60.0
REFUSED = {"detail": "heartbeat refused"}


def _refuse(source: str, now: float) -> JSONResponse:
    if not _rate(HEARTBEAT_FAILURES[source], HEARTBEAT_FAIL_LIMIT, HEARTBEAT_FAIL_WINDOW, now):
        return JSONResponse(REFUSED, status_code=429)
    return JSONResponse(REFUSED, status_code=401)


@router.post("/api/nodes/heartbeat")
async def heartbeat(request: Request):
    """A runner's signed push of its cached /health (12.1). The signature (HMAC of the node's runner token) is the
    only auth: no user token, no API scope. Every refusal is the same 401."""
    now = time.time()
    source = request.client.host if request.client else "?"
    # Header shape first (no body, no DB): a source over its failure limit sending junk is cut off right here.
    node_id = request.headers.get("x-fleet-node") or ""
    sig = (request.headers.get("x-fleet-sig") or "").lower()
    try:
        ts = int(request.headers.get("x-fleet-ts") or "")
    except ValueError:
        return _refuse(source, now)
    if not tasks.NODE_ID_RE.fullmatch(node_id) or not re.fullmatch(r"[0-9a-f]{64}", sig):
        return _refuse(source, now)
    try:
        length = int(request.headers.get("content-length") or 0)
    except ValueError:
        length = HEARTBEAT_MAX_BYTES + 1
    if length > HEARTBEAT_MAX_BYTES:  # an early refusal only: the stream below enforces the cap
        return JSONResponse({"detail": "heartbeat too large"}, status_code=413)
    buffer = bytearray()
    async for part in request.stream():  # never buffer more than the cap, whatever Content-Length said (chunked too)
        if len(part) > HEARTBEAT_MAX_BYTES - len(buffer):  # checked before extending: a huge chunk is never held
            return JSONResponse({"detail": "heartbeat too large"}, status_code=413)
        buffer += part
    raw = bytes(buffer)
    with db() as c:
        row = c.execute("SELECT status, heartbeat_ts, runner FROM nodes WHERE id=?", (node_id,)).fetchone()
    # An unknown or unapproved node is refused before any key is looked up (no env-token fallback for strangers).
    if not row or row["status"] != "approved":
        return _refuse(source, now)
    key = tasks.node_runner_token(node_id)
    if not key:
        return _refuse(source, now)
    message = f"{node_id}\n{ts}\n{hashlib.sha256(raw).hexdigest()}".encode()
    expected = hmac.new(key.encode(), message, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return _refuse(source, now)
    if abs(now - ts) > HEARTBEAT_SKEW or (row["heartbeat_ts"] is not None and ts <= row["heartbeat_ts"]):
        return _refuse(source, now)
    with db() as c:  # a validly signed post always advances the replay mark, even when rate-limited
        moved = c.execute("UPDATE nodes SET heartbeat_ts=? WHERE id=? AND (heartbeat_ts IS NULL OR heartbeat_ts<?)",
                          (ts, node_id, ts)).rowcount
    if not moved:
        return _refuse(source, now)
    if now - HEARTBEAT_ACCEPTED.get(node_id, 0) < HEARTBEAT_MIN_GAP:
        return JSONResponse({"detail": "too many heartbeats"}, status_code=429)
    try:
        body = json.loads(raw or b"{}")
    except (ValueError, UnicodeDecodeError):
        return JSONResponse({"detail": "heartbeat body must be JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"detail": "heartbeat body must be an object"}, status_code=400)
    HEARTBEAT_ACCEPTED[node_id] = now
    stored = _json(row["runner"]) or {}
    health = tasks.merge_health(stored, body)  # what a poll could report, nothing more
    # The runner's existing jobs heartbeat is deliberately a narrow contract.  Keep this optional live detail
    # bounded here rather than widening task state or accepting arbitrary job fields from a node.
    raw_jobs = body.get("jobs") if isinstance(body.get("jobs"), list) else []
    heartbeat_by_id = {}
    for item in raw_jobs[:tasks.MAX_HEALTH_JOBS]:
        detail = item.get("tool_heartbeat") if isinstance(item, dict) else None
        if not isinstance(detail, dict) or not isinstance(item.get("id"), str):
            continue
        count = detail.get("count")
        tool = detail.get("last_tool")
        files = detail.get("files_touched")
        if not isinstance(count, int) or isinstance(count, bool) or count < 1:
            continue
        heartbeat_by_id[item["id"]] = {"last_tool": tool[:160] if isinstance(tool, str) else "tool",
                                        "files_touched": [path[:240] for path in files[:20]
                                                          if isinstance(path, str)] if isinstance(files, list) else [],
                                        "count": count}
    for item in health.get("jobs") or []:
        if item.get("id") in heartbeat_by_id:
            item["tool_heartbeat"] = heartbeat_by_id[item["id"]]
    with db() as c:
        # Never resets runner_fails: a push proves runner-to-controller only (12.1).
        c.execute("UPDATE nodes SET runner=?, heartbeat_at=?, runner_age_s=? WHERE id=?",
                  (json.dumps(health), now, tasks.health_age(body), node_id))
    return {"ok": True}


# ---------- §12.2 the sweep: liveness transitions, machine warnings, failover ----------

def _transition(key, active: bool, seed: bool) -> bool:
    """True when this is a change worth an event (never on the first observation of a liveness state)."""
    prev = LIVENESS.get(key) if isinstance(key, str) else WARNINGS.get(key)
    if isinstance(key, str):
        LIVENESS[key] = active
    else:
        WARNINGS[key] = active
    if seed:
        return False
    if prev is None:
        return active if not isinstance(key, str) else False
    return prev != active


async def sweep_once(now: float | None = None) -> None:
    now = time.time() if now is None else now
    grace = tasks.in_startup_grace(now)
    for source in [s for s, bucket in HEARTBEAT_FAILURES.items()
                   if not bucket or bucket[-1] <= now - HEARTBEAT_FAIL_WINDOW]:
        del HEARTBEAT_FAILURES[source]  # an idle source's bucket is dropped, so the map can't grow without bound
    try:
        orchestrator_stale(now)  # V6: an alert when the orchestrator that spawned live work has gone quiet
    except Exception as exc:  # the liveness pass below must still run
        print(f"orchestrator staleness pass failed: {exc!r}")
    nodes = tasks.node_rows()
    for node in nodes:
        if node["status"] != "approved":
            continue
        reason = tasks.runner_offline(node, now, grace)
        if _transition(node["id"], bool(reason), grace):
            kind = "node.runner_offline" if reason else "node.runner_online"
            emit(None, kind, {"node": node["id"], "name": node.get("name"), "reason": reason})
        machine = machine_row(node, now)
        for warning, kind in (("swap", "node.swap_high"), ("disk", "node.disk_low")):
            if machine["unknown"]:
                continue  # stale or missing metrics say nothing: no transition either way
            active = warning in machine["warnings"]
            if _transition((node["id"], kind), active, False):
                emit(None, kind, {"node": node["id"], "name": node.get("name"),
                                  "state": "started" if active else "cleared"})
    if stall.AUTO:
        # Part E: stalled tasks (its own 120 s restart grace and per-task grace apply inside).
        try:
            await stall.sweep(now)
        except Exception as exc:  # the failover below must still run
            print(f"stall pass failed: {exc!r}")
    if grace:
        return
    # Level-triggered failover (12.6): every pass, each placed queued task on a node that is OFFLINE now.
    offline = {n["id"] for n in nodes if n["status"] == "approved" and tasks.runner_offline(n, now, False)}
    if not offline:
        return
    marks = ",".join("?" * len(offline))
    with db() as c:
        queued = [r[0] for r in c.execute(f"SELECT id FROM tasks WHERE state='queued' AND node_id IN ({marks})",
                                          tuple(offline))]
    for task_id in queued:
        try:
            replace(tasks.get_task(task_id), now)
        except Exception as exc:  # one task must not stop the others
            print(f"re-placing {task_id} failed: {exc!r}")


def pinned(task: dict) -> bool:
    placement = task.get("placement")
    if not isinstance(placement, dict):
        return True  # queued before placements were recorded: waits, never moved
    extra = task.get("launch_extra") or {}
    return bool(placement.get("pinned") or task.get("review_of") or task.get("cwd")
                or extra.get("base_branch") or extra.get("source_job"))


def replace(task: dict, now: float) -> bool:
    """Move one placed, queued task off an OFFLINE node: pick_node again with its stored inputs and the same account,
    then one conditional update (12.6). False when it must wait where it is."""
    if task["state"] != "queued" or pinned(task):
        return False
    placement = task["placement"]
    allowed = None
    if task["agent"] in budget.PAID_AGENTS and task.get("account"):
        slots = [s for s in tasks.placement(task["agent"], None) if s["account"] == task["account"]]
        if not task.get("model"):  # no model named: only the fleet profile runs the fleet default
            slots = [s for s in slots if s["profile"] == "fleet"]
        allowed = {s["node"] for s in slots} - {task["node_id"]}
        if not allowed:
            return False
    try:
        node, effective, _ = tasks.pick_node(task["agent"], task.get("model"), task["mode"], None, task.get("gate"),
                                             placement.get("role"), placement.get("policy"),
                                             placement.get("skills") or [], bool(placement.get("escalation")),
                                             allowed=allowed, task_id=task["id"], record=False)  # sweep: no decision row
    except HTTPException:
        return False
    if node["id"] == task["node_id"] or tasks.runner_offline(node, now, False):
        return False
    profile, label, account = task.get("profile"), task.get("account_label"), task.get("account")
    if task["agent"] in budget.PAID_AGENTS:
        slot = next((s for s in tasks.node_slots(node, task["agent"]) if tasks.usable(s)
                     and (account is None or s["account"] == account)
                     and (task.get("model") or s["profile"] == "fleet")), None)
        if slot is None:
            return False
        profile, label, account = slot["profile"], slot["label"], slot["account"]
    with db() as c:
        moved = c.execute(
            "UPDATE tasks SET node_id=?, policy=?, policy_hash=?, instructions=?, profile=?, account_label=?, "
            "account=?, updated_at=? WHERE id=? AND state='queued' AND node_id=?",
            (node["id"], json.dumps(effective["policy"]), effective["hash"], effective["instructions"], profile, label,
             account, now, task["id"], task["node_id"])).rowcount == 1
    if moved:
        emit(task["id"], "task.replaced", {"title": task["title"], "from": task["node_id"], "to": node["id"]})
    return moved


async def sweep_loop() -> None:
    import loopstats
    while True:
        with loopstats.measure("live", SWEEP_SECONDS):
            try:
                await sweep_once()
            except Exception as exc:  # keep sweeping whatever happens
                print(f"live sweep failed: {exc!r}")
        await asyncio.sleep(SWEEP_SECONDS)
