# SPEC: dashboard fixes (what the console shows must match what happened)

Status: reviewed 2026-12-04. Written by the orchestrator from `docs/research/DASHBOARD-INVESTIGATION-2026-12-04.md`
(section 6, fixes F1 to F9). The owner asked for the build without further input (2026-12-04, "No input required
from me"), so the spec OK step is taken as given. Fable spec review t-cd483ce5 returned CHANGES (2 HIGH, 5 MED,
3 LOW) and then hit its review cap: it checked the server side (D2 to D5, D9) and not the console side (D1, D6, D8),
so those three get their first design review with the wave 1 and wave 2 diffs. All ten findings are folded in below.
Sister spec: `docs/SPEC-controller-intelligence.md`. The two are built together; the task split, builders and
reviewers for both are in that spec's "Build plan". This spec extends `docs/SPEC-dashboard-truth.md` (Part F,
2026-11-12): its rule "one derived display state, computed in one place" still holds, and every label below is
added in that one place (`lineage.display_status` / `task_view.live_display`).

## Why

The investigation walked every console page against `fleet.db` and found that the owner cannot trust four things:

- A finished work item reads "Gate: running" because a gateless review followed a gated build (F1).
- `capped` is a real task state the console does not know: raw lowercase label, no tab, and Resolve and Complete
  both refuse it (F2).
- A busy runner (429) turns a queued task into a failure, a start refusal has no readable reason, and a repo the
  node will refuse is only found out after the task has failed (F3).
- 137 tasks sit in `review` under one green "Ready for review" label, although 81 are finished read-only reviews,
  24 lost their branch after a manual cleanup and can never auto-close, and only 17 hold unmerged work (F4).
  `cleanup` and `complete` disagree about what a second call means (F5), the Briefing counts a 300-row slice (F6),
  Activity shows raw event types (F8), and an auto-closed task never records that it was merged (F9).

## Not in this build (deferred, with the reason)

| Item | Reason |
|---|---|
| F7 notification rules | Changes what pages the owner; needs the owner's choice of rules. |
| F10 node housekeeping ("Forget node") | Deletes node rows; owner decision. |
| Retention widening to failed/capped/review | Would remove worktrees of unmerged work, and runner cleanup autosaves with `--no-verify` (investigation F5 note). |
| Auto-closing read-only reviews after N days | Can bury findings nobody acted on; needs an owner policy. |
| Closing the four "merged, no own commits" tasks | No proof of merged work; D4c labels them so the owner can decide. |
| Roles page "sync failed", Plan staleness, Evals "incomplete" rows | Out of scope of the investigation's fix list. |
| A Live "waiting" row for a busy runner | Live lists a wait reason only for `budget_wait` `limit` and `slot` (`live.py:360-378`), and D3a deliberately keeps a busy wait out of `budget_wait`. The task row itself shows "runner busy, retrying". |
| A per-task "merged" mark for a child that closes while a sibling is still open | The outcome lives on the root and colours every settled attempt (`task_view.py:139-142`); see D9. |

## Design

Numbering: D-numbers follow the investigation's F-numbers (D1 = F1, D3a = F3a, ...). There is no D7 or D10.

### D1. Gate summary (F1)

- `ui_api._gate_summary` returns `None` when the gate result's state is `no_gate` or `skipped`. For `not_run` (a
  named gate that reported nothing) it returns `{"passed": False, "state": "not_run", "tail": ...}`.
- `ui/src/lib/work.ts`: `gateRounds` counts only attempts with a real gate result (`passed`, `failed`, `not_run`).
  A work item whose attempts have no real gate result shows "No gate". `not_run` shows "Gate did not run" (bad
  tone). A planned `gate` stage with zero rounds on finished work (no attempt in an ACTIVE state) shows nothing,
  not "Gate: planned".

### D2. `capped` everywhere (F2)

Server (task L):
- `lineage.display_status`: `capped` with a resolution keeps the existing resolution label (for example
  "Handed off → t-…"); with resolution kind `accepted_partial` (controller spec C1) the label is "Accepted as
  partial" (tone resolved); with no resolution the label is "Capped, needs a decision" (tone attention).
