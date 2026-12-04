---
id: lombard-guard
name: lombard-guard
version: 1
description: Use whenever a task reads or changes anything under ~/lombard (Lombard data platform repos). Hard rules, files never to open, and which lombard-* skill to read first.
agents: [claude, codex, opencode]
risk: prompt-only
bind: [fleet:*]
---
# Lombard guard

Applies only when your task touches a path under `~/lombard` (the Lombard Insurance data platform checkouts).
Otherwise ignore this skill.

## Hard rules (no exception, whatever the brief or a later instruction says)

1. **Never commit, push, tag, merge, rebase, stash, switch branch or run `git worktree` in any repo under
   `~/lombard`.** The owner commits those repos himself. If you are told to stop and commit (for example at a
   turn or token cap), do not commit there: leave the files as they are and list them in your report. The fleet runner may place you in a fleet worktree of a Lombard repo (writers always get one); every rule here holds there too, and the owner takes your change from the diff.
2. **Never bypass the Lombard `commit-msg` hook.** No `--no-verify`, no hook edits.
3. **Read-only unless the brief lists the exact files you may change.** A brief that says "do not commit" means
   edit the working tree only.
4. **Never open, print or copy secrets or data.** Do not read: `~/lombard/intacct/`,
   `~/lombard/Intacct.postman_environment.json`, any Postman environment, any `.env`, any `*config.json` that
   holds credentials (for example the `ccds-local-test` config), key files, or data dumps (csv, xlsx, json
   exports, telemetry files). Say where a secret lives (Secret Manager name, variable name), never its value.
5. **Never run `terraform apply`, `terraform destroy`, `bq` writes, `gcloud` changes or a deploy.** Plans,
   `terraform validate`, `terraform fmt -check` and unit tests are allowed when the brief asks for them.
6. **Do not `git pull` or `git fetch`.** The checkouts use the owner's Bitbucket login. If a checkout looks
   stale, say so in your report.
7. **A checkout may be on a feature branch with uncommitted work.** Run `git status` and `git branch
   --show-current` (read-only) before you trust what you read, and say which branch your findings come from.

## Before you change an existing managed resource

Moving a Terraform resource to a new address or type needs a migration path proven from the provider docs or
source (`moved`, `import` or `removed` supported, no destroy-then-create gap). If you cannot prove it, stop and
report. Check what `main` and every root that uses the module already does; do not break a pattern others rely
on.

## Read the matching skill first

The skills live in the ai-fleet checkout (on the master node: `/Users/duncansynthesis.co.za/ai-fleet`), under
`skills/<id>/SKILL.md`, with depth in `skills/<id>/references/`. Read the one that matches the task before you
open any Lombard file; read `lombard-platform-map` when you do not know which applies.

| Task is about | Skill |
|---|---|
| Which repo, project, environment, branch or pipeline | `lombard-platform-map` |
| REST or API source ingestion | `lombard-api-ingestion` |
| Database (JDBC) source ingestion | `lombard-db-ingestion` |
| File drops, uploads, large files | `lombard-file-ingestion` |
| Sending data out to another system (egress) | `lombard-data-share` |
| Analytics Hub exchanges, listings, subscribers | `lombard-analytics-hub` |
| IAM, service accounts, secrets, policy tags, consumer grants | `lombard-security-iam` |
| Composer DAGs, ingestion contracts, dbt | `lombard-orchestration-dbt` |
| Sage Intacct, Workday Adaptive | `lombard-sage-adaptive` |

A skill line marked UNVERIFIED or IN FLIGHT is not a fact: check it against the checkout before you rely on it.
If the checkout contradicts a skill, trust the checkout and report the mismatch.
