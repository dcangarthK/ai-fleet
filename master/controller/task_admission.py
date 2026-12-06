"""The submit path: request models, independence checks, node allocation and create_task.

Moved out of tasks.py unchanged; see "Code layout" in docs/SPEC-agent-tasks.md.
"""
import json
import logging
import os
import re
import secrets
import subprocess
import time
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, Field, field_validator, model_validator

from events import emit
import budget
import policy as fleet_policy
from lineage import LINKS, RUNNING
from store import db

import task_state
import task_nodes
import task_run


# ---------- API ----------

# Mirrors the runner limit at nodes/runner.py:3403 (instructions <= 32 KB); keep the two numbers equal.
RUNNER_INSTRUCTIONS_LIMIT = 32 * 1024
REPLACE_REASONS = ("retry", "handoff", "reroute", "requeue")
log = logging.getLogger(__name__)


def reviewed_branch_head(cwd: str | None, branch: str | None) -> str | None:
    """Return the reviewed branch's tip at review spawn, or None when it cannot be proven."""
    if not isinstance(cwd, str) or not cwd or not isinstance(branch, str) or not branch:
        log.warning("reviewed commit capture failed")
        return None
    try:
        result = subprocess.run(["git", "-C", cwd, "rev-parse", "--verify", "--quiet", branch],
                                capture_output=True, text=True, timeout=0.4)
    except subprocess.TimeoutExpired:
        log.warning("reviewed commit capture timed out")
        return None
    except OSError:
        log.warning("reviewed commit capture failed")
        return None
    if result.returncode != 0 or not result.stdout.strip():
        log.warning("reviewed commit capture failed")
        return None
    return result.stdout.strip()


class TaskIn(BaseModel):
    agent: str
    prompt: str = ""
    brief: dict | None = None
    title: str | None = None
    model: str | None = None
    engine: str | None = None
    mode: str = task_state.DEFAULT_MODE
    repo: str | None = None
    worktree: bool = True
    gate: str | None = None
    # docs/SPEC-tandem-audit-fixes-2026-12-05.md T5.2: why a build/fix has no gate (stored in the placement JSON)
    no_gate_reason: str | None = Field(default=None, max_length=200)
    node: str | None = None
    parent_id: str | None = None
    link: str | None = None  # why this task exists relative to parent_id: retry, resume, review, fix, merge, check
    replaces: str | None = None  # a task this one re-queues: parent_id/link=retry are set from it, it is handed_off
    link_reason: str | None = None  # with replaces: retry, handoff, reroute or requeue (default requeue)
    role: str | None = None
    policy: dict | None = None
    skills: list[str] = Field(default_factory=list)
    escalation: bool = False  # grounded-ask escalation: node selection also requires escalation.agents to allow it
    trusted_bypass: bool = False  # Claude/Codex: run in full mode without permission prompts
    # Paid-model budget (docs/SPEC-paid-budget.md 3.1): what the task is for, and how hard the agent should think.
    kind: str | None = None  # default: build with a gate, otherwise draft
    effort: str | None = None  # low, medium or high; default from the budget rules
    budget_override: str | None = None  # admin only: why the kind check is bypassed (recorded)
    review_of: str | None = None  # read-only review run inside that task's worktree
    origin_kind: str | None = None  # a re_review's originating review kind (review, final_review, security_review)
    # Live monitor (docs/SPEC-live-monitor.md 2.1, 3.2, 6): pin a runner profile (its account), a display-only
    # stage, and an advisory independence waiver ("waived" + a reason) for an ad-hoc review or test.
    profile: str | None = None
    stage: str | None = None
    independence: str | None = None
    independence_reason: str | None = None
    pin: bool = False  # Part G: never move this queued task to another account or model
    # Part H 3.3: carry on in the capped task's worktree and branch (a fresh session). Needs replaces to be the same task.
    continue_job: str | None = None
    # docs/SPEC-opencode-map.md M7: what a `map` task may read (repo-relative paths); required for map
    paths: list[str] = Field(default_factory=list)
    # docs/SPEC-controller-intelligence.md C3, C6: the plan item this task serves (its contract goes into the brief),
    # the duplicate override, and a preflight-only answer. In-process callers never set these.
    work_item: str | None = None
    allow_duplicate: bool = False
    duplicate_reason: str | None = None
    dry_run: bool = False
    supersedes: str | None = None  # docs/SPEC-dashboard-fixes.md D3d: a failed/interrupted/blocked/capped task

    @field_validator("prompt")
    @classmethod
    def prompt_not_blank(cls, v: str) -> str:
        return v or ""

    @model_validator(mode="after")
    def legacy_prompt_not_blank(self):
        """Keep pre-brief request validation (422) unchanged for legacy callers."""
        if self.brief is None and not self.prompt.strip():
            raise ValueError("prompt is empty")
        return self


class MessageIn(BaseModel):
    text: str


class ModeIn(BaseModel):
    mode: str


STAGE_RE = re.compile(r"^[a-z0-9-]{1,24}$")
INDEPENDENT_KINDS = budget.REVIEW_KINDS | {"test"}
OPENCODE_DIFF_REVIEW_REFUSAL = "diff reviews do not run on opencode; use Codex or Claude"


def profile_slots(agent: str, profile: str, wanted_node: str | None) -> list[dict]:
    """Usable slots of one pinned profile; 400 when no node has it, or none has it ready and signed in."""
    usable_slots = [s for s in task_nodes.placement(agent, wanted_node) if s["profile"] == profile]
    if usable_slots:
        return usable_slots
    flags = task_nodes.signed_out()
    known = [s for n in task_nodes.node_rows() if n["status"] == "approved" and n.get("runner")
             for s in task_nodes.node_slots(n, agent, flags) if s["profile"] == profile]
    if not known:
        raise HTTPException(400, f"unknown {agent} profile {profile}")
    raise HTTPException(400, f"{agent} profile {profile} isn't ready or isn't signed in")


