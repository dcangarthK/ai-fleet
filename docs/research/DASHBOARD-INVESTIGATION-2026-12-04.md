# Console dashboard and task lifecycle investigation, 2026-12-04

Scope: read-only. Console at `http://127.0.0.1:8700/app/`, the controller API, `fleet.db` (opened read-only), and code in
`master/controller/*.py`, `master/controller/ui/src`, `nodes/runner.py`. No task, rule, hold or node was changed.
Data pulled 2026-12-04 ~00:20 local: 762 tasks (763 at the final check, after this review task was added) (created 2026-11-11 to 2026-12-04), 12,412 events (2026-11-11 to 2026-12-04).
Task states at the pull: done 489, review 136, failed 65, cancelled 45, capped 27, working 1 (a live map task), others 0 (sum 763 with the live task; counts moved by 1-2 while I worked).

Method note. Counts come from `GET /api/tasks?limit=100000` and read-only SQL on `fleet.db`. Every "root cause"
below cites the code line that produces the behaviour. Anything I could not prove is marked **unverified**.

---

## 0. Summary

Top 5 problems (all verified unless marked):

1. **"Gate: running" shows forever on completed work.** `ui_api._gate_summary` (`ui_api.py:57-64`) returns
   `passed: None` for a `no_gate`/`skipped` gate result, and `gateRounds` (`ui/src/lib/work.ts:115-117`) counts that as a
   gate round. A review attempt (which never has a gate) is the last "gated" attempt, so the Gate stage reads "running".
   Seen on `t-81b7bbc9`, `t-c434c3e0` (both done and merged). It hits every chained work item with a review after a build.
2. **`capped` is an unknown state in the UI.** Missing from `TaskState` (`api.ts`), `STATE` and `TASK_TABS`
   (`format.ts:5,18`); `display_status` falls through to a lowercase "capped" label (`lineage.py:215`). 27 tasks;
   11 show plain "capped", beside a "Done" column on the Work page. `Send` is disabled for it (`components/work/Actions.tsx:12`, `:94-95`), the server's `RESOLVABLE` omits it (`tasks.py:531`, so Resolve returns 409) and `set_outcome` does not move it to done (`tasks.py:603`). The Complete button itself is enabled for every non-live state (`Actions.tsx:97`).
3. **Start refusals fail the task at once and stay "Needs you" forever.** `task_run.py:85` turns any runner refusal other
   than 409/502 into `failed`. 25 tasks died this way (14 "path not allowed", 1 "path does not exist", 10 "runner is busy"),
   none was retried. The owner resubmitted at least 15 of them as new unlinked tasks; the dead rows stay "Failed: error
   / Needs you" (`/app/work` shows "11 need you").
4. **Merged or finished work sits in `review` labelled "Ready for review".** 137 tasks. `merge_close` closes only a
   build-like task whose branch still exists, has own commits and is an ancestor of main (`merge_close.py:28-79`). 81
   are read-only reviews that nothing ever closes, 24 have no branch ref left (cleanup deletes a merged branch of a review task, `tasks.py:683-690`, probable cause),
   11 have no repo, 4 are merged with no own commits, 17 are real unmerged work.
   The Now page proposes "Send the gate failure on t-0e45267e back to its builder" for a failed task whose branch is already merged
   (`60f2e9b`; `insights.ts:106` ignores merge state).
5. **`cleanup`/`complete` leave inconsistent rows.** `cleanup` returns the runner job record (state "exited"/"capped"),
   not the task (`tasks.py:666-700`); it and `merge_close` never set `cleaned_at` (only the retention loop does,
   `controller.py:1207-1225`), so 125 tasks have a `task.cleaned_up` event and `cleaned_at` NULL, and 266 tasks were
   cleaned twice. `complete` on an already-done task returns 409 (`tasks.py:527`), which is how the orchestrator hit
   the `t-c434c3e0` race with `merge_close`.

Top 5 fixes (details in section 6): F1 gate summary; F2 render `capped`; F3 start-refusal handling (429 wait, clear reason, best-effort preflight, explicit supersede); F4 review triage (close on positive proof, cleanup completes a merged review, honest labels); F5 make
`cleanup`/`complete` idempotent and consistent (return the task, set `cleaned_at`). Then pagination (F6), notification
noise (F7), Activity labels (F8), merged outcome from auto-close (F9), node housekeeping (F10).

---

## 1. Per-page findings

The console was walked in the built-in browser; every route loaded with no console errors (checked on `/app/`).
Requests on load: `/api/tasks?limit=300`, `/api/live`, `/api/budget/status`, `/api/fleet`, `/api/models`, `/api/events`.

