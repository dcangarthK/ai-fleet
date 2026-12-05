# Audit of orchestrator session 198a2924 (2026-12-05)

**What this is.** The owner asked what the controller did right in this session, what it can improve, and where
outside practice says the fleet can improve. "Controller" covers both the orchestrator (a Claude Fable 5.2 chat that
ran the Tandem work through the fleet) and the fleet controller software.

**How it was made.** Opus audited the session record (part 1) and traced causes in the code (part 2). Fable then
checked every Opus claim against the code (review A) and against the session rows (review B), and traced the causes
Opus did not reach. The orchestrator did the web research, because fleet review tasks have no web tools. The raw
outputs are beside this file: `opus-part1.md`, `opus-part2-code.md`, `fable-review-A-code.md`,
`fable-review-B-behaviour.md`, `web-research.md`. This file is the merged result; where it and a raw file differ,
this file carries Fable's correction.

**Verdict.** Both Fable reviews approved the Opus audit: no HIGH finding was wrong. Fable corrected three details,
found two causes Opus missed, and raised one finding Opus had rated too high.

## Summary

The session ran from 05:31 to 21:13 UTC: 782 turns, 13 compactions, 99.8 million cache-read tokens (about 128,000
per turn), four Tandem work items delivered and merged. Review, merge-verification and decision-recording discipline
was good. The cost came from carrying all four items plus this audit in one chat, from plan tools that return the
whole plan on every write, and from controller behaviour the orchestrator had to work around: cap handoffs that
drop the brief, a leader that can start paid work on an item the orchestrator is holding for the owner, refusals
that do not say what is allowed, and a wait that times out at exactly the client's limit.

## 1. What went right (keep)

All confirmed by Fable against the timeline rows.

- **Merged tree checked against the gated tree on every merge.** This caught one broken main (rows 227 to 243,
  576 to 578).
- **Re-reviews got the delta only**, from the same reviewer (rows 154, 222, 345, 353, 416, 545).
- **Owner decisions were recorded in the same turn** (five `record_decision` calls: rows 197, 306, 401, 471, 630).
- **Capped tasks were closed only with `accept_partial` and a reason** (rows 102, 103, 230, 245, 582 to 587).
- **The fleet.db corruption was handled carefully:** work on a scratch copy, the owner asked before anything
  touched the live file (rows 500 to 507). The outage lasted 58 minutes.
- **Results were verified on the device or in the tree before being reported** (rows 97, 100, 137, 143, 366 to 368,
  390), and a stuck task was noticed and replaced (rows 116 to 121).

## 2. What to improve: the orchestrator

| # | Finding | Evidence | Status |
|---|---|---|---|
| O1 | One chat carried four work items and this audit, against the "one chat per batch" rule. This is the main driver of the 99.8 M cache-read tokens and 13 compactions. | Plan writes at rows 66, 163, 190, 246, 300, 381, 394, 440, 465, 475, 621, 631 | Confirmed |
| O2 | Plan items were stored `open` while the next step was the owner's. The rule says `blocked`. Row 190 did it right; rows 300, 394 and 465 did not. Row 246 stored a finished, merged item as `open` and never closed it. | Rows 190, 246, 300, 394, 465 | Confirmed; row 246 found by Fable |
| O3 | Something other than this chat rewrote the waiting item `tandem-health-selftest` about 14 times: the chat wrote it three times, yet its revision went from 1 to 18. A lead task `t-82e5e53c` existed at the time. Whether the leader's paid leads made those writes is **unverified** (it needs the task records). | Rows 465, 475, 503, 621 | Confirmed that it happened; cause unverified |
| O4 | The Fable orchestrator merged, ran pytest and built and installed on the Mac itself. Rule 0 says Fable never builds, fixes or tests, and "all work through the fleet" lists merges. CLAUDE.md line 8 also says the orchestrator merges, so the rules contradict each other on merges; the test run and the builds are a break under either reading. | Rows 159, 225, 242, 263, 360, 366, 419, 431, 575, 601 to 607 | Confirmed; rule conflict needs an owner ruling |
| O5 | A `computer-use` permission request blocked the turn for 4 h 44 min until it timed out unanswered. No fleet work was lost, but the session was dead for the evening. A check that needs the owner belongs in the wrap-up question, not in a blocking tool call. | Rows 614 to 616 (Opus wrote 4 h 47 min; Fable corrected the time) | Confirmed |
| O6 | Briefs and device-install recipes were lost in compactions and recovered by parsing the session file. | Rows 28, 29, 119, 259, 266, 267 | Confirmed |
| O7 | A wrong belief, "8-turn review cap", was acted on and written into two `accept_partial` reasons. No such cap exists; the real limits are 30 turns and 100,000 tokens of context for `review`. | Rows 91, 102, 103; `nodes/runner.py:96-110` | Confirmed |
| O8 | Turn overhead: 70 task-list updates, 24 tool-schema reloads after compactions, the "claude-mem paused" notice repeated about ten times, `complete_task` sent twice for three tasks. | Stats file; rows 363 to 371 | Confirmed; the reloads are harness behaviour and mostly disappear with O1 |
| O9 | **In this audit itself** the orchestrator spawned all four audit and review tasks as `kind="review"`, on the unchecked belief that the `audit` kind was specified but not built. It is built (60 turns, 150,000 context, 45 minutes). Three of the four tasks stopped on the `review` caps. | `master/controller/budget.py:19-22`, `:91`; `nodes/runner.py:94-110`; task caps recorded for t-4ceda050, t-01253f2e, t-f5d110d4 | Confirmed. Whether the stored Budget rules admit `audit` for Opus and Fable is unverified |

