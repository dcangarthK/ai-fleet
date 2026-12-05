# Spec: the leader only leads work nobody else has (M1 to M5)

Status: draft, awaiting owner OK. Date: 2026-12-05. Plan item `leader-item-choice`.
Follows `docs/SPEC-lead-loop-limit.md` (L1, L2), which listed this as not in its build.

## Why

After L1 and L2 went live at 13:32 on 2026-12-05, `claude/spare` was correctly marked limited and the leader moved
to `claude@master/fleet`. There it started real, paid lead sessions on plan items that an orchestrator session was
already working:

| Lead | Created | Model | Cost | What it did |
|---|---|---|---|---|
| t-82e5e53c | 13:33:13 | Opus | $0.55 | Set `tandem-deck-key-mapping` to blocked (correct, but a paid session to learn it) |
| t-1c3ab576 | 13:35:12 | Sonnet | $0.09 | Ended `blocked`, a tool was denied |
| t-17788beb | 13:35:12 | Sonnet | $0.37 | Worked `tandem-conn-logging`, already in build (t-1b086de1) and review (t-7cfe69c5) |
| t-910ef991 | 13:37:45 | Sonnet | $0.32 | Same item; concluded the orchestrator had it |
| t-b2b05475 | 13:39:58 | Sonnet | $0.10 | Same |
| t-65b20892 | 13:54:12 | Opus | $0.40 | Not read |
| t-f34e246e | 13:54:14 | Sonnet | $0.11 | Not read |
| t-8f22a518 | 15:50:21 | Opus | running | Only open item with steps is `tandem-health-selftest`, owned by another session |

Eight leads, about $1.94 settled, none of which moved work that was not already moving. Costs are from
`/api/tasks`; "not read" rows were not opened.

Causes, checked against `master/controller/leader.py` on main `a32cd2d`:

1. `_next_item` (line 290) takes the first item with status `open` and any next steps. A plan item has no owner, and
   the leader never looks at whether tasks are running on it.
2. A halt ("lead settled without plan progress") lasts only while the whole plan's revision is unchanged
   (`tick`, `old.get("plan_revision") == plan["revision"]`). Every `put_plan`, `update_plan_item` and decision from
   any session bumps that revision (`_bump`), so an orchestrator doing its normal bookkeeping on item A restarts the
   leader on item B. The plan went from revision 46 to 50 between 13:40 and 15:50.
3. Nothing bounds how many leads one item gets.
4. An item that waits on the owner but is left `open` is offered to a lead. At 13:40 `tandem-health-selftest` was
   `open` with the step "Awaiting owner OK; do not build before it".

**Unverified**, to be reproduced before any change (M5):

- Two leads were created in the same second (t-1c3ab576 and t-17788beb, 13:35:12), and again two seconds apart at
  13:54. `tick` holds `_lock` and writes one `session_task_id`, so a second create is not explained by the code read.
- At 15:52 the leader record showed `halted: 1` while its `session_task_id` t-8f22a518 was `working`.

## Design

### M1. The leader skips an item that someone is working

In `_next_item`, an `open` item with next steps is skipped while either holds for tasks whose `work_item` is that
item and whose kind is not `lead`:

- one is in an active state (`task_state.ACTIVE`), or
- the most recent one was created or ended less than `LEAD_QUIET_SECONDS` (30 minutes) ago.

The leader moves on to the next eligible item; with none, `tick` returns `None` and creates nothing, as it does
today for an empty plan. The rule reads the tasks table on each tick, so it survives a restart.

Alternatives considered:

| Option | Cost | Reversible | Weakness |
|---|---|---|---|
| **A. Infer from tasks (above; recommended)** | One query in `leader.py`, no schema change | Yes, remove the filter | An orchestrator that goes quiet for over 30 minutes between tasks loses the item to a lead |
| B. An `owner` field on the plan item, set by `put_plan`; the leader takes only items marked for it | Column, API, MCP tool, rules in `CLAUDE.md`, every orchestrator must set it | Yes, but more to undo | Items nobody marked are never led, which defeats the handover the leader exists for |
| C. Match words like "awaiting owner" in next steps | Small | Yes | Guesswork; breaks on wording |

### M2. A halt belongs to the item, not the whole plan

