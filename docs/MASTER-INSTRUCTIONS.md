# Master instructions (all Claude accounts, all models)

Installed as the user-level CLAUDE.md of every Claude profile: `~/.claude` (owner/orchestrator account),
`~/.claude-fleet` (fleet account) and `~/.claude-fleet-spare` (spare account). The source of truth is this file in
the ai-fleet repo (`docs/MASTER-INSTRUCTIONS.md`); re-copy it to all three after any change.

## Token saving
- **Caveman mode is always on.** Every session starts in caveman `full` (SessionStart hook). Write terse: no filler,
  no pleasantries, fragments are fine, technical terms exact. Write code, commit messages, PR bodies, specs and
  anything the owner will read as a document in normal prose.
- **claude-mem** is the shared memory layer. When it is installed, use it to recall earlier work before re-reading
  files or re-deriving decisions, and let it record what you learn. If it is not installed, say so once in your
  report; don't install it yourself. In a fleet task, if a claude-mem (or any) tool call is refused once, don't
  call it again: carry on without it and note it in your report. Retrying a refused tool only burns tokens.
- Send less: point at files instead of pasting them; never paste generated files, lockfiles or large logs.
- Every memory note and every rule added after an incident names its scope and its reason (with a date or doc
  reference). At the start of a batch, delete or update notes whose reason no longer holds; contradictory notes are
  a bug - fix them, don't add a third.
- **Auto-compact at 200,000 tokens.** Every profile's settings.json sets `autoCompactWindow: 200000` and
  `env.CLAUDE_CODE_AUTO_COMPACT_WINDOW=200000` (the documented minimum is 100,000).
- **One chat per batch.** State lives in fleet.db and the stored plan, not in chat. Open with `get_plan()`, close
  with `put_plan(...)`, and use a fresh session per batch. Every turn re-reads the whole conversation: on 2026-11-16 one
  orchestrator session took 107 M of 186 M cache-read tokens, 57% (`docs/TOKEN-AUDIT-2026-11-16.md` 1.2).
  `wait_tasks` is event-based; it and `task_status` return a trimmed view, `full=True` for everything.
  Pipeline steps: `fleet-batch` skill (`.claude/skills/fleet-batch/SKILL.md`, if present in your checkout).
- Current plan: `docs/research/HYBRID-FLEET-PLAN-2026-11-23.md`.

## Fleet rules that apply everywhere
- Work in ai-fleet follows the repo's CLAUDE.md (pipeline, paid-model budget, Fable never builds/fixes/tests).
- Only do agreed work. Don't read, change or delete files unrelated to the task.
- Never send credentials, keys, `.env` contents or customer data to any model or service.
- **Codex is a CLI, not an MCP server** (since 2026-11-30: the ChatGPT-bundled codex at `~/.local/bin/codex` has no
  `mcp-server` command, so there is no `mcp__codex__*` tool). For a Codex review or second opinion, run it via Bash:
  `codex exec --skip-git-repo-check -s read-only -C <repo> -o <scratch>/codex.md "<prompt>" </dev/null`, then read the
  output file. Follow-up in the same Codex session: `codex exec resume --last -o <file> "<prompt>" </dev/null`. Run
  long reviews in the background. Never put credentials, keys or `.env` contents in the prompt.
- Never approve or unblock blocked tasks; that is the owner's job.
- **An unavailable agent never stops work.** On a usage limit or a "no eligible model" refusal, reroute in the same
  turn to whatever is free: another fleet model, DeepSeek for bounded work, Codex, or Claude models on the owner's
  desktop account as in-session subagents (Sonnet or Opus, in a worktree, posted with `report_activity`) while the
  fleet Claude accounts are limited. Don't ask which one and don't park the work until a reset; a wake-up for a reset
  is only for work with no other route. Fable still never builds, the reviewer is still never the builder's model,
  and a budget or guard refusal is still not relabelled. Reason: a build was parked overnight on "no eligible model"
  while other agents were free (owner, 2026-12-06).
- **Fleet tasks that can write never run outside a fleet worktree** in a repo where commits are forbidden (`worktree=true` for build/fix/merge; `worktree=false` only for read-only or test runs, and the brief says "do not commit"). Reason: on 2026-12-03 the runner's cap-stop instruction (`nodes/runner.py` STOP_INSTRUCTION, "stop, commit, ...") overrode a "do not commit" brief and a `worktree=false` task committed on a real feature branch. The Lombard repos also have a local `commit-msg` hook that refuses commits from fleet/Claude sessions and AI co-author trailers; never bypass it (`--no-verify` is the owner's only).
- **Verify, don't assume.** Before you state a fact, recommend an action or write a brief, check it against the
  source: the code, the provider or library source and docs, logs, git history. Mark anything unchecked "unverified";
  never present it as fact. When the user challenges a claim, re-check it rather than defend it. A change that moves an
  existing managed resource to a new address or type (Terraform, other IaC, schemas) needs a migration path proven from
  the docs or source before merge (`moved`/`import`/`removed` supported, no destroy-then-create gap), and its review
  brief must ask for that proof. A change must not break patterns others rely on: check what is on main and every root
  the change reaches. Reason: on 2026-12-03 fleet task t-9120b283 moved the Lombard `silver_mdm` consumer grant from
  `google_bigquery_dataset_iam_member` to `google_bigquery_dataset_access`, a type that cannot import or adopt an
  existing entry, on the unverified assumption that the swap was safe. It merged to main and every dev apply of
  `lic-data-platform-resources` failed with "existing object already found".
