"""Node view and runner transport: health cleaning, eligibility, placement and the calls to a node runner.

Moved out of tasks.py unchanged; see "Code layout" in docs/SPEC-agent-tasks.md.
"""
import datetime
import hashlib
import hmac
import json
import os
import re
import time
from pathlib import Path

import httpx
from fastapi import HTTPException

import budget
import decisions
import policy as fleet_policy
import usage as capacity_usage
import skills as fleet_skills
from store import db

import task_view
import task_state


def rank(mode: str) -> int:
    return task_state.MODES.index(mode)


def local_minute() -> int:
    """Master-local minute of day; kept injectable for scheduler tests."""
    current = datetime.datetime.now().astimezone()
    return current.hour * 60 + current.minute


def effective_policy(node: str, role: str | None, agent: str, task_policy: dict | None = None,
                     skill_ids: list[str] | None = None) -> dict:
    """Load the newest applicable layers and compute the immutable task snapshot."""
    wanted = [("fleet", "*", "fleet"), ("node", node, f"node:{node}")]
    if role:
        wanted.append(("role", role, f"role:{role}"))
    wanted.append(("agent", agent, f"agent:{agent}"))
    layers = []
    with db() as c:
        for scope, scope_id, label in wanted:
            instruction = c.execute(
                "SELECT text FROM instructions WHERE scope=? AND scope_id=? ORDER BY version DESC LIMIT 1",
                (scope, scope_id)).fetchone()
            policy = c.execute(
                "SELECT body FROM policies WHERE scope=? AND scope_id=? ORDER BY version DESC LIMIT 1",
                (scope, scope_id)).fetchone()
            if instruction or policy:
                layers.append({"layer": label, "instructions": instruction["text"] if instruction else None,
                               "policy": json.loads(policy["body"]) if policy else {}})
    if task_policy is not None:
        fleet_policy.validate(task_policy)
        layers.append({"layer": "task", "instructions": None, "policy": task_policy})
    effective = fleet_policy.merge(layers)
    return fleet_skills.add_to_effective(effective, fleet_skills.snapshot(node, role, agent, skill_ids))


# ---------- runner client ----------

def runner_url(node: dict) -> str:
    return task_state.LOCAL_RUNNER if node["id"] == task_state.MASTER_ID else f"http://{node['ip']}:{task_state.RUNNER_PORT}"


class RunnerError(HTTPException):
    """`transport` is True when the runner never answered (connection refused, timeout): not an HTTP error answer."""
    def __init__(self, status_code: int, detail: str, transport: bool = False):
        super().__init__(status_code, detail)
        self.transport = transport


def node_runner_token(node: dict | str) -> str:
    node_id = node if isinstance(node, str) else node["id"]
    with db() as c:
        row = c.execute("SELECT runner_token FROM nodes WHERE id=?", (node_id,)).fetchone()
    if row and row["runner_token"]:
        return row["runner_token"]
    if task_state.RUNNER_TOKEN:
        return task_state.RUNNER_TOKEN
    if node_id == task_state.MASTER_ID:
        token_path = Path(task_state.FLEET_DIR).expanduser() / "runner.token" if task_state.FLEET_DIR else Path.home() / ".ai-fleet/runner.token"
        try:
            return token_path.read_text(encoding="utf-8").strip()
        except OSError:
            pass
    return ""


def relay_token(node_token: str) -> str:
    """The LiteLLM credential for a node's runner relay (docs/SPEC-relay-routing.md 1): HMAC-SHA256 of the node's own
    runner token. It opens only POST /v1/chat/completions on that runner. Never derived from the global fallback."""
    return hmac.new(node_token.encode("utf-8"), b"relay-chat-v1", hashlib.sha256).hexdigest()


