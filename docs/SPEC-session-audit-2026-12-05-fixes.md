# Spec: fixes from the session audit of 2026-12-05 (U1 to U10)

Status: draft, awaiting owner OK. Date: 2026-12-06. Plan item `session-audit-2026-12-05`.
Source: `docs/AUDIT-session-2026-12-05.md` (merge `14f0a56`), section 8, actions 1 to 12. The owner wrote
"Spec all" on 2026-12-06.

## 1. What is already specced elsewhere

Two approved specs from other sessions cover part of the twelve actions. Neither is on main yet:
`docs/SPEC-tandem-audit-fixes-2026-12-05.md` (T1 to T6, work item `tandem-audit-fixes`) and
`docs/SPEC-session-audit-fixes-2026-12-06.md` (S1 to S6, work item `session-audit-fixes`). This spec builds only
what they leave out, and a part that touches a file a T or S task touches starts after that task is on main, so
two sessions never write one file.

| Action | Covered already | Left for this spec |
|---|---|---|
| 1 off-disk backup | T3.3 daily `backup()`, same disk | U4 |
| 2 lead create-rate breaker | nothing | U1 |
| 3 lead opt-in, recent plan write is busy | S1.1 (recent write), S1.2 (warning), M4 rule | U3 (opt-in, owner choice) |
| 4 `work_item` on leads, atomic create | nothing | U2 |
| 5 lock, `quick_check`, backup | T3.1, T3.3, S5 | U5 (the "never swap under a live controller" procedure) |
| 6 stale MCP tools, `accept_partial` | nothing | U6, owner action in section 4 |
| 7 DB runbook, `.gitignore` | nothing | U5 |
| 8 opencode shell refusals | nothing | U7 (investigation only) |
| 9 Sonnet drafts, `audit` for Fable | T-spec section 3.1 names the `audit` rule | owner action in section 4 |
| 10 claims survive owner waits, checked at merge | T6.3 (claim, 30 min idle expiry), T6.4 (merge guard) | U9 |
| 11 observe M1/M2, hold the leader | nothing | U10 |
| 12 reroute keeps review independence | handoff excludes builders (`handoff.py:396-419`) | U8 |

## 2. Facts checked for this spec (main `14f0a56`)

| Fact | Evidence |
|---|---|
| The leader loop always runs; there is no switch to hold it. | `master/controller/controller.py:578`, `leader.py:598-604` |
| The leader only takes an item with status open **and** at least one next step. The stale open items named in the audit (`P0`, `mcp-restart`, `flaky-checknow`, `merge-close-rebase`, `item8-cascade`, `review-caps-spec`) have no next steps, so the leader skips them. The audit's HIGH "leader can start a paid lead on an open item" does not apply to those six. | `leader.py:313`; stored plan revision 106 |
| Open items with next steps today: `tandem-audit-fixes`, `session-audit-fixes`, `tandem-shortcut-stopped`. Each is led once it has had no non-lead task for 30 minutes. | stored plan revision 106; `leader.py:297-309` |
| The leader record waits until 2026-12-07 09:00 SAST (`not_before` 1796626800), the `claude/spare` reset. | `GET /api/leader` at 2026-12-06 |
| The lead task is created first and the leader record written after, in a separate transaction. The task carries no `work_item`. | `leader.py:573-590` |
| M3 caps leads at three per item per hour and does not count leads that ended on a limit. Nothing caps limit replacements or the total rate. | `leader.py:341-352`, `:551-558` |
| A review or test handed off after a limit never moves to a builder's model. "Builder" leaves out every review, test and audit kind, and the work is found through `review_of` or `parent_id` only. | `handoff.py:140-150`, `:355-361`; `task_admission.py:101` |
| The store sets `journal_mode=WAL` only. No `backup`, `flock` or `quick_check` on main. | `master/controller/store.py:173`; grep |
| `.gitignore` has `*.db`, which does not match `fleet.db.<suffix>` copies. The owner has an uncommitted edit in `.gitignore` and in `docs/HANDOVER.md`. | `.gitignore:3`; `git status` |
| `.claude/hooks` and `.claude/settings.json` do not exist on main (T6 not merged). | `ls` |

