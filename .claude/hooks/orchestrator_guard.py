#!/usr/bin/env python3
"""Project hooks that keep orchestrator sessions and merges safely scoped.

Legacy session and merge coordination fails open for local hook faults.  V2
builder-worktree protection fails closed when its controller check is unavailable.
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
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import urlopen


CLAIM_TTL_SECONDS = 30 * 60
MERGE_LEASE_SECONDS = 5 * 60
HOOK_DEADLINE_SECONDS = 1.8
TASK_URL = "http://127.0.0.1:8700/api/tasks/"
TASKS_URL = "http://127.0.0.1:8700/api/tasks"
PLAN_URL = "http://127.0.0.1:8700/api/plan/"
BRANCH_RE = re.compile(r"^(?:refs/heads/)?(fleet/(t-[A-Za-z0-9-]+))$")
FALLBACK_RE = re.compile(r"\bgit\b(?:(?!\bmerge-base\b).)*?\bmerge\b(?!-base).*?(fleet/(t-[A-Za-z0-9-]+))")
CHAIN_RE = re.compile(r"&&|\|\||[;|\n]")
QUOTED_SPAN_RE = re.compile(r"'[^']*'|\"[^\"]*\"")
SHELL_COMMENT_RE = re.compile(r"(?:^|\s)#[^\n]*")
UNPARSED_MERGE_WORD_RE = re.compile(r"(?<![\w-])merge(?![\w-])")
FLEET_REF_RE = re.compile(r"\bfleet/(t-[A-Za-z0-9-]+)\b")
WRAPPER_MAX_DEPTH = 3
READ_ONLY_COMMANDS = {"echo", "printf", "grep", "rg", "cat", "ls", "gh"}
READ_ONLY_GIT_SUBCOMMANDS = {"log", "branch", "show", "diff", "status", "rev-parse", "merge-base"}
GIT_OPTS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
RELEASE_RE = re.compile(r"(?:^|\s)FLEET_CLAIM_RELEASE=(?:\"([^\"]{1,500})\"|'([^']{1,500})'|([^\s]{1,500}))")
TASK_ID_RE = re.compile(r"t-[A-Za-z0-9-]+$")
WORKTREE_PATH_RE = re.compile(r"(?P<path>(?:\$HOME|~|/[^\s;&|()'\"`]+)?/\.ai-fleet/worktrees/t-[A-Za-z0-9-]+)")


def clock() -> float:
    """Dependency seam for deterministic hook decisions."""
    return time.time()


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
            handle.write(f"{int(clock())} {message[:1000]}\n")
    except OSError:
        pass


def load_state() -> dict:
    try:
        value = json.loads(state_path().read_text(encoding="utf-8"))
        if not isinstance(value, dict) or not isinstance(value.get("sessions"), dict):
            return {"sessions": {}, "items": {}, "repos": {}}
        value.setdefault("items", {})
        value.setdefault("repos", {})
        if not isinstance(value["items"], dict):
            value["items"] = {}
        if not isinstance(value["repos"], dict):
            value["repos"] = {}
        return value
    except (OSError, ValueError, TypeError):
        return {"sessions": {}, "items": {}, "repos": {}}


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


def builder_worktree(path, cwd: str | None = None) -> tuple[str, str] | None:
    """Return the task id and normalized path when path is inside a builder worktree."""
    if not isinstance(path, str) or not path or len(path) > 4096:
        return None
    expanded = os.path.expandvars(os.path.expanduser(path))
    if not os.path.isabs(expanded):
        expanded = os.path.join(cwd or "", expanded)
    root = os.path.realpath(str(fleet_dir() / "worktrees"))
    target = os.path.realpath(expanded)
    root_key, target_key = os.path.normcase(root).casefold(), os.path.normcase(target).casefold()
    if os.path.commonpath((root_key, target_key)) != root_key:
        return None
    relative = target[len(root):].lstrip(os.sep).split(os.sep)
    task_id = relative[0].casefold() if relative else ""
    return (task_id, target) if TASK_ID_RE.fullmatch(task_id) else None


def shell_segments(command: str) -> list[list[str]]:
    """Split shell input on unquoted command separators without running it."""
    lexer = shlex.shlex(command.replace("(", " ").replace(")", " "), posix=True, punctuation_chars=";&|")
    lexer.whitespace_split, lexer.commenters = True, ""
    segments, current = [], []
    for token in lexer:
        if token and all(character in ";&|" for character in token):
            if current:
                segments.append(current)
                current = []
        else:
            current.append(token)
    if current:
        segments.append(current)
    return segments


def git_operations(command: str, cwd: str | None) -> list[tuple[str, list[str], str | None]]:
    """Extract bounded shell-wrapped git subcommands and their working directories."""
    return _git_operations(command, cwd, 0)


def _git_operations(command: str, cwd: str | None, depth: int) -> list[tuple[str, list[str], str | None]]:
    operations = []
    if depth > 3:
        return operations
    try:
        current_dir = cwd
        for tokens in shell_segments(command):
            if len(tokens) > 1 and tokens[0] in {"cd", "pushd"}:
                directory = os.path.expandvars(os.path.expanduser(tokens[1]))
                current_dir = directory if os.path.isabs(directory) else os.path.join(current_dir or "", directory)
                continue
            if tokens and tokens[0] in {"sh", "bash", "zsh"}:
                command_index = next((index + 1 for index, token in enumerate(tokens[1:], 1)
                                      if token.startswith("-") and "c" in token), None)
                if command_index is not None and command_index < len(tokens):
                    operations.extend(_git_operations(tokens[command_index], current_dir, depth + 1))
                    continue
            if tokens and tokens[0] == "eval":
                operations.extend(_git_operations(" ".join(tokens[1:]), current_dir, depth + 1))
                continue
            if tokens and tokens[0] == "rm":
                target = next((argument for argument in tokens[1:] if not argument.startswith("-")), current_dir)
                expanded = os.path.expandvars(os.path.expanduser(target))
                target_path = expanded if os.path.isabs(expanded) else os.path.join(current_dir or "", expanded)
                operations.append(("rm", [], target_path if builder_worktree(target_path) else current_dir))
                continue
            for start, token in enumerate(tokens):
                if os.path.basename(token) != "git":
                    continue
                index, workdir, git_dir, env_worktree = start + 1, current_dir, None, None
                for assignment in tokens[:start]:
                    if assignment.startswith("GIT_WORK_TREE="):
                        env_worktree = assignment.split("=", 1)[1]
                    elif assignment.startswith("GIT_DIR="):
                        git_dir = assignment.split("=", 1)[1]
                while index < len(tokens) and tokens[index].startswith("-"):
                    option = tokens[index]
                    value = None
                    if option in GIT_OPTS_WITH_VALUE and index + 1 < len(tokens):
                        value = tokens[index + 1]
                        index += 2
                    elif option.startswith("-C") and len(option) > 2:
                        value, option, index = option[2:], "-C", index + 1
                    elif option.startswith("--work-tree="):
                        value, option, index = option.split("=", 1)[1], "--work-tree", index + 1
                    elif option.startswith("--git-dir="):
                        value, option, index = option.split("=", 1)[1], "--git-dir", index + 1
                    else:
                        index += 1
                    if value is not None and option in {"-C", "--work-tree", "--git-dir"}:
                        expanded = os.path.expandvars(os.path.expanduser(value))
                        candidate = expanded if os.path.isabs(expanded) else os.path.join(workdir or "", expanded)
                        if option == "--git-dir":
                            git_dir = candidate
                        else:
                            workdir = candidate
                if index < len(tokens):
                    if env_worktree:
                        expanded = os.path.expandvars(os.path.expanduser(env_worktree))
                        workdir = expanded if os.path.isabs(expanded) else os.path.join(current_dir or "", expanded)
                    elif isinstance(git_dir, str):
                        expanded = os.path.expandvars(os.path.expanduser(git_dir))
                        git_dir = expanded if os.path.isabs(expanded) else os.path.join(workdir or "", expanded)
                    operations.append((tokens[index], tokens[index + 1:], workdir if builder_worktree(workdir) else git_dir or workdir))
    except ValueError:
        return []
    return operations


def is_state_moving_stash(arguments: list[str]) -> bool:
    """Allow only inspection or restoration stash forms outside builder worktrees."""
    return not arguments or arguments[0] not in {"list", "show", "pop", "apply", "branch"}


def refuse_owner_stash(payload: dict) -> int | None:
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return None
    for subcommand, arguments, workdir in git_operations(command, payload.get("cwd")):
        if subcommand == "stash" and is_state_moving_stash(arguments) and not builder_worktree(workdir):
            return message("refusing git stash outside a builder worktree: commit to a branch or use a worktree; "
                           "the owner's edits are not moved", 2)
    return None


def is_protected_git_operation(subcommand: str, arguments: list[str]) -> bool:
    return subcommand in {"add", "am", "cherry-pick", "checkout", "clean", "commit", "merge", "rebase",
                          "reset", "restore", "switch", "stash", "apply", "pull", "rm"}


def unparsed_builder_target(command: str, cwd: str | None) -> tuple[str, str] | None:
    """Fail closed for malformed shell text that names a builder worktree and git state operation."""
    if "git" not in command or not any(operation in command for operation in
                                        ("add", "am", "apply", "checkout", "clean", "commit", "merge", "pull",
                                         "rebase", "reset", "restore", "stash", "switch")):
        return None
    found = WORKTREE_PATH_RE.search(command)
    return builder_worktree(found.group("path"), cwd) if found else None


def owner_edit_target(payload: dict) -> tuple[str, str] | None:
    """Find the live builder worktree targeted by a protected owner operation."""
    tool_name = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    if tool_name in {"Write", "Edit"}:
        return builder_worktree(tool_input.get("file_path"), payload.get("cwd"))
    if tool_name != "Bash":
        return None
    command = tool_input.get("command")
    if not isinstance(command, str):
        return None
    for subcommand, arguments, workdir in git_operations(command, payload.get("cwd")):
        if is_protected_git_operation(subcommand, arguments):
            target = builder_worktree(workdir, payload.get("cwd"))
            if target:
                return target
    return unparsed_builder_target(command, payload.get("cwd"))


def refuse_live_builder_edit(payload: dict) -> int | None:
    target = owner_edit_target(payload)
    if not target:
        return None
    task_id, _path = target
    session_target = builder_worktree(payload.get("cwd"))
    if session_target and session_target[0] == task_id:
        return None
    try:
        task = read_task(task_id)
    except (OSError, URLError, ValueError, json.JSONDecodeError) as exc:
        log(f"controller unavailable while checking builder worktree {task_id}: {exc}")
        return message(f"cannot verify builder worktree {task_id}; refusing owner edit", 2)
    if task.get("state") in {"starting", "working", "queued"}:
        return message(f"builder worktree {task_id} is {task['state']}; do not edit it", 2)
    return None


def item_key(repo: str, item: str) -> str:
    return f"{repo}\n{item}"


def item_claimant(state: dict, repo: str, item: str) -> tuple[str, dict, dict] | None:
    """Return the current item claim, accepting a pre-item-state record on upgrade."""
    claim = state["items"].get(item_key(repo, item))
    if isinstance(claim, dict):
        if isinstance(claim.get("session"), str):
            record = state["sessions"].get(claim["session"])
            if isinstance(record, dict):
                return claim["session"], record, claim
        return None
    for candidate, record in state["sessions"].items():
        if isinstance(record, dict) and record.get("repo") == repo and record.get("work_item") == item:
            return candidate, record, {"session": candidate, "token": record.get("token", 0)}
    return None


def read_item_liveness(item: str) -> dict:
    """Read controller state for an expired item claim; callers inject this in tests."""
    with urlopen(TASKS_URL + "?work_item=" + quote(item, safe=""), timeout=0.4) as response:
        tasks = json.loads(response.read().decode("utf-8"))
    active = isinstance(tasks, list) and any(isinstance(task, dict) and task.get("state") in
                                             {"queued", "awaiting_approval", "starting", "working"}
                                             for task in tasks)
    try:
        with urlopen(PLAN_URL + quote(item, safe=""), timeout=0.4) as response:
            plan = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        if exc.code != 404:
            raise
        plan = {}
    return {"active": active, "blocked": isinstance(plan, dict) and plan.get("status") == "blocked"}


def claim_is_live(record: dict, item: str, now: float) -> bool:
    if int(record.get("compactions", 0)) >= 2:
        return False
    last_seen = record.get("last_seen")
    if isinstance(last_seen, (int, float)) and now - last_seen < CLAIM_TTL_SECONDS:
        return True
    try:
        liveness = read_item_liveness(item)
    except (OSError, URLError, ValueError, json.JSONDecodeError) as exc:
        log(f"controller unavailable while checking {item}: {exc}")
        return False
    return bool(isinstance(liveness, dict) and (liveness.get("active") or liveness.get("blocked")))


def message(text: str, code: int = 0, *, context_event: str | None = None) -> int:
    if context_event:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": context_event, "additionalContext": text}}))
    else:
        print(text, file=sys.stderr if code else sys.stdout)
    return code


def claimant_message(item: str, repo: str, sid: str, record: dict, now: float) -> int:
    age = max(0, int((now - record.get("last_seen", now)) / 60))
    return message(f"work item {item} in {repo} is driven by session {sid} (last seen {age} min ago)", 2)


def fencing_message(item: str, sid: str | None, since) -> int:
    if sid is None:
        return message(f"work item {item} was claimed again after this session's claim and released at {since}; "
                       "re-read main and the plan before merging", 2)
    return message(f"work item {item} was taken over by session {sid} at {since}; "
                   "re-read main and the plan before merging", 2)


def newer_item_claim(state: dict, sid: str, record: dict) -> tuple[str, str | None, object] | None:
    """Find a later local claim token for this session's item, including a released claim."""
    repo, item, token = record.get("repo"), record.get("work_item"), record.get("token")
    if not isinstance(repo, str) or not isinstance(item, str) or not isinstance(token, int):
        return None
    claim = state["items"].get(item_key(repo, item))
    if not isinstance(claim, dict):
        claim = item_claimant(state, repo, item)
        if claim and claim[0] != sid and isinstance(claim[2].get("token"), int) and claim[2]["token"] > token:
            return item, claim[0], claim[2].get("since")
        return None
    if not isinstance(claim.get("token"), int) or claim["token"] <= token:
        return None
    holder = claim.get("session")
    if isinstance(holder, str) and holder == sid:
        return None
    return item, holder if isinstance(holder, str) else None, claim.get("since")