async def runner_call(node: dict, method: str, path: str, body: dict | None = None, timeout: float = 20) -> dict:
    token = node_runner_token(node)
    headers = {"X-Runner-Token": token} if token else {}
    try:
        async with httpx.AsyncClient(trust_env=False, timeout=timeout) as client:
            r = await client.request(method, runner_url(node) + path, json=body, headers=headers)
    except httpx.HTTPError as e:
        raise RunnerError(502, f"runner unreachable: {e.__class__.__name__}", transport=True)
    if r.is_error:
        detail = r.json().get("detail", r.text) if r.content else r.reason_phrase
        raise RunnerError(502 if r.status_code >= 500 else r.status_code, f"runner: {detail}")
    return r.json()


async def runner_health(client: httpx.AsyncClient, base: str, node: dict | str = task_state.MASTER_ID) -> dict | None:
    token = node_runner_token(node)
    headers = {"X-Runner-Token": token} if token else {}
    node_id = node if isinstance(node, str) else node["id"]
    if NODE_ID_RE.fullmatch(node_id or ""):
        # The runner learns its node id from us (docs/SPEC-live-monitor.md 12.1), for its signed heartbeats.
        headers["X-Fleet-Node-Id"] = node_id
    try:
        r = await client.get(f"{base}/health", timeout=3, headers=headers)
        r.raise_for_status()
        body = r.json()
        return clean_health(body) if isinstance(body, dict) and body.get("ok") else None
    except (httpx.HTTPError, ValueError):
        return None


NODE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
# The /health fields the controller keeps, whether polled or pushed in a heartbeat (live monitor 12.1): a
# heartbeat can claim nothing a poll couldn't, and unknown fields are dropped.
HEALTH_FIELDS = {"ok", "version", "digest", "power", "max_mode", "agents", "engines", "running", "gate_profiles",
                 "allow_raw_gates", "allowed_roots", "max_jobs", "models", "policy", "network", "budget",
                 "codex_profile", "claude_profile", "profiles", "checkpoint", "default_models", "metrics", "heartbeat",
                 "age_s", "codex_rate_limits", "capacity", "services", "firewall", "inventory",
                 "relay_chat", "kinds"}
POSTURE_STATUS = ("pass", "warn", "fail", "unknown")
POSTURE_BACKENDS = ("macos-pf", "macos-application-firewall", "windows-defender", "unknown")


def clean_firewall(value) -> dict:
    """The runner's posture object (docs/SPEC-networking.md 5.2), parsed field by field: an unknown status or backend
    becomes "unknown", wrong types become null, details are at most 12 short strings."""
    raw = value if isinstance(value, dict) else {}

    def flag(name):
        return raw[name] if isinstance(raw.get(name), bool) else None
    details = [d[:160] for d in raw.get("details") or [] if isinstance(d, str)][:12] if isinstance(raw.get("details"), list) else []
    return {"checked_at": _number_or_none(raw.get("checked_at"), 1e12),
            "age_s": _number_or_none(raw.get("age_s"), 365 * 86400),
            "status": raw["status"] if raw.get("status") in POSTURE_STATUS else "unknown",
            "backend": raw["backend"] if raw.get("backend") in POSTURE_BACKENDS else "unknown",
            "runner_tailnet_only": flag("runner_tailnet_only"), "engine_loopback_only": flag("engine_loopback_only"),
            "ipv6_wildcard": flag("ipv6_wildcard"), "details": details}


def clean_inventory(value) -> dict:
    hardware = value.get("hardware") if isinstance(value, dict) and isinstance(value.get("hardware"), dict) else {}
    return {"hardware": {k: _number_or_none(hardware.get(k), 1e6) for k in ("ram_gb", "cores")}}


MAX_HEALTH_JOBS = 32
JOB_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
ACTIVITY_SOURCES = ("output", "files", "cpu", "session")


