# SPEC: controller intelligence, first build (work-item contract, spawn preflight, completion rules)

Status: reviewed (2026-12-04). Owner pre-approved the build on 2026-12-04 ("No input required from me"). Codex spec
review t-0a1d3e74 returned CHANGES (3 HIGH, 4 MED, 2 LOW); all nine findings are folded in below.
Source: `docs/research/CONTROLLER-INTELLIGENCE-2026-12-04.md` (proposals P2 to P7, after the Codex design review).
Sister spec: `docs/SPEC-dashboard-fixes.md`. The two are built together; the task split for both is in "Build plan".

## Why

The MDM review-loop session showed the controller admits whatever the orchestrator asks: duplicate spawns, tasks
against the wrong repo, "done" on a capped task with no verdict, and owner decisions that lived only in chat and were
lost at each compaction. This build gives the controller the facts it needs to refuse those at the door: a durable
work-item contract, a spawn preflight, and honest completion rules.

## Not in this build (deferred, with the reason)

| Item | Reason |
|---|---|
| P1 `verify` and provenance attestations | Needs the attestation design first (research doc, rollout step D). |
| P5a shared rule helpers, P5b transactional lifecycle ops | Touches `budget.py`, which has the owner's uncommitted edits; Codex found it is not a pure move. |
| Message queue for working tasks | Codex review: a blind queue can deliver stale instructions. Only the 409 text changes here. |
| Investigation budget per open question | Depends on the contract being in use first. Open questions are stored, not enforced. |
| Target-branch enforcement | A task has no base-branch field today, so the branch can only be stated in the brief, not checked. |
| P2 as a blocking check | The research doc asks for a non-blocking pilot first. This build ships the warning only. |
| Heartbeat (`last_output_at`) | Unverified whether the runner exposes log mtime; needs a runner read first. |
| `dry_run` preview of model, account, budget and placement | Auto-selection writes `intel_decisions`, a budget refusal logs an event, and placement comes from `pick_node`; a side-effect-free preview needs changes in `budget.py`, which this build may not edit (Codex spec review, HIGH 2). `dry_run` covers the preflight checks only (C6.3). |

No file in this build may edit `master/controller/budget.py`, `master/controller/handoff.py` or `nodes/runner.py`.

## Design

### C1. Completion rules (P6)

`POST /api/tasks/{id}/complete` takes an optional body `{"accept_partial": bool, "reason": str}`.

| Task state | Result |
|---|---|
| `review` | → `done` (as today). |
| `done` | 200 with the task, nothing written, no event (idempotent; dashboard spec D5). |
| `capped`, `failed`, `blocked`, `interrupted` | 409 `"<id> is <state>: it has no accepted result. Pass accept_partial=true with a reason to close it anyway, or message it to continue"`, unless `accept_partial` is true and `reason` is 1 to 300 characters after trimming. Then → `done`, and the acceptance is recorded (below). |
| any other state | 409 as today. |

Recording an accepted partial: one event `task.accepted_partial` with `{from_state, reason, actor}`. If the task has
no `resolution`, also write `resolution = {"kind": "accepted_partial", "from_state", "reason", "at"}`; a resolution
owned by a limit handoff (`HANDOFF_KINDS`) is never overwritten. No new column.

MCP: `complete_task(task_id, accept_partial=False, reason="", full=False)` sends the body. The trimmed task view
(`trim_task`) shows `verdict: "capped: no verdict"` for a `capped` task whose result has no verdict line, so a capped
task never reads as an approval.

### C2. Messaging a working task (P6)

`POST /api/tasks/{id}/message` on a task in an ACTIVE state answers 409
`"<id> is <state>: wait_tasks until it settles, then message it, or cancel_task"`. Other non-resumable states keep
today's text. No queue.

### C3. Work-item linkage (P3 prerequisite)

- `TaskIn.work_item: str | None` (1 to 128 characters). It must name an existing plan item, else 400
  `"unknown work item <x>: put_plan it first"`.
- Stored in a new nullable column `tasks.work_item` (task K adds the column; task A writes it). A task spawned with
  `parent_id` and no `work_item` inherits its parent's. Tasks made in-process (pipeline, leader, handoff, stall
  reroute, batch) are otherwise unchanged; nothing in this build touches `handoff.py`.
- MCP `spawn_task(..., work_item="")` (task A). `list_tasks(work_item="")` (task K) sends
  `GET /api/tasks?work_item=`; the route's filter is task W (wave 2, `tasks.py`), because the column must exist
  first.

