---
id: fleet-task-brief
name: fleet-task-brief
version: 1
description: Use when writing or checking the brief for a fleet task (spawn_task prompt) - what a brief must contain, per-agent wording for Claude, Codex and DeepSeek, and the pre-spawn checks.
agents: [claude, codex]
risk: prompt-only
---
# Writing a fleet task brief

The brief is all a worker starts with. It has no memory of your session, cannot ask you a question mid-task,
and pays for everything it reads on every later turn. The full templates (build or fix, review, standards
table) are in `.claude/skills/fleet-batch/SKILL.md` under "Brief templates". This skill is the contract those
templates fill and the checks to run before you spawn.

## A brief has these parts, in this order

1. **Objective.** One sentence: what must be true when the task ends.
2. **Skill line** (when a topic skill applies and you could not attach it with `skills=[...]`):
   `Read <ai-fleet>/skills/<id>/SKILL.md first, then the reference file it names for your change.`
3. **Where.** Repo absolute path; that the worker is in its own worktree, or "Do not commit." for a repo where
   commits are forbidden.
4. **Files you may change.** An explicit list. For a read-only task: "Read-only: do not edit."
5. **Acceptance.** The test or observable behaviour that proves it. Tests first for a build.
6. **Gate.** The command the runner runs once after the task. "Do not run it yourself."
7. **Context.** File and line ranges that matter, one line each on why. "Do not go looking for more."
8. **Boundaries.** What not to touch; what to do at a missing input or an out-of-list file (stop and report
   blocked); a refused tool is never retried.
9. **Output format.** Plan in at most five lines before editing; end with Works, Failed, Next. For a review: a
   verdict line (APPROVE or CHANGES), then findings as HIGH, MED, LOW blocks with file:line evidence.
10. **Verify line.** "Check every claim against the code, the docs or logs; mark the rest unverified."

A brief built with `spawn_task(brief={goal, files_allowed, acceptance, context_refs, done_when, gate})` carries
parts 1, 4, 5, 6, 7; add the rest in `goal` or `done_when`.

## Wording per agent

| Agent | How it reads | So write |
|---|---|---|
| Claude (Sonnet, Haiku, Opus) | Follows the instruction literally and explores when the task is open-ended | The reason behind a rule in a few words; an explicit stop condition; an explicit file list. Plain statements, no capitals for emphasis. |
| Codex (`gpt-5.6-terra`) | Works through the brief step by step and reads `AGENTS.md` from the repo root down | Numbered steps, exact commands and paths, the expected output shape. Name `model` and `effort` on the spawn. Read-only reviews say so in the first line. |
| DeepSeek (`opencode`) | Receives fleet instructions and the brief only; its native skill tool is denied; 20 minutes per task | One bounded change, every file named, the exact acceptance command, no open questions, no "investigate". Paste the facts it needs (or the map result) into the brief instead of pointing at a large file. Split a large spec into several tasks. |
| Local models (`ollama`) | One-shot answer, no tools, no file access | Everything inline in the prompt; ask for one answer in one format. |

## Pre-spawn checks

- [ ] One objective. If the brief says "and also", it is two tasks or a chain inside one task: decide which.
- [ ] `kind` named, and the model is allowed that kind (budget rules refuse otherwise).
- [ ] The file list is explicit, and no other running task writes the same files.
- [ ] Acceptance is something a command or a diff can show.
- [ ] The work fits one session: named files and ranges, not "read the repo". Long read-and-write work is
      `kind="build"` with "write results to <file>, commit after each section".
- [ ] Writers have `worktree=true`. `worktree=false` only for read-only or test runs, with "Do not commit."
- [ ] No secret, key, `.env` content or customer data in the prompt. No generated files, lockfiles or result
      JSON pasted in. Prompt under about 60 KB.
- [ ] The diff or the worktree path, not both.
- [ ] No token, turn or cost numbers in the brief (the controller enforces caps; a number makes the worker
      ration work). Lower `effort` instead.
- [ ] A review names the builder's model nowhere as reviewer; reviewer differs from builder.
- [ ] A re-review carries only the fix delta and the previous findings.
- [ ] Standards files named by absolute path only when the always-on `synthesis-standards` summary is not
      enough for this change.

## Extra lines for a Lombard task

Add these to any brief that touches `~/lombard`:

```
This task touches the Lombard checkouts. Do not commit, push, pull, switch branch or create a worktree in any
repo under ~/lombard; edit only the files listed; never open credential or data files (see lombard-guard).
Read <ai-fleet>/skills/lombard-<topic>/SKILL.md first. Say which branch each checkout was on.
If the checkout contradicts the skill, trust the checkout and report the mismatch.
```

A task that writes Lombard files is spawned with `worktree=true` and the line "Do not commit." (repo rule,
`CLAUDE.md`, incident 2026-12-03). Never pair a writer with `worktree=false`. The owner takes the change from
the task's diff and commits it himself.

## After the task

Judge the diff and the gate result, not the worker's summary. A missing "Failed" or "unverified" list on a
large change is a reason to look closer, not a sign that all is well.
