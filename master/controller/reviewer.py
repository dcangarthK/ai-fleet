"""Reviewer selection policy.  This module only reads budget state and task lineage."""
from fastapi import HTTPException

import budget
from store import db


CODEX_MODEL = "gpt-5.6-terra"
CLAUDE_MODELS = ("claude-sonnet-5-5", "claude-fable-5-2", "claude-opus-5-5", "claude-haiku-5-5")


def _limited(status: dict, rules: dict, agent: str, model: str) -> bool:
    key = budget.match_key(rules, agent, model)
    if key is None:
        return True
    row = next((item for item in status.get("models", []) if item.get("key") == key), {})
    return row.get("state") == "limited" or bool(row.get("limited_until"))


def _profile_for(status: dict, rules: dict, model: str, kind: str) -> str | None:
    """The runner profile to review `model` on, or None when it can't run a review now. A model whose rule lists
    `accounts` (Fable) runs only on the first listed account that is up, so its profile is that account's."""
    key = budget.match_key(rules, "claude", model)
    entry = rules["models"].get(key) or {}
    listed = entry.get("accounts")
    if not listed and "fable" not in model:
        return "fleet"  # every other model runs on the fleet profile, as before
    if budget.model_guard("claude", model, kind, None, rules) or not budget.kind_allowed(entry, kind):
        return None
    row = next((item for item in status.get("models", []) if item.get("key") == key), {})
    up = {a["account"] for a in row.get("accounts") or [] if a.get("state") == "ok" and a.get("account") in listed}
    import task_nodes  # lazy: tasks imports this module
    # The account key uses the owner's label when there is one, so take the profile id from the slot itself.
    slot = next((s for s in task_nodes.placement("claude", None) if s["account"] in up), None)
    return slot["profile"] if slot else None


def _excluded_by_builder(rules: dict, builder: dict, agent: str, model: str) -> bool:
    if builder["agent"] != agent:
        return False
    builder_key = budget.match_key(rules, agent, builder["model"])
    candidate_key = budget.match_key(rules, agent, model)
    # An absent or generic Claude identity cannot prove model independence, so no Claude reviewer is safe.
    if builder["model"] is None or builder_key is None or builder_key == f"{agent}:*":
        return True
    return builder_key == candidate_key


def propose(task_id: str) -> dict:
    """Choose an independent paid reviewer. Fable is a candidate only on the accounts its rule lists."""
    with db() as c:
        task = c.execute("SELECT id, kind, agent, model, parent_id, review_of FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not task:
            raise HTTPException(404, f"unknown task {task_id}")
        builder, seen = task, {task["id"]}
        while builder["kind"] in budget.REVIEW_KINDS:
            previous_id = builder["review_of"] or builder["parent_id"]
            if not previous_id or previous_id in seen:
                break
            previous = c.execute("SELECT id, kind, agent, model, parent_id, review_of FROM tasks WHERE id=?", (previous_id,)).fetchone()
            if not previous:
                break
            builder, seen = previous, seen | {previous_id}
    status = budget.status()
    rules = budget.current_rules()
    kind = task["kind"]
    if kind in {"final_review", "security_review"} and not _excluded_by_builder(rules, builder, "codex", CODEX_MODEL) and not _limited(status, rules, "codex", CODEX_MODEL):
        return {"agent": "codex", "model": CODEX_MODEL, "profile": "fleet",
                "reason": "Codex has live headroom for final/security review and is independent of the builder"}
    for model in CLAUDE_MODELS:
        if _excluded_by_builder(rules, builder, "claude", model) or _limited(status, rules, "claude", model):
            continue
        profile = _profile_for(status, rules, model, kind)
        if profile is None:
            continue
        return {"agent": "claude", "model": model, "profile": profile,
                "reason": "Claude reviewer has live headroom and differs from the builder"}
    raise HTTPException(409, "no independent reviewer has live budget headroom")