def item_token_fence(state: dict, sid: str, record: dict, repo: str | None,
                     item: str | None) -> tuple[str, str | None, object] | None:
    """Fence a session whose token for the merged item is older than the stored one."""
    if not repo or not item:
        return newer_item_claim(state, sid, record)
    key = item_key(repo, item)
    claim = state["items"].get(key)
    if not isinstance(claim, dict):
        return newer_item_claim(state, sid, record)
    stored = claim.get("token")
    if not isinstance(stored, int):
        return None
    holder = claim.get("session")
    if isinstance(holder, str) and holder == sid:
        return None
    tokens = record.get("tokens")
    token = tokens.get(key) if isinstance(tokens, dict) else None
    if not isinstance(token, int):
        if record.get("repo") != repo or record.get("work_item") != item:
            return None
        token = record.get("token")
        if not isinstance(token, int):
            return None
    if token >= stored:
        return None
    return item, holder if isinstance(holder, str) else None, claim.get("since")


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
    record = state["sessions"].get(sid)
    record = record if isinstance(record, dict) else {}
    compactions = int(record.get("compactions", 0)) + 1
    if compactions > 2:
        return message("this session has compacted twice; put_plan, then start a fresh session", 2)
    record = refresh(state, sid, now)
    record["compactions"] = compactions
    save_state(state)
    if compactions == 1:
        return message("one more compaction ends spawning; put_plan at the next batch boundary and start a fresh "
                       "session", context_event="SessionStart")
    if compactions >= 2:
        return message("put_plan and hand off to a fresh session before more spawns", context_event="SessionStart")
    return 0


