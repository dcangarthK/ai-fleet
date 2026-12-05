#!/usr/bin/env python3
"""Project hooks that keep orchestrator sessions and merges safely scoped.

All unexpected failures deliberately fail open.  A hook must never prevent work
because its local state or the fleet controller is unavailable.
"""
import contextlib
import fcntl
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import urlopen


CLAIM_TTL_SECONDS = 30 * 60
HOOK_DEADLINE_SECONDS = 1.8
TASK_URL = "http://127.0.0.1:8700/api/tasks/"
BRANCH_RE = re.compile(r"^(?:refs/heads/)?(fleet/(t-[A-Za-z0-9-]+))$")
FALLBACK_RE = re.compile(r"\bmerge\b.*?(fleet/(t-[A-Za-z0-9-]+))")
CHAIN_RE = re.compile(r"&&|\|\||[;|\n]")
GIT_OPTS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
WAIVER_RE = re.compile(r"(?:^|\s)FLEET_GATE_WAIVER=(?:\"([^\"]{1,500})\"|'([^']{1,500})'|([^\s]{1,500}))")


def fleet_dir() -> Path:
    return Path(os.environ.get("HOME", "")) / ".ai-fleet"


def state_path() -> Path:
    return fleet_dir() / "orchestrator-sessions.json"


LOCK_TIMEOUT_SECONDS = 1.5


class LockTimeout(Exception):
    pass


def acquire_lock(timeout: float = LOCK_TIMEOUT_SECONDS):
    """Exclusive flock on the state lock file; polls non-blocking so a stuck holder cannot hang the hook."""
    directory = fleet_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle = open(directory / "orchestrator-sessions.lock", "a+")
    deadline = time.monotonic() + timeout
    while True:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError:
            if time.monotonic() >= deadline:
                handle.close()
                raise LockTimeout("state lock busy")
            time.sleep(0.02)


@contextlib.contextmanager
def state_lock():
    """Yield True with the state lock held, or False (fail open, logged) when it cannot be taken."""
    try:
        handle = acquire_lock()
    except (OSError, LockTimeout) as exc:
        log(f"fail open: lock unavailable: {exc}")
        yield False
        return
    try:
        yield True
    finally:
        handle.close()


def log(message: str) -> None:
    try:
        directory = fleet_dir()
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (directory / "orchestrator-guard.log").open("a", encoding="utf-8") as handle:
            handle.write(f"{int(time.time())} {message[:1000]}\n")
    except OSError:
        pass


def load_state() -> dict:
    try:
        value = json.loads(state_path().read_text(encoding="utf-8"))
        return value if isinstance(value, dict) and isinstance(value.get("sessions"), dict) else {"sessions": {}}
    except (OSError, ValueError, TypeError):
        return {"sessions": {}}


def save_state(state: dict) -> None:
    directory = fleet_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="orchestrator-sessions-", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(state, handle, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, state_path())
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def session_id(payload: dict) -> str | None:
    value = payload.get("session_id")
    return value if isinstance(value, str) and 1 <= len(value) <= 200 else None


def normalize_repo(value) -> str | None:
    if not isinstance(value, str) or not value or len(value) > 4096:
        return None
    return os.path.realpath(value)


def live_claimant(state: dict, repo: str, current: str, now: float) -> str | None:
    for other_id, record in state["sessions"].items():
        if other_id == current or not isinstance(record, dict):
            continue
        if record.get("repo") == repo and isinstance(record.get("last_seen"), (int, float)) \
                and now - record["last_seen"] < CLAIM_TTL_SECONDS:
            return other_id
    return None


def message(text: str, code: int = 0, *, context_event: str | None = None) -> int:
    if context_event:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": context_event, "additionalContext": text}}))
    else:
        print(text, file=sys.stderr if code else sys.stdout)
    return code


def refresh(state: dict, sid: str, now: float) -> dict:
    record = state["sessions"].get(sid)
    if not isinstance(record, dict):
        record = {}
        state["sessions"][sid] = record
    record["last_seen"] = now
    return record


def handle_compaction(payload: dict, state: dict, sid: str, now: float) -> int:
    if payload.get("source") != "compact":
        refresh(state, sid, now)
        save_state(state)
        return 0
    record = refresh(state, sid, now)
    record["compactions"] = int(record.get("compactions", 0)) + 1
    save_state(state)
    if record["compactions"] > 2:
        return message("this session has compacted twice; put_plan, then start a fresh session", 2)
    if record["compactions"] >= 2:
        return message("put_plan and hand off to a fresh session before more spawns", context_event="SessionStart")
    return 0


def handle_spawn(payload: dict, state: dict, sid: str, now: float) -> int:
    tool_input = payload.get("tool_input")
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    item = tool_input.get("work_item")
    if not isinstance(item, str) or not item.strip():
        return message("name work_item", 2)
    item = item.strip()
    record = refresh(state, sid, now)
    existing = record.get("work_item")
    if isinstance(existing, str) and existing != item:
        return message(f"this session already drives {existing}; put_plan, then start a fresh session for {item}", 2)
    if int(record.get("compactions", 0)) >= 2:
        return message(f"this session already drives {existing or item}; put_plan, then start a fresh session for {item}", 2)
    repo = normalize_repo(tool_input.get("repo"))
    if repo:
        claimant = live_claimant(state, repo, sid, now)
        if claimant:
            return message(f"repo {repo} is claimed by session {claimant}", 2)
        record["repo"] = repo
    record["work_item"] = item
    save_state(state)
    return 0