def _number_or_none(value, cap: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value < 0:
        return None
    return float(min(value, cap))


def clean_jobs(value) -> list[dict] | None:
    """The runner's per-job activity (docs/SPEC-stall-reroute.md 12.8), parsed explicitly: at most 32 entries, only
    the contract's fields, wrong types become null. None when the value isn't a list (the field is dropped)."""
    if not isinstance(value, list):
        return None
    out = []
    for entry in value:
        if len(out) >= MAX_HEALTH_JOBS:
            break
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not JOB_ID_RE.fullmatch(entry["id"]):
            continue
        state = entry.get("state")
        out.append({"id": entry["id"],
                    "state": state if isinstance(state, str) and len(state) <= 16 else None,
                    "alive": entry["alive"] if isinstance(entry.get("alive"), bool) else None,
                    "gate_alive": entry["gate_alive"] if isinstance(entry.get("gate_alive"), bool) else None,
                    # computed on the runner's clock, so clock skew doesn't matter; capped at a week
                    "idle_s": _number_or_none(entry.get("idle_s"), 7 * 86400),
                    "activity_src": entry["activity_src"] if entry.get("activity_src") in ACTIVITY_SOURCES else None,
                    "cpu_s": _number_or_none(entry.get("cpu_s"), 1e9)})
    return out


def clean_health(body: dict) -> dict:
    out = {k: v for k, v in body.items() if k in HEALTH_FIELDS}
    if "codex_rate_limits" in out:
        out["codex_rate_limits"] = budget.clean_codex_rate_limits(out["codex_rate_limits"])
    if "kinds" in out:  # task kinds this runner supports beyond the build caps (audit); names only
        raw = out["kinds"] if isinstance(out["kinds"], list) else []
        out["kinds"] = [k for k in raw if isinstance(k, str) and 0 < len(k) <= 40][:20]
    if "firewall" in out:
        out["firewall"] = clean_firewall(out["firewall"])
    if "inventory" in out:
        out["inventory"] = clean_inventory(out["inventory"])
    if "services" in out:  # Part G 7: {name: {"up": bool}} for claude-mem / controller worker, nothing else kept
        raw = out["services"] if isinstance(out["services"], dict) else {}
        out["services"] = {k: {"up": bool(v.get("up"))} for k, v in raw.items()
                           if isinstance(k, str) and len(k) <= 40 and isinstance(v, dict) and "up" in v}
    if "capacity" in out:  # Part G 1: observed_at is on this controller's clock (the runner's age_s, not its time)
        out["capacity"] = capacity_usage.clean_capacity(out["capacity"], time.time())
    jobs = clean_jobs(body.get("jobs")) if "jobs" in body else None
    if jobs is not None:
        out["jobs"] = jobs
    return out


def merge_health(stored: dict, body: dict) -> dict:
    """A heartbeat's report over the stored one. A report without "jobs" (an older runner) removes the stored list,
    so stale job data never looks fresh (its verdict is "unknown"). The same holds for "kinds"."""
    out = {**stored, **clean_health(body)}
    if "jobs" not in clean_health(body):
        out.pop("jobs", None)
    if "kinds" not in clean_health(body):
        out.pop("kinds", None)  # a downgraded runner stops reporting audit support
    out["relay_chat"] = body.get("relay_chat") is True  # a downgraded runner loses the flag on its next heartbeat
    return out


def health_age(body: dict | None) -> float | None:
    """The runner's own age of its cached metrics (the body's age_s, or the metrics block's)."""
    if not isinstance(body, dict):
        return None
    for value in (body.get("age_s"), (body.get("metrics") or {}).get("age_s") if isinstance(body.get("metrics"), dict) else None):
        if isinstance(value, (int, float)) and value >= 0:
            return float(value)
    return None


# ---------- scheduling ----------

def node_rows() -> list[dict]:
    with db() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM nodes")]
        running = dict(c.execute(
            "SELECT node_id, COUNT(*) FROM tasks WHERE state IN ('starting','working') GROUP BY node_id").fetchall())
    # A snapshot: sync endpoints call this from a worker thread while the loop adds and removes reservations.
    for _key, _account, node_id in list(budget.RESERVED.values()):  # admitted continuations hold the node's slot too
        running[node_id] = running.get(node_id, 0) + 1
    for n in rows:
        n.pop("runner_token", None)
        n["runner"] = json.loads(n["runner"]) if n.get("runner") else None
        n["models"] = json.loads(n["models"] or "[]")
        n["inventory"] = json.loads(n["inventory"]) if n.get("inventory") else None
        n["running_tasks"] = running.get(n["id"], 0)
    return rows


def ceiling(node: dict) -> str:
    """Effective mode ceiling: the stricter of the dashboard setting and the node's own runner config."""
    runner_max = (node["runner"] or {}).get("max_mode", "read-only")
    mine = node.get("ceiling") or task_state.DEFAULT_MODE
    return min(mine, runner_max if runner_max in task_state.MODES else "read-only", key=rank)


def eligible(node: dict, agent: str, model: str | None, mode: str, gate: str | None = None,
             policy: dict | None = None, escalation: bool = False, engine: str = "ollama") -> str | None:
    """None if the node can take the task, else the reason it can't.

    ``escalation`` marks a grounded-ask escalation task. It only ever adds a requirement: the agent must still be
    in the merged (fleet, node, role, agent, task) ``escalation.agents`` allow-list. Default is none.
    """
    if node["status"] != "approved":
        return "not approved"
    offline = runner_offline(node)
    if offline:
        return offline
    dmr = agent == "ollama" and engine == "dmr"
    dmr_status = (node["runner"].get("engines") or {}).get("dmr") or {}
    if dmr:  # DMR is reported only under engines, never as the ollama agent
        if dmr_status.get("reachable") is not True:
            return "no dmr engine on this node"
    elif not (node["runner"].get("agents") or {}).get(agent):
        return "no node has opencode" if agent == "opencode" else f"no {agent} on this node"
    power = node["runner"].get("power") or {}
    if (agent in ("claude", "codex") and power.get("on_battery") is True and power.get("ok") is False):
        pct = power.get("battery_pct")
        return f"on battery ({pct}%)" if isinstance(pct, int) else "on battery"
    if agent == "ollama":
        if engine not in ("ollama", "dmr"):
            return f"unknown engine {engine}"
        if engine == "dmr":
            engine_models = {item.get("reference") for item in dmr_status.get("models") or [] if isinstance(item, dict)}
            available = engine_models
        else:  # only the ollama engine may use the node's ollama model list
            available = set(node["models"])
        if model not in available:
            return f"model {model} not on this node's {engine} engine"
    runner = node["runner"]
    if (gate and str(runner.get("version")) == "2"
            and gate not in (runner.get("gate_profiles") or []) and not runner.get("allow_raw_gates")):
        valid = ", ".join(sorted(runner.get("gate_profiles") or [])) or "none"
        return f"gate profile {gate} not on node {node['id']}; valid: {valid}"
    if rank(mode) > rank(ceiling(node)):
        return f"mode {mode} is above this node's ceiling ({ceiling(node)})"
    policy_ceiling = (policy or {}).get("mode_ceiling")
    if policy_ceiling and rank(mode) > rank(policy_ceiling):
        return f"mode {mode} is above the effective policy ceiling ({policy_ceiling})"
    if escalation and agent not in ((policy or {}).get("escalation") or {}).get("agents", []):
        return f"node policy does not allow escalation to {agent}"
    return None


HEARTBEAT_TTL = float(os.environ.get("FLEET_HEARTBEAT_TTL", "25"))
NODE_POLL_SECONDS = float(os.environ.get("FLEET_POLL_SECONDS", "30"))  # the controller's node poll (controller.py)


def in_startup_grace(now: float | None = None) -> bool:
    import live  # local import: live builds on this module
    now = time.time() if now is None else now
    return now - live.STARTED_AT < HEARTBEAT_TTL + NODE_POLL_SECONDS


def runner_offline(node: dict, now: float | None = None, grace: bool | None = None) -> str | None:
    """The one liveness rule (docs/SPEC-live-monitor.md 12.2): why this node's runner is OFFLINE, or None.
    1. no runner report, or 3 failed polls in a row (every runner);
    2. heartbeat expiry: an accepted heartbeat, more than HEARTBEAT_TTL old, and the last good poll (or none) more
       than two poll intervals + 5 s old (a tick runs past its sleep, so a healthy poll can be older than one). Not applied during the controller's startup grace."""
    now = time.time() if now is None else now
    if not node.get("runner") or (node.get("runner_fails") or 0) >= 3:
        return "runner offline"
    beat = node.get("heartbeat_at")
    if beat is None:
        return None
    if grace is None:
        grace = in_startup_grace(now)
    if grace:
        return None
    polled = node.get("polled_at")
    if now - beat > HEARTBEAT_TTL and (polled is None or now - polled > 2 * NODE_POLL_SECONDS + 5):
        return f"runner offline: no heartbeat for {int(now - beat)} s"
    return None


def warm_models(node: dict, now: float | None = None) -> set[str]:
    """Ollama models loaded on the node per its latest /health (poll or heartbeat), only while that report is under
    60 s old by `now - max(heartbeat_at, polled_at) + runner_age_s` (12.3)."""
    now = time.time() if now is None else now
    seen = max([t for t in (node.get("heartbeat_at"), node.get("polled_at")) if t] or [0])
    if not seen or now - seen + (node.get("runner_age_s") or 0) >= 60:
        return set()
    metrics = (node.get("runner") or {}).get("metrics") or {}
    loaded = (metrics.get("ollama") or {}).get("loaded") if isinstance(metrics, dict) else None
    return {m for m in loaded or [] if isinstance(m, str)}


def warm_models_by_engine(node: dict, now: float | None = None) -> set[tuple[str, str]]:
    """Fresh, directly observed warm models, keeping engine identity in the routing key."""
    warm = {("ollama", model) for model in warm_models(node, now)}
    now = time.time() if now is None else now
    seen = max([t for t in (node.get("heartbeat_at"), node.get("polled_at")) if t] or [0])
    if not seen or now - seen + (node.get("runner_age_s") or 0) >= 60:
        return warm
    engines = (node.get("runner") or {}).get("engines") or {}
    for engine, status in engines.items():
        for item in (status or {}).get("models") or []:
            if isinstance(item, dict) and item.get("warm") is True and isinstance(item.get("reference"), str):
                warm.add((engine, item["reference"]))
    return warm


def ram(node: dict) -> int:
    return ((node["inventory"] or {}).get("hardware") or {}).get("ram_gb") or 0


def temporary_reason(node: dict, policy: dict) -> str | None:
    """Why a hard-eligible node cannot start this snapshot right now."""
    limits = policy.get("limits") or {}
    maximum = limits.get("max_concurrent")
    if maximum is not None and node["running_tasks"] >= maximum:
        return "max concurrent tasks reached"
    budget = limits.get("agent_minutes_per_day")
    if budget is not None:
        with db() as c:
            used = c.execute(
                "SELECT COALESCE(SUM(agent_seconds),0) FROM tasks WHERE node_id=? AND created_at>=?",
                (node["id"], time.time() - 86400)).fetchone()[0]
        if used >= budget * 60:
            return "daily agent budget used"
    if fleet_policy.in_quiet_hours(limits.get("quiet_hours") or [], local_minute()):
        return "quiet hours"
    return None


def stored_escalation_policy(node: str, role: str | None, agent: str, snapshot: dict, task_policy: dict | None) -> dict:
    """Policy used for the escalation check: a task's own layer may narrow escalation.agents but never grant it,
    so when the request carries a policy the check also needs the stored layers alone to opt in."""
    if task_policy is None:
        return snapshot["policy"]
    stored = effective_policy(node, role, agent, None)["policy"].get("escalation") or {}
    merged = snapshot["policy"].get("escalation") or {}
    allowed = [a for a in merged.get("agents", []) if a in stored.get("agents", [])]
    return snapshot["policy"] | {"escalation": {"agents": allowed}}


def _esc_view(node: dict, role, agent, snapshot, task_policy, escalation: bool) -> dict:
    return (stored_escalation_policy(node["id"], role, agent, snapshot, task_policy)
            if escalation else snapshot["policy"])


# ---------- slots: (node, agent, profile) places paid work can run (docs/SPEC-limit-handoff.md 3) ----------

LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def profile_support(node: dict) -> bool:
    """A runner that takes `profile`, `base_branch` and checkpoints (older runners get no handoffs)."""
    runner = node.get("runner") or {}
    return isinstance(runner.get("profiles"), dict) and bool(runner.get("checkpoint"))


def signed_out() -> dict[tuple[str, str, str], str]:
    """Slots marked "not signed in" after an auth failure, until the owner clears them."""
    with db() as c:
        return {(r["node"], r["agent"], r["profile"]): r["reason"] or ""
                for r in c.execute("SELECT * FROM slot_flags WHERE state='not_signed_in'")}


def node_slots(node: dict, agent: str, flags: dict | None = None) -> list[dict]:
    """This node's profiles for the agent, in its runner's order. A runner that reports none has one: `fleet`."""
    reported = (node.get("runner") or {}).get("profiles") if profile_support(node) else None
    entries = reported.get(agent) if isinstance(reported, dict) else None
    legacy = not isinstance(entries, list)
    if legacy:
        entries = [{"id": "fleet", "label": None, "ready": True}]
    flags = signed_out() if flags is None else flags
    out = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("id"), str) or not PROFILE_RE.fullmatch(entry["id"]):
            continue
        label = entry.get("label") if isinstance(entry.get("label"), str) and LABEL_RE.fullmatch(entry["label"]) else None
        flagged = (node["id"], agent, entry["id"]) in flags
        out.append({"node": node["id"], "node_name": node.get("name"), "agent": agent, "profile": entry["id"],
                    "label": label, "ready": entry.get("ready") is not False, "signed_out": flagged,
                    "legacy": legacy, "account": budget.account_key(agent, node["id"], entry["id"], label)})
    return out


