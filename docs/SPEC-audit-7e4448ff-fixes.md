# Spec: fixes from the audit of orchestrator session 7e4448ff (V1 to V10)

Status: approved by the owner on 2026-12-06 ("spec and build all"): build each part, merge on a green gate and an
approving review, install and restart. One owner report at the end; no question per part.
Date: 2026-12-06. Work item `audit-7e4448ff-fixes`. Source: `docs/research/session-audit-7e4448ff/AUDIT.md`,
section 5 (19 recommendations; numbers below are that table's).

## 1. What is already on main (nothing is built for these)

Checked against main `c3b821b`.

| Rec | Change asked for | Already covered by | Left over |
|---|---|---|---|
| 2 | Free-space check, integrity check, scheduled backup, alert | `master/controller/disk_guard.py` (`fleet.disk_low`, `quick_check` at start and every 6 h, `backup_if_due`, single instance) | Backup destination off the system disk is an owner question (U4) |
| 3 | Build `review-caps-spec` R1 to R6 | Commits `209eb10`, `3e715e9`, `65403da` on main (R1 to R5) | R6 is the owner's repo. The plan item `review-caps-spec` may still read open: V10 closes it if so |
| 8 | Claim queue or "merge on my behalf" | Guard claims per work item (`a061b02`): merges belong to the item's holder, explicit handover with `FLEET_CLAIM_RELEASE` | None |
| 12 | Push main | Owner's | Owner pushes |

Partly covered, with the rest in a part below: rec 1 (resume loop and leader exist; V6 proves the parity),
rec 14 (wait clamp at 1500 s is on main, S2; V3 does the rest), rec 7 (T4 widened the worker Bash rules; V7).

## 2. Facts checked (main `c3b821b`)

- The merge guard checks the gate only: `gate_state(task) == "passed"` and the gate commit equals the branch head
  (`.claude/hooks/orchestrator_guard.py:456-467`, `:499-507`). It reads no review verdict.
- The guard has no rule for `git stash` or for writes under `~/.ai-fleet/worktrees` (no match for `stash` or
  `worktrees` in the file).
- The guard's first word on compactions is at the second one (`handle_compaction`, `:232-247`); the refusal follows
  at the third and at every spawn after the second. Nothing is said at the first.
- `stage` refusal has no example: `task_admission.py:550`. `report_activity` names no valid labels: `live.py:154`.
- `dry_run` returns before budget and placement: `PREFLIGHT_NOT_CHECKED = ["budget", "placement"]`
  (`task_admission.py:326`, `:448-450`).
- `wait_tasks` builds its answer from the rows the controller returns; an id the controller does not return has no
  entry (`master/mcp/server.py:722-770`).
- `clock()` prints "6:09 AM" with no date or zone (`budget.py:681`, `lineage.py:208`); the slot message uses it
  (`task_run.py:769`). A slot deferral sets `until = now + 60` (`budget.py:1600`), which is the retry tick, not an
  estimate.
- A scheduled resume calls `tasks.continuation(task, resume=True)` (`handoff.py:724-728`). Whether that admits
  every task the spawn rule admits is **unverified**; V6 starts with the test that decides it.
- Task rows carry `session_id` (`store.py:29`) and `presence.py` keeps `last_seen` per session. Whether
  `session_id` is the orchestrator's session or the worker's is **unverified**; V6 checks before it builds.
- Whether a slot wait still shows as `blocked` after slot-reroute (`9e04c9c`) is **unverified**; V4 starts with the
  test that decides it.
- No recorded field ties a review verdict to the commit it reviewed (no match for `reviewed_commit` or
  `review_commit`).

Rule for the unverified points: the part's first test states the gap. If that test passes on main unchanged, the
builder reports "already covered", commits the test only, and builds nothing else for that point.

## 3. Build tasks

One build task per part. Tests first, in the test file named. Tests run one file per process.

### V1. A merge needs an approving verdict on the branch's tip (rec 13; HIGH)

Files: `master/controller/` (review record and task read), `.claude/hooks/orchestrator_guard.py`,
`tests/test_orchestrator_guard.py`, one controller test file.

1. When a review-kind task (`review`, `re_review`, `final_review`, `security_review`) settles, the controller
   records on the reviewed task (`review_of`, else `parent_id`): the verdict (`APPROVE`, `CHANGES` or `none` when
   no verdict line parsed), the reviewer task id and the reviewed branch's head commit at spawn time.
2. `GET /api/tasks/<id>` returns that as `review: {verdict, by, commit}` (latest review wins).
3. The merge guard, after the gate checks, refuses a merge of `fleet/<task-id>` unless `review.verdict` is
   `APPROVE` and `review.commit` equals the branch head. Messages name the case: no review, `CHANGES`, `none`,
   or "reviewed commit is not the head".
4. Waiver: `FLEET_REVIEW_WAIVER="<reason>"` on the merge command, recorded like the gate waiver
   (`record_waiver`). This is the route for a review that ran in-session and has no task.
5. Controller unavailable: as today for the gate (allow, with the note).

Acceptance: a merge after `CHANGES` is refused; after an `APPROVE` on an older commit is refused; after `APPROVE`
on the head passes; a waiver passes and is recorded; a review with no verdict line stores `none`.

### V2. Guard: owner edits, builder worktrees, and an early word at the boundary (recs 18, 4)

Files: `.claude/hooks/orchestrator_guard.py`, `tests/test_orchestrator_guard.py`. Runs after V1 (same file).

1. Refuse `git stash` (bare, `push`, `save`, `-u`) in a checkout that is not under `~/.ai-fleet/worktrees`.
   `git stash list` and `show` stay allowed. Message: commit to a branch or use a worktree; the owner's edits are
   not moved.
2. Refuse Write, Edit and `git add|commit|merge|rebase|reset|checkout --` whose target is under
   `~/.ai-fleet/worktrees/<task-id>` while that task's state is `working` or `queued`. Controller unavailable:
   refuse (a second writer is the worse error).
3. At the first compaction, say (context message, not a refusal): one more compaction ends spawning; `put_plan`
   at the next batch boundary and start a fresh session.
4. When a session's first spawn names a second work item, say the same, once per session.

Acceptance: one test per rule, both directions (refused case, allowed case).

### V3. `wait_tasks` answers for every id (rec 14)

Files: `master/mcp/server.py`, the controller's wait route if the row is dropped there, `tests/test_mcp_*.py`.

1. Every id asked for has one entry in the answer. An id the controller did not return gets
   `{"id": ..., "state": "unknown", "reason": "not returned by the controller"}`. `states` is never empty when ids
   were given.
2. A settled review-kind task whose result has no verdict line shows `"verdict": "none"`, never an empty string or
   list.
3. No progress messages are added: the 1500 s clamp (S2) already keeps the wait under the client's timeout. The
   test asserts the clamp.

### V4. A slot wait is not `blocked`, and times say when (rec 15)

Files: `master/controller/budget.py`, `task_run.py`, `lineage.py`, `live.py`, one test file. No new task state
(a new state is a wire change; the console and the runner would both need it).

1. First test: a task deferred for a slot is `queued` with a queued reason, never `blocked`, in `task_status`,
   `wait_tasks` and the "needs you" count. Fix where it is not.
2. A slot deferral's message carries no time ("waiting for a codex slot"); "try again after" is used only when
   `until` is a provider reset.
3. A reset time is printed with date and zone when it is not today, and with the zone always
   ("7 Dec 9:00 AM SAST", "7:00 PM SAST").

### V5. Refusals teach, and `dry_run` means admitted (recs 5, 6)

Files: `master/controller/task_admission.py`, `live.py`, `budget.py` (the opencode mode message only), tests.

1. `stage` refusal adds an example: `e.g. "wave-1-build"`.
2. `unknown account label X` lists the valid labels.
3. The opencode mode refusal names the kinds opencode runs and the mode each needs.
4. `dry_run=True` runs the kind, mode and budget admission checks and the placement choice, creating nothing
   (no row, no slot taken, no claim). The answer keeps `ok`, and `not_checked` holds only what truly was not run.
   A refusal comes back with the same status and text as the real spawn.

Acceptance: for each refusal reachable at spawn in `task_admission.py`, the dry run and the real spawn agree.

### V6. Resume parity and an alert when the orchestrator is gone (recs 16, 17, 1)

Files: `master/controller/handoff.py`, `presence.py`, `live.py`, tests. Runs after V5 (`live.py`).

1. Parity test first: for each paid model rule in the default rules (Fable on its listed account, Opus, Sonnet,
   Codex), a task admitted as a spawn is admitted by `continuation(resume=True)` under the same rules, account
   and budget state. Fix the difference if the test fails; if it passes, commit the test only.
2. Alert `fleet.orchestrator_stale` on Live and in `fleet_status`: a work item with tasks in `queued`, `working`
   or `review`, or with a resume scheduled, whose orchestrator session has not been seen for 30 minutes
   (`FLEET_ORCH_STALE_MINUTES`). Cleared when the session is seen again or the item has no live work. One event
   per state change. If no orchestrator session is recorded per task or item today, record the session that
   spawned (the MCP bridge already reports presence); say so in the report.

### V7. A task that cannot use its tools ends at once (rec 7)

Files: `nodes/runner.py` (then `python3 nodes/build.py`, commit `onboard.sh` and `onboard.ps1`), tests.

When a run's first five tool calls are all refused by policy, or ten refusals come in a row at any point, the
runner stops the run and the task fails with reason `tools_denied` and the refused commands (first five, no
arguments beyond 80 characters). No resume or handoff is scheduled for that reason. Applies to every agent.
Admission does not read the brief for denied tools: a brief is free text.

### V8. Leftover worktrees show in `fleet_status` (rec 11)

Files: `master/controller/` (status), `master/mcp/server.py` (trimmed view), tests. Runs after V3 (`server.py`).

`fleet_status` reports `leftover_worktrees`: the count and the first ten ids of worktrees under
`~/.ai-fleet/worktrees` whose task is `done` or `cancelled`, or has no task row. Read-only; nothing is deleted.

### V9. Rule text (recs 4, 6, 10, 11, 19; docs only)

Files: `CLAUDE.md`, `.claude/skills/fleet-batch/SKILL.md`. Each rule carries its reason and this audit's path.

- First task of a wave goes out with `dry_run` first; the rest follow only when it is admitted (after V5 is on
  main the rule says "admitted", before it says "passes the checks it runs").
- `task_status` before `message_task`: message only a task that is settled and resumable.
- Cleanup (`complete_task`, `cleanup_task`) in the same turn as the merge.
- No more spawns for one model in a wave than its free slots in `fleet_status`.
- A refused spawn is never re-sent unchanged; a different owner instruction does not make the same call pass.
- After each `put_plan`, propose a fresh session.
- Read `task_log` or `task_status(full=True)` when a review's verdict is empty; never merge on an empty verdict.

The orchestrator installs the skill copy in `~/.claude/skills/fleet-batch/` by hand after the merge.

### V10. Close the old rows (rec 9; orchestrator, no build)

List tasks in `capped`, `failed`, `interrupted` and `blocked`. For each `capped`, `failed` or `interrupted` row
whose branch is an ancestor of main: `complete_task(accept_partial=..., reason="work merged as <commit>")`, then
`cleanup_task`. `blocked` rows are listed for the owner and left alone. Rows whose branch is not on main are
listed and left alone. Set the plan item `review-caps-spec` to `done` if it is open (section 1).

## 4. Pipeline

- Wave A, in parallel: V1, V3, V5, V9. Wave B: V2 (after V1), V4, V6 (after V5), V7, V8 (after V3).
- Builders: Sonnet or Opus when a Claude account is free; else Codex (`gpt-5.6-terra`, medium) for V1, V2 and V7,
  DeepSeek for V3, V5, V8 and V9 (bounded). Fable never builds.
- Review: one reviewer per part, never the builder's model. V1 and V2 are security-sensitive (they are the merge
  gate): Codex when Claude built, Opus when Codex built. DeepSeek builds are reviewed by Codex, or Claude when
  Codex is limited.
- Merges one at a time, each on a green gate. After V1 is installed its own rule applies to every later merge.
- One Codex final review over the whole batch before the last merge, then restart the controller and the MCP
  bridge, and `python3 nodes/build.py` if V7 changed the runner.
- Install of guard changes (V1, V2): the hook file is read from the repo checkout, so the merge is the install.
  The owner is told in the report, since the guard binds the owner's own sessions too.

## 5. Owner actions (nothing is built)

- Push main (rec 12).
- Backup destination off the system disk (rec 2, U4).
- The `blocked` rows V10 lists.
- Outside the fleet, from C17: the `tdd-guard` hook fails closed when its own model call fails.

## 6. Not in this spec

- A new `waiting_slot` task state (V4 uses `queued` with a reason instead).
- Admission that reads a brief for denied tools (V7 fails fast instead).
- Progress messages from `wait_tasks` (the clamp covers the abort).
