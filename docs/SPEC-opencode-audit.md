# Spec: read-only `audit` kind for the DeepSeek builder (opencode)

Status: approved for build by the owner on 2026-12-06 ("Approve, build", decision 49 on the work item), with both
questions of section 7 answered. Work item: `session-audit-7e4448ff (2026-12-06)`.
Owner instruction (2026-12-06): "Change settings in the controller for opencode to kind=audit. In additions to what
permissions it has".

## 1. Why

The owner asked DeepSeek to do the in-depth pass of the session audit. The spawn was refused twice by the code, not
by a setting:

- `master/controller/task_admission.py:467-469`: any opencode task that is not `map` must use `auto-edit` or `full`
  mode ("opencode is build/fix only: use auto-edit or full mode").
- `master/controller/budget.py:26` and `:1342`: `OPENCODE_KINDS = ("build", "fix", "map")`, a hard rule that no
  `budget_override` lifts.
- `nodes/runner.py:674`, `:3541-3549`, `:3909-3913`, `:3989-4026`: the runner repeats both checks.

There is no Budget-page setting that admits it, so this is a code change plus one rule change.

## 2. Change

Opencode keeps `build`, `fix` and `map` exactly as they are and gains `audit`: a read-only review of something that is
not a diff (a transcript pack, a log, a document), as `docs/SPEC-review-caps-2026-12-05.md` R1 defines the kind.

An opencode audit runs the way a map runs (`docs/SPEC-opencode-map.md`): the OpenCode plan agent, no auto-approve, no
gate, the `wrote_files` backstop, and a cost cap. It differs from a map in that it needs no `paths` and its result is
findings, not a dependency map.

Still refused on opencode, unchanged: `review`, `re_review`, `final_review`, `security_review`, `test`, `merge`,
`benchmark`, `check`, `draft`, `lead`. Opencode is still never a fallback or handoff target and gets no automatic
continuations.

## 3. Files

| File | Change |
|---|---|
| `master/controller/budget.py` | `OPENCODE_KINDS` gains `audit`; default `opencode:*` rule gains `audit` in `kinds` and `max_cost_usd_by_kind.audit`; the refusal text at `:1342` names audit |
| `master/controller/task_admission.py` | an opencode `audit` must be `mode="read-only"`; other modes are refused; existing `audit_submit_checks` still runs |
| `nodes/runner.py` | same kind list; an opencode `audit` takes the map path (plan agent, no auto-approve, `wrote_files` check, no gate) without requiring `paths` |
| `nodes/onboard.sh`, `nodes/onboard.ps1` | re-embedded by `python3 nodes/build.py` |
| `master/mcp/server.py` | `spawn_task` docstring names audit for opencode |
| `CLAUDE.md`, `docs/OPENCODE.md` | "build/fix/map only" becomes "build/fix/map, plus read-only audit" |
| tests | see section 5 |

The live rule in `fleet.db` (`opencode:*`, rules v16) also needs `audit` in `kinds`, and
`max_cost_usd_by_kind.audit` of 0.50. The owner has said the build seeds this as a new rules version (section 7,
answer 2): the build adds a migration or seed step that writes the new version when the controller starts, and
leaves every other rule as it is.

## 4. Rules that must hold

- R1. An opencode audit can never write: a changed worktree fails the task as `wrote_files`, as for map.
- R2. An opencode audit never audits DeepSeek's own work: when `review_of` or `parent_id` points at a task built by
  opencode, it is refused (the "never reviewed by DeepSeek" rule).
- R3. Diff reviews stay refused on opencode. `audit` is not a way to relabel a review: an audit spawn that carries
  `review_of` a build task is refused on opencode with a message that names the routed reviewers.
- R4. The private-repo gate (`opencode.zero_retention_confirmed`) and the free-model refusal apply unchanged.
- R5. Cost cap per audit task: $0.50, the same as map (owner, section 7). Prompt size follows the existing audit limit;
  nothing new.
- R6. Old runners that do not know the kind refuse it cleanly ("kind must be build, fix or map"); the controller does
  not place an opencode audit on a runner whose reported version predates this change. If the runner reports no
  version the builder says so and the spec is amended rather than guessed. **Unverified**: whether runners report a
  version the controller can compare.
  Confirmed: runners report only the constant `VERSION = "2"` and a digest; placement uses the reported `kinds`
  capability list instead, so a runner without `audit` is refused without inventing a version comparison.

## 5. Acceptance and tests

Tests first, one file per process:

- T1. Controller admits `agent="opencode", kind="audit", mode="read-only"`; `dry_run` returns admitted.
- T2. The same spawn with `auto-edit` or `full` is refused with a message that says audit is read-only.
- T3. Opencode `review`, `re_review`, `final_review`, `security_review`, `test`, `merge` are still refused, with and
  without `budget_override`.
- T4. R2 and R3: an opencode audit pointing at an opencode build, or carrying `review_of` a build, is refused.
- T5. Runner: an opencode audit job uses the plan agent with no auto-approve and runs no gate; a job that changes a
  file ends `wrote_files`.
- T6. Existing opencode build, fix and map tests pass unchanged.
- T7. `test_onboard` passes (runner re-embedded).
- A1. The gate (`fleet-gate`) passes, run once by the runner.
- A2. After merge, controller and runner restart, and the rule change: one live `dry_run` of the session-audit spawn
  is admitted, then the two audit tasks from the work item run (the smoke test is the real job).

## 6. Pipeline

| Step | Who | Notes |
|---|---|---|
| Build | controller's choice (`model="auto"`), `kind="build"`, worktree | Claude accounts were limited on 2026-12-06 morning; check `fleet_status` first |
| Gate | runner | once |
| Review | Codex (`gpt-5.6-terra`, high), `kind="security_review"` | It widens an admission hard rule, so it is security-sensitive |
| Merge, restart | orchestrator | `--no-ff`; restart controller, runner and MCP server |
| Rule change | the build's seed (owner, section 7) | `opencode:*` gains `audit`, cap $0.50, as a new rules version; the orchestrator confirms it live after the restart |
| DeepSeek audit pass | the fresh `deepseek-audit` session | brief already stored on the work item |

Rollback: revert the merge, restart, remove `audit` from the rule.

## 7. Questions for the owner (answered 2026-12-06)

1. Cost cap for an opencode audit: $0.50 per task like map, or another figure?
   **Answer: $0.50 per audit task.**
2. The live Budget rule (`opencode:*` gains `audit`): will you change it on the Budget page, or may the build seed it
   as a new rules version?
   **Answer: the build seeds it as a new rules version.**

One approval covers the build, the security review, the merge on a green gate, the restarts, the rule seed and the
DeepSeek audit pass.