def usable(slot: dict) -> bool:
    return slot["ready"] and not slot["signed_out"]


def placement(agent: str, wanted: str | None) -> list[dict]:
    """Usable slots for this agent on eligible-looking nodes (the named node only, when one is named), least busy
    node first, then each node's own profile order."""
    nodes = [n for n in node_rows() if n["status"] == "approved" and n.get("runner")
             and ((n["runner"].get("agents") or {}).get(agent)) and runner_offline(n) is None]
    if wanted:
        nodes = [n for n in nodes if n["id"] == wanted or n["name"] == wanted]
    nodes.sort(key=lambda n: (n["running_tasks"], -ram(n)))
    flags = signed_out()
    return [s for n in nodes for s in node_slots(n, agent, flags) if usable(s)]


def _under(path: str, root: str) -> bool:
    root = root.rstrip("/") or "/"
    return path == root or path.startswith(root if root == "/" else root + "/")


def _outside_roots(repo: str, roots) -> bool:
    """True only when the node lists usable roots and the repo is under none of them. A root this controller can't
    read the same way the node does (relative, `~`) makes the answer unknown, so it never refuses."""
    if not isinstance(roots, list) or not roots:
        return False
    if any(not isinstance(r, str) or not os.path.isabs(r) for r in roots):
        return False
    paths = {os.path.normpath(repo), os.path.realpath(repo)}
    tops = {form(r) for r in roots for form in (os.path.normpath, os.path.realpath)}
    return not any(_under(p, top) for p in paths for top in tops)


