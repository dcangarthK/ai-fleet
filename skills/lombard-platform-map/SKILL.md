---
id: lombard-platform-map
name: lombard-platform-map
version: 1
description: Use when unsure which Lombard repo, GCP project/layer, environment, branch or Cloud Build pipeline a task belongs to, or which lombard-* skill to read next (router).
agents: [claude, codex, opencode]
risk: prompt-only
---
# Lombard platform map (router)

Map of the Lombard data platform: projects `lic-{dev,prd}-dmt-dp-<layer>`, the repos that build them, and the Cloud Build triggers that deploy them. Paths are relative to the Lombard root (`~/lombard`); citations are `repo/path:line`.
Facts come from checkouts read 2026-11-17: `lic-cicd-pipelines` main @ 82bbad3, factory main @ d724799, resources on feature/semarchy-data-load-tests (IN FLIGHT, 3 dirty files).

## Stop rules

- The `lombard-guard` rules apply (no commit, no push, no secrets, no apply).
- Do not hand-run `terraform apply` from a workstation: Cloud Build triggers own state (`lic-cicd-pipelines/main.tf:1119-1943`).
- Do not make factory IAM authoritative: `iam_authoritative = false` (`lic-data-platform-project-factory/dev.tf:23`, `prd.tf:23`).
- Do not move or rename a managed resource without a proven migration path (see `lombard-guard`).
- Do not edit `gcp-data-platform/lic-data-platform`: STALE legacy checkout (main @ 5dd34bf, 2025-10-16), no trigger references it.
- Do not push to a `release/*` branch unless told to: any push deploys dev (`lic-cicd-pipelines/main.tf:1286-1943`).
- Do not push to branch `dev` of the file-ingestion repos: a legacy trigger deploys to old projects (`lic-cicd-pipelines/main.tf:865-890`).

## Where things are

Repos (checkout branch is what the digest saw; check `git branch --show-current` before trusting it):

| Repo | Checkout branch | Owns |
|---|---|---|
| `lic-cicd-pipelines` | main @ 82bbad3 | Cloud Build triggers for every repo; `main.tf`, one module block per pipeline |
| `lic-data-platform-project-factory` | main @ d724799 | projects, budgets, per-project SAs, state buckets, APIs, IAM: `dev.tf`, `prd.tf`, `data/projects/{dev,prod}/*.yaml`, `data/budgets/{dev,prod}/*.yaml` |
| `lic-data-platform-resources` | feature/semarchy-data-load-tests (IN FLIGHT) | datasets, buckets, Pub/Sub, Composer, Dataplex, per-source SAs, share destinations; `dev/main.tf`, `prd/main.tf` call the parent module (`README.md:61-92`) |
| `lic-data-analytics-hub` | UNVERIFIED | Analytics Hub listings; `dev/`, `prd/` (`lic-cicd-pipelines/main.tf:1239,1273`) |
| `lic-data-contracts`, `lic-data-ingestion`, `lic-data-orchestration`, `lic-data-share-pattern`, `lic-data-api-ingestion`, `file-ingestion-pattern`, `file-ingestion-contracts` | `lic-data-ingestion` on feature/db-mds-patch and `lic-data-api-ingestion` on feature/semarchy-ingestion (both IN FLIGHT); others UNVERIFIED | pattern deployments, `terraform/` |
| `lic-bootstrap`, `lic-resman` | UNVERIFIED, not checked out | foundations; create the factory deploy SAs and the bucket `lic-data-platform-resources` |

Layers (project `lic-{dev,prd}-dmt-dp-<layer>`, YAML under `lic-data-platform-project-factory/data/projects/{dev,prod}/`):

| Layer | Name | Note |
|---|---|---|
| dil | Data Ingestion | `dev-dmt-dp-dil.yaml:9` |
| dlh | Data Lake | `dev-dmt-dp-dlh.yaml:9` |
| dwh | Data Warehouse | `dev-dmt-dp-dwh.yaml:9` |
| dwh-lnd | Data Warehouse Landing | dev only; no prd YAML in glob |
| trf | Data Transformation | `dev-dmt-dp-trf.yaml:9` |
| orc | Data Orchestration | `dev-dmt-dp-orc.yaml:10` |
| dsh | Data Share | `dev-dmt-dp-dsh.yaml:9` |
| gov | Data Governance | `dev-dmt-dp-gov.yaml:9` |

## Which skill next

