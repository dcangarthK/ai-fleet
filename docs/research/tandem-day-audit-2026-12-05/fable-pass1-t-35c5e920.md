**Verdict: PARTIAL AUDIT. The day's waste is mostly fleet mechanics (caps, deny-then-auto-approve cycles, a one-hour controller outage) plus two all-day orchestrator chats.** Much of the orchestrator timeline and the cap code is NOT REVIEWED (listed at the end).

Pack files are cited as `tasks:N`, `events:N`, `timeline:N`, `git:N`, `README:N`.

## Findings

### HIGH

**H1. Builds cap after 7 to 9 agent-minutes, and each cap costs a fresh session.**
- Measured: 13 `task.capped` (README:16). Build caps hit at 6.9 min / 3 turns (tasks:33), 8.5 min / 3 turns (tasks:16) and 9.0 min (tasks:34).
- Measured: the health build needed four tasks, then escalated at the continuation limit (events:302-303). The fix task spawned to replace it capped as well (events:319), so one feature took six builder tasks.
- Measured: a continuation prompt holds only the original prompt clipped to 1,500 chars and the handoff summary clipped to 1,800 (`master/controller/task_run.py:404-408`).
- Inference: work sent later with `message_task` is lost at a handoff. The orchestrator saw this: "Two cap handoffs dropped part 2 from builder's brief" (timeline:774), after sending parts through `message_task` (timeline:770, 775).
- UNVERIFIED: what triggers the cap. Turn counts of 2 to 3 rule out a turn cap. One reason text says "Capped on runner ConnectTimeout" (events:252).

**H2. The fleet.db malformation stopped the P0 track for about 58 minutes.**
- Measured: `wait_tasks` first failed at 14:17:15Z, 16:17 SAST (timeline:777). The owner reported recovery at 15:15Z (timeline:796). The task's events stop from 16:14:18 to 17:15:27 (events:275-276).
- README:17 says "around 16:51"; the timeline puts first failure at 16:17. One of them is wrong.
- Measured: the orchestrator saw three `controller.py` processes, a launchd last exit of kill -9, and 69 "malformed" log errors, the first while closing lead task t-82e5e53c (timeline:789).
- Inference: several controller processes were writing one SQLite file. Two identical `continuation_failed` events in the same second (events:239-240) support this, because `task_run.py:422` emits one per distinct reason from in-memory state (`task_run.py:361`). Root cause UNVERIFIED.

**H3. Every build is denied, then auto-approved seconds later.**
- Measured: 29 `task.blocked` with `failure_reason: denied`, each followed within 1 to 6 s by `task.resumed` from `blocked` (for example events:20-21, 191-192, 282-285).
- Measured: the denied calls were the builder's commit and `git worktree add` (timeline:220), and "Denials auto-approved by policy" (timeline:188). The code path is `task_run.py:349-350`.
- Measured: this drives the run counts: 7 runs for t-c92c0f78 (tasks:24), 6 for t-a042b1b1 (tasks:40).
- Inference: each resume re-reads the builder's context. The paid-token cost is UNVERIFIED because the pack has no per-run tokens.

**H4. Two orchestrator chats ran all day instead of one per batch.**
- Measured: 662 turns, 25 compactions, 86.2 M cache-read tokens (README:14), about 130 k per turn.
- Measured: 198a2924 compacted about every 24 turns, twice within 7 minutes (timeline:160, 180).
- Measured: each session carried several work items (work_item column, tasks:2-45). CLAUDE.md requires one chat per batch.
- Inference on what filled the context:
  - `task_status(full=True)` calls (timeline:163-164, 187, 199).
  - Whole diffs read in chat (timeline:189).
  - `ToolSearch` and the skill reloaded after each compaction (timeline:162, 185, 214, 225).
  - Long Bash device and diagnosis runs done in the orchestrator (timeline:3-11, 61-65, 791-793).

### MED

**M1. Three of six Fable tasks capped before a verdict.**
- Measured: both audits capped twice "at the 8-turn review cap" and were accepted partial (events:3-4, 11-16). The whole-branch review also capped (events:292).
- Measured: Fable cost $12.30 for 14 agent-minutes (README:15).
- `master/controller/budget.py:89-91` now says the 8-turn cap was never enforced and gives `audit` 45 minutes. Both audits ran as `kind=review` (tasks:3, 5). Whether that rule change came before or after these runs is UNVERIFIED.

