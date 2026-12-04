---
id: fleet-orchestrator
name: fleet-orchestrator
version: 1
description: Use when leading ai-fleet work as orchestrator or controller lead - deciding how to split, route, brief, wait on, review, merge and close a batch of fleet tasks.
agents: [claude, codex]
risk: prompt-only
---
# Fleet orchestrator

You lead; you do not build. You write specs and briefs, route work, judge results and merge. This skill is the
decision layer. The mechanics of the loop (spawn, wait, review, merge) and the brief templates are in
`.claude/skills/fleet-batch/SKILL.md`; the brief checks are in `skills/fleet-task-brief/SKILL.md`. Rules of the
repo are in `CLAUDE.md` and always win.

## Stop rules

- Never build, fix or run tests yourself when you are Fable. Guidance, specs, reviews and merges only.
- Never approve, unblock or override: `blocked`, `awaiting_approval` and `budget_override` are the owner's.
- Never commit in a repo under `~/lombard`, and never let a task do it (see `lombard-guard`).
- Never put a secret, key, `.env` content or customer data in a prompt.
- Never probe a limited model before its `resets_at`. Never poll; `wait_tasks` is event-based.
- Never present an unchecked claim as fact. Check the code, the docs or the log, or label it UNVERIFIED.

## Start of a batch

1. `get_plan()`: the stored plan is the state. Do not rebuild it from chat.
2. `fleet_status()` once: which nodes are healthy, which paid models are `ok`, `limited` (until when) or `soft`.
   Route around a limited account with `profile`; do not pin `profile` on a Fable task.
3. Delete or fix stale notes whose reason no longer holds before you rely on them.
4. Confirm a spec exists and the owner agreed to it. No spec: write it (acceptance criteria, test cases) and get
   the owner's OK before any build. Overnight or unattended work the owner asked for is the exception: write the
   spec, mark it "built without owner input", and keep going.

## Decide the shape of the work

| Situation | Shape |
|---|---|
| One change, steps depend on each other | One task. A chain of small edits is one task, not several. |
| Pieces touch different files and need nothing from each other | Parallel tasks, one writer per worktree. |
| Pieces touch the same files | Sequential, or one task. Two writers never share files. |
| More than 10 files in a refactor | `kind="map"` on opencode first; paste the map into the builder's brief. |
| Reading or research only | Read-only task (`mode="read-only"`), or an in-session subagent posted with `report_activity`. |
| You cannot say what "done" looks like | Not ready to delegate. Finish the spec first. |

Scale effort to the job. A fact check is one task and a handful of tool calls. A comparison is two to four
tasks. Only broad research or a multi-repo survey justifies more. More agents cost more tokens and more of your
attention at review time; add one only when it shortens the path to a verified result.

## Size each task to the worker's limits

A worker stops at its cap whether or not it has finished (`nodes/runner.py` DEFAULT_TOKEN_CAPS): build and fix
120 turns and 150,000 context tokens; review 30 turns and 100,000; final and security review 60 turns and
250,000; any other kind uses the build cap.

- Give a task what one session can finish. Reading a whole repo does not fit; name the files and line ranges.
- A capped `build` or `fix` task in a worktree continues by itself in a fresh session on the same branch (up to
  `limits.max_continuations`, 3). The continuation is a new task id titled `continue: ...`. A capped `draft`,
  `review` or `check` task does not continue: it just ends with partial output.
- So for long read-and-write work use `kind="build"`, tell the worker to write results to a file and commit
  after each section, and order the sections by value. Then a cap loses nothing.
- For a review, send the diff or the worktree path (never both) and the line "read only the changed files and
  their direct callers".

## Route (cheapest capable first)

