"""Task lineage helpers: why a task ended badly, how a failed attempt was dealt with, how to show it.

Everything here is a pure function over plain dicts (task rows and runner jobs), so the API, the
notifier and the tests share one definition. See docs/SPEC-task-lineage.md.
"""
import datetime
import json
import re
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

LINKS = ("retry", "resume", "review", "fix", "merge", "check")
# "stalled": the controller stopped a dead or idle run (docs/SPEC-stall-reroute.md 12.5, 12.6)
REASONS = ("limit", "gate_failed", "denied", "error", "interrupted", "cancelled", "stalled", "loop",
           "auth", "credit", "provider_error", "cost_cap", "project_config",  # opencode runs (docs/SPEC-opencode-builder.md A6)
           "start_refused")  # the runner refused to start the task (docs/SPEC-dashboard-fixes.md D3b)
OPENCODE_REASON_RE = re.compile(r"^opencode_(auth|credit|provider_error|cost_cap|project_config)\b")
RESOLUTION_KINDS = ("resolved_by", "dismissed", "done_elsewhere", "handed_off", "accepted_partial")
# Set by the controller during a limit handoff (docs/SPEC-limit-handoff.md 4.3): `handing_off` is the claim,
# `handed_off` the result. Neither can be overwritten by /resolve, and a handed-off task can't be resumed.
HANDOFF_KINDS = ("handing_off", "handed_off")
OUTCOME_KINDS = ("merged", "done", "abandoned")
FAILURE_STATES = {"failed", "blocked", "interrupted", "cancelled"}
RUNNING = {"queued": "Queued", "starting": "Starting", "working": "Working"}
# A successful attempt linked like this continues the work of the attempt it follows.
CHAIN_LINKS = {"retry", "resume", "fix"}
# A `review` task of these kinds only reads code; its finished state is not "ready to merge".
READ_ONLY_REVIEW_KINDS = ("review", "re_review", "final_review", "security_review", "audit", "check")
# Findings of merge_close's sweep, task id -> "merged" | "merged_unproven" | "no_branch". In memory only. The sweep
# replaces the whole dict (`lineage.MERGE_HINTS = hints`), so read it through the module at call time, never copy it.
MERGE_HINTS: dict[str, str] = {}
START_REFUSED_PREFIX = re.compile(r"^\s*could not start:\s*", re.IGNORECASE)
COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


def valid_commit(value) -> bool:
    return isinstance(value, str) and bool(COMMIT_RE.match(value))


