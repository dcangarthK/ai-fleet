# Spec: fleet fixes from the 2026-12-05 Tandem day audit

Date: 2026-12-05. Status: approved. The owner wrote "Spec and fix everything you identified" on 2026-12-05.
Source: `docs/research/tandem-day-audit-2026-12-05/AUDIT.md` (section 4, items 1-13).

Item 9 (the audit kind, and how a review behaves at its cap) is already on main as `cb4b0ab`
(`docs/SPEC-review-caps-2026-12-05.md`). It needs only the owner action in section 3 below and the skill note in T1.

## 1. Facts checked for this spec

| Fact | Evidence |
|---|---|
| A capped build's continuation clips the original prompt to 1,500 bytes and the handoff to 1,800 bytes. Text the orchestrator sent with `message_task` is not carried at all. | `master/controller/task_run.py:404-408` |
| Builder denials on 2026-12-05 were mostly reads and edits that the scoped rules do not match. | `~/.ai-fleet/jobs/*/events.jsonl` `permission_denials` |
| Examples of those denials: compound `cd X; cat ...; sed -n ...; grep ...`, `git -C <own worktree> status`, `sed -n`, `sed -i`, `python3 - <<EOF` edit scripts, `cat > file <<EOF`, and `npm ci` without `--ignore-scripts`. | Same job events |
| Lead tasks were also denied `curl` to the controller API and reads under `~/.ai-fleet/jobs`. Those denials are correct and stay. | Same job events |
| `BASH_RULES` has no `sed`, `find`, `rg`, `mkdir` or `git -C`. | `nodes/worker/profile.py:27-49` |
| The disk is 97% full (12 GiB free). The controller log shows `disk I/O error` from 16:1x. The cause of the fleet.db malformation is UNVERIFIED; a full disk is the likely trigger. | `df -h`; `~/Library/Logs/ai-fleet-controller.log` |
| The controller has no single-instance lock. Normal running state is two `controller.py` processes, the `uv run` wrapper and its python child. So the "three processes" seen at timeline:789 means one extra. | `ps`; `grep flock` finds nothing |
| A DeepSeek task with no opencode node is queued on any approved node instead of being refused. | `task_admission.py:658-665` |
| A spawn with an unknown gate gets `gate profile X not on this node` with no list of valid profiles. | `task_nodes.py:302-304` |
| `wait_tasks` waits for settled states only. A task queued on a node that cannot run it holds the wait until the timeout. | `master/mcp/server.py:625-655` |
| `task.unreachable` fires once per stored error. It fires again after the error is cleared, which gave about 56 events for one task. | `task_run.py:323-332` |
| ai-fleet has no project `.claude/settings.json`, so it has no project hooks. | `ls .claude` |

## 2. Build tasks

The six tasks touch separate files, so they run in parallel. Each ends with its own targeted tests passing and a commit on its task branch.

### T1. Rules and skill text (docs only)
Files: `CLAUDE.md`, `.claude/skills/fleet-batch/SKILL.md`. Do not touch `docs/MASTER-INSTRUCTIONS.md`: it has owner edits that are not committed.

1. **Batched owner asks (audit item 1).**
   - One owner question covers spec approval, build, merge and install of one change.
   - "Approve, build" means build, merge on a green gate, and install. Never ask again for each step.
   - The orchestrator records the approval with `record_decision`.
   - A standing envelope: "small fixes found by a device test (one defect, under about 200 changed lines, no new permissions or wire changes) go spec → build → install without asking; the owner sees them in the next report".
   - While waiting on the owner, the orchestrator queues every step that does not depend on the answer.
2. **Device-check protocol (audit item 2).**
   - Before asking for a device test, confirm the new build is the one running. Check the agent audit log for a live session from the new build id.
   - Ask with one numbered checklist of every owed check and its expected result. The owner replies once.
   - A device defect with no log evidence ships its logging in the same build as the fix.
   - An owed check is never silently dropped: it stays on the plan item until it is done or the owner waives it.
3. **Build sizing (audit item 3, rule half).**
   - One build task per spec part.
   - A brief that names more than about 8 files to change, or more than one part, is split.
   - When a task caps, read its `cap` field (T2 adds it to the task row and the MCP view) and report the real cap ("context 150k"). Never guess "turn cap" or "timed out".
