# Digest: Lombard data platform map (router for all other digests), as is

## Contents
- 0. Provenance and limits
- 1. What it is and where it sits
- 2. Repo/file layout (repo table)
- 3. How it works end to end
- 4. How to make the common changes (routing table)
- 5. Config keys/contracts
- 6. Environments, branches and deploy path
- 7. IAM, service accounts, secrets
- 8. Invariants and traps
- 9. Tests and local validation
- 10. In-flight work and doc/code contradictions
- 11. Stale or wrong claims in lic-cursor-rules
- 12. Open questions (UNVERIFIED)
- Routing table: task about X -> repo, directory, first file

Citations are `repo/path:line`, repos relative to `/Users/duncansynthesis.co.za/lombard` (`L/`). Anything not confirmed is UNVERIFIED.

## 0. Provenance and limits
Read (this session, all with line numbers):
- `lic-cicd-pipelines/main.tf` (grep of module/pipeline_name/repository/branch/iac_code_path/backend bucket+prefix; full read of 1117-1217 and 1388-1423). Checkout main @ 82bbad3, 2026-11-17.
- `lic-data-platform-project-factory/README.md:1-150`, `dev.tf:1-58`, `data/projects/{dev,prod}/*.yaml` (grep of descriptive_name, automation, service_accounts; `dev-dmt-dp-dil.yaml:1-120`, `dev-dmt-dp-dwh.yaml:282-318`). main @ d724799.
- `lic-data-platform-resources/README.md:26-95, 515-550`, top-level file listing. Checkout is feature/semarchy-data-load-tests (IN FLIGHT, 3 dirty files): layout below is that branch, not necessarily what main deploys.
- `docs/` file listing (names only).
Also read: `gcp-data-platform/lic-data-platform/README.md:1-7` (stale checkout, 2025-10), `lic-cursor-rules/domains/data-platform/skills/lombard-data-platform/canonical/SKILL.md:1-199` and `reference/platform-map.md:1-89` (claims checked in section 11), greps of `registries/`.
Not read: pattern repos' internals (other digests), `lic-modules` source, `lic-resman`/`lic-bootstrap` (not checked out), `docs/*.md` bodies, `lic-data-platform-resources/main.tf` and `guides/`.

## 1. What it is and where it sits
Platform = GCP projects named `lic-{dev,prd}-dmt-dp-<layer>` (team `dmt`, "dp" = data platform), created by one Terraform repo (project factory), filled with resources by a second (resources), and consumed by pattern repos (contracts, ingestion, orchestration, share, api-ingestion, file-ingestion). All Terraform is applied by Cloud Build triggers defined in `lic-cicd-pipelines`.

| Layer id | Project YAML descriptive_name | Env files |
|---|---|---|
| dil | Data Ingestion | `lic-data-platform-project-factory/data/projects/dev/dev-dmt-dp-dil.yaml:9`, `.../prod/prd-dmt-dp-dil.yaml:9` |
| dlh | Data Lake | `dev-dmt-dp-dlh.yaml:9`; prod file `prd-dmt-dp-dlh.yaml` exists (glob) |
| dwh | Data Warehouse | `dev-dmt-dp-dwh.yaml:9`; `prd-dmt-dp-dwh.yaml` (glob) |
| dwh-lnd | Data Warehouse Landing, **dev only** | `dev-dmt-dp-dwh-lnd.yaml:9`; no prd file in glob |
| trf | Data Transformation | `dev-dmt-dp-trf.yaml:9`, `prd-dmt-dp-trf.yaml:9` |
| orc | Data Orchestration | `dev-dmt-dp-orc.yaml:10`, `prd-dmt-dp-orc.yaml:10` |
| dsh | Data Share | `dev-dmt-dp-dsh.yaml:9`; `prd-dmt-dp-dsh.yaml` |
| gov | Data Governance | `dev-dmt-dp-gov.yaml:9`, `prd-dmt-dp-gov.yaml:10` |