def _json(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


TAIL = 4000  # runner results keep the end of the output, and a limit message is the last thing printed


def tail(text: str | None) -> str:
    return (text or "")[-TAIL:]


def is_limit_text(text: str | None) -> bool:
    """A usage-limit message from Claude ("You've hit your ... limit") or Codex, matched loosely."""
    low = (text or "").lower()
    return "limit" in low and bool(re.search(r"\breset|try again", low))


_PROVIDER_LIMIT_RE = re.compile(
    r"^\s*(?:error\s*[:\-]\s*)?(?:you(?:'|\u2019)ve hit your\b|you have hit your\b|claude(?: ai)? usage limit reached)",
    re.IGNORECASE)


def provider_limit(task: dict, job: dict | None = None) -> bool:
    """Whether a failed run hit the provider's own usage limit; this, not is_limit_text, drives enforcement.

    The run must have exited non-zero, and the provider's own message must open the text: Claude's result
    ("You've hit your 5-hour limit ... resets ...") or the Codex error line the runner captured (job.error).
    A report that merely talks about limits and reset times doesn't count."""
    job = job or {}
    code = job.get("exit_code") if job.get("exit_code") is not None else task.get("exit_code")
    if code in (0, None):
        return False
    for text in (job.get("result") or task.get("result"), job.get("error") or task.get("error")):
        head = (text or "").lstrip()
        if _PROVIDER_LIMIT_RE.match(head) and is_limit_text(tail(head)):
            return True
    return False


def failure_reason(task: dict, job: dict | None = None, state: str | None = None) -> str | None:
    """Why `task` ended badly (first match wins), or None when `state` is not a failure state.

    `task` is the stored row (gate_result may be JSON text); `job` is the runner job when we have one and
    wins over the row for result, exit code and gate.
    """
    state = state or task.get("state")
    if state not in FAILURE_STATES:
        return None
    job = job or {}
    if state == "cancelled":
        return "cancelled"
    if state == "interrupted":
        return "interrupted"
    if state == "blocked":
        return "denied"
    if task.get("failure_reason") == "loop":
        return "loop"  # set by the runner's loop cut (Part G 5)
    if task.get("failure_reason") == "start_refused":
        return "start_refused"  # written by the start path; the runner's text stays in `error`
    if task.get("failure_reason") == "stalled":
        # Only ever set explicitly by the stall stop (Part E 12.6); a resumed run clears it.
        return "stalled"
    found = OPENCODE_REASON_RE.match(str(job.get("error") or task.get("error") or ""))
    if found:
        return found.group(1)  # the runner classified an opencode failure; never read as a usage limit
    if is_limit_text(tail(job.get("result") or task.get("result"))) or is_limit_text(tail(task.get("error"))):
        return "limit"
    gate = job.get("gate") if job.get("gate") is not None else _json(task.get("gate_result"))
    gate_state = gate.get("state") if isinstance(gate, dict) else None
    # A gate that never ran ("skipped" or no result: the agent itself failed) is an error, not a gate failure.
    if task.get("gate") and gate_state not in (None, "passed", "skipped"):
        return "gate_failed"
    return "error"


_RESET_RE = re.compile(
    r"(?:resets?|try again)(?:\s+at)?\s+(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?\b(?:\s*\(([^)\n]+)\))?"
    r"|(?:resets?|try again)(?:\s+at)?\s+(\d{1,2}):(\d{2})()()", re.IGNORECASE)


# A reset that names a date: "resets Dec 7 at 9am (Zone)", "resets December 7, 9:30am", "resets Dec 7 at 09:00".
_DATED_RESET_RE = re.compile(
    r"(?:resets?|try again)(?:\s+on)?\s+([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?\s*(?:,|\bat\b)?\s*"
    r"(?:(\d{1,2})(?::(\d{2}))?\s*([ap])\.?m\.?\b|(\d{1,2}):(\d{2}))(?:\s*\(([^)\n]+)\))?", re.IGNORECASE)
_MONTHS = {name: number for number, name in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november",
     "december"), 1)}
_MONTH_ABBR = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _parse_dated_reset(text: str, after: float, local_tz: datetime.tzinfo | None) -> float | None:
    """The first dated reset in `text` as epoch seconds, in the year of `after` (next year if that is not after
    `after`); None if there is none or the date is impossible. Never cut by LIKELY_RESET_SECONDS."""
    for m in _DATED_RESET_RE.finditer(text):
        word = m.group(1).lower()
        month = next((n for name, n in _MONTHS.items() if word in (name, name[:3])), None)
        if month is None:
            continue
        if m.group(3):
            hour, minute = int(m.group(3)), int(m.group(4) or 0)
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if m.group(5).lower() == "p" else 0)
        else:
            hour, minute = int(m.group(6)), int(m.group(7))
        if hour > 23 or minute > 59:
            continue
        tz = local_tz or datetime.datetime.fromtimestamp(after).astimezone().tzinfo
        if m.group(8):
            try:
                tz = ZoneInfo(m.group(8).strip())
            except (ZoneInfoNotFoundError, ValueError, OSError):
                pass
        year, day = datetime.datetime.fromtimestamp(after, tz).year, int(m.group(2))
        try:
            moment = datetime.datetime(year, month, day, hour, minute, tzinfo=tz)
            if moment.timestamp() <= after:
                moment = datetime.datetime(year + 1, month, day, hour, minute, tzinfo=tz)
        except ValueError:
            return None  # an impossible date (Feb 30) is never guessed at
        return moment.timestamp()
    return None