- `tasks.RESOLVABLE` gains `capped`. `tasks.set_outcome` already answers 200 for a capped root but leaves it
  `capped` (its transition set is review, failed, interrupted); `capped` joins that set, so `merged`/`done` moves
  the root to `done`. `lineage.resolution_targets` treats `capped` like `failed` (a later success on the same
  chain resolves it).
- `task_view.live_display` treats `capped` like `failed` for its rescue rows ("Superseded by …", a retry child);
  today it returns early for every state but failed, interrupted and blocked (`task_view.py:143`).
- Completing a capped task follows C1: refused without `accept_partial` and a reason.

UI (task U):
- New `ui/src/lib/states.ts` is the one module that names the state sets (`ACTIVE`, `SETTLED`, `RESUMABLE`,
  `FAILURE`); `format.ts`, `Actions.tsx`, `lineageGraph.ts`, `work.ts` and `insights.ts` import from it instead of
  listing states.
- `format.ts` `STATE` has an entry for every controller state, `capped` included; `TASK_TABS` shows capped tasks in
  the tab that holds failed ones; `needsYou` includes a capped task with no resolution.
- `Actions.tsx`: Complete on a task in `review` posts as today. On `capped`, `failed`, `blocked` or `interrupted`
  the button reads "Accept as partial", asks for a reason (1 to 300 characters) and posts
  `{"accept_partial": true, "reason": …}`. Complete is disabled on `done` and `cancelled`. Resolve is offered on
  `capped`.
- A Python test parses the keys of `STATE` out of `format.ts` and compares them with
  `task_state.ACTIVE | task_state.SETTLED`, so the two cannot drift again.

### D3a. A busy runner is a wait, not a failure (F3a)

Task M, `task_run`. When the runner answers 429 at start, the task goes `starting` → `queued` with
`error = "runner busy, retrying"`. No `task.failed` event. The 502 path is unchanged.

The wait is **not** a budget wait and uses no database column:
- `not_before` and `budget_wait` stay as they are (NULL). `try_start` reads `not_before` as a usage-limit hold
  ("waiting for the usage limit reset …", `task_run.py:105-107`), sends a held task with `runs >= 1` through
  `capacity.restart_requeued` (`task_run.py:119`), and `capacity._waiting` re-plans rows whose `budget_wait` is
  `limit` or `slot` (`capacity.py:117-120`). A busy wait must reach none of those.
- The hold is in memory: `task_run._busy: dict[str, dict]`, task id → `{"since": <first busy answer>, "retry_at":
  now + BUSY_RETRY_S}` (`BUSY_RETRY_S = 15`). `try_start` returns without starting, and without rewriting the
  task's `error`, while `now < retry_at`. The entry is removed when a start succeeds or the task leaves `queued`.
  After a controller restart the map is empty and the task simply tries again at once.
- Whatever calls `try_start` for queued tasks today must reach the task again after `retry_at`. If that caller is
  driven only by events, the 429 path schedules one wake-up for `retry_at`.
- A wedged runner cannot hold a task forever: when busy answers have continued for `BUSY_GIVE_UP_S = 3600` seconds
  since `since`, the task fails with `failure_reason="start_refused"` and the text "runner busy for too long".
  A count of attempts is not used: twenty tries at 15 s is five minutes, shorter than one long job on a small node.

### D3b. A start refusal says why (F3b)

Any other refusal at start (400, 403, …) fails the task with `failure_reason="start_refused"` and keeps the
runner's reason in `error` (task M, `task_run`). `lineage.display_status` shows "Could not start: <reason>" (tone
attention), where `<reason>` is the runner's text after "could not start: ", first line, at most 80 characters
(task L, which also adds `start_refused` wherever `lineage` lists the failure reasons).

### D3c. Preflight at submit (F3c, best effort)

