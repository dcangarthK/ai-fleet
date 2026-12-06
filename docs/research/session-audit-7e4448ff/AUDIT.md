# Audit of orchestrator session 7e4448ff (2026-12-03 to 2026-12-06)

Status: **Fable pass only; the DeepSeek pass was refused by the controller.** The owner asked for DeepSeek to do
the in-depth audit and Fable to document it. A fresh session tried the spawn on 2026-12-06 and the controller
refused it: opencode is admitted for build, fix and map only, so an `audit` task cannot run on it (section 6).
This document holds what Fable verified from the evidence pack. Whether and where the in-depth pass runs is now
an owner decision (section 7).

Evidence: `timeline-part1-dec03-04.txt` (P1) and `timeline-part2-dec04-06.txt` (P2) in this folder, cited as
`P1:<line>` and `P2:<line>`, and `session-stats.txt`. Timeline times are UTC; local time is UTC+2. Anything not
checked against the pack or the code is marked **unverified**.

## 1. The session in numbers

| Measure | Value |
|---|---|
| Span | 2026-12-03 17:37 UTC to 2026-12-06 08:05 UTC, one chat |
| Cache-read tokens | 191.2 M (output 1.78 M, cache creation 14.4 M) |
| Compactions | 28 |
| Owner messages | 37 |
| `spawn_task` | 78 calls, 15 refused or errored |
| `message_task` | 31 calls, 10 errored |
| `cancel_task` | 17 |
| `wait_tasks` | 62 calls, 4 errored |
| `record_decision` | 9, all from 2026-12-05 on |
| `put_plan` / `get_plan` | 6 / 4 |

Work items carried in the one chat: Fable account allowlist; the controller-intelligence and dashboard specs and
builds (C1-C10, D1-D9); dashboard fixes 2 (E1-E7); the fleet.db recovery; the npm audit bumps; the UI major
upgrades; this audit. That is at least six work items in one conversation.

## 2. What went right

1. **The Fable account rule was built the careful way.** Spec, owner approval, build, Codex security review, and a
   negative smoke test that proved Fable is refused where it is not listed (P1:7 to P1:44). The refusal text seen
   later (P1:210) is that rule working.
2. **Guard refusals were respected.** The repo-claim guard refused two spawns and one merge (P2:290, P2:297,
   P2:305). The orchestrator stopped, reported, asked the owner and waited for the claim to lapse. It did not edit
   the guard or its state file, and did not relabel a kind after a budget refusal (P1:376).
3. **The database recovery was non-destructive.** The corrupt file was kept, the recovery ran on a copy, integrity
   was checked before the swap, and both the recovery and the row repair waited for the owner's "yes" (P2:159 to
   P2:189).
4. **Reviewers were independent of builders** in every round checked: DeepSeek builds went to Codex, Sonnet builds
   to Codex or Fable, and the one waiver was the owner's and was recorded.
5. **Decisions were recorded from 2026-12-05 on** in the same turn as the owner's answer (P2:178, P2:298, P2:312).
6. **The UI upgrade spec was specific enough to verify**: exact version pins, seven acceptance criteria, and a
   click-through list that was then run (T4 to T9 passed).
7. **The owner's uncommitted files were never staged**, across about thirty merges.
8. **Policy refusals of `npm install` went to the owner** instead of being worked around (P2:215, P2:247).

## 3. What the orchestrator missed (fleet management)

Ranked by cost to the owner.

### O1. It stopped at a usage limit with a deadline open (HIGH)

At 23:43 UTC on 2026-12-03 the orchestrator's own account hit its limit. It wrote a wrap-up saying wave 1 was built
but not reviewed, and stopped (P1:183, P1:184). Nothing ran for four hours until the owner came back at 03:55 UTC
(P1:186) and said what should have happened: timers, slot management, resuming at the reset. No wake-up had been
scheduled; `CronCreate` was used once in the whole session. Both deadlines (06:00 and 07:00 local) were missed.
The owner's instruction was "No input required from me" (P1:88).

Learning, now in CLAUDE.md ("Never end a turn with work owed and a known reset time"): the rule exists, but it
depends on the orchestrator having turns left. The real fix is in the controller (C1).

### O2. One chat for three days and six work items (HIGH)

28 compactions and 191 M cache-read tokens. The master instructions say one chat per batch, and name a 107 M
session on 2026-11-16 as the incident behind the rule. This session was nearly twice that. Thirteen of the
compactions fell in the first twelve hours (P1:26 to P1:325), each one a chance to lose state; the stage-format
error below repeated after one.

