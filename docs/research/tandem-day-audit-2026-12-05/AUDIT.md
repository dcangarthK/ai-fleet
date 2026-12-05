# Audit: the 2026-12-05 Tandem day

Date: 2026-12-05. Scope: both Tandem orchestrator sessions (`198a2924`, audit/P0 track; `a9db6289`, device/bug track) and the 44 tandem fleet tasks.
The audit was run by Fable in two read-only passes, and the orchestrator checked their claims against code, job state and the timeline.

- Pass 1: `t-35c5e920`, covering fleet mechanics. It capped and was accepted as partial. Report: `fable-pass1-t-35c5e920.md`.
- Pass 2: `t-8c1071ab`, covering orchestrator behaviour and the device-test loop. It finished. Report: `fable-pass2-t-8c1071ab.md`.
- Inputs are listed in `README.md`.

Citations: `timeline:N` is a line in `orchestrator-timeline.txt`; `tasks:N` is a line in `fleet-tasks.txt`; `events:N` is a line in `fleet-events.txt`. All times are SAST (UTC+2).

## 1. Executive summary

The day ran from 07:31 to 20:43, about 13 h 15 min, and produced 10 to 12 merges for $40 of recorded fleet spend plus unrecorded Codex spend. The fleet ran for only 289 agent-minutes (README). The rest of the day went as follows:

1. **Waiting on single-button owner replies: about 4 h of wall time with both chats idle.**
   - The owner gave 25 one-button replies across the two sessions.
   - Spec, build and install each needed their own turn. Long gaps: 13:05 to 15:49 (health build waiting for "Approve, build"), 10:13 to 13:01, 13:54 to 15:49 (merged app waiting for "Yes, install it"), and 18:08 to 20:30.
   - Nothing was queued to run unattended in the meantime.
   - Verified at timeline:712, 752 and 754.