| Route | What I saw | Problem |
|---|---|---|
| `/` Now | Briefing "17 items need you. 1 task running and 0 queued", 33 anomalies, 9 next-best actions | Proposals ignore merge state: "Send the gate failure on t-0e45267e back to its builder" (branch `fleet/t-0e45267e` is an ancestor of main, merge commit `60f2e9b`); "Review t-9fb17eaa with Fable" (branch gone, work merged, see 3.4). "Same model built and reviewed" anomalies stay on closed pipelines. Built from `useTasks()`, which only sees 300 of 762 tasks. |
| `/work` | "100 work items. 11 need you, 3 waiting to merge" | Fetches `limit=100`; `/api/work?limit=500` returns 456 items, so 356 are hidden. Failed rows "Needs you" although a resubmission succeeded (3.3). A `capped` row shows lowercase "capped" in Status and "Done" in the next column. |
| `/work/:root` | Chain header "Gate: running (2 of 3 stages done)" on `t-81b7bbc9` and `t-c434c3e0`, both merged | See problem 1. For `t-32ceeac7` (start-refused) the page offers Send, Cancel, Complete, Resolve, Outcome, Clean up: all actions at once, no hint which applies. |
| `/lineage` | Graph defaults to "Last hour": 5 attempts, 4 work items | Works. A `capped` attempt is not in `lineageGraph.ts:103` TERMINAL, so it is drawn as live. |
| `/plan` | r8, 16 items, "Plan seen r6 (2 revisions behind)", 4 blocked, 5 with no next step, 9 unchanged over 2h | Plan items are the leader's notes; "P0 ... no next step" has been stale 14 days. Not a task state; outside this scope. |
| `/budget` | Codex 13% weekly, 4% 5-hour; accounts and holds; forecast | Consistent with `/api/budget/status`. "Opencode 1/2" and 1 running match the live map task. No defects found. |
| `/nodes` | 4 nodes: master (up), MacBook (offline 4d, "on battery 1%"), `laptop-0ir6d81o` twice (offline 19d and 15d) | Two rows with the same hostname (different tailnet IPs), both offline for weeks, only Drain/Details: no way to forget a node. Each offline node adds to the "is offline" line in the Briefing. |
| `/models`, `/evals` | Catalog and leaderboard | Evals shows "incomplete: N cases errored" rows beside complete ones in one ranking. |
| `/roles` | Every role row "Not routed / sync failed: All connection attempts failed" | The local-llm gateway was down. The page shows it but nothing links to what to do. |
| `/policies`, `/skills` | Load, show v1 from 23d ago | No defects found. |
| `/activity` | Newest first | `service.alert` and `budget.rules_invalid` print as their raw type name with no task and no text; 3 `service.alert` rows every 15 minutes (3,547 in the DB). |
| `/settings` | Notification rules, all 9 enabled | Rules cover awaiting_approval, blocked, auto_approve_exhausted, pipeline.*, node.offline, budget.soft, model.state only (see section 4). |
| `/live`, `/overview`, `/tasks`, `/pipelines` | Redirect (`LegacyRedirect`): `/tasks` lands on `/work` | The old Tasks tabs (`TASK_TABS` in `format.ts`) are no longer reachable from the nav, so a `capped` task has no tab at all. |
| `*` | "Page not found" | Fine. |

---

## 2. Task states and how the UI shows them

Code state machine (`task_state.py:36-41`): ACTIVE = queued, awaiting_approval, starting, working; SETTLED = review,
failed, blocked, interrupted, done, cancelled, capped; RESUMABLE = review, failed, blocked, interrupted, capped.
`budget_wait` is a column on queued tasks (`'limit'`/`'slot'`), not a state.

| State | Count now | Label (source) | Correct? |
|---|---|---|---|
| queued | 0 | "Queued" / limit wait text (`live_display`) | Yes |
| awaiting_approval | 0 (11 events ever) | "Needs approval", attention | Yes |
| starting | 0 | "Starting" | Yes |
| working | 1 | "Running" | Yes |
| blocked | 0 (387 events) | "Blocked", attention | Yes |
| review | 136 | "Ready for review", tone ok (`lineage.py` display_status) | **No**: shows green "Ready" for read-only reviews finished days ago, merged builds, and work with no branch. |
| done | 489 | "Done"; "Merged · sha" only when `outcome` is set | **Partly**: only 15 tasks have an outcome, so most merged builds read "Done". |
| failed | 65 | "Failed: error/gate/loop" attention; resolved ones "Superseded by...", "Handed off" | **No** for 13+2 start-refused tasks that were resubmitted (3.3). |
| cancelled | 45 | "Cancelled" | Yes |
| capped | 27 | Falls through to `{"tone":"muted","label":"capped"}` (`lineage.py:215`) | **No**: unknown to the UI. 16 have a `handed_off` resolution and render "Handed off"; 11 show plain "capped". |
| interrupted | 0 | "Interrupted" | Not exercised |

