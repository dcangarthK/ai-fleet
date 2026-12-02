# SPEC: DeepSeek V4.1 Flash builder via OpenCode (fleet agent `opencode`)

Status: DRAFT, awaiting owner OK. Date: 2026-12-02. Source: owner's "DeepSeek Builder Setup: OpenCode Zen" doc,
adapted to fleet tasks (no `../repo-deepseek`, no hand-run `opencode run`).

## Goal
`spawn_task(agent="opencode", model="deepseek-v4.1-flash", kind="build"|"fix", ...)` runs like codex/claude:
own `fleet/<id>` worktree, gate after the run, Budget-page rules, shows on Live, cost recorded.

## Out of scope (owner does these)
O1 install OpenCode on laptop 1. O2 Zen key + `opencode auth login` (no model ever sees the key). O3 add credit
(~$30, auto-reload off). O4 confirm Zen's paid DeepSeek provider is zero-retention. Until O4 is confirmed the
controller refuses opencode tasks on non-public repos (A9). No OpenRouter switch is automated.

## Acceptance criteria

### Runner (`nodes/runner.py`, then `python3 nodes/build.py`; commit runner + onboard.sh/.ps1)
- A1 Detection: `shutil.which("opencode")` added to the agents map; node reports `opencode` only when found.
  Capability probe = `opencode run --help` (same `_has_flag` mechanism as claude/codex).
- A2 `_command` for `agent == "opencode"`: `[opencode, "run", "--format", "json", "--model", <provider/model>]`,
  prompt on stdin (or as final arg if stdin is unsupported; builder confirms against `--help` and records which).
  `model="deepseek-v4.1-flash"` maps to `opencode/deepseek-v4.1-flash`; an already-qualified `x/y` passes through.
  Resume: `--session <session_id>` when the run reported one. cwd = task worktree.
- A3 Modes: `read-only`/`supervised` refused for opencode at submit (400, "opencode is build/fix only");
  `auto-edit` and `full` run with the repo `opencode.json` permissions (A12). Never passes a push/remote/config git
  permission.
- A4 Free model refused: any model ending `-free` → 400 at submit.
- A5 Result capture: parse the JSON event stream into the job's `result` (final assistant text), `session_id`,
  token usage (input/output/cached) and `cost_usd` when OpenCode reports them; missing fields → null, never a crash.
- A6 Errors: non-zero exit, auth error, or insufficient credit/402 → task `failed` with `failure_reason`
  `auth` / `credit` / `provider_error` and the stderr tail. No retry on another provider. `credit`/`auth` raise an
  alert on Live ("Zen: owner action needed").
- A7 Environment: runner strips `*_API_KEY`, `*_TOKEN` env vars except what OpenCode itself reads from its own
  auth store (no key passed via env/argv/prompt).

### Controller / budget (`master/controller/budget.py`, controller, MCP)
- A8 `opencode` accepted as an agent by `spawn_task`, the controller's eligibility check and `KEY_AGENTS`/
  `PAID_AGENTS` (it costs money → paid).
- A9 DEFAULT_RULES gains `"opencode:*": {"tier": "cheap", "max_concurrent": 1, "kinds": ["build", "fix"]}`.
  review/re_review/final_review/security_review/test/merge/etc. refused. Rules editable on the Budget page as usual.
  Extra rule `opencode.zero_retention_confirmed: false` (owner flips it on the Budget page); while false, opencode
  tasks are refused unless the repo is flagged public.
- A10 Placement: only nodes whose runner reports `opencode` are eligible; no node → task queued with reason
  "no node has opencode", not failed.
- A11 Independence: a review of an opencode-built task by agent `opencode` is refused (existing independence
  check extended); default reviewer for opencode builds = Claude Sonnet (or Codex for security-sensitive).
  Not a fallback target: opencode never appears in `limits.fallbacks`, and limit handoffs never cross into or out of
  opencode (`allow_cross_vendor` stays false).
- A12 Spend: cost_usd stored per task; `fleet_usage` / `batch_report` show opencode spend separately.

### Config + docs
- A13 `opencode.json` at repo root: `{"$schema": "https://opencode.ai/config.json", "model":
  "opencode/deepseek-v4.1-flash"}` plus permission block denying `git push`, `git remote`, `git config`, web fetch.
  OpenRouter fallback documented in `docs/OPENCODE.md` (model `openrouter/deepseek/deepseek-v4.1-flash`,
  `provider.openrouter.options.apiKey: "{env:OPENROUTER_API_KEY}"`, ZDR-only, training off, $50/month cap) but
  NOT in opencode.json.