One Opus claim was wrong: "all owner messages after the first were single-button replies". About half were; the
rest were free text or pastes (review B, M-A).

## 3. What to improve: the controller software

Each cause below was read in the code by Opus and re-read by Fable, unless marked.

| # | Problem seen | Cause in code | Smallest fix |
|---|---|---|---|
| C1 | **Cap handoffs drop part of the brief.** A build capped, and its successors lacked part 2 of the brief (rows 481 to 489). | The cap continuation clips the original prompt to 1,500 characters and the whole prompt to 4,096 bytes, and takes the *capped task's own* prompt as source, so a second continuation is a clip of a clip. Text sent with `message_task` is not carried (unverified), and `work_item` is not passed. `master/controller/task_run.py:404-418`, `task_state.py:36`, `task_admission.py:470`. The limit handoff does this correctly (`handoff.py:538-567`). Found by Fable; Opus looked in the wrong file. | Follow the chain back to the root task and carry its brief whole, plus later messages and `work_item`; or store the brief once and give the continuation its path. Small code. |
| C2 | **The leader can start a paid lead on an item the orchestrator is holding.** | The leader takes the first `open` item with next steps unless a non-lead task on it is active or ended in the last 30 minutes. A chat working the item, a recent plan write or a recorded decision do not count. `master/controller/leader.py:291`, `:297-315`, `:510-512`. | Treat an item as busy when it was updated inside the quiet window, and warn in `put_plan` when an `open` item's next step names the owner. Small code. |
| C3 | **Plan writes return the whole plan** (about 27,000 characters each time, twice just before a compaction). | Both handlers return `plan_view()`; the MCP tool passes it through. `leader.py:232`, `:248`; `master/mcp/server.py:430-439`. | Trim in the MCP tool to the changed item and the new revision. Do not change the HTTP route: a test and the console read the full reply. Small code. |
| C4 | **`wait_tasks(1800)` was aborted by the client.** | No clamp on the MCP side, the controller clamps to exactly 1,800 s, and no progress is sent while waiting. `server.py:632-638`; `master/controller/tasks.py:425`. | Clamp to 1,500 s in the tool and its description. Progress notifications are the better fix but need an async tool (SDK behaviour unverified). Small code. |
| C5 | **"Expecting value: line 1 column 1" while the database was down.** | `r.json()` is called with no status check in `wait_tasks` and on the error path of every tool. `server.py:253`, `:641`. | Check the status and return the body text as a readable error. Small code. |
| C6 | **Refusals that cost a resent brief.** A raw gate command was refused and the build then ran with no gate (rows 122 to 129); two `link` values were refused. | A gate is a named profile on the node. The refusal does not list the valid names although the runner reports them, the tool description lists neither gate names nor `link` values, and `CLAUDE.md:23` says `gate="<test cmd>"`, which invites the mistake. Nothing stops a build with no gate. `task_nodes.py:133`, `:302-304`; `nodes/runner.py:1777-1792`; `server.py:517-524`. | Put the node's profiles in the refusal, list `link` values in the description, correct CLAUDE.md line 23, and refuse a build or fix with no gate unless a reason is given. Small code plus a rule edit. |
| C7 | **`cleanup_task` could not delete a branch.** | A continuation reuses the parent's worktree and branch, so cleaning the parent cannot remove it. A related gap found by Fable: a capped continuation cannot be checkpointed, because the guard wants branch `fleet/<own id>` (`runner.py:4166`, `:4177`); what happens after that 409 is unverified. `runner.py:3649-3652`; `tasks.py:746-770`. | Have cleanup follow the continuation link. Small code; the checkpoint gap needs a look first. |
| C8 | **`task_status(full=True)` returns 21 to 23 KB**, including the prompt twice; `list_tasks` returns up to 200 full rows; every result is pretty-printed. | `server.py:254`, `:709-729`; `tasks.py:373-394`, `:445-450`. | Add a result-only view, a trimmed `list_tasks`, and compact JSON. Small code. |
| C9 | **fleet.db became malformed.** | The controller opens a new WAL connection per call with a 10 s timeout; there is no integrity check, backup or free-space check anywhere. Nothing in the repo copies or moves the live file. The fix spec from the earlier audit records a 97% full disk and `disk I/O error` in the controller log, which is the likely trigger. `master/controller/store.py:7`, `:165-177`; `docs/SPEC-tandem-audit-fixes-2026-12-05.md:18`. | Free-space check before writes, `PRAGMA quick_check` at start and on a timer, backups through the SQLite backup API. Spec needed. |
| C10 | **The runner bypasses commit hooks.** The cap checkpoint and the cleanup autosave commit with `--no-verify` and `core.hooksPath=/dev/null`, for every capped or limited job, with no exclusion for repos where commits are forbidden. The owner's rule says the Lombard `commit-msg` hook is never bypassed. Found by Opus outside its brief; Fable confirmed and widened it. `nodes/runner.py:2793-2803`, `:4140`, `:4169`, `:4214-4216`. | The code calls this intentional, so it is an owner decision, not a silent patch: a per-repo no-commit policy that saves a patch in the job directory instead of committing. Spec needed. |