Where the UI's list of states differs from the code:

- `ui/src/lib/api.ts:9-10` `TaskState` has no `capped`. `format.ts` `STATE` (line 5) has no `capped`; `TASK_TABS` (line 18)
  puts it in no tab; `needsYou` (line 33) ignores it; the `complete` action is offered for review/failed/interrupted/blocked
  only, while the API's `complete` accepts `capped` (`task_state.py` RESUMABLE; 17 `task.done` events came from `capped`). In `Actions.tsx` Complete is enabled for done/cancelled too, where it returns 409.
- `lib/lineageGraph.ts:103` TERMINAL omits `capped` and `review`; `lib/work.ts:75-76` ACTIVE_STATES includes `blocked`,
  BAD_STATES omits `capped`; `lib/insights.ts:41` RESUMABLE includes `capped`. `components/work/Actions.tsx:11-12` is a fifth copy (LIVE and RESUMABLE sets, RESUMABLE omits capped, includes done). Five places, five different answers.

---

## 3. Stuck and mislabelled tasks, with root causes

### 3.1 `t-81b7bbc9`: "capped" at cleanup although its work merged

Evidence: DB state `capped`, resolution `handed_off` to `t-c597f4b7` (kind retry), `gate_result.state="skipped"`,
`cleaned_at` NULL. Events: queued, starting, working, capped (12-03 00:00), cleaned_up (00:18). The runner job
for `t-81b7bbc9` hit its cap; the controller handed the work to `t-c597f4b7`, which merged (`e0c5556`).
Root cause of the confusing "capped": `tasks.cleanup` returns the **runner's job record** (the runner builds it with `self.public(job)` at `runner.py:3986`; the controller route returns it as `out`, `tasks.py:694`), whose `state` is the runner job state (`capped`, `exited`), not the controller task state. The row itself
is correct for what it is (a capped attempt whose work was handed off); the Work page chain shows "capped" lowercase
and "Gate: running" (problem 1) for it. The branch `fleet/t-81b7bbc9` still holds the runner's autosave commit
`f7955e9` (runner cleanup commits uncommitted changes with `--no-verify`, `nodes/runner.py` ~3959-3990).

### 3.2 `t-c434c3e0`: `complete_task` said "can't complete a task that is done"; cleanup said "exited"

Events: review (20:08), review (20:22:20), then `task.done` + `task.cleaned_up` + `task.auto_closed` at 20:22:39,
then a second `task.cleaned_up` at 20:24:45 from the orchestrator. `merge_close` auto-closed the task 19 s after it
reached review (`merge_close.py:76-81`). The orchestrator's `complete_task` then hit `tasks.py:527`
(`raise HTTPException(409, f"can't complete a task that is {task['state']}")`), because `complete` only accepts RESUMABLE
states (`tasks.py:523-528`). The "exited" is the runner job state, same cause as 3.1. `cleanup` is idempotent at the
runner but not in the log: it emits a second `task.cleaned_up` (266 tasks have two or more).

### 3.3 Start refusals: failed with no retry, stay "Needs you" (25 tasks)

Cause chain:
1. Admission/placement checks `node["running_tasks"]` from the controller's own table (`task_nodes.py:242-246`) and the policy's
   `max_concurrent` (`task_nodes.py:372-376`). It never compares the runner's `max_jobs` or the runner's `allowed_roots`, although
   `allowed_roots` and `max_jobs` are in `HEALTH_FIELDS` (`task_nodes.py:133-134`) and so are known to the controller.
   `grep allowed_roots master/controller/*.py` finds no check outside policy and health fields.
2. The runner then refuses: `check_path` raises 403 "path not allowed by this node's runner policy"
   (`runner.py:1691`) or 400 "path does not exist or is not a directory" (`runner.py:1679`); `runner.py:3486` raises 429
   "runner is busy" when running jobs ≥ `max_jobs`.
3. `task_run.py:79-86` handles only 409 (adopt) and 502 (retry on recover); any other status goes to
   `transition(task, {"starting"}, "failed", error="could not start: ...")` (line 85). No retry, no backoff, no re-queue.