At admission, for a task that sends `repo` (so not a `review_of` task, which sends `cwd`): if every node the task
could run on (the pinned node, or each eligible node) reports a non-empty `allowed_roots` in its health and the
repo's real path is under none of them, the submit is refused with 400
`"repo <path> is outside the allowed roots of <node(s)>"` and no task row is written. A node that reports no
`allowed_roots` is never a reason to refuse. The check can only reject early; passing it promises nothing (the
runner also applies denied paths and policy roots).

### D3d. Explicit `supersedes` (F3d)

`TaskIn.supersedes` (optional task id; MCP `spawn_task(supersedes=)`). The named task must exist, be in `failed`,
`interrupted`, `blocked` or `capped`, and have no resolution; otherwise 400 with the reason. Its repo may differ
from the new task's: resubmitting against the corrected repo is the main use (investigation 3.3). When the new
task is created, the named task gets resolution
`{"kind": "resolved_by", "task_id": <new id>, "title": <new title>, "at": now}` and a `task.resolved` event, so it
reads "Superseded by <new id>". A spawn without `supersedes` changes nothing; nothing is ever guessed from titles.

The investigation asked for owner sign-off on this field; the owner's "No input required from me" (2026-12-04)
covers it. It lets an `operate` caller record exactly one resolution, "resolved by the task I am creating now";
every other resolution stays behind the admin-scope `/resolve` route.

### D4a. Close on positive proof only (F4a)

Task M. `merge_close` gets one function that answers "is this task's work proven to be on main?":

`merged_proof(task: dict) -> str | None` (blocking git; call it through `asyncio.to_thread`). It returns a short
sha, or `None`. It answers only for a build-like task (kind not in `READ_ONLY_KINDS`, no `review_of`, not
pipeline-owned) with a repo that exists and a branch that is not `main`/`master`; the task's state is the caller's
business. Two proof paths:

1. Today's rule: the branch has commits of its own and its tip is an ancestor of main. The sha is the branch tip.
2. New, used only when the branch ref is missing: a commit on main's first-parent history whose subject starts
   with `Merge fleet/<id>` followed by end of line or a character that cannot be part of an id (so `t-ab12` does
   not match `t-ab12cd34`). The sha is that merge commit. The history is read once per repository per sweep
   (`git log --first-parent -n 2000 --format=…`), not once per task.

`close_if_merged` keeps its eligibility rules (state `review`, build-like kind, not pipeline-owned) and closes when
`merged_proof` returns a sha. Ancestry alone still never closes a task.

### D4b. Cleanup of a merged review task completes it (F4b)

Task W (wave 2, `tasks.py`), using M's functions. `tasks.cleanup` on a task in `review` asks
`merge_close.merged_proof` **before** the runner removes the worktree and before the branch is deleted, under the
task lock. With a sha, the task moves to `done` in the same call and `merge_close.record_merged_outcome(task, sha)`
runs (D9). Without one it keeps today's behaviour (cleaned, stays in `review`). A task that `close_if_merged`
already moved to `done` is unaffected.

### D4c. Honest `review` labels (F4c)

Server (task L). A resolution keeps precedence, as today: a task with a resolution shows the resolution label
("Superseded by …", "Handed off → …") whatever follows. Otherwise, for state `review`, `lineage.display_status`
returns the first that applies:
1. "Review finished" (tone resolved) for a read-only kind (`review`, `re_review`, `final_review`,
   `security_review`, `check`) or a task with `review_of`. `review_of` is added to `task_view.WORK_COLUMNS`, which
   does not select it today.
2. "Merged? check" (tone attention) for hint `merged_unproven`: the branch is at or behind main with no commits of
   its own.
3. "Branch gone: check" (tone attention) for hint `no_branch`: the branch or the repository is missing and no
   merge commit names the task, so the task can never auto-close.
4. "Ready for review" (tone ok).

And for a **failed** task with `failure_reason` `gate_failed`, no resolution and hint `merged` (its branch is
proven merged): "Merged after failure: check" (tone attention).

