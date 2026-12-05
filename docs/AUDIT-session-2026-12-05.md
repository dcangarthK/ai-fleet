# Session audit: 2026-12-05

Date: 2026-12-06. Plan item `session-audit-2026-12-05`. Audit: Opus t-be4a3fca. Reviews: Fable t-9ec9b171
(F1-F8) and t-38b8e322 (F9-F16, rules, spend, web). Written by Codex t-1ee439d5 from those results, the web
notes and the orchestrator notes; checked by the orchestrator (Fable) against the reviews. The scratchpad inputs
are not kept; the audit and review texts are in their task rows.

## 1. Summary

**Verdict: CHANGES.** This merges the Opus digest audit, two Fable checks against code and live evidence, and
the orchestrator's corrections. The five things that matter most are:

- The leader made 1,642 spare-account limit-failure leads, with no rate breaker (F1).
- The leader can still choose work another session or the owner is handling; M1--M3 are not proven live (F2).
- `fleet.db` was corrupted and work remains only on a nearly full, unpushed disk (F3, F15).
- The controller stopped with work owed and no automatic resumption, missing both deadlines (F4).
- MCP/task state is stale or incomplete, so merged work remains failed, capped, or blocked (F10).

## 2. How this was done

Opus audited a session digest. Its task and commit facts were digest-derived, not checked against API or git.
The evidence pack used by Fable was from the running controller and git; its `ev:` and `spec:` references are
retained below. Fable A checked F1--F8 and Fable B checked F9--F16, rules, spend, and web notes. The
orchestrator then corrected both reviews where stated. Web research was done in chat from search summaries;
the pages were not opened in full, so their wording is unverified. The audit's unsourced section 7 is omitted.

## 3. What the controller and orchestrator did right

| Item | Assessment |
|---|---|
| Specs existed for 4c48a8b, 147d711, and 726165c. | Supported by evidence (B `ev:68, 18, 15`). Owner approvals and the SPEC-fable-account commit are claim only. |
| The lead-loop fix was merged; the rate fell from 416/h to 6/h after 13:32. | Supported by evidence (B `ev:16-17, 147`). The `parse_reset` proof is claim only. |
| A review finding on adopted handoff leads was fixed in ec72480. | Supported by evidence: t-5b2cea15 done, ec72480, and merge (B `ev:178, 13, 12`). Re-approval is claim only. |
| The controller stopped safely on database corruption and avoided a duplicate paid spawn after ReadTimeout. | Claim only. |
| Blocked tasks were not approved. | Supported insofar as rows remain blocked or denied (B `ev:181-184, 188`). |
| Flakes were fixed and t-08c87e9c completed. | Supported by evidence (B `ev:21-26, 172`). The count of six is claim only. |

## 4. Findings

### Corrected findings