**M2. Two orchestrators merged into the same main with no integration gate.**
- Measured: main `a557340` did not compile after the two merges met (events:100, 109; git:44-46).
- It cost one gate task and one Sonnet fix, about 14 minutes (tasks:22-23).

**M3. Five Codex security reviews for one fix.**
- Measured: t-e682dcd6, t-c94b8c40, t-03413388, t-708f56a6 and t-f0ef09e9 ran in 46 minutes (tasks:8-15), over five fix rounds (events:61).
- The four re-reviews ran as `security_review` at medium, not `re_review` at low (budget rule 5). The pipeline stops at three rounds.
- The owner did steer rounds 2 and 4 (timeline:213, 244). Codex cost is not recorded (README:15).

**M4. A DeepSeek build sat queued for 33 minutes on a node that could not run it.**
- Measured: t-d8606cf0 was queued on `njQNgvoQiz11CNTRL` and then cancelled (tasks:7, events:34).
- Measured: the orchestrator's `wait_tasks` died silently at the 1,800 s MCP idle timeout (timeline:222).
- Admission queues on any approved node when none has opencode (`master/controller/task_admission.py:658-665`).

**M5. `task.unreachable` is mostly noise, but it marks a flapping runner.**
- Measured: about 56 of the 112 events belong to t-1b086de1 (events:175-238) and 11 to t-ede7b2d0 (events:161-171). All are on node `master`.
- Measured: the event fires when the runner answers `/jobs/{id}` with an HTTP error and the task has no stored error (`task_run.py:323-332`).
- Inference: repeats mean polls alternate between success and failure. Why the runner returns errors is UNVERIFIED.

**M6. Builds were spawned without a gate, then gated by separate tasks.**
- Measured: t-88a72ef7, t-c92c0f78 and t-67f2cd6a show `no_gate` (tasks:17, 24, 27).
- Measured: the Haiku gate tasks took 6.9 and 7.2 minutes (tasks:26, 29).
- Measured: t-f49d0ad3 was merged after `gate_failed`, on the builder's own test count (events:346-348). Whether the full gate later passed on main is UNVERIFIED because the reason text is cut.

### LOW

- **L1.** The three `continuation_failed` events are harmless duplicate attempts. A continuation was created each time (events:75 with tasks:18; events:239-240 with tasks:32).
- **L2.** Polling was not a problem. I saw `wait_tasks` used throughout and one blocked `sleep 25` (timeline:522). But a wait on a capped task returns and has to be re-issued on the new id (timeline:766-767, 772-773).
- **L3.** The orchestrators queried fleet.db directly with sqlite3 (timeline:197, 759, 781) instead of the MCP tools. They were read-only, and one used the wrong path.
- **L4.** The "needs the owner" escalation at 17:41:06 was resolved 31 s later by an orchestrator spawn (events:303-304). No owner message appears in 198a2924 between timeline:842 and 928.

## 1 Summary

- The fleet produced 12 merges (git:1-59) for $40.04 recorded spend plus unrecorded Codex, in 289 agent-minutes over about 13 hours.
- The largest costs were the two orchestrator chats (86 M cache-read tokens) and builder churn from caps and deny/resume cycles.
- One controller outage cost about an hour, and its cause is unverified.
- Review caps wasted half the Fable tasks, and one security fix took five Codex rounds.
- Most of the fixes are small controller or policy changes; three need an owner decision first.

## 2 Cost breakdown

Fleet rows are from README:15.