The sweep's findings are kept in memory, not in the database: `lineage.MERGE_HINTS: dict[str, str]`, task id →
`"merged_unproven"`, `"no_branch"` or `"merged"`. Task L defines it (empty) and reads it at call time
(`lineage.MERGE_HINTS.get(id)`, never a copy taken at import). `task_view` passes the hint to `display_status` and
puts it on the task row as `merge_hint` (absent when there is none). Empty after a restart until the first sweep.

Task M fills it: each `merge_close.sweep` pass builds a new dict and assigns it in one statement
(`lineage.MERGE_HINTS = hints`), so a reader never sees a half-built map. The pass looks at the build-like tasks in
`review` and at unresolved `gate_failed` tasks, at most 300 tasks per pass, newest first, with the first-parent
history read once per repository (D4a).

UI (task U): `format.ts` no longer has its own review label; it shows the server's `display`. `insights.ts` does
not propose "Send to builder" for a task whose `merge_hint` is `"merged"`.

### D5. `cleanup` and `complete` agree (F5)

Task L.
- `cleanup` returns the controller's task view, with the runner's answer under `job` **and** its `branch_kept` and
  `reason` keys also at the top level, where the MCP `cleanup_task` tool reads them (`master/mcp/server.py:662`).
  It sets `cleaned_at` itself and emits `task.cleaned_up` only when `cleaned_at` was not already set (so manual
  cleanup followed by the retention sweep emits one event). Callers that read the old return value
  (`intel_routes.py`, `merge_close.py`, the MCP tool, `Actions.tsx`) keep working unchanged.
- `complete` on `done` returns 200 with the task and emits nothing (C1).

### D6. Server-side counts (F6)

- `GET /api/needs-you` → `{"count": n, "tasks": [{"id", "title", "state", "display"}]}`: every task in
  `awaiting_approval` or `blocked`, plus every `capped` task with no resolution, over the whole table.
- `GET /api/counts` → `{"total": n, "by_state": {state: n}, "needs_you": n,
  "review": {"finished": n, "ready": n, "merged_check": n}}`.
- `ui/src/lib/data.ts` and `insights.ts` take the Briefing count and the tab badges from these, not from the
  loaded rows; nothing depends on `limit=300` for a count.

### D8. Activity labels (F8)

The Activity page's event formatter gives a sentence for `service.alert`, `service.heal`, `node.disk_low`,
`budget.rules_invalid` and the other `budget.*` types, and a readable fallback for any type it does not know (the
type with dots and underscores turned into words, plus the subject), so no row shows only a raw type. Consecutive
rows with the same type and subject collapse into one row with a count.

### D9. Merged outcome on close (F9)

Task M: `merge_close.record_merged_outcome(task: dict, sha: str) -> bool`. It writes
`outcome = {"kind": "merged", "commit": <short sha>, "at": now}` on the task's **root** (`store.task_root`) and
returns True, but only when both hold:
- the root has no outcome yet, and
- the closing task is the root itself, or no other task of the same chain is in an ACTIVE state, in `review` or in
  `blocked`.

The second rule exists because a root outcome of `merged` makes every settled attempt of the chain read "Merged"
(`task_view.py:139-142`): recording it while a sibling still waits for review or for the owner would hide that
sibling. In that case the task closes and nothing is recorded; the last task of the chain to close records it.

`close_if_merged` calls it with the sha from `merged_proof` (taken before the branch is deleted). A child task
closes without error. The manual path (`tasks.cleanup`, D4b) calls the same function from wave 2.

## Where

| File | Change | Task |
|---|---|---|
| `master/controller/lineage.py` | D2 labels and `resolution_targets`; D3b label; D4c labels, `MERGE_HINTS` | L |
| `master/controller/task_view.py` | D2 `live_display`; D4c: pass the hint, `merge_hint` on the row, `review_of` in `WORK_COLUMNS` | L |
| `master/controller/tasks.py` | D2 `RESOLVABLE`, `set_outcome`; D5 `cleanup`; `complete` (with C1) (L). D4b (W) | L then W |
| `master/controller/task_run.py` | D3a, D3b | M |
| `master/controller/merge_close.py` | D4a `merged_proof`, D4c hints, D9 `record_merged_outcome` | M |
| `master/controller/ui_api.py` | D1 (U); D6 routes (X) | U then X |
| `master/controller/ui/src/**` | D1, D2, D4c, D8 (U); D6 in `lib/data.ts`, `lib/insights.ts` (X) | U then X |
| `master/controller/ui/dist` | Rebuilt (`npm run build`) and committed as the task's last commit | U, X |
| `master/controller/task_admission.py`, `task_nodes.py`, `task_state.py`, `master/mcp/server.py` | D3c, D3d | A |