def roots_refusal(repo: str, agent: str, wanted: str | None) -> str | None:
    """Dashboard spec D3c, best effort: why a repo can't run on any node the task could use, or None. Refuses only
    when every candidate node (the pinned one, or each approved, online node with the agent) reports a non-empty
    `allowed_roots` and the repo is under none of them. No candidate node is never a reason to refuse here."""
    rows = [n for n in node_rows() if n["status"] == "approved" and n.get("runner")]
    if wanted:
        nodes = [n for n in rows if n["id"] == wanted or n.get("name") == wanted]
    else:
        nodes = [n for n in rows if runner_offline(n) is None
                 and (agent not in task_state.AGENTS or (n["runner"].get("agents") or {}).get(agent))]
    if not nodes or not all(_outside_roots(repo, n["runner"].get("allowed_roots")) for n in nodes):
        return None
    names = ", ".join(n.get("name") or n["id"] for n in nodes)
    return f"repo {repo} is outside the allowed roots of {names}"


def accounts_of(slots: list[dict], agent: str) -> list[str]:
    return list(dict.fromkeys(s["account"] for s in slots if s["agent"] == agent))


def pick_node(agent: str, model: str | None, mode: str, wanted: str | None, gate: str | None = None,
              role: str | None = None, task_policy: dict | None = None,
              skill_ids: list[str] | None = None, escalation: bool = False,
              allowed: set[str] | None = None, engine: str = "ollama", task_id: str | None = None,
              record: bool = True) -> tuple[dict, dict, str | None]:
    nodes = node_rows()
    if allowed is not None and not wanted:
        nodes = [n for n in nodes if n["id"] in allowed] or nodes
    if wanted:
        match = [n for n in nodes if n["id"] == wanted] or [n for n in nodes if n["name"] == wanted]
        if not match:
            raise HTTPException(404, f"unknown node {wanted}")
        if len(match) > 1:
            raise HTTPException(409, f"several nodes are named {wanted}; use an id: {[n['id'] for n in match]}")
        snapshot = effective_policy(match[0]["id"], role, agent, task_policy, skill_ids)
        why = eligible(match[0], agent, model, mode, gate,
                       _esc_view(match[0], role, agent, snapshot, task_policy, escalation), escalation, engine)
        if why:
            raise HTTPException(409, f"{wanted}: {why}")
        return match[0], snapshot, temporary_reason(match[0], snapshot["policy"])
    candidates = [(n, effective_policy(n["id"], role, agent, task_policy, skill_ids)) for n in nodes]
    ok = [(n, snapshot) for n, snapshot in candidates
          if not eligible(n, agent, model, mode, gate, _esc_view(n, role, agent, snapshot, task_policy, escalation),
                          escalation, engine)]
    if not ok:
        reasons = {n["name"]: eligible(n, agent, model, mode, gate,
                                       _esc_view(n, role, agent, snapshot, task_policy, escalation), escalation, engine)
                   for n, snapshot in candidates}
        raise HTTPException(409, f"no node can run {agent} in {mode} mode: {reasons}")
    # Prefer a node that can start now, then (Ollama) one with the model already loaded (live monitor 12.3), then
    # least busy, then the bigger machine.
    now = time.time()
    node, snapshot = sorted(ok, key=lambda item: (
        temporary_reason(item[0], item[1]["policy"]) is not None,
        agent == "ollama" and (engine, model) not in warm_models_by_engine(item[0], now),
        item[0]["running_tasks"], -ram(item[0])))[0]
    inputs = {"agent": agent, "model": model, "mode": mode, "role": role}
    if record and decisions.changed((task_id, json.dumps(inputs, sort_keys=True)), node["id"]):  # only on a change
        decisions.record(task_id, "placement", inputs, [n["id"] for n, _ in ok], "least_busy", node["id"])
    return node, snapshot, temporary_reason(node, snapshot["policy"])