| ID | Severity | Corrected statement | Proof | Fixed? |
|---|---|---|---|---|
| F1 | HIGH | **1,642**, not about 1,550, spare Opus limit failures. The main run was 1,605 from about 08:00--13:32 on 12-05; a 38-lead precursor occurred at 07h on 12-04. Peak was one per 8.7 s; average about 12 s, not 6--10 s. | `lineage.py:126-165`; `leader.py:396-404, 560-563, 598-604`; B `ev:139`; A live evidence. | Partly. Dated reset and 15-minute backoff are live. No breaker; limited failures are outside M3 (`leader.py:349-351`). |
| F2 | HIGH | The audit's “Fixed? Yes” is wrong. Fleet-account leads were **20 for $8.83** (15 Opus, $7.84; five Sonnet, $0.99), not $1.94 for seven. Only t-3d243e7b post-dated 1da7c32; M1 probably missed its live session. | `leader.py:305-307, 328-351, 505, 538, 574-590`; 132/196 tasks lack `work_item`; A live evidence. | No. A leader is still armed; `not_before` is not read by `leader.py:503-595`. Two processes and create-then-record failure remain possible. |
| F3 | HIGH | DB corruption is confirmed. Cause remains **UNVERIFIED**: 10 GiB was free, so full disk is not proven; I/O errors also fit a file-level cause or DB/WAL swap under a live controller. The audit missed `timeout=10`. | `store.py:168, 173`; no `synchronous`, `fullfsync`, checkpoint, integrity check, backup, or lock; `disk_guard.py` missing. | No. Do not assume adding `synchronous` helps: stock SQLite may already default to FULL. |
| F4 | HIGH | The usage limit stopped work owed; no task was created 01:43--05:56 SAST on 12-04 and work resumed one minute after the 05:55 rebuke. 9a2269d was at 08:29, not about 08:40. | Digest; A live evidence. | Rule exists, but text-only enforcement is unverified. Both deadlines were missed. |
| F5 | MED | Runner fix R settled t-9253c333, but at least 13 merged branches remain cancelled, failed, or capped. The audit's offline-laptop claim is **UNVERIFIED**. | A evidence: t-e66d5a9e, t-64dcc19c, t-7e4c3bb4, t-c6859a81, t-7e62c372. | Partly. Runner restart result is supported; task-state debt remains. |
| F6 | MED | The audit's hands-on orchestrator build/test claim is digest-only and unsupported by the evidence file; 17f850b is absent. The suggested “36 merges/2 merge tasks” breach is withdrawn: the notes say the owner's standing rule has the orchestrator merge. This conflicts with the CLAUDE.md Sonnet/Haiku row. | Orchestrator notes; B `ev:263-290`. | Owner decision, not a finding. |
| F7 | MED | Outcome confirmed: seven of 12 opencode build/fix tasks are not done. The asserted shell-denial cause is **UNSUPPORTED**; shown reasons are `gate_failed`, `error`, or `cancelled`, never `denied`. | A evidence; merged gate-failed branches 1e69945, 714ba57, 403bb94. | No. Read refused commands in job events before changing `nodes/runner.py`. |
| F8 | MED | Missing hooks are confirmed. The audit's 29-compaction claim is digest-only and **UNSUPPORTED** by the evidence file; `fleet-batch/SKILL.md` exists in main. | A evidence; missing T6 hooks. | No. Cost is unmeasured. |
| F9 | MED | **Three**, not “four or more,” Fable reviews capped without verdict: t-366ff08e, t-b7fc35b1, t-a7fdb919; $6.49. No Fable audit rows exist. | B `ev:174, 223, 238, 263-290, 307`. | No. “Partly fixed” was overstated: post-cb4b0ab Opus audit t-be4a3fca and review t-4ceda050 also capped. |
| F10 | MED | Audit list was understated. Proven merged-but-not-done: t-abdcbc69, t-56ea8943, t-61c95e46, t-609b4a0d, t-8f34a786; omitted: t-7e62c372 and t-c6859a81. No merge is visible for t-65a2ba96, t-7eaa1c8d, t-e1a88eb6. | `master/mcp/server.py:509, 759-763`; B `ev:32-34, 53, 74, 88, 102, 232, 242, 249-250`. | No. Tools were stale because the chat was not restarted; it still spawned without `work_item` at 17:35. |
| F11 | MED | Confirmed weakly. No Codex `re_review` rows fit a refusal, but the relabel is digest-only. Alternatives existed: Fable ×4, Sonnet ×1, Opus ×1. | B `ev:263-290, 276, 284-285`; `SPEC-tandem-audit-fixes-2026-12-05.md:57-59`. | Rule already decided; owner decides who re-reviews Codex. |
| F12 | LOW | Unsupported: the alleged in-chat self-check leaves no evidence row. | B review. | Unverified. |
| F13 | LOW | Confirmed indirectly: zero `check` tasks exist across sessions. | B `ev:263-290`. | No. |
| F14 | LOW | Unsupported by evidence. T5.5 addresses stuck queues, not MCP idle timeout. | `SPEC-tandem-audit-fixes-2026-12-05.md:149-152`. | Workaround only: wait at most 900 s. |
| F15 | HIGH | **HIGH, not LOW.** 280 commits are unpushed; origin/main is at 11-25. The volume is 98% full with 10 GiB free, and logged 597 I/O errors. | B `ev:105-107, 119, 122`; `SPEC-tandem-audit-fixes-2026-12-05.md:18`. | No. “Owner-only rule” is unsupported by the CLAUDE.md text reviewed. |
| F16 | LOW | Confirmed as an existing owner item (spec); the underlying behaviour is digest-only. | `SPEC-tandem-audit-fixes-2026-12-05.md:191`. | No. |

### Findings the audit missed

- **HIGH:** the leader is still armed and can start a paid lead on an open item. `mcp-restart` appears to be an
  owner action stored open; whether listed items have next steps is **UNVERIFIED**.
