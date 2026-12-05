**Verdict:** causes found in code for A, B, C, D, I, J, K and L. E and G are partly traced. F and H are NOT REVIEWED. No files were edited or committed. The report is this answer; it is not saved to a separate file.

## Findings by severity

**HIGH**
- **H1 (D).** `wait_tasks` calls `r.json()` without checking for an error status or a non-JSON body (`master/mcp/server.py:641`). `_controller` does the same on its error branch (`server.py:253`). A plain-text 5xx from the controller therefore raises "Expecting value: line 1 column 1" instead of returning a readable error.
- **H2 (C).** `wait_tasks` does not clamp the timeout on the MCP side (`server.py:632`), and the controller clamps to exactly 1800 s (`master/controller/tasks.py:425`). No progress is sent while waiting (`server.py:632-652`), so a 1800 s wait meets a 1800 s client idle limit with no margin.
- **H3 (K).** Four test files set the database path with `os.environ.setdefault("FLEET_DB", ...)`: `tests/test_console.py:13`, `tests/test_measurement.py:14`, `tests/test_skills_repo.py:12` and `tests/test_intel.py:15`. If `FLEET_DB` is already exported pointing at the live file, those tests write to it. Whether it is exported on the master is UNVERIFIED.
- **H4 (outside the items).** The runner's cleanup autosave commits with `--no-verify` (`nodes/runner.py:4140`), and the checkpoint guard runs git with `core.hooksPath=/dev/null` (`runner.py:4169`). Both bypass commit hooks, including in fleet worktrees of Lombard repos. CLAUDE.md says `--no-verify` is the owner's only, and the Lombard `commit-msg` hook must not be bypassed. I did not check whether Lombard repos are excluded elsewhere: UNVERIFIED.

**MEDIUM**
- **M1 (A).** `put_plan` and `update_plan_item` return the whole plan, not the item that changed.
- **M2 (B).** `task_status` has only two modes: trimmed, or the full row (`SELECT *`), which includes the prompt.
- **M3 (L).** `list_tasks` returns up to 200 full rows with no trimming.
- **M4 (I).** After a cap handoff the continuation reuses the parent's worktree and branch, so cleaning up the parent cannot delete its branch.
- **M5 (E).** Where the custom gate refusal happens, and how the build then ran with no gate, is UNVERIFIED. No gate allow-list was found.

**LOW**
- **L1 (J).** A second `complete_task` is a silent no-op. It is correct, but the response does not say "already done".
- **L2.** Every MCP result is pretty-printed with `indent=2` (`server.py:254`), which inflates all results.

## A. Plan tool result size
**Finding.** Both write endpoints end with `return plan_view()`, and `plan_view()` returns every item. The MCP tools pass that through unchanged, re-serialised with `indent=2`. `get_plan(work_item)` does trim: it calls `/api/plan/{work_item}`, which returns one item, its contract and the decisions in force.

**Evidence.**
- `master/controller/leader.py:196-199` (`plan_view` returns all items), `:232` (`put_plan`), `:248` (`update_plan_item`).
- `master/mcp/server.py:430-439` (tools pass through), `:254` (`indent=2`).
- `leader.py:168-175` and `:251-256` (single-item view); `server.py:410-415`.

**Fix.** Return `{revision, items: [changed items only]}` from both writes, with a `full` flag for the old behaviour. Size: small code.

## B. `task_status(full=True)` size
**Finding.** `full=True` returns `GET /api/tasks/{id}` untouched. That is `read_task` → `get_task` → `task_view`, built on `SELECT * FROM tasks`. The record therefore includes:
- the stored `prompt`;
- `result`;
- `denials`;
- `gate_result` with `output_tail`;
- `policy`, `skills`, `usage` and `launch_extra`;
- `placement`, plus `brief` copied out of `placement.brief`, so the brief appears twice;
- `chain`, `stall` and `planned`.

There is no middle option. The trimmed view keeps only the last 1500 characters of the result as a fallback, and `wait_tasks(full=True)` gives the first 2000 characters of the result and no gate. Whether the stored prompt includes injected instructions and skills is UNVERIFIED.