The orchestrator never proposed a fresh session at a batch boundary. Each "Approve, build it" from the owner was a
natural break (P1:7, P2:11, P2:192, P2:205).

### O3. The same refusal hit twice (MED)

Five spawns were refused on 2026-12-03 for "stage must be 1-24 lowercase letters, digits or dashes" (P1:115 to
P1:123). On 2026-12-05 four more were refused for the same reason (P2:110 to P2:116). The lesson was not written
anywhere that survives a compaction. Same pattern with `report_activity`: four different guesses at the account
label, all refused (P1:63, P1:65, P2:286, P2:289), and the valid labels were never looked up.

### O4. Waves were sent in parallel without `dry_run` (MED)

The five stage refusals were one mistake multiplied by five because the wave went out in one message with no
dry run first. The Opus build refusal (P1:127) and the Codex `re_review` refusal (P1:376) were both knowable from
the Budget page before spawning.

### O5. Tasks were cancelled and merged by hand instead of being diagnosed (MED)

17 `cancel_task` calls. In the 2026-12-04 build night, builders sat in `working` on a gate that never ended; the
orchestrator waited out the timeout, cancelled them and merged their branches into integration worktrees itself.
That got the work in, but it left eight or nine rows in blocked, capped or failed state that cannot be closed over
MCP, and the cancelled builders read as failures on the dashboard although their work is on main. The stuck gate
was a runner bug (C3); it was reported only after several tasks had been lost to it.

### O6. `message_task` was sent to tasks that could not take it (LOW)

Ten errors: messaging a working task (P1:198, P1:199, P1:366, P2:75), a cancelled task (P1:262), and tasks waiting
for a slot (P1:220, P1:224, P1:233, P2:147). `task_status` before the message would have avoided each.

### O7. The session ended mid-wait with no hand-over (MED)

On 2026-12-05 the session stopped at 06:29 UTC with a DeepSeek task waiting for a slot until 08:30 (P2:147). The
next thing in the timeline is the owner's "?" at 14:49 (P2:152), by which time the database had been malformed for
an unknown period and the controller was answering 500 (P2:158). No wake-up was set for 08:30.

### O8. Cleanup was done only when asked (LOW)

23 worktrees and their branches stayed until the owner said "clean up your worktrees and branches" (P1:406). Two
more branches were left until the owner asked again (P2:333).

### O9. Final Codex review was skipped for some batches (LOW)

The pipeline's step 7 ran for the controller-intelligence batch and dashboard-fixes-2. The npm bumps and the UI
major upgrades merged on a round review only. For the UI upgrade the owner had allowed Fable in place of Codex;
for the non-major bumps no final review ran. **Unverified** whether the owner would count those as needing one.

### O10. Main is 358 commits ahead of the remote (LOW, owner's)

Pushing is the owner's. It was listed in every wrap-up but never raised as a risk in its own right: one disk
failure away from losing the work, on a disk that was 97% full when the database broke.

## 4. What the controller missed

### C1. No server-side continuation when the orchestrator stops (HIGH)

When the orchestrator's account ran out (O1), nothing in the controller carried the batch on. The scheduled
resumes that did exist were refused at admission: "fable is paid: refused (owner override only)", state `left`
(P1:210), and the controller log counted "scheduled resumes failed" (P1:206). A resume the controller itself
scheduled was treated as a new paid spawn needing the owner. A batch with approved work items, a stored plan and a
known reset time should be resumable by the controller without a chat.

Part of this was built later (leader, lead tasks, reroute on limit, rules v15 and v16). **Unverified** whether a
scheduled resume of a Fable review now passes admission.

### C2. Slot-full waits queue instead of rerouting (HIGH, since fixed)

"waiting for a claude:claude-sonnet-* slot (try again after 6:09 AM)" while other allowed models were free
(P1:220 to P1:233), and the same for opencode (P2:147). Fixed by slot-full-reroute (main `9e04c9c`); the live check
is owed after the Claude resets on 2026-12-07.

### C3. The runner's gate could hang forever (HIGH, since fixed)

Builders stayed `working` with the agent exited and the gate showing `running`. The controller had no timeout that
turned this into a settled state, so `wait_tasks` ran to its 1800 s limit and the orchestrator cancelled by hand
(O5). Fixed in the controller-intelligence batch ("gate always ends"); the runner was restarted by the owner
(P1:406).