Data: 25 failed tasks have `error` starting "could not start" (14 path not allowed, 1 path missing, 10 busy). Repos: the
lombard worktrees and repos, `.ai-fleet/worktrees/t-*` (reviews given a worktree as `repo` instead of `cwd`, which the runner
refuses, `runner.py:1668-1672` comment), `/spotify-skin`, `/tv-launcher`, `ai-fleet-scratch/opencode-smoke`, plus `ai-fleet` and
`ai-fleet/tandem` for the busy ones.
All 25 have `started_at` NULL; each failed within a second of creation.
Dashboard effect: label "Failed: error", tone attention, counted by `/work` as "Needs you". 15 were manually resubmitted as new tasks
that succeeded minutes later, with no link: same-title+repo successors for 13 (`t-48ad439d`→`t-ddab37a9`, `t-1c495003`→`t-526fc49f`,
`t-6cb4bf1f`→`t-281ed4b1`, `t-0aeea457`→`t-bd827094`, `t-a9cfaeb6`→`t-d2b3d18a`, `t-102a4cc1`→`t-013adef0`, `t-96017b9e`→`t-10c5d004`,
`t-c4d4597e`→`t-0f258a23`, `t-aba676af`→`t-c534fc70`, `t-63d06468`→`t-b915b1a0`, `t-6c1f3771`→`t-bc849a37`, `t-a1acd3d9` and
`t-6b6cc20b`→`t-3255f79b`) and same title with a corrected repo for 2 (`t-32ceeac7`→`t-330d21a6`, `t-0ab83454`→`t-32154cc3`, seen
on `/app/work`). Nothing resolves the dead row: `auto_resolve` (`task_state.py`) fires only on `parent_id`/`link` chains.
Remaining start-failed with no successor: `t-fb77887f`, `t-f23784d4`, `t-c218a935` (**unverified** whether still wanted).

### 3.4 Review backlog: 136 tasks, nothing closes most of them

By kind (at first pull, 136): read-only reviews 80 (review 29, re_review 24, final_review 12, security_review 15), draft 16, test 6, lead 4,
merge 1, kind unset 2, builds 18, fixes 9. Review dwell time: median 5 min, p90 4.2 h, max 11.7 days (66 tasks over 2 h).
`merge_close._eligible` (`merge_close.py:61-63`) excludes read-only kinds, `review_of` and pipeline-owned tasks. For the
rest, the close needs all of: repo exists (`:69-72`), branch exists with own commits (`has_own_commits`, `:28-41`, any failure
means False), and `tasks._branch_merged`. Re-bucketed at the final check with a script over the 137 review tasks (disjoint buckets, they sum to 137):
- **81 read-only** (review/re_review/final_review/security_review/check or `review_of` set): excluded by design, nothing closes them.
- **24 branch ref missing** (e.g. `t-85d05045`, `t-b3c36666`, `t-3255f79b`, `t-cfb17be7`, `t-a7e1a669`): `has_own_commits` returns False,
  silently. Merge state cannot be told from the row. For `t-85d05045`/`t-b3c36666` I found no commit mentioning them in ai-fleet
  (**unverified**). **Probable cause (reviewer finding, matches 4 review tasks `t-9e1c6264`, `t-66b8e177`, `t-00bc3559`, `t-53d53e99`
  that have a `task.cleaned_up` event):** `cleanup` is allowed in review (`tasks.py:671`) and deletes a merged branch (`tasks.py:683-690`);
  after that `has_own_commits` is False forever and the task never auto-closes. Whether the other 20 were cleaned the same way is unverified.
- **11 repo missing or no repo** (e.g. `t-526fc49f`, `t-f92653bd`; includes the lead tasks): `:69-72` returns False.
- **4 merged, no own commits** (`t-9fb17eaa`, `t-370342dc`, `t-219f418f`, `t-c0a4f7c9`; branch exists, tip equals the oldest reflog entry and is an ancestor of main): `has_own_commits` False. A branch created at main's tip and never committed to looks identical, so "merged work" is not proven for these four (see F4: do not close on ancestry alone).
- **17 real unmerged work** (e.g. `t-013adef0`, `t-121375c0`, `t-700dbe6f`): a few are 17 days old.
(The earlier 31/4/17/4 split in a first draft overlapped; this one does not.)
`t-0e45267e` is a different case: state **failed**, branch merged (`60f2e9b`). `sweep` reads review tasks only (`merge_close.py:90`), and the "Send to builder"
proposal comes from `ui/src/lib/insights.ts:106`, which ignores merge state.
`task.auto_close_failed` fired 6 times on 11-25 (`t-700dbe6f`, `t-cfb17be7`, `t-3f892237`, `t-2cb99fe4`, `t-a7e1a669`, `t-42744395`),
all "disk I/O error" at stage `check`. `_failed_seen` (`merge_close.py:44-51`) suppresses only the **event**; `sweep` retries
`close_if_merged` on every pass (`:87-98`). So "emits once per process" is not why they stayed in review: why those six stayed
is **unproven** (a persistent disk error or a missing branch are both possible). The same period has 211 `node.disk_low` and 4,329
`service_heal` rows (possible link, **unverified**).
All of these show the same green "Ready for review" label, so the owner cannot tell "needs me" from "finished two weeks ago".