No task edits `budget.py`, `handoff.py` or `nodes/runner.py`.

## Acceptance criteria

1. Work item = gated build (passed) + gateless review: gate reads "passed, round 1"; nothing reads "running".
2. Work item = one build whose gate was `skipped`: "No gate". Gate `not_run`: "Gate did not run", bad tone.
3. A finished chain with a planned gate stage and zero gate rounds shows no "planned".
4. An unresolved capped task reads "Capped, needs a decision" (attention); a capped task that was handed off reads
   "Handed off → …"; one accepted as partial reads "Accepted as partial".
5. `POST /resolve` on a capped task → 200. `POST /outcome` `merged` on a capped root → 200 and the root's state is
   `done`. A capped task with a retry child shows the same rescue label a failed one would.
6. `STATE` in `format.ts` has exactly the controller's states (Python test); no page shows a raw state string.
7. UI: Complete on a capped task asks for a reason and posts `accept_partial`; Complete is disabled on done and
   cancelled.
8. Runner stub answers 429 once, then 200: the task reaches `working`; there is no `task.failed` event; while it
   waits its error reads "runner busy, retrying" and its state is `queued`.
9. Runner stub answers 429 every time: the task is still `queued` after 25 start attempts spread over ten
   minutes of (patched) clock, with `not_before` and `budget_wait` NULL throughout and no
   `capacity.restart_requeued` call; once the clock passes `BUSY_GIVE_UP_S` it fails with
   `failure_reason="start_refused"`. A second start attempt before `retry_at` does not call the runner.
10. Runner stub answers 403 "path not allowed": state `failed`, label "Could not start: path not allowed".
11. Submit with a repo outside every eligible node's `allowed_roots` → 400, no task row. The same repo on a
    `review_of` task is not refused by this check. A node with no `allowed_roots` in health never refuses.
12. Spawn with `supersedes=t-x` (failed; once with the same repo, once with another): `t-x` reads "Superseded by
    <new id>". `supersedes` naming a `done` task, an already resolved task or an unknown id → 400 and no task row.
    No `supersedes` → no change.
13. A review task whose branch ref is gone but main has `Merge fleet/<id>: …` on its first-parent history closes
    on the next sweep. A fresh branch at main's tip with no commits does not close and gets hint
    `merged_unproven` ("Merged? check"). A review task whose branch is gone with no merge commit does not close and
    gets hint `no_branch` ("Branch gone: check"). `Merge fleet/t-ab12cd34` does not close task `t-ab12`. One sweep
    over 50 tasks of one repository reads the first-parent history once.
14. `cleanup` of a review task with a proven-merged branch → state `done`, one `task.cleaned_up` event, and its
    root reads "Merged · <sha>". `cleanup` of a review task with unmerged commits → still `review`.
15. Read-only review in `review` reads "Review finished", and so does a task with `review_of` read through the
    work view; a build with unmerged commits reads "Ready for review"; a review task with a resolution keeps its
    resolution label whatever its hint; a `gate_failed` task whose branch is merged reads "Merged after failure:
    check", its row has `merge_hint="merged"`, and the console proposes no "Send to builder" for it. A reader that
    holds `lineage.MERGE_HINTS` across a sweep never sees a partly filled map (the sweep replaces the dict).
16. `cleanup` returns the task view with `job`, and `branch_kept`/`reason` at the top level as well; `cleaned_at`
    is set; cleanup followed by the retention sweep emits one `task.cleaned_up`. `complete` twice → 200 both
    times, one state change.