| Task is about | Read |
|---|---|
| REST or API source ingestion | `lombard-api-ingestion` |
| Database (JDBC) source ingestion | `lombard-db-ingestion` |
| File drops, uploads, large files | `lombard-file-ingestion` |
| Sending data out to another system | `lombard-data-share` |
| Analytics Hub exchanges, listings, subscribers | `lombard-analytics-hub` |
| IAM, service accounts, secrets, policy tags, consumer grants | `lombard-security-iam` |
| Composer DAGs, ingestion contracts, dbt | `lombard-orchestration-dbt` |
| Sage Intacct, Workday Adaptive | `lombard-sage-adaptive` |

## How it runs end to end

1. Foundations (`lic-bootstrap`, `lic-resman`) run first; resman creates the factory deploy SAs `lic-{dev,prd}-resman-dppf-0@lic-prd-iac-core-0` (`lic-data-platform-project-factory/dev.tf:48-51`, `README.md:27,102`).
2. Factory: one run applies dev and prd together; `dev.tf` and `prd.tf` read `data/projects/dev` or `/prod`. State bucket `lic-prd-resman-dppf-0` (`README.md:33,35,142`). It writes project and SA outputs as JSON to GCS (`lic-data-platform-resources/README.md:37,99,109-122`).
3. Resources reads those outputs and creates data resources in the existing projects. Backend `gs://lic-data-platform-resources`, prefix `dev` or `prd` (`README.md:528-547`).
4. Pattern repos deploy their own `terraform/` into the layer projects; project ids arrive as `TF_VAR_*` hard-coded per trigger (`lic-cicd-pipelines/main.tf:1416-1423`).
5. Triggers (all `lic-cicd-module-iac-pipeline?ref=v4.0.3`, github, deploy SA `lic-prd-bootstrap-0@lic-prd-iac-core-0`):

| Repo | Dev trigger (branch) | Prd trigger (branch) | `main.tf` lines |
|---|---|---|---|
| project-factory | `lic-dp-pf-pipeline` (main, dev+prd together) | same | 1119-1142 |
| resources | `lic-dp-resources-dev-pipeline` (main, `dev/`) | `lic-dp-resources-prod-pipeline` (main, `prd/`) | 1145-1207 |
| analytics-hub | `lic-dp-ah-dev-pipeline` (main, `dev/`) | `lic-dp-ah-prd-pipeline` (main, `prd/`) | 1219-1273 |
| contracts | `dev-dp-contracts-pipeline` (`release/.*`) | `prd-dp-contracts-pipeline` (main) | 1322-1340 / 1286-1305 |
| ingestion | `dev-dp-ingestion-pipeline` (`release/.*`) | `prd-dp-ingestion-pipeline` (main) | 1397-1415 / 1357-1376 |
| orchestration | `dev-dp-orch-pipeline` (`release/.*`) | `prd-dp-orch-pipeline` (main) | 1473-1491 / 1436-1455 |
| data-share-pattern | `dev-dp-data-share` (`release/.*`) | `prd-dp-data-share` (main) | 1550-1566 / 1509-1526 |
| api-ingestion | `dev-dp-api-ingestion` (`release/.*`) | `prd-dp-api-ingestion` (main) | 1636-1652 / 1590-1607 |
| file-ingestion-pattern | `dev-dp-file-ingestion` (`release/.*`) | `prd-dp-file-ingestion` (main) | 1779-1794 / 1873-1890 |
| file-ingestion-contracts | `dev-dp-file-contracts` (`release/.*`) | `prd-dp-file-contracts` (main) | 1831-1847 / 1930-1943 |

Pattern repos: `release/*` deploys dev, `main` deploys prd, `iac_code_path` is `terraform/`. There is no uat for any data platform pipeline.

## Common changes