def handle_spawn(payload: dict, sid: str) -> int:
    tool_input = payload.get("tool_input")
    tool_input = tool_input if isinstance(tool_input, dict) else {}
    item = tool_input.get("work_item")
    if not isinstance(item, str) or not item.strip():
        return message("name work_item", 2)
    item = item.strip()
    repo = normalize_repo(tool_input.get("repo"))
    second_item_notice = False
    with state_lock() as locked:
        if not locked:
            return 0
        state, now = load_state(), clock()
        record = state["sessions"].get(sid)
        record = record if isinstance(record, dict) else {}
        existing = record.get("work_item")
        current_claim = item_claimant(state, repo, item) if repo else None
        if isinstance(existing, str) and existing != item and not (current_claim and current_claim[0] != sid):
            second_item_notice = not record.get("second_item_notice")
        if int(record.get("compactions", 0)) >= 2:
            return message(f"this session already drives {existing or item}; put_plan, then start a fresh session for {item}", 2)
    original_claimant = current_claim[0] if current_claim else None
    claim_live = bool(current_claim and current_claim[0] != sid and claim_is_live(current_claim[1], item, now))
    if claim_live:
        claimant = current_claim[0]
        age = max(0, int((now - current_claim[1].get("last_seen", now)) / 60))
        return message(f"work item {item} in {repo} is driven by session {claimant} (last seen {age} min ago)", 2)
    with state_lock() as locked:
        if not locked:
            return 0
        state, now = load_state(), clock()
        record = state["sessions"].get(sid)
        record = record if isinstance(record, dict) else {}
        existing = record.get("work_item")
        current_claim = item_claimant(state, repo, item) if repo else None
        if isinstance(existing, str) and existing != item and not (current_claim and current_claim[0] != sid):
            second_item_notice = second_item_notice or not record.get("second_item_notice")
        if int(record.get("compactions", 0)) >= 2:
            return message(f"this session already drives {existing or item}; put_plan, then start a fresh session for {item}", 2)
        if current_claim and current_claim[0] != sid and current_claim[0] != original_claimant:
            claimant = current_claim[0]
            age = max(0, int((now - current_claim[1].get("last_seen", now)) / 60))
            return message(f"work item {item} in {repo} is driven by session {claimant} (last seen {age} min ago)", 2)
        if repo:
            prior_record_item, prior_record_token = record.get("work_item"), record.get("token")
            prior_repo = record.get("repo")
            claim = state["items"].get(item_key(repo, item))
            claim_token = claim.get("token", 0) if isinstance(claim, dict) else 0
            token = max(int(claim_token) if isinstance(claim_token, int) else 0,
                        int(record.get("token", 0)) if isinstance(record.get("token", 0), int) else 0) + 1
            state["items"][item_key(repo, item)] = {"session": sid, "token": token, "since": now}
            record["repo"] = repo
            record["token"] = token
            tokens = record.get("tokens")
            if not isinstance(tokens, dict):
                tokens = {}
                record["tokens"] = tokens
            if isinstance(prior_record_item, str) and prior_repo == repo and isinstance(prior_record_token, int):
                tokens.setdefault(item_key(repo, prior_record_item), prior_record_token)
            tokens[item_key(repo, item)] = token
        record["work_item"] = item
        record["last_seen"] = now
        if second_item_notice:
            record["second_item_notice"] = True
        state["sessions"][sid] = record
        save_state(state)
    if second_item_notice:
        return message("one more compaction ends spawning; put_plan at the next batch boundary and start a fresh "
                       "session", context_event="PreToolUse")
    return 0