The leader record stores the work item and that item's own `revision` at the time of the halt. The halt is lifted
only when that item's revision changes or a different item becomes the next eligible one. Writes to other items and
decisions on other items no longer wake the leader. Additive columns on the `leader` table; existing rows read as
"no item recorded" and behave as today until the next halt.

### M3. At most three leads per item per hour

The lead task records the work item it was started for. Before creating a lead, `tick` counts leads for that item
created in the last hour that did not end on a limit; at three it halts, emits `leader.escalated` with
`reason: "3 leads in an hour on <item>"` and creates nothing until the hour has passed or the item's status changes.
Limit replacements (`account_limited`) are not counted, so L2's move to another account still works.

Whether the lead carries the item in `tasks.work_item` or in a leader-owned column is the builder's call after
reading `task_admission._check_work_item` and the preflight duplicate check (a lead must not be refused as a
duplicate of the orchestrator's own task, and M1 must keep ignoring leads).

### M4. Waiting on the owner means `blocked`

Rule added to the "Work items and completion" list in the project `CLAUDE.md`, and asserted in
`tests/test_orchestrator_rules.py`: an item whose next step is an owner decision is stored with status `blocked`,
never `open`. No text matching in the controller (option C above). `blocked` already keeps the leader off an item.

### M5. Reproduce the two unverified observations first

The builder reads the events of t-1c3ab576, t-17788beb, t-65b20892, t-f34e246e and t-8f22a518 (`leader.assigned`,
`replaces`, handoff and continuation events) and states the cause of each observation in the task result. A cause
inside `leader.py` gets a failing test and a fix in this build. A cause elsewhere (handoff, continuation, runner) is
reported and not fixed here.

Not touched: `master/controller/budget.py`, `nodes/runner.py`, budget rules, task states, the lead prompt, plan
items of other sessions.

## Acceptance criteria

1. With one `open` item that has an active build task on its work item, 20 ticks create no lead.
2. With that task ended 10 minutes ago, no lead; ended 31 minutes ago, the next tick creates one.
3. With two open items, the first busy and the second idle, the lead is created for the second.
4. An active or recent `lead` task on the item does not count as someone working it.
5. After a halt on item B, a `put_plan` that changes only item A, and a decision on item A, create no lead. A change
   to item B's next steps does.
6. Three leads on one item inside an hour that settle without a limit: the fourth tick halts and emits
   `leader.escalated`; a tick 61 minutes after the first creates one. A lead that failed on a limit is not counted.
7. A `blocked` item is never led (existing behaviour, kept by a test).
8. Criteria 1, 5 and 6 hold after the stored leader record is re-read with fresh module state.
9. Existing leader, limit-handoff and lineage tests pass unchanged. Full gate passes.

## Test cases (write first, failing)

- `tests/test_leader.py`: criteria 1 to 8, with time passed through `tick(now=...)`.
- `tests/test_orchestrator_rules.py`: the M4 rule is present in `CLAUDE.md`.
- One test per cause that M5 traces to `leader.py`.

## Where

`master/controller/leader.py`, `master/controller/store.py` (leader columns only), `CLAUDE.md` (one rule),
`tests/test_leader.py`, `tests/test_orchestrator_rules.py`. Nothing else. `docs/MASTER-INSTRUCTIONS.md` has owner
edits in progress and is left alone.

## Not in this build

- The roughly 1,550 failed "Controller lead" rows from the morning loop.
- Whether a lead may spawn fleet tasks at all (t-1c3ab576 ended on a denied tool). A lead that cannot spawn can only
  read and update the plan; that is a scope decision for the owner.
- Any change to items held by other sessions, or stopping the running lead t-8f22a518.

## Build plan

One Sonnet fix task on the fleet account (M1 to M5; two source files), gate once. One Codex review (terra, medium):
this decides when paid sessions start. Merge by the orchestrator, controller restart, then a live check that no lead
is created while another session's item has a running task.

## Open questions for the owner

1. M1: is 30 minutes the right quiet window, or should an item with any task in the last 2 hours stay with its
   session?
2. M1: option A (infer, recommended) or option B (explicit owner field)?
3. Should a lead be allowed to spawn tasks, or stay a plan-keeper only?