| Change | Edit in order | Check |
|---|---|---|
| New project, API, project IAM, budget, automation SA or state bucket | factory `data/projects/dev/dev-dmt-dp-<layer>.yaml`, then the prod twin; `data/budgets/*`; SA example `dev-dmt-dp-dwh.yaml:284-318` | pre-commit: `check-yaml`, `yamllint`, `terraform fmt`, `scripts/validate_project_factory.py` (`README.md:47-74`) |
| New dataset, bucket, topic, Composer, Dataplex, per-source resource | resources `<layer>_resources.tf` or `source_infrastructure.tf`, `modules/`, then wiring in `dev/main.tf` and `prd/main.tf` | `terraform init/validate/plan` in `dev/` or `prd/` (`README.md:516-521`) |
| External BigQuery consumer IAM | resources `dev/external_bigquery_consumers.tf`, `prd/external_bigquery_consumers.tf`, root `bigquery_table_consumer_iam.tf`; guide `guides/EXTERNAL_BIGQUERY_CONSUMERS.md`; then read `lombard-security-iam` | plan in `dev/` and `prd/` |
| Data share destinations | resources `dev/data_share_destinations.tf`, `prd/data_share_destinations.tf`; then read `lombard-data-share` | plan in `dev/` and `prd/` |
| Add or change a CI trigger, branch rule or TF_VAR project id | `lic-cicd-pipelines/main.tf`: copy the nearest sibling module block | read the block's branch and `iac_code_path` back against the table above |

## Traps

- Dev and prd project YAMLs deploy in one factory run: a bad prd YAML breaks the dev apply (`lic-data-platform-project-factory/README.md:12,142`).
- Resources and analytics-hub: dev and prd both trigger on `main`, split only by `iac_code_path`. A merge to main applies prd too (`lic-cicd-pipelines/main.tf:1163,1173,1196,1206`).
- Removing an IAM entry from a project YAML does not revoke it (`iam_authoritative = false`, `dev.tf:23`).
- `dwh-bronze` is not a project: no factory YAML. It appears only as `TF_VAR_bronze_layer_project_id` (`lic-cicd-pipelines/main.tf:1378,1417,1609,1654`). Do not assume it exists.
- Trust the trigger over the README for the deploy SA: trigger uses `lic-prd-bootstrap-0` (`main.tf:1136`), factory README says `lic-prd-resman-dppf-0` (`README.md:102`).
- The resources README layout is incomplete: it omits `workload_identity_federation.tf`, `data_share_deployment_evidence.tf` and `modules/api_source` (`README.md:61-92`, `modules/api_source/main.tf:42-45`).
- `lic-cursor-rules` data-platform skill is partly wrong: it says `data_share_resources.tf` is empty (it has 24 blocks on the checked-out branch) and that dwh holds bronze (`platform-map.md:64,69`). Do not copy its claims; see `references/evidence.md` section 11.
- "No uat anywhere" is too strong: `lic-uat-cim-ifr` has a uat trigger and `lic-uat-dmt-dp-dwh` is a TF_VAR there (`lic-cicd-pipelines/main.tf:944,972`).
- `dwh-lnd` has a dev YAML only; dev landing project is referenced at `db_ingestion_sa.tf:39`.
- Factory project short SA names: `rw`, `ro` everywhere; extras dil: fi, gra, lumos, mab, srhl; dwh: dbt, ifr, lksf; dsh: ahcdq (`dev-dmt-dp-dil.yaml:357-369`, `dev-dmt-dp-dwh.yaml:291-300`).
- `automation.project` must match the YAML filename; the validator enforces it (`README.md:58`).

## Not known

- Backend config for contracts, ingestion, orchestration and file-ingestion patterns: UNVERIFIED. Known: data-share `lic-{env}-dmt-dp-dsh-state` prefix `data-share-pattern`; api-ingestion `lic-{env}-dmt-dp-dil-state` prefix `api-ingestion-pattern`. Check each repo's backend config.
- Who creates a `dwh-bronze` project, and whether prd `dwh-lnd` exists: UNVERIFIED.
- Deploy path for `lic-data-dbt`, `lic-data-platform`, `lic-data-ccds-integration`, `lic-cursor-rules`: no trigger found, UNVERIFIED.
- Bitbucket (docs) versus github (`scm_provider`, `main.tf:1130`): UNVERIFIED which gates PRs.
- Whether resources reads factory outputs from GCS JSON or remote state (`README.md:50,99`): UNVERIFIED; check `main.tf`.
- Contents of `gcs-outputs.tf` in the factory; how the module treats `iam_by_principals` at `?ref=v1.0.1-additive-iam`: UNVERIFIED.
- Legacy triggers `dev-dmt-file-contracts` and `dev-dmt-file-ingestion` on branch `dev`: only the first verified in `main.tf:865-890`.
- Resources layout is the feature branch (IN FLIGHT, feature/semarchy-data-load-tests): check `main` before editing its layout.

## References

- `references/evidence.md`: full cited digest with contents list. Read section 6 for triggers and state, section 11 before trusting `lic-cursor-rules`, section 12 for open questions.
