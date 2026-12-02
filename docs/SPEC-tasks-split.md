# SPEC: split `master/controller/tasks.py` into focused modules

Status: APPROVED 2026-12-02 (owner: flat files, test patch targets updated in the same task). Date: 2026-12-02. Input: DeepSeek map t-04e12ba4
(`~/.ai-fleet/jobs/t-04e12ba4/map.md`, Risks section), checked against `tasks.py` at e15e2a1.

## Goal
`tasks.py` is 2,821 lines and the hub every other controller module imports. Split it into six modules by
responsibility, with **no behaviour change**. `tasks.py` stays as the HTTP router plus a re-export façade, so
`handoff`, `capacity`, `stall`, `merge_close`, `live`, `leader`, `loopheal`, `ui_api`, `evaluations`,
`instructions`, `intel_routes` and `controller` keep working with `tasks.<name>` unchanged.

## Out of scope
- Moving callers off the façade (`handoff -> tasks.*` etc.). Follow-up spec, one caller module per task.
- Breaking the cycle ring (`tasks <-> handoff <-> capacity <-> stall <-> live`). The function-local imports
  stay function-local, in whichever new module their function lands.
- Public names for the private symbols other modules use (`_locks`, `_profile_is_pinned`, `_branch_merged`).
  They are re-exported as they are.
- Splitting `controller.py`, `budget.py`, the events-bus schema, central config, multi-worker support.
- Any route, payload, state-machine or SQL change.

## Target layout (all flat files in `master/controller/`, matching the existing style)
Line ranges are `tasks.py` at e15e2a1. The builder moves whole definitions; a helper goes with its main user.

| New module | Takes | Approx. lines |
|---|---|---|
| `task_state.py` | constants (`MODES`, `AGENTS`, `ACTIVE`, `SETTLED`, `RESUMABLE`, `ROLE_RE`, ...), `_locks`, `get_task`, `update`, `transition`, `lineage_rows`, `auto_resolve`, `close_run`, `with_root`, `iso_epoch`, `job_fields`, `outcome`, `root_in`, `gate_failures` | 44-60, 547-553, 714-850, 992-1016, 1525-1547 |
| `task_nodes.py` | runner transport and node view: `runner_url`, `RunnerError`, `node_runner_token`, `relay_token`, `runner_call`, `runner_health`, health/posture cleaning, `node_rows`, `ceiling`, `eligible`, `in_startup_grace`, `runner_offline`, warm models, `temporary_reason`, escalation policy, `effective_policy`, `profile_support`, `signed_out`, `node_slots`, `usable`, `placement`, `pick_node`, `node_of`, `budget_support`, `node_hold`, `launch_tools`, `local_engine`, `local_minute` | 65-545, 731-737, 850-854, 1470-1504, 1548-1559, 2229-2251 |
| `task_view.py` | display only: `task_view`, `DisplayContext`, `live_display`, `map_reason`, `derive_reason`, `approvable_tools`, `denied_tool_names`, `moved_to`, `outcome_display`, `attempt_entries`, `WORK_COLUMNS` | 555-713, 720-730, 2208-2222, 2490-2546 |
| `task_run.py` | runner lifecycle: `start`, `try_start`, `recover`, `poll_task`/`_poll_task`, limit requeue (`_profile_is_pinned`, `_earliest_limit_reset`, `requeue_limit_wait`, `clear_unreachable`), continuations (`continuation_depth`, `auto_continue`, `continuation_sweep`, `continuation`), usage (`cost_source_of`, `gate_field`, `record_usage`), `redact_secrets`, `auto_approve_denials`, `poll_loop`, `resume`/`_send_resume`, `refuse_if_moved`, `refuse_if_cost_capped`, `NotAdmitted` | 855-1406, 2223-2339 |
| `task_admission.py` | submit path: `TaskIn`, `MessageIn`, `ModeIn`, `REPLACE_REASONS`, `profile_slots`, `check_independence`, `allocate`, `_intel_view`, `auto_pick`, `_refusal_detail`, `MAP_MAX_FILES`, `MAP_PROMPT`, `map_submit_checks`, `create_task` | 1407-1469, 1571-2148 |
| `task_git.py` | branch checks: `AUTOSAVE_SUBJECT`, `CACHE_DIRS`, `_is_noise_path`, `_only_autosave_noise`, `_branch_merged_ex`, `_branch_ref_missing`, `_branch_merged` | 2603-2683 |
| `tasks.py` (kept) | `router` and every `@router` handler (list, create, wait, read, log, diff, message, approve, reject, cancel, complete, resolve, outcome, work, cleanup, inbox, ceiling, posture, usage, events), `_wait`, `ResolveIn`/`OutcomeIn`, plus the façade re-exports | ~700 |

Import direction (no cycles at module level): `task_state` <- `task_nodes` <- `task_view` <- `task_git` <-
`task_run` <- `task_admission` <- `tasks`. The builder may adjust this order if a definition needs it, but
**no `task_*` module imports `tasks`**, and a lower module never imports a higher one at module level.

## Acceptance criteria
- S1 **Pure move.** Each moved definition keeps its body. Allowed edits: import lines, and turning a bare call to
  a definition that now lives in another `task_*` module into a qualified call (`task_nodes.runner_call(...)`).
  No renames, no signature changes, no logic edits, no reformatting.
- S2 **Façade.** `tasks.py` re-exports every name it exposes today (public and the private ones used elsewhere:
  `_locks`, `_profile_is_pinned`, `_branch_merged`, `_branch_merged_ex`). For each re-exported name,
  `tasks.<name> is <definer>.<name>`. `tasks.__all__` lists them.
