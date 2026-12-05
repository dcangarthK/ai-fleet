**Verdict: APPROVE.** No HIGH finding is wrong. The audit is sound enough to act on, with corrections to H3's times, M7's rule reading and one false claim in its section 2. I was stopped at a cap before finishing, so some checks are marked UNVERIFIED or NOT REVIEWED.

## Findings

**HIGH**

- **H-A. H2 is worse than the audit says: something else rewrote the waiting item at least 14 times.**
  - `tandem-health-selftest` was created `open` at row 465 (revision 1), "Awaiting owner OK; do not build before it".
  - The owner answered 2 h 45 min later (row 468), well past the leader's 30-minute quiet window (`master/controller/leader.py:291`).
  - Row 475 already passes `revision: 2`, and row 621 passes `revision: 18`. This chat wrote that item three times in all before row 621 (rows 465, 475, 621).
  - Item revisions only change in `put_plan`, `update_plan_item` and the `pending_review` path (`leader.py:224`, `:241`, `:448`).
  - A lead task `t-82e5e53c` existed at 14:17 (row 503). Whether the leader's leads made those writes is UNVERIFIED: fleet.db was not read.
  - `tandem-agent-autostart` shows no foreign writes (revisions 1, 2, 3 at rows 381, 394, 440); its owner waits were under four minutes.
- **H-B. The audit missed a finished item stored `open`.** Row 246 stores `tandem-deck-key-mapping` as `open` with "BUILT AND MERGED". No later plan write in this chat touches it (the twelve plan writes are rows 66, 163, 190, 246, 300, 381, 394, 440, 465, 475, 621, 631). It stays a leader candidate. I read only the first 160 characters of its next steps.
- **H-C. The leader does not count an orchestrator chat as "somebody working".** See section H. This is the code cause behind H2 and makes recommendation 3 the most urgent.

**MED**

- **M-A. The claim "all 23 owner messages after the first were single-button replies" is wrong.** About 12 of the 24 USER rows are button replies. Rows 26, 446 and 504 are free text, row 634 is a paste, three long rows are omitted free text, and rows 52 to 54 are `/model` command records.
- **M-B. M7 leaves out that the chat ran on Fable** (row 53; merge messages at rows 159, 242 and 419 carry a Fable co-author trailer). Rule 0 forbids Fable merging, building and testing, whatever the team table says. The pytest at row 419 and the builds at rows 263, 366, 601 and 606 are the same break.
- **M-C. The continuation does not pass `work_item`** (`task_run.py:411-418`). Whether admission inherits it from `replaces` is UNVERIFIED. If it does not, a continuation loses the item's contract and stops marking the item busy for the leader.
- **M-D. The "8-turn review cap" misread was also written into two `accept_partial` reasons** (rows 102, 103), so it is in fleet.db.
- **M-E. Audits spawned as `kind=review` get the diff-review caps.** Today's two Opus stops match those caps exactly (section F). The fix is a spawn rule, not code.

**LOW**

- H3's times are wrong: the call was at 16:21:18, not 16:18, and the gap is 4 h 44 min, not 4 h 47 min.
- The timeline ends at row 640; "row 641 onward" under "Not reviewed" is empty.
- M1's pairing of row 18 with the compaction at row 63 is weak (45 rows apart). Row 623 follows both an `update_plan_item` (621) and a Bash (622) in the same second.
- "Did right" cites row 544 as a delta re-review; it was refused and row 545 is the real one.
- `leader._brief` and `_lead_location` look up tasks whose id or parent equals the work-item name (`leader.py:419-420`, `:428`). For a text-named item that probably returns nothing, so a lead starts with an empty state brief. Behaviour UNVERIFIED.

**Recommendations: reorder and drop**

- Move 3 (`open` versus `blocked`) to first, and add the leader fix from section H. It is the only item where paid work may have run unasked.
- Keep 1 second.
- Move 2 and 6 up: both causes are now confirmed in code, and each is a few lines.
- Keep 5, and widen it: carry the root brief, the `message_task` texts and `work_item`.
- Keep 8, and add: refuse or warn on a build with no gate.
- Hold 10 until CLAUDE.md line 8 is reworded and the owner decides whether device installs are exempt.
- Split 11: `ToolSearch` reloads after compaction are harness behaviour, and recommendation 1 removes most of them. Keep only "fewer `update_plan` ticks".
- Drop 12: `list_tasks` exists (row 577) and runners report `gate_profiles` (`nodes/runner.py:5344`). Whether `fleet_status` shows them is UNVERIFIED.
- Add: spawn anything that is not a diff as `kind="audit"`, and do web research outside review-kind tasks.

## Part 1: behaviour