**Contradiction with earlier note:** `lic-{dev,prd}-dmt-dp-dwh-bronze` does NOT exist as a project YAML in the factory. It appears only as `TF_VAR_bronze_layer_project_id` in `lic-cicd-pipelines/main.tf:1378,1417,1609,1654`. Who creates a `dwh-bronze` project is UNVERIFIED (the factory's dev landing project is `dwh-lnd`, `db_ingestion_sa.tf:39`). Do not assume it exists.

Folders: factory wraps `lic-modules//project-factory-v2` (`project-factory-v2/` at `?ref=v1.0.1-additive-iam`, `dev.tf:21`); parent folders "LIC Data Platform" > Development / Production (`README.md:7-10`); dev parent `folders/861523888222` (`dev-dmt-dp-dil.yaml:13`).

## 2. Repo/file layout (repo table)
| Repo (L/) | Owns | Entry file |
|---|---|---|
| `lic-cicd-pipelines` | Cloud Build triggers for every repo | `main.tf` (one module block per pipeline) |
| `lic-data-platform-project-factory` | projects, budgets, per-project SAs, state buckets, APIs, IAM | `dev.tf`, `prd.tf`, `data/projects/{dev,prod}/*.yaml`, `data/budgets/{dev,prod}/*.yaml` |
| `lic-data-platform-resources` | datasets, buckets, Pub/Sub, Composer, Dataplex, per-source SAs, data share destinations | `dev/main.tf`, `prd/main.tf` call parent module (`README.md:61-92`) |
| `lic-data-contracts`, `lic-data-ingestion`, `lic-data-orchestration`, `lic-data-share-pattern`, `lic-data-api-ingestion`, `file-ingestion-pattern`, `file-ingestion-contracts` | pattern deployments (see their own digests) | `terraform/` (`iac_code_path`, main.tf:1305 etc.) |
| `lic-data-analytics-hub` | Analytics Hub listings | `dev/`, `prd/` (main.tf:1239,1273) |
| `lic-bootstrap`, `lic-resman` | foundations; not in L listing, referenced only (`project-factory README.md:23`; `resources README.md:547`) | UNVERIFIED not checked out |

Resources top-level layout (feature branch checkout): `main.tf, variables.tf, outputs.tf, providers.tf, {data_lake,ingestion,orchestration,transformation,data_warehouse,data_governance,data_share}_resources.tf, cloud_composer.tf, source_infrastructure.tf, bigquery_table_consumer_iam.tf, workload_identity_federation.tf, data_share_deployment_evidence.tf, modules/{raw_source,airflow_pool}, dev/, prd/` (glob; README `61-92` lists most, not `workload_identity_federation.tf` or `data_share_deployment_evidence.tf`: README is incomplete). `dev/` and `prd/` also hold `data_share_destinations.tf` and `external_bigquery_consumers.tf`.

## 3. How it works end to end
1. Foundations (`lic-bootstrap`, `lic-resman`, networking, security) run first (`project-factory README.md:27`). resman creates the factory deploy SAs `lic-{dev,prd}-resman-dppf-0@lic-prd-iac-core-0` (`dev.tf:48-51`; `README.md:102`) and the bucket `lic-data-platform-resources` (`resources README.md:547`).
2. Project factory (single run, dev+prd together, `README.md:33,142`): `dev.tf` and `prd.tf` each instantiate the module with `iam_authoritative = false` (`dev.tf:23`, `prd.tf:23`), reading `data/projects/dev` or `/prod`. State bucket `lic-prd-resman-dppf-0` (`README.md:35,142`). Writes project/SA outputs as JSON to a GCS bucket (`resources README.md:37,99,109-122`; `gcs-outputs.tf` exists, UNVERIFIED contents).
3. Resources repo reads those JSON outputs (`README.md:106-122`), creates data resources inside the existing projects. Deployed from `dev/` and `prd/` with backend `gs://lic-data-platform-resources`, prefix `dev` or `prd` (`README.md:528-547`).
4. Pattern repos deploy their own Terraform into the layer projects, with project ids injected as `TF_VAR_*` by the trigger (e.g. `lic-cicd-pipelines/main.tf:1416-1423`). Their state is in per-layer buckets: data-share `lic-{dev,prd}-dmt-dp-dsh-state` prefix `data-share-pattern` (1535-1536, 1575-1576); api-ingestion `lic-{dev,prd}-dmt-dp-dil-state` prefix `api-ingestion-pattern` (1621-1622, 1666-1667). For contracts, ingestion, orchestration no backend block was found by grep in their modules (1277-1500): backend UNVERIFIED (check each repo's own `backend` config).
5. Triggers: see section 6.

## 4. How to make the common changes (routing table)
| Task | Repo / dir | First file |
|---|---|---|
| Add/rename a GCP project, enable an API, project-level IAM, budget | `lic-data-platform-project-factory/data/projects/{dev,prod}/` and `data/budgets/{dev,prod}/` | `dev-dmt-dp-<layer>.yaml` (and the prd twin; both deploy together) |
| Add an automation SA or state bucket in a project | same YAML, `automation.service_accounts` / `automation.buckets` | e.g. `dev-dmt-dp-dwh.yaml:284-318` |
| Validate project YAML locally | factory | `scripts/validate_project_factory.py` via pre-commit (`README.md:47-74`) |
| New dataset/bucket/topic/Composer/Dataplex/per-source resource | `lic-data-platform-resources` (root `*_resources.tf`, `source_infrastructure.tf`, `modules/raw_source`) | `<layer>_resources.tf`, then `dev/` and `prd/` wiring |
| External BigQuery consumer IAM | resources `dev/external_bigquery_consumers.tf`, `prd/...`, root `bigquery_table_consumer_iam.tf` | the env file |
| Data share destinations | resources `{dev,prd}/data_share_destinations.tf` | env file |
| Add/modify a CI trigger, branch rule, TF_VAR project ids | `lic-cicd-pipelines` | `main.tf`, copy the nearest sibling module block |
| Analytics Hub listings / authorized views | `lic-data-analytics-hub` | see its digest (`analytics-hub.md`) |
| Data share pattern | `lic-data-share-pattern/terraform/` | its digest |
| Contracts / ingestion / orchestration / api / file ingestion | the respective repo `terraform/` | its digest |
Real example: dev Data Share inbound SA `ahcdq` is defined in `dev-dmt-dp-dsh.yaml:133` and its email documented at `README.md:18-21`.

## 5. Config keys/contracts
| Key | Where | Consumed/validated |
|---|---|---|
| `iam_authoritative = false` | `dev.tf:23`, `prd.tf:23` | module `?ref=v1.0.1-additive-iam`; additive IAM only (do not make YAML authoritative) |
| `parent: folders/<id>` | each project YAML (`dev-dmt-dp-dil.yaml:13`) | project placed by this field (`README.md:113`); validator checks parent/folder ids (`README.md:58`) |
| `automation.project` | project YAML (e.g. `dev-dmt-dp-dil.yaml:355`) | validator: must match filename (`README.md:58`) |
| `automation.service_accounts.<short>` | project YAML | short names: `rw`,`ro`,`state` bucket everywhere; extras dil: fi,gra,lumos,mab,srhl (`dev-dmt-dp-dil.yaml:357-369`); dwh: dbt,ifr,lksf (`dev-dmt-dp-dwh.yaml:291-300`); dsh: ahcdq |
| `billing_budgets` + `data/budgets/*-bud.yaml` | project YAML and budgets dir | validator checks link (`README.md:58`) |
| `shared_vpc_service_config` | project YAML (`dev-dmt-dp-dil.yaml:225`) | validator checks `host_project` pattern |
| `prefix` | `dev.tf:34` (`var.prefix`) | resources use `prefix = "lic-dev-dmt-dp"` (`resources README.md:160`) |
| `project_factory_outputs.{bucket,prefix}` | resources variables | reads `<prefix>/dev-projects.json`, `service-accounts.json` (`README.md:109-116`) |

## 6. Environments, branches and deploy path
Verified in `lic-cicd-pipelines/main.tf` (all `lic-cicd-module-iac-pipeline?ref=v4.0.3`, github, deploy SA `lic-prd-bootstrap-0@lic-prd-iac-core-0`).

| Repo | Trigger | Branch | iac_code_path | Lines |
|---|---|---|---|---|
| lic-data-platform-project-factory | `lic-dp-pf-pipeline` | main (dev+prd in one run) | root | 1119-1142 |
| lic-data-platform-resources dev | `lic-dp-resources-dev-pipeline` | main | `dev/` | 1145-1174 |
| lic-data-platform-resources prd | `lic-dp-resources-prod-pipeline` | main | `prd/` | 1177-1207 |
| lic-data-analytics-hub dev / prd | `lic-dp-ah-dev-pipeline` / `lic-dp-ah-prd-pipeline` | main / main | `dev/` / `prd/` | 1219-1273 |
| lic-data-contracts | `dev-dp-contracts-pipeline` / `prd-dp-contracts-pipeline` | `release/.*` / main | `terraform/` | 1322-1340 / 1286-1305 |
| lic-data-ingestion | `dev-dp-ingestion-pipeline` / `prd-dp-ingestion-pipeline` | `release/.*` / main | `terraform/` | 1397-1415 / 1357-1376 |
| lic-data-orchestration | `dev-dp-orch-pipeline` / `prd-dp-orch-pipeline` | `release/.*` / main | `terraform/` | 1473-1491 / 1436-1455 |
| lic-data-share-pattern | `dev-dp-data-share` / `prd-dp-data-share` | `release/.*` / main | `terraform/` | 1550-1566 / 1509-1526 |
| lic-data-api-ingestion | `dev-dp-api-ingestion` / `prd-dp-api-ingestion` | `release/.*` / main | `terraform/` | 1636-1652 / 1590-1607 |
| file-ingestion-pattern | `dev-dp-file-ingestion` / `prd-dp-file-ingestion` | `release/.*` / main | `terraform/` | 1779-1794 / 1873-1890 |
| file-ingestion-contracts | `dev-dp-file-contracts` / `prd-dp-file-contracts` | `release/.*` / main | `terraform/` | 1831-1847 / 1930-1943 |

Consequences:
- Pattern repos: push to a `release/*` branch deploys **dev**; merge to `main` deploys **prd**. No uat for any data platform pipeline (uat pipelines exist only for other products: ver, gpa, nat-cat, mob, scn, sfu, cim-ifr; grep of `branch = "uat"`).
- Resources and analytics-hub: **both dev and prd trigger on `main`**, split only by `iac_code_path`. A merge to main applies dev and prd.
- Project factory: one pipeline, main, applies dev and prd together.
- No trigger found in `lic-cicd-pipelines/main.tf` for `lic-data-platform`, `lic-data-dbt`, `lic-data-ccds-integration`, `lic-cursor-rules` (grep for `lic-data-platform\b|lic-data-dbt|ccds|cursor-rules` matched only project-factory and resources). Their deploy path, if any, is UNVERIFIED.
- TF_VAR project ids per env are hard-coded in each trigger (e.g. dev ingestion `main.tf:1416-1423`).
- Repo docs say Bitbucket PR gating (`project-factory bitbucket-pipelines.yml`, `README.md:76-90`) while triggers are `scm_provider = "github"` (`main.tf:1130`): treat Bitbucket as a PR-check leftover, UNVERIFIED which is live.

Terraform state locations (verified): resources `gs://lic-data-platform-resources/{dev|prd}` (`README.md:531-545`); project factory `lic-prd-resman-dppf-0` (`README.md:35`); data-share `lic-{env}-dmt-dp-dsh-state/data-share-pattern`; api-ingestion `lic-{env}-dmt-dp-dil-state/api-ingestion-pattern`; others UNVERIFIED.

## 7. IAM, service accounts, secrets
- Deploy SAs: pipelines run as `lic-prd-bootstrap-0@lic-prd-iac-core-0` (`main.tf:1136,1162`); project factory README says its prod SA is `lic-prd-resman-dppf-0@lic-prd-iac-core-0` (`README.md:102`) and dev `lic-dev-resman-dppf-0` (`dev.tf:51`). Code (`main.tf:1136`) uses bootstrap SA: README and trigger disagree; trust the trigger.
- Per-project SAs created by YAML `automation.service_accounts` (rw, ro + extras; section 5) plus a `state` bucket per project (`dev-dmt-dp-dwh.yaml:309-317`, rw creates/views, ro views).
- Human groups: `gcp-sso-dmt-admins@`, `gcp-sso-dmt-developers@` get project roles via `iam_by_principals` (`dev-dmt-dp-dil.yaml:64-112`).
- Credeq inbound subscriber SAs `lic-{dev,prd}-dmt-dp-dsh-ahcdq@...` (`README.md:18-21`).
- `db_ingestion_sa.tf`, `db_ingestion_sa_iam.tf`: extra SAs and token-creator grants (e.g. `dev-dmt-dp-dwh-lnd/lnd-dbt-sa`, `db_ingestion_sa_iam.tf:33`); not read in detail, UNVERIFIED.
- Secrets: `infracost_api_key` is a pipeline variable (`main.tf:1125`); values not read. Project YAMLs enable `secretmanager.googleapis.com`; secret names UNVERIFIED.

## 8. Invariants and traps
- Dev and prd project YAMLs deploy in one factory run; a bad prd YAML breaks dev apply too (`README.md:12,142`).
- `iam_authoritative = false`: removing an IAM entry from YAML does not revoke it (`dev.tf:23`). UNVERIFIED how module treats `iam_by_principals`; check `lic-modules` v1.0.1-additive-iam.
- Resources `main` merge applies **prd** too (`main.tf:1196`): there is no promotion gate between dev and prd for resources/analytics-hub; only the path differs (see also `docs/2026-04-23-dev-to-prod-promotion-gap.md`, not read).
- Moving a managed resource between addresses/types needs a migration path (fleet rule, 2026-12-03 incident); the factory and resources state are shared across pipelines.
- A `release/*` branch name triggers dev deploy for six pattern repos. Any push to such a branch deploys.
- Do not trust "dwh-bronze" as a project: only a TF_VAR (section 1).
- Legacy triggers still exist: `dev-dmt-file-contracts` (branch `dev`, old project ids, `main.tf:865-890`); registry also lists `dev-dmt-file-ingestion` on `dev` and `lic-dev-cim-ifr-old` (`lic-cursor-rules/.../pipelines.generated.yaml:47,68,89`, not re-verified in main.tf). Pushing to branch `dev` of file-ingestion repos may deploy to old projects.
- Resources repo checkout is a feature branch; check main before editing its layout.

## 9. Tests and local validation
- Project factory: pre-commit (`check-yaml`, `yamllint`, `terraform fmt`, `scripts/validate_project_factory.py`) (`README.md:58`); Bitbucket PR pipeline runs the same three (`README.md:78-82`). `terraform validate` needs backend credentials (`README.md:74`).
- Resources: `terraform init/validate/plan` in `dev/` or `prd/` (`README.md:516-521`).

## 10. In-flight work and doc/code contradictions
- `lic-data-platform-resources` on feature/semarchy-data-load-tests, 3 uncommitted files: IN FLIGHT.
- `lic-data-ingestion` on feature/db-mds-patch, `lic-data-api-ingestion` on feature/semarchy-ingestion: IN FLIGHT.
- Contradictions: dwh-bronze (section 1); deploy SA README vs trigger (section 7); resources README structure omits two root files (section 2); factory README says Bitbucket merge gating but triggers use github.

## 11. Stale or wrong claims in lic-cursor-rules
Sources: skill `lic-cursor-rules/domains/data-platform/skills/lombard-data-platform/canonical/SKILL.md` (checkout branch feature/lic-engineering-context, HEAD 2026-09-03) and `domains/data-platform/reference/platform-map.md` (`last_reviewed: 2026-09-03`, line 7). Registries (`registries/pipelines.generated.yaml`, `repos.yaml`, `naming.yaml`) only grepped, not audited.

| Claim (file:line in lic-cursor-rules/domains/data-platform) | Verdict | Evidence |
|---|---|---|
| No `uat` in the Data Platform; two envs (`skills/.../SKILL.md:143-144`, `reference/platform-map.md:58`) | CONFIRMED for DP pattern repos | no `uat` trigger for any DP repo in `lic-cicd-pipelines/main.tf:1119-1943`. Caveat: `lic-uat-cim-ifr` (cim-ifrs17) has a uat trigger (`main.tf:944`, `branch=uat` via registry `pipelines.generated.yaml:41-43`) and `lic-uat-dmt-dp-dwh` is a TF_VAR there (`main.tf:972`): "no uat anywhere" is too strong for repos that read the DWH |
| DP app repos deploy `release/*` to dev, `main` to prd (`SKILL.md:146-148`) | CONFIRMED | section 6 table. Two legacy dev triggers also exist (registry `pipelines.generated.yaml:68,89`: `dev-dmt-file-contracts`, `dev-dmt-file-ingestion` on branch `dev`); VERIFIED legacy trigger `dev-dmt-file-contracts` on branch `dev` for `file-ingestion-contracts` at `main.tf:865-870`, targeting OLD project ids `lic-dev-dmt-ingestion` / `lic-dev-dmt-data-lake` and state bucket `lic-dev-dmt-ingestion-state` (`main.tf:882-890`). The skill's "release/* to dev" is true for the `dev-dp-file-contracts` trigger but a push to branch `dev` also fires the legacy one |
| `lic-data-platform-resources` dev and prd both trigger on `main`, split by `iac_code_path` (`SKILL.md:150-153`) | CONFIRMED | `main.tf:1163,1173,1196,1206` |
| Projects dil/dlh/dwh/dwh-lnd(dev only)/orc/trf/gov/dsh, prefixes `lic-{dev,prd}-dmt-dp-*` (`platform-map.md:60-71`) | CONFIRMED | section 1 table; `dwh-lnd` has only a dev YAML |
| `dsh` "reserved; `data_share_resources.tf` is currently empty" (`platform-map.md:69`) | CONTRADICTED | `lic-data-platform-resources/data_share_resources.tf` has 24 resource/module/locals blocks (grep count; checkout is a feature branch, so check main); factory dsh YAMLs define SA `ahcdq` (`dev-dmt-dp-dsh.yaml:133`); `lic-data-share-pattern` has dev and prd pipelines (`main.tf:1509-1575`) |
| Bronze is created by ingestion, dbt has only silver/gold (`platform-map.md:36-37`) | UNVERIFIED here | resources modules `raw_source`/`api_source` create `bronze_<source>` datasets (`modules/raw_source/main.tf:21-24`, `modules/api_source/main.tf:42-45`), so Terraform (not only ingestion runtime) creates them; dbt dir not read. Note `modules/api_source` is NOT in resources README layout (`README.md:76-78`) |
| `dwh` holds bronze/silver/gold datasets (`platform-map.md:64`) | PARTLY CONTRADICTED | triggers pass `TF_VAR_bronze_layer_project_id=lic-{env}-dmt-dp-dwh-bronze` (`main.tf:1378,1417`), a separate project id with no factory YAML (section 1): either the skill is stale or the id is unused; UNVERIFIED |
| Source of truth `lic-data-platform-resources/RESOURCE_REFERENCE.md`, `guides/EXTERNAL_BIGQUERY_CONSUMERS.md` (`SKILL.md:65,74`) | CONFIRMED to exist | glob finds both, plus `guides/ANALYTICS_HUB.md` (on the checked-out feature branch) |
| Skill says "Read-only, never `terraform apply` from a workstation, pipelines own state" (`SKILL.md:14,184`) | CONSISTENT with CI setup | state written by Cloud Build triggers, section 6 |
| Pointers to `scripts/route_change.py`, `resolve_branch_target.py`, registries (`SKILL.md:97-107`) | UNVERIFIED | not opened |
| Onboarded source lists (`platform-map.md:75-77`) | UNVERIFIED | other digests (contracts) own this |

## 12. Open questions (UNVERIFIED)
- `gcp-data-platform/lic-data-platform` (STALE: main @ 5dd34bf, 2025-10-16, 4 commits behind origin): only `README.md` exists (glob of README/docs/CLAUDE.md). It says the repo is organised in `dev/` and `prd/` stand-alone Terraform setups built on a Bitbucket "lic-data-platform-foundation" module (`gcp-data-platform/lic-data-platform/README.md:3-6`). Treat as legacy: no current trigger references it (section 6). Whether `dev/`/`prd/` still exist there is UNVERIFIED (not listed).
- Resources README claims the module reads factory outputs from GCS (`README.md:99`) but its architecture box also says "Remote State" (`README.md:50`): UNVERIFIED which mechanism the code uses; code at `main.tf` not read.
- Backend config for contracts, ingestion, orchestration, file-ingestion patterns.
- Who creates `dwh-bronze` projects; whether prd `dwh-lnd` exists.
- Contents of `gcs-outputs.tf` / `GCS_OUTPUTS.md` in the factory.
- Deploy path for lic-data-dbt, lic-data-platform, lic-data-ccds-integration.
- Top-level `docs/` map (partial list below).

### Top-level L/docs (names from glob; one-line purpose inferred from file name only, not read)
`DATA_PLATFORM_INGESTION.md` ingestion overview; `DATA_SHARE_PATTERN.md`, `DATA_SHARE_RESOURCES_BUILD_CHECKLIST.md` data share; `dp-strat-ops-{business,technical}-data-platform-strategy.md` strategy; `2026-04-23-dev-to-prod-promotion-gap.md` promotion gap; `run-gate-expansion-design.md`, `2026-05-21-run-gate-implementation-plan.md`, `2026-05-25-run-gate-build-changelog.md` run gate; `2026-05-*-adaptive-*`, `Adaptive-Silver_and_Gold-dbt-strategy.md` Adaptive Planning; `2026-05-27-sage-intacct-onboarding-guide.md`, `2026-06-17-how-we-onboarded-sage-intacct.md`, `v2-*`, `adaptive-sage-intacct-*` Sage Intacct; `2026-11-10-semarchy-mdm-inbound-api-ingestion-plan.md`, `semarchy-inbound-handover/` Semarchy; `2026-11-11-sharepoint-api-ingestion-handover.md`, `sharepoint-sim/` SharePoint; `dim-fact-catalog-*.md` catalog; `ai-tooling/` skill reuse; `superpowers/plans/` plans and an incident (2026-03-05); `*-interview-*.md` unrelated.

## Routing table: task about X -> repo, directory, first file
| Task about | Repo | Directory | First file to open |
|---|---|---|---|
| New/changed GCP project, API, budget, project IAM, automation SA | lic-data-platform-project-factory | `data/projects/{dev,prod}/`, `data/budgets/` | `data/projects/dev/dev-dmt-dp-<layer>.yaml` (edit the prd twin too) |
| Why a project exists / what a layer is for | lic-data-platform-project-factory | `data/projects/` | YAML header comment + `descriptive_name` (line 9) |
| Dataset, bucket, topic, Composer, Dataplex, per-source SA | lic-data-platform-resources | root `*_resources.tf`, `source_infrastructure.tf`, `modules/` | `<layer>_resources.tf`; env wiring in `dev/main.tf`, `prd/main.tf` |
| Grant an app/group BigQuery access | lic-data-platform-resources | `dev/`, `prd/`, `guides/` | `dev/external_bigquery_consumers.tf`, `guides/EXTERNAL_BIGQUERY_CONSUMERS.md` |
| Data share destinations | lic-data-platform-resources | `dev/`, `prd/` | `data_share_destinations.tf` |
| Which branch deploys where; trigger or TF_VAR change | lic-cicd-pipelines | root | `main.tf:1119-1943` (data platform block) |
| Terraform state location | per README / trigger | n/a | resources `README.md:524-547`; patterns: `terraform_backend_config` in `lic-cicd-pipelines/main.tf` |
| Analytics Hub | lic-data-analytics-hub | `dev/`, `prd/` | see `analytics-hub.md` digest |
| Contracts, DB ingestion, orchestration, API ingestion, data share pattern, file ingestion | the matching repo | `terraform/`, `src/`, `dags/` | that repo's digest (`release/*` -> dev, `main` -> prd) |
| Platform strategy or history | L/docs | top level | `dp-strat-ops-technical-data-platform-strategy.md`; `2026-04-23-dev-to-prod-promotion-gap.md` (not read) |
| Legacy Terraform layout | gcp-data-platform/lic-data-platform (STALE 2025-10) | `dev/`, `prd/` | `README.md` (do not edit from it) |
| Existing skill claims | lic-cursor-rules | `domains/data-platform/` | `skills/lombard-data-platform/canonical/SKILL.md` (section 11 lists what is wrong) |