**Unverified**, to be settled by the builder before changing code:
- Whether Fable review t-0974b050 named `review_of` or `parent_id` for the Opus audit t-be4a3fca (U8).
- Whether `task_admission._check_work_item` or the preflight duplicate check refuses a lead that carries the
  item's `work_item` (U2).
- Why opencode shell calls were refused on 2026-12-05 (U7).

## 3. Build tasks

### U1. Lead create-rate breaker (action 2)
Files: `master/controller/leader.py`, `master/controller/store.py` (leader columns only), `tests/test_leader.py`.
Starts after S1 is on main (same files).

1. Every lead creation is logged with its account and reason, limit replacements included. The existing
   `lead_log` gains `account` and `reason`; old entries read as unknown.
2. **Per account.** Three creations on one account inside 10 minutes open that account's breaker: its slots are
   left out for 15 minutes, doubling on each reopening up to 4 hours, with 10% jitter. After the wait one probe
   lead is allowed; if it ends on a limit the breaker reopens, otherwise it closes and the count resets. A known
   `resets_at` on the refusing task replaces the computed wait.
3. **Whole leader.** Ten creations of any reason inside an hour halt the leader, emit `leader.breaker` with the
   counts per account and raise a Live alert. The halt lifts after an hour or when the owner clears it (U10).
4. State is in the leader row and survives a restart.

Acceptance: with one slot that always refuses on a limit with no readable reset, 500 ticks over 10 minutes create
at most three leads; the fourth comes no earlier than 15 minutes later, the fifth no earlier than 30 minutes after
that. A dated reset two days away gives no creation before it. Eleven creations in an hour are impossible; the
tenth emits one `leader.breaker`. The same holds after the record is re-read with fresh module state. Existing
leader tests pass unchanged.

### U2. Leads carry their work item; create and record cannot diverge (action 4)
Files: as U1. One task with U1.

1. The lead's `TaskIn` names `work_item`. M1 already ignores `kind="lead"`. If admission refuses a lead as a
   duplicate of the orchestrator's task on the same item, the builder exempts `kind="lead"` in that check and
   says so in the commit message.
2. If the leader record write fails after `create_task` succeeded, the new task is cancelled and
   `leader.record_failed` is emitted with the task id. The next tick starts from the old record.

Acceptance: a created lead row has the item's `work_item`; with the record write made to raise, the task ends
cancelled, one event is emitted, and the following tick creates exactly one lead.

### U3. Leading is opt-in per plan item (action 3; owner choice)
Files: `master/controller/leader.py`, `store.py` (plan item column), `master/mcp/server.py` (`put_plan`,
`update_plan_item` argument), `CLAUDE.md`, `.claude/skills/fleet-batch/SKILL.md`, tests. After S1, S2, T1.

| Option | What it does | Cost | Reversible | Weakness |
|---|---|---|---|---|
| **A. Opt-in flag (recommended)** | Plan item field `lead` (default false). The leader takes only open items with `lead: true`. An orchestrator sets it when it hands an item over or stops at a limit. | Column, API and MCP argument, one rule line; about one build task | Yes: default the flag to true | An orchestrator that dies without setting it leaves the item unled |
| B. Keep inference | M1 plus S1.1 (busy while a task ran or the plan row changed in the last 30 minutes) | Nothing beyond S1 | n/a | Still leads items a session merely paused on; 1,665 leads cost $9.06 and moved nothing |
| C. Both | Flag, and items with no flag are led only after 24 hours without a task or plan write | A plus one clause | Yes | Two rules to reason about |

Acceptance for A: an open item with next steps and `lead` unset gets no lead in 20 ticks; with `lead: true` and
nobody working it, the next tick creates one; existing rows read as false.

### U4. Backup off the system disk (action 1)
Files: `master/controller/store.py` or `disk_guard.py` (whichever T3 put the backup in), tests. After T3 and S5.

1. `FLEET_BACKUP_DIR` names a second destination. The daily backup is written there as well, same rotation of
   three.