### C4. Work-item contract (P3)

`plan_items` gets one nullable JSON column, `contract`:

```json
{"goal": "one sentence", "repos": [{"repo": "/abs/path", "target_branch": "main"}],
 "sources_of_truth": ["docs/SPEC-x.md"], "excluded": ["master/controller/budget.py"],
 "open_questions": ["..."]}
```

- Every key is optional. Limits: `goal` at most 300 characters; at most 10 repos, 20 sources, 20 exclusions,
  20 questions; each string at most 300 characters. Unknown keys are a 400.
- A repo entry is an object with exactly `repo` (required, an absolute path, stored without a trailing slash) and
  `target_branch` (optional, 1 to 200 characters). Any other key, a relative path, or the same repo twice is a 400.
- `PlanItemIn.contract` is optional. A `put_plan` or `update_plan_item` that omits it keeps the stored contract;
  passing it replaces the contract as a whole. Revisions and the 409 on a stale revision work as today.
- **Decisions** live in a new table. History must be immutable, and the existing `decisions` table is generic
  decision evidence written by other code (`store.py:91-94`) with no work-item key and no supersede link:
  `plan_decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, work_item TEXT, at REAL, by TEXT, text TEXT, supersedes INTEGER)`.
  - `POST /api/plan/{work_item}/decisions` with `{"text": str (1 to 500), "supersedes": int | null, "by": str | null}`
    appends a row and bumps the plan revision. `supersedes` is null or the id of a decision of the same work item
    that is not already superseded, else 400 (ids start at 1; 0 is not "none"). Rows are never updated or deleted;
    there is no delete route.
  - A decision is **in force** when no other decision supersedes it.
- `GET /api/plan/{work_item}` returns the item, its contract, the decisions in force (oldest first) and
  `decisions_total`. Unknown work item: 404.
- **Scope.** Every `/api/plan` path needs the `operate` scope, the single-item `GET` included.
  `auth.required_scope` matches the exact path `/api/plan` today (`auth.py:88`), so a new
  `GET /api/plan/{work_item}` would fall through to `view`; task K changes the match to `/api/plan` and
  `/api/plan/…`.
- `leader.contract_view(work_item) -> dict | None` is the one read path the admission code uses (C5, C6): the
  contract keys plus `decisions` (in force, oldest first, each `{"id", "text"}`) and `decisions_total`; `None` for an
  unknown work item.
