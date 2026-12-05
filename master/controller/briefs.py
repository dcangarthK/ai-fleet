"""Typed task briefs and their deterministic prompt rendering."""
import re
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any


CONTEXT_REF_RE = re.compile(r"^[^\s:][^:\n]*:\d+$")
BUILD_KINDS = {"build", "fix", "test"}
REVIEW_KINDS = {"review", "re_review", "final_review", "security_review", "audit"}


def _single_line(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"brief.{name} must be a non-empty string")
    if "\n" in value or "\r" in value:
        raise ValueError(f"brief.{name} must be a single line")
    return value.strip()


def _strings(value: Any, name: str, *, required: bool = False) -> list[str]:
    if not isinstance(value, list) or (required and not value):
        raise ValueError(f"brief.{name} must be a non-empty list")
    return [_single_line(item, f"{name} item") for item in value]


def _safe_path(path: str) -> str:
    segments = path.replace("\\", "/").split("/")
    if PurePosixPath(path).is_absolute() or PureWindowsPath(path).is_absolute() or ".." in segments or ".git" in segments:
        raise ValueError("brief.files_allowed must not contain absolute paths, .. segments, or .git paths")
    return path


def validate(value: Any, kind: str) -> dict:
    """Return a normalized brief, rejecting ambiguous structured input."""
    if not isinstance(value, dict):
        raise ValueError("brief must be an object")
    allowed = {"goal", "files_allowed", "acceptance", "context_refs", "done_when", "gate"}
    unknown = set(value) - allowed
    if unknown:
        raise ValueError(f"brief has unknown field(s): {', '.join(sorted(unknown))}")
    if "goal" not in value:
        raise ValueError("brief.goal is required")
    goal = _single_line(value["goal"], "goal")
    files = [_safe_path(path) for path in _strings(value.get("files_allowed", []), "files_allowed", required=kind in BUILD_KINDS)]
    acceptance = _strings(value.get("acceptance"), "acceptance", required=True)
    refs = _strings(value.get("context_refs", []), "context_refs")
    if any(not CONTEXT_REF_RE.fullmatch(ref) for ref in refs):
        raise ValueError("brief.context_refs must use file:line references")
    done_when = _single_line(value["done_when"], "done_when") if value.get("done_when") is not None else None
    gate = _single_line(value["gate"], "gate") if "gate" in value else None
    return {"goal": goal, "files_allowed": files, "acceptance": acceptance,
            "context_refs": refs, "done_when": done_when, "gate": gate}


CONTRACT_BLOCK_BYTES = 1024
_FIELD_CAP = 250  # chars of one comma-separated list (sources, exclusions) in the block
_FIELD_BYTES = 300  # UTF-8 bytes of one free-text field in the block before the budget shrinks it


def _line(text: object) -> str:
    return " ".join(str(text).split())


def _joined(values: object) -> str:
    text = ", ".join(_line(v) for v in values) if isinstance(values, list) else ""
    return text if len(text) <= _FIELD_CAP else text[:_FIELD_CAP - 1] + "…"


def _target_branch(view: dict, repo: str | None) -> str:
    repos = [r for r in view.get("repos") or [] if isinstance(r, dict)]
    if repo is not None:
        repos = [r for r in repos if r.get("repo") == repo.rstrip("/")]
    elif len(repos) != 1:
        repos = []
    return str(repos[0].get("target_branch") or "") if repos else ""


def contract_block(view: dict, repo: str | None = None) -> str:
    """The work-item block prepended to a task prompt (docs/SPEC-controller-intelligence.md C5). Pure: it renders the
    `leader.contract_view` dict it is given and touches no database. At most 1,024 bytes: the oldest decisions go
    first and a last line says how many. `repo` picks the target branch; with one listed repo it is that one.
    An empty string when there is nothing to say (no goal, branch, decisions, sources or exclusions)."""
    work_item = _line(view.get("work_item") or "")
    goal, branch = _line(view.get("goal") or ""), _target_branch(view, repo)
    sources, excluded = _joined(view.get("sources_of_truth")), _joined(view.get("excluded"))
    decisions = [d for d in view.get("decisions") or [] if isinstance(d, dict)]
    if not (goal or branch or decisions or sources or excluded):
        return ""
    def build(kept: list[dict], cap: int) -> str:
        """Render with every free-text field cut to `cap` UTF-8 bytes; the trailer line is always kept."""
        head = [f"Work item: {_clip(work_item, cap)}"]  # the trailer keeps the full id so get_plan still works
        if goal:
            head.append(f"Goal: {_clip(goal, cap)}")
        if branch:
            head.append(f"Target branch: {_clip(branch, cap)}")
        lines = head
        if kept:
            lines = lines + ["Decisions in force:"] + [f"- {_clip(_line(d.get('text')), cap)} (d{d.get('id')})" for d in kept]
        if sources:
            lines.append(f"Read first: {_clip(sources, cap)}")
        if excluded:
            lines.append(f"Do not touch: {_clip(excluded, cap)}")
        if len(kept) < len(decisions):
            lines.append(f'(+{len(decisions) - len(kept)} older decisions: get_plan("{work_item}"))')
        return "\n".join(lines)

    def fits(kept: list[dict], cap: int) -> bool:
        return len(build(kept, cap).encode()) <= CONTRACT_BLOCK_BYTES

    kept = list(decisions)
    while kept and not fits(kept, _FIELD_BYTES):
        kept = kept[1:]
    cap = _FIELD_BYTES
    while cap > 0 and not fits(kept, cap):
        cap //= 2
    return build(kept, cap)


def _clip(text: str, limit: int) -> str:
    """`text` cut to at most `limit` UTF-8 bytes on a character boundary, with a trailing ellipsis when cut."""
    raw = text.encode()
    if len(raw) <= limit:
        return text
    if limit < 4:
        return raw[:limit].decode("utf-8", "ignore")
    return raw[:limit - 3].decode("utf-8", "ignore") + "…"


def render(value: dict, kind: str) -> str:
    """Render a bounded brief using the batch skill's Build or fix / Review structure."""
    label = "Review" if kind in REVIEW_KINDS else "Build or fix"
    parts = [f"# {label}", "", f"Goal: {value['goal']}"]
    if value["files_allowed"]:
        parts += ["", "Files allowed:", *[f"- {path}" for path in value["files_allowed"]]]
    parts += ["", "Acceptance:", *[f"- {item}" for item in value["acceptance"]]]
    if value["context_refs"]:
        parts += ["", "Context references:", *[f"- {ref}" for ref in value["context_refs"]]]
    if value["done_when"]:
        parts += ["", f"Done when: {value['done_when']}"]
    if value["gate"]:
        parts += ["", f"Gate: {value['gate']}"]
    return "\n".join(parts)
