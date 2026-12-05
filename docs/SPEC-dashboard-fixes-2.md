# Spec: dashboard fixes, round 2 (E1 to E7)

Status: draft, awaiting owner OK. Date: 2026-12-04.
Source: read-only click-through of all 13 console pages on main `9a2269d` (controller started 08:42, bundle
`index-BftBbhzG.js`). Follows `docs/SPEC-dashboard-fixes.md` (D1 to D9); nothing here reopens that build.

## Why

The click-through found seven places where the console says something untrue or leaves the owner stuck. Each is
traced to source below. Where the cause was not proven, it is marked **unverified** and the builder must reproduce it
in a failing test before changing code.

## Not in this build

- **The model gateway is down** (operations, not code). `gateway_health` returns `down: ConnectError: [Errno 61]
  Connection refused`; nothing listens on `127.0.0.1:4000` and there is no launchd job for it. That is why Roles
  shows every role as "Not routed, sync failed" (`controller.py:550`). How the gateway is meant to be started was not
  checked, so it was not restarted. Owner action. E5 below only makes the page say this plainly.
- **Alert "Budget rules invalid" (13 hours old) on Now.** Cause not investigated. `master/controller/budget.py` is
  off limits to this batch.
- Whether failed and review rows belong in the needs-you count stays an owner decision (carried from round 1); E7
  only stops two pages using the same words for different numbers.

## Design

### E1. A child task id opens its work item

Seen: `/app/work/t-9253c333` shows "Loading…" indefinitely (18 seconds observed). `GET /api/work/t-9253c333` returns
404 because `_work_members` (`ui_api.py:39`) refuses any id that is not a root.

- Server: when the id is a known task but not a root, answer 404 with `{"detail": ..., "root_id": "<root>"}`.
  An unknown id stays a plain 404.
- Client (`pages/WorkDetail.tsx`): on a 404 that carries `root_id`, replace the route with
  `/app/work/<root>#<task id>` so the attempt is selected (E2). On any other error render the existing `ErrorState`.
- **Unverified:** why the page stays on `Loading` rather than reaching `ErrorState` at line 102 (the query client
  retries once, `lib/data.ts:9`). The builder reproduces this first; the fix must cover it.

### E2. The attempt that needs a decision is selected first

Seen: `/app/work/t-c6859a81` opens on the cancelled attempt t-7b453ddf, so Complete is disabled. "Accept as partial"
only appears after clicking the capped attempt row. Cause: `WorkDetail.tsx:91` defaults to the last attempt.

- Default selection order: the attempt named in the URL hash; else the newest attempt that needs the owner
  (awaiting approval, blocked, or capped with no resolution and not superseded); else the newest attempt.
- The chain chip for a stage shows the state of the attempt that needs the owner when there is one, not the newest
  attempt's state.

### E3. Now never offers to resume work that is already merged

Seen: Now lists "Unblock … Approve" for t-65a2ba96, t-7eaa1c8d, t-8f34a786 and t-e1a88eb6, whose work is on main.
Approving resumes a finished task. Cause: `lib/insights.ts:98` offers Unblock for every blocked or
awaiting-approval task; the merged check exists only on the gate-failed branch (line 109).

- When the task's `merge_hint` is `merged`, or its work item has a `merged` outcome, the action becomes
  "Close t-…: its work is merged" and links to the task's "Accept as partial" form. No Approve button.
- When the branch is gone and there is no merge proof, the row reads "Blocked; branch gone, check before approving"
  and keeps Approve. The console never guesses that work is merged.
- **Unverified:** what `merge_hint` these four tasks carry now that their branches are deleted. The builder reads it
  before choosing the test fixtures.

### E4. One alert per outage, and Activity folds repeats

Seen: three offline nodes each log `service.alert` every 15 minutes (over 68,000 missed heartbeats on one), filling
Activity. Two causes:

- `loopheal._alerted` (`loopheal.py:215`) only looks back `RESTART_WINDOW` (15 minutes), so an unrecovered service
  alerts again every window. Change: an alert stays open until a `recovered` row closes it; no repeat while open.
- `collapseEvents` (`lib/events.ts:85`) only folds consecutive rows, and three nodes interleave. Change: fold rows
  with the same type and subject within the same Activity time group, keep the newest row, show "×N".

### E5. Roles says the gateway is down once

