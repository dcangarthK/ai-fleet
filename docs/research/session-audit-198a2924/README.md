# Session audit: orchestrator session 198a2924 (2026-12-05), input pack

Inputs for an audit of one orchestrator session ("tandem-app-context-recov", Claude Fable 5.2 in the desktop app)
that ran the Tandem audit and P0 track through the fleet on 2026-12-05. The question: what did the orchestrator and
the fleet controller do right, and what can be improved. Times in the files are UTC; SAST is UTC+2.

| File | What it is |
|---|---|
| `session-timeline.txt` | The whole session, one row per event: row number, time (UTC), kind, text. Kinds: `USER` (owner message, cut to 1,500 chars), `ASST` (orchestrator text, cut to 700), `TOOL` (tool call and input, cut to 400), `TOOL_ERR` (failed tool call), `BIG_RESULT` (a tool result over 20,000 chars), `COMPACT` (context compaction). E-mail addresses and credential-like values are redacted. |
| `session-stats.txt` | Counts from the session file: turns, compactions, cache-read and output tokens, tool calls by tool, tool errors. |
| `../tandem-day-audit-2026-12-05/fleet-tasks.txt`, `fleet-events.txt`, `tandem-git-log.txt` | Fleet tasks, events and tandem commits for the day up to 20:47 SAST. They cover both orchestrator sessions of that day; this audit is about `198a2924` only. |
| `../tandem-day-audit-2026-12-05/AUDIT.md` | The earlier day audit (both sessions, up to 20:46 SAST). Do not repeat it; say where this audit agrees, disagrees or adds. |

Not in the pack: tool results (only their size when large), and fleet events after 20:47 SAST. After that time the
session ran the round 3 review `t-d8e55e21` (Fable, APPROVE), a last fix turn on `t-a1675cc4`, the merge to tandem
main (`3d8cdb8`), the reinstall of the agent and the iPad app, and the handover; see the timeline from the last
`COMPACT` row on.

Measured facts:
- 05:31Z to 21:13Z. 782 assistant turns, 23 owner messages, 13 compactions, 99.8 M cache-read tokens, 0.71 M output
  tokens, 1.13 M characters of tool results.
- 29 `spawn_task`, 52 `wait_tasks`, 21 `message_task`, 29 `complete_task`, 70 task-list updates, 160 shell calls.
- The fleet code the findings should be checked against is this repo: `master/controller/` (controller, leader,
  budget, tasks), `master/mcp/server.py` (MCP tools), `nodes/runner.py` (runner, caps, gate), `CLAUDE.md` and
  `.claude/skills/fleet-batch/SKILL.md` (orchestrator rules).