4. **One work item per orchestrator chat (audit item 6, rule half).**
   - After `put_plan`, start a fresh session for the next work item.
   - Two chats never write to the same repo at once. T6 enforces both.
5. **Audit packs (audit item 9).**
   - In the Audit template: an input pack over 60 KB is split by area or condensed first, never sent whole.
   - Use `kind="audit"` once the owner has added it to Fable's kinds; until then use `kind="review"` with a condensed pack.
6. **Gate parameter doc fix (audit item 10).**
   - The CLAUDE.md line ``spawn_task(... gate="<test cmd>" ...)`` becomes ``gate="<gate profile name, e.g. fleet-gate>"``.
   - Also add how to list profiles: `fleet_status` → each runner's `gate_profiles`.
7. **A budget refusal is final (audit item 11).**
   - Never relabel a task's kind to get past a budget refusal (for example a re-review sent as `security_review`).
   - Use the routed alternative, or ask the owner.
8. **Builder checklist (audit item 12).**
   - Never run install, packaging or login-item scripts against the owner's real machine or real `~/Applications`.
   - Use a temporary prefix or a fake. A review brief checks this.
9. **Builder edits.** In the checklist:
   - Edit files with the Edit/Write tools, not `sed -i`, heredocs or `python3 -` scripts. Those are denied and cost a stop/resume round.
   - Use one command per Bash call, not `cd x; a; b` chains.

Done when the text is in both files and `tests/test_orchestrator_rules.py` passes (update it if it pins a changed line).

### T2. Lossless continuations, cap reason, quiet unreachable, Codex cost (audit items 3, 13)
Files: `master/controller/task_run.py`, `task_state.py`, `task_view.py` and their tests.

1. **Continuation prompt.**
   - `auto_continue` builds the prompt from:
     - the whole original prompt;
     - every message the orchestrator sent with `message_task` (stored per task; add storage if missing);
     - the handoff summary (whole).
   - It clips only at `task_state.CONTINUATION_PROMPT_MAX`.
   - If the total is over that limit, it keeps the original prompt and the messages whole, cuts the handoff first, and says in the prompt that it was cut.
   - Test: a 5,000-byte prompt plus one `message_task` text both appear whole in the continuation prompt.
2. **Cap reason on the task row.**
   - When a task settles `capped`, copy the runner job's `cap` (`reason`, `context`, `turns`, limit values) into a task field `cap`.
   - Show the field in `GET /api/tasks/<id>` and in the task display label, for example "Capped: context 155k / 150k".
   - Test with a stub job whose `cap.reason="context"`.
3. **`task.unreachable` once per outage.**
   - Emit at most one `task.unreachable` per task until the runner answers that task again.
   - Track this in memory beside `UNREACHABLE_SINCE`. Clearing the stored error must not re-arm it.
   - Test: 10 failed polls in a row emit one event, a good poll re-arms, and the next failure emits one more.
4. **Codex cost.**
   - When a Codex run reports tokens but no `cost_usd`, `record_usage` stores an estimate from a price table in `budget.py` (input, cached input, output per million tokens for `gpt-5.6-terra` and `gpt-5.6-sol`), with `cost_source="estimate"`.
   - Put the prices in one dict with a comment that names where they came from. Mark them UNVERIFIED if the builder cannot cite a source in the repo.
   - Test: Codex usage with no cost gets an estimate and `cost_source="estimate"`.

### T3. Controller single instance, disk guard, DB backup (audit item 4)
Files: `master/controller/controller.py`, `store.py`, new `master/controller/disk_guard.py`, tests.

1. **Single instance.**
   - At startup the controller takes an exclusive `fcntl.flock` on `<DB_PATH>.lock` (non-blocking).
   - If the lock is held, it logs `another controller holds <path>; exiting` and exits with code 3 before it opens the DB.
   - launchd `KeepAlive` will retry; that is fine.
   - Test: a second process started on the same DB path exits 3, and one on a different path starts.
