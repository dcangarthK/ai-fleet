**Verdict: CHANGES.** The orchestrator's review, merge and decision-recording discipline was good and worth keeping. Five work items in one chat drove the token cost, and several controller frictions forced workarounds. Code checks (section 3 causes) and web research (section 4) were NOT REVIEWED: the audit was stopped after reading timeline rows 1 to 640.

## Summary

Session `198a2924` ran from 05:31Z to 21:13Z. It used 782 turns, 13 compactions and 99.8 M cache-read tokens, about 128k per turn. Across five work items it delivered:

- one audit and one mock;
- three merged feature builds (deck key mapping, agent autostart, fast retry);
- one merged health/self-test build.

On every merge the orchestrator checked that the merged tree matched the gated tree. It caught one broken main this way (rows 231 to 242). The biggest costs were:

- carrying every work item in one chat;
- re-loading tools and re-reading oversized results after each compaction;
- plan items left `open` while awaiting the owner;
- a list of spawn refusals, cap handoffs and `wait_tasks` failures that the controller should absorb.

Scope of this audit: the timeline was read through row 640 of about 641. `session-stats.txt` and AUDIT.md were read. No code was opened. No web tool was used. Every "cause" claim below is either AUDIT.md's earlier verified citation (marked "per AUDIT.md, not re-checked") or UNVERIFIED.

## Findings

**HIGH**

- **H1. One chat carried five work items, against the CLAUDE.md "one chat per batch" rule.** The items were:
  - `tandem-deskhub-audit` (row 66);
  - `tandem-deck-key-mapping` (row 190);
  - `tandem-agent-autostart` plus fast retry (rows 300, 394);
  - `tandem-health-selftest` (row 465);
  - this audit's setup (rows 634 to 640).

  Each item closed with `put_plan` or `update_plan_item` (rows 163, 246, 381, 440, 621), which was the natural point to end the chat and start fresh. 13 compactions followed (rows 63, 85, 107, 151, 191, 257, 320, 374, 424, 462, 521, 562, 624). AUDIT.md item 6 already proposes this; I agree, and this session is the clearest single example.

- **H2. Plan items were stored `open` while the next step was an owner decision.** CLAUDE.md requires `blocked` in that case, because the leader starts a paid lead on any unworked `open` item.
  - Row 300 put `tandem-agent-autostart` as `open` with next step "Owner OK on … SPEC".
  - Row 394 set it `open` again while awaiting approval of the fast-retry spec.
  - Row 465 put `tandem-health-selftest` as `open` with "Awaiting owner OK; do not build before it."
  - Row 190 did this correctly (`blocked`), so the rule was known and applied inconsistently.
  - Row 503 reports that the first fleet.db "malformed" error came "while closing lead task `t-82e5e53c`".

  Which item that lead served is UNVERIFIED. AUDIT.md does not have this finding; it is new.

- **H3. A permission prompt blocked the orchestrator turn for 4 h 47 min.** The `computer-use` `request_access` call at row 614 (16:18Z) returned only at row 615 (21:05Z) with "Nobody answered the permission prompt". The orchestrator had already closed the build tasks, so no fleet work was lost. However, the manual checks AC11 and AC23 stayed open (row 633), and the session was dead for most of the evening. This fits AUDIT.md root cause 1 (owner waits), but the mechanism is new: a tool that blocks on a human. Any human-gated check should be asked of the owner in a wrap-up, not attempted through a blocking tool call.

**MED**

- **M1. Some tool results were far larger than needed.** Seven results exceeded 20,000 chars (rows 18, 84, 216, 536, 561, 623, 632), and four of them came right before a compaction (rows 84→85, 561→562, 623→624, and 18 before 63).
  - Rows 631 and 632: `update_plan_item` was followed by a 27,194-char result. Row 621→623 shows the same pattern, with `update_plan_item` and then a 27,218-char result.
  - This strongly suggests `update_plan_item` (and likely `put_plan`) returns the whole stored plan. The plan revision reached 18 to 20 (rows 621, 631).
  - The cause in `master/mcp/server.py` is UNVERIFIED; the code was not read.
  - Rows 214 and 560 (`task_status full=True`) also returned 21 to 23 KB.

  AUDIT.md does not cover result size; this is new.

- **M2. After every compaction the session re-paid setup costs.** 24 `ToolSearch` calls re-loaded deferred MCP tool schemas (rows 64, 87, 109, 152, 195, 304, 322, 376, 399, 425, 460, 469, 522, 533, 564, 577, 629, 637). The "claude-mem paused" notice was repeated at least 8 times (rows 2, 108, 258, 321, 375, 463, 563, 627). There were also 70 `update_plan` and 15 `wrap_up` UI calls; each is its own turn, and each turn re-reads the full context. AUDIT.md item 13 covers the claude-mem notice only. The `ToolSearch` and `update_plan` turn overhead is new.

- **M3. A `wait_tasks` timeout equal to the MCP client idle timeout aborted the call.** Row 110 waited with `timeout_seconds: 1800`, and row 111 then failed with "sent no response or progress for 1800s; aborting". Afterwards the orchestrator used 1500 s. Two more `wait_tasks` errors ("Expecting value: line 1 column 1", rows 491 and 494) came from the fleet.db outage. The cause is UNVERIFIED: either the server sends no MCP progress notifications, or its default timeout is not below the client's idle limit. AUDIT.md item 8 covers waits on offline nodes, not this.