2. **Orchestrator errors: about 3 to 3.5 h** (Fable's estimate, pass 2 section 3). The biggest were:
   - builds too large for the context cap;
   - a wrong root cause for autostart;
   - five Codex rounds on one race fix;
   - a 30-minute blind wait on a task queued to a node that could not run it;
   - two collisions between the parallel chats on tandem `main`.
3. **fleet.db outage: about 58 min.** The first failure was at 16:17 (timeline:777) and the owner reported recovery at 17:15 (timeline:796). The cause is UNVERIFIED; several controller processes were seen (timeline:789).
4. **Builder churn.**
   - 13 caps, and the health build needed six builder tasks.
   - 29 cycles where a builder's routine git command was denied and then auto-approved seconds later.
5. **Five device-test loops for one defect family (iPad link drops), 09:43 to 20:43.** Each owner test exposed the next defect. The cost was the owner round trips between loops, not the hands-on time.

The root causes are mostly orchestrator process, not code quality. One feature was handled at a time, one question was asked per turn, two all-day chats shared one repository, and a cap was misread and never checked. Most fixes are rule or skill text (cheap) plus a few small controller changes.

## 2. What the orchestrator verified

| Claim | Result | How |
|---|---|---|
| Continuations clip the original prompt to 1,500 chars and the summary to 1,800, so `message_task` additions are lost | **Confirmed** | `master/controller/task_run.py:404-408` |
| A denial is auto-approved on block | **Confirmed** | `task_run.py:349-350` |
| `task.unreachable` fires on a non-transport HTTP error with no stored error | **Confirmed** | `task_run.py:323-332` |
| opencode is queued on any approved node when no node has it | **Confirmed** | `task_admission.py:658-665` |
| The 8-turn review cap was never enforced, and audit gets 45 min | **Confirmed** | `budget.py:89-91` |
| fleet.db failed around 16:51 (README) or 16:17 (timeline) | **16:17 is right**; README fixed in 95cbdfa | timeline:777, 796 |
| **What caps builds after 7 to 9 minutes?** Fable could not find it | **The context cap, 150k tokens**, not time or turns | `nodes/runner.py:96-98`. Job state for t-e9c37d7b, t-deee883c, t-a042b1b1 and t-c6b4618b shows `reason: context`, 150-155k. Builders start at about 15k context and fill 150k in 45 to 106 model calls. |
| The orchestrator called it a "turn cap" or "timed out" and never checked | **Confirmed** | timeline:165, 218, 258, 729 |
| A Codex `re_review` refusal was worked around with `security_review` | **Confirmed** | timeline:206 |
| R6 was merged 5 s after reading a red branch gate | **Confirmed**; the gate on merged main passed 2 min later | timeline:998-999, 1011 |
| The idle gaps are owner waits | **Confirmed** for 13:05 to 15:49 and 13:54 to 15:49 | timeline:712, 752, 754 |
| "Done, read logs" got no report | **False for a9db6289**: the report came at 20:43:31 | timeline:1022-1024. The "No response requested." at 20:43:21 was a third session (`1e660ab1`, the one that ran this audit), not the device session. |

Not checked: the cause of the fleet.db malformation, whether three controller processes ran by design, per-run token cost of the deny/resume cycles, and Codex spend (not recorded).

## 3. Root causes, ranked by time lost

| # | Cause | Kind | Time lost | Evidence |
|---|---|---|---|---|
| 1 | Serial single-question flow; nothing queued while the owner was away; install waited for a separate "yes" | Orchestrator process (missing rule) | About 4 h wall | Pass 2 H-A; timeline:751-754, 922-976 |
| 2 | Device defects found one per install; logging added after the symptom fix instead of with it; a test called before confirming a live session | Orchestrator process | 1 to 2 extra loops; one void test round | Pass 2 section 2; timeline:364, 341-389 |
| 3 | Builds larger than the 150k context cap; cap misread; continuation prompt clipped, so part 2 was dropped | Orchestrator error, plus a controller defect (lossy continuation, cap reason not shown) | About 1.5 h | Pass 1 H1; pass 2 H-C; timeline:774, 871, 903 |
| 4 | Controller outage (fleet.db malformed; several controller processes) | Controller/infra | About 58 min | Pass 1 H2; timeline:777-796 |
| 5 | A security fix specced in 2 minutes led to five Codex rounds | Orchestrator (spec quality) | 47 min | timeline:108-111, 193-280; tasks:8-15 |
| 6 | Autostart wrong cause stated as "Cause found", then a live repair on the Mac in chat | Orchestrator ("verify, don't assume" ignored) | About 40 min | timeline:527-534, 560-579 |
| 7 | 30-minute blind wait on a DeepSeek task queued to a node without opencode | Controller defect plus `wait_tasks` friction | 30 min | Pass 1 M4; timeline:182-228 |
| 8 | Two all-day chats merging to one tandem `main` | Orchestrator (one-chat-per-batch ignored); no merge lock | About 26 min, two broken or conflicting merges | timeline:482-494, 874-896 |
| 9 | 29 deny-then-auto-approve cycles on the builder's own commit and worktree commands | Controller/policy | Builder re-runs; tokens UNVERIFIED | Pass 1 H3 |
| 10 | Tool validation friction: 9 refused spawns and 7 failed `put_plan` calls, repeated after compaction; CLAUDE.md says `gate="<test cmd>"` but the controller wants a profile name | Tool ergonomics and a doc bug | About 10 min plus resent briefs | Pass 2 L-A |
| 11 | 408 KB audit pack given to a reviewer with a 100k cap; Fable refused for `kind=audit`, so audits run under the smaller review cap | Orchestrator error (60 KB rule ignored) plus a rule conflict | One capped Fable task ($3.92) | This audit, pass 1 |

The token cost is separate from wall time. The two chats used 662 turns, 25 compactions and 86 M cache-read tokens. CLAUDE.md requires one chat per batch; each session carried several work items.

## 4. Improvements, ranked

The two Fable lists are merged and de-duplicated. Savings are Fable's estimates for a similar day, not measurements. "Cheap" means under 1 hour to build.

| # | Change | Where | Saves | Cost | Verify |
|---|---|---|---|---|---|
| 1 | **Batched owner asks.** One ask covers spec, build and install. The owner can pre-approve an envelope for small device-found fixes (recorded with `record_decision`). Install straight after a green merge with no separate ask. | fleet-batch skill, CLAUDE.md pipeline step 1 | 1 to 3 h wall | Cheap | At most 2 owner replies per merge (25 for about 10 today) |
| 2 | **Device-check protocol.** Confirm a live session in the agent audit log before asking for a test. Give one numbered checklist of every owed check with its expected result, and have the owner reply once. If a device defect has no log evidence, logging ships in the same build as the fix. | fleet-batch skill | 2 to 3 h wall | Cheap | At most 2 installs per defect family; no check carried across turns ("run 2" was asked three times and never done) |
| 3 | **Build sizing and cap visibility.** One task per spec part. `task_status` and `wait_tasks` name the cap that hit (context 150k, turns, cost). Continuations carry `message_task` text and the full brief file, not 1,500 chars. | Skill rule (cheap); `task_run.py:404-408` and status field (small) | About 1.5 h | Rule cheap; code 1 to 2 h | No continuation chain longer than 1; a test on the cap text |
| 4 | **One controller instance.** Use a lock file at startup and refuse a second start. Then find the malformation cause. | Controller startup, launchd plist | About 1 h outage | Small | A second start is refused; integrity check stays ok |
| 5 | **Pre-allow the builder's own commit and `git worktree` commands** in the launch tool policy, with a narrow list. | `task_nodes` launch tools / policy | 29 stop/resume cycles | Small | `task.blocked` with `denied` for git commit drops to 0 |
| 6 | **One work item per orchestrator chat, enforced.** A hook refuses a spawn for a second work item, or after the second compaction, and says: `put_plan`, then start fresh. | SessionStart / PreToolUse hook, skill | Most of the 86 M cache-read, plus about 26 min of collisions | 2 to 3 h | At most 2 compactions per session |
| 7 | **Merge guard.** Refuse `git merge fleet/t-*` unless that commit's gate passed and the branch contains current `main`. Refuse a build or fix spawn with no gate unless it gives `no_gate_reason`. | Hook plus `task_admission.py` | Broken main, ungated merges (M-B, M6) | 1 to 2 h | A merge of a gate-failed branch is refused |
| 8 | **`wait_tasks` returns early when a task is queued on an offline or ineligible node.** Don't queue opencode on a node without it. `wait_tasks` follows continuations to the new id. | `master/mcp`, `task_admission.py:658-665` | 30 min | 1 to 2 h | Unit test with an offline-node task |
| 9 | **Audits fit their cap.** Allow Fable `kind=audit` in the budget rules (owner decision). The skill says: an audit pack over 60 KB is split by area or condensed first, as pass 2 was (58 KB, finished uncapped at $2.35). | Budget rules, skill | One wasted paid review per audit | Cheap | No capped audit |
| 10 | **Validation errors return the schema**: valid gate profiles, contract keys and brief keys. Fix the CLAUDE.md `gate="<test cmd>"` line. | MCP server, CLAUDE.md | About 10 min plus tokens per day | Doc cheap; tool 2 to 3 h | A bad gate returns the profile list |
| 11 | **A budget refusal is final.** Don't relabel the kind. If Codex should re-review security fixes, the owner allows `re_review` inside a security chain instead. | CLAUDE.md budget rules | Codex soft cap was hit by 15:50 | Cheap | No `security_review` that is really a re-review |
| 12 | **Builder checklist:** never run install or packaging scripts against the owner's real machine. | CLAUDE.md builder checklist | Prevents a repeat of timeline:560 | Cheap | Review brief checks it |
| 13 | **Log a runner's error once per task.** Record Codex cost. Show the claude-mem paused notice once per session. | `task_run.py:330-332`, usage recording, hook | Noise and blind spots | Small each | Event counts; the budget page shows Codex cost |

**Cheap wins to do first** (rule or skill text, under an hour together): items 1, 2, the rule half of 3, 9, 10 (doc line), 11 and 12.

**Highest-value code changes**: item 4 (controller lock), item 3 (cap reason and lossless continuation) and item 5 (pre-allowed git commands).

## 5. Open questions for the owner

1. Were three controller processes running on purpose, for example a manual start beside launchd?
2. Should two orchestrator chats ever work on one repository at once?
3. May a branch whose own gate is red be merged when the gate on merged `main` passes (as with t-f49d0ad3, R6)?
4. Should Fable be allowed `kind=audit`, so audits get the 150k/45-minute audit cap?
5. Is a pre-approved envelope acceptable ("small device-found fixes: spec, build, install without asking")?

## 6. Spend on this audit

- Fable: 2 tasks. Pass 1 cost $3.92 (capped at 109k/100k context). Pass 2 cost $2.35 (finished).
- No other paid models were used.
- No limit hits.