Rated down by Fable: Opus flagged four tests that use `setdefault("FLEET_DB")` as able to write to the live
database. The lines are real, but nothing in the repo exports that variable, so it only happens if the owner's shell
does. Low.

## 4. Outside practice

Full text and quotes are in `web-research.md`. Fable checked each suggestion against the code.

| # | Source | What it says | For this fleet | Fable's check |
|---|---|---|---|---|
| W1 | [Anthropic: Writing tools for agents](https://www.anthropic.com/engineering/writing-tools-for-agents) | Trim tool results by default, offer a concise and a detailed mode, write errors that say what to do. | C3, C6, C8. | Valid; kind and link refusals already list values |
| W2 | [Claude Code: costs](https://code.claude.com/docs/en/costs), [Anthropic: context engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents) | Start fresh between unrelated tasks; tell the summariser what to keep; keep notes outside the context window. | O1, O6: add a "Compact instructions" section to CLAUDE.md and keep briefs and recipes as files the plan item points to. | Valid and new |
| W3 | [Anthropic: multi-agent research system](https://www.anthropic.com/engineering/multi-agent-research-system) | Sub-agents write full output to storage and return a short reference. | Have the runner write a read-only task's report to a known file; `wait_tasks` returns verdict plus path. | Partly there; the runner must write the file |
| W4 | Same | A brief needs objective, output format, tool guidance and boundaries; long runs resume from checkpoints with careful handoffs. | C1. | Valid; the fault is in the cap continuation, not the limit handoff |
| W5 | Same | Scale effort and limits to the task. | Use the `audit` kind for anything that is not a diff (O9). | Already built; the orchestrator did not use it |
| W6 | [MCP specification: lifecycle, timeouts](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle) | Clients may reset the timeout on progress and should enforce a maximum. | C4. | Valid |
| W7 | [SQLite: how to corrupt](https://www.sqlite.org/howtocorrupt.html), [backup](https://www.sqlite.org/backup.html), [WAL](https://www.sqlite.org/wal.html) | Never copy a live database file; use the backup API or `VACUUM INTO`; WAL has one writer and a WAL-reset bug was fixed in 3.51.3. | C9; also check the SQLite version Python links against, and stop making `fleet.db.*` copies by hand with `cp`. | Mostly valid; version unverified |
| W8 | Anthropic: multi-agent research system | Evaluate on a small fixed set from the start. | Add a scenario for a twice-continued brief (C1) to the existing scenario suite. | Partly there |

## 5. Recommendations, ranked

Order follows Fable's review: first the item where paid work may run unasked, then the session cost, then fixes that
are a few lines each.

| # | Change | Fixes | Size | In the earlier AUDIT.md? |
|---|---|---|---|---|
| 1 | Store owner-waiting items as `blocked` and close finished items; make the leader treat a recently updated item as busy; warn on `open` items whose next step names the owner. | O2, O3, C2 | Rule kept, small code | No |
| 2 | One chat per work item; start the next from `get_plan`. Add a "Compact instructions" section to CLAUDE.md. | O1, O6, O8 | Rule change | Yes (item 1) |
| 3 | Carry the root brief, later messages and `work_item` through every cap continuation; add a scenario test for two continuations. | C1 | Small code | No |
| 4 | Trim plan-write results in the MCP tool. | C3 | Small code | No |
| 5 | Clamp `wait_tasks` to 1,500 s; guard `r.json()`. | C4, C5 | Small code | No |
| 6 | Spawn anything that is not a diff as `kind="audit"`; say so in the fleet-batch skill; do web research outside review-kind tasks, or let the owner allow web tools for `audit` alone. | O7, O9 | Rule change | Partly (the kind was specified there) |
| 7 | Gate and link refusals list the allowed values; correct CLAUDE.md line 23; refuse a build with no gate unless a reason is given. | C6 | Small code plus rule edit | No |
| 8 | Owner ruling on merges and device installs: reword CLAUDE.md line 8 or add a merge and an install task kind the Fable orchestrator must use. | O4 | Owner decision | Partly (item 7) |
| 9 | Owner ruling on the runner's hook bypass in repos where commits are forbidden. | C10 | Owner decision, then spec | No |
| 10 | Database safety: free-space check, `quick_check`, API backups, SQLite version check. | C9 | Spec needed | Partly |
| 11 | Result-only `task_status` view, trimmed `list_tasks`, compact JSON; cleanup follows the continuation link. | C7, C8 | Small code | No |
| 12 | Owner-gated checks go in the wrap-up question, never in a blocking tool call. | O5 | Rule change | No |

Dropped on Fable's advice: a new MCP query for past gates (`list_tasks` exists and runners report gate profiles).

## Not verified

- Whether the leader's leads made the 14 foreign writes to `tandem-health-selftest`, and what they cost (O3).
- Whether the stored Budget rules admit `audit` for Opus and Fable (a dry-run spawn does not check budget).
- Whether `message_task` text is carried into a continuation; what the runner does after the checkpoint 409 (C1, C7).
- The SQLite version in use, and whether the owner's shell exports `FLEET_DB`.
- The MCP client's 1,800 s idle limit (taken from the error text).

## Record

| Task | Model | Kind | Result | Cost |
|---|---|---|---|---|
| t-4ceda050 | Opus 5.5 | review | Capped on context (103,534 of 100,000) after reading the timeline; behaviour findings complete | $1.90 |
| t-01253f2e | Opus 5.5 | review | Capped on turns (30); causes for 8 of 12 items | $2.02 |
| t-88793384 | Fable 5.2 | review | Finished; APPROVE | $2.55 |
| t-f5d110d4 | Fable 5.2 | review | Capped on context (102,740) near the end; APPROVE | $4.14 |

Total $10.61, all on `claude@master/fleet`. No usage-limit hits. Three cap stops, all from O9. Web research was done
in the orchestrator chat and one fetch sub-agent, outside the fleet.