def waivers(command: str) -> tuple[str | None, str | None]:
    """Read non-blank waiver assignments only before the command word of a merge segment."""
    try:
        for segment in CHAIN_RE.split(command):
            tokens = shlex.split(segment)
            if not _merge_in_tokens(tokens):
                continue
            found = {}
            for token in tokens:
                if "=" not in token:
                    break
                name, value = token.split("=", 1)
                if name in {"FLEET_GATE_WAIVER", "FLEET_REVIEW_WAIVER"} and value.strip():
                    found[name] = value.strip()
            return found.get("FLEET_GATE_WAIVER"), found.get("FLEET_REVIEW_WAIVER")
    except ValueError:
        pass
    return None, None


def release_item(command: str) -> str | None:
    found = RELEASE_RE.search(command)
    return next((part for part in found.groups() if part is not None), None) if found else None


def handle_release(sid: str, item: str) -> int:
    with state_lock() as locked:
        if not locked:
            return 0
        state, now = load_state(), clock()
        record = state["sessions"].get(sid)
        if not isinstance(record, dict) or record.get("work_item") != item:
            return 0
        repo = record.get("repo")
        if not isinstance(repo, str):
            return 0
        key = item_key(repo, item)
        claim = state["items"].get(key)
        if isinstance(claim, dict) and claim.get("session") == sid:
            state["items"][key] = {"session": None, "token": claim.get("token", 0), "since": now}
            save_state(state)
            log(f"session {sid} released {item} in {repo}")
    return 0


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