def parse_reset(text: str | None, after: float, local_tz: datetime.tzinfo | None = None) -> float | None:
    """The time a limit message says it resets, as epoch seconds after `after`; None if it can't be read.

    A dated reset ("resets Dec 7 at 9am (Zone)") is that date, next year if it is not after `after`, and is never cut
    by the 5-hour rule. An undated one means today, or tomorrow when that is within LIKELY_RESET_SECONDS (5 h), else None.

    "resets 2:30pm (Africa/Johannesburg)" uses the named zone; without one the machine's (or `local_tz`).
    """
    if _DATED_RESET_RE.search(text or ""):
        return _parse_dated_reset(text or "", after, local_tz)
    for m in _RESET_RE.finditer(text or ""):
        hour_text, minute_text, meridiem, zone = (m.group(1), m.group(2), m.group(3), m.group(4)) if m.group(1) \
            else (m.group(5), m.group(6), None, None)
        hour, minute = int(hour_text), int(minute_text or 0)
        if meridiem:
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if meridiem.lower() == "p" else 0)
        elif hour > 23:
            continue
        if minute > 59:
            continue
        tz = local_tz or datetime.datetime.fromtimestamp(after).astimezone().tzinfo
        if zone:
            try:
                tz = ZoneInfo(zone.strip())
            except (ZoneInfoNotFoundError, ValueError, OSError):
                pass
        moment = datetime.datetime.fromtimestamp(after, tz).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if moment.timestamp() <= after:
            # Already passed today. It means tomorrow only when that is within a usage window ("resets 1am" seen at
            # 22:00); further off is unknown, never a false 22-hour limit ("1:47 PM" seen at 15:00). A task that
            # really is limited is found by the provider's own record (docs/SPEC-dashboard-truth.md 11).
            moment += datetime.timedelta(days=1)
            if moment.timestamp() - after > LIKELY_RESET_SECONDS:
                return None
        return moment.timestamp()
    return None


def clock(ts: float, tz: datetime.tzinfo | None = None, now: float | None = None) -> str:
    """12-hour clock time with its zone, e.g. "2:30 PM SAST"; the date is added when it is not today
    ("7 Dec 9:00 AM SAST"). `now` (default: the current time) decides what today is, in the same zone."""
    moment = datetime.datetime.fromtimestamp(ts, tz) if tz else datetime.datetime.fromtimestamp(ts).astimezone()
    today = (datetime.datetime.fromtimestamp(now, tz) if now is not None and tz
             else datetime.datetime.fromtimestamp(now).astimezone() if now is not None
             else datetime.datetime.now(moment.tzinfo))
    date = f"{moment.day} {_MONTH_ABBR[moment.month - 1]} " if moment.date() != today.date() else ""
    zone = f" {moment.tzname()}" if moment.tzname() else ""
    return f"{date}{moment.hour % 12 or 12}:{moment.minute:02d} {'AM' if moment.hour < 12 else 'PM'}{zone}"


LIKELY_RESET_SECONDS = 5 * 3600  # Claude's usage windows are 5 hours