### C4. Refusals arrive one at a time, at spawn (MED)

- `stage` format is validated only at spawn, with no example in the message (P1:115).
- `report_activity` says "unknown account label" without listing the valid ones (P1:63).
- The Codex kind refusal does suggest an alternative (P1:376); the others should do the same.
- `complete_task` on a task already done is a 409 (P1:34) where a no-op would do.
- `spawn_task(dry_run=True)` does not check budget or placement (its answer lists them under `not_checked`), and
  it does not run the opencode mode check either. On 2026-12-06 the dry run for this audit's DeepSeek task answered
  `ok: true` and the real spawn was refused a moment later (section 6). A dry run that passes says little about
  whether the spawn will be admitted.
- The opencode mode refusal says "use auto-edit or full mode". For a kind opencode never runs, that advice leads
  to a second refusal (`budget.py:1343`). The message should name the allowed kinds.

### C5. The orchestrator cannot close its own leftovers (MED)

Capped, failed and blocked rows whose work is merged need `accept_partial`, which the MCP did not expose at the
time. They pile up as "needs you" on the dashboard and the owner has to clear them. `accept_partial` is now on
`complete_task`; the old rows are still open.

### C6. Fable reviews cap before giving a verdict (MED)

Four Fable reviews capped (t-cd483ce5, t-b7fc35b1, t-a7fdb919, t-366ff08e). Each cost a paid run and produced no
verdict. Spec `docs/SPEC-review-caps-2026-12-05.md` (R1 to R6) covers it and is not built: the work item
`review-caps-spec` is still open.

### C7. The database had no protection against a full disk (HIGH)

fleet.db went malformed after a disk I/O error with the disk at 97% (P2:158). The controller kept serving 500s
with no alert; the owner found it. There was no free-space check, no periodic backup and no integrity check at
start. A runbook now exists on a branch (`fleet/t-6bbd313b`, not merged); the backup destination is an open owner
question.

### C8. DeepSeek tasks get every shell call refused on master (MED)

t-e0409e76 ran 30 minutes and did nothing because fleet policy denies it `git merge` and `npm` (P2:263 to P2:277).
Admission accepted a fix task whose brief needed both. Either admission should refuse a brief that needs denied
tools, or the task should fail on the first refusal, not at the timeout. Cause of the blanket shell refusal on
2026-12-05 is **unverified**.

### C9. The repo-claim guard blocks without a queue (MED)

The guard did its job (section 2, item 2), but a 30-minute idle TTL that is renewed by every tool call of the other
session meant this session waited hours to make one merge (P2:290 to P2:313), and in the end the other session did
the merge. There is no way to ask the claimant to do a small merge, and no queue. The plan item then changed under
this session (P2:331).

### C10. The gate was lost for a finished build (MED)

The runner lost the gate result for t-c3c81336, so a branch that passed in-session needed an owner waiver to merge
(P2:311, P2:312). Cause **unverified**.

### C11. Supporting services fail silently (LOW)

The gateway was down with "Connection refused" (P2:8) and `wait_tasks` hit the MCP timeout twice. Neither raised an
alert the orchestrator could see in `fleet_status`.

## 5. Recommendations, ranked

| # | Change | Where | Covers |
|---|---|---|---|
| 1 | Controller resumes an approved batch at a reset without a chat; a resume it scheduled is not a new paid spawn | controller | O1, O7, C1 |
| 2 | Free-space check, start-up integrity check and a scheduled backup for fleet.db, with an alert | controller | C7 |
| 3 | Build `review-caps-spec` (R1 to R6) | controller | C6 |
| 4 | Guard: count work items and compactions and tell the orchestrator at the batch boundary, before the refusal; the orchestrator proposes a fresh session after each `put_plan` | guard, orchestrator rules | O2 |
| 5 | Every 400 names the valid values or an example (`stage`, account labels) | controller, MCP | O3, C4 |
| 6 | `spawn_task` with `dry_run` for the first task of a wave; rule in the fleet-batch skill. `dry_run` must also run the kind, mode and budget admission checks, or the rule gives false comfort (section 6) | skill, controller | O4, C4 |
| 7 | Admission refuses, or the runner fails fast, when a brief needs tools the agent's policy denies | controller, runner | C8 |
| 8 | A claim queue or a "merge on my behalf" request between sessions | guard | C9 |
| 9 | One-off: close the old capped, failed and blocked rows whose work is on main | owner or admin task | O5, C5 |
| 10 | `task_status` before `message_task`; rule in the skill | skill | O6 |
| 11 | Cleanup in the same turn as the merge; a leftover-worktree count in `fleet_status` | skill, controller | O8 |
| 12 | Push main | owner | O10 |