17. With 400 tasks stored and three that need the owner among the oldest 100, `GET /api/needs-you` returns
    `count: 3` and the Briefing shows 3. `GET /api/counts` `by_state` sums to `total`.
18. Activity: `service.alert`, `node.disk_low`, `budget.rules_invalid` rows each read as a sentence; an unknown
    type reads as words, not as a raw type; five identical consecutive rows show as one row with "×5".
19. An auto-closed root task reads "Merged · <sha>". An auto-closed child whose chain has nothing else open closes
    without error and its root reads "Merged · <sha>". An auto-closed child with a sibling still in `review` (or
    `blocked`) closes, the root gets no outcome, and the sibling's label is unchanged. A root that already has an
    outcome keeps it.
20. Every existing test in `scripts/gate.sh` still passes; tests changed only where they assert the old behaviour
    named above (429 → failed, "Ready for review" for read-only reviews, cleanup's return value).

## Test cases (write first, failing)

Each build task commits its failing tests first, then the implementation. New Python test files get their own
line in `scripts/gate.sh` (tests run one file per process), inserted after the anchor line the build plan names
for the task. `tests/test_dashboard_display.py` (L) and `tests/test_merge_close.py` (M) pass on main today
(checked 2026-12-04) but are not in the gate; each task adds its file.

- `tests/test_dashboard_display.py` (L): AC 4, 5 (rescue label), 10 (label), 15 (labels with a hint passed in).
- `tests/test_completion_rules.py` (L, shared with the controller spec): AC 5, 16 (`complete`).
- `tests/test_cleanup_safety.py` (L): AC 16.
- `tests/test_task_start.py` (new, M): AC 8, 9, 10 (state, `failure_reason`, `error`).
- `tests/test_merge_close.py` (M): AC 13, hints for 15, 19. Real git in a temporary repository.
- `tests/test_ui_api.py` (U): AC 1, 2 (server shape); new `tests/test_ui_states.py` (U): AC 6.
- UI vitest (U): `work.test.ts` AC 1 to 3; `format.test.ts`, `states.test.ts` AC 4, 6; an `Actions` test AC 7;
  `insights.test.ts` AC 15; `events.test.ts` AC 18.
- `tests/test_spawn_preflight.py` (A, shared with the controller spec): AC 11, 12.
- `tests/test_task_wiring.py` (new, W): AC 14, end to end with real git: a build in `review` is merged with a
  `Merge fleet/<id>` commit; `cleanup` leaves it `done` with one `task.cleaned_up`; a second `complete` is a 200;
  the root reads "Merged · <sha>".
- `tests/test_ui_api.py` (X): AC 17; `data`/`insights` vitest (X): AC 17.
- **Scenario tests**, `tests/test_scenarios_dashboard.py` (new, task X, wave 2, on top of everything wave 1
  merged): drive the FastAPI app on a temporary database with a stub runner, one test per story:
  1. *Capped is visible and actionable.* A task driven to `capped` appears in `/api/needs-you` with "Capped, needs
     a decision"; `complete` with no body is a 409; `resolve` is a 200 and it leaves the needs-you list.
  2. *Busy runner.* The runner answers 429 then 200: the task ends up `working` and the event log has no
     `task.failed`.
  3. *Refused start.* The runner answers 403: the row reads "Could not start: …".
  4. *Review after build.* A gated build followed by a gateless review: the work item's gate summary is the
     build's, and the review reads "Review finished".
  5. *Counts beyond the slice.* 400 tasks with three owner-needing ones outside the newest 300: the count is 3.
  The sixth story, *merged, then cleaned by hand*, is W's end-to-end test above (it needs W's `tasks.py` change,
  which X's worktree does not have).

## Rollout

As in the controller spec: wave 1 (L, M, U, K, G), restart; wave 2 (A, W, X), restart; final Codex review;
simulation. After the last restart the orchestrator checks the live console read-only: `/api/counts` against a
direct count in `fleet.db`, `/app/work/t-c434c3e0` shows no running gate, and the `review` rows show more than one
label. Nothing is pushed: the owner pushes.