- A14 CLAUDE.md "DeepSeek builder" section (+ re-copy into docs/MASTER-INSTRUCTIONS.md if master text changes):
  bounded build/fix only (CRUD, refactors, test scaffolding, boilerplate); reviewed by Claude (or Codex), never
  DeepSeek; done only when the gate passes; Zen only; on error/no credit stop and tell owner; never pass secrets;
  split large specs instead of raising timeouts; add `opencode` row to the Team and budget tables.

- A15 Guardrails in opencode.json (keys verified against `opencode` docs/--help by the builder): `"share": "disabled"`,
  `"autoupdate": false`, `"enabled_providers": ["opencode"]`, `"small_model": "opencode/deepseek-v4.1-flash"`
  (title/summary calls stay on the same provider), no MCP servers, webfetch denied, read/edit of `.env*`,
  `*credentials*`, `*.pem`, `*.key` denied, bash limited to the gate's test commands.
- A16 Spend caps: Budget rule `opencode:*` gets `daily_tokens_hard` (default 5M) and per-task `max_cost_usd`
  (default $1); runner kills the run when reported cost passes it (failure_reason `cost_cap`). Per-task wall-clock
  timeout 20 min; no automatic continuations for opencode (`max_continuations` 0) and fix rounds max 3 as usual.

## Test cases (unittest, one file per process)
`tests/test_runner_opencode.py` (fake `opencode` script on PATH, as existing codex/claude runner tests do):
- T1 detection present/absent → agents map.
- T2 argv for build: run/--format json/--model opencode/deepseek-v4.1-flash; qualified model passes through.
- T3 resume adds `--session <id>`.
- T4 submit refuses read-only, supervised, `*-free` model.
- T5 fake JSON stream → result text, session_id, tokens, cost_usd; stream lacking usage → nulls.
- T6 fake exit with auth error / credit error → failure_reason auth / credit; no second launch.
- T7 env passed to the child has no `OPENROUTER_API_KEY`/other `*_API_KEY`.
- T8 `onboard.sh` embeds the updated runner (existing test_onboard).
`tests/test_budget.py` / controller tests:
- T9 opencode build allowed; review/final_review/test refused.
- T10 zero_retention_confirmed=false → refused for private repo, allowed for public-flagged repo.
- T11 no node with opencode → queued with reason.
- T12 review by opencode of an opencode build refused; opencode never chosen as fallback/handoff target.
- T13 opencode.json parses, model = `opencode/deepseek-v4.1-flash`, no openrouter provider enabled.

## Build plan
One Sonnet build task (runner + controller + config + docs are interdependent → one task, not several),
gate = targeted test files. Review: Claude Opus or Codex terra (not Sonnet-same-model), medium effort.
Live smoke (`opencode run "Say hello and name the model"` via a fleet task on a public scratch repo) only after
O1–O3; private-repo use only after O4.

## Open points for owner
- P1 DECIDED 2026-12-02: paid tier "cheap", max_concurrent 1. Owner logged in to Zen 2026-12-02.
- P2 DECIDED 2026-12-02: zero-retention gate is a Budget-page flag (A9).
- P3 DECIDED 2026-12-02: laptop 1 = the master node (this Mac). OpenCode service port moved off 49374 (clashed with Claude desktop).
- P4 OpenCode CLI flags (`--format json`, `--session`, stdin) are from memory, UNVERIFIED until O1; builder
  confirms against `opencode run --help` on laptop 1 and adjusts the spec if they differ.

## Verified facts (smoke test 2026-12-02, master node, opencode v2.4.3)
- Binary at `~/.opencode/bin/opencode`, NOT on the runner's PATH: detection must also look there.
- `opencode run [flags] <message...>`: prompt is a positional arg (stdin not documented). Flags: `-m provider/model`,
  `--format json`, `-s/--session <id>` (resume), `--archived` (keep scripted runs out of lists), `--auto`
  (auto-approve permissions not explicitly denied: use for auto-edit), `--standalone` (private server; avoids the
  shared service port, which clashed with the Claude app on 49374).
- `--format json` emits JSONL: `step_start`, `text` (`part.text`), `step_finish` with `part.cost` (USD) and
  `part.tokens{input,output,reasoning,cache{read,write}}`, `sessionID` on every line. Sample:
  `tests/fixtures/opencode_run.jsonl`. Sum cost/tokens over all step_finish lines.
- Hello prompt: $0.0031, 26k input tokens (system prompt + tool schemas). Zen DeepSeek works; credit present.
- Prompt as argv: long briefs exceed nothing at 40 KB (ARG_MAX 1 MB) but write the prompt to the job dir and
  pass it with `-f <prompt file>` plus a short message if argv size is a concern; builder picks and tests one.