| Where | Tasks | Agent min | Spend | Note |
|---|---|---|---|---|
| Orchestrator 198a2924 | n/a | n/a | 40.2 M cache-read | 311 turns, 13 compactions (README:14); dollars UNVERIFIED |
| Orchestrator a9db6289 | n/a | n/a | 46.0 M cache-read | 351 turns, 12 compactions (README:14); dollars UNVERIFIED |
| Sonnet | 16 | 104 | $14.58 | Builds, fixes, reviews; the six-task health lineage is here |
| Opus | 7 | 95 | $12.96 | Builds at low effort (owner's choice, timeline:127) |
| Fable | 6 | 14 | $12.30 | 3 of 6 capped |
| Codex terra | 8 | 30 | not recorded | 5 on one fix |
| DeepSeek | 4 | 32 | $0.18 | One task queued 33 min, then cancelled |
| Haiku | 3 | 14 | $0.02 | Gate runs |
| Total fleet | 44 | 289 | $40.04 + Codex | |

Gate wall time and per-task cost are not in the pack.

## 3 Root causes, ranked

1. Build caps with lossy continuations (H1).
2. Long shared orchestrator chats (H4).
3. Deny-then-auto-approve on routine git commands (H3).
4. Controller outage, likely multiple instances (H2).
5. Review caps on Fable (M1).
6. Parallel orchestrators on one repo (M2, plus contention on `master`, inferred).
7. Review round discipline (M3).
8. Queue placement and silent waits (M4).
9. Missing gates on builds (M6).
10. Event noise (M5, L1).

## 4 Improvements, ranked

Savings are my estimates, not measurements.

| # | Change | Removes | Expected saving | Area | Effort | Risk |
|---|---|---|---|---|---|---|
| 1 | Refuse to start a second controller (lock file) | H2 | About 1 h outage and the recovery work | Controller startup, launchd plist | S | Low |
| 2 | Pre-allow the builder's commit and worktree commands at launch | H3 | 29 stop/resume cycles a day | `task_nodes.launch_tools`, policy, `task_run.py:349` | S | Med: keep the allow-list narrow |
| 3 | Carry `message_task` text into the continuation prompt | H1 | Dropped parts, re-sent briefs | `task_run.py:404-408` | S | Low |
| 4 | Find and fix the cause of 7 to 9 minute build caps | H1 | Most of the 13 caps | `nodes/runner.py` cap logic (NOT REVIEWED) | M | Med |
| 5 | Enforce one work item per orchestrator session | H4 | A large share of the 86 M cache-read | fleet-batch skill, SessionStart hook | M | Low |
| 6 | Send audits as `kind=audit`; write the verdict before the cap | M1 | About half of Fable spend on such days | Skill text, `budget.py:91` | S | Low |
| 7 | Per-repo merge lock and gate on the merged tree | M2 | One broken main per collision | Controller merge and auto-close | M | Med |
| 8 | `wait_tasks` follows handoffs and returns when a task stays queued | M4, L2 | 30 min blind waits, extra turns | `master/mcp` | S | Low |
| 9 | Do not queue opencode on a node without it | M4 | 33 min | `task_admission.py:658-665` | S | Low |
| 10 | Refuse a build spawn with no gate | M6 | Extra gate tasks, ungated merges | `task_admission.py` | S | Med: docs-only builds need an exemption |
| 11 | Emit one `task.unreachable` per task; log the runner's error | M5 | Noise; makes the cause findable | `task_run.py:330-332` | S | Low |
| 12 | Record Codex cost | M3 | A blind spot in the budget | Usage recording | S | Low |

## 5 Open questions for the owner

1. Were three controller processes running by design, or by accident (for example a manual start beside launchd)?
2. Which time is right for the malformation: 16:17 (timeline:777) or 16:51 (README:17)?
3. What cap stops a build after 7 to 9 minutes: time, tokens or cost? Was it lowered recently?
4. Should two orchestrators be allowed on one repo at once?
5. Is a `gate_failed` build acceptable to merge on the builder's own test count (t-f49d0ad3)?

## NOT REVIEWED

- Timeline lines 226-755 and 800-1024 in full. I read only USER rows, tool names, errors and keyword-matched ASST rows.
- `.claude/skills/fleet-batch/SKILL.md` and `docs/MASTER-INSTRUCTIONS.md` in the repo.
- Runner cap logic, `handoff.py`, the controller's db code and startup.
- The resumed-event split (29 from `blocked`, the rest mostly fix rounds from `review`) is estimated from reading, not counted by tool.

**Works**
- Cost table from README.
- H1 to H4 tied to pack lines and code.
- Continuation and unreachable code paths read.

**Failed**
- Cap trigger not found.
- Malformation root cause not proven.
- Orchestrator dollar cost and per-task tokens not available.
- Timeline only partly read.

**Next**
- Owner answers questions 1 to 3.
- A second read-only pass on runner cap logic and the unread timeline ranges.
- Then spec improvements 1 to 3.