- **M4. Briefs and recipes were lost in compactions and recovered by parsing the session file.**
  - Row 119 re-extracted the mock-builder brief from the session `.jsonl` to re-spawn it.
  - Rows 259 and 266 to 267 re-mined the device install commands the same way.
  - Rows 28 to 29 mined an older session for the same recipe.

  Briefs and install recipes should live in files or the stored plan. This is new.

- **M5. Spawn refusals cost resent briefs, and one build ran with no gate.**
  - Duplicate refusals: rows 71 to 73.
  - A custom gate was refused, so the build ran with no gate at all and the orchestrator checked it by hand: rows 122 to 124 and 129.
  - A link name was refused: rows 210 to 211.
  - `kind=check` was refused and re-sent as `test`: rows 356 to 357.
  - A link of `re_review` was refused: rows 544 to 545.

  Each refusal resent a 3 to 12 KB brief. AUDIT.md item 10 already covers this; I agree.

- **M6. Large builds hit the cap repeatedly, and handoffs dropped scope.**
  - Health part 1 capped and was handed off (row 481).
  - The orchestrator noted that two handoffs dropped part 2 from the brief (row 488).
  - The builder capped a fourth time mid-fix (row 529).
  - It capped again in round 2 (row 550).
  - The audits at row 91 were called "8-turn review cap". AUDIT.md says that cap was never enforced and that the real cap is context (`budget.py:89-91`, `runner.py:96-98`; per AUDIT.md, not re-checked), so this was likely a misread again.

  AUDIT.md item 3 covers this; this session confirms it continued after that audit was written.

- **M7. The orchestrator merged, built and installed by hand instead of through fleet tasks.**
  - It ran `git merge` in its own checkout at rows 159, 225, 242, 360, 419 and 575.
  - It ran `bundle.sh` and `xcodebuild` on the real Mac at rows 263, 366 to 367, 431 and 601 to 607.
  - It ran pytest after a merge at row 419.

  CLAUDE.md says every merge and test is a fleet task. The device installs probably cannot run on a fleet node. The merges could, and the "merged tree equals gated tree" check could be part of a merge task. This partly overlaps AUDIT.md item 7 (merge guard).

**LOW**

- **L1.** `complete_task` was called twice for the same three tasks (rows 363 to 365 and again 369 to 371).
- **L2.** `sleep` in Bash was blocked by the harness (row 277). A small wasted call.
- **L3.** The orchestrator queried `fleet.db` directly with `sqlite3 -readonly` (rows 474, 495) to find the gate names other tasks used and a task's state. This suggests the MCP lacks a query for those. Read-only, so no rule break.
- **L4.** A builder ran the real install script on the owner's Mac (row 324). AUDIT.md item 12 already covers this.

## 1. Did right (keep)

- **Merged tree checked against the gated tree.**
  - Row 227 found a difference.
  - Rows 231 to 233 found that another session's merge had moved main.
  - Row 234 ran a gate on the merged main.
  - Row 236 found that main did not compile.
  - Rows 238 to 242 fixed it and merged, and row 243 confirmed the result.
  - Rows 576 to 578 used tree-hash equality to skip a redundant gate.
- **Delta re-reviews with previous findings.** Rows 154, 222, 345, 353, 416 and 544.
- **Review rounds capped at three, and the cap said so in the brief.** Rows 349, 353 and 557.
- **Owner decisions recorded in the same turn.** Rows 197, 306, 401, 471 and 630. Row 197 also records how an unanswered spec question was interpreted.
- **`accept_partial` always given with a concrete reason.** Rows 102 to 103, 230, 245 and 582 to 587.
- **fleet.db handled safely.** The orchestrator ran an integrity check on a scratch copy, left the live file alone, reported three controller pids and asked the owner before any repair (rows 500 to 503).
- **Independent verification of builder output.** A headless browser probe of the mock (rows 137 to 143), the agent audit log as evidence (rows 97 and 100), a real-launchd check after merge (rows 366 to 368), and measurement before a spec (row 390).
- **Recovery from a stuck task.** It was found on an offline node and re-pinned to master (rows 116 to 121).
- **A secret and team-id scan before merging,** with redacted output (rows 225, 269 and 603).
- **Budget-aware routing.** Codex reviewed the DeepSeek build (row 136), and Fable stood in when Codex hit its soft budget (row 523).
- **The orchestrator used an accident as evidence and corrected its own wrong root cause.** Rows 329 to 342 replaced the "Cause found" claim at row 291.

## 2. To improve: orchestrator

The rule-level problems are H1, H2, H3, M2, M4 and M7, plus L1 and L2. They come down to five behaviours:

- **Owner questions.** All 23 owner messages after the first were single-button replies or short approvals ("Yes, diagnose", "Approve, build"). This matches AUDIT.md item 1.
- **Caps.** The cap reason was named only once ("capped"). At row 91 it was misread as a turn cap.
- **fleet.db corruption.** Handling was good: a 58-minute outage (rows 502 to 504), with the resume correctly checked against the branch (row 507).
- **Tool refusals.** These were handled by resending. The same refusal recurred because rules were re-derived after a compaction (M5).
- **Wrong assumptions later corrected.** These were the autostart root cause (rows 291 to 329) and the "8-turn cap" (row 91).

## 3. To improve: controller software

The cause of each item in code is **NOT REVIEWED** unless noted.

1. **Continuations drop scope** (rows 488, 529 and 550). Per AUDIT.md, `task_run.py:404-408` clips the prompt to 1,500 chars. Not re-checked.
2. **`wait_tasks` aborted by the client idle timeout** (row 111). Cause UNVERIFIED.
3. **`update_plan_item` and `put_plan` probably return the whole plan** (rows 623 and 632). Cause UNVERIFIED in `master/mcp/server.py`.
4. **A task queued on an offline node** (row 117). Per AUDIT.md, `task_admission.py:658-665`. Not re-checked.
5. **Spawn validation friction** (M5): no schema or valid values are returned on refusal. Cause UNVERIFIED.
6. **Gate tasks blocked, then auto-approved** (rows 423 and 426). Per AUDIT.md, `task_run.py:349-350`. Not re-checked.
7. **fleet.db malformed with three `controller.py` processes running** (row 503). Cause UNVERIFIED; no single-instance lock (AUDIT.md item 4).
8. **A lead possibly started against an item stored `open`** while awaiting the owner (H2). Leader item-choice code was not read; UNVERIFIED.
9. **Cleanup that could not delete a branch:** not seen in rows 1 to 640. NOT REVIEWED.
10. **Review turn caps:** see M6. The "8-turn" label is likely wrong (per AUDIT.md).

## 4. Outside research

**NOT REVIEWED: web research not done** (the audit was stopped before this step; no tool was refused). No sources, so no items.

## 5. Ranked recommendations

| # | Change | Evidence | Effect | Size | In AUDIT.md? |
|---|---|---|---|---|---|
| 1 | Enforce one work item per chat: after `put_plan` or `update_plan_item` closes an item, the hook says "start fresh" | H1; rows 163, 246, 381, 440, 621 | Largest share of the 99.8 M cache-read | Rule now; hook small | Yes (item 6) |
| 2 | `put_plan` and `update_plan_item` return only the changed item plus its revision; full plan on request | M1; rows 621 to 623, 631 to 632 | About 27 KB less per plan write; fewer compactions | Small code (cause UNVERIFIED) | No |
| 3 | Refuse `open` on an item whose next step names the owner, or warn; skill line: "awaiting OK = blocked" | H2; rows 300, 394, 465 | Prevents paid leads on waiting items | Rule now; small validation | No |
| 4 | Never call a tool that blocks on a human prompt during a work turn; put manual checks in the wrap-up ask | H3; rows 614 to 615 | Avoids multi-hour dead turns | Rule change | No |
| 5 | Lossless continuations (carry the `message_task` text and brief file); name the cap reason in status | M6; rows 481, 488, 529, 550 | Fewer handoffs and lost scope | Small code | Yes (item 3) |
| 6 | `wait_tasks` sends MCP progress notifications, or caps `timeout_seconds` below the client idle limit | M3; row 111 | No 30-minute aborted waits | Small code (UNVERIFIED) | No |
| 7 | Single controller instance lock, plus `PRAGMA integrity_check` on start | Row 503 | Avoids repeat of the 58-minute outage | Small code | Yes (item 4) |
| 8 | Spawn refusals return valid values; fix the CLAUDE.md gate wording | M5; rows 71, 122, 210, 356, 544 | Fewer resent briefs | Doc cheap; tool small | Yes (item 10) |
| 9 | Briefs and device recipes saved to files referenced from the plan; no transcript mining | M4; rows 28, 119, 259, 266 | Faster recovery after compaction | Rule change | No |
| 10 | Merge as a fleet task that checks gated tree equals merged tree, gating merged main when they differ | M7, good practice at rows 227 to 243 and 576 | Rule compliance; makes a good habit automatic | Spec needed | Partly (item 7) |
| 11 | Cut turn overhead: fewer `update_plan` ticks, one `ToolSearch` loading all fleet tools, claude-mem notice once | M2 | Fewer turns per item | Rule and hook | Partly (item 13) |
| 12 | Add an MCP query for past task gates, kinds and state, so the orchestrator does not open `fleet.db` | L3; rows 474, 495 | Safer; fewer Bash calls | Small code | No |

## Agreement with AUDIT.md

- **Agree:** items 1, 3, 4, 5, 6, 10, 12 and 13, and root causes 3, 4, 6 and 10, as seen in this session.
- **Add:** H2, H3, M1, M3, M4, L1 and L3.
- **Disagree:** nothing found, but the code-level confirmation was not repeated.

## Not reviewed

- Code citations for every section 3 item.
- Web research (section 4).
- Timeline row 641 onward.
- Whether the lead `t-82e5e53c` targeted an `open` item waiting on the owner.
- Branch-cleanup failures.