| Id | Audit's claim | Verdict | Rows read | Note |
|---|---|---|---|---|
| Counts | 782 turns, 13 compactions, 99.8 M, 128k per turn | CONFIRMED | stats | 99,776,935 / 782 = 127.6k; 24 `ToolSearch`, 70 `update_plan`, 15 `wrap_up` match |
| H1 | Five work items in one chat | CONFIRMED | 66, 163, 190, 246, 300, 381, 394, 440, 465, 621, 634-640, all COMPACT | Four plan items plus the audit setup; the 13 compaction rows match exactly. Row 246 "closes" as `open`, row 621 as `blocked` |
| H2 | Items stored `open` while awaiting owner | CONFIRMED | 190, 300, 301, 394, 396, 465, 466, 475, 503, 621 | Lead `t-82e5e53c` existed (503); its item is UNVERIFIED. See H-A |
| H3 | One blocked tool call, 4 h 47 min | CONFIRMED, times wrong | 608-618, 628, 633, USER rows | One call: no USER row between 504 and 628, and row 616 carries on in the same turn. The owner was also away. Tasks were closed first (582-587) |
| M1 | Seven results over 20k; plan writes return the whole plan | CONFIRMED | all BIG_RESULT, 214, 560, 621-623, 631-632 | Cause confirmed: both handlers return `plan_view()` (`leader.py:232`, `:248`); the MCP tool passes it through (`master/mcp/server.py:430-439`) |
| M2 | Setup re-paid after compactions | PARTLY | all `ToolSearch` rows | The 18 cited rows are real; 24 in total. No `ToolSearch` directly after compactions 257 and 462. Ten "claude-mem paused" matches; their row numbers were not read |
| M3 | `wait_tasks` 1800 s aborted | CONFIRMED | 83, 110, 111, 491, 494 | Cause confirmed: a blocking `httpx.get` with no progress (`server.py:632-638`), and the docstring allows 1800 s (`:629`), equal to the client limit. Rows 491 and 494: `r.json()` with no status check (`:641`) |
| M4 | Briefs recovered from the session file | CONFIRMED | 17, 28, 29, 119, 120, 259, 266, 267 | |
| M5 | Spawn refusals; one build with no gate | CONFIRMED | 71-73, 121-124, 129, 210-211, 356-357, 544-545 | Why `check` was refused is UNVERIFIED (`check` is a valid kind, `budget.py:19-20`). Brief sizes not checked |
| M6 | Caps and dropped scope; "8-turn" is a misread | CONFIRMED | 91, 102, 103, 481, 488, 529, 550 | See section F |
| M7 | Hand merges break the rule | CONFIRMED | 159, 225, 242, 263, 360, 366, 367, 419, 431, 575, 601-607 | See the rule reading below |
| L1 | `complete_task` twice | CONFIRMED | 363-365, 369-371 | |
| L2 | `sleep` blocked | CONFIRMED | 277 | |
| L3 | Direct `sqlite3 -readonly` | CONFIRMED | 474, 495 | |
| L4 | Builder ran the real script | CONFIRMED | 324 | |
| Right: tree check | Merged tree checked against gated tree | CONFIRMED | 227, 231-234, 236, 238, 242, 243, 576-578 | |
| Right: delta re-reviews | | CONFIRMED | 154, 222, 345, 353, 416, 544-545 | |
| Right: three rounds | | PARTLY | 349, 353, 557 | Row 557's text was cut before any cap wording |
| Right: decisions | Recorded in the same turn | CONFIRMED | 197, 306, 401, 471, 630 | Five calls, as in stats |
| Right: `accept_partial` | Always with a reason | CONFIRMED | 102, 103, 230, 245, 582-587 | Two reasons carry the wrong cap |
| Right: fleet.db | Scratch copy, asked first | CONFIRMED | 500-504, 507 | The 58-minute outage holds (14:17 to 15:15) |
| Right: verification | | CONFIRMED | 97, 100, 137, 143, 366-368, 390 | |
| Right: stuck task | | CONFIRMED | 116-121 | |
| Right: secret scan | | PARTLY | 225, 269, 603 | Redaction not visible in the part of row 269 I read |
| Right: routing | | CONFIRMED | 136, 523 | |
| Right: self-correction | | CONFIRMED | 291, 329, 342 | |

**M7 rule reading.** The strict reading holds.
- `CLAUDE.md:8` lists "merge" among the orchestrator's uses. That is a role description.
- `CLAUDE.md:39` says every merge is a fleet task.
- `CLAUDE.md:96` routes merges to Sonnet or Haiku.
- `CLAUDE.md:104` says merges and test runs go to the smaller models and Fable never does them.

Three specific rules outweigh one table cell, so the rules do not contradict in intent. Line 8 is loosely worded and should say "decides the merge". The device installs cannot run on a fleet node, as the audit says.

## F. Review caps, tools and the `audit` kind

