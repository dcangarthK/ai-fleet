# Tandem day audit, 2026-12-05: input pack

Inputs for the Fable audit of the 2026-12-05 Tandem work (app at `tandem/`, its own git repo with no remote).
All times SAST (UTC+2) unless a line says `Z` (UTC).

| File | What it is |
|---|---|
| `orchestrator-timeline.txt` | Both orchestrator sessions merged by time (UTC). Column 2 is the session: `198a2924` = audit / P0 track ("tandem-app-context-recov"), `a9db6289` = device / bug track. Rows: USER message, ASST text (cut to 700 chars), TOOL call (cut to 400), TOOL_ERR, NOTIF. Compaction summaries show as USER rows starting "This session is being continued". |
| `fleet-tasks.txt` | Every fleet task on the tandem repo created 2026-12-05 (SAST times, agent minutes, runs, turns, gate). |
| `fleet-events.txt` | Fleet events for those tasks, minus routine working/queued/starting/cleaned_up/auto_approved. |
| `tandem-git-log.txt` | tandem commits since 07:00 SAST. |

Measured facts (orchestrator figures from the session jsonl usage fields; may include the shared opening prefix):
- Orchestrator: two parallel sessions, 05:31Z to 18:46Z. `198a2924`: 311 assistant turns, 13 compactions, 40.2 M cache-read tokens. `a9db6289`: 351 turns, 12 compactions, 46.0 M cache-read tokens.
- Fleet: 44 tandem tasks. Spend by model: Fable 6 tasks $12.30; Opus 7 tasks $12.96; Sonnet 16 tasks $14.58; Haiku 3 tasks $0.02; DeepSeek 4 tasks $0.18; Codex (terra) 8 tasks, cost not recorded. Agent minutes: Sonnet 104, Opus 95, DeepSeek 32, Codex 30, Fable 14, Haiku 14.
- Events: 112 `task.unreachable`, 59 `task.resumed`, 29 `task.blocked`, 13 `task.capped`, 13 `task.accepted_partial`, 3 `task.continuation_failed`, 1 `task.continuation_limit`.
- fleet.db first failed at 16:17 SAST (timeline:777; owner reported recovery 17:15, timeline:796; an earlier draft of this README said 16:51, which was wrong). It was found malformed and recovered (backups `master/controller/fleet.db.malformed-2026-12-05`, `.recovered-`, `.pre-row-repair-`).
- The health/self-test part 1 build ran as a chain of 4 continuations (t-e9c37d7b to t-faa276c3, 15:50 to 17:41 SAST).
- `timeline-condensed.txt` (58 KB): the orchestrator timeline with rows clipped and runs of tool calls grouped. The first column is the line number in `orchestrator-timeline.txt`; read that file by line range for detail.
