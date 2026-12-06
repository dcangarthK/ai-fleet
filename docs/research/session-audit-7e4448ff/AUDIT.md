# Audit of orchestrator session 7e4448ff (2026-12-03 to 2026-12-06)

Status: **Fable pass and DeepSeek pass both done.** The owner asked for DeepSeek to do the in-depth audit and
Fable to document it. The first two spawn attempts were refused (section 6). The owner then approved a read-only
`audit` kind for opencode (`docs/SPEC-opencode-audit.md`, merge `3b0e6d2`, budget rules version 17), and on
2026-12-06 two DeepSeek audit tasks ran, one per timeline part (`t-12848bfe`, `t-20a97d65`). Fable checked every
DeepSeek finding against the cited timeline lines; section 7 lists what was accepted and what was rejected, and
sections 3 to 5 carry the accepted additions (O11 to O16, C12 to C17, recommendations 13 to 19). Which
recommendations to spec is the owner's decision.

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

### O11. Merges went ahead without a verdict on the code being merged (HIGH; DeepSeek pass)

Four cases, each checked against the timeline:

- **Fable account change.** Codex's security review returned CHANGES (P1:21). The builder was messaged and came
  back (P1:22 to P1:24), and the branch was merged in the next call (P1:25). No re-review of the fix ran.
- **Wave 2.** The delta re-review t-516c5574 came back with an empty verdict (P1:322) and wave 2 was merged to
  main nine lines later (P1:331).
- **Final-fix round.** Reviews t-3bef2a63 and t-05bb4577 came back with no verdict in the `wait_tasks` answer
  (P1:359, P1:380) and a merge followed each within a minute (P1:360, P1:381). After the first, a fix task was
  spawned for "two review findings" of that same review (P1:361), so findings existed when the merge ran.
- **E7 fix.** t-82cb387f went from `review` straight to a merge with no review task at all (P2:76, P2:77). The
  same defect ("need you" count) was then fixed a second time after the final review (P2:119).

The review text may have held a verdict that the trimmed `wait_tasks` view did not show; that is **unverified**.
Either way the orchestrator merged on an answer that showed none, and never opened `task_log` or `task_diff`
(neither appears in `session-stats.txt`).

### O12. Final review and simulation ran after the merge to main (MED; DeepSeek pass)

For the controller-intelligence batch the Codex final review and the scenario run were both spawned after wave 2
was on main (P1:331, P1:333, P1:335), and the final review returned CHANGES (P1:338). For dashboard-fixes-2 the
final review ran two hours after the batch was merged and live, on the owner's instruction, and also returned
CHANGES (P2:103, P2:104, P2:128). The pipeline puts the whole-branch review before the merge; here it found
defects in code that was already serving. This extends O9. Found during verification, not by DeepSeek: the
scenario task was `kind=test` with `mode=auto-edit` and `worktree=False` (P1:335), a writable task in the
owner's checkout.

### O13. The owner's uncommitted edits were stashed, and a commit was made inside a working task's worktree (HIGH; DeepSeek pass)

To merge the Fable account change the orchestrator ran `git stash push` on the owner's uncommitted `budget.py`
and `tests/test_model_guard.py` (P1:25). Restoring the stash conflicted (`<<<<<<< Updated upstream`, P1:28) and
the orchestrator resolved the owner's file by hand (P1:30). The owner's edits were not staged (section 2, item
7, still holds) but they were moved and rewritten without a question.

Later the orchestrator ran `git add` and a commit inside `~/.ai-fleet/worktrees/t-6d0be5ec` (P1:170) while that
DeepSeek task was `working` (P1:162, P1:167). That is a second writer in a builder's worktree, and it is Fable
doing a builder's step.

### O14. On 2026-12-05 it parked on a limit twice and the owner rerouted both times (HIGH; DeepSeek pass)