def merge_task(command: str, _depth: int = 0) -> tuple[str, str] | None:
    try:
        for segment in CHAIN_RE.split(command):
            tokens = shlex.split(segment)
            found = _merge_in_tokens(tokens)
            if found:
                return found
            inner = wrapper_command(tokens) if _depth < WRAPPER_MAX_DEPTH else None
            if inner:
                found = merge_task(inner, _depth + 1)
                if found:
                    return found
        return None
    except ValueError:  # Unparseable: fail closed into the checks.
        found = FALLBACK_RE.search(command)
        return (found.group(1), found.group(2)) if found else None


def wrapper_command(tokens: list[str]) -> str | None:
    """Return the inner command string of a quoted shell evaluator, or None."""
    if tokens and tokens[0] == "eval":
        return " ".join(tokens[1:]) or None
    if len(tokens) > 2 and os.path.basename(tokens[0]) in {"bash", "sh", "zsh"}:
        for index, token in enumerate(tokens[1:], 1):
            if token == "-c" or (token.startswith("-") and not token.startswith("--") and "c" in token[1:]):
                return " ".join(tokens[index + 1:]) or None
    return None


def read_only_mention(tokens: list[str]) -> bool:
    """True when a segment only reads or prints its arguments; a merge word there is a mention."""
    if not tokens:
        return False
    if tokens[0] in READ_ONLY_COMMANDS:
        return True
    if tokens[0] != "git":
        return False
    index = 1
    while index < len(tokens) and tokens[index].startswith("-"):
        index += 2 if tokens[index] in GIT_OPTS_WITH_VALUE else 1
    return index < len(tokens) and tokens[index] in READ_ONLY_GIT_SUBCOMMANDS


