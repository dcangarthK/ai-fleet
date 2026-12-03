# Spec: fleet skills for Lombard work, Synthesis standards and the orchestrator

Status: built overnight 2026-12-04 without owner input, for the owner's morning review.
Evidence: `docs/research/lombard-skills/digests/*.md` (cited read-only digests of the Lombard checkouts).

## 1. Goal

A fleet agent that is handed a Lombard task starts from how the platform works today, not from a guess. Every
agent and model in the fleet follows the two Synthesis plugins' rules for dev work. The orchestrator has its own
skills for briefing, routing and closing a batch.

## 2. How each agent reads a skill (verified)

| Agent | Channel that works in a fleet task | Source |
|---|---|---|
| Any coding agent (claude, codex, opencode) | The controller appends each selected skill body to the task's effective instructions as `## skill: <id> v<n>`; the runner prepends them to the prompt inside `<fleet-instructions>` | `master/controller/skills.py` `snapshot`, `add_to_effective`; `nodes/runner.py:3805-3807` |
| Claude Code | Native skills: `~/.claude/skills/<name>/SKILL.md`, project `.claude/skills/`, plugin `skills/`. Only `name` + `description` are listed at start; the body loads when the skill is invoked | code.claude.com docs, skills page |
| Codex CLI | Native skills: `.agents/skills` from cwd up to the repo root, `~/.agents/skills`; front-matter `name` + `description` only; body loads when selected. `AGENTS.md` is concatenated root to cwd, 32 KiB cap | developers.openai.com Codex docs |
| OpenCode (DeepSeek) | Native skill tool is **denied** in the fleet (`skill.use` deny, `docs/OPENCODE.md:81`). Only the fleet-instructions channel reaches it | `docs/OPENCODE.md` |

Hard limits that shape the design:

- A fleet skill body is at most 24 KB (`skills.py` `validate`); its description at most 200 characters.
- A task's whole effective instructions (fleet layer plus every selected skill) is at most **32 KB**
  (`nodes/runner.py:3402-3404`). Skills over that make the runner refuse the job.
- `skills.py` `AGENTS = {"claude", "codex", "ollama"}`: a skill cannot list `opencode`, so **no skill reaches a
  DeepSeek task today**. Gap G1.
- The MCP `spawn_task` tool has no `skills` argument (`master/mcp/server.py:476-480`), although the controller's
  `TaskIn.skills` exists (`task_admission.py:49`). The orchestrator **cannot attach a skill to one task**. Gap G2.
- Whether `claude -p` and `codex exec` load native skills in headless runs is not stated in either vendor's docs.
  UNVERIFIED; the design does not depend on it.

## 3. Design

One canonical file per skill, `skills/<id>/SKILL.md`, serves all three readers:

```
---
id: lombard-api-ingestion          # fleet: must equal the directory name
name: lombard-api-ingestion        # Claude Code and Codex native loaders
version: 1
description: Use when ...          # one line, at most 200 characters, says when to use it
agents: [claude, codex, opencode]  # opencode once G1 is closed
risk: prompt-only
---
```

- **Body budget.** Always-on skills (bound `fleet:*`) total at most 10 KB (today about 9.6 KB: `synthesis-standards`
  5.9 KB, `lombard-guard` 3.7 KB). A topic skill is at most 12 KB, so the fleet layer, the always-on skills and one
  topic skill fit in 32 KB with room to spare. `tests/test_skills_repo.py` enforces both numbers.
- **Depth lives beside the skill.** `skills/<id>/references/*.md` carries the long material (file maps, config-key
  tables, the cited digest). The body names each reference file and says when to read it. References are one level
  deep, each with a table of contents when over 100 lines (Anthropic skill authoring best practices).
- **Native discovery in this repo.** `.claude/skills/<id>` and `.agents/skills/<id>` are symlinks to
  `skills/<id>`, so a Claude Code or Codex session started in ai-fleet finds the same files. A user-level install
  (`scripts/install-fleet-skills.sh`, not run by the fleet) links them into each Claude profile and
  `~/.agents/skills` so they are found in Lombard checkouts too. Nothing is written under `~/lombard`.
