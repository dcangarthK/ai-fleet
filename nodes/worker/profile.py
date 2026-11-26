"""Worker launch profile constants (Part H req 1). The runner builds `claude -p` arguments from these.

Flags come from `claude --help` (2.1.x): --setting-sources takes a comma list of user, project, local; leaving
`user` out stops ~/.claude/settings.json (plugins, hooks, skills) merging into the worker. --strict-mcp-config
ignores every MCP config but --mcp-config. --disable-slash-commands disables all skills and commands.
UNVERIFIED by a live run: that omitting `user` also stops user-installed plugins loading.
"""

# Passed on every worker launch, before the per-kind --settings file.
LAUNCH_ARGS = (
    "--setting-sources", "project",
    "--strict-mcp-config",
    "--disable-slash-commands",
)

# The tool set per worker profile (spec Part H 3.1). The runner passes it as `--tools` (what the model sees, which is
# what fills turn 1) and as `--allowedTools` (what needs no approval), so a Haiku test task can run Bash.
TOOLS = {
    "build": ["Read", "Edit", "Write", "Bash", "Grep", "Glob"],
    "fix": ["Read", "Edit", "Write", "Bash", "Grep", "Glob"],
    "review": ["Read", "Grep", "Glob"],
    "test": ["Bash"],
}

# What a build/fix/test job's plain Bash is pre-approved as (auto-edit and full only; supervised pre-approves
# nothing): the interpreters and runners the gate uses, not every shell command.
BASH_RULES = [
    "Bash(python3:*)", "Bash(uv run:*)", "Bash(scripts/gate.sh:*)", "Bash(./scripts/gate.sh:*)",
    "Bash(npx vitest:*)", "Bash(python3 -m unittest:*)", "Bash(npm test)",
    # Local git only (playbook 3.4). No blanket git:*, so push, remote, config, reset, clean stay ask-first.
    "Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)", "Bash(git add:*)", "Bash(git commit:*)",
    # Read-only inspection and the two fixed npm commands (not sed, rg, npm run:*, echo, test or find).
    "Bash(ls:*)", "Bash(cat:*)", "Bash(head:*)", "Bash(tail:*)", "Bash(wc:*)", "Bash(grep:*)",
    "Bash(diff:*)", "Bash(pwd)", "Bash(npm ci --ignore-scripts)", "Bash(npm run build)",
    # G2: `cd` (quiet_bash strips a leading in-worktree cd and leaves out-of-tree ones alone) and typecheck/lint.
    "Bash(cd:*)", "Bash(npx tsc:*)", "Bash(npm run typecheck)", "Bash(npm run lint)",
    # Swift builds: Tandem tasks stalled on Bash denials for swift (owner request, 2026-11-26).
    "Bash(swift build:*)", "Bash(swift test:*)", "Bash(swift run:*)", "Bash(swift package resolve:*)",
    "Bash(swift --version)",
    # Xcode builds: Tandem tasks stalled on Bash denials for xcodebuild (owner request, 2026-11-26).
    "Bash(xcodebuild:*)",
    # Simulator control and toolchain lookup: stalled Tandem tasks; no install/erase/delete (2026-11-26).
    "Bash(xcrun simctl list:*)", "Bash(xcrun simctl boot:*)", "Bash(xcrun simctl shutdown:*)",
    "Bash(xcrun --find:*)",
    # Local git merge/branch/show: stalled Tandem tasks needed merges; still no push/reset/clean (2026-11-26).
    "Bash(git merge:*)", "Bash(git branch:*)", "Bash(git show:*)",
]

# Placeholder in settings-*.json hook commands; the runner substitutes the absolute path of quiet_bash.py.
QUIET_BASH_PLACEHOLDER = "{{QUIET_BASH}}"


def render_settings(text, quiet_bash_path):
    """Settings file text with the hook script placeholder replaced by an absolute path."""
    return text.replace(QUIET_BASH_PLACEHOLDER, quiet_bash_path)