- MCP: `record_decision(work_item, text, supersedes: int | None = None)` (sends `supersedes` only when set);
  `get_plan(work_item="")` (empty: the whole plan as today, with each item's contract; named: the single-item view).

### C5. Contract in the brief (P3, "use at spawn time")

When a spawn names a `work_item` whose contract or decisions are non-empty, the controller prepends this block to the
task's prompt (after a typed brief is rendered, before the budget prompt checks):

```
Work item: <work_item>
Goal: <goal>
Target branch: <target_branch for this repo, when set>
Decisions in force:
- <text> (d<id>)
Read first: <sources_of_truth, comma separated>
Do not touch: <excluded, comma separated>
```

Empty parts are left out. The block is at most 1,024 bytes: when over, the oldest decisions are dropped first and a
last line says `(+N older decisions: get_plan("<work_item>"))`. `briefs.py` owns the rendering
(`briefs.contract_block(view) -> str`, pure, no database access). A task without `work_item` is unchanged, byte for
byte.

### C6. Spawn preflight (P4)

All inside `create_task`, after request and brief validation and **before** model auto-selection (`auto_pick`,
`task_admission.py:323`) and budget admission, so a refusal here writes nothing and logs nothing.

The preflight keys on the `work_item` **the request itself names**. An inherited work item (C3) never triggers it.
In-process callers (pipeline, leader, limit handoff, stall reroute, batch) never name one, so they are exempt by
how they call, not by a flag someone can forget; a spawn without `work_item` behaves as today.

1. **Repo matches the work item.** If the contract lists repos and the spawn's `repo` (normalised, no trailing slash)
   is not one of them: 400 `"<repo> is not a repo of work item <x> (<listed repos>)"`.
2. **Duplicate refusal by intent key.** The key is `(work_item, repo, kind, role or "")`; for the review kinds
   (`review`, `re_review`, `final_review`, `security_review`) it also includes `parent_id` and `review_of`, so
   separate review rounds of separate tasks never collide. If a task with the same key is in an ACTIVE state:
   409 `"duplicate of <id> (<state>): wait for it or message it; allow_duplicate=true with a reason runs both"`.
   - Exempt: a spawn with `replaces` or `continue_job`.
   - Override: `allow_duplicate: true` with `duplicate_reason` (1 to 300 characters; missing reason is a 400). The
     task is created and one event `task.duplicate_allowed` records `{of: <id>, reason}`.
   - The check reads the database again immediately before the task row is inserted, with no `await` between that
     read and the insert, so two concurrent spawns in the one controller process cannot both pass.
3. **`dry_run: true`.** Runs request and brief validation, the C3 work-item check, checks 1 and 2 above and the
   dashboard spec's D3c (allowed roots) and D3d (`supersedes`) validation, then returns without going further:
   `{"dry_run": true, "ok": true, "checked": ["work_item", "repo", "duplicate", "allowed_roots", "supersedes"],
   "not_checked": ["budget", "placement"], "contract_block": bool, "prompt_bytes": n}`,
   or the same HTTP error the real spawn would raise for one of those checks. It returns before `auto_pick`, budget
   admission and node placement, so it writes nothing: no row in `tasks`, `events`, `decisions`, `intel_decisions`,
   `agent_usage` or `plan_decisions`, no budget log line, no slot held. A budget refusal is not previewed (see "Not
   in this build"): a real spawn the budget refuses creates no task either. The answer can be stale a second later.
4. MCP `spawn_task(..., work_item="", allow_duplicate=False, duplicate_reason="", dry_run=False, supersedes="")`
   (`supersedes` is dashboard spec D3d).

### C7. Activity labels (P6)

`POST /api/activity` accepts `account_label` as either a known label or a known account key
(`claude@master/fleet`); a key is stored as given. Unknown values keep the 400.

### C8. IaC change warning (P2, non-blocking pilot)

A pure text classifier, `master/controller/iac_guard.py`, with no model call and no imports from the task layer:

`classify(diff: str) -> list[dict]`. For a unified diff touching `.tf` files it returns one warning per suspicious
change, each `{"file", "kind", "detail"}`:

- `type_swap`: a `resource "<type>" "<name>"` line removed and a `resource "<other type>" "<name>"` line added.
- `address_move`: a resource or module block removed and one with a different name but the same type added, with no
  `moved {` block added anywhere in the diff.
- `resource_removed`: a resource block removed with no `removed {` or `moved {` block added.

One warning per removed block: the first rule that matches wins, in the order above. Warnings are de-duplicated on
`(file, kind, detail)` and returned in diff order. An empty list for a diff with no `.tf` changes.

`GET /api/tasks/{id}/diff` adds `iac_warnings` (the list) and, when it is non-empty, `iac_review_template`
(wired in by task W, wave 2):
`"Possible state-migrating change. Prove the migration path from provider docs or source: is moved / import / removed
supported for this type? Any destroy-then-create gap? A review that does not answer this is CHANGES."`
It is a warning and a review template, never proof, and it blocks nothing.

### C9. Orchestrator rules (P7, docs only, written by the orchestrator)

`CLAUDE.md` gains a section "Work items and completion" (written and committed by the orchestrator right after the
wave 1 merge, so the wave 2 hygiene test can read it): name `work_item` on every spawn; `record_decision` in the
same turn as an owner decision; `get_plan(work_item)` after a compaction instead of re-deriving; `dry_run` before a
paid spawn you are unsure of; never `complete_task` a capped, failed, blocked or interrupted task without
`accept_partial` and a reason; present options with cost and reversibility when a fix has alternatives; never
hand-copy fleet output into an owner checkout. The same rules go into the fleet-batch skill
(`.claude/skills/fleet-batch/SKILL.md`), which is not tracked by git (`.gitignore:5`), so it is edited on disk and
is outside the test.

### C10. Carry a batch through limits and stuck gates (owner, 2026-12-04)

Added during the build, from the build's own night. The owner's rule: the controller and the orchestrator see a
batch through to the end (timers, slots, limit resets, tests, reviews) without being reminded. Three things stopped
that on 2026-12-04, each checked against the source or the logs:

- **The scheduled resume refused itself.** Two Fable reviews (t-6eb74aa8, t-fa231639) failed on the fleet account's
  5-hour limit at about 01:50. `handoff.schedule_wait` scheduled a resume for 04:52 and the task showed "resume
  scheduled". At 04:52 `handoff._run_one` asked `tasks.continuation` for admission, got "fable is paid: refused
  (owner override only)" and marked the schedule `left` (`resume_schedule.reason`). Nothing told the orchestrator.
- **A gate that times out never ends.** `nodes/runner.py` `_gate_worker` runs the gate with `timeout=900`. Under load
  the gate took longer; the `TimeoutExpired` handler then raised `TypeError: can't concat str to bytes`
  (`runner.py:3255`), the thread died, and `gate.state` stayed `running` for ever. Three builds sat in `working`
  with no process, could not be messaged (409) and could not be completed. Two more gates stayed `pending`.
- **The orchestrator stopped at the limit** and wrote a status report instead of waiting for the reset.

**C10a. A scheduled resume is not a new admission.** `tasks.continuation(task, now, resume=True)` skips the rule
that refuses an automatic continuation on a paid model when all of these hold: the same task, the same account and
model it was first admitted on, a stored `session_id`, and the kind is still allowed for that model. Limits,
concurrency slots, the node's policy and the daily hard budget still apply. `handoff._run_one` passes `resume=True`
(the one permitted edit to `handoff.py` in this build). A first-turn limit with no session is unchanged.

**C10b. A resume that is left says so where the orchestrator looks.** When a schedule goes to `left`, the trimmed
view from `wait_tasks` and `task_status` carries `planned: {action: "left", label, reason}` (today only the task
detail page shows it), and a `wait_tasks` call that lists the task wakes on the `handoff.left` event.

**C10c. A gate always ends.** In `nodes/runner.py` (then `python3 nodes/build.py`, and commit `onboard.sh` and
`onboard.ps1`):
- The timeout handler decodes bytes output before building the tail, so it cannot raise.
- The whole `_gate_worker` body sits in a `try` whose `except Exception` records `gate.state = "error"` with the
  exception text; `finally` always saves the job state. No path leaves `running`.
- On timeout the gate's whole process group is killed (start the gate in its own session), and the state is
  `timed_out` with `exit_code` 124.
- The timeout comes from `FLEET_GATE_TIMEOUT` (seconds, default 1800, clamped to 300..7200).
- At start-up and every 60 s, a job whose gate is `running` or `pending` with no live gate thread is started again
  once; a second loss records `error`.

**C10d. The controller settles a task whose gate ended badly.** A gate state of `timed_out` or `error` settles the
task to `review` (work is on the branch) with `gate_result` set to that state, the same way a failed gate does, so
it can be messaged, reviewed and completed. The trimmed view shows `gate.state` as given; the console's gate text
(D7) says "Gate timed out" or "Gate could not run".

**C10e. Orchestrator rules** (added to C9's list; written by the orchestrator into `CLAUDE.md` and the `fleet-batch`
skill):
- Before each wave, read `fleet_status`: for each paid account note `used_percent` and `resets_at`. Do not start a
  wave that cannot finish inside the window when another model the rules allow is free.
- When a task fails on a limit, read `planned`. `wait`: set your own wake-up for `planned.at` plus two minutes and
  carry on with work that does not need that account. `left`: re-send it with `message_task` as soon as the
  account is free.
- After a reset, check every task that was waiting; "resume scheduled" is a plan, not a result.
- Never end a turn with work owed and a known reset time: schedule the wake-up and say when you will be back.
- A task in `working` whose agent has exited and whose gate has shown no result for longer than the gate timeout is
  stuck: report it, and verify the branch another way (one gate run on an integration branch).

**Acceptance (C10):**
- AC 25. A Fable review that failed on a limit with a `session_id` and a due schedule is resumed in the same
  session by `run_due`; the schedule ends `done`, not `left`. The same task with a different account, or a kind
  the model's rule no longer allows, is still left with the reason.
- AC 26. With a schedule in `left`, `task_status` and `wait_tasks` (trimmed) return `planned.action == "left"` and
  the reason; a blocked `wait_tasks(any_of=True)` returns when the schedule goes to `left`.
- AC 27. A gate that exceeds the timeout with bytes output ends `timed_out`, exit code 124, with a decoded tail;
  no child of the gate is alive afterwards; the gate thread set is empty.
- AC 28. A gate whose worker raises ends `error` with the exception text. A job found with gate `running` and no
  thread is started again once.
- AC 29. A task whose runner job reports gate `timed_out` settles to `review` with `gate_result` `timed_out`, and
  `message_task` on it is accepted.
- AC 30. `CLAUDE.md` and the `fleet-batch` skill contain the five C10e rules.

**Tests (first, failing):** `tests/test_resume_admission.py` (AC 25, 26), `tests/test_runner_gate_end.py` (AC 27,
28), `tests/test_gate_settle.py` (AC 29), `tests/test_orchestrator_rules.py` (AC 30, with AC 24).

**Build:** wave 2, two more tasks. R (runner gate; `nodes/runner.py`, `nodes/onboard.sh`, `nodes/onboard.ps1`;
Sonnet; Codex review) and H (resume admission and settle; `task_admission.py`, `task_state.py`, `task_view.py`,
one line in `handoff.py`, `master/mcp/server.py` trimmed view; Sonnet; Codex review). This lifts the earlier bar on
`nodes/runner.py` and `handoff.py` for exactly these edits; `budget.py` stays untouched.

**Not decided here (owner):** a finished task with one refused tool call is set to `blocked` ("denied"), which
only the owner can clear. Tonight that parked three finished builds. Whether a denial alone should block a task
that committed its work is the owner's call.

## Where

| File | Change | Task |
|---|---|---|
| `master/controller/tasks.py` | C1 `complete`; C2 `message` text (L). `GET /api/tasks?work_item=` filter; C8 `diff` adds `iac_warnings` (W) | L then W |
| `master/controller/lineage.py` | Label for resolution `accepted_partial` ("Accepted as partial") | L |
| `master/controller/store.py` | Columns `tasks.work_item`, `plan_items.contract`; table `plan_decisions` | K (linkage) |
| `master/controller/leader.py` | C4 contract, decisions routes, single-item view, `contract_view` | K |
| `master/controller/briefs.py` | C5 `contract_block` | K |
| `master/controller/live.py` | C7 | K |
| `master/controller/auth.py` | C4 scope: `operate` for `/api/plan/…` | K |
| `master/mcp/server.py` | `complete_task` params, capped verdict, `record_decision`, `get_plan(work_item)`, `list_tasks(work_item)` (K); `spawn_task` params (A) | K then A |
| `master/controller/task_admission.py` | C3 field and inheritance, C5 injection, C6 | A (admission) |
| `master/controller/iac_guard.py` (new) | C8 classifier | G (guard) |
| `CLAUDE.md`, `.claude/skills/fleet-batch/SKILL.md` | C9 | orchestrator |

## Acceptance criteria

1. Complete from `review` → `done`. Complete from `done` → 200, no new event, row unchanged.
2. Complete from `capped`, `failed`, `blocked`, `interrupted` with no body → 409 with the text above; state unchanged.
3. Same with `accept_partial=true` and a reason → `done`, one `task.accepted_partial` event, resolution
   `accepted_partial`; with a handoff-owned resolution the resolution is unchanged and the event is still written.
4. `accept_partial=true` with an empty or over-long reason → 400.
5. Message to a `working` task → 409 naming `wait_tasks` and `cancel_task`.
6. Spawn with an unknown `work_item` → 400. Spawn with a known one stores it; a child spawned with `parent_id` and no
   `work_item` inherits it. `GET /api/tasks?work_item=x` returns only those tasks.
7. `put_plan` with a contract stores it; a later `put_plan` without `contract` keeps it; an over-limit or
   unknown-key contract → 400; a stale revision → 409 as today.
8. Decisions: append returns the item view; `supersedes` of another work item's decision, an unknown id, or an
   already superseded decision → 400; a superseded decision is not "in force" but is still in the table; there is no
   route that deletes or edits a decision.
9. `GET /api/plan/{work_item}` returns contract, in-force decisions and `decisions_total`; unknown → 404.
10. A spawn with a `work_item` that has a goal, two decisions, a source and an exclusion stores a prompt that starts
    with the block in C5; a spawn without `work_item` stores the prompt unchanged.
11. With 40 long decisions the block is at most 1,024 bytes and ends with the `(+N older decisions…)` line.
12. Spawn whose `repo` is not in the contract's repos → 400 naming the listed repos; a contract with no repos
    accepts any repo.
13. A second spawn with the same intent key while the first is ACTIVE → 409 naming the first; after the first
    settles the same spawn is accepted; a different `kind` or `role` is accepted; two reviews with different
    `parent_id` are accepted.
14. `allow_duplicate=true` without a reason → 400; with a reason → created, one `task.duplicate_allowed` event.
15. A spawn with `replaces` is not refused as a duplicate. A spawn with no `work_item` is never refused as a
    duplicate (today's behaviour). Two spawns that name only the `parent_id` of a work-item task (so they inherit
    the work item) with the same repo, kind and role are both accepted, and so is a task created in-process the way
    the pipeline creates its review (a direct `create_task` call with `review_of` and no `work_item`).
16. `dry_run=true` on a valid spawn returns `ok: true` with the `checked` and `not_checked` lists, and the row
    counts of `tasks`, `events`, `decisions`, `intel_decisions`, `agent_usage` and `plan_decisions` are unchanged,
    also with `model="auto"`. `dry_run=true` on a wrong-repo spawn, a duplicate and an unknown work item returns the
    same status and text as the real spawn, with the same counts unchanged.
17. `report_activity` with `account_label="claude@master/fleet"` is accepted when that account exists; an unknown
    key is a 400.
18. `iac_guard.classify`: a `google_bigquery_dataset_iam_member` → `google_bigquery_dataset_access` swap with the
    same name gives one `type_swap`; a rename with a `moved` block gives nothing; a removed resource with no
    `removed`/`moved` gives `resource_removed`; a diff with only `.py` changes gives `[]`; a new resource alone gives
    `[]`.
19. `GET /api/tasks/{id}/diff` for a task whose diff has the type swap carries `iac_warnings` and
    `iac_review_template`; for a plain diff `iac_warnings` is `[]` and there is no template.
20. MCP (task K): `complete_task` sends `accept_partial`/`reason`; `record_decision` (no `supersedes` key unless
    set), `get_plan(work_item)` and `list_tasks(work_item)` call the routes above; a capped task with no verdict
    trims to `verdict: "capped: no verdict"`. MCP (task A): `spawn_task` sends `work_item`, `allow_duplicate`,
    `duplicate_reason`, `dry_run`, `supersedes` only when set.
21. Every existing test passes unchanged except tests that asserted completing a failed/blocked/interrupted/capped
    task with no body succeeds; those are updated to the new rule, and the change is listed in the build report.

22. A `view`-scope token is refused (403) on `GET /api/plan/{work_item}` and on
    `POST /api/plan/{work_item}/decisions`; an `operate` token is accepted on both; `GET /api/plan` is unchanged.
23. A contract repo entry with an unknown key, a relative path or a repeated repo is a 400; `record_decision` with
    `supersedes` 0 is a 400.
24. `CLAUDE.md` names `work_item`, `record_decision`, `get_plan(work_item)`, `dry_run` and `accept_partial`, and its
    completion rule names all four states (`capped`, `failed`, `blocked`, `interrupted`).

## Test cases (write first, failing)

Each build task commits its failing tests first, then the implementation. A new test file gets its own line in
`scripts/gate.sh` (tests run one file per process), inserted directly after the anchor line named for the task in
the build plan, so parallel tasks never edit neighbouring lines.

- `tests/test_completion_rules.py` (new, task L): AC 1 to 5.
- `tests/test_work_item_contract.py` (new, task K): AC 7 to 9, 11 (pure `contract_block`), 17, 22, 23.
- `tests/test_mcp_live.py` (task K, then task A for `spawn_task`): AC 20.
- `tests/test_spawn_preflight.py` (new, task A): AC 6 (field, inheritance), 10, 12 to 16.
- `tests/test_iac_guard.py` (new, task G): AC 18.
- `tests/test_task_wiring.py` (new, task W): AC 6 (`?work_item=` filter), 19.
- `tests/test_orchestrator_rules.py` (new, task W): AC 24.
- **Scenario tests**, `tests/test_scenarios_controller.py` (new, task A, after wave 1 is merged): drive the FastAPI
  app end to end on a temporary database with a stub runner, one test per story:
  1. *Lost decision.* `put_plan` an item with a contract; `record_decision` twice, the second superseding the first;
     spawn a build with the work item; the stored prompt carries the goal and only the second decision.
  2. *Duplicate spawn.* Two identical spawns in a row: the second is a 409 naming the first; after the first reaches
     `review`, a third is accepted.
  3. *Wrong repo.* A spawn against a repo the contract does not list is a 400 and leaves no task row.
  4. *Capped is not done.* A task driven to `capped` cannot be completed with no body; with `accept_partial` and a
     reason it is `done` and labelled "Accepted as partial".
  5. *Dry run.* `dry_run` of the wrong-repo spawn is the same 400 and leaves every table untouched; `dry_run` of a
     valid spawn returns `ok` and leaves every table untouched; the real spawn that follows is accepted.
  6. *Resume after compaction.* `GET /api/plan/{work_item}` alone returns the goal, repos and in-force decisions.

## Build plan (both specs)

One writer per worktree. Files are disjoint inside a wave. Tests first; gate `fleet-gate`. A reviewer is never the
builder's model. Claude reviewers run without a shell (`review_exec`: Read, Grep, Glob), so the orchestrator writes
the branch diff to `REVIEW.diff` in the build's worktree for them (untracked, removed before the merge); Codex
reads the diff itself.

| Wave | Task | Scope | Files (plus its tests) | `gate.sh` anchor | Builder | Reviewer |
|---|---|---|---|---|---|---|
| 1 | L lifecycle | C1, C2, label; dashboard D2 (server), D3b (label), D4c (labels, row), D5 | `tasks.py`, `lineage.py`, `task_view.py` | after `tests/test_batch_mcp.py` | Sonnet | Fable |
| 1 | M start and merge proof | Dashboard D3a, D3b (reason), D4a, D4c (hints), D9 | `task_run.py`, `merge_close.py` | after `nodes/worker/test_quiet_bash_g2.py` | Opus | Codex |
| 1 | U console | Dashboard D1, D2 (UI), D4c (UI), D8 | `ui_api.py`, `ui/src/**`, `ui/dist` (rebuilt last) | after `tests/test_ui_api.py` | Sonnet | Fable |
| 1 | K linkage | C3 column, C4, C5 block, C7, MCP tools except `spawn_task` | `store.py`, `leader.py`, `briefs.py`, `live.py`, `auth.py`, `master/mcp/server.py` | after `tests/test_leader.py …` | Sonnet | Codex (one review with G) |
| 1 | G guard | C8 classifier only | `iac_guard.py` | after `bash -n …` | DeepSeek | Codex |
| 2 | A admission | C3, C5 injection, C6; dashboard D3c, D3d; controller scenario tests | `task_admission.py`, `task_nodes.py`, `task_state.py` (`auto_resolve` area only), `master/mcp/server.py` (`spawn_task`) | after `tests/test_batch.py` | Opus | Codex |
| 2 | W wiring | `tasks.py`: `?work_item=` filter, C8 `iac_warnings`, dashboard D4b (cleanup completes a merged task and records the outcome); AC 24 | `tasks.py` | after `tests/test_pipeline_blocked.py` | Sonnet | Fable |
| 2 | X console counts | Dashboard D6; dashboard scenario tests | `ui_api.py`, `ui/src/lib/data.ts`, `insights.ts` and the components that show the counts, `ui/dist` | after `tests/test_draft_routing.py …` | Sonnet | Fable |
| 3 | Final | Whole-branch review of everything merged tonight | read-only | | — | Codex, high |
| 3 | Simulation | Run the scenario tests and replay the stories against the restarted controller, read-only | — | | Haiku/Sonnet `test` | — |

Opus builds M and A. M changes the start path and what auto-closes a task, where a wrong rule fails or closes real
work; A threads four checks through the longest function in the controller (`create_task`), where a wrong ordering
silently changes budget admission. The owner asked the orchestrator to pick suitable builders.

Interfaces between wave 1 tasks (each side is built and tested alone):
- `lineage.MERGE_HINTS: dict[str, str]` is defined and read by L; M's sweep builds a new dict and assigns it in one
  statement (`lineage.MERGE_HINTS = hints`).
- `failure_reason = "start_refused"` is written by M and labelled by L.
- `merge_close.merged_proof(task)` and `merge_close.record_merged_outcome(task, sha)` are M's; `tasks.cleanup`
  calls them from wave 2 (task W).
- K's MCP `list_tasks(work_item)` only sends the query; the route filter is W's.

## Rollout

1. Merge wave 1, restart the controller and the MCP server. The orchestrator writes C9 into `CLAUDE.md`.
2. Merge wave 2, restart both again.
3. Final Codex review; fix HIGH and MED findings; re-run the gate.
4. Simulation task; then the orchestrator stores the plan.
5. Nothing here changes a budget rule, and nothing is pushed: the owner pushes.