- **HIGH:** no off-disk backup protects 280 unpushed commits. DB copies are on the same erroring disk.
- **MED:** lead creation is not atomic: `leader.py:574` creates before `:582` records. A record-write failure
  leaves a lead invisible to the active guard and M3.
- **MED:** 20 lead tasks and 155 total tasks sit in `review`, inflating needs-you.
- **MED:** controller reroute did not preserve review independence: interrupted Fable t-0974b050 was rerouted
  to Opus t-336ff957, the audit model, before cancellation. The reroute does not check independence.
- **MED:** a Lombard digest wave is absent: 17 Sonnet drafts began 00:50--00:57 on 12-04; six failed on the
  limit, ten capped, and Wave 1 U later failed. Attribution to this session is time-window only.
- **MED:** a joint integration gate preceded merges whose individual task rows remained `gate_failed`. Thus
  “every merge was gated” is true at integration level only; per-branch verification is **UNVERIFIED**.
- **MED:** the leader's current item is stored `blocked`; its status at 20:49 is **UNVERIFIED**.
- **LOW:** no lead task carries `work_item`; `review-caps-spec` and `mcp-restart` are stale open plan items.

The 12-04 07h 38-lead precursor is included in F1 and is not repeated here.

## 5. Rule compliance: corrections only

| Rule | Correction |
|---|---|
| `work_item` on every spawn | Broken more broadly: 132/196 tasks lack it (B `ev:308`). The stale-tool excuse fails after 08:36 and it was still absent at 23:14. |
| Draft model choice | Broken: 17 drafts ran on Sonnet where the rule says local or Haiku; ten capped (B `ev:268, 307`). |
| Fable never builds | No Fable build, fix, or test rows exist; F6 remains a digest claim, not evidence-backed. |
| One reviewer per round | Kept in letter, but each of three capped Fable reviews forced another paid review of the same round. |
| Codex/terra | Terra model is supported; effort is **UNVERIFIED**. |
| Final review by Codex | t-2f930b72 was Fable `final_review`; whether the owner named Fable is **UNVERIFIED**. |
| Report spend | Kept in form, but figures were low. |

## 6. Spend

Fable B scope: every ai-fleet orchestrator session since 12-03, excluding 76 other-repo tasks and orchestrator
chats. It is not this audit alone.

| Model or class | Tasks | Cost (USD) |
|---|---:|---:|
| Sonnet (including `sonnet`) | 101 | 59.93 |
| Fable | 22 | 41.93 |
| Opus | 17 | 26.83 |
| Codex | 31 | 0.00 (no reported dollars; estimate specced at `SPEC-tandem-audit-fixes-2026-12-05.md:88-91`) |
| DeepSeek | 15 | 0.45 |
| Haiku | 10 | 0.16 |
| **Non-lead total** | **196** | **129.30** |
| Leads | 1,665 | 9.06 |
| **Total** |  | **138.36** |

Fable was 32% of non-lead spend at about $1.91/task. No-result spend was $6.49 on capped Fable reviews and
$8.98 on capped drafts. This audit request itself spent: Opus audit t-be4a3fca $3.15 (capped, answer complete);
Fable t-0974b050 $2.97, t-9ec9b171 $1.46, t-38b8e322 $1.53; and cancelled Opus reroute t-336ff957 $1.19.
Limit hit: the `claude@master/fleet` account became limited until 2026-12-07 19:00 SAST and `claude/spare` was
already limited until 2026-12-07 09:00 SAST, so the Sonnet task queued to write this document (t-0bbbcbf6) never
started and was cancelled; Codex (`gpt-5.6-terra`, medium, t-1ee439d5) wrote it instead. Codex reports no dollar
cost.

## 7. Improvements from outside practice

These are search-result summaries, not full-page verification. “Verdict” is Fable B's assessment.