### 3.5 Other stuck patterns (all historical)

- Working too long: `t-253101a7` (codex build, working 7.6 h until the owner cancelled, 11-12) and `t-12eb0c18` (6.2 h, 11-16/17). Stall
  detection (`stall.py`, idle after 15-40 min) did not stop them; when it shipped is **unverified**. `task.unreachable` ×17, `task.overrun` ×8,
  `task.loop_cut` ×8, `task.stall_alert` ×0.
- Queue: median 0 s; 5 queues over 2 h, max 4.1 h (`t-54eebb94`; waiting on a usage limit).
- awaiting_approval: 11 events, max 22.2 h (`t-dc30df96`, 11-25 08:44 to 11-26 06:59). It then blocked three more times for the same tool
  (`Glob`), each approval one tool at a time, four runs for a read-only review.
- Capped dwell: median 4 min, max 79 min (`t-91dadd20`).
- Failed dwell: 21 over 2 h (they wait for an owner decision, see 3.3).

---

## 4. Manual owner actions

| Action | Why a human | Automatable? | How the owner learns | How often |
|---|---|---|---|---|
| Approve a task in `awaiting_approval` (supervised/full ceiling, policy) | Mode or ceiling above auto-edit | Partly: read-only kinds in a read-only mode are already auto-approved | `task.awaiting_approval` rule (macos-notify, enabled); Now "needs you" | 11 events; wait max 22.2 h |
| Unblock (`blocked`, a tool needs approval) | A tool outside the allowed set | Mostly done: 369 of 387 blocks auto-approved | `task.blocked` rule fires on **all 387**, so 95% of notifications resolve themselves | 18 manual `task.approved` |
| `task.auto_approve_exhausted` / `held` | 3 rounds used; held | No (guard against loops) | Rule enabled | 2 and 3 |
| Complete (close) a `review` task | Nothing closes read-only reviews, no-branch work, drafts | **Yes**: see F4 | Nothing: only the "Ready for review" label | ~406 of 489 `task.done` with a known source came from `complete` (438 from review, 31 failed, 17 capped, 3 blocked = 489; minus 83 `auto_closed` = 406) |
| Clean up | No automatic cleanup except the 7-day retention for done/cancelled | **Yes**: `merge_close` already does it for its set | none | 404 manual or auto `cleaned_up`, 339 retention |
| Resolve / dismiss a failed task | Start refusals and superseded retries | **Yes**: F3 | "Needs you" count on `/work` | 45 `task.resolved` |
| Set outcome "merged" | The controller never sets it on auto-close | **Yes**: F9 | none | 15 times; 22 of 132 done builds show "Merged" |
| Cancel | Wrong or stuck task | No | n/a | 45 |
| Resubmit a start-refused task | No retry (3.3) | **Yes**: F3 | none (no failed rule) | ≥15 |
| Send gate failure back to the builder | Round budget 3 | Partly (pipeline does it) | Now "Send to builder" | 9 build + 9 fix gate failures |
| Node approval / enrollment | Security: new machine | No | no rule for enrollment; `enrollment.completed` 3, `failed` 2 | 4 approved nodes |
| Node offline housekeeping (forget a stale node) | No such action exists | **Yes**: F10 | `node.offline` rule (162 events) | duplicate `laptop-0ir6d81o` rows now |
| Budget rules, holds, overrides | Money and fairness | No | `budget.soft` rule only; `budget.refused` ×59, `budget.limit` ×21, `budget.queued` ×31 do not notify | `budget.rules_changed` 10, `rules_invalid` 6, `override` 1 |
| Re-queue after usage limit | Not needed: queued with `not_before`, resumes itself | Already automatic | `budget.limit` (no notification) | 21 |
| Sign in (Claude/Codex profile) | Credentials: never automatic | No | Budget page banner | n/a |
| Merge a branch to main | Policy: orchestrator/owner only | No | Now "READY TO MERGE" | many |

Events that need an owner but have **no notification rule**: `task.failed` (169; including start refusals), `task.auto_close_failed` (6),
`task.stall_alert`, `task.overrun` (8), `task.loop_cut` (8), `leader.escalated` (4), `budget.refused`/`budget.limit`, `node.disk_low` (211),
`service.alert` (3,547), `service.restart_failed` (261), enrollment requests.

---

## 5. Event and state consistency