def node_of(task: dict) -> dict:
    for n in node_rows():
        if n["id"] == task["node_id"]:
            return n
    raise HTTPException(409, f"task node {task['node_id']} is gone")


def budget_support(node: dict) -> bool:
    """Runners that understand effort/tools/max_turns and reviewing a build worktree read-only."""
    return bool((node.get("runner") or {}).get("budget"))


def audit_support(node: dict) -> bool:
    """Runners that report the `audit` kind in /health (`kinds`): an older runner would run it with the build caps."""
    return "audit" in ((node.get("runner") or {}).get("kinds") or [])


def local_engine(agent: str, model: str | None, role: str | None, node: str | None,
                 requested: str | None) -> str | None:
    if agent != "ollama":
        if requested is not None:
            raise HTTPException(400, "engine is only valid for ollama tasks")
        return None
    if requested is not None and requested not in ("ollama", "dmr"):
        raise HTTPException(400, f"unknown engine {requested}")
    candidates = []
    with db() as c:
        if role:
            query = ("SELECT DISTINCT a.engine FROM assignments a LEFT JOIN nodes n ON n.id=a.node "
                     "WHERE a.role=? AND a.state='active'")
            args = [role]
            if model:
                query += " AND a.model=?"
                args.append(model)
            if node:
                query += " AND (a.node=? OR n.name=?)"
                args.extend((node, node))
            candidates = [row[0] or "ollama" for row in c.execute(query, args)]
        if not candidates and model:
            candidates = [row[0] or "ollama" for row in c.execute(
                "SELECT DISTINCT engine FROM model_catalog WHERE reference=?", (model,))]
    candidates = list(dict.fromkeys(candidates))
    if requested:
        if role and candidates and requested not in candidates:
            raise HTTPException(400, f"role {role} is assigned to {candidates}, not {requested}")
        return requested
    # Omitted engine means ollama (SPEC-networking §14.1), so a same-named dmr model never changes old callers.
    if len(candidates) > 1 and "ollama" not in candidates:
        raise HTTPException(400, f"model {model} exists on several engines; specify engine")
    return "ollama" if "ollama" in candidates or not candidates else candidates[0]