def unparsed_merge_ref(command: str, _depth: int = 0) -> str | None:
    """Return the fleet ref of an indirect merge the parser could not target, or None.

    Quoted evaluators are searched recursively at their inner command.  A read-only
    segment such as ``echo merge fleet/t-x`` or ``git log --merges fleet/t-x`` only
    mentions the words, so it is allowed; that skip is decided per shell segment.
    """
    for segment in CHAIN_RE.split(command):
        try:
            tokens = shlex.split(segment)
        except ValueError:
            continue
        if _depth < WRAPPER_MAX_DEPTH:
            inner = wrapper_command(tokens)
            if inner:
                found = unparsed_merge_ref(inner, _depth + 1)
                if found:
                    return found
    unquoted = SHELL_COMMENT_RE.sub(" ", QUOTED_SPAN_RE.sub(" ", command))
    for segment in CHAIN_RE.split(unquoted):
        try:
            tokens = shlex.split(segment)
        except ValueError:
            tokens = []
        if read_only_mention(tokens):
            continue
        found = FLEET_REF_RE.search(segment)
        if found and UNPARSED_MERGE_WORD_RE.search(segment):
            return f"fleet/{found.group(1)}"
    return None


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


def review_refusal(task: dict, head: str | None) -> str | None:
    """Return the fail-closed review refusal for a branch head, or None for an approving review."""
    review = task.get("review")
    if not isinstance(review, dict):
        return "no review recorded"
    verdict = review.get("verdict")
    if verdict == "CHANGES":
        return "review verdict is CHANGES"
    if verdict == "none":
        return "review verdict is none"
    if verdict != "APPROVE":
        return "no review recorded"
    commit = review.get("commit")
    if not isinstance(commit, str) or not commit or not head or commit != head:
        return "reviewed commit is not the head"
    return None


def record_waiver(task_id: str, reason: str) -> None:
    directory = fleet_dir()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "merge-waivers.log").open("a", encoding="utf-8") as handle:
        handle.write(f"{int(clock())} {task_id} {reason}\n")


