# Spec: fixes from the audit of orchestrator session 198a2924

Date: 2026-12-06. Status: approved. The owner wrote "All the recommended fixes. Apply them" on 2026-12-06.
Source: `docs/research/session-audit-198a2924/AUDIT.md` (afc4842), section 5, recommendations 1-12.

## 1. What is already being built elsewhere

`docs/SPEC-tandem-audit-fixes-2026-12-05.md` (T1-T6, work item `tandem-audit-fixes`) is in build in another
session and is not merged yet. It already covers part of this audit. This spec builds only the rest, and each part
that touches a file T1-T6 also touches starts after that T task is on main, so two sessions never write one file.

| Rec | Covered by T1-T6 | Left for this spec |
|---|---|---|
| 1 leader and open items | nothing | S1 (code), S6 (rule) |
| 2 one chat per item | T1.4, T6.1, T6.2 | S6: "Compact instructions" section |
| 3 cap continuation | T2.1 (whole prompt, messages) | S3: root-task source, `work_item`, two-continuation test, if T2 lacks them |
| 4 plan-write result size | nothing | S2 |
| 5 `wait_tasks` clamp, `r.json()` guard | T5.5 (stuck queue only) | S2 |
| 6 `audit` kind for non-diff work | T1.5 | S6: remove "until then use review" once the owner has added the rule |
| 7 gate and link refusals | T1.6, T5.2, T5.3, T5.4 | S2: `link` values in the tool description |
| 8 merges and installs by the orchestrator | nothing | owner ruling (section 3) |
| 9 runner hook bypass | nothing | owner ruling (section 3) |
| 10 database safety | T3 (lock, disk guard, daily backup) | S5: integrity check, SQLite version |
| 11 small results, cleanup | T5.6 (cap in trimmed view) | S2, S4 |
| 12 owner checks never block a tool call | nothing | S6 |

## 2. Build tasks

### S1. Leader leaves held items alone (starts now)
Files: `master/controller/leader.py`, `tests/test_leader.py`. No T task touches them.

1. **A recent plan write makes the item busy.** `_next_item` also skips an item whose `updated_at` is inside
   `LEAD_QUIET_SECONDS`, unless a `kind="lead"` task for that item was active at that time (a lead's own write must
   not pause the leader). Tests: an `open` item written 5 minutes ago with no tasks gets no lead; the same item 31
   minutes later gets one; an item last written while its lead ran is still eligible.
2. **Warning on an owner-waiting item stored `open`.** `PUT /api/plan` and `PUT /api/plan/{work_item}` add
   `"warnings": [...]` to their reply for each written item with status `open` whose next steps match, case
   ignored, `\bowner\b`, `waiting on`, `awaiting` or `needs you`. Text: `<item> is open but a next step names the
   owner; store it blocked or the leader may start a paid lead`. The write still succeeds. Tests: one warning for
   such an item, none for a `blocked` item with the same text, none for an `open` item without it.

Acceptance: the new tests fail before the change and pass after; `tests/test_leader.py` passes whole.

### S2. MCP result size and waits (after T5 is on main)
Files: `master/mcp/server.py`, `tests/test_mcp_live.py` or a new `tests/test_mcp_trim.py`.

1. `put_plan` and `update_plan_item` return only the written items (work item, status, revision), the plan
   revision and any `warnings`; `full=True` returns the whole reply. The HTTP routes do not change.
2. `wait_tasks` clamps `timeout` to 1,500 s and says so in its description.
3. Every tool checks the HTTP status before `r.json()`; a non-JSON body becomes
   `controller error <status>: <first 300 characters>`.
4. `task_status(id, view="result")` returns id, state, verdict, cap and `result` only. `list_tasks` returns trimmed
   rows (id, state, kind, agent, model, work_item, branch, created_at) unless `full=True`. Tool results are compact
   JSON (no indent).
5. The `spawn_task` description lists the allowed `link` values.

Tests use stubbed controller replies, one per numbered point.

### S3. Continuation source (after T2 is on main)
Files: `master/controller/task_run.py`, `task_admission.py`, tests. First read what T2 merged; build only what is
missing of: the continuation takes its brief from the root task of the chain, not the capped task; `work_item` is
passed on; a scenario test runs two continuations in a row and finds the whole 5,000-byte root brief in the second.

### S4. Cleanup follows the continuation (after T2 is on main)
Files: the cleanup route (`master/controller/tasks.py` or its `task_*` module), tests. `cleanup_task` on a task
whose worktree was taken over by a continuation acts on the newest task of the chain and reports both ids. The
checkpoint guard at `nodes/runner.py:4166` is read first and reported, not changed, in this task.

### S5. Database integrity (after T3 is on main)
Files: `master/controller/store.py` or `disk_guard.py`, tests. `PRAGMA quick_check` at startup and every 6 hours;
a result other than `ok` emits `fleet.db_integrity` and a Live alert, and the daily backup is skipped so a good
backup is not rotated out. The SQLite library version is logged at startup.

### S6. Rule text (after T1 is on main)
Files: `CLAUDE.md`, `.claude/skills/fleet-batch/SKILL.md`, `tests/test_orchestrator_rules.py`. Do not touch
`docs/MASTER-INSTRUCTIONS.md` (owner edits not committed).

1. A finished item is set `done` in the same turn as its merge.
2. A "Compact instructions" section: what a compaction summary must keep (work item, task ids, revisions, device
   recipes by file reference, open owner questions).
3. A check that needs the owner (screen control, a device, a dashboard approval) goes in the closing question. It is
   never a tool call that waits on the owner.
4. Web research is done by the orchestrator or an `audit` task, never a `review` task (no web tools, 30 turns).

## 3. Owner rulings needed (nothing is built for these)

1. **Rec 8.** CLAUDE.md line 8 says the orchestrator merges; "all work through the fleet" lists merges, and rule 0
   says Fable never builds or tests. Choose: (a) the orchestrator may merge and install by hand, tests stay fleet
   tasks; or (b) merges and device installs are always fleet tasks.
2. **Rec 9.** The runner's cap checkpoint and cleanup autosave commit with `--no-verify`
   (`nodes/runner.py:2793-2803`, `:4140`, `:4169`, `:4214-4216`). Choose: (a) keep; or (b) a per-repo no-commit
   policy that saves a patch in the job directory instead.

## 4. Pipeline

S1 now; S2-S6 as their T tasks reach main, each one fleet build task (`work_item="session-audit-fixes"`, gate
`fleet-gate`, S6 without a gate and with `no_gate_reason`). One Claude reviewer per part, different from the
builder. Orchestrator merges `--no-ff`; the Codex final review of `tandem-audit-fixes` covers these merges if they
land in the same batch, otherwise one Codex final review of their own.