def check_independence(t: "TaskIn", kind: str, agent: str, model: str | None, node: dict, pipeline: bool,
                       profile: str | None = "fleet") -> dict | None:
    """Ad-hoc review/test independence (docs/SPEC-live-monitor.md 6), after admission, on the resolved model. Raises
    400 on a match with a recorded builder, or an unresolvable model, unless waived; returns the waiver or None.
    The runner's reported default describes its fleet profile only: with no model named on any other profile the
    model can't be resolved. The builders are the parent's and, for an ad-hoc review_of review (no parent_id), the
    reviewed task's (2026-12-06, found in Fable LOW-C)."""
    review_of = getattr(t, "review_of", None)
    if pipeline or kind not in INDEPENDENT_KINDS or not (t.parent_id or review_of):
        return None
    import handoff  # local import: handoff builds on this module
    builders = handoff.builders_for(t.parent_id, review_of)
    if agent == "opencode":  # never waivable: DeepSeek doesn't review or test its own builds
        if any(a == "opencode" for a, _ in builders):
            raise HTTPException(400, "independence: opencode built this work, so opencode can't review, audit or test it, "
                                     "waiver or not; use Codex or Claude")
    if t.independence == "waived":
        import redaction  # local import: keeps this module's imports as they were
        reason = " ".join(redaction.redact(t.independence_reason or "", strict=True).split())
        return {"waived": True, "reason": reason[:300]}
    resolved = model or (budget.node_default_model(agent, node["id"])
                         if agent in budget.PAID_AGENTS and (profile or "fleet") == "fleet" else None)
    if not resolved:
        raise HTTPException(400, f"independence: can't tell which {agent} model this {kind} would run, so it can't be "
                                 "checked against the builders; name a model, or set independence 'waived' with a reason")
    if agent == "opencode" and any(a == "opencode" for a, _ in builders):
        raise HTTPException(400, "independence: opencode built this work, so opencode can't review, audit or test it; "
                                 "use Codex or Claude")
    if (agent, resolved) in builders:
        raise HTTPException(400, f"independence: {agent}:{resolved} built this work, so it can't {kind} it; use another "
                                 "model, or set independence 'waived' with a reason (shown to the owner)")
    return None


def allocate(t: "TaskIn") -> None:
    """agent="auto" (docs/SPEC-stall-reroute.md 12.12): the best slot from handoff.rank_slots (the one ranking,
    shared with stall reroutes) fills in agent, model and profile; admission then runs on it as for any task. An
    explicit model or profile isn't allowed with "auto": name a real agent for that."""
    import handoff  # local import: handoff builds on this module
    if t.model or t.profile:
        raise HTTPException(400, "agent 'auto' lets the controller pick the model and account: leave model and "
                                 "profile out, or name the agent")
    kind = t.kind or ("build" if t.gate else "draft")
    if kind not in budget.KINDS:
        raise HTTPException(400, f"kind must be one of {list(budget.KINDS)}")
    node_id = None
    if t.review_of:
        with db() as c:
            row = c.execute("SELECT node_id FROM tasks WHERE id=?", (t.review_of,)).fetchone()
        node_id = row["node_id"] if row else None
    elif t.node:
        found = [n["id"] for n in task_nodes.node_rows() if n["id"] == t.node or n.get("name") == t.node]
        node_id = found[0] if len(found) == 1 else t.node
    choices = handoff.rank_slots(kind, (), {"id": t.parent_id, "review_of": t.review_of, "node_id": node_id})
    if not choices:
        raise HTTPException(409, f"no free slot can take a {kind} task now")
    slot = choices[0]
    t.agent, t.model, t.profile = slot["agent"], slot["model"], slot["profile"]


def _intel_view(rules: dict) -> tuple[dict, dict]:
    """(headroom, load) for intel.rank/suggest, keyed by concrete candidate key (docs/SPEC-intelligent-controller.md R1)."""
    import intel
    import intel_routes
    status = {m["key"]: m for m in budget.status().get("models", [])}
    try:
        used = intel_routes.used_5h()
    except Exception:  # advisory: admission still enforces limits
        used = {}
    headroom, load = {}, {}
    for key in intel.CANDIDATES:
        agent, _, model = key.partition(":")
        if agent == "local":
            headroom[key] = {"routed": False, "used_percent": 0}  # agent tasks never run on local roles
            continue
        rkey = budget.match_key(rules, agent, model or None)
        m = status.get(rkey) or {}
        headroom[key] = {"limited_until": m.get("limited_until"), "used_percent": used.get(agent), "routed": True}
        ok = budget.accounts_ok(rules, agent, model or None, status)
        if ok is not None:  # status() lists only the rule's allowed accounts: none up means no usable slot
            headroom[key]["accounts_ok"] = ok
        load[key] = budget.running_count(rkey) if rkey else 0
    return headroom, load


def auto_pick(t: "TaskIn", *, record: bool = True) -> int | None:
    """model="auto" (docs/SPEC-intelligent-controller.md R6): fill agent and model from intel.rank, record it.
    Returns the intel_decisions row id (create_task attaches the task id once the task exists). A dry run passes
    record=False: it still chooses the model, but writes no intel decision."""
    kind = t.kind
    if not kind or kind not in budget.KINDS:
        raise HTTPException(400, f"model 'auto' needs a kind, one of {list(budget.KINDS)}")
    try:
        import intel
        import intel_routes
        rules = budget.current_rules()
        allowed = intel_routes.admission_allowed(rules)
        headroom, load = _intel_view(rules)
        with db() as c:
            exclude = intel_routes.exclusion(c, kind, t.parent_id or t.review_of)
            stats = intel_routes.build_stats(c)
        cands = intel.rank(kind, rules=rules, stats=stats, headroom=headroom, load=load,
                           prompt_bytes=len(t.prompt.encode()), exclude=exclude,
                           allowed=allowed)
        ok = [x for x in cands if x["eligible"] and allowed(x["key"], kind)]
        pick = next((x for x in ok if not x["key"].startswith("local:")), None)
        if pick and ok[0] is not pick:
            pick["reasons"] = [*pick["reasons"], f"top candidate {ok[0]['key']} is local; agent tasks need a paid model"]
    except HTTPException:
        raise
    except Exception as e:  # intel missing or broken: don't guess a model
        raise HTTPException(503, f"intel unavailable ({e.__class__.__name__})")
    if not pick:
        raise HTTPException(409, f"no eligible model can take a {kind} task now")
    t.agent, t.model = pick["agent"], pick["model"] or ("gpt-5.6-terra" if pick["agent"] == "codex" else None)
    if not record:  # a dry run chooses the model but writes no intel decision
        return None
    try:  # a decision-log failure never blocks task creation
        with db() as c:
            intel.ensure_schema(c)
            return intel.record(c, task_id=None, kind=kind, action="auto_pick", chosen=pick["key"],
                                candidates=cands[:5], reasons=pick["reasons"], est_tokens=pick.get("est_tokens"),
                                est_usd=pick.get("est_usd"))
    except Exception:
        return None