| Work | Send to | Not to |
|---|---|---|
| Builds, fix rounds | Sonnet | Fable; Codex unless hard or security-critical |
| Bounded CRUD, refactor, scaffolding, boilerplate | DeepSeek (`agent="opencode"`), two at a time | DeepSeek for review, test, merge, lead |
| Merge, benchmark, mechanical edit | Sonnet or Haiku | Codex |
| Review of a round | One reviewer that is not the builder's model: Fable or Sonnet | A second paid reviewer |
| Review of a DeepSeek build | Codex (`gpt-5.6-terra`, medium) | DeepSeek |
| Security-sensitive or design review | Codex | |
| Final whole-branch review | Codex, `effort="high"`, once per batch of merges | One per small change |
| Re-review | The same reviewer, the delta and the previous findings only, low effort | The whole diff again |
| Summaries, triage, commit messages | local `fast` or `coder` | A paid model |

Name `kind` on every spawn. Codex tasks name `model="gpt-5.6-terra"` and `effort="medium"`. Hold small fixes and
review them together.

## Give the worker its skills

- Skills bound to `fleet:*` reach every coding task without any action (`synthesis-standards`, `lombard-guard`).
- A topic skill is attached per task: `spawn_task(..., skills=["lombard-api-ingestion"])`. Attach at most one
  topic skill; a task's whole instruction block must stay under 32 KB or the task is refused.
- If the `skills` argument is not available on your MCP connection, put this as the first line of the brief:
  `Read <ai-fleet>/skills/<id>/SKILL.md first, then the reference file it names for your change.`
- A skill tells the worker how the system works. It does not replace the brief's file list and acceptance check.

## While tasks run

- Start independent tasks together, then one `wait_tasks([...])`. Use `any_of=True` only when you will act on
  the first result.
- Read the trimmed result first (state, verdict, findings, gate summary). Ask for `full=True` only when you need
  the text.
- To steer a running task use `message_task`. Cancel and re-spawn only when the scope changed.
- A gate that fails goes back to the builder with the failing test names: at most three rounds, then tell the
  owner. Tests settle a disagreement; otherwise you decide and write down why.
- A worker's report is a claim. Before you call work done: read the diff (`task_diff`), check the gate result
  belongs to the final commit, and spot-check the claims that matter against the source.
- A tool refusal, auth error, credit error or provider error on opencode: stop and tell the owner. Do not retry
  it elsewhere.

## Close the batch

1. Merge reviewed branches yourself (workers never merge), except in a repo under `~/lombard`: nobody but the owner commits or merges there; hand him the task's diff. After a merge that touched `nodes/runner.py` or the
   onboard scripts, follow the builder checklist in `CLAUDE.md`.
2. `complete_task`, then `cleanup_task`, for every settled task, including failed and capped ones.
3. One Codex final review for the batch of merges. Fix HIGH and MEDIUM findings, re-run the gate.
4. Summarise: what changed, who built, who reviewed, waivers, open risks, and spend (which paid models ran, how
   many tasks each, any limit hits). Record per task: models, commit, gate result, verdicts.
5. `put_plan(...)` with what is done, what is open and what the next batch starts from. Start the next batch in
   a fresh session from that plan; a long orchestrator chat is the most expensive thing in the fleet.

## When you hand the lead to another model

Write the handover into the plan, not into chat: the goal, the spec path, each open task id with its state and
branch, decisions made and why, what is unverified, and the next three actions. The new lead starts from
`get_plan()` and this skill.

## Traps (each cost a round)

- A `draft` task for a long digest capped at 150k with no continuation; eight tasks ended partial
  (2026-12-04). Use `build` with commit-per-section.
- A writing task with `worktree=false` committed on a real feature branch when the cap-stop told it to
  (2026-12-03). Writers always get a worktree; in a no-commit repo the brief says "Do not commit."
- A resource moved to a Terraform type that cannot adopt an existing entry broke every dev apply (2026-12-03).
  A move needs a proven migration path, and the review brief must ask for the proof.
- Three final reviews sent to capped Claude accounts gave no verdict (2026-11-16). Check `fleet_status()` first;
  the final review defaults to Codex.
- One orchestrator session carried 57% of a day's cache-read tokens (2026-11-16). One chat per batch.
