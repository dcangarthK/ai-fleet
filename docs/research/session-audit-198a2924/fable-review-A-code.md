**Verdict: APPROVE.** No HIGH claim in the audit is wrong about the code. H3 is real code but its trigger is not produced by anything in the repo, and H4 is understated. The audit missed the cause of the dropped brief (G), which I found.

All evidence is from the worktree on `fleet/t-88793384`; nothing was run, edited or committed. claude-mem is not available in this session.

## Claim table

| Id | Audit's claim | Verdict | Evidence | Note on the fix |
|---|---|---|---|---|
| A / M1 | `put_plan` and `update_plan_item` return the whole plan | CONFIRMED | `master/controller/leader.py:196-199`, `:232`, `:248`; `master/mcp/server.py:430-439` | Works. Trim in the MCP tool, not the HTTP route: `tests/test_leader.py:120-121` reads `revision` and `items[0]` from the PUT response, and the console calls the same routes (`ui/src/components/plan/ItemEditor.tsx:46-47`). |
| B / M2 | `task_status(full=True)` returns the whole row, brief twice | CONFIRMED | `server.py:718-729`; `tasks.py:445-450`; `task_state.py:45-50`; `task_view.py:24-45`; `server.py:269`; `tasks.py:433-434` | Additive `view="result"` breaks no caller. |
| C / H2 | No MCP clamp, controller clamps to 1800 s, no progress | CONFIRMED | `server.py:632`, `:638`; `tasks.py:425`; no `report_progress` or `Context` use anywhere in `master/` (grep) | The clamp works alone. After the wait returns, `_full_record` fetches each task with a 30 s timeout (`server.py:249`, `:643`), so the overrun grows with the number of ids. Progress needs an async tool; SDK behaviour unverified. The 1800 s client limit is unverified. |
| D / H1 | `r.json()` unguarded in `wait_tasks` and `_controller` | CONFIRMED | `server.py:641`, `:253`; helpers catch `ValueError` at `:374`, `:673` | Works. Also guard `:254`. No custom exception handler exists in `master/` (grep), so a 500 body is the framework default; its format is unverified. The caller at `:552` was not opened. |
| I / M4 | Continuation reuses the parent's worktree; parent cleanup cannot delete the branch | CONFIRMED | `nodes/runner.py:3649-3652`, `:3701-3702`, `:4127`, `:4138-4140`; `tasks.py:746-765`, `:770`; `task_git.py:48-65` | Works. Find the continuation through `launch_extra.continue_job` (`task_run.py:368`); whether the runner's reply exposes `worktree_moved_to` is unverified. The row takes the runner's branch (`task_state.py:173`), so the continuation probably records the parent's branch. |
| J / L1 | Second `complete_task` is a silent no-op | CONFIRMED | `tasks.py:568-572`, `:594` | Safe: `_trim_row` only copies keys that are present (`server.py:497`). |
| K | New connection per call, WAL, `timeout=10`, no `synchronous`, no checks or backups, one connect site | CONFIRMED, incomplete | `store.py:7`, `:165-177`; only `sqlite3.connect` in `master/` is `store.py:168`; no `quick_check`, `backup`, `VACUUM` or `synchronous` in code (grep); `controller.py:3013-3024`; `events.py:239`, `:270` | See M2, M3 and L2 below. |
| H3 | Four tests use `setdefault("FLEET_DB")` and could hit the live file | PARTLY | `tests/test_console.py:13`, `test_measurement.py:14`, `test_skills_repo.py:12`, `test_intel.py:15` | Lines are real; the trigger is not. See M3. |
| H4 | Autosave uses `--no-verify`, guard uses `hooksPath=/dev/null` | CONFIRMED, understated | `runner.py:4140`, `:4169`, plus `:4214-4216`, `:2793-2803`, `:4225-4234` | See H2 below. |
| L / M3 | `list_tasks` returns up to 200 full rows | CONFIRMED | `server.py:709-715`; `tasks.py:373-394` | Trim in the MCP tool. The route already has `limit` (`tasks.py:375`); the tool does not pass it. `batch_report` returns kind and gate state, not the gate command (`batch_report.py:11-12`, `:54-57`). |
| L2 | Results pretty-printed with `indent=2` | CONFIRMED | `server.py:254`, also `:497`, `:652`, `:726` | Safe for callers that parse JSON. Whether a test compares raw strings is unverified. |

## Findings

**HIGH**

- **H1. The audit missed why cap handoffs drop part of a brief.** It looked for the cause in `handoff.py`. The cap continuation is built in `task_run.py:404-415`.
  - The prompt holds the original task clipped to 1,500 characters and the summary clipped to 1,800, then the whole is clipped to 4,096 bytes (`task_state.py:36`).
  - A second continuation clips the first continuation's prompt, not the original brief, so it is a clip of a clip.
  - The limit handoff does it right: it follows `brief_task` back to the original prompt (`handoff.py:538-567`, `:1060-1063`).
  - Fix: carry a `brief_task` pointer the same way, or have the agent read the original brief from a file. Embedding the brief whole collides with the 4 KB refusal at `task_admission.py:470`.