def _refusal_detail(refusal: "budget.Refusal", t: "TaskIn", kind: str, rules: dict):
    """R5: a str refusal gains a suggest list; any failure leaves the old text exactly as it was."""
    if not isinstance(refusal.detail, str):
        return refusal.detail
    try:
        import intel
        import intel_routes
        headroom, load = _intel_view(rules)
        security = any(g in t.prompt for g in (rules.get("reviews") or {}).get("security_paths") or [])
        round_reviewer = None
        if kind == "re_review" and t.parent_id:  # assumption: the parent is the original round's review task
            with db() as c:
                p = c.execute("SELECT agent, model, kind FROM tasks WHERE id=?", (t.parent_id,)).fetchone()
            if p and p["kind"] == "review":
                round_reviewer = intel.key_of(p["agent"], p["model"])
        suggest = intel.suggest(kind, intel.key_of(t.agent, t.model), rules, headroom, load, security=security,
                                round_reviewer=round_reviewer,
                                allowed=intel_routes.admission_allowed(rules))
        if suggest:
            return {"error": refusal.detail, "suggest": suggest}
    except Exception:
        pass
    return refusal.detail


MAP_MAX_FILES = 2000
MAP_PROMPT = """You are mapping part of a repository before a refactor. Read only; never edit or create files.
Read only under these paths: {paths}
Return Markdown with exactly these sections, in this order:
## Scope
## Files affected
(one line per file: path, then one line on why)
## Dependency edges
(one per line: `a -> b: symbol`)
## Entry points
## Risks
## Unknowns

Task:
{prompt}
"""


def audit_submit_checks(t: "TaskIn") -> None:
    """An audit only reads and reports, like a map: it refuses a writable mode and runs no gate."""
    if t.mode != "read-only":
        raise HTTPException(400, "audit is read-only: use mode=read-only")
    t.gate = None


def map_submit_checks(t: "TaskIn") -> None:
    """docs/SPEC-opencode-map.md M4, M5, M7: a map is read-only, scoped by `paths`, has no gate, and shows as stage map."""
    if t.mode != "read-only":
        raise HTTPException(400, "map is read-only: use mode=read-only")
    paths = [p.strip() for p in t.paths]
    if not paths:
        raise HTTPException(400, "map needs paths: the repo-relative files or directories it may read")
    for p in paths:
        if not p or p.startswith(("/", "-")) or "\x00" in p or ".." in Path(p).parts or "\n" in p:
            raise HTTPException(400, f"map paths must be repo-relative, without '..': {p!r}")
    t.paths = paths
    t.gate = None  # no gate run for a map
    if t.stage is None:
        t.stage = "map"
    if t.repo and os.path.isdir(t.repo):  # the runner counts again on the node that holds the repo
        import subprocess
        try:
            out = subprocess.run(["git", "-C", t.repo, "ls-files", "--", *paths], capture_output=True, text=True,
                                 timeout=30)
        except (OSError, subprocess.SubprocessError):
            out = None
        if out is not None and out.returncode == 0 and len(out.stdout.splitlines()) > MAP_MAX_FILES:
            raise HTTPException(400, f"map covers {len(out.stdout.splitlines())} tracked files; the limit is "
                                     f"{MAP_MAX_FILES}: narrow paths")
    t.prompt = MAP_PROMPT.format(paths=", ".join(paths), prompt=t.prompt.strip())


# ---------- spawn preflight (docs/SPEC-controller-intelligence.md C3, C5, C6; docs/SPEC-dashboard-fixes.md D3c, D3d) ----------

WORK_ITEM_MAX = 128
DUPLICATE_REASON_MAX = 300
# V5 (docs/SPEC-audit-7e4448ff-fixes.md 3): a dry run also runs the kind, mode, budget and placement checks, and
# stops just before the task row and its launch. `not_checked` names only what it truly does not run.
PREFLIGHT_CHECKED = ["work_item", "repo", "duplicate", "allowed_roots", "supersedes", "kind", "mode", "budget",
                     "placement"]
PREFLIGHT_NOT_CHECKED = ["start"]


def _norm_repo(repo: str | None) -> str | None:
    return (repo.rstrip("/") or "/") if repo else repo


def duplicate_of(c, key: dict):
    """The oldest ACTIVE task with this intent key (C6.2), or None. Review kinds also key on parent_id and review_of."""
    marks = ",".join("?" * len(task_state.ACTIVE))
    sql = (f"SELECT id, state FROM tasks WHERE work_item=? AND kind=? AND COALESCE(role,'')=? "
           f"AND RTRIM(COALESCE(repo,''),'/')=RTRIM(?,'/') AND state IN ({marks})")
    args = [key["work_item"], key["kind"], key["role"], key["repo"] or "", *task_state.ACTIVE]
    if key["kind"] in budget.REVIEW_KINDS:
        sql += " AND parent_id IS ? AND review_of IS ?"
        args += [key["parent_id"], key["review_of"]]
    return c.execute(sql + " ORDER BY created_at, rowid LIMIT 1", args).fetchone()


def _duplicate_refusal(row) -> HTTPException:
    return HTTPException(409, f"duplicate of {row['id']} ({row['state']}): wait for it or message it; "
                              "allow_duplicate=true with a reason runs both")


def _check_work_item(t: TaskIn) -> dict | None:
    """C3: the named work item must exist. Returns its contract view, or None when the request names none."""
    if t.work_item is None:
        return None
    name = t.work_item.strip()
    if not 1 <= len(name) <= WORK_ITEM_MAX:
        raise HTTPException(400, f"work_item must be 1 to {WORK_ITEM_MAX} characters")
    import leader  # local import: leader builds on the task layer
    view = leader.contract_view(name)
    if view is None:
        raise HTTPException(400, f"unknown work item {name}: put_plan it first")
    t.work_item = name
    return view