Recommendations 1, 4 and 5 answer the owner's point of 2026-12-04: the orchestrator should not need reminding.
Each moves a rule out of prose and into a check.

## 6. Why the DeepSeek pass did not run

1. `spawn_task` (dry run, `agent=opencode`, `kind=audit`) was refused by `.claude/hooks/orchestrator_guard.py`:
   "this session already drives session-audit-7e4448ff (2026-12-06); put_plan, then start a fresh session". The
   rule is `orchestrator_guard.py:180`: no spawns from a session with two or more compactions. This session has 28.
   The refusal is correct and was not retried.
2. Budget admission was never reached, so whether the rules admit `audit` for opencode is **unverified**. The
   `spawn_task` description lists opencode as build, fix and map only.
3. The pack is untracked, and the main checkout is on `orch/review-of-indep`, which belongs to another session. A
   fleet worktree would not see the pack. A fresh session must either commit the pack on main first or put each
   timeline part in the prompt (45 KB and 37 KB, each under the 60 KB limit).

The guard message is itself a small finding: the compaction branch reuses the "already drives X" wording, which
names the same item twice and does not say that compactions are the reason.

### Second attempt, from a fresh session (2026-12-06, about 11:10 SAST)

Points 1 to 3 above describe the first attempt. A fresh session then tried again, on `main`, with each timeline
part inlined in its own prompt.

1. `fleet_status` showed opencode `ok` with 0 of 2 slots in use (budget rules version 16).
2. The dry run (`agent="opencode"`, `model="deepseek-v4.1-flash"`, `mode="read-only"`, `kind="audit"`,
   `stage="deepseek-audit"`) answered `ok: true`. It checked `work_item`, `repo`, `duplicate`, `allowed_roots` and
   `supersedes` only, and listed `budget` and `placement` under `not_checked`.
3. The real spawn of part 1 (stats plus the first timeline, a prompt of about 47 KB) was refused:
   **`error 400: opencode is build/fix only: use auto-edit or full mode`**. No task was created. Part 2 was not
   sent.
4. The refusal comes from `master/controller/task_admission.py:469`: an opencode task that is not a `map` must be
   in `auto-edit` or `full` mode. Changing the mode would not help: `master/controller/budget.py:1343` refuses any
   opencode kind outside build, fix and map ("opencode is reserved for build/fix only (plus read-only map);
   {kind} tasks never run on it"), and the comment above it says `budget_override` never lifts that. The second
   refusal was read in the source, not exercised.
5. The refusal was treated as final. The kind was not relabelled, the mode was not changed, nothing was retried
   and opencode was not run outside the fleet. This settles point 2 above: the rules do not admit `audit` for
   opencode.

## 7. DeepSeek findings

None: the pass did not run. The refusal that stopped it is
`error 400: opencode is build/fix only: use auto-edit or full mode` (section 6, second attempt).

The request "DeepSeek audits in depth" conflicts with the fleet's own rule that DeepSeek does bounded build, fix
and map work only (`CLAUDE.md`, "DeepSeek builder"). The owner's options:

| Option | What it takes | Cost and reversibility |
|---|---|---|
| A. Admit opencode for a read-only `audit` kind | A spec and a controller change (`task_admission.py`, `budget.py` `OPENCODE_KINDS`, the Budget page rules), then re-run this pass | Build and review cost; reverses with a rules change. Widens what DeepSeek may do, against the present rule |
| B. Run the in-depth pass on Codex (`kind="audit"`, `gpt-5.6-terra`, medium) | One or two paid tasks on the pack as it is | Uses the scarcest model. Whether the rules admit `audit` for Codex is **unverified**; Codex showed `ok` at 11:10 SAST |
| C. Accept the Fable pass as the audit | Nothing | Free. Loses the second, independent reading of the timelines |

The map kind is not a way round this: it is a dependency map over tracked files, and the pack is not code.

## 8. Spend for this audit

No fleet task ran, paid or cheap: $0, no limit hits. One spawn was refused at admission (section 6); its prompt of
about 47 KB went to the controller only, not to any model. The pack was extracted and the first version of this
document written in the orchestrator session (Fable); the second attempt and this update were done in a fresh
Fable session.