def display_status(task: dict, tz: datetime.tzinfo | None = None, now: float | None = None,
                   merge_hint: str | None = None) -> dict:
    """{"tone", "label"} for a task row: what to show a person.

    `tz` only affects the reset clock time; `now` (default: the current time) decides whether a limit pause
    is still in the future, so the function stays pure and testable. `merge_hint` is the sweep's finding for this task
    (MERGE_HINTS); it only matters for `review` and `gate_failed` tasks that have no resolution.
    """
    now = time.time() if now is None else now
    state = task.get("state")
    if state in RUNNING:
        return {"tone": "running", "label": RUNNING[state]}
    if state == "awaiting_approval":
        return {"tone": "attention", "label": "Blocked: needs approval"}
    resolution = _json(task.get("resolution")) or {}
    kind = resolution.get("kind")
    # Rows 2-5 of the matrix (docs/SPEC-dashboard-truth.md 2.1): settled outcomes beat the raw state.
    if kind == "resolved_by":
        return {"tone": "muted", "label": f"Superseded by {resolution.get('task_id') or resolution.get('title') or 'a later attempt'}"}
    if kind == "done_elsewhere":
        commit = f" · {resolution['commit']}" if resolution.get("commit") else ""
        return {"tone": "resolved", "label": f"Done elsewhere{commit}"}
    if kind == "dismissed":
        return {"tone": "muted", "label": "Dismissed"}
    if kind == "handed_off":
        to = resolution.get("task_id") or resolution.get("model") or resolution.get("agent") or "another agent"
        return {"tone": "resolved", "label": f"Handed off → {to}"}
    if kind == "handing_off":
        return {"tone": "running", "label": "Handing off"}
    if kind == "accepted_partial":
        return {"tone": "resolved", "label": "Accepted as partial"}
    if state == "capped":
        return {"tone": "attention", "label": "Capped, needs a decision"}
    reason = task.get("failure_reason")
    if state == "blocked":
        return {"tone": "attention", "label": "Blocked: needs approval"}
    if state in ("failed", "interrupted"):
        if reason == "limit":
            resets = task.get("resets_at")
            if resets:
                if resets <= now:
                    return {"tone": "attention", "label": "Limit cleared: resume or hand off"}
                return {"tone": "paused", "label": f"Paused: limit, resets {clock(resets, tz, now)}"}
            ended = task.get("ended_at")
            if ended and now - ended > LIKELY_RESET_SECONDS:
                return {"tone": "attention", "label": "Limit cleared: resume or hand off"}
            return {"tone": "paused", "label": "Paused: usage limit"}
        if state == "interrupted" or reason == "interrupted":
            return {"tone": "attention", "label": "Interrupted"}
        if reason == "start_refused":
            first = START_REFUSED_PREFIX.sub("", str(task.get("error") or "")).strip().split("\n")[0].strip()[:80]
            return {"tone": "attention", "label": f"Could not start: {first}" if first else "Could not start"}
        if reason == "gate_failed" and merge_hint == "merged":
            return {"tone": "attention", "label": "Merged after failure: check"}
        label = {"gate_failed": "Failed: gate", "error": "Failed: error", "denied": "Failed: denied",
                 "stalled": "Failed: stalled", "loop": "Failed: loop",
                 "auth": "Failed: Zen sign-in", "credit": "Failed: Zen credit", "provider_error": "Failed: provider",
                 "cost_cap": "Failed: cost cap", "project_config": "Failed: repo has OpenCode config"}.get(reason, "Failed")
        return {"tone": "attention", "label": label}
    if state == "review":
        if task.get("kind") in READ_ONLY_REVIEW_KINDS or task.get("review_of"):
            return {"tone": "resolved", "label": "Review finished"}
        if merge_hint == "merged_unproven":
            return {"tone": "attention", "label": "Merged? check"}
        if merge_hint == "no_branch":
            return {"tone": "attention", "label": "Branch gone: check"}
        return {"tone": "ok", "label": "Ready for review"}
    if state == "done":
        return {"tone": "ok", "label": "Done"}
    if state == "cancelled":
        return {"tone": "muted", "label": "Cancelled"}
    return {"tone": "muted", "label": str(state or "Unknown")}


def resolution_targets(success: dict, items: dict[str, dict]) -> list[str]:
    """Ids of earlier attempts in the same work item that `success` resolves.

    `items` is every task of the work item keyed by id. A failed/interrupted/blocked attempt with no
    resolution is resolved when it has the same non-empty link as `success` (the same kind of step), or when
    it sits on `success`'s retry/resume/fix chain (parent, grandparent, ... while the links stay in that set).
    A failed review is never resolved by a successful build, nor the other way round.
    """
    chain: set[str] = set()
    current = success
    while current.get("link") in CHAIN_LINKS and current.get("parent_id") in items and current["parent_id"] not in chain:
        current = items[current["parent_id"]]
        chain.add(current["id"])
    out = []
    for item in items.values():
        if item["id"] == success["id"] or item.get("state") not in ("failed", "interrupted", "blocked", "capped"):
            continue
        if _json(item.get("resolution")):
            continue
        if item["id"] in chain or (success.get("link") and item.get("link") == success["link"]):
            out.append(item["id"])
    return out


def now() -> float:
    return time.time()