def _check_supersedes(t: TaskIn) -> dict | None:
    """D3d: the named task exists, is failed/interrupted/blocked/capped and has no resolution. Returns its row."""
    if t.supersedes is None:
        return None
    if t.replaces and t.supersedes == t.replaces:
        raise HTTPException(400, f"replaces already resolves {t.replaces}; don't also name it in supersedes")
    with db() as c:
        old = c.execute("SELECT id, state, title, resolution FROM tasks WHERE id=?", (t.supersedes,)).fetchone()
    if not old:
        raise HTTPException(400, f"unknown task {t.supersedes} to supersede")
    if old["state"] not in task_state.SUPERSEDABLE:
        raise HTTPException(400, f"{t.supersedes} is {old['state']}: only a {', '.join(task_state.SUPERSEDABLE)} "
                                 "task can be superseded")
    if old["resolution"]:
        raise HTTPException(400, f"{t.supersedes} is already resolved")
    return dict(old)


def preflight(t: TaskIn) -> dict:
    """C6: the checks keyed on what the request itself names, before model selection and budget admission, so a
    refusal here writes nothing. Returns {"block", "key", "superseded"} for the rest of create_task."""
    view = _check_work_item(t)
    if t.allow_duplicate and not 1 <= len((t.duplicate_reason or "").strip()) <= DUPLICATE_REASON_MAX:
        raise HTTPException(400, f"allow_duplicate needs a duplicate_reason of 1 to {DUPLICATE_REASON_MAX} characters")
    repo = _norm_repo(t.repo)
    listed = [r["repo"] for r in (view or {}).get("repos") or [] if isinstance(r, dict) and r.get("repo")]
    if listed and repo and repo not in listed:  # a task with no repo (a review_of task) has nothing to compare
        raise HTTPException(400, f"{repo} is not a repo of work item {t.work_item} ({', '.join(listed)})")
    key = None
    if view is not None and not (t.replaces or t.continue_job):
        key = {"work_item": t.work_item, "repo": repo, "kind": t.kind or ("build" if t.gate else "draft"),
               "role": t.role or "", "parent_id": t.parent_id, "review_of": t.review_of}
        with db() as c:
            found = duplicate_of(c, key)
        if found and not t.allow_duplicate:
            raise _duplicate_refusal(found)
    if t.repo and not t.review_of:
        why = task_nodes.roots_refusal(t.repo, t.agent, t.node)
        if why:
            raise HTTPException(400, why)
    superseded = _check_supersedes(t)
    import briefs
    block = briefs.contract_block(view, repo) if view is not None else ""
    return {"block": block, "key": key, "superseded": superseded}


def with_block(prompt: str, block: str) -> str:
    """C5: the contract block goes first; without one the prompt is unchanged, byte for byte."""
    return f"{block}\n\n{prompt}" if block else prompt