2. When it is unset, or on the same filesystem as the DB (`st_dev` equal), the controller emits
   `fleet.backup_same_disk` once a day and shows a Live alert. It still writes the local backup.
3. An unreachable destination (volume not mounted) emits `fleet.backup_failed` and never blocks startup.

The destination is the owner's choice (section 4). The DB holds task prompts and results, so no cloud or synced
folder is used unless the owner names one.

Acceptance: with a stubbed second directory on a different `st_dev`, both copies exist and rotate; same `st_dev`
gives one alert per day; a missing directory gives the failure event and a normal start.

### U5. Database runbook (actions 5, 7)
Files: new `docs/RUNBOOK-fleet-db.md` only. `docs/HANDOVER.md` and `.gitignore` have uncommitted owner edits and
are not touched; section 4 lists the two lines the owner adds.

Content: stop the controller with launchd before any file operation and confirm no `controller.py` process
remains; copy `fleet.db`, `-wal` and `-shm` together, or use `sqlite3 .backup`; recover with `.recover` into a
new file; run `integrity_check`; compare row counts of `tasks`, `events` and `plan_items` with the original;
swap files only while the controller is stopped; keep the damaged original until the owner releases it; restart
and check `/api/tasks`. It records what was done on 2026-12-05 and which rows were lost. No gate
(`no_gate_reason`: docs only).

### U6. Stale MCP tools are detected and reported (action 6)
Files: `master/mcp/server.py`, `.claude/skills/fleet-batch/SKILL.md`, `CLAUDE.md`, tests. After T5, S2, T1, S6.

1. `fleet_status` returns `mcp: {started_at, source_changed_at, stale}` where `stale` is true when
   `master/mcp/server.py` on disk is newer than the running process.
2. Rule text: when a tool lacks a parameter the rules name (`accept_partial`, `work_item`), or `stale` is true,
   the orchestrator tells the owner once, lists the task ids it cannot close, and starts the next batch in a
   fresh session. It does not work around the missing parameter.

Acceptance: with the file's mtime stubbed newer than the start time, `stale` is true; the rule line is asserted
in `tests/test_orchestrator_rules.py`.

### U7. Why opencode shell calls were refused (action 8; investigation, no code)
One read-only `check` task (Haiku or Sonnet): read the `permission` events of the two DeepSeek tasks of work item
`flaky-tests-2026-12-05` under `~/.ai-fleet/jobs/<id>/events.jsonl`, and the permission block the runner writes
(`nodes/runner.py` near lines 868 and 3905). Output: the commands refused, the rule that refused each, and one
proposed change with its risk. Nothing is changed until the owner has read it.

### U8. A rerouted review never lands on the model that wrote the work (action 12)
Files: `master/controller/handoff.py`, tests. After T2 if T2 touches `handoff.py`; otherwise now.

1. For a review, re-review or test handoff, the excluded models are the builders (as today) plus the resolved
   model of the task named in `review_of` or `parent_id`, whatever its kind. A review of an audit therefore never
   moves to the audit's model.
2. A handoff of a review that names neither field leaves the task waiting for its own account
   (`reason: "independence: reviewed work unknown"`) instead of moving it.
3. Rule text for the skill (in the U6 task): every review names `review_of`.

The builder first confirms from the rows of t-0974b050 and t-336ff957 which of the two cases happened and states
it in the result.

Acceptance: a Fable review with `review_of` an Opus audit, limited, with an Opus slot and a Sonnet slot ready,
moves to Sonnet; with only Opus ready it waits. A review with no source waits. Existing handoff tests pass.

### U9. Repo claims that survive owner waits and are checked at merge (action 10)
Files: `.claude/hooks/orchestrator_guard.py`, `tests/test_orchestrator_guard.py`. After T6 is on main.

1. Each grant of a repo claim carries a counter that only grows (a fencing token), stored with the claim.
2. A claim does not expire while its session has a task in an active state or its work item is stored `blocked`.
   The 30-minute idle expiry applies only otherwise.
3. The merge guard compares the session's token with the repo's current one. An older token is refused:
   `repo claimed by session <id> since <time>; re-read main and the plan before merging`. `FLEET_GATE_WAIVER`
   does not override this refusal.
