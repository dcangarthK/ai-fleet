# Spec: guard hardening and shutdown leftover (2026-12-07)

Work item: `guard-hardening-2026-12-07`. Owner approval: decision 67 on `final-review-2026-12-07`
("Push main and attend to the rest in your list", 2026-12-07). One approval covers spec, build, merge on a
green gate and an approving review, and making it live.

Source: Codex final review `t-ff14717a` (CHANGES), findings HIGH 3 and MED 2, which decision 62 left to the
owner, plus two merge bypasses reported after fix round F1 (`226319e`). Line numbers below come from that
review and predate F1; the builder checks the current lines before editing.

## Part G0: merge the waiting guard branch first

`fleet/t-d8db5f2b` (head `745266b`, G LOW-8: fence a superseded session by the merged task's item) is
approved (in-session Opus, activities `a-a38ae770` CHANGES then `a-6e8b39fa` APPROVE) and its gate passed at
head, but its base is `74535ce` and main has since changed the same file in F1. `git merge-tree` reports no
textual conflict (checked 2026-12-07 on main `226319e`).

Acceptance:
1. The branch is merged into main with `--no-ff` before G1 starts, so G1 builds on it.
2. `python3 -m unittest tests.test_orchestrator_guard` passes on the merged tree before the merge commit is
   kept. If it fails, the merge is undone and the failure goes to the G1 builder as part of its brief.
3. The merge names the review activity in a `FLEET_REVIEW_WAIVER` (the review was in-session, so it has no
   task; SPEC-audit-7e4448ff-fixes V1.4).

## Part G1: the guard fails closed when it cannot verify a fleet merge (HIGH 3)

Today `.claude/hooks/orchestrator_guard.py` allows `git merge fleet/t-…` when the controller cannot be
reached ("controller unavailable; allowing merge"). Downtime, or one slow answer, is then a gate and review
bypass. It was seen live: the F1 merge on 2026-12-07 printed that line while the controller was answering
MCP calls. The task lookup uses a 1.0 s timeout; a slow answer under load is the likely cause, unverified.

Required behaviour:
1. A merge of a `fleet/t-<id>` ref is refused when the task record cannot be read. The refusal names the
   task id and the error.
2. Before refusing, the lookup is tried three times with a 3 s timeout each, so one slow answer does not
   refuse a good merge.
3. An owner escape exists for a controller that is really down: `FLEET_OFFLINE_MERGE_WAIVER="<reason>"` in
   the command's environment allows the merge and appends a line (time, task id, reason) to
   `~/.ai-fleet/merge-waivers.log`. An empty reason does not count.
4. Everything else the guard does when the controller is down stays as it is (builder-worktree edit checks,
   item claims): this part changes merges only.

Tests (`tests/test_orchestrator_guard.py`): the existing test that asserts the merge is allowed
(about line 716) is replaced by: refused with no waiver; allowed and logged with a waiver; refused with an
empty waiver; allowed without a waiver when the second attempt answers.

## Part G2: two indirect merges the guard misses

Reported after F1, both unverified against `226319e`: the builder first writes a failing test for each and
drops any that already pass.
1. Command substitution: `echo $(git merge fleet/t-x)` and the backtick form.
2. A pull of a local fleet ref: `git pull . fleet/t-x` (also `git pull <path> fleet/t-x`).

Required behaviour: each is treated as a merge of that fleet task and gets the same checks. Where the guard
cannot tell which ref an indirect form merges, it refuses (the F1 rule, fail closed).

Tests: one refused and one allowed case per form.

## Part C1: `loopheal.kick()` is cancelled at shutdown (MED 2)

`master/controller/task_run.py:676` starts `loopheal.kick()` outside the list of background tasks that
`master/controller/controller.py:579-596` cancels at shutdown, and `master/controller/loopheal.py:383-390`
can be inside a `to_thread` pass. A shutdown in that window leaves it unreported and the watchdog can
`os._exit()` during its write or restart.

Required behaviour:
1. The kick task is tracked, so shutdown cancels it and waits for it within the existing shutdown budget.
2. No new kick starts after shutdown has begun.
3. A pass already in its thread is reported in the shutdown log if it outlives the budget; no new timeout
   values.

Tests (`tests/test_controller_shutdown.py`): a kick in flight at shutdown is cancelled and awaited; a kick
requested after shutdown began does not start.

## Build plan

| Task | Files | Builder | Reviewer |
|---|---|---|---|
| G0 | merge only | orchestrator, by hand | already reviewed |
| G1 + G2 | `.claude/hooks/orchestrator_guard.py`, `tests/test_orchestrator_guard.py` | Sonnet | Codex, `security_review` |
| C1 | `master/controller/task_run.py`, `controller.py`, `loopheal.py`, `tests/test_controller_shutdown.py` | Sonnet | Codex, `review` |

G1 + G2 is one task: same two files, sequential edits. C1 touches other files and runs in parallel. Gate:
`fleet-gate`. After both merges: one Codex final review, a controller restart for C1 (no jobs running), and
the item is set to `done`.

## Out of scope

Budget rules (adding `test` to a model's kinds is the owner's, on the Budget page). `FLEET_BACKUP_DIR` (the
owner names the directory). The first HIGH of `t-ff14717a` (`g=git; $g merge …`) and `starting` builders:
fixed in F1.