- S3 **One `_locks`.** There is exactly one lock registry, defined in `task_state`; `tasks._locks`,
  `handoff`, `capacity`, `stall`, `merge_close` and `controller` all see the same object.
- S4 **Patch points.** Patching or rebinding a name on `tasks` no longer reaches code that moved. Therefore:
  (a) moved code calls collaborators in other `task_*` modules by module attribute (`task_nodes.runner_call`),
  never via `from task_nodes import runner_call`, so a test can patch the definer; (b) every test that patches or
  rebinds `tasks.<name>` is updated to patch the module that defines it, when the code under test moved. Known
  rebinds (grep at e15e2a1): `runner_call` x14, `local_minute` x9, `node_of` x5, `get_task` x4, `POLL_SECONDS` x4,
  `node_rows`, `emit`, `cleanup` x3, `pick_node`, `eligible`, `db`, `create_task`, `_branch_merged`,
  `NODE_POLL_SECONDS`, `MAP_MAX_FILES` x2, plus about 25 `mock.patch("tasks.X")` sites across 28 test files.
  Module constants read at call time (`POLL_SECONDS`, `NODE_POLL_SECONDS`, `MAP_MAX_FILES`, `RUNNER_TOKEN`) are
  read from their definer.
- S5 **Env at import.** Each `os.environ` read happens in exactly one module, at import time as today, so tests
  that set env before `import tasks` keep working (`import tasks` imports every `task_*` module).
- S6 **Routes unchanged.** The route table (method, path, handler name, response model) is identical before and
  after; `controller.py` still mounts `tasks.router` once.
- S7 **No new cycles.** `python -c "import task_state"` (and each other `task_*` module alone, from
  `master/controller`) succeeds in a fresh process. Existing function-local imports of `handoff`, `capacity`,
  `live`, `reviewer`, `redaction`, `intel`, `intel_routes`, `briefs`, `batch_report` stay function-local.
- S8 **Size.** No resulting module exceeds 800 lines; `tasks.py` is under 900.
- S9 **Gate.** The full fleet gate passes (`scripts/gate.sh`, one test file per process).
- S10 **Docs.** `docs/SPEC-agent-tasks.md` gets a short "Code layout" paragraph naming the modules.
  The `tasks.py` docstring points at it.

## Test cases
New file `tests/test_tasks_split.py` (one process):
- T1 Every name in `tasks.__all__` is identical (`is`) to the attribute on its defining `task_*` module.
- T2 `tasks._locks is task_state._locks`; `handoff`, `capacity`, `stall` see the same object.
- T3 Each `task_*` module imports alone in a fresh subprocess; none has `tasks` in its module-level imports
  (checked with `ast` on the source).
- T4 Route snapshot: the sorted `(methods, path, endpoint.__name__)` list of `tasks.router.routes` equals a
  fixture captured from e15e2a1 (`tests/fixtures/tasks_routes.json`, written once before the move).
- T5 Patching `task_nodes.runner_call` is seen by `task_run.start` (proves S4a on one real path).
- T6 Line counts per S8.
Existing tests: all must pass with only S4(b) patch-target edits. A test that needs any other edit is a sign the
move changed behaviour: stop and report instead of editing the test.

## Build plan
1. **Map refresh (DeepSeek, $0.05):** optional. The t-04e12ba4 map is current at e15e2a1. Re-run only if
   `tasks.py` changes before the build starts.
2. **Route fixture first:** the builder writes T4's fixture and T1–T6 against the current file (T1–T3, T5, T6
   fail), commits.
3. **Build: one Sonnet task, `kind="build"`, `mode="auto-edit"`, gate `fleet-gate`.** Order inside the task, one
   commit per module, gate-relevant tests green after each: `task_git` -> `task_view` -> `task_state` ->
   `task_nodes` -> `task_run` -> `task_admission`. Smallest and most leaf-like first, so a failure points at one
   move. Sequential, so one task, not six. DeepSeek is not used for the build: it touches the lock registry and
   the admission path, and the patch-point rewrites across 28 test files need judgment (CLAUDE.md: Sonnet when
   it isn't bounded boilerplate).
4. **Review: Codex terra, medium, `kind="review"`** (design change across the hub module). Reviewer gets the
   diff plus this spec, and checks S1 by diffing each moved definition's body.
5. **Final:** goes into the next batch's Codex final review; no separate one.

Spend estimate: one Sonnet build (likely one continuation), one Codex review, one Codex re-review if needed.

## Risks
- R1 Missed patch target: a test still patches `tasks.X` and silently tests the old binding. T5 and S4(b) cover
  the known sites; the reviewer greps for `tasks\.[a-z_]+ *=` and `patch("tasks.` after the build.
- R2 Production code that rebinds `tasks.<name>` at runtime would split the same way. The map found none;
  the reviewer confirms with the same grep over `master/`.
- R3 `from lineage import ...` re-exports at the top of `tasks.py` (marked "part of this module's surface") must
  stay reachable as `tasks.<name>`.
- R4 Merge conflicts: any open branch touching `tasks.py` conflicts with this one. Build when no other
  `tasks.py` work is in flight; check `list_tasks` first.

## Decided (owner 2026-12-02)
- P1 DECIDED: flat files. Flat `task_*.py` files (proposed, matches the rest of the controller) or a `tasks/` package? A package
  changes `tasks.py` to `tasks/__init__.py` and makes `git log --follow` noisier; flat keeps history simple.
- P2 DECIDED: yes. OK to update test patch targets (S4b) as part of the same task? The alternative, making moved code look
  names up through `tasks`, keeps tests untouched but brings back the cycle the split is meant to remove.