2. **Disk guard.**
   - Every 60 s, check free space on the DB's filesystem.
   - Below `FLEET_MIN_FREE_GB` (default 5): emit `fleet.disk_low` (once per crossing) and raise an alert on Live.
   - Below `FLEET_STOP_FREE_GB` (default 2): admission refuses new tasks with `disk nearly full (<n> GB free); free space first`. Running tasks continue.
   - The refusal applies only to disk-growing kinds (`build`, `fix`, `test`, `benchmark`). Reviews, checks and other read-only kinds write almost nothing and stay admitted so recovery work can still run (final review t-87c38491, 2026-12-06).
   - Tests with a stubbed `shutil.disk_usage`.
3. **Daily DB backup.**
   - Once a day and at startup, if more than 20 h have passed, write `sqlite3.Connection.backup()` to `<DB_PATH>.backup-<YYYY-MM-DD>`.
   - Keep the last 3 and delete older ones.
   - Skip, with an event, when the disk guard is below `FLEET_MIN_FREE_GB`.
   - Test: a backup is written, then rotation keeps 3.

### T4. Worker Bash rules (audit item 5)
Files: `nodes/worker/profile.py`, `nodes/worker/quiet_bash.py`, and `nodes/runner.py` only if needed. Then run `python3 nodes/build.py` to re-embed onboard, and run the tests.

1. **Add read-only rules to `BASH_RULES`:**
   - `Bash(sed -n:*)`
   - `Bash(find:*)`, which `quiet_bash` must refuse when the command has `-exec`, `-execdir`, `-delete` or `-ok`
   - `Bash(rg:*)`
   - `Bash(mkdir -p:*)`
   - `Bash(git rev-parse:*)`
   - `Bash(git ls-files:*)`
   - `Bash(git worktree list:*)`
   - `Bash(npm ci:*)` is NOT added: keep `--ignore-scripts`.
   Add a comment citing this spec and the 2026-12-05 denials.
2. **`git -C <path>`.** In `quiet_bash`, when `<path>` resolves to the job's own worktree (or a subfolder of it), rewrite `git -C <path> <rest>` to `git <rest>`. The scoped rules, including the push/remote/config deny, then apply as usual. Leave any other path unchanged, so it is still asked or denied.
3. **Compound commands.** In `quiet_bash`, a command chain (`;`, `&&`) whose every part matches an allowed rule after the existing leading-`cd` strip is allowed. Any part that does not match leaves the whole chain asked, as now. If Claude Code's own permission check already splits chains, the builder proves it with a test and only documents it.
4. **Tests.**
   - `cd Apps/X; cat a; sed -n 1,5p b; grep -n y c` is allowed in a worktree.
   - `git -C <own worktree> status` is allowed.
   - `git -C <own worktree> push` is denied.
   - `git -C /elsewhere status` is not allowed.
   - `find . -name x` is allowed.
   - `find . -delete` is not allowed.

Security-sensitive: this task's review goes to Codex.

### T5. Admission and MCP ergonomics (audit items 7-part, 8, 10)
Files: `master/controller/task_admission.py`, `task_nodes.py`, `master/mcp/server.py`, tests.