**Finding.**
- The caps are per kind. `review` is 30 turns and 100,000 context; `audit` is 60 and 150,000.
- The context cap fires after a turn ends, which is how 103,534 passes 100,000.
- No 8-turn cap exists: `max_turns` is dropped.
- The `audit` kind is built, not only specified.
- No review kind can have web tools.
- Today's two Opus stops (103,534 against 100,000, and 30 turns) equal the `review` row, so those audits were almost certainly spawned as `kind=review`. UNVERIFIED: task records not read.

**Evidence.**
- Caps: `nodes/runner.py:96-110`, mirrored in `master/controller/tokens.py:20-30`.
- No turn cap: `master/controller/budget.py:89-91`, `:1341-1348`. `docs/SPEC-review-caps-2026-12-05.md:12` records the Tandem audits stopping on context.
- Audit kind: `budget.py:19-22`, `:44`, `:91` (45 minutes); `runner.py:94`; `server.py:517`. The spec asks the owner to add `audit` to Fable's stored rules (`docs/SPEC-review-caps-2026-12-05.md:54`); whether that was done is UNVERIFIED.
- Tools: `budget.py:31`; validation refuses anything else (`budget.py:340-341`); the runner filters again (`runner.py:2019-2024`) and passes `--tools` (`runner.py:3878-3879`).
- Other kinds: the build profile has no web tools (`nodes/worker/profile.py:19`), and a `network.agents: deny` policy disallows them (`runner.py:3887-3888`). Other profiles NOT REVIEWED.

**Smallest fix.** Spawn audits as `kind="audit"`, and have the skill text say so. Do web research in the orchestrator or in a separate task that writes a digest file. If the owner wants it in-task, add an owner-set option that lets `audit` alone carry `WebSearch` and `WebFetch`.

## G. Continuation prompt

**Finding.** The brief is not carried whole.
- The original prompt is clipped to 1,500 characters, the handoff summary to 1,800, and the whole to 4,096 bytes.
- The source is the capped task's own prompt. A second continuation therefore clips a prompt that is already a continuation wrapper, and the original shrinks each generation.
- Text sent later with `message_task` is not in that field as far as I read (UNVERIFIED: `tasks.py:489` not read). That matches the session: part 2 went by `message_task` (row 483), the task capped, and the successor lacked it (rows 487-489).
- `work_item` is not passed (M-C).

**Evidence.** `master/controller/task_run.py:404-408`, `:411-418`; `master/controller/task_state.py:36`; `master/controller/task_admission.py:470-471` (refuses a larger continuation prompt).

**Smallest fix.** Walk the `replaces` chain to the root task and use its prompt unclipped, plus every `message_task` text in order. Or store the brief once and give the continuation a path to read. Pass `work_item`. Raise or drop the 4 KB limit for the brief part.

## H. Leader item choice

**Finding.**
- The leader takes the first item whose status is `open` and that has next steps, skipping items "worked by others".
- "Worked" means a non-lead fleet task on that `work_item` that is active, or was created or ended in the last 30 minutes.
- Nothing else counts: not the chat, not `report_activity`, not a recent plan write or decision. No match for `report_activity` in `leader.py`.
- So an `open` item waiting on the owner, with no task for 30 minutes, gets a paid lead.

**Evidence.** `master/controller/leader.py:20`, `:291`, `:297-308`, `:311-315`, `:510-512`.

**Smallest fix.** In `_items_worked_by_others`, also treat an item as busy when its `updated_at` or latest decision falls inside the quiet window. Because owner waits outlast any window, also have `put_plan` warn when an `open` item's first next step names the owner. Keep the `blocked` rule in the skill.

## E. Gate refusal

**Finding.**
- A gate is a named profile on the node. The controller's refusal reads "gate profile X not on this node"; the runner's reads "unknown gate profile X; raw gate commands are disabled on this node". Neither lists the valid names, although the runner reports them.
- The `spawn_task` description says only "gate: test profile name, e.g. 'pytest'", and `CLAUDE.md:23` says `gate="<test cmd>"`, which invites the mistake at row 122.
- `link` values are not in the description; the refusal does list them. `kind` values are listed in full.
- Nothing I read stops a build with no gate (row 124 was accepted); UNVERIFIED beyond that row.

**Evidence.**
- `master/controller/task_nodes.py:133`, `:302-304`; `nodes/runner.py:1777-1792`, `:5344-5345`.
- `master/mcp/server.py:517-519`, `:523-524`; `master/controller/lineage.py:12`; `master/controller/task_admission.py:509-510`.

**Smallest fix.**
- Add the node's profiles to the refusal text.
- List the `link` values in the description and say gate names come from the node.
- Correct `CLAUDE.md:23`.
- Refuse a `build` or `fix` with no gate unless a reason is given.

## Not reviewed

- AUDIT.md and the audit's agreement list.
- The audit's section 3 items 4, 6, 7 and 9.
- `tasks.py` `message()`.
- fleet.db records for `t-82e5e53c` and today's Opus tasks.
- Worker profiles other than build and review.

No tool was refused. No tests were run; this was a read-only review.