def handle_merge(payload: dict, sid: str) -> int:
    tool_input = payload.get("tool_input")
    command = (tool_input or {}).get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str):
        return 0
    target = merge_task(command)
    if not target:
        unparsed = unparsed_merge_ref(command)
        if unparsed:
            return message(f"cannot verify merge of {unparsed}: run a plain git merge --no-ff {unparsed} "
                           f"so the gate and review checks apply", 2)
        return 0
    branch, task_id = target
    repo = normalize_repo(payload.get("cwd"))
    try:
        fleet_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        pass
    try:
        task = read_task(task_id)
    except (OSError, URLError, ValueError, json.JSONDecodeError) as exc:
        task = None
        log(f"controller unavailable for {task_id}: {exc}")
    item = task.get("work_item") if isinstance(task, dict) and isinstance(task.get("work_item"), str) else None
    with state_lock() as locked:
        if not locked:
            return 0
        state, now = load_state(), clock()
        record = state["sessions"].get(sid)
        record = record if isinstance(record, dict) else {}
        current_claim = item_claimant(state, repo, item) if repo and item else None
        local_fence = item_token_fence(state, sid, record, repo, item)
    if local_fence:
        return fencing_message(*local_fence)
    if current_claim and current_claim[0] != sid and record.get("repo") == repo and record.get("work_item") == item \
            and isinstance(record.get("token"), int) and isinstance(current_claim[2].get("token"), int) \
            and record["token"] < current_claim[2]["token"]:
        return fencing_message(item, current_claim[0], current_claim[2].get("since"))
    original_claimant = current_claim[0] if current_claim else None
    claim_live = bool(current_claim and current_claim[0] != sid and claim_is_live(current_claim[1], item, now))
    if claim_live:
        if record.get("repo") == repo and record.get("work_item") == item:
            return fencing_message(item, current_claim[0], current_claim[2].get("since"))
        return claimant_message(item, repo, current_claim[0], current_claim[1], now)
    reason, review_reason = waivers(command)
    if not reason and task is not None:
        if gate_state(task) != "passed":
            return message(f"gate did not pass for {task_id}", 2)
        task_branch = task.get("branch") if isinstance(task.get("branch"), str) else branch
        ran_on, head = gate_commit(task), branch_head(repo, task_branch)
        if ran_on and head and ran_on != head:
            return message(f"gate ran on a commit other than {task_branch}'s head", 2)
        if not ran_on:
            return message(f"gate commit unknown for {task_id} (gate ran before the runner recorded commits): "
                           f're-run the gate, or set FLEET_GATE_WAIVER="<reason>"', 2)
    if not review_reason and task is not None:
        task_branch = task.get("branch") if isinstance(task.get("branch"), str) else branch
        refusal = review_refusal(task, branch_head(repo, task_branch))
        if refusal:
            return message(refusal, 2)
    with state_lock() as locked:
        if not locked:
            return 0
        state, now = load_state(), clock()
        record = state["sessions"].get(sid)
        record = record if isinstance(record, dict) else {}
        local_fence = item_token_fence(state, sid, record, repo, item)
        if local_fence:
            return fencing_message(*local_fence)
        current_claim = item_claimant(state, repo, item) if repo and item else None
        if current_claim and current_claim[0] != sid and current_claim[0] != original_claimant:
            if record.get("repo") == repo and record.get("work_item") == item:
                return fencing_message(item, current_claim[0], current_claim[2].get("since"))
            return claimant_message(item, repo, current_claim[0], current_claim[1], now)
        if repo:
            repo_state = state["repos"].get(repo)
            lease = repo_state.get("merge") if isinstance(repo_state, dict) else None
            if isinstance(lease, dict) and lease.get("session") != sid and isinstance(lease.get("since"), (int, float)) \
                    and now - lease["since"] < MERGE_LEASE_SECONDS:
                return message(f"repo {repo} is being merged by session {lease.get('session')}; retry after "
                               f"{int(MERGE_LEASE_SECONDS - (now - lease['since']))} seconds", 2)
            state["repos"][repo] = {"merge": {"session": sid, "since": now}}
        record = refresh(state, sid, now)
        state["sessions"][sid] = record
        save_state(state)
    if reason:
        record_waiver(task_id, reason)
    if review_reason:
        record_waiver(task_id, review_reason)
    if reason and review_reason:
        return message("gate and review waivers recorded")
    if reason:
        return message("gate waiver recorded")
    if review_reason:
        return message("review waiver recorded")
    if task is None:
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
    refusal = review_refusal(task, branch_head(repo, task_branch))
    if refusal:
        return message(refusal, 2)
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
        stash_refusal = refuse_owner_stash(payload)
        if stash_refusal is not None:
            return stash_refusal
        edit_refusal = refuse_live_builder_edit(payload)
        if edit_refusal is not None:
            return edit_refusal
        tool_input = payload.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        released = release_item(command) if isinstance(command, str) else None
        if released:
            handle_release(sid, released)
        return handle_merge(payload, sid)  # Takes the lock itself, for the claim only.
    if payload.get("tool_name") == "mcp__local-llm__spawn_task":
        return handle_spawn(payload, sid)
    if payload.get("tool_name") in {"Write", "Edit"}:
        edit_refusal = refuse_live_builder_edit(payload)
        if edit_refusal is not None:
            return edit_refusal
        return 0
    with state_lock() as locked:
        if not locked:
            return 0
        state, now = load_state(), clock()
        if payload.get("source") == "compact" or payload.get("hook_event_name") == "SessionStart":
            return handle_compaction(payload, state, sid, now)
        refresh(state, sid, now)
        save_state(state)
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
