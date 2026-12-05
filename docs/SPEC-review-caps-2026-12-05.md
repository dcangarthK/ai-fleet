# Spec: review and audit caps that let a reviewer finish

Date: 2026-12-05. Status: draft rev 2 (after Fable spec review `t-842b965f`), awaiting owner OK. Owner: orchestrator.

## 1. Why

On 2026-12-05 two read-only Fable audits of Tandem (`t-6c79c2b7`, `t-ee197b2b`) never wrote their report.
`tandem/docs/AUDIT-2026-12-05.md:22` blames "the fleet's 8-turn review cap". The job records show otherwise:

| Fact | Evidence |
|---|---|
| The latest run of each stopped on the **context** cap, not a turn cap: 141,234 and 129,140 tokens against 100,000. (`cap` keeps only the latest run, so run 1's reason is inferred.) | `~/.ai-fleet/jobs/<id>/state.json` → `cap.reason = "context"` |
| The 100k limit is the `review` row of the runner's per-kind caps | `nodes/runner.py:91`, `master/controller/tokens.py:23` |
| The audits were spawned as `kind=review`, so they got the limits for reviewing a diff | `tasks.kind`, `launch_extra` in fleet.db |
| The 8-turn `review_exec.max_turns` is never applied: the installed `claude --help` has no `--max-turns`, so the runner leaves it out. The same holds for the stop run's `max_turns: 5` | `budget.py:87`, `runner.py:1995-1996, 2014, 2993`; `tasks.limits_applied.max_turns = null` |
| At the cap the runner resumed the session with "stop, commit, write a <=300-word handoff summary", so each audit wrote a handoff, not a report | `runner.py:101, 2988-3000`; `tasks.result` |
| Run 2 (`message_task`) resumed the same session, which already held over 100k tokens. It passed the cap on its first turn | `runner.py:4004-4052` (`--resume`); `jobs/<id>/prompt.2.txt`; `cap.turns = 1` |
| `t-ee197b2b`'s stored result is 1,861 chars and ends mid-sentence. The runner keeps up to 20,000 (`runner.py:437`); `wait_tasks` shows only the first 2,000 (`tasks.py:434`). Why it ends mid-sentence is UNVERIFIED (a stop run cut by `CAP_STOP_SECONDS = 300`, `runner.py:167`, is the likely cause) | `state.json`, `runner.py:2638` |
| The DeepSeek maps working alongside, scoped to `paths`, finished | `t-17cfe6c3` (32 turns), `t-116b359d` (24 turns) |

Anthropic's guidance points the same way. Keep context small and load files just in time. For large reads, split
the work across agents with their own contexts and have each return a short digest. Start a fresh window from
notes rather than carrying an overflowing session on. Tell the model what happens at the limit, but don't put
countdowns in front of Fable 5. Sources:
[context engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents),
[multi-agent research](https://www.anthropic.com/engineering/multi-agent-research-system),
[prompting best practices](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/claude-prompting-best-practices),
[prompting Fable 5](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-fable-5).

The real fix is R5: audits small enough not to hit a cap. R1 to R4 make a cap that is hit end in a usable report.

## 2. Requirements

### R1. An `audit` kind with its own caps
- Add `audit` to `budget.KINDS` and to `REVIEW_KINDS`. It gets the read-only `review_exec.tools` and no gate.
- Caps: `audit: {"turns": 60, "context": 150_000}` in `runner.DEFAULT_TOKEN_CAPS` and `tokens.DEFAULT_CAPS`.
  `LEAN_PROFILE_KIND["audit"] = "review"`. `CAP_FALLBACK_KIND` needs no entry: a kind's own caps win
  (`tokens.py:217`).
  - Why 150k and not 250k: the cap fires only after the turn ends and pending tools drain (`runner.py:2877, 2889`).
    The overshoot seen was 29–41%, so 150k can land near 210k, and the stop run then resumes that whole session.
    Whether fleet jobs load the profile's 200k auto-compact setting is UNVERIFIED; T8 records the real peak.
- Wall clock: `review_exec` gains an optional `task_minutes_by_kind` map; the default sets `{"audit": 45}`. Every
  other review kind keeps `task_minutes` (15).
- `DEFAULT_RULES` Fable kinds (`budget.py:42`) gain `audit`, so T1 passes on defaults.
- Every other list of kinds that names `final_review` (MCP `spawn_task` docs, UI kind pickers, Budget page
  validation, effort defaults) gains `audit`. The builder greps for `final_review` to find them all. It also lists
  every use of `REVIEW_KINDS` (round counting, independence, re-review delta, pipelines) in the commit message, with
  how `audit` behaves in each. Change none of those behaviours; only report them.
- Rule 0 still holds: an `audit` is a review, so Fable may run one. Fable never builds.
- **Rollout (fix round 1):** a runner that predates this change would run an `audit` with the build caps (no
  `LEAN_PROFILE_KIND["audit"]`). The runner now reports `kinds: ["audit"]` in `/health`; the controller keeps the
  field (`task_nodes.HEALTH_FIELDS`) and refuses `kind=audit` on a node that does not report it ("runner predates
  audit; update the runner"). `FLEET_TOKEN_CAPS` overrides that omit `audit` keep the audit's own default caps.
- **Owner action:** add `audit` to Fable's `kinds` (and to any other reviewer model) in the stored rules on the Budget
  page. The rules are versioned. The builder does not edit `fleet.db`.

### R2. Don't resume a session that is at or near its context cap
- The runner records `last_context` (input + cache read + cache creation of the latest assistant message) in the
  job state on every run, whatever stopped it.
- **Controller:** `continuation()` (the admission that both resume paths go through: `message_task` via
  `task_run._send_resume`, `task_run.py:726`; scheduled restarts via `capacity.restart_requeued`,
  `capacity.py:333`) refuses with reason `context_capped` when the task's `last_context` is at least 80% of its
  kind's context cap. A refused scheduled restart ends in error, not in a retry loop.
- **Runner backstop:** `message()` returns 409 with the same check and this text:
  `context_capped: this session is at its context cap; start a fresh task seeded with its report or handoff`.
- `message_task` (MCP) passes that text through unchanged.
- The builder greps for any other path that resumes a review session (pipeline re-review, stall handling) and
  lists it in the commit message. If one exists, the same refusal applies to it.
- Fleet-batch skill: next to the `message_task` line (`SKILL.md:146`), add the exception and the way to carry on:
  spawn a new task in the same `work_item`, seeded with `tasks.result` (the report or handoff) and only what is
  still needed.
- Builds are unchanged in practice: `auto_continue` already starts a fresh session (`task_run.py:377`).

### R3. Reviews end at a cap with a report, not a handoff
- New `REVIEW_STOP_INSTRUCTION` for every kind in `REVIEW_KINDS` (audit included):
  "Stop reading. Write your report now from what you have. Start with the verdict line, then the HIGH/MED/LOW
  findings, then anything else the brief asked for. Mark every part you did not reach NOT REVIEWED and every claim
  you did not check UNVERIFIED. Keep it under 15,000 characters. Do not commit."
  Verdict first matches `SKILL.md:115`, and it means a cut report still keeps the part that matters.
- **Verdict words.** The builder reads the verdict parser that `wait_tasks` uses and writes down its accepted words
  in the commit message. An audit uses the same words. A clean area is the approve word; an area with any HIGH
  finding is the changes word. No new vocabulary.
- **No tools on the stop run.** A review kind's stop run gets `--tools ""` (it exists in the installed CLI: "Use
  \"\" to disable all tools"). This is a build blocker, not a note. If `--tools` is missing on a node
  (`_has_flag`), the stop run is not sent and the job keeps its last text with `limits_applied.stop_run = "no_tools_flag"`.
  Changing tools on a resume probably drops the prompt cache, so the stop run reads the whole context once
  uncached (UNVERIFIED). That cost is accepted.
- **Time.** `max_turns: 5` on the stop run is not enforced (no `--max-turns`); only time bounds it. Review kinds get
  `CAP_STOP_SECONDS_REVIEW = 600`. On timeout the runner keeps the partial stdout and parses the last assistant
  text from it instead of dropping it (`runner.py:2974, 2999-3000` lose it today).
- **Where the report lands:** `tasks.result`, kept up to 20,000 chars (`runner.py:437`), returned whole by
  `task_status(full=True)`. The 15,000-char limit in the instruction leaves headroom. `wait_tasks` shows the
  parsed verdict and findings blocks, as now.
- **Plan mode.** Read-only Claude jobs run with `--permission-mode plan` (`runner.py:3795-3796`), which adds plan-file
  and ExitPlanMode instructions that compete with "write your report". For review kinds, which already get
  `--tools Read,Grep,Glob` (`runner.py:3827-3828`), drop plan mode and use the default permission mode. Other
  read-only jobs are unchanged.
- **Codex reviewers:** Codex takes no tools or turn options (`runner.py:2009-2010`), so for Codex R3 is the
  instruction only. Whether the runner ever caps a Codex job is UNVERIFIED (cap detection reads Claude-shaped usage).
- `STOP_INSTRUCTION` is unchanged for every other kind.

### R4. Remove a turn limit that isn't enforced
- Remove `max_turns` from `DEFAULT_RULES.review_exec`. The validator still accepts it in stored rules but drops it
  before it reaches the runner, and the Budget page says "ignored: review turn limits come from per-kind caps".
  Dropping it, not just labelling it, matters: `_has_flag` is per node (`runner.py:1995`), so a node whose CLI does
  have `--max-turns` would otherwise enforce 8.
- Turn limits for reviews come only from the runner's per-kind caps (R1 table), which the runner does enforce
  (`runner.py:2875`).
- `lead` keeps its own 30-turn limit (`task_admission.py:693-696`); out of scope.

### R5. A brief template for audits (skill text only)
In `.claude/skills/fleet-batch/SKILL.md`, add "Audit" under Brief templates:
- **Split the reading.** Any large input (a file over about 100 KB, a folder, a set of screenshots) goes first to a
  `map` task or a narrow `audit` with a short digest as its output. The writing task gets the digests, not the
  sources, and opens a source only to spot-check a claim.
- **Findings first.** Verdict line, then HIGH/MED/LOW findings, then the long sections.
- One audit task covers one area (product, function, security), not all of them.
- No token, turn or cost numbers in the brief (existing hygiene rule, SKILL.md:142).
- Use `kind="audit"`, never `review`, for anything that isn't a diff.

### R6. Correct the record (separate, owner's repo)
`tandem` is its own git repo, so an ai-fleet worktree build can't change it. Not part of the build. After merge the
orchestrator proposes the one-line edit to `tandem/docs/AUDIT-2026-12-05.md:22` ("both Fable tasks stopped at the
review context cap (100k tokens)", with a pointer to this spec) as its own small task.

## 3. Acceptance tests (written first, failing before the build)

| # | Test file | Case |
|---|---|---|
| T1 | `tests/test_budget.py` | `audit` is in `KINDS` and `REVIEW_KINDS` and in `DEFAULT_RULES` Fable kinds; a Fable spawn with `kind=audit` on defaults gets `review_exec` tools, `task_minutes` 45, and is not refused |
| T2 | `tests/test_tokens.py` | `DEFAULT_CAPS["audit"] == {"turns": 60, "context": 150000}`; the runner's `DEFAULT_TOKEN_CAPS` matches `tokens.DEFAULT_CAPS` for every kind |
| T3 | `tests/test_runner_caps.py` | a fake `audit` job at 120k context does **not** cap; at 150k it caps with `reason=context`; `last_context` is recorded on every run |
| T4 | `tests/test_runner_caps.py` + controller test | runner `message()` returns 409 `context_capped` for `last_context` ≥ 80% of cap, whether `cap.reason` is `context` or `turns`; below 80% it resumes. Controller `continuation()` refuses the same, and `restart_requeued` ends in error, not a retry |
| T5 | `tests/test_runner_handoff.py` | a capped `review` or `audit` stop run is sent `REVIEW_STOP_INSTRUCTION` with `--tools ""` and timeout 600; with no `--tools` flag no stop run is sent; on timeout the partial last text is kept; a capped `build` still gets `STOP_INSTRUCTION` |
| T6 | `tests/test_runner_handoff.py` | a review-kind read-only Claude job's command has no `--permission-mode plan`; a non-review read-only job still has it |
| T7 | `tests/test_budget.py` | `DEFAULT_RULES.review_exec` has no `max_turns`; stored rules with `review_exec.max_turns: 8` validate and the value is not passed to the runner |
| T8 | `tests/test_runner_*` | a 15,000-char report stored as `result` comes back whole from `task_status(full=True)` |
| T9 | `tests/test_onboard.py` | the embedded runner in `onboard.sh`/`onboard.ps1` matches `nodes/runner.py` (after `python3 nodes/build.py`) |
| T10 | manual, after merge | one real Fable `audit` on the Tandem function area finishes with a verdict line; peak context and turns recorded |

## 4. Out of scope
- Changing `review`'s own 100k/30 limits. Diff reviews were not what failed.
- Automatic fresh-session continuations for reviews (only builds have them). Revisit if R3 still leaves gaps.
- Tool-result clearing or compaction inside runs.
- Changing how other `REVIEW_KINDS` uses treat `audit` (R1 lists them only).

## 5. Delivery
- One build task, Sonnet, `kind=build`, worktree. It changes `nodes/runner.py`, so it re-embeds with
  `nodes/build.py`. Files: `nodes/runner.py`, `nodes/onboard.sh`, `nodes/onboard.ps1`, `master/controller/budget.py`,
  `master/controller/tokens.py`, `master/controller/task_run.py` (continuation), the kind lists found by grep (R1)
  including UI sources and the rebuilt `ui/dist`, `.claude/skills/fleet-batch/SKILL.md`, and the tests above.
- Review: Codex, `gpt-5.6-terra`, effort **high** (`nodes/runner.py` is in `reviews.security_paths`, `budget.py:89`).
- Owner after merge: add `audit` to the reviewer models' `kinds` in the stored rules on the Budget page.
- R6 follows as its own task in the tandem repo.