**Evidence.**
- `server.py:718-729` (`task_status`); `tasks.py:445-450` (`read_task`); `master/controller/task_state.py:45-50` (`get_task`).
- `master/controller/task_view.py:24-45` (the record's fields); `server.py:269` (`RESULT_TAIL = 1500`); `tasks.py:433-434` (wait returns 2000 chars).

**Fix.** Add `task_status(view="result")`, returning state, verdict, the full `result` and a gate summary, with no prompt, brief, policy or gate tail. Size: small code.

## C. `wait_tasks` 1800 s abort
**Finding.** The docstring says "Max timeout 1800s", but the MCP side sets `deadline = now + timeout_seconds` with no clamp. The controller clamps to `min(max(timeout,1),1800)`, so a 1800 s request returns at about 1800 s, plus the cursor read and full-record fetches. The tool sends no MCP progress notifications: it is a plain synchronous function that blocks on HTTP and on the SSE stream. SSE keepalives are read internally (`EVENT_READ_SECONDS=25`) but never forwarded to the client. The margin against an 1800 s client idle limit is zero or negative. Where that client limit is configured is UNVERIFIED; the figure comes from the error text.

**Evidence.** `server.py:625-652`, `:655`, `:680-699`; `tasks.py:424-435`.

**Fix.** Clamp the MCP timeout to about 1500 s and document that as the maximum. Better, report progress every 60 s or so while waiting. Size: rule change plus small code. Progress reporting needs a check of the MCP SDK's progress API: UNVERIFIED.

## D. "Expecting value" while fleet.db was malformed
**Finding.** In `wait_tasks`, `data = r.json()` runs with no `is_error` check and no `try`. A controller 500 with a plain-text body raises `JSONDecodeError`, which surfaces as the error seen. `_controller`'s error branch also calls `r.json()` on any error with content, so every tool has the same fault on a non-JSON error. The helpers `_event_cursor` and `_full_record` do catch `ValueError`. That an unhandled `sqlite3.DatabaseError` gives a plain-text 500 is UNVERIFIED; it is the FastAPI/Starlette default and I did not read the handlers.

**Evidence.** `server.py:641`, `:253`, `:369-375`, `:669-674`.

**Fix.** In `_controller` and `wait_tasks`, check `r.is_error` first and parse JSON inside `try/except ValueError`. Return `error <status>: <first 300 chars of text>`. Add a test with a plain-text 500. Size: small code.

## E. Spawn refusals
**Finding.** All of these are in `master/controller/task_admission.py`.

| Refusal | Code | Status | Lists the allowed values? |
|---|---|---|---|
| Duplicate | `:341` | 409 "duplicate of {id} ({state}): wait for it or message it; …" | The rest of the message was not read |
| `allow_duplicate` without a reason | `:383` | 400 | — |
| Unknown link | `:510` | "link must be one of {list(LINKS)}" | Yes |
| Link without a parent | `:512` | "a link needs a parent_id (only 'check' may stand alone)" | — |
| Unknown kind | `:159`, `:556` | "kind must be one of {list(budget.KINDS)}" | Yes |
| Gate with the wrong mode | `:465` | "a gate runs shell commands, so it needs auto-edit or full mode" | — |
| Gate set twice | `:430` | "brief.gate conflicts with gate" | — |

- **Kind and link refusals** already list the allowed values in the message.
- **`kind="check"` refused:** I did not read `budget.KINDS` or the per-model kind rules. Whether "check" is missing from `KINDS` or refused by a budget rule is cause unverified.
- **Custom gate refused, build ran with no gate:** I found no gate allow-list. Cause unverified (searched admission for `HTTPException`).
- **Tool description:** I read only the `spawn_task` signature (`server.py:504-511`), not its docstring. Whether `KINDS` and `LINKS` are listed there is NOT REVIEWED.

**Fix.** Generate the lists of allowed kinds and links in the `spawn_task` docstring from `budget.KINDS` and `LINKS`. Make a refused gate refuse the spawn rather than drop the gate, once the cause is found. Size: small code.

## F. Review cap and tool list
NOT REVIEWED. Two related facts:
- An `audit` kind exists in admission: "audit is read-only: use mode=read-only" (`task_admission.py:285`).
- The runner applies audit-specific caps instead of build caps, since an old runner is refused because "it would apply the build caps" (`task_admission.py:673`).

Where the per-kind context cap and tool list are set, and whether WebSearch/WebFetch can be allowed for any kind, is cause unverified.

## G. Cap handoffs dropping scope
**Finding.** Partial. A continuation reuses the same worktree and branch with a fresh session ("Part H 3.3"). Its prompt gets the branch's `git log --oneline -n 20`, trimmed to the last 8000 characters. The controller caps the size of a continuation prompt at `task_state.CONTINUATION_PROMPT_MAX`. I did not read how `handoff.py` builds the prompt, so whether the original brief is carried whole is cause unverified. The size cap is a plausible place where "part 2" is lost: UNVERIFIED.

**Evidence.** `nodes/runner.py:3649-3652`, `:3484-3495`; `task_admission.py:469-471`.

**Fix.** Make the continuation prompt embed the original brief verbatim, or a pointer to it the agent must read, and add a test that a two-part brief survives two handoffs. Size: small code once `handoff.py` is read.

## H. Leader choosing an `open` item
NOT REVIEWED. The leader table has `lead_item`, `lead_item_revision`, `lead_log` and `cap_item` (`master/controller/store.py:158-161`). `presence.wait_started` records an operate session's open waits (`tasks.py:415-417`). Whether the leader treats an orchestrator chat with no active task as "working" is cause unverified.

## I. `cleanup_task` leaving a worktree, branch not deleted
**Finding.** The controller asks the runner to clean up first, then deletes the branch only if it is merged into main. A failed delete is returned as `branch_kept: true` with `reason: "delete failed: <stderr>"`, and the cleanup still succeeds.

The runner skips removing the worktree when `job.worktree_moved_to` is set. A cap handoff sets exactly that on the capped parent and reuses the parent's `cwd` and branch for the continuation. Cleaning up the parent therefore leaves the worktree in place, and its branch stays checked out there, so `git branch -d` refuses. The runner's autosave commit during cleanup can also move the branch tip off main, so the branch is kept as unmerged.

That this was the session's actual case is UNVERIFIED. So is whether the continuation's task row records the parent's branch name.

**Evidence.** `tasks.py:731-765`, `:770`; `runner.py:4122-4149`, `:4127`, `:3701-3702`, `:3649-3652`, `:4138-4140`; `master/controller/task_git.py:48-65`.

**Fix.** Make cleanup chain-aware. When the worktree has moved, return "branch in use by <continuation>; clean that task up" instead of git's stderr. Size: small code.

## J. `complete_task` twice
**Finding.** A second call on a task already `done` returns the task with 200 and writes nothing: no transition, no resolution, no event. The side effects (the partial resolution and the `task.accepted_partial` event) only run inside a successful transition. The second call is harmless, but the caller cannot tell it apart from a first completion.

**Evidence.** `tasks.py:564-594`; the early return is at `:571-572`.

**Fix.** Add `already_done: true` to the response and to `ROW_KEYS` in `server.py:484`. Size: small code.

## K. SQLite safety
**Finding.**
- **Connections.** Every `db()` call opens a new connection with `timeout=10`, the Python driver's busy wait, and runs `PRAGMA journal_mode=WAL`.
- **Pragmas.** No explicit `busy_timeout` or `synchronous` pragma is set. Without one, `synchronous` stays at the default FULL: inferred, not checked live.
- **Checks and backups.** No `integrity_check`, `quick_check` or backup routine exists in `master/`.
- **Who writes.** The controller is one uvicorn process. It writes from the event loop, from `asyncio.to_thread` workers and from plugin threads. The MCP server only talks HTTP; the only `sqlite3` use is under `master/controller`. No `shutil.copy` or `cp *.db` was found in `scripts/`, `master/` or `nodes/` (Python and shell files).
- **Where the file lives.** `DB_PATH` defaults to `fleet.db` next to `store.py`, the live file inside the source tree. Any test that imports the controller without setting `FLEET_DB` hits it, and so do the `setdefault` tests when `FLEET_DB` is exported (H3).

The orchestrator or the owner opening `fleet.db` directly with the sqlite3 CLI was not checked. That copying a WAL database without its `-wal` file is a common corruption path is general SQLite guidance, UNVERIFIED in this run.

**Evidence.**
- `store.py:7`, `:165-177`; `master/controller/controller.py:3017-3024`; `tasks.py:743-757`; `master/controller/events.py:239`, `:270`.
- Tests: `tests/test_console.py:13`, `tests/test_measurement.py:14`, `tests/test_skills_repo.py:12`, `tests/test_intel.py:15`; contrast `tests/test_controller.py:54`, which overrides rather than defaults.

**Fix.**
- **Tests (small code).** Assign `FLEET_DB` in the tests instead of `setdefault`, and make `store.py` refuse its default path when it detects a test run.
- **Startup and backups (spec needed).** Run `PRAGMA quick_check` at startup and take a periodic `Connection.backup()` snapshot.

## L. Querying past tasks without fleet.db
**Finding.**
- **`list_tasks`.** It answers the question: filters by state, parent and work item, and each row has `kind`, `gate`, `state` and `gate_result`. But it returns up to 200 full rows, prompts and results included, untrimmed by the MCP server, so it is very large.
- **`batch_report`.** It takes up to 100 ids and, per its docstring, returns model, account, commit, gate state, verdict, tokens, spend and limit hits. It needs ids up front. Whether it includes the gate command and the kind is UNVERIFIED (`batch_report.py` not read).

**Evidence.** `server.py:702-715`; `tasks.py:373-394`, `:438-442`.

**Fix.** Trim `list_tasks` rows by default to `ROW_KEYS` plus `gate`, gate state, `created_at` and `work_item`, with `full=True` for the raw rows, and add a `limit` parameter. Size: small code.

## Not checked
- F: the per-kind caps, the tool lists, WebSearch/WebFetch, and the review-caps spec.
- G: `handoff.py`, which builds the continuation prompt.
- H: the leader's item-choice code.
- E: the `spawn_task` docstring, `budget.KINDS`, and the cause of the gate refusal.
- `batch_report.py`, the `presence` module, and FastAPI exception handlers for `sqlite3.DatabaseError`.
- The remaining test files' `FLEET_DB` handling, and whether `FLEET_DB` is exported on the master.
- No outside research was done.

**Works:** read-only tracing with `file:line` evidence for A, B, C, D, I, J, K and L.
**Failed:** F and H not reached; E and G only partly.
**Next:** read `handoff.py`, the leader's item choice, `budget.KINDS` with the spawn docstring, and confirm whether `FLEET_DB` is exported on the master.