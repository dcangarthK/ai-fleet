# SPEC: `map` task kind for the DeepSeek builder (agent `opencode`)

Status: DRAFT, awaiting owner OK. Date: 2026-12-02. Parent: docs/SPEC-opencode-builder.md.

## Goal
Before a large refactor, a cheap DeepSeek V4.1 Flash task reads the affected part of a repo (1M context) and returns
a structured dependency map plus the list of files the change touches. The orchestrator hands that map to the Claude
or Codex builder instead of letting the builder spend its quota exploring. A map task is read-only: it never edits,
never reviews and never tests.

## Out of scope
- Reviews by DeepSeek. Still refused (owner 2026-12-02).
- Vision, screenshot QA, thinking toggles, off-peak scheduling.
- Feeding the map into the builder prompt automatically. The orchestrator pastes or points to it by hand for now.

## Acceptance criteria
- M1 **Kind.** `map` is added to `budget.KINDS` and to `OPENCODE_KINDS`, giving `("build", "fix", "map")`. It is not a
  review kind. Its only allowed agent is `opencode`; the other agents get 400 "map is an opencode-only kind" unless the
  owner adds it to their rule.
- M2 **Rules.** The default `opencode:*` rule kinds are `["build", "fix", "map"]`. Map tasks share the
  `max_concurrent`, `daily_tokens_hard` and `max_cost_usd` limits. A per-kind cost cap applies:
  `max_cost_usd_by_kind.map` defaults to 0.50.
- M3 **Privacy gate.** Map tasks obey `opencode.zero_retention_confirmed` like builds do: a private repo is refused
  while the flag is false. The map sends far more code than a build, so the refusal message names the flag.
- M4 **Mode.** Map is the only opencode kind that runs with `mode=read-only`. Any other mode is refused at submit
  ("map is read-only"). The runner calls `opencode run` with `--agent plan` (verify the read-only agent name against
  `opencode run --help`) or with a permission block that denies edit, write, bash (except `ls`, `git ls-files`,
  `git log`, `rg`, `grep`) and webfetch. The same `.env*`, `*credentials*`, `*.pem` and `*.key` read denials as A15 apply.
- M5 **No commit.** The worktree must be unchanged when the run ends. The runner checks `git status --porcelain` and
  fails the task with `failure_reason=wrote_files` if anything changed. There is no gate run; `gate` is ignored for
  map.
- M6 **Output.** The prompt template asks for Markdown with fixed sections: `## Scope`, `## Files affected`
  (path, then one line on why), `## Dependency edges` (`a -> b: symbol`), `## Entry points`, `## Risks`,
  `## Unknowns`. The runner stores the final text as the task `result` and as `map.md` in the job dir.
  `task_status(id)` returns it in the trimmed view (cap 20 KB, with a truncation note pointing at `full=True`).
- M7 **Input scoping.** `spawn_task(kind="map", paths=[...])` limits what the prompt tells it to read. The controller
  refuses a map with no `paths`, and refuses one with more than 2,000 tracked files under them (count from
  `git ls-files`), so a whole monorepo is never mapped by accident.
- M8 **Live / spend.** Shows on Live with stage `map`. Cost is recorded per task and reported under opencode in
  `fleet_usage` and `batch_report`.
- M9 **Docs.** Update CLAUDE.md's DeepSeek section and team table to "build/fix/map". Update docs/OPENCODE.md with a
  usage example. Add a fleet-batch skill note: map before any refactor that touches more than 10 files.

## Test cases (one file per process)
`tests/test_runner_opencode.py`:
- T1 map argv uses the read-only agent or permission set; no `--auto`.
- T2 fake opencode that writes a file → task failed, `wrote_files`.
- T3 fake JSON stream → result text saved to `map.md` and `result`; cost recorded.
- T4 map with `mode=auto-edit` refused.

`tests/test_budget.py` / controller tests:
- T5 map allowed for opencode; map for claude/codex refused by default.
- T6 map on a private repo refused while zero_retention_confirmed is false.
- T7 map without `paths`, or with more than 2,000 files, refused.
- T8 map over 0.50 USD → `cost_cap`.
- T9 `OPENCODE_KINDS` still refuses review, test and merge; `budget_override` cannot lift it.

## Build plan
One task, because runner, controller, budget and docs depend on each other. Builder: Sonnet; it touches runner
policy, so it is not a DeepSeek-sized job. After changing the runner, run `python3 nodes/build.py`.
Review: Codex terra, medium (security-adjacent: read-only enforcement and the privacy gate). Live smoke: a map of
`master/controller/` in the public scratch repo copy, or of ai-fleet itself once zero retention is confirmed.

## Open points for owner
- P1 The per-map cost cap is $0.50. A 1M-token input map on Zen may cost more; the price is UNVERIFIED until the smoke
  test.
- P2 Should map be allowed on private repos before zero retention is confirmed? This spec says no.