1. **`cleaned_at` is set only by retention** (`controller.py:1207-1225`: done/cancelled, older than `KEEP_WORKTREE_DAYS`=7 (`:68`)). The
   `cleanup` route (`tasks.py:666-700`) and `merge_close` run the same cleanup and emit `task.cleaned_up` without setting it.
   Result: 125 tasks have a `task.cleaned_up` event and `cleaned_at` NULL (done 111, capped 4, failed 4, review 4, cancelled 2); 266 tasks have two or more
   `cleaned_up` events (manual first, retention later). Failed, capped and review tasks are never reached by retention. `cleaned_at` is not in the UI.
2. **`cleanup` returns the runner job, not the task** (`tasks.py:666-700`): callers see `exited`/`capped` for a task that is `done`.
3. **`complete` is not idempotent** (`tasks.py:523-528`): a task that auto-closed between two calls gives 409.
4. **`outcome` is set only by `POST /api/tasks/{id}/outcome`** (`tasks.py:586-604`) on the root task; `merge_close` does not set it.
5. **Unrendered state**: `capped` (section 2). Four UI modules disagree on terminal/active/bad state sets.
6. **Failed-at-start emits `task.failed` with no `task.starting` outcome**: `task.starting` then `task.failed` with `started_at` NULL; `live_display`
   treats it like a work failure (reason "error"), not "refused at start".
7. **Last-event vs state**: 123 tasks have `task.review` as last event and state review (consistent); 28 failed tasks end on `task.failed`; no case of a
   state without a matching event (`transition` is a compare-and-swap and always emits). The inconsistencies are about **what is not recorded**:
   no `task.superseded` when a retry succeeds, no event when a `review` task's branch is merged outside the fleet.
8. **List caps**: `GET /api/tasks` defaults to 200 (`tasks.py:370`), the console asks for 300 (`ui/src/lib/data.ts:13`) of 762; `/api/work` is asked for 100 of 456
   (`data.ts:15`); events 1,000 of 12,412. The "needs you" count, the Briefing and the next-best actions are computed in the browser from those slices, so they can
   miss old items and cannot count the whole backlog.

---

## 6. Fixes, ranked by impact (each is one bounded fleet task; F3 and F4 are split into sub-tasks)

Each task: `kind="build"`, `agent="claude"`/Sonnet (or DeepSeek for F1/F2/F8), gate = the targeted test files named, one worktree. Reviews per the budget rules.

**F1. Gate summary: stop showing "Gate: running" for attempts that never had a gate.** Files: `master/controller/ui_api.py` (`_gate_summary`), `master/controller/ui/src/lib/work.ts`
(`gateRounds`, `gateStage`), `.../lib/work.test.ts`, `tests/test_ui_api*.py`. Scope is wider than "review after build": any work item whose last attempt has a
gate result that is not `passed`/`failed` is hit, including single gateless tasks. Change: `_gate_summary` returns `None` for `no_gate`/`skipped`; `not_run`
(`task_state.py:210`, a named gate that reported nothing) must read "gate did not run" (bad tone), not disappear; `gateRounds` ignores attempts without a real gate result;
a planned `gate` stage with zero rounds must not read "Gate: planned" on finished work (`work.ts:140-145`). Acceptance: build(passed)+review(no_gate) → Gate "passed, round 1";
build(skipped) only → "No gate"; build with `not_run` → "Gate did not run"; finished chain with a planned gate stage shows no "planned"; `/app/work/t-c434c3e0` shows no running gate.

**F2. Render `capped` everywhere, and make its actions work.** Files: `ui/src/lib/api.ts`, `format.ts` (`STATE`, `TASK_TABS`, `needsYou`), `components/work/Actions.tsx:11-12,94-97`,
`lineageGraph.ts:103`, `work.ts:75-76`, `master/controller/lineage.py:215`, `master/controller/tasks.py:531` (`RESOLVABLE` add `capped`) and `:603` (`set_outcome`), `tests/test_dashboard_display.py`, UI tests.
Change: label "Capped (work handed on)" when resolved, "Capped, needs a decision" (attention) when not, and only offer the attention label if Resolve and Complete succeed for it;
one shared state-set module so the five places agree; Complete disabled for done/cancelled. Acceptance: no lowercase raw state label anywhere; `STATE` has every state in the controller's set (a test compares
with the Python set via a fixture); Resolve and Complete on a capped task return 200.

**F3a. Runner "busy" (429) is a wait, not a failure.** Files: `task_run.py:79-86`, `tests/test_task_start.py` (new). Today a 429 goes to `failed` (`:85`); the 502 path just leaves the task in `starting` for `recover()`
(`:81-83`; when `recover()` runs outside a restart is **unverified**, `task_run.py:516`), so do not copy it. Change: on 429 move `starting` → `queued` with `budget_wait='slot'` and a short `not_before`. Acceptance: runner stub 429 once then 200 → task reaches `working`, no `task.failed` event.