4. Fail-open on internal error stays (T6.5).

Security-sensitive (gates merges): review by Codex. Acceptance: session A claims, waits 40 minutes with its item
`blocked`, and B's spawn is refused; A idle with no task and no blocked item, B claims, then A's merge is refused
and B's allowed.

### U10. Hold switch for the leader, and a 24-hour observation (action 11)
Files: `master/controller/leader.py`, `store.py`, the Live page data, tests. One task with U1 and U2.

1. `POST /api/leader/hold` with `{until, reason}` stores a hold; `tick` creates nothing while it stands and
   returns `{"held": ...}`. Setting a hold needs operate scope; lifting one (`until: null`) needs admin scope. Live
   shows the hold and its reason.
2. Observation, after the build is live and the `claude/spare` reset of 2026-12-07 09:00 has passed: one
   read-only `check` task 24 hours later reports leads created, per item and account, their cost, and whether any
   was created on an item with an active task or a plan write inside 30 minutes.

Acceptance: with a hold set, 20 ticks create nothing; an operate-scope lift is refused 403; an expired hold is
ignored.

## 4. Owner actions (nothing is built for these)

1. Push main (286 commits ahead of origin/main, before this spec's commit) and free disk space.
2. Name the backup destination for U4: an external volume, a second internal volume, or a path on another fleet
   node.
3. Choose U3 option A, B or C.
4. Budget page: add `audit` to Fable's kinds; decide whether drafts named for Sonnet are refused or downgraded
   to Haiku. Where the draft default is stored is UNVERIFIED.
5. After the MCP server restarts, close with `accept_partial`: t-be4a3fca (capped, answer complete) and
   t-0974b050 (interrupted), plus the lists stored on plan items `dashboard-fixes-2` and `fleet-skills-lombard`.
6. Add `master/controller/fleet.db.*` to `.gitignore` and a link to `docs/RUNBOOK-fleet-db.md` in
   `docs/HANDOVER.md` when committing the edits already in those two files.
7. Decisions the audit left open (section 9 there): who merges (orchestrator or a fleet task), who does a Codex
   re-review, whether flaky tests may be quarantined, and what happens to the 1,642 limited lead rows.

## 5. Pipeline

| Task | Parts | Waits for | Builder | Review |
|---|---|---|---|---|
| A | U1, U2, U10 (leader) | S1 on main | Sonnet | Codex (decides when paid sessions start) |
| B | U3 | owner choice; S1, S2, T1 on main | Sonnet | Claude, different model |
| C | U4 | T3, S5 on main; owner names destination | Sonnet | Claude, different model |
| D | U5 runbook | nothing | DeepSeek or Sonnet | Codex if DeepSeek built it |
| E | U6 | T5, S2, T1, S6 on main | Sonnet | Claude, different model |
| F | U7 check | nothing | Haiku or Sonnet | none (read-only report) |
| G | U8 | T2 on main if it touches `handoff.py` | Sonnet | Codex (review routing) |
| H | U9 | T6 on main | Sonnet | Codex (security-sensitive) |

Tests first in every build task. Gate `fleet-gate` once per task by the runner; D and F have none. The
orchestrator merges `--no-ff`. One Codex final review for the batch, then controller, runner and MCP restart.

Timing: both Claude accounts are limited until 2026-12-07 (spare 09:00, fleet 19:00 SAST). Only D can run before
the reset, on DeepSeek. F needs a Claude model (Haiku is on the limited accounts too). Everything else needs
Sonnet and waits on T and S merges that another session owns.

## 6. Not in this spec

- Anything T1 to T6 or S1 to S6 already builds.
- Flaky-test quarantine (W9): it conflicts with the rule "fix flaky tests"; owner decision 7.
- WAL `synchronous` setting (W4): the live value is unknown; S5 logs the SQLite version, and a change waits for
  a measured reason.
- Durable wake-ups after a reset (W7): the stored-schedule part exists in `handoff.schedule_wait`; an
  orchestrator-side wake-up is a Claude Code feature, not controller code.
- `master/controller/budget.py`, `nodes/runner.py`, budget rules, plan items of other sessions.