| # | Source | Candidate use | Verdict |
|---|---|---|---|
| W1 | [Anthropic: multi-agent research](https://www.anthropic.com/engineering/multi-agent-research-system) | Structured briefs and `brief=`; avoid duplicate leads. | Already covered. |
| W2 | [Anthropic: context engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents) | External state and smaller context. | Mostly covered; capped review still has no verdict. |
| W3 | [SQLite: corruption](https://sqlite.org/howtocorrupt.html) | Safe DB copying/recovery and single-instance lock. | Real gap. T3 lacks recovery procedure. |
| W4 | [SQLite: WAL](https://www.sqlite.org/wal.html) | WAL durability setting. | Weak fit until checked; live `synchronous` is unknown. |
| W5 | [SQLite: online backup](https://sqlite.org/backup.html) | Consistent `Connection.backup()` copy. | Already covered, but same-disk destination remains a gap. |
| W6 | [Litestream](https://litestream.io/how-it-works/) and [tips](https://litestream.io/tips/) | Off-disk DB replica pattern. | Real gap; Litestream itself is a weak fit. Use another volume or node. |
| W7 | [Temporal: durable AI](https://docs.temporal.io/ai) | Stored wake-up after reset or owner wait. | Real gap; Temporal itself is a weak fit. |
| W8 | [AWS retry limits](https://docs.aws.amazon.com/wellarchitected/latest/framework/rel_mitigate_interaction_failure_limit_retries.html) | Per-account capped retry, jitter, and circuit breaker. | Real gap; not specced. |
| W9 | [Google](https://testing.googleblog.com/), [Gradle](https://blog.gradle.org/how-we-handle-flaky-tests-in-gradle), and [Microsoft](https://devblogs.microsoft.com/engineering-at-microsoft/improving-developer-productivity-via-flaky-test-management/) on flakes | Measure/quarantine flake tests. | Real gap, but conflicts with “fix flaky tests”; owner decision. |
| W10 | [Kleppmann: distributed locking](https://martin.kleppmann.com/2016/02/08/how-to-do-distributed-locking.html) | Fencing ownership at merge. | Real gap in T6.3. |

Fable's top five: **W8; W6 as a pattern; W3; W7 as a pattern; W10.**

## 8. Recommended actions

1. **Owner -- F15/W6:** push main and free disk; add an off-disk backup target to T3.3 in
   `docs/SPEC-tandem-audit-fixes-2026-12-05.md`, then build it in `master/controller/store.py`. T3 is already
   in that spec.
2. **New spec, then F1/W8:** add a per-account create-rate breaker and alert in `master/controller/leader.py`.
3. **F2:** make leading opt-in per plan item, or treat a recently changed plan row as busy; owner-action items
   must be `blocked`. This needs a spec.
4. **F2:** pass `work_item` at `master/controller/leader.py:574`; make create-and-record atomic or cancel the
   new task on record failure.
5. **F3/W3:** build T3's `flock`, startup `quick_check`, and `backup()` to another volume; never swap DB files
   under a live controller. T3 is already in `docs/SPEC-tandem-audit-fixes-2026-12-05.md`.
6. **F10:** restart MCP, then use `accept_partial` on the corrected merged-but-not-done list. Add stale-tool
   restart guidance to `.claude/skills/fleet-batch/SKILL.md`.
7. **W3:** add a DB-copy/recovery runbook to `docs/HANDOVER.md` and ignore `fleet.db.*` in `.gitignore`.
8. **F7:** inspect job-event refusals before changing `nodes/runner.py` opencode policy.
9. **F9:** owner rejects Sonnet drafts and adds `audit` to Fable on the Budget page; budget default location is
   **UNVERIFIED**.
10. **W10:** change T6.3 in `docs/SPEC-tandem-audit-fixes-2026-12-05.md` so claims survive owner waits and are
    checked at merge in `.claude/hooks/orchestrator_guard.py`. T6 is already in that spec.
11. **F2:** observe M1/M2 live for 24 hours; halt the armed leader until owner-action and stale-open items are
    corrected.
12. **Review independence:** make controller reroute reject the model that authored the reviewed work.

## 9. Open owner decisions

- Resolve the standing “orchestrator merges” rule against CLAUDE.md's “Merges ... Sonnet (or Haiku)” row.
- Decide who performs a Codex re-review.
- Decide whether flake quarantine is acceptable despite weakening the merge guard.
- Decide the disposition of the 1,642 limited lead rows and stale open plan items.

## 10. Unverified

- Digest-only assertions: F12, F14, F16, F6 breach, owner approvals, review effort, 29 compactions, shell
  refusals, and 17f850b.
- Cause and timing of DB corruption; free space at corruption; same-second lead cause; and whether two controllers
  ran.
- Merges before the B log cut at `ev:104`, each task's spawning session, and whether M1/M2 hold live.
- `ACTIVE_STATUSES`, `tasks.ACTIVE`, `handoff.resources`, `parse_reset` after line 170, other `tick` callers,
  live `PRAGMA synchronous`, and W1--W10 full-page content.
