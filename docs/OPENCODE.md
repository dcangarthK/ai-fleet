# OpenCode (DeepSeek via Zen) as a fleet builder

Spec: `docs/SPEC-opencode-builder.md`. Agent name `opencode`; model `deepseek-v4.1-flash` (passed to the CLI as
`opencode/deepseek-v4.1-flash`).

## Scope
Bounded **build/fix/map, plus read-only audit** (CRUD, refactors, test scaffolding, boilerplate). Reviews, tests, merges, benchmarks and
final reviews are refused. A review of an opencode build by opencode is refused. Reviewed by Codex (owner 2026-12-02),
or Claude when Codex is limited.
Fleet skills (bound or `skills=[...]`) reach opencode tasks through the fleet instructions block (`nodes/runner.py:3805`).

## Map tasks (`kind="map"`, docs/SPEC-opencode-map.md)
A read-only pre-refactor survey: DeepSeek reads the affected part of the repo and returns Markdown with `## Scope`,
`## Files affected`, `## Dependency edges` (`a -> b: symbol`), `## Entry points`, `## Risks`, `## Unknowns`. The
orchestrator hands it to the builder by hand. Example:

    spawn_task(agent="opencode", model="deepseek-v4.1-flash", kind="map", mode="read-only", repo="/abs/repo",
               paths=["master/controller"], worktree=False,
               prompt="Map everything that touches budget.admit before I change its signature.")

Rules: `mode` must be `read-only`; `paths` is required (repo-relative, no `..`, at most 2,000 tracked files by
`git ls-files`); `gate` is ignored; per-task cap `max_cost_usd_by_kind.map` = $0.50 (price UNVERIFIED until the live
smoke test); private repos are refused until `opencode.zero_retention_confirmed`. Stage shows as `map` on Live. The
result is stored as the task `result` and as `map.md` in the job dir (the trimmed MCP view shows it; `full=True` for all).
A stored budget rule that predates this change keeps `kinds: ["build","fix"]`: add `map` on the Budget page.

Enforcement: the runner launches `opencode run ... --agent plan` (no `--auto`) with `OPENCODE_MAP_POLICY`
(`nodes/runner.py`): edit, shell and browser denied outright (a prefix allow like `rg*` would also match
`rg x; git push`), webfetch denied, the same `.env*`/`*credentials*`/`*.pem`/`*.key` read denials. OpenCode's own
read, glob and grep tools stay. A map refuses to launch on a dirty worktree (`opencode_dirty_worktree`, exit 126). At
launch the runner snapshots HEAD and `git status --porcelain --ignored --untracked-files=all`; after the run, a
changed snapshot, a moved HEAD, or a failing `git diff --quiet` / `git diff --cached --quiet` fails the task as
`wrote_files`.

**Read-only agent flag: verified 2026-12-02** against OpenCode v2.4.3 on the build node. `opencode run --help` lists
`--agent string  Agent to use` and `--auto  Auto-approve permissions that are not explicitly denied`. `opencode debug
agents` lists `plan` (primary, "Read-only agent for exploring the codebase and planning work before implementation")
with `edit * deny`; its only edit allow is `~/.opencode/plan/*`, outside the worktree. Choice: `--agent plan`, no
`--auto`, plus the fleet permission block. The `wrote_files` check is the backstop.

## Setup (per node)
1. Install OpenCode. The installer puts the binary at `~/.opencode/bin/opencode`; the runner looks there as well as on PATH.
2. Log in to the Zen provider once: `opencode auth login` (pick OpenCode Zen) and add credit. The key stays in
   OpenCode's own auth store; never put it in a prompt, `.env` or the fleet config.
3. Restart the runner. It reports `opencode` in its agents map; only such nodes are eligible. With no such node the
   task is queued with reason "no node has opencode" (not failed).
4. Smoke test (public scratch repo only): spawn a task `agent="opencode"`, `kind="build"`, prompt "Say hello and name the model".

## How the runner calls it
`opencode run "<short message>" --format json --archived --standalone --auto --model opencode/deepseek-v4.1-flash -f <prompt file>`
(`--session <id>` on resume). Stdin is `/dev/null`; the brief goes only in the file, after the runner's secret
redaction (key-like strings become `[redacted]`). `--standalone` avoids the shared service port; `--auto` is the auto-edit mode, so
supervised and read-only modes are refused at submit. `*-free` models are refused. Cost and tokens are summed over
`step_finish` lines of the JSONL stream (sample: `tests/fixtures/opencode_run.jsonl`). `*_API_KEY`, `*_TOKEN` and
`*_SECRET` are removed from the child's environment.