**F3b. Start refusal gets a clear reason (400/403).** Files: `task_run.py:85`, `lineage.py` (label "Could not start: <reason>"), tests. Change: `failure_reason="start_refused"`, one `task.failed` notice rule (see F7). Acceptance: runner stub 403 → state failed, label "Could not start: path not allowed".

**F3c. Preflight at admission (best effort).** Files: `task_nodes.py` (`eligible`/`temporary_reason`), tests. The controller sees only `allowed_roots` in health (`runner.py:5183`); the runner also applies realpath, denied paths and policy roots (`runner.py:1677-1691`), so
the check can only **reject early**, never promise acceptance. It must skip `review_of` tasks, which send `cwd` instead of `repo` (`task_run.py:71-75`, `runner.py:3475-3478`). Acceptance: repo outside `allowed_roots` is refused at submit with 400 and no `failed` row; a review task with `cwd` is not blocked by the check.

**F3d. Link a resubmission to the dead task (needs owner sign-off).** Files: `task_admission.py`, `task_state.py` (`auto_resolve`). Same title + repo is a heuristic that mis-resolves repeated titles, so require an explicit `supersedes=<id>` field on spawn (or an owner-approved rule), not guessing.
Acceptance: spawn with `supersedes=t-x` resolves `t-x` as "Superseded by"; spawn without it changes nothing. Note: of 25 refused tasks, 15 have a resubmission; the other 10 have no successor, only 3 are named in 3.3 (the rest are unreviewed).

**F4. Review triage and auto-close (split into F4a-c).**
- **F4a. Close on positive proof only.** Files: `merge_close.py`, `tests/test_merge_close.py`. Keep the own-commits guard (`merge_close.py:4-9`, `:28-41`): a fresh branch at main's tip is trivially an ancestor, so ancestry alone must not close. Add one more proof path: a first-parent commit on main whose message names the exact id (`Merge fleet/<id>`), for tasks whose branch ref is gone. Acceptance: the no-branch task with a `Merge fleet/<id>` commit closes; a fresh no-commit branch at main's tip does not; the four merged-no-own-commits tasks stay in review and are labelled "Merged? check" (F4c) until the owner decides.
- **F4b. Cleanup of a merged review task completes it.** Files: `tasks.py` (`cleanup`, `:671`, `:683-690`). Today cleanup deletes a merged branch while the task stays in review forever (the 4 review tasks with a `cleaned_up` event). Acceptance: cleanup of a merged review task leaves state `done`, one `cleaned_up` event.
- **F4c. Honest `review` labels.** Files: `lineage.py` (display of `review`), `ui/src/lib/format.ts`, `ui/src/lib/insights.ts:106` (no "Send to builder" when the branch is merged; add a failed+merged acceptance case for `t-0e45267e`). Labels: "Review finished" (read-only), "Ready for review" (unmerged commits), "Merged? check" (merged, no own commits). Acceptance: each of the four buckets in 3.4 shows its own label.
- **Not in F4, owner decision:** auto-closing read-only reviews after N days can bury unactioned findings. Needs an owner policy before any build. Dropped from this fix list: "retry after disk I/O error" (the sweep already retries each pass; the cause of the six stuck tasks is unproven).

**F5. `cleanup` and `complete` consistency.** Files: `tasks.py` (`complete`, `cleanup`), `merge_close.py`, tests `test_cleanup_safety.py`, `test_controller.py`.
Changes: `cleanup` returns the controller task view (with the runner job under `job`); sets `cleaned_at` itself; no second `task.cleaned_up` event if `cleaned_at` is set; `complete` on `done` returns 200 with the task.
**Retention widening is not part of F5**: extending retention to failed/capped/review would remove worktrees of unmerged work, runner cleanup autosaves with `git commit --no-verify` (`runner.py:3975-3977`), which the Lombard repo rules reserve for the owner, and reviews with `review_of` run inside the source task's `cwd` (`task_run.py:71-75`). If wanted, it is a separate owner-approved spec limited to tasks with a merged or absent branch.
Acceptance: complete twice → 200 both; cleanup then retention emits one `cleaned_up` event; `cleaned_at` set after manual cleanup.

**F6. Server-side counts, not client slices.** Files: `ui_api.py` (new `GET /api/needs-you` and `/api/counts`), `ui/src/lib/data.ts`, `insights.ts`. Acceptance: the Briefing count equals the number of tasks the API says need the owner with 763 tasks loaded; `useTasks` stops depending on `limit=300`.