1. **opencode with no node.** When no node has opencode, refuse with 409 `no node has opencode (nodes: ...)` instead of queueing. Update the A10 test and comment, and cite this spec.
2. **No gate on a build or fix.**
   - `kind` in `build`/`fix` with no `gate` is refused with 400 `a build needs a gate profile, or no_gate_reason`.
   - Add a `no_gate_reason` field (string, at most 200 characters) to `TaskIn` and to `spawn_task`. It is stored on the task and shown in the merge summary data.
   - Existing internal callers that create build/fix without a gate (auto_continue copies the source's gate) must still pass. List them in the commit message.
3. **Gate error lists valid profiles.** `gate profile X not on this node` becomes `gate profile X not on node N; valid: a, b, c`.
4. **`spawn_task` and `put_plan` validation errors return the expected shape.**
   - When the controller answers 400 or 422, the MCP tool appends a one-line schema hint for the field named in the error. Cover at least: `gate`, `context_refs` (`path:line`), `link` (allowed values), `contract.repos` (`[{"repo": "<abs path>"}]`) and `kind`.
   - Test with stubbed controller replies.
5. **`wait_tasks` returns early on a stuck queue.**
   - A task that is `queued` with a `queued_reason`, or on a node that is offline or not approved, for more than 5 minutes is returned as settled with `"stuck": "<reason>"`.
   - A task whose `replaced_by` (or a continuation) is set is followed to the newest id. The result shows both ids.
   - Tests with stubbed controller data.
6. **Cap in the trimmed view.** `trim_task` keeps the `cap` field from T2, for example "cap: context 155k/150k". If the field is absent, nothing changes. T2 adds the field.

### T6. Orchestrator session hooks (audit items 6, 7)
Files: new `.claude/settings.json` (project hooks only), new `.claude/hooks/orchestrator_guard.py`, `tests/test_orchestrator_guard.py`.
State lives in `~/.ai-fleet/orchestrator-sessions.json`, written atomically.

1. **One work item per session.**
   - A PreToolUse hook on `mcp__local-llm__spawn_task` records the `work_item` per `session_id`.
   - A spawn naming a second, different work item is refused: exit 2 with the message `this session already drives <item>; put_plan, then start a fresh session for <new item>`.
   - A spawn with no `work_item` is refused with `name work_item`.
2. **Compaction limit.**
   - A SessionStart hook with source `compact` counts compactions per session.
   - After the second one, `additionalContext` tells the model to `put_plan` and hand off to a fresh session. The spawn hook then refuses new spawns from that session (message as above).
3. **Repo claim.**
   - The session's spawn records the repo. Each hook call refreshes the claim, and a claim expires after 30 min idle.
   - A spawn or `git merge` into a repo claimed by another live session is refused, naming the other session id.
4. **Merge guard.** A PreToolUse hook on Bash commands that contain `git merge` and `fleet/t-<id>`:
   - It reads `GET http://127.0.0.1:8700/api/tasks/t-<id>`.
   - It refuses when the task's gate did not pass, or its gate ran on a commit other than the branch head.
   - It allows the merge when the command carries `FLEET_GATE_WAIVER="<reason>"`. It logs the waiver to `~/.ai-fleet/merge-waivers.log`.
   - When the branch does not contain the target's HEAD (`git merge-base --is-ancestor`), it allows the merge but adds context: `branch is behind main: run the gate on the merged tree before the next merge`.
   - If the controller is unreachable, it allows the merge with a warning. It never blocks on its own failure.
5. **Exit-code rules.** Every hook exits 0 within 2 s on any internal error (fail open) and logs to `~/.ai-fleet/orchestrator-guard.log`.
6. **Tests.** Feed JSON on stdin as Claude Code does. Cover:
   - a second work item refused;
   - the third compaction refused;
   - another session's repo claim refused, and an expired claim allowed;
   - a merge with a failed gate refused;
   - a merge with a waiver allowed and logged;
   - a merge of a branch behind main allowed with the warning;
   - the controller down: allowed.

Security-sensitive (it gates merges): review goes to Codex.

## 3. Owner-only actions (not built here)

1. **Budget page:** add `audit` to Fable's `kinds` (and Sonnet's, if wanted) in the stored rules. The builder does not edit fleet.db.
2. **Free disk space:** about 12 GiB is free on a 460 GiB disk. T3 adds the guard, but space is the owner's to free.
3. **claude-mem notice repeated after every compaction:** that is the claude-mem plugin, outside ai-fleet. Report it upstream or change its setting.
4. **Owner audit questions 2-5** are answered by this spec's defaults:
   - two chats may not write one repo (T6.3);
   - a red branch gate needs an explicit waiver (T6.4);
   - audits use `kind=audit` once the rule is added;
   - the device-fix envelope is in T1.1.
   Say if any default is wrong.

## 4. Pipeline

- **Builds:** T1-T6 run in parallel as fleet tasks (`work_item="tandem-audit-fixes"`, `kind=build`, gate `fleet-gate` except T1), with the model routed by the controller.
- **Reviews:** T4 and T6 go to Codex (terra, medium, security-sensitive). The rest go to one Claude reviewer different from the builder.
- **Merge:** the orchestrator merges `--no-ff` after the gate and the review. It runs the full gate once on main after all merges, then restarts the controller, runner and MCP.
- **Final:** one Codex final review of the whole batch.
