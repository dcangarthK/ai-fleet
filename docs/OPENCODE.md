# OpenCode (DeepSeek via Zen) as a fleet builder

Spec: `docs/SPEC-opencode-builder.md`. Agent name `opencode`; model `deepseek-v4.1-flash` (passed to the CLI as
`opencode/deepseek-v4.1-flash`).

## Scope
Bounded **build/fix only** (CRUD, refactors, test scaffolding, boilerplate). Reviews, tests, merges, benchmarks and
final reviews are refused. A review of an opencode build by opencode is refused. Reviewed by Claude, or Codex for
security-sensitive work.

## Setup (per node)
1. Install OpenCode. The installer puts the binary at `~/.opencode/bin/opencode`; the runner looks there as well as on PATH.
2. Log in to the Zen provider once: `opencode auth login` (pick OpenCode Zen) and add credit. The key stays in
   OpenCode's own auth store; never put it in a prompt, `.env` or the fleet config.
3. Restart the runner. It reports `opencode` in its agents map; only such nodes are eligible. With no such node the
   task is queued with reason "no node has opencode" (not failed).
4. Smoke test (public scratch repo only): spawn a task `agent="opencode"`, `kind="build"`, prompt "Say hello and name the model".

## How the runner calls it
`opencode run --format json --archived --standalone --auto --model opencode/deepseek-v4.1-flash -f <prompt file> "<short message>"`
(`--session <id>` on resume). `--standalone` avoids the shared service port; `--auto` is the auto-edit mode, so
supervised and read-only modes are refused at submit. `*-free` models are refused. Cost and tokens are summed over
`step_finish` lines of the JSONL stream (sample: `tests/fixtures/opencode_run.jsonl`). `*_API_KEY`, `*_TOKEN` and
`*_SECRET` are removed from the child's environment.

## Limits and failures
- Budget rule `opencode:*`: cheap tier, `max_concurrent` 1, kinds build/fix, `daily_tokens_hard` 5,000,000,
  `max_cost_usd` 1 per task, `max_continuations` 0. Edit on the console's Budget page.
- Runner kills a run whose cost passes `max_cost_usd`; wall-clock limit 20 minutes. Split big specs; don't raise timeouts.
- Failure reasons: `opencode_auth`, `opencode_credit`, `opencode_provider_error`, `opencode_cost_cap`. On any of
  these stop and tell the owner. No retry elsewhere: opencode is never a fallback or handoff target
  (`allow_cross_vendor` stays false, never in `limits.fallbacks`).
- Private repos are refused until the owner sets `opencode.zero_retention_confirmed` to true on the Budget page.
  Repos on the `public_repos` list are allowed regardless.

## Config (`opencode.json` at repo root)
Model and `small_model` pinned to Zen DeepSeek, `enabled_providers: ["opencode"]`, `share: disabled`,
`autoupdate: false`, no MCP servers, webfetch denied, read/edit of `.env*`, `*credentials*`, `*.pem`, `*.key` denied,
bash limited to git status/diff/log/add/commit, ls, and test commands; `git push`, `git remote`, `git config` denied.

## OpenRouter fallback (documented, NOT enabled)
Not in `opencode.json` and not used by the fleet. If the owner ever enables it, all of these apply:
- model `openrouter/deepseek/deepseek-v4.1-flash`;
- add `"enabled_providers": ["opencode", "openrouter"]` and
  `"provider": {"openrouter": {"options": {"apiKey": "{env:OPENROUTER_API_KEY}"}}}`;
- zero-data-retention endpoints only, training off, $50/month cap on the OpenRouter account;
- the runner's env scrub removes `OPENROUTER_API_KEY`, so it would need a deliberate allow-list change plus an owner decision.
