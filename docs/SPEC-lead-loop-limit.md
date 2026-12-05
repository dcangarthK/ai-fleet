# Spec: weekly limit is recorded, and the leader backs off (L1, L2)

Status: owner asked for spec and build in one go (2026-12-05). Plan item `lead-loop-spare-limit`.

## Why

On 2026-12-05 the controller created about 1,500 "Controller lead" tasks, one every 6 to 10 seconds from about 08:00.
Each failed at once on `claude/spare`, `claude-opus-5-5`, with the result
`You've hit your weekly limit · resets Dec 7 at 9am (Africa/Johannesburg)`.

Two causes, both checked against the code on main `7219046`:

1. `lineage.parse_reset` cannot read a reset that names a date. `_RESET_RE` (`master/controller/lineage.py:120`)
   expects a time straight after "resets"; "resets Dec 7 at 9am" does not match. Run against the real message it
   returns `None`. So the task's `resets_at` is `None` (`task_state.py:90`), the usage row carries no reset, and
   `/api/budget/status` keeps showing `claude/spare` as `ok`, `limited_until: null`.
2. `leader.tick` (`master/controller/leader.py:413`) treats a lead that failed on a limit as a reason to replace it,
   asks `_lead_slots` for a free slot, and gets the same account back because nothing marks it limited. There is no
   backoff, so it spawns again on the next 3-second tick.

Any other task placed on `claude/spare` before the reset fails the same way, for cause 1.

## Design

### L1. `parse_reset` reads a dated reset

- Accept a month and day between "resets" and the time: `resets Dec 7 at 9am (Zone)`, `resets Dec 7, 9am`,
  `resets December 7 at 9:30am`, and `resets Dec 7 at 09:00`. Month by English name, three letters or full.
- The result is that date and time in the named zone (else the machine's zone, as today), in the year of `after`.
  If that moment is not after `after`, use the next year. A dated reset is never dropped by the 5-hour
  `LIKELY_RESET_SECONDS` rule; that rule stays for the undated form only.
- An impossible date (Feb 30) returns `None`.
- Undated messages behave exactly as before. Existing tests in `tests/test_tasks_lineage.py` stay green unchanged.

### L2. The leader does not respawn onto an account that just refused it

In `leader.tick`, when the previous lead task ended with `failure_reason == "limit"`:

- Slots on that task's account are left out of the choice until the task's `resets_at`, or, when `resets_at` is
  unknown, until `LEAD_LIMIT_BACKOFF` (15 minutes) after the task's `ended_at`.
- If another slot is ready, the lead moves there as it does today (`reason: account_limited`).
- If no slot is left, `tick` stores `not_before` (the reset, or the end of the backoff) and returns
  `{"waiting_until": ...}` without creating a task. It creates none until that time has passed.
- This holds across a controller restart: it is derived from the stored leader record and the old task's row, not
  from memory.

Not touched: `master/controller/budget.py`, `nodes/runner.py`, budget rules, task states.

## Acceptance criteria

1. `parse_reset("You've hit your weekly limit · resets Dec 7 at 9am (Africa/Johannesburg)", <2026-12-05 12:53 SAST>)`
   returns 2026-12-07 09:00 SAST.
2. A dated reset earlier in the year than `after` rolls to the next year; an undated reset keeps today's rules.
3. A task that fails with that message gets `resets_at` set, and the account then shows as limited until that time
   in `handoff.resources` (test at that level; no change to `budget.py`).
4. With one lead slot, a lead that fails on a limit with no readable reset: 20 further ticks inside 15 minutes
   create no task; a tick after 15 minutes creates one.
5. With one lead slot and a readable reset two days away: no lead task is created before the reset.
6. With a second ready slot on another account, the next tick creates the lead there.
7. Full gate passes.

## Test cases (write first, failing)

- `tests/test_tasks_lineage.py`: criteria 1 and 2, the listed message forms, an impossible date, a zone-less dated
  message.
- `tests/test_leader.py` (or the file that already tests `leader.tick`): criteria 4, 5 and 6, with time passed in
  through `tick(now=...)`; one test that restarts nothing but re-reads the stored record to show criterion 4 does not
  depend on module state.
- One test for criterion 3 in the file that already covers limit failures and `handoff.resources`.

## Where

`master/controller/lineage.py`, `master/controller/leader.py`, and the test files above. Nothing else.

## Not in this build

- The roughly 1,500 failed lead rows already in the table. Hiding or resolving them is a separate, one-off decision.
- Why a lead is wanted for a plan item whose remaining steps are owner actions (`leader._next_item`).

## Build plan

One Sonnet fix task (both items, small and in two files), gate once, one Codex review (limit handling decides where
paid work runs). Merge by the orchestrator, then a controller restart and a live check that no new lead task
appears and `claude/spare` shows limited until 2026-12-07 09:00.