- **Body shape** (the same for every topic skill, written for the weakest reader):
  1. *Stop rules*: what never to do (golden rule, no hand-edits of generated files, no secrets).
  2. *Where things are*: repo, directory, entry points, with `repo/path:line`.
  3. *How it runs end to end*: numbered.
  4. *Common changes*: for each, the exact files to touch, in order, and the check to run.
  5. *Traps*: each with its evidence line.
  6. *Not known*: items marked UNVERIFIED or IN FLIGHT (feature branch, uncommitted work).
  7. *References*: which file to read for what.
- **Wording.** Imperative steps, exact paths, no history. A claim with no source line is marked UNVERIFIED.
  A claim that holds only on a feature-branch checkout is marked IN FLIGHT with the branch name.

## 4. Skill set

| id | Binding | Content |
|---|---|---|
| `synthesis-standards` | `fleet:*` | Condensed rules from the `synthesis-standards` plugin (`BASE.md` v2.8.3) and the `sdlc` plugin: what every dev task must do, and where the full plugin text is |
| `lombard-guard` | `fleet:*` | When a task touches `~/lombard`: never commit or push, read-only unless the brief says otherwise, never open the credential files, which topic skill to read |
| `lombard-platform-map` | explicit | Projects, layers, repos, environments, branches, CI/CD, and the router to the topic skills |
| `lombard-api-ingestion` | explicit | API ingestion pattern |
| `lombard-db-ingestion` | explicit | JDBC/database ingestion pattern |
| `lombard-file-ingestion` | explicit | File ingestion pattern |
| `lombard-data-share` | explicit | Data share (egress) pattern |
| `lombard-analytics-hub` | explicit | Analytics Hub control plane |
| `lombard-security-iam` | explicit | IAM, service accounts, secrets, policy tags, consumer grants |
| `lombard-orchestration-dbt` | explicit | Composer DAG generation, contracts, dbt |
| `lombard-sage-adaptive` | explicit | Sage Intacct and Workday Adaptive integration |
| `fleet-orchestrator` | explicit, and native for the orchestrator session | Brief writing, effort scaling, parallel-or-not, results to files, checkpoints |
| `fleet-task-brief` | explicit | The bounded brief template and its checks |

The existing project skill `.claude/skills/fleet-batch/SKILL.md` stays as it is: it holds the mechanics of the loop
(spawn, wait, review, merge) and the brief templates. `fleet-orchestrator` is the decision layer above it and
`fleet-task-brief` the contract its templates fill; both point at it instead of repeating it.

"explicit" means: named per task once G2 is closed; until then the brief says
`Read <ai-fleet>/skills/<id>/SKILL.md first` (works for any agent with file read on a node that has the repo).

## 5. Controller changes (gaps G1, G2)

Small, separately reviewed build:

- G1: add `opencode` to `skills.AGENTS`; an opencode task then receives bound and explicit skills like any other.
- G2: add `skills: list[str]` to the MCP `spawn_task` tool and pass it through to the controller.
- Tests: a skill listing `opencode` imports and is selected for an opencode task; `spawn_task(skills=[...])`
  reaches the stored task; a task whose instructions would pass 32 KB is refused at admission with a clear error
  (today the runner refuses it later).

The skills go live when the controller restarts and imports `skills/` (`controller.py:569`). Restart is the
owner's call; bindings apply only with a skill's first imported version.

## 6. Acceptance

- Every `skills/*/SKILL.md` imports cleanly: `id` equals the directory, description at most 200 characters, body
  within budget, `name` equals `id`. A test asserts this for the whole directory.
- Always-on skills total at most 10 KB; each topic skill at most 12 KB.
- Every factual line in a Lombard skill carries a `repo/path:line` source, or the label UNVERIFIED or IN FLIGHT.
  A spot check of at least five citations per skill against the checkout passes.
- No skill contains a credential, a secret value, or customer data.
- Nothing was written, committed or pushed under `~/lombard`.
- One Codex final review of the whole branch.

## 7. Out of scope

- Testing each skill against a baseline run without it (the authoring guides' evaluation-first loop). There is no
  Lombard eval set yet; proposed as follow-up.
- Skills for non-Lombard projects.
- Installing the Synthesis plugins themselves on the master Claude profile or on Codex (owner's accounts).
