"""Branch checks used by cleanup: is a task branch merged, missing, or only autosave noise.

Moved out of tasks.py unchanged; see "Code layout" in docs/SPEC-agent-tasks.md.
"""
from pathlib import Path


AUTOSAVE_SUBJECT = "fleet: work from task "
CACHE_DIRS = (".vite", ".pytest_cache", ".mypy_cache", ".ruff_cache", "__pycache__")


def _is_noise_path(repo: str, path: str) -> bool:
    """A cache dir at any depth, or a path the repo's .gitignore ignores."""
    import subprocess
    parts = path.split("/")
    if "node_modules" in parts:  # never noise, even when gitignored: it can hold unsaved work
        return False
    if any(part in CACHE_DIRS for part in parts[:-1]):
        return True
    try:
        return subprocess.run(["git", "-C", repo, "check-ignore", "-q", "--no-index", "--", path],
                              capture_output=True, text=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _only_autosave_noise(repo: str, branch: str) -> bool:
    """True when every commit on branch not in main is a runner autosave (cleanup commits leftover worktree files
    after the merge) and those commits touch only cache or ignored files. Any doubt returns False."""
    import subprocess

    def git(*args):
        return subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=30)
    try:
        log = git("log", "--format=%s", "main.." + branch)
        diff = git("diff", "--name-only", "main..." + branch)
    except (OSError, subprocess.SubprocessError):
        return False
    if log.returncode or diff.returncode:
        return False
    subjects = [x for x in log.stdout.splitlines() if x]
    if not subjects or not all(x.startswith(AUTOSAVE_SUBJECT) for x in subjects):
        return False
    files = [x for x in diff.stdout.splitlines() if x]
    return bool(files) and all(_is_noise_path(repo, f) for f in files)


def _branch_merged_ex(repo: str | None, branch: str | None) -> tuple[bool, str, bool]:
    """(merged, reason, force_delete). Merged = branch is an ancestor of the repo's main, or only a runner autosave
    of cache files is ahead of it (force_delete=True: `git branch -d` would refuse). Failure to check = unmerged."""
    import subprocess
    if not repo or not branch or not Path(repo).is_dir():
        return False, "cannot check: repo or branch not available on the controller", False
    try:
        out = subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", branch, "main"],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, "cannot check: %s" % exc, False
    if out.returncode == 0:
        return True, "merged", False
    if out.returncode == 1:
        if _only_autosave_noise(repo, branch):
            return True, "merged (only a runner autosave of cache files is ahead)", True
        return False, "branch is not merged into main", False
    return False, "cannot check: " + (out.stderr.strip() or "git failed")[:200], False


def _branch_ref_missing(repo: str | None, branch: str | None) -> bool:
    """True only when git positively says refs/heads/<branch> does not exist (rc 1). Any doubt returns False."""
    import subprocess
    if not repo or not branch or not Path(repo).is_dir():
        return False
    try:
        out = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", "refs/heads/" + branch],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return out.returncode == 1


def _branch_merged(repo: str | None, branch: str | None) -> tuple[bool, str]:
    """(merged, reason), strict ancestry only. Kept 2-valued for merge_close.py, which unpacks two values."""
    merged, reason, force_delete = _branch_merged_ex(repo, branch)
    if force_delete:
        return False, "branch is not merged into main"
    return merged, reason