Same failure as O1, two days later. The wrap-up at P2:260 asked how the fix should run "while Claude is limited"
and a wake-up was set for the 7 December reset (P2:262); the owner answered "DeepSeek fix now" (P2:263). When
that failed, the wrap-up said work would resume at the reset (P2:277) and the owner answered "Use opus low from
this account and continue" (P2:278). Both routes were open to the orchestrator without asking. The rule "an
unavailable agent never stops work" (CLAUDE.md, 2026-12-06) came from this.

### O15. DeepSeek was over-subscribed and a guard-refused spawn was re-sent unchanged (MED; DeepSeek pass)

Three DeepSeek fix tasks were spawned in one message against two slots, and two more followed (P2:117 to P2:121,
P2:131, P2:139). Three ended `failed` (P2:200 to P2:202) and a message to a fourth was refused for a slot
(P2:147). The failure reasons are not in the timeline (**unverified**; C8 is the likely cause).

The repo-claim guard refused a Codex spawn (P2:290). After the owner said "use fable if codex is not available"
(P2:295) the same Codex spawn was sent again and refused again (P2:296, P2:297). Section 2, item 2, says guard
refusals were respected; that holds for the guard's files and the merge, not for this retry.

### O16. Owner time went on one-step questions (MED; DeepSeek pass)

Between 2026-12-04 17:11 and 2026-12-06 01:16 the session ended fourteen turns on a question and waited. The
waits add up to about 18 hours of a 32-hour stretch (Fable's recount of the timestamps; DeepSeek said about 20).
Several questions covered one step of a change already approved (P2:215, P2:220, P2:239, P2:247). The "batched
owner asks" rule of 2026-12-05 covers this; it was written during this session and not yet applied in it.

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

### C12. `blocked` means two different things (HIGH; DeepSeek pass)

A task waiting for a model slot is reported as `blocked` (P1:13, with `task_status` saying `working` a moment
later, P1:15; P1:165 "waiting for a cla…"; P1:208, P1:218, P1:372). `blocked` is also the state for "the owner
must act in the dashboard". The orchestrator cannot tell the two apart from `wait_tasks`, and the dashboard
counts both as "needs you". A slot wait needs its own state. Slot-full-reroute (C2) removes some of these waits
but not the ambiguity.

### C13. "try again after" is the current time plus a minute, not an estimate (MED; DeepSeek pass, extended)

The slot refusals say "try again after 6:09 AM" at 04:08 UTC, "6:30 AM" at 04:29 UTC and "8:30 AM" at 06:29 UTC
(P1:220, P1:233, P2:147). Local time is UTC+2, so each is about one minute ahead of the call. The message reads
like a reset time and carries no date or time zone; "limited until 7:00 PM" (P2:253) has no date either, though
the limit ran to 7 December. O7 above read the 08:30 as a real wait; it was not.

### C14. `wait_tasks` returns incomplete answers (MED; DeepSeek pass)

- It returned `states=[]` for a task that existed, twice (P1:240, P1:342). Cause **unverified**; a controller
  restart followed the first (P1:243).
- For four ids it returned three states and four verdicts; t-abdcbc69 was missing and turned out to be `failed`
  (P2:125, P2:128, P2:199 to P2:202).
- Review verdicts came back as an empty string or an empty list for finished reviews (P1:203, P1:322, P1:359,
  P1:380, P2:31, P2:52, P2:226), which fed O11.
- It sends no progress while it waits, so the MCP client aborts it at 1800 s (P2:126, P2:269).

### C15. A scheduled resume is checked against a different rule from a spawn (HIGH; DeepSeek pass)

Rules version 13 admitted Fable on the fleet account and a Fable review ran there (P1:50, P1:54). Six hours
later the scheduled resumes of two Fable reviews were refused with "fable is paid: refused (owner override
only)" (P1:210). C1 records the refusal; the point DeepSeek added is that the same task was admitted as a spawn
and refused as a resume, so the two paths do not share one admission check. Cause **unverified** in the code.

### C16. Nothing notices that the orchestrator is gone (HIGH; DeepSeek pass)