- **H2. H4 is wider than the audit says, and nothing excludes repos where commits are forbidden.**
  - The checkpoint commit itself uses both `--no-verify` and `core.hooksPath=/dev/null` (`runner.py:4214-4216`).
  - It runs for every capped or limited job (`runner.py:2793-2803`) and at the checkpoint endpoint (`:4225-4234`).
  - No `.py` or `.sh` file in the repo mentions Lombard apart from a comment in `scripts/install-fleet-skills.sh:9` (grep).
  - So in a fleet worktree of a Lombard repo the runner commits as "AI Fleet" and skips the `commit-msg` hook. The user-level CLAUDE.md says that hook is never bypassed and `--no-verify` is the owner's only.
  - The docstring calls this intentional and local-only (`runner.py:2796-2797`), so it is a policy conflict for the owner, not a bug to patch silently.
  - Removing the bypass has a cost: a hook that refuses would stop cleanup (`runner.py:4129`) and lose capped work.
  - Recommendation: a per-repo no-commit policy that keeps the worktree, or saves a patch in the job directory, instead of committing.

**MED**

- **M1. A capped continuation cannot be checkpointed (missed).** The guard requires the branch to be `fleet/<own job id>` (`runner.py:4166`, `:4177`), but a continuation carries the parent's branch (`:3651`, `:3680`). The guard then raises 409 "worktree is not on its own branch". What `_wip_checkpoint` does after that failure is unverified (I read only to `:2805`).

- **M2. K leaves out the documented likely trigger.** `docs/SPEC-tandem-audit-fixes-2026-12-05.md:18` records a 97% full disk and `disk I/O error` in the controller log. `quick_check` at startup detects damage but does not prevent it; a free-space check before writes would.

- **M3. H3 is rated too high.**
  - Nothing in the repo exports `FLEET_DB`: the controller's launchd environment does not set it (`master/setup.sh:180-187`) and `scripts/gate.sh:1-12` does not either.
  - The live controller therefore uses the default path (`store.py:7`), and `setdefault` picks a temp file unless the owner's shell exports the variable.
  - The ten other controller tests I sampled reach the database through `tests/test_controller.py:54`, which overrides (for example `test_spawn_preflight.py:18`, `test_budget.py:14`). The rest are unverified.
  - The remaining risk is a test that imports `store` without that harness, run in the owner checkout with `worktree=false`.
  - The fix is safe. `DB_PATH` is bound at import (`store.py:7`), so in a shared process (`gate.sh:9`) the first importer wins either way.

**LOW**

- **L1. `cleanup_task` docstring is wrong.** It says the branch "is kept for merging" (`server.py:769`); the route deletes a merged branch (`tasks.py:733`).
- **L2. A second process writes to the database.** `controller.py runner-token` runs `init_db()` and an UPDATE (`controller.py:2992-3009`) while the controller may be up. Same host and WAL, so it is supported, but the audit's "one process" is not exact.
- **L3. Nothing in the repo copies, moves or deletes `fleet.db` or its `-wal`/`-shm` files.** A grep over scripts, setup, tests and docs runbooks (excluding `docs/research`) found none, and no `fork` or `multiprocessing`. Hand-made copies in the owner checkout are unverified: `*.db` is ignored (`.gitignore:3`) and none exist in this worktree.

## Web-research check

- **W1.** Valid for the plan tools, `task_status` and `list_tasks`. Already there for kind and link refusals (`task_admission.py:159`, `:510`, `:556`) and for kinds in the tool description (`server.py:517`). Links in the description and a gate list are unverified.
- **W2.** Valid and new: no "compact instructions" text exists in the repo (grep). Per-item contracts already exist (`leader.py:168-175`).
- **W3.** Partly. `state.json` exists per job on the node (`runner.py:1798`) and `wait_tasks` already returns the verdict (`server.py:650-651`). Review tasks have only Read, Grep and Glob (`budget.py:91`), so the runner would have to write the report file.
- **W4.** Valid, but aimed at the wrong file: the limit handoff already carries the brief verbatim (`handoff.py:538-567`); the cap continuation does not (`task_run.py:404-415`).
- **W5.** Already there in this tree: the `audit` kind (`budget.py:19-22`) has a 150,000 cap and 45 minutes (`tokens.py:30`, `budget.py:91`); `review` is 100,000 (`tokens.py:23`). Whether the stored Budget rules admit it is unverified. Splitting by input size is not present.
- **W6.** Valid; neither the clamp nor progress exists (`server.py:632`).
- **W7.** Mostly valid.
  - SQLite version: unverified, no file states it.
  - `cp` of `fleet.db`: nothing in the repo does it.
  - `quick_check` and backups: absent, so valid.
  - `busy_timeout`: effectively there through `timeout=10` (`store.py:168`), by Python's documented behaviour, not stated in the repo.
- **W8.** Partly there: `tests/test_scenarios_controller.py:3` is a deterministic scenario suite and `evals/` holds model evals. A two-handoff brief scenario is the specific gap; whether one exists is unverified.

**Works:** every confirmed row above, each checked at the cited lines.
**Failed:** nothing refused.
**Next:** owner decision on H2; fix H1 and M1 together, since both sit in the continuation path.