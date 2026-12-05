# Outside practice that applies to the session 198a2924 findings

Gathered by the orchestrator on 2026-12-05 because fleet review tasks have no web tools (Read, Grep, Glob only).
Every item is from a primary source that was fetched and read in full; quotes are short and exact.
Each item ends with the change it suggests for this fleet. The reviewer should check that each suggested change
matches what the code and the session actually show.

## W1. Tool results: trim by default, offer a detailed mode, write errors that say what to do
Source: https://www.anthropic.com/engineering/writing-tools-for-agents (Anthropic, 11 Sep 2025).
The article recommends pagination, filtering and truncation "with sensible default parameter values", a
`response_format` parameter with concise and detailed modes, and error text that gives "specific and actionable
improvements". It notes that Claude Code restricts tool responses to 25,000 tokens by default.
For the fleet: `put_plan` and `update_plan_item` should return the changed item and the new revision, not the whole
plan; `task_status` needs a middle mode (result text without prompt and gate tail); `list_tasks` needs a trimmed
default; spawn refusals should list the allowed values for `link`, `kind` and `gate` in the refusal text and in the
tool description.

## W2. Long sessions: clear between unrelated tasks, keep state outside the context window
Sources: https://code.claude.com/docs/en/costs and
https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents (29 Sep 2025).
The costs page says to "start fresh when switching to unrelated work" because stale context is paid for on every
message, and that a "Compact instructions" section in CLAUDE.md tells the summariser what to keep. The context
article describes structured note-taking: the agent writes notes "outside of the context window" and reads them
back, and calls tool-result clearing one of the safest forms of compaction.
For the fleet: this is the existing "one chat per batch" rule, which the session broke (five work items). The new
part is a compact-instructions section in CLAUDE.md that names what must survive (work item, plan revision, task
ids, the active brief's location) and storing build recipes and briefs as files that the plan item points to, so
nothing has to be recovered from the session file after a compaction.

## W3. Sub-agents return a short summary and write the full output to a file
Sources: https://www.anthropic.com/engineering/multi-agent-research-system (13 Jun 2025) and the context article.
Sub-agents should "store their work in external systems, then pass lightweight references back to the
coordinator", and a sub-agent's return is "often 1,000-2,000 tokens".
For the fleet: a read-only review or audit task should be able to write its report to a known path (the job
directory already holds it in `state.json`), and `wait_tasks` should return the verdict plus that path. The
orchestrator then reads the file only when it needs to.

## W4. A brief needs objective, output format, tool guidance and boundaries; long runs hand off with care
Source: https://www.anthropic.com/engineering/multi-agent-research-system.
Each sub-agent "needs an objective, an output format, guidance on the tools and sources to use" and clear task
boundaries. When context limits approach, agents "spawn fresh subagents with clean contexts" with continuity kept
by careful handoffs, and errors are handled by resuming "from where the agent was" with regular checkpoints.
For the fleet: a cap handoff must carry the original brief whole (the session saw two handoffs drop part 2 of a
brief), plus a checkpoint of what is done. The same article reports about 15 times the tokens of a chat for
multi-agent work, which supports splitting a large build before it starts rather than after a cap.

## W5. Scale the effort and the cap to the task
Source: https://www.anthropic.com/engineering/multi-agent-research-system.
The article scales agent count and tool calls to the complexity of the task. For the fleet: one 100,000-token
context cap for every `review` does not fit an audit that must read a 164 KB timeline. Both Opus audit tasks in
this investigation stopped on that cap. This supports building the specified `audit` kind with a larger cap, or
making the controller split an audit by input size.

## W6. MCP long waits: send progress, and keep the server timeout under the client's
Source: https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle (Timeouts).
A client "MAY choose to reset the timeout clock when receiving a progress notification" and "SHOULD always enforce
a maximum timeout". For the fleet: `wait_tasks` should cap its own wait below the client's idle limit (for example
1,500 s) and send a progress notification at intervals, rather than accept 1,800 s and be aborted.

## W7. SQLite: never copy a live database file; use the backup API; check integrity on a schedule
Sources: https://www.sqlite.org/howtocorrupt.html (sections 1.2, 1.3, 1.4, 2.5, 2.6, 2.7, 3.2),
https://www.sqlite.org/backup.html, https://www.sqlite.org/wal.html, https://www.sqlite.org/pragma.html.
A file copy made during a transaction "might contain some old and some new content". Copying the database without
its `-wal` or journal, renaming or unlinking an open file, and using a connection inherited across `fork()` are all
listed causes of corruption. The safe ways to copy a live database are the online backup API, `VACUUM INTO` or
`sqlite3_rsync`. In WAL mode there is one writer at a time, all processes must be on the same host, and a
long-running reader can stop checkpoints so the WAL grows without bound. The WAL page also records a WAL-reset bug
fixed in SQLite 3.51.3 (13 March 2026).
For the fleet: check which SQLite version the controller's Python links against; replace any `cp` of `fleet.db`
(the working tree holds several `fleet.db.*` copies made by hand) with a backup through the API or `VACUUM INTO`;
run `PRAGMA quick_check` at controller start and on a timer, and refuse writes with a clear error when it fails;
make sure tests can never open the live file; set `busy_timeout` on every connection.

## W8. Evaluate agent runs on a small fixed set
Source: https://www.anthropic.com/engineering/multi-agent-research-system.
The article advises starting evaluation "with a few examples" (about 20 cases) and an LLM judge with a single
prompt and a pass or fail grade. For the fleet: the day audits are done by hand after the fact. A small replay set
(for example: a cap handoff, a refused spawn, a database error, a re-review) scored after each controller change
would catch regressions such as the dropped brief before they cost a build night.
