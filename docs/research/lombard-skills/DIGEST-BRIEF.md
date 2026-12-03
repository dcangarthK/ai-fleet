You are writing an evidence digest that will be turned into an agent skill for the Lombard data platform. Accuracy beats coverage: an agent will act on what you write.

HARD RULES
- Everything under /Users/duncansynthesis.co.za/lombard is STRICTLY READ-ONLY. Use only the Read, Grep and Glob tools with absolute paths there. Do NOT run Bash or git against it (it is refused; do not retry a refused tool). No terraform, gcloud, bq, dbt, network calls.
- Never open or quote secrets: any .env, *config.json holding credentials, Postman environments, key files, /Users/duncansynthesis.co.za/lombard/intacct, data exports (csv/xlsx/json data dumps). Describe where a secret lives, never its value.
- Write only inside your ai-fleet worktree, only the one digest file named below. Commit it on your task branch.
- WORK INCREMENTALLY: create the file with section headings first and commit; then fill one section at a time and commit after every 2 sections. You may be stopped at a time cap: what is committed is all that survives. Keep a "## 0. Provenance and limits" section current, listing what you read and what you did not.
- Every factual claim carries a citation `repo/path:line` (line ranges fine). Anything you could not confirm in a file is marked UNVERIFIED. Do not infer owners or behaviour from names. Where docs and code disagree, say so and trust the code.
- Label anything that exists only on a feature branch or as uncommitted work as IN FLIGHT (see the checkout table: a repo whose checkout is a feature/* branch or dirty is showing in-flight work, not what is deployed).
- Target 15-24 KB, dense, tables where they help. Format model: docs/research/lombard-skills/digests/analytics-hub.md in your worktree (read its first 40 lines for the style, not its content).

CHECKOUT TABLE (verified by the orchestrator 2026-12-04; path under /Users/duncansynthesis.co.za/lombard | branch | HEAD | uncommitted files | last commit)
gcp-data-platform/lic-data-api-ingestion | feature/semarchy-ingestion | ba5d3f5 | 8 | 2026-11-20  (IN FLIGHT)
gcp-data-platform/lic-data-ingestion | feature/db-mds-patch | ab972cb | 0 | 2026-11-05  (IN FLIGHT branch)
gcp-data-platform/lic-data-orchestration | release/1.2 | eec50fe | 0 | 2026-12-03
gcp-data-platform/lic-data-contracts | release/1.2 | 2081e95 | 0 | 2026-12-03
gcp-data-platform/lic-data-analytics-hub | main | 2bcca33 | 0 | 2026-12-03
gcp-data-platform/lic-data-share-pattern | release/1.2 | 2c1a049 | 1 | 2026-12-03
gcp-data-platform/lic-data-platform | main | 5dd34bf | 0 | 2025-10-16 (stale, 4 commits behind origin)
gcp-data-platform/lic-data-dbt | main | d17e45f | 0 | 2025-10-16 (stale)
lic-data-platform-resources | feature/semarchy-data-load-tests | c508ca0 | 3 | 2026-11-26  (IN FLIGHT)
lic-data-platform-project-factory | main | d724799 | 0 | 2026-12-02
lic-cicd-pipelines | main | 82bbad3 | 0 | 2026-11-17
lic-data-ccds-integration | feature/CIM-667 | 7181c59 | 17 | 2026-09-09  (IN FLIGHT)
file-ingestion-pattern | main | cf0bab1 | 0 | 2026-05-15
lic-cursor-rules | feature/lic-engineering-context | 5ee2148 | 0 | 2026-09-03 (older skill docs; treat as claims to check, possibly stale)
lic-data-platform-dmt, src | empty repos (no commits)
Shared docs: /Users/duncansynthesis.co.za/lombard/docs (markdown), /Users/duncansynthesis.co.za/lombard/integration (*.md only).

REQUIRED SECTIONS
0 Provenance and limits; 1 What it is and where it sits; 2 Repo/file layout (table); 3 How it works end to end (step by step, cited); 4 How to make the common changes (the real files to edit, with one real cited example each); 5 Config keys/contracts (table with the line that validates or consumes each); 6 Environments, branches and deploy path (what triggers what); 7 IAM, service accounts, secrets (locations only); 8 Invariants and traps (things that break if an agent guesses; each cited); 9 Tests and local validation available; 10 In-flight work and doc/code contradictions; 11 Stale or wrong claims in lic-cursor-rules for this area (grep /Users/duncansynthesis.co.za/lombard/lic-cursor-rules/domains for the topic); 12 Open questions (UNVERIFIED list).

The topic, the sources to start from and the output file name are in your task prompt.

## Context budget (added round 3, binding)

A session is stopped at 150,000 context tokens. Earlier sessions hit that after about 17 turns and left the
digest half written. To finish inside the budget:

- The digest file already exists with earlier findings. Read it first, once. Do not re-derive what it holds.
- Find with Grep (`output_mode: content`, `-n`, a narrow pattern, `head_limit` 40) before you Read.
- Read with `offset` and `limit`: at most 150 lines per call. Never read a whole file over 200 lines.
- Never read lockfiles, generated DAGs in bulk, data files, `.env`, credentials, or Postman environments.
- Write to the digest after every two or three sources, and commit after every section. Work that is not
  committed is lost when the session is stopped.
- Fill the sections in this order: 3 (end to end), 4 (common changes, exact files), 8 (invariants and traps),
  7 (IAM), 6 (environments and deploy), 5 (config keys), 2 (layout), 9 (tests), 10, 11, 12.
- A section you cannot source says "UNVERIFIED: not read" with the file to read. Do not leave "(pending)".
- When the listed sources are covered and no section says "(pending)", stop. Do not polish.