The session ended mid-wait at 06:47 UTC on 2026-12-05 (P2:151) and the next entry is the owner's "?" at 14:49
(P2:152), eight hours later. Tasks were queued and running, the plan item was open, and no alert was raised.
During that gap the database went malformed (C7) and someone else merged the fix branches (P2:158; who is not in
this session's timeline). The controller knows which session claims a work item and when it last called; a
stale claim with live tasks should be an alert.

### C17. Smaller gaps (LOW; DeepSeek pass)

- `cleanup_task` answered `done` for t-c3c81336 and `cancelled` for t-e0409e76 but left both branches, which the
  owner then asked to have deleted (P2:323 to P2:328, P2:330, P2:335). Keeping an unmerged branch is by design;
  the answer does not say that a branch was kept.
- The app dropped a wrap-up question because its button was not available, and the wrap-up was re-sent with no
  question at all (P1:85, P1:86). This is the desktop app, not the fleet.
- The owner's `PreToolUse:Write` hook failed twice on "API Error: … is not valid JSON" and blocked the write
  (P2:337, P2:340). It fails closed when its own model call fails. Owner's configuration, not the fleet.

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
| 13 | Merge guard: a merge of a fleet branch needs an APPROVE recorded for that branch's tip, or a named waiver. A CHANGES or empty verdict refuses the merge | guard, controller | O11, O12 |
| 14 | `wait_tasks` returns one entry per id asked for, always with a state; a finished review with no parsed verdict says `verdict: none`; it sends progress so the client does not abort at 1800 s | controller, MCP | C14, O11 |
| 15 | A separate `waiting_slot` state; `blocked` only when the owner must act. Slot and limit messages give a real time with date and zone, or none | controller, console | C12, C13 |
| 16 | A resume goes through the same admission check as the spawn it continues | controller | C15, C1 |
| 17 | Alert when a session's claim is stale while its work item has live or queued tasks | controller | C16, O7 |
| 18 | Guard: refuse `git stash` in a checkout with owner edits, and any write under `~/.ai-fleet/worktrees/<task>` while that task is `working` | guard | O13 |
| 19 | Skill rule: no more DeepSeek spawns in one wave than free slots; a refused spawn is not re-sent unchanged | skill | O15 |

Recommendations 13 to 19 come from the DeepSeek pass (section 7). Ranked with the rest, 13 belongs beside 1
and 2: it is the only one that covers unreviewed code reaching main.

Recommendations 1, 4 and 5 answer the owner's point of 2026-12-04: the orchestrator should not need reminding.
Each moves a rule out of prose and into a check.

## 6. Why the DeepSeek pass did not run at first, and how it then ran

The first two attempts below were refused. The third, at the end of this section, ran.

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

### Resolution and third attempt (2026-12-06)

The refusal was not worked around. The owner chose to admit opencode for a read-only `audit` kind:

1. Spec `docs/SPEC-opencode-audit.md` (commit `55cdb86`), approved by the owner.
2. Built by Codex as fleet task `t-3a80b27d` (`gpt-5.6-terra`, medium; one build and four fix rounds, tip
   `c25fc43`, gate passed), reviewed in-session by Opus (a security review and delta re-reviews), and merged to
   main as `3b0e6d2`.
3. Budget rules version 17 (`migration:opencode_audit`): `opencode:*` kinds are build, fix, map and audit, with
   a cost cap of $0.50 for audit. The controller and the runner were restarted.
4. The session that did the merge could not spawn the audit itself: the guard refused its dry run for the same
   compaction reason as the first attempt. It wrote a hand-over note and a fresh session took over.
5. The fresh session spawned two tasks (`agent="opencode"`, `model="deepseek-v4.1-flash"`, `kind="audit"`,
   `mode="read-only"`, `stage="deepseek-audit"`), one per timeline part. Both were admitted and both settled in
   `review` with exit 0: `t-12848bfe` (part 1) and `t-20a97d65` (part 2). This is acceptance A2 of the spec.

Three differences from the original brief, for the record. The prompts named the pack files in the task
worktree and did not inline them; the pack is tracked on main, so the worktree had it. Both spawns used
`allow_duplicate=True`, with a reason, because the two briefs differ only in the part they name. No dry run was
sent first: C4 shows a dry run does not test admission, and the hand-over note had the parameters.

Each brief told DeepSeek to read only its timeline part and `session-stats.txt`, not this document, so the
reading is independent of the Fable pass.

## 7. DeepSeek findings

DeepSeek returned 23 orchestrator findings, 21 controller findings and two lists of things done well, all cited
by line. Fable read both timelines again and checked each citation. DeepSeek's output was reviewed by Fable
only, never by DeepSeek.

### What DeepSeek added beyond the Fable pass

The Fable pass looked at how the batch was run: limits, the long chat, refusals, cleanup. DeepSeek read the
timeline line by line and found what the Fable pass did not look for: **whether each merge had a verdict behind
it.** Its main additions, all verified:

1. Merges without a verdict on the merged code, in four places (O11), and review after merge (O12).
2. The stash of the owner's edits and the commit inside a working task's worktree (O13).
3. The second and third limit stops on 2026-12-05, with the owner rerouting each time (O14).
4. `wait_tasks` dropping an id and returning empty answers (C14), and `blocked` used for a slot wait (C12).
5. A resume refused by a rule that had admitted the same task as a spawn (C15).
6. No alert when the orchestrator session died with tasks live (C16).

It also confirmed most of the Fable pass independently: O1, O3, O5, O6, O7, O9 and C1, C3, C5, C7, C9, C10, C11
each appear in its output with the same lines. It contradicted two statements in section 2 (items 2 and 7), now
qualified in O13 and O15. Its line-by-line counts were close but not exact, and several of its HIGH findings
did not survive checking (below).

### Accepted

| DeepSeek finding | Lines checked | Outcome |
|---|---|---|
| Part 1 O2: merge after Codex CHANGES, owner's edits stashed | P1:21 to P1:30 | Accepted as O11 and O13. Corrected: the conflict was in restoring the stash, not in the merge |
| Part 1 O3: commit inside a working task's worktree | P1:162, P1:167, P1:170 | Accepted as O13. The command is cut off at "git com…"; a commit is the plain reading |
| Part 1 O5: merged before a verdict existed | P1:322, P1:331, P1:359 to P1:361, P1:380, P1:381 | Accepted as O11, with the caveat on trimmed verdicts |
| Part 1 O6: cancel, then merge by hand | P1:308 to P1:310, P1:328 to P1:330, P1:344 to P1:346, P1:354 to P1:360 | Accepted; already O5. "No gate between" is **unverified**: the merge commands are cut off |
| Part 1 O8: review linked to one task, diff from another | P1:179 | Accepted as a note, LOW: `parent_id=t-e1a88eb6`, diff from `t-722cc6f5`. Why is **unverified** |
| Part 1 O11: paid runs with no result | P1:101, P1:218, P1:263, P1:292, P1:316 | Accepted; already C6. Adds one capped Opus build (t-c6859a81) |
| Part 1 O12: logs never read; 16 cancels | `session-stats.txt`; P1:225 to P1:367 | Accepted into O11. 16 cancels in part 1 and one in part 2 match the 17 in section 1 |
| Part 1 O13: simulation after merge | P1:331, P1:335, P1:338 | Accepted as O12 |
| Part 1 O14: owner question dropped by the app | P1:85, P1:86 | Accepted as C17 |
| Part 1 C1: `blocked` for a slot wait | P1:13, P1:15, P1:165, P1:208, P1:218 | Accepted as C12 |
| Part 1 C3: Fable resume refused after rules v13 | P1:50, P1:54, P1:210 | Accepted as C15 |
| Part 1 C4: `wait_tasks` returned `states=[]` | P1:240, P1:342 | Accepted as C14 |
| Part 1 C9: `complete_task` 409 on a done task | P1:31 to P1:34 | Accepted; already in C4 |
| Part 2 O1: parked on a limit twice | P2:260 to P2:263, P2:277, P2:278 | Accepted as O14 |
| Part 2 O2: final review after merge | P2:103, P2:104, P2:128 | Accepted as O12 |
| Part 2 O3 and O6: E7 fix merged unreviewed, then built again | P2:68 to P2:77, P2:119 | Accepted as O11 |
| Part 2 O7: failed rows left to the owner | P2:204 | Accepted; already C5. Whether `accept_partial` was callable from that session is **unverified** |
| Part 2 O9: five DeepSeek tasks for two slots | P2:117 to P2:147, P2:200 to P2:202 | Accepted as O15 |
| Part 2 O10: Codex re-sent after a guard refusal | P2:290, P2:295 to P2:297 | Accepted as O15. The part about a Fable review "with no spawn" is rejected (below) |
| Part 2 C2: no alert when the orchestrator died | P2:151, P2:152 | Accepted as C16 |
| Part 2 C4: `wait_tasks` dropped t-abdcbc69 | P2:125, P2:128, P2:199 | Accepted as C14 |
| Part 2 C6: slot refusal without a real time | P1:220, P1:233, P2:147 | Accepted and extended as C13 |
| Part 2 C9: `cleanup_task` leaves branches | P2:323 to P2:335 | Accepted as C17, LOW: by design, but unsaid |
| Part 2 C12: Write hook JSON error | P2:337, P2:340 | Accepted as C17, outside the fleet |
| Counts: owner waits, `wait_tasks` aborts, paid reviews | P2 timestamps; P2:126, P2:269; P2:21, P2:28, P2:49, P2:223, P2:123, P2:252 | Accepted with a recount: about 18 hours of waits, not 20 (O16); two aborts; four Fable and two Codex reviews in part 2 |

Findings that only repeat the Fable pass (stop at the limit, stage refusals, account labels, message errors,
bulk close, the stuck gate, the session ending mid-wait, the gateway, the repo claim, the lost gate, the disk)
were checked and stand; they are not listed again.

### Rejected

| DeepSeek finding | Why rejected |
|---|---|
| Part 1 O4 (HIGH): the reviewer was talked into APPROVE after the fix tasks were cancelled | The sequence is real (P1:288, P1:297, P1:298, P1:305), but the cancelled tasks' branches were merged into the integration branch the reviewer then read (P1:310). Nothing in the timeline shows the approval was unearned. DeepSeek marked the causal link unverified itself |
| Part 1 O9 (HIGH): "full gate passes" was claimed with no gate run after the last merge | The commands at P1:374 and P1:381 are cut off in the pack, so the timeline cannot show whether a gate ran. Not supported either way |
| Part 1 O10: a 07:00 deadline nobody set | The owner set 6am (P1:88). The 07:00 in the wrap-up (P1:405) has no source in the pack, which holds only the first 300 characters of each message. Not a finding |
| Part 1 O7 (second half), and the "ids with no visible spawn" lists in both parts | t-c334081d, t-89622de2, t-e1a88eb6, t-7b453ddf, t-65a2ba96 (part 2), t-5b03aed4 and t-3aa60313 belong to calls the extract marks "call not shown" or to other sessions. A limit of the pack, not of the orchestrator. The first half (the console build spawned three times, P1:128, P1:144, P1:155) is true but the orchestrator read the status each time (P1:134, P1:149) and the third spawn changed the account; no finding |
| Part 2 O4 (HIGH): five fix branches reported merged with no visible merge | The merges happened while this session was dead (P2:151 to P2:158), done by another session or the leader. The gap is C16, not a false claim |
| Part 2 O5 (HIGH): batch declared done before the final-review fixes | The wrap-up at P2:103 said no final review had run and asked for one. Covered by O12 |
| Part 2 O8: messages sent to failed tasks | That is how a failed task is resumed, and it worked (P2:130, P2:134) |
| Part 2 O11: 33 minutes of silence | The extract shows wrap-ups, not plain replies; a reply between P2:191 and P2:192 would not appear |
| Part 2 O14: "three merges" claimed, two visible | t-81327650 integrated two branches (P2:59, P2:63), and t-82cb387f is the third |
| Part 2 C5: a Codex spawn answered with "claude account limited" yet returned a task id | Misread. Two calls went out together (P2:251, P2:252); the 409 answers the `message_task` to a Claude task and the id answers the spawn. The missing date in that message is kept in C13 |
| Part 2 O10 (second half): a Fable review with no spawn | P2:307 reports a Fable delta review and no task shows. The orchestrator was itself Fable (P1:87), so it may have reviewed in-session. **Unverified**, not counted |
| Counts: "8 of 15 spawn refusals in part 1", "24 cleanups in one minute" | Recount gives 9 refusals in part 1 (P1:48, P1:115 to P1:123, P1:127, P1:318, P1:376) and 23 cleanups (P1:412 to P1:437, matching the wrap-up at P1:464) |

Not recounted, so **unverified**: DeepSeek's totals of 39 waits and 53 spawns for part 1.

### How good was the DeepSeek pass

For three cents it gave a second reading that found the most serious item in this audit (O11). Its weaknesses
were predictable: it treated gaps in the extract as actions by the orchestrator, it paired parallel calls with
the wrong results, it rated too many things HIGH, and its counts were off by one or two. It marked its own
weakest claims "unverified", which made checking faster. As an audit input that a paid model then verifies, the
kind works. Its output should not be acted on unverified.

## 8. Spend for this audit

Figures are from `batch_report` unless marked.

| Run | Model, account | Tokens (in / out / cached) | Cost | Result |
|---|---|---|---|---|
| `t-12848bfe` audit, part 1 | deepseek-v4.1-flash, opencode@master/fleet | 74,581 / 23,588 / 86,016 | $0.0205 reported | `review`, one run, no gate |
| `t-20a97d65` audit, part 2 | deepseek-v4.1-flash, opencode@master/fleet | 30,988 / 17,968 / 47,232 | $0.0125 reported | `review`, one run, no gate |
| `t-3a80b27d` build of the audit kind | gpt-5.6-terra medium, codex@master/fleet | 1,101,609 / 163,054 / 51,221,504 | $3.92 estimate | `done`, five runs (build and four fix rounds), gate passed, commit `c25fc43` |

DeepSeek total: **$0.033** for both parts, against a cap of $0.50 each. No limit hits on any of the three tasks.

Not on Live and not in `batch_report`, taken from the hand-over note of the session that built the kind, so
**unverified**:

- In-session Opus on the owner's desktop account: one security review and two delta re-reviews of `t-3a80b27d`,
  about 73k, 57k and 62k subagent tokens. They are not on Live because `report_activity` has no label for the
  desktop account (O3, C4).
- In-session Sonnet builder: two runs and a retry that produced nothing, each blocked by the owner's tdd-guard
  hook (the hook in C17). Token figures not recorded.
- One integration gate run and the `--no-ff` merge, by hand in the orchestrator session.
- Fable orchestrator sessions: the original session (pack and first version of this document), the session that
  drove the build, and two fresh sessions (the refused second attempt, and this pass). Not metered per session.

Refused spawns, none of which reached a model: the opencode audit spawn (`error 400`, section 6); two guard
refusals of the audit dry run for compactions (section 6, first attempt and step 4 of the resolution); and,
per the build session's report, a Claude build spawn refused with a 409, further guard refusals and Codex slot
409s with six slot waits (**unverified**; not in this session's tools).

Limit hits, per the same report (**unverified**): all fleet Claude accounts limited, Codex at its soft budget,
and the desktop account's 5-hour limit once. This pass hit none.

Paid models that ran for this audit: Codex (one task, five runs), Opus in-session (three reviews), Sonnet
in-session (no output), Fable (orchestration and this document). Cheap tier: DeepSeek, two tasks.