## Limits and failures
- Budget rule `opencode:*`: cheap tier, `max_concurrent` 1 (global across accounts and nodes), kinds build/fix/map plus read-only audit, `daily_tokens_hard` 5,000,000,
  `max_cost_usd` 1 per task, `max_continuations` 0. Edit on the console's Budget page.
- `max_cost_usd` is per task: the runner keeps a running total across resumes, kills a run whose total passes it,
  re-checks on exit (a fast run still settles as `cost_cap`), and refuses a resume once the total has reached it
  (the controller refuses too, from `agent_usage`). Wall-clock limit 20 minutes.
- Hard refusals that `budget_override` never lifts: kinds other than build/fix/map plus read-only audit, and the zero-retention gate. The runner
  also refuses any job whose kind isn't build/fix/map/audit. `independence="waived"` can't let opencode review or audit an opencode build. Split big specs; don't raise timeouts.
- Failure reasons: `opencode_auth`, `opencode_credit`, `opencode_provider_error`, `opencode_cost_cap`, `opencode_project_config`. On any of
  these stop and tell the owner. No retry elsewhere: opencode is never a fallback or handoff target
  (`allow_cross_vendor` stays false, never in `limits.fallbacks`).
- Private repos are refused until the owner sets `opencode.zero_retention_confirmed` to true on the Budget page.
  Repos on the `public_repos` list are allowed regardless.

## Config (fleet policy, `opencode.json` at repo root)
The policy is embedded in the runner (`OPENCODE_POLICY` in `nodes/runner.py`, so it ships in `onboard.sh`/`.ps1`) and
passed to every run in `OPENCODE_CONFIG_CONTENT`; the root `opencode.json` is a copy kept identical by a test. The target
repo's own `opencode.json` can't replace it. Inherited `OPENCODE_CONFIG*` variables are dropped.
- Key names are the v2.4.3 ones (checked with `opencode debug config`, 2026-12-02): `update: "disable"`, `share: "disabled"`,
  `policies` (`provider.use`: deny `*`, allow `opencode`), `permissions` (action/resource/effect), `agents.title.model`.
  The older `autoupdate`, `enabled_providers`, `permission`, `small_model` are only migrated by the CLI; don't use them.
- Model and title model pinned to Zen DeepSeek, no MCP servers, webfetch denied, read/edit of `.env*`, `*credentials*`,
  `*.pem`, `*.key` denied, shell denied except git status/diff/log/add/commit, ls and test commands; `git push`,
  `git remote`, `git config` denied.
- Code-loading domains denied (`policies`, names from https://opencode.ai/docs/policies/ and accepted by v2.4.3's
  `debug config`): `mcp.use`, `skill.use`, `plugin.use`, `websearch.use`, each `*` deny, never followed by an allow.
  Per those docs, policies from broader configuration are evaluated after narrower ones and the last match wins, but
  where inline `OPENCODE_CONFIG_CONTENT` ranks is UNVERIFIED, so the denies are backed by a launch check:
- **Launch check (fail closed).** Before every launch and resume the runner looks in the working directory and each
  parent up to the git root (a path with no git root: up to, not including, the home directory) for `.opencode/`
  or an `opencode.json`/`opencode.jsonc`. Any `.opencode/`, and any file whose parsed content differs from the fleet
  policy, refuses the job: state `exited`, exit 126, error `opencode_project_config: ...`, failure reason
  `project_config` (shown as "Failed: repo has OpenCode config"). The ai-fleet repo passes (its file equals the
  policy). Whether the CLI searches above the git root is UNVERIFIED; the docs only say outer directories outrank
  inner ones. `debug config` does load `.opencode/opencode.json` as a source, which is why the check exists.
- UNVERIFIED: that the CLI decides by last matching rule. `opencode debug agents` lists the inline policy after the
  project's rules, which is the order the policy relies on. The project config can't be switched off:
  `OPENCODE_DISABLE_PROJECT_CONFIG` and `OPENCODE_CONFIG_PROJECT_DISABLE` exist in the binary but behaved unexpectedly
  in `debug config` (they dropped `OPENCODE_CONFIG` instead), so they are not used.

## OpenRouter fallback (documented, NOT enabled)
Not in `opencode.json` and not used by the fleet. If the owner ever enables it, all of these apply:
- model `openrouter/deepseek/deepseek-v4.1-flash`;
- add `"enabled_providers": ["opencode", "openrouter"]` and
  `"provider": {"openrouter": {"options": {"apiKey": "{env:OPENROUTER_API_KEY}"}}}`;
- zero-data-retention endpoints only, training off, $50/month cap on the OpenRouter account;
- the runner's env scrub removes `OPENROUTER_API_KEY`, so it would need a deliberate allow-list change plus an owner decision.