async def create_task(t: TaskIn, scope: str = "admin", *, forbidden: set | None = None,
                      pipeline: bool = False) -> dict:
    """Create (and try to start) a task. `scope` is the caller's access; in-process callers are the controller.
    `forbidden` (in-process only): (agent, model) pairs a budget fallback may never reroute this task to.
    `pipeline` (in-process only): the pipeline engine, whose reviews keep their own independence check."""
    # A typed brief owns the prompt text. Legacy free-form prompts stay untouched.
    brief_gate = t.brief.get("gate") if isinstance(t.brief, dict) else None
    requested_kind = t.kind or ("build" if t.gate or brief_gate else "draft")
    if t.brief is not None:
        if t.prompt.strip():
            raise HTTPException(400, "provide either prompt or brief, not both")
        import briefs
        try:
            t.brief = briefs.validate(t.brief, requested_kind)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        t.prompt = briefs.render(t.brief, requested_kind)
        if t.brief.get("gate"):
            if t.gate and t.gate != t.brief["gate"]:
                raise HTTPException(400, "brief.gate conflicts with gate")
            t.gate = t.brief["gate"]
    elif not t.prompt.strip():
        raise HTTPException(400, "prompt is empty")
    # docs/SPEC-tandem-audit-fixes-2026-12-05.md T5.2: a build/fix names its gate or says why it has none.
    # Continuations (replaces/continue_job) and the pipeline engine inherit their source's gate setting.
    if (requested_kind in ("build", "fix") and not t.gate and not (t.no_gate_reason or "").strip()
            and not (t.replaces or t.continue_job or pipeline)):
        raise HTTPException(400, "a build needs a gate profile, or no_gate_reason")
    checks = preflight(t)  # C6: before auto_pick and admission, so a refusal writes and logs nothing
    import disk_guard
    # T3: a nearly full disk refuses new build/fix/test/benchmark; running ones continue. Read-only, so the dry run
    # checks it too and refuses with the same answer as the real spawn.
    disk_guard.admission_check(requested_kind)
    # V5: the dry answer is built now, but returned only after every admission and placement check has run.
    dry_answer = {"dry_run": True, "ok": True, "checked": list(PREFLIGHT_CHECKED),
                  "not_checked": list(PREFLIGHT_NOT_CHECKED), "contract_block": bool(checks["block"]),
                  "prompt_bytes": len(with_block(t.prompt, checks["block"]).encode())}
    decision_id = None
    if t.model == "auto":
        decision_id = auto_pick(t, record=not t.dry_run)  # dry: chooses the model, writes no intel decision
    allocated = t.agent == "auto"
    if allocated:
        allocate(t)  # docs/SPEC-stall-reroute.md 12.12: the controller picks agent, model and account
    if t.agent not in task_state.AGENTS:
        raise HTTPException(400, f"agent must be one of {sorted(task_state.AGENTS)}")
    if t.mode not in task_state.MODES:
        raise HTTPException(400, f"mode must be one of {task_state.MODES}")
    if t.agent == "ollama" and not t.model:
        raise HTTPException(400, "ollama tasks need a model")
    if requested_kind == "audit":
        audit_submit_checks(t)
    if requested_kind == "map" and t.agent == "opencode":
        map_submit_checks(t)
    elif t.agent == "opencode" and requested_kind != "audit":
        if t.mode not in ("auto-edit", "full"):
            raise HTTPException(400, "opencode runs build and fix in auto-edit or full mode, and map and audit in "
                                     "read-only mode")
    if t.agent == "opencode" and (t.model or "").lower().endswith("-free"):
        raise HTTPException(400, "free opencode models are refused")
    if t.trusted_bypass:
        if t.agent not in ("claude", "codex"):
            raise HTTPException(400, "skipping permission prompts is only for Claude and Codex tasks")
        t.mode = "full"
    if t.gate and task_nodes.rank(t.mode) < task_nodes.rank("auto-edit"):
        raise HTTPException(400, "a gate runs shell commands, so it needs auto-edit or full mode")
    if t.link_reason is not None and not t.replaces:
        raise HTTPException(400, "link_reason needs replaces")
    if t.continue_job and (t.continue_job != t.replaces or not t.worktree):
        raise HTTPException(400, "continue_job must be the task named in replaces, and needs a worktree")
    if t.continue_job and len(t.prompt.encode("utf-8")) > task_state.CONTINUATION_PROMPT_MAX:
        raise HTTPException(400, f"a continuation prompt must be under {task_state.CONTINUATION_PROMPT_MAX // 1024} KB: the "
                                 "capped task's handoff has the history (Part H 3.3)")
    if t.replaces:
        # Part F 5: a task made in place of another is a retry of it; the old one settles as handed_off.
        if t.link_reason is not None and t.link_reason not in REPLACE_REASONS:
            raise HTTPException(400, f"link_reason must be one of {list(REPLACE_REASONS)}")
        if t.parent_id and t.parent_id != t.replaces or t.link not in (None, "retry"):
            raise HTTPException(400, "replaces sets parent_id and link itself")
        with db() as c:
            old = c.execute("SELECT state, resolution, node_id, agent, profile FROM tasks WHERE id=?",
                            (t.replaces,)).fetchone()
        if not old:
            raise HTTPException(400, f"unknown task {t.replaces} to replace")
        if old["state"] in RUNNING:
            raise HTTPException(409, f"{t.replaces} is still {old['state']}; stop it before replacing it")
        if old["resolution"]:
            raise HTTPException(409, f"{t.replaces} is already resolved")
        t.parent_id, t.link = t.replaces, "retry"
        if t.continue_job:
            # The worktree and branch live on the old task's node, under its account: run there or not at all.
            if t.agent != old["agent"]:
                raise HTTPException(400, f"a continuation runs the same agent as {t.replaces} ({old['agent']})")
            if t.node and t.node != old["node_id"]:
                raise HTTPException(400, f"a continuation runs on node {old['node_id']}, where {t.replaces} left its worktree")
            if t.profile and t.profile != (old["profile"] or "fleet"):
                raise HTTPException(400, f"a continuation runs on profile {old['profile'] or 'fleet'}")
            t.node = old["node_id"]
            if (old["profile"] or "fleet") != "fleet" and not t.profile:
                t.profile = old["profile"]
            with db() as c:
                row = c.execute("SELECT runner FROM nodes WHERE id=?", (t.node,)).fetchone()
            try:
                runner_info = json.loads(row["runner"] or "null") if row else None
            except (TypeError, ValueError):
                runner_info = None
            if not task_nodes.budget_support({"runner": runner_info or {}}):
                raise HTTPException(400, f"node {t.node}'s runner can't continue a worktree (it needs a newer runner); "
                                         "update it first")
    if t.link is not None and t.link not in LINKS:
        raise HTTPException(400, f"link must be one of {list(LINKS)}")
    if t.link and t.link != "check" and not t.parent_id:
        raise HTTPException(400, "a link needs a parent_id (only 'check' may stand alone)")
    work_item = t.work_item
    if t.parent_id:
        with db() as c:
            parent = c.execute("SELECT resolution, work_item, kind FROM tasks WHERE id=?", (t.parent_id,)).fetchone()
        if not parent:
            raise HTTPException(400, f"unknown parent task {t.parent_id}")
        if (t.agent == "opencode" and requested_kind == "audit" and t.link == "review"
                and parent["kind"] in ("build", "fix")):
            raise HTTPException(400, OPENCODE_DIFF_REVIEW_REFUSAL)
        work_item = work_item or parent["work_item"]  # C3: inherited; never a preflight key (C6)
        # A limit handoff settles the dead run as handed_off and starts the replacement itself. A second retry
        # spawned by hand against the same parent duplicates that work on a paid account; refuse it and name the
        # task that already carries it. See docs/TOKEN-AUDIT-2026-11-16.md 2.2.
        if t.link == "retry" and not t.replaces:
            try:
                done = json.loads(parent["resolution"] or "null") or {}
            except (TypeError, ValueError):
                done = {}
            if isinstance(done, dict) and done.get("kind") == "handed_off" and done.get("task_id"):
                raise HTTPException(409, f"{t.parent_id} was already handed off to {done['task_id']}; follow that "
                                         "task instead of spawning a second retry")
    if t.role is not None and not task_state.ROLE_RE.fullmatch(t.role):
        raise HTTPException(400, "role must be lowercase letters, digits, dashes")
    if t.stage is not None and not STAGE_RE.fullmatch(t.stage):
        raise HTTPException(400, 'stage must be 1-24 lowercase letters, digits or dashes, e.g. "wave-1-build"')
    if t.profile is not None:
        if t.agent not in budget.PAID_AGENTS:
            raise HTTPException(400, "profile is for Claude and Codex tasks")
        if not task_nodes.PROFILE_RE.fullmatch(t.profile):
            raise HTTPException(400, "profile must be a runner profile id")
        if t.profile != "fleet" and not t.model:
            # A named profile has its own config dir: the runner's reported default (the fleet profile's) may not be
            # what it runs, so budget identity, kinds, limits and independence need the model named (Codex review).
            raise HTTPException(400, f"name a model for a task pinned to profile {t.profile}")
    if t.independence is not None:
        if t.independence != "waived":
            raise HTTPException(400, "independence can only be 'waived'")
        if not (t.independence_reason or "").strip():
            raise HTTPException(400, "an independence waiver needs a reason")
    requested_node = t.node
    if t.policy is not None and "auto_approve" in t.policy:
        # Approval authority comes only from the stored (admin-only) policy layers, never from the request.
        raise HTTPException(403, "a task can't grant itself auto-approval; set it on the Policies page")
    # ---- budget (docs/SPEC-paid-budget.md 3.1-3.4): only ever queues, reroutes or refuses ----
    kind = t.kind or ("build" if t.gate else "draft")
    if kind not in budget.KINDS:
        raise HTTPException(400, f"kind must be one of {list(budget.KINDS)}")
    if kind == "lead" and not budget.lead_allowed(t.agent, t.model):
        raise HTTPException(400, "lead tasks require codex:gpt-5.6-terra or a Claude Opus/Sonnet model")
    # Part H 3.7: a task that names a kind but no model runs on the kind's default, never the parent's or the node's.
    # Admission and independence see that model; the task row keeps model=None (the task is model-less by design:
    # fleet-profile only, no profile pin, runner default in the row) and the default is sent to the runner at start.
    kind_default = budget.default_model(t.agent, kind) if (t.kind and not t.model) else None
    if t.effort is not None and t.effort not in budget.EFFORTS:
        raise HTTPException(400, f"effort must be one of {list(budget.EFFORTS)}")
    if t.origin_kind is not None and (kind != "re_review" or t.origin_kind not in budget.ORIGIN_KINDS):
        raise HTTPException(400, f"origin_kind is only for a re_review, and must be one of {list(budget.ORIGIN_KINDS)}")
    override = (t.budget_override or "").strip()[:300] or None
    if override and scope != "admin":
        raise HTTPException(403, "budget_override is the owner's decision: it needs admin access")
    if t.review_of:
        with db() as c:
            source = c.execute("SELECT node_id, cwd FROM tasks WHERE id=?", (t.review_of,)).fetchone()
        if not source:
            raise HTTPException(400, f"unknown task {t.review_of} to review")
        if t.agent == "opencode" and kind == "audit":
            raise HTTPException(400, OPENCODE_DIFF_REVIEW_REFUSAL)
        if t.mode != "read-only" or t.worktree:
            raise HTTPException(400, "reviewing another task's worktree is read-only and uses no worktree of its own")
        t.node = source["node_id"]
    reviewed_commit = None
    reviewed_task_id = t.review_of or (t.parent_id if kind in task_state.REVIEW_KINDS else None)
    if reviewed_task_id:
        with db() as c:
            reviewed = c.execute("SELECT cwd, branch FROM tasks WHERE id=?", (reviewed_task_id,)).fetchone()
        if reviewed:
            reviewed_commit = reviewed_branch_head(reviewed["cwd"], reviewed["branch"])
    title_source = t.prompt  # the title comes from the task's own first line, not the contract block
    t.prompt = with_block(t.prompt, checks["block"])  # C5: after the brief (and a map's wrapper), before the budget
    rules = budget.current_rules()
    clean = budget.strip_prompt(t.prompt, rules["prompt"])
    prompt = clean["text"]
    max_bytes = int(rules["prompt"]["max_kb"] * 1024)
    hard_bytes = int(rules["prompt"]["hard_max_kb"] * 1024)
    parts, large = [prompt], False
    if len(prompt.encode()) > max_bytes:
        if budget.has_diff(prompt):
            parts = budget.split_prompt(prompt, max_bytes)  # one task per file chunk
        else:
            large = True
        biggest = max(len(part.encode()) for part in parts)
        if biggest > hard_bytes:
            raise HTTPException(400, f"prompt is {biggest // 1024} KB after removing generated files; the limit is "
                                     f"{rules['prompt']['hard_max_kb']} KB (prompt.hard_max_kb on the Budget page)")
    failures = task_state.gate_failures(t.parent_id) if kind in (rules.get("effort_ladder") or {}) else 0
    slot_cache: dict[str, list[dict]] = {}

    def slots_for(of_agent: str) -> list[dict]:
        if of_agent not in slot_cache:
            if t.profile and of_agent == t.agent:
                slot_cache[of_agent] = profile_slots(of_agent, t.profile, t.node)
            else:
                found = task_nodes.placement(of_agent, t.node) if of_agent in budget.PAID_AGENTS else []
                if of_agent == t.agent and of_agent in budget.PAID_AGENTS and not t.model:
                    # No model named: admission accounts it at the fleet default, which only the fleet profile
                    # runs (a named profile has its own config dir), so only fleet slots are candidates.
                    found = [s for s in found if s["profile"] == "fleet"]
                slot_cache[of_agent] = found
        return slot_cache[of_agent]

    if t.profile:
        pinned = slots_for(t.agent)  # an unknown or unready profile is a 400 before admission
        pin_key = budget.match_key(rules, t.agent, t.model or kind_default)
        listed = (rules["models"].get(pin_key) or {}).get("accounts") if pin_key else None
        if listed and not override and not any(s["account"] in listed for s in pinned):
            raise HTTPException(400, f"{t.model or kind_default} runs only on {', '.join(listed)}; "
                                     f"profile {t.profile} is not one of them")
    elif t.agent in budget.PAID_AGENTS and not t.model and not slots_for(t.agent):
        if any(s["profile"] != "fleet" for s in task_nodes.placement(t.agent, t.node)):
            raise HTTPException(400, f"no usable fleet profile for {t.agent}: name a model to run on another profile")

    if not pipeline and forbidden is None and kind in INDEPENDENT_KINDS and (t.parent_id or t.review_of):
        import handoff  # local: handoff imports tasks, which imports this module
        # A fallback (limit or slot full) must never place a review on a model that built the work, for an
        # ad-hoc review_of review too (Fable HIGH-1/MED-1, 2026-12-06).
        forbidden = handoff.builders_for(t.parent_id, t.review_of)
    try:
        decision = budget.admit(agent=t.agent, model=t.model or kind_default, kind=kind, effort=t.effort, override=bool(override),
                                failures=failures, node_id=t.node, origin_kind=t.origin_kind, repo=t.repo,
                                accounts_for=lambda of_agent: task_nodes.accounts_of(slots_for(of_agent), of_agent),
                                forbidden=forbidden, reroute=not (t.profile or t.pin),  # a pinned profile or pin: never moves
                                read_only=t.dry_run)  # a dry run must not emit, e.g. no soft-budget notice
    except budget.Refusal as refusal:
        if not t.dry_run:  # a dry run reports the refusal but writes no budget decision
            budget.log_decision("refused", refusal.detail, agent=t.agent, model=t.model, kind=kind,
                                title=(t.title or title_source.strip().splitlines()[0])[:80])
        raise HTTPException(refusal.status, _refusal_detail(refusal, t, kind, rules))
    agent, model = decision["agent"], decision["model"]
    row_model = None if (kind_default and not t.model and agent == t.agent and model == kind_default) else model
    engine = task_nodes.local_engine(agent, model, t.role, t.node, t.engine)
    task_policy = t.policy
    review_exec = decision.get("review_exec") or {}
    if review_exec.get("task_minutes"):
        # The review time limit narrows the task layer like any task policy (the smaller value wins).
        task_policy = dict(t.policy or {})
        limits = dict(task_policy.get("limits") or {})
        limits["task_minutes"] = min(limits.get("task_minutes", review_exec["task_minutes"]), review_exec["task_minutes"])
        task_policy["limits"] = limits
    if kind == "lead":
        # Codex has no --max-turns flag. The runner enforces this process deadline for both providers.
        task_policy = dict(task_policy or {})
        limits = dict(task_policy.get("limits") or {})
        limits["task_minutes"] = min(limits.get("task_minutes", 30), 30)
        task_policy["limits"] = limits
    on_account = [s for s in slots_for(agent) if s["account"] == decision.get("account")]
    first_id = "t-" + secrets.token_hex(4)  # known before placement so the decision row carries a task_id
    try:
        if task_policy is not None:
            fleet_policy.validate(task_policy)
        try:
            node, effective, queued_reason = task_nodes.pick_node(agent, model, t.mode, t.node, t.gate, t.role, task_policy,
                                                       t.skills, t.escalation,
                                                       allowed={s["node"] for s in on_account} if on_account else None,
                                                       engine=engine or "ollama", task_id=first_id,
                                                       record=not t.dry_run)  # dry: same choice, no decision row
        except HTTPException as exc:
            # docs/SPEC-tandem-audit-fixes-2026-12-05.md T5.1 (replaces SPEC-opencode-builder.md A10, which queued):
            # no node has opencode -> refuse 409 and list the nodes; a queued task would wait for ever.
            if agent == "opencode" and not t.node and exc.status_code == 409:
                names = ", ".join(n["id"] for n in task_nodes.node_rows()) or "none"
                raise HTTPException(409, f"no node has opencode (nodes: {names})")
            raise
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    size = len(effective.get("instructions", "").encode("utf-8"))
    if size > RUNNER_INSTRUCTIONS_LIMIT:
        raise HTTPException(400, f"effective instructions (fleet layers + skills) are {size} bytes; "
                                 f"the runner limit is {RUNNER_INSTRUCTIONS_LIMIT} bytes. Select fewer or smaller skills")
    if kind == "audit" and not task_nodes.audit_support(node):
        raise HTTPException(400, f"node {node['id']}'s runner predates audit (it would apply the build caps); "
                                 "update the runner")
    if kind == "lead" and not task_nodes.budget_support(node):
        # Part H 3.4: the 30-turn and 30-minute caps set below are passed only to a runner that enforces them.
        raise HTTPException(400, f"lead tasks need caps (30 turns, 30 minutes) and node {node['id']}'s runner can't "
                                 "enforce them; update its runner first")
    # The profile this task runs under: the chosen account's slot on the chosen node.
    slot = next((s for s in on_account if s["node"] == node["id"]), None)
    if slot is None and agent in budget.PAID_AGENTS:
        mine = task_nodes.node_slots(node, agent)
        if not t.model and agent == t.agent:
            mine = [s for s in mine if s["profile"] == "fleet"]
        slot = next((s for s in mine if task_nodes.usable(s)), mine[0] if mine else None)
    account = (slot["account"] if slot else None) if agent in budget.PAID_AGENTS else None
    # Before the row and any budget decision is logged, so a refused task leaves no trace (Fable's note b).
    waiver = check_independence(t, kind, agent, model, node, pipeline, slot["profile"] if slot else "fleet")
    placed = {"pinned": bool(requested_node or t.review_of), "role": t.role, "skills": list(t.skills),
              "escalation": t.escalation, "policy": t.policy, "profile": t.profile,
              "accounts": [s["node"] for s in on_account] if on_account else None, "allocated": allocated,
              "pin": bool(t.pin), "model_pinned": bool(t.model),
              "default_model": kind_default if kind_default and agent == t.agent and model == kind_default else None,
              "brief": t.brief, "no_gate_reason": (t.no_gate_reason or "").strip() or None}
    now = time.time()
    title = (t.title or title_source.strip().splitlines()[0])[:80]
    auto = (effective["policy"].get("auto_approve") or {})
    pre_approved = agent in (auto.get("agents") or []) and bool(auto.get("full_mode"))
    if t.trusted_bypass and not pre_approved:
        raise HTTPException(403, f"policy doesn't let {agent} skip permission prompts here; turn on auto-approval "
                                 "for it on the Policies page (and the node must allow full mode)")
    if t.dry_run:
        # V5: every admission and placement check has run on the same values the real spawn would use. Nothing has
        # been written and no slot is taken; the task row and its launch are the only steps skipped.
        return dry_answer
    state = "awaiting_approval" if t.mode in task_state.NEEDS_APPROVAL and not pre_approved else "queued"
    waiting = decision["reason"] if decision["wait"] else queued_reason
    tools_at_launch = task_nodes.launch_tools(agent, effective["policy"], t.mode)
    extra = ({"tools": review_exec.get("tools"), "max_turns": review_exec.get("max_turns")} if review_exec else {})
    # Part G req 11 / Part H req 4: a controller lead is always a short-lived session.
    if kind == "lead":
        extra["max_turns"] = 30
    if t.continue_job:
        extra["continue_job"] = t.continue_job
    if agent == "opencode":  # per-task spend cap, enforced by the runner (A16)
        oc_entry = rules["models"].get(decision["key"]) or {}
        caps = [c for c in (oc_entry.get("max_cost_usd"), (oc_entry.get("max_cost_usd_by_kind") or {}).get(kind)) if c]
        if caps:  # a per-kind cap (map: 0.50) narrows the task cap (docs/SPEC-opencode-map.md M2)
            extra["max_cost_usd"] = min(caps)
        if kind == "map":
            extra["paths"] = list(t.paths)
    ids: list[str] = []
    for index, part in enumerate(parts):
        task_id = first_id if index == 0 else "t-" + secrets.token_hex(4)
        # Chunks of one split prompt share the given parent (a pipeline's build task); without one, the first
        # chunk is the parent of the rest.
        if index == 0:
            parent_id, link = t.parent_id, (t.link or "review") if t.parent_id and len(parts) > 1 else t.link
        else:
            parent_id, link = (t.parent_id, t.link or "review") if t.parent_id else (ids[0], "review")
        part_title = title if len(parts) == 1 else f"{title[:68]} (part {index + 1}/{len(parts)})"
        row = {
            "id": task_id, "parent_id": parent_id, "title": part_title, "agent": agent, "model": row_model,
            "engine": engine,
            "prompt": part, "mode": t.mode, "repo": t.repo, "worktree": int(t.worktree), "gate": t.gate,
            "node_id": node["id"], "state": state, "created_at": now, "updated_at": now,
            "instructions": effective["instructions"], "policy": json.dumps(effective["policy"]),
            "policy_hash": effective["hash"], "role": t.role, "error": waiting if state == "queued" else None,
            "skills": json.dumps(effective["skills"]), "trusted_bypass": int(t.trusted_bypass), "link": link,
            "hidden": int(link == "check"), "kind": kind, "effort": decision["effort"], "budget_override": override,
            "routed_from": decision["routed_from"], "budget_key": decision["key"],
            "budget_identity": decision["identity"], "prompt_bytes": len(part.encode()),
            "run_prompt_bytes": len(part.encode()),
            "prompt_stripped_bytes": clean["stripped_bytes"] if index == 0 else 0,
            "prompt_omitted": (json.dumps(clean["omitted"] + [f"long lines: {p}" for p in clean["long_lines"]])
                               if index == 0 else None),
            "review_of": t.review_of, "launch_extra": json.dumps(extra) if extra else None,
            "reviewed_commit": reviewed_commit,
            "budget_wait": decision["wait"] if state == "queued" else None,
            # Part G req 10: a new task held because every eligible account is near its live-usage limit waits for
            # the earliest reset instead of being retried on every poll.
            "not_before": decision.get("not_before") if state == "queued" else None,
            "approved_tools": json.dumps(tools_at_launch),
            "profile": slot["profile"] if slot else "fleet", "account_label": slot["label"] if slot else None,
            "account": account, "stage": t.stage, "independence": json.dumps(waiver) if waiver else None,
            "placement": json.dumps(placed),
            "link_reason": (t.link_reason or "requeue") if t.replaces and index == 0 else None,
            "work_item": work_item,
        }
        with db() as c:
            if index == 0 and checks["key"]:
                # C6.2: read again right before the insert, no await in between, so two concurrent spawns in this
                # process can't both pass. A refusal here rolls back with the transaction.
                duplicate = duplicate_of(c, checks["key"])
                if duplicate and not t.allow_duplicate:
                    raise _duplicate_refusal(duplicate)
                checks["duplicate"] = duplicate["id"] if duplicate else None
            c.execute(f"INSERT INTO tasks ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
            if decision_id and index == 0:
                try:  # attach the auto_pick decision to the task; never block creation
                    c.execute("UPDATE intel_decisions SET task_id=? WHERE id=?", (task_id, decision_id))
                except Exception:
                    pass
            if t.replaces and index == 0:
                resolution = json.dumps({"kind": "handed_off", "task_id": task_id, "link": "retry",
                                         "reason": row["link_reason"], "agent": agent, "model": model, "at": now})
                if c.execute("UPDATE tasks SET resolution=?, updated_at=? WHERE id=? AND resolution IS NULL",
                             (resolution, now, t.replaces)).rowcount != 1:
                    raise HTTPException(409, f"{t.replaces} was resolved meanwhile")  # rolls back the insert
            if checks["superseded"] and index == 0:
                if not task_state.mark_superseded(c, t.supersedes, task_id, part_title, now):
                    raise HTTPException(409, f"{t.supersedes} changed meanwhile and can no longer be superseded")
            if model:
                c.execute("UPDATE node_models SET state='ready',reason=NULL,updated_at=? WHERE node=? AND catalog_id IN "
                          "(SELECT id FROM model_catalog WHERE reference=?)",
                          (now, node["id"], model))
            for skill_id in dict.fromkeys(t.skills):
                c.execute("INSERT OR IGNORE INTO skill_bindings VALUES (?, 'task', ?)", (skill_id, task_id))
        ids.append(task_id)
        emit(task_id, f"task.{state}", {"title": part_title, "node": node["id"], "agent": agent, "mode": t.mode})
        if waiver:
            emit(task_id, "task.independence_waived", {"title": part_title, "kind": kind, "agent": agent,
                                                       "model": model, "reason": waiver["reason"]})
        if index == 0:
            if checks.get("duplicate"):
                import redaction  # local import, as check_independence does for its waiver reason
                reason = " ".join(redaction.redact(t.duplicate_reason or "", strict=True).split())
                emit(task_id, "task.duplicate_allowed", {"of": checks["duplicate"], "reason": reason})
            if checks["superseded"]:
                emit(t.supersedes, "task.resolved", {"title": checks["superseded"]["title"], "kind": "resolved_by",
                                                     "by_task": task_id})
            if allocated:
                emit(task_id, "task.allocated", {"title": part_title, "agent": agent, "model": model,
                                                 "label": slot["label"] if slot else None, "node": node["id"],
                                                 "kind": kind,
                                                 "reason": decision.get("reason") or "placed by rank_slots"})
            if (decision.get("routed_why") or "").startswith("owner override: "):
                budget.log_decision("override", decision["routed_why"], task_id=task_id, title=part_title,
                                    kind=kind, routed_why=decision["routed_why"], identity=decision["identity"])
            if decision["routed_from"]:
                why = decision.get("routed_why") or ""
                cause = "slot_full" if why.startswith("slot full: ") else ("draft" if why.startswith("draft kind") else "limit")
                budget.log_decision("rerouted", why or f"{decision['routed_from']} is limited; sent to {decision['identity']}",
                                    task_id=task_id, title=part_title, routed_from=decision["routed_from"],
                                    to=decision["identity"], kind=kind, cause=cause)
            if decision["wait"]:
                budget.log_decision("queued", decision["reason"], task_id=task_id, title=part_title,
                                    wait=decision["wait"], kind=kind, key=decision["key"])
            if large:
                emit(task_id, "budget.large_prompt", {"title": part_title, "bytes": len(part.encode()),
                                                      "max_kb": rules["prompt"]["max_kb"]})
        if state == "queued":
            async with task_state._locks[task_id]:
                await task_run.try_start(task_state.get_task(task_id))
    view = task_state.with_root(task_state.get_task(ids[0]))
    view["split"] = ids if len(ids) > 1 else []
    return view