def waiver(command: str) -> str | None:
    found = WAIVER_RE.search(command)
    return next((part for part in found.groups() if part is not None), None) if found else None


def _merge_in_tokens(tokens: list[str]) -> tuple[str, str] | None:
    for start, token in enumerate(tokens):
        if os.path.basename(token) != "git":
            continue
        index = start + 1
        while index < len(tokens) and tokens[index].startswith("-"):
            index += 2 if tokens[index] in GIT_OPTS_WITH_VALUE else 1
        if index < len(tokens) and tokens[index] == "merge":
            for argument in tokens[index + 1:]:
                found = BRANCH_RE.match(argument)
                if found:
                    return found.group(1), found.group(2)
    return None


def merge_task(command: str) -> tuple[str, str] | None:
    try:
        for segment in CHAIN_RE.split(command):
            found = _merge_in_tokens(shlex.split(segment))
            if found:
                return found
        return None
    except ValueError:  # Unparseable: fail closed into the checks.
        found = FALLBACK_RE.search(command)
        return (found.group(1), found.group(2)) if found else None


def read_task(task_id: str) -> dict:
    with urlopen(TASK_URL + quote(task_id, safe=""), timeout=1.0) as response:
        value = json.loads(response.read().decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("controller task response is not an object")
    return value


def gate_state(task: dict) -> str | None:
    gate = task.get("gate_result") or task.get("gate")
    return gate.get("state") if isinstance(gate, dict) and isinstance(gate.get("state"), str) else None


def branch_behind(repo: str | None, branch: str) -> bool:
    if not repo:
        return False
    try:
        result = subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", "HEAD", branch],
                                capture_output=True, timeout=0.4)
        return result.returncode == 1
    except (OSError, subprocess.SubprocessError):
        return False


def branch_head(repo: str | None, branch: str) -> str | None:
    if not repo:
        return None
    try:
        result = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", branch],
                                capture_output=True, text=True, timeout=0.4)
        return result.stdout.strip() if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def gate_commit(task: dict) -> str | None:
    gate = task.get("gate_result") or task.get("gate")
    if not isinstance(gate, dict):
        return None
    for key in ("commit", "head", "head_sha", "sha"):
        value = gate.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def record_waiver(task_id: str, reason: str) -> None:
    directory = fleet_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "merge-waivers.log").open("a", encoding="utf-8") as handle:
        handle.write(f"{int(time.time())} {task_id} {reason}\n")


def handle_merge(payload: dict, sid: str) -> int:
    tool_input = payload.get("tool_input")
    command = (tool_input or {}).get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return 0
    target = merge_task(command)
    if not target:
        return 0
    branch, task_id = target
    repo = normalize_repo(payload.get("cwd"))
    with state_lock() as locked:  # Claim check and refresh only; no HTTP or git while held.
        if not locked:
            return 0
        state, now = load_state(), time.time()
        record = refresh(state, sid, now)
        if repo:
            claimant = live_claimant(state, repo, sid, now)
            if claimant:
                return message(f"repo {repo} is claimed by session {claimant}", 2)
            if record.get("repo") == repo:
                save_state(state)
    reason = waiver(command)
    if reason:
        record_waiver(task_id, reason)
        return message("gate waiver recorded")
    try:
        task = read_task(task_id)
    except (OSError, URLError, ValueError, json.JSONDecodeError) as exc:
        log(f"controller unavailable for {task_id}: {exc}")
        return message("controller unavailable; allowing merge", context_event="PreToolUse")
    if gate_state(task) != "passed":
        return message(f"gate did not pass for {task_id}", 2)
    task_branch = task.get("branch") if isinstance(task.get("branch"), str) else branch
    ran_on, head = gate_commit(task), branch_head(repo, task_branch)
    if ran_on and head and ran_on != head:
        return message(f"gate ran on a commit other than {task_branch}'s head", 2)
    if not ran_on:
        return message(f"gate commit unknown for {task_id} (gate ran before the runner recorded commits): "
                       f're-run the gate, or set FLEET_GATE_WAIVER="<reason>"', 2)
    notes = []
    if branch_behind(repo, task_branch):
        notes.append("branch is behind main: run the gate on the merged tree before the next merge")
    if notes:
        return message("; ".join(notes), context_event="PreToolUse")
    return 0


def main(_argv: list[str]) -> int:
    started = time.monotonic()
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            return 0
        sid = session_id(payload)
        if not sid:
            return 0
        return dispatch(payload, sid)
    except Exception as exc:  # Hooks must never block work on their own faults.
        log(f"fail open: {exc}")
        return 0
    finally:
        if time.monotonic() - started > HOOK_DEADLINE_SECONDS:
            log("hook exceeded its time budget")


def dispatch(payload: dict, sid: str) -> int:
    """Route the event. The state lock is held only around load/check/update/save, never across I/O calls."""
    if payload.get("tool_name") == "Bash":
        return handle_merge(payload, sid)  # Takes the lock itself, for the claim only.
    with state_lock() as locked:
        if not locked:
            return 0
        state, now = load_state(), time.time()
        if payload.get("source") == "compact" or payload.get("hook_event_name") == "SessionStart":
            return handle_compaction(payload, state, sid, now)
        if payload.get("tool_name") == "mcp__local-llm__spawn_task":
            return handle_spawn(payload, state, sid, now)
        refresh(state, sid, now)
        save_state(state)
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