When every assignment carries the same `sync failed: …` reason, show one banner ("Model gateway unreachable at
<host:port>; roles are not routed") above the table and a short "Not routed" per row, instead of the raw error on
every row. No change to routing.

### E6. An expired rate window is not shown as current

Seen at 19:06: Budget shows Codex 5-hour "85% used · resets in now (5:51 PM)" and the Briefing repeats "Codex is at
85% of a rate window". Cause: `LimitBars.tsx:16` and `insights.ts:396` use a reading whose `resets_at` has passed
(`countdown` returns "now" for zero or less, `forecast.ts:57`).

- A window with `resets_at` at or before now renders "reset at <time>; no reading since" with an empty bar and
  neutral tone.
- The Briefing and any forecast skip expired windows.
- Display only. No change to how limits are read or enforced, and no paid call to refresh a reading.

### E7. One meaning for "need you"

Seen: Work says "36 need you"; the nav badge and header say 27. Work counts work items whose tone is attention
(`lib/work.ts:373`, which includes failed and "merged after failure: check"); the badge counts tasks awaiting
approval, blocked or capped with no decision (`ui_api.py:109`).

- "Need you" is the server rule everywhere. Work's summary reads "N need you, M to check, …", where M is the other
  attention items. The "Needs me" filter keeps both, in two labelled groups.

## Where

| Item | Files |
|---|---|
| E1 | `master/controller/ui_api.py`, `ui/src/pages/WorkDetail.tsx` |
| E2 | `ui/src/pages/WorkDetail.tsx`, `ui/src/lib/work.ts` |
| E3 | `ui/src/lib/insights.ts`, `ui/src/pages/Now.tsx` |
| E4 | `master/controller/loopheal.py`, `ui/src/lib/events.ts` |
| E5 | `ui/src/pages/Roles.tsx` |
| E6 | `ui/src/components/budget/LimitBars.tsx`, `ui/src/lib/insights.ts`, `ui/src/lib/forecast.ts` |
| E7 | `ui/src/lib/work.ts`, `ui/src/pages/Work.tsx` |

Plus tests, and `ui/dist` rebuilt once at the end. Not touched: `master/controller/budget.py`, `nodes/runner.py`.

## Acceptance criteria

1. `GET /api/work/<child id>` returns 404 with the root id; `/app/work/<child id>` lands on the root's page with that
   attempt selected. An unknown id shows "Couldn't load this work item" within five seconds, never a spinner.
2. A work item with a capped, unresolved attempt followed by a cancelled one opens with the capped attempt selected
   and "Accept as partial" visible.
3. A blocked task with merge proof produces a "Close" action and no Approve button on Now. A blocked task with no
   proof still offers Approve.
4. A service that stays down for two hours produces one `service.alert`, and a second only after it recovers and
   fails again.
5. Activity shows interleaved repeats from three nodes in one time group as three rows with counts.
6. With every assignment failing on the same reason, Roles shows one banner and no raw error text per row.
7. A window whose reset time has passed shows no percentage on Budget and is absent from the Briefing.
8. Work's "need you" number equals `/api/counts` `needs_you` for the same data.
9. Full gate passes. No change to budget rules, task states or routing.

## Test cases (write first, failing)

- `tests/test_ui_api.py`: child id gives 404 with `root_id`; unknown id gives 404 without it.
- `ui/src/lib/work.test.ts`: default attempt selection (hash, needs-owner, newest); summary counts against the
  server rule.
- `ui/src/lib/insights.test.ts`: blocked and merged gives Close; blocked without proof gives Unblock; an expired
  window is absent from the Briefing.
- `tests/test_loopheal.py`: no repeat alert while unrecovered; a new alert after recovery then failure.
- `ui/src/lib/events.test.ts`: interleaved repeats fold within a group and do not fold across groups.
- `ui/src/components/budget/LimitBars.test.tsx`: an expired window renders "reset at".
- A scenario in `tests/test_scenarios_dashboard.py` for criteria 1 to 3.

## Build plan

Two parallel build tasks, since the files do not overlap: **A** (server: E1 server side and E4 alert rule) and
**B** (console: everything else, then the `ui/dist` rebuild). Sonnet builds both; one Fable review of the round;
Codex is not needed (no security or design change). One merge task. Expected paid use: two Sonnet builds, one Fable
review, fix rounds if any.

## Open questions for the owner

1. E7: is "N need you, M to check" the wording you want, or should failed and check rows count as needing you
   everywhere (the round 1 question)?
2. E4: should a node that has been offline for days alert at all, or only show as Offline on Nodes?