def launch_tools(agent: str, policy: dict, mode: str | None = None) -> list[str]:
    """Tools a stored policy pre-approves, granted at launch instead of after a denial (SPEC-paid-budget 3.8).
    Only when the policy would auto-approve denied tools for this agent anyway; claude_deny still wins.
    A read-only task never had them, so it gets none; a supervised one is asked after each denial."""
    if mode in ("read-only", "supervised"):
        return []
    auto = policy.get("auto_approve") or {}
    if agent not in (auto.get("agents") or []) or auto.get("denied_tools") is not True:
        return []
    return task_view.approvable_tools({"policy": policy}, auto.get("tools") or [])


CONTINUE_RETRY = 60  # a continuation held by the node's policy (quiet hours, its concurrency) is retried after this
# eligible() reasons that pass on their own (the rest, e.g. mode ceiling or a missing agent, need the owner)
TRANSIENT_INELIGIBLE = ("runner offline", "on battery")


def node_hold(node: dict, agent: str, model: str | None, mode: str, gate: str | None, policy: dict,
              now: float | None = None, engine: str = "ollama") -> dict | None:
    """The node side of admission, shared by new tasks' starts, continuations and handoffs: a refusal when the
    node can't take this work at all (agent, model, mode ceiling, gate), a defer while its policy holds work back
    (quiet hours, its concurrency, its daily agent minutes). None when the node admits it."""
    now = time.time() if now is None else now
    why = eligible(node, agent, model, mode, gate, policy, engine=engine)
    if why and why.startswith(TRANSIENT_INELIGIBLE):
        # The node is briefly unreachable or on battery: retry shortly, as a queued new task would keep waiting.
        return {"outcome": "defer", "until": now + CONTINUE_RETRY, "reason": why, "wait": "node"}
    if why:
        return {"outcome": "refuse", "until": None, "reason": why, "wait": None}
    why = temporary_reason(node, policy)
    if why:
        return {"outcome": "defer", "until": now + CONTINUE_RETRY, "reason": why, "wait": "node"}
    return None