**F7. Notifications that match the work.** Files: notify-rule defaults (`master/plugins`, `controller.py` rules seed), `events.py`. Change: stop notifying on `task.blocked` when the controller auto-approves it; add rules for `task.failed` (start refusals), `task.auto_close_failed`, `task.stall_alert`, `leader.escalated`, `node.disk_low`, `service.restart_failed`, enrollment requests. Acceptance: a blocked task that is auto-approved sends nothing; a start refusal sends one notice.

**F8. Activity page labels.** Files: `ui/src/pages/Misc.tsx` / event formatter in `ui/src/lib/`, a test. Change: describe `service.alert`, `budget.rules_invalid`, `node.disk_low`, `budget.*`; collapse repeats. Acceptance: no row shows only a raw type.

**F9. Merged outcome on auto-close.** Files: `merge_close.py`, `tasks.py` (`set_outcome`), `lineage.py:21` (`OUTCOME_KINDS`). `outcome` is root-only (`tasks.py:591-592`) while auto-closed tasks can be children; `_branch_merged` returns no sha (`task_git.py:81-86`) and a fast-forward merge has no merge commit. Change: record `outcome=merged` on the root with the merged tip sha (resolve it with `git rev-parse` in `merge_close`). Acceptance: auto-closed root task shows "Merged · sha"; a child task closes without error and updates its root.

**F10. Node housekeeping.** Files: `controller.py` node routes, `ui/src/pages/Nodes.tsx`, test. Change: "Forget node" for an offline node; dedupe by hostname+identity; exclude long-offline nodes from the Briefing line. Acceptance: forgetting a node removes the row and its Briefing mention.

Out of scope, noted: Roles page "Not routed: sync failed" (local-llm gateway down), Plan staleness, Evals "incomplete" rows in the ranking.

---

## 7. Limits of this investigation

- Counts are from one pull (2026-12-04 ~00:20) of a live system; the map task `t-bcfae6a7` changed state while I walked the pages.
- I did not change any state; I could not test F-fixes. Claims about when stall detection shipped and the `disk I/O error` link are **unverified**.
- `t-85d05045`/`t-b3c36666` merge state is unverified: their branch is absent and no matching commit was found in ai-fleet.

## Fable final review

**Verdict: APPROVE WITH CHANGES** (Fable, fleet task `t-2f930b72`, kind final_review, read-only). All 16 findings were checked against code and `fleet.db`; each held and is handled as follows.

| Finding | Handling |
|---|---|
| H1 F4(a) removes own-commits guard; bucket lists overlap | Held. F4a now keeps the guard and closes only on a `Merge fleet/<id>` first-parent commit. Buckets recomputed by script (3.4): 81 read-only / 24 no branch / 11 no repo / 4 merged-no-own-commits / 17 unmerged = 137, disjoint. `t-9fb17eaa` has a branch; `t-013adef0` is unmerged work. |
| H2 F5 retention widening unsafe | Held. Removed from F5; noted as separate owner-approved spec (autosave `--no-verify`, `review_of` cwd). |
| H3 F4(c) fixes a non-problem | Held. `_failed_seen` only suppresses the event, `sweep` retries each pass. Claim reworded in 3.4; cause of the six stuck tasks marked unproven; (c) dropped. |
| M1 "Complete not offered for capped" is false | Held. Corrected in sections 0 and 2: Complete is enabled for every non-live state (`Actions.tsx:97`), Send is disabled for capped; `Actions.tsx` added to F2. |
| M2 capped missing server-side | Held. `RESOLVABLE` (`tasks.py:531`) and `set_outcome` (`:603`) added to F2. |
| M3 missing cause for no-branch bucket | Held and verified: 4 review tasks have a `cleaned_up` event (`t-9e1c6264`, `t-66b8e177`, `t-00bc3559`, `t-53d53e99`). Added to 3.4; fix is F4b. The other 20 no-branch tasks are unverified. |
| M4 failed+merged outside F4 | Held. `t-0e45267e` explained in 3.4; acceptance case in F4c. |
| M5 F3 is three tasks | Held. Split F3a-d; 429 goes `starting` → `queued` (502 path not copied); preflight best-effort and skips `review_of`; supersede needs explicit `supersedes` field. The 25-15=10 arithmetic is noted (only 3 successor-less tasks named). |
| M6 F1 incomplete | Held. `not_run` and planned-gate cases added. |
| M7 F9/F4(b) underspecified | Held. F9 now says root-only outcome, sha via `rev-parse`, `OUTCOME_KINDS`; auto-closing reviews after N days moved out as an owner decision. |
| Wrong line numbers (3.1), "four files" (now five), 762 vs 763, 407 vs 406 | Held; all corrected. |

Not re-verified by me after the edits: F2/F6/F8/F10 were judged bounded and testable by Fable as written, I left them unchanged. No fix was built or tested.
