# Digest: security, IAM, service accounts, secrets and data governance (Lombard data platform), as built

## Contents

- 0. Provenance and limits
- 1. What it is and where it sits
- 2. Repo/file layout (security-relevant files only)
- 3. How it works end to end
- 3a. IAM resource inventory in R/ (authoritative vs additive)
- 3b. The silver_mdm incident rule (2026-12-03, t-9120b283)
- 4. How to make the common changes
- 4a. Consumer map shape and keys
- 4b. Common changes (recipes)
- 5. Config keys/contracts
- 6. Environments, branches and deploy path (who may apply Terraform)
- 7. IAM, service accounts, secrets (locations only)
- 7a. Secret lifecycle
- 7b. Service account classes
- 7c. jobUser / dataViewer placement rules (from code)
- 7d. Network
- 8. Invariants and traps
- 9. Tests and local validation
- 10. In-flight work and doc/code contradictions
- 11. Stale or wrong claims in lic-cursor-rules (branch `feature/lic-engineering-context`, 2026-09-03)
- 12. Open questions (UNVERIFIED)

Evidence digest for an agent skill. Citations are `repo/path:line`. `R/` = `lic-data-platform-resources`, `PF/` = `lic-data-platform-project-factory`, `CI/` = `lic-cicd-pipelines`, `CR/` = `lic-cursor-rules`. Anything not confirmed is marked UNVERIFIED.

## 0. Provenance and limits

- **R/** checkout is branch `feature/semarchy-data-load-tests`, 3 uncommitted files (orchestrator checkout table). Everything cited from R/ is therefore **IN FLIGHT** relative to what is deployed; I could not run git, so I cannot say which of the 3 files are dirty or which lines differ from `dev`/`main`. Treat every R/ line number as "as on this checkout".
- **PF/** is `main` @ d724799, clean (checkout table): treat as the deployed shape.
- Read so far (full text): `R/bigquery_table_consumer_iam.tf`, `R/data_governance_resources.tf`, `R/variables.tf:470-700`, `R/main.tf:15-172`, `R/data_warehouse_resources.tf:15-242`, `R/source_infrastructure.tf:1-200`, `R/modules/data_share_destination/main.tf:1-170`, `R/modules/api_source/main.tf:1-130`, `R/dev/main.tf`, `R/dev/external_bigquery_consumers.tf` (head + grep of active lines), `R/guides/EXTERNAL_BIGQUERY_CONSUMERS.md`, `PF/dev.tf`, `PF/db_ingestion_sa.tf`, `PF/db_ingestion_sa_iam.tf`, `PF/custom_roles.tf`, `PF/gcs-outputs.tf`, `PF/data/projects/dev/dev-dmt-dp-dil.yaml`, `PF/data/projects/dev/dev-dmt-dp-dwh.yaml:205-318`.
- Round 3 additions read: grep of all IAM resources in `R/**/*.tf`; `R/dev/external_bigquery_consumers.tf:1-60,262-425`; `R/bigquery_table_consumer_iam.tf` (all); `R/modules/raw_source/main.tf:84-97`; `R/modules/api_source/main.tf:92-115`; `R/modules/data_share_destination/main.tf:128-160`; `CI/main.tf:1120-1210` plus SA-line grep; CR `identity-iam-and-secrets.md` (grep only), `repository-and-branching.md:40-90`. Not read: see section 12. No secret values were opened; only Terraform that names secret ids.
- No terraform, gcloud or bq was run. Nothing is verified against live GCP.

## 1. What it is and where it sits

Security on this platform is **Terraform-declared, in two repos plus a pipeline repo**:

- `PF/` creates the GCP **projects** and their **IAM + automation service accounts** from per-project YAML, using module `lic-modules//project-factory-v2?ref=v1.0.1-additive-iam` with `iam_authoritative = false` (`PF/dev.tf:21-23`, `PF/prd.tf:21-23`). It publishes project ids/numbers and SA emails as JSON to a GCS outputs bucket (`PF/gcs-outputs.tf:111-159`).
- `R/` reads those JSON files (`R/dev/main.tf:32-40`) and creates everything inside the projects: per-source SAs, BigQuery/GCS/secret IAM, policy tags, masking policies, Dataplex, data-share runtimes.
- `CI/` holds the pipelines that apply them (section 6, to be filled).

Eight data-platform projects per env: data lake `dlh`, ingestion `dil`, orchestration `orc`, transformation `trf`, DWH landing `dwh-lnd` (dev only), data warehouse `dwh`, governance `gov`, data share `dsh` (`R/dev/main.tf:76-85`, keys equal PF YAML file names).

## 2. Repo/file layout (security-relevant files only)

| Path | What it holds |
| --- | --- |
| `PF/data/projects/{dev,prod}/*.yaml` | Per project: `iam_by_principals` (humans/groups/SAs), `iam` (role -> short SA names), `automation.service_accounts`, `automation.buckets`, `shared_vpc_service_config` |
| `PF/dev.tf`, `PF/prd.tf` | Module calls; `terraform_deployment` principal per env |
| `PF/db_ingestion_sa.tf` | "Short-named" SAs created with `google_service_account` (hard-coded map) |
| `PF/db_ingestion_sa_iam.tf` | Hard-coded role list for those short-named SAs |
| `PF/custom_roles.tf` | `DPSecretManagerCustomRole` (no payload read) |
| `PF/gcs-outputs.tf` | Writes `service-accounts.json`, `dev-projects.json` etc. |
| `R/main.tf` | `iam_principals` map, Shared VPC bindings |
| `R/source_infrastructure.tf` | Per-source module calls + per-source SA project IAM |
| `R/modules/raw_source/`, `R/modules/api_source/` | Per-source SAs, secret, raw bucket, bronze dataset |
| `R/modules/data_share_destination/` | Per-destination runtime SA, share dataset, archive bucket, credentials secret |
| `R/bigquery_table_consumer_iam.tf` | External-consumer table/dataset/jobUser IAM (`_member`, additive) |
| `R/{dev,prd}/external_bigquery_consumers.tf` | The consumer map `local.external_bq_consumers` |
| `R/data_governance_resources.tf` | Policy-tag taxonomy, masking, masked readers, INT64 salt secret, Dataplex |
| `R/data_warehouse_resources.tf` | Composer/dbt project IAM, authorized MVs (`google_bigquery_dataset_access`) |
| `R/variables.tf:482-699` | `data_catalog_tags`, masked readers, consumer var + validations |
| `R/guides/EXTERNAL_BIGQUERY_CONSUMERS.md`, `INT64_CUSTOM_MASKING.md`, `DATA_OWNER_ONBOARDING_CHECKLIST.md` | Human docs |

## 3. How it works end to end

1. PF YAML declares a project and its `automation.service_accounts` (e.g. `rw`, `ro`, `fi`, `gra`, `dbt`, `ifr`, `lksf`) living in the automation project named in `automation.project` (`PF/data/projects/dev/dev-dmt-dp-dil.yaml:354-370`). Email format is `<prefix>-<project_key>-<sa_name>@<automation_project>.iam.gserviceaccount.com` (`PF/gcs-outputs.tf:85-99`).
2. PF's `iam:` block maps role -> list of those short SA names (`PF/data/projects/dev/dev-dmt-dp-dil.yaml:247-345`).
3. A second class of SAs ("short-named", e.g. `cloud-composer`, `trans-dataflow`, `dwh-dbt-sa`) is created by plain `google_service_account` from a hard-coded map (`PF/db_ingestion_sa.tf:17-53,68-73`), and their roles are a **second hard-coded map**, not read from YAML despite the comment (`PF/db_ingestion_sa_iam.tf:12-41,55-60`). The file says the map "must match YAML iam:" (`:12`).
4. All SA emails go into `service-accounts.json` keyed `<project_key>/<sa_name>` (`PF/gcs-outputs.tf:103-108,144-149`).
5. R/ reads them: `automation_service_accounts` (`<proj>/rw`, `/ro`) and `project_service_accounts` (`ingestion.fi`, `orchestration.cloud_composer`, `data_warehouse.dwh_dbt_sa = dev-dmt-dp-dwh/dbt`, ...) (`R/dev/main.tf:109-155`). `iam_principals` turns them into member strings (`R/main.tf:46-102`).
6. R/ creates **per-source SAs** for each entry of `db_data_sources` and `api_data_sources` (`R/dev/main.tf:248-268`; `R/source_infrastructure.tf:18-38,157-188`):
   - JDBC source: `dataproc_service_account` + `cloud_function_service_account` + a `<source>-sql-server-credentials` secret readable by the Dataproc SA (`R/modules/raw_source/main.tf:33-96`, `locals.tf:4`).
   - API source: `<source>-cr-sa` (Cloud Run, in ingestion project) + `<source>-cf-sa` (in transformation project) + `<source>-api-credentials` secret (`R/modules/api_source/main.tf:53-127`, `locals.tf:6`).
7. Per-source SA project IAM and Composer impersonation grants are separate `for_each` resources in `R/source_infrastructure.tf:43-151,190-260`.
8. Governance: tags are declared once in `var.data_catalog_tags`; masking policies, external-consumer defaults and masked-reader bindings derive from it (`R/variables.tf:482-495`, `R/data_governance_resources.tf:35-125`).
9. Consumers: `local.external_bq_consumers` -> `bigquery_external_table_consumers_effective = merge(expanded, var.bigquery_external_table_consumers)` -> module resources `google_bigquery_table_iam_member` / `google_bigquery_dataset_iam_member` / `google_project_iam_member` (`R/bigquery_table_consumer_iam.tf:75-97`; `R/dev/external_bigquery_consumers.tf:424`; `R/guides/EXTERNAL_BIGQUERY_CONSUMERS.md:75-84`).

(Sections 4 to 12 below are being filled incrementally.)

### 3a. IAM resource inventory in R/ (authoritative vs additive)

Grep of `resource "google_.*iam|dataset_access"` over `R/**/*.tf` (all line numbers as on the IN FLIGHT checkout). No `*_iam_binding` and no `*_iam_policy` resource exists in R/ (grep returned none).

| Resource type | Mode | Where (file:line) |
| --- | --- | --- |
| `google_project_iam_member` | additive | `R/source_infrastructure.tf:61-146,204-253`; `R/bigquery_table_consumer_iam.tf:92` (jobUser); `R/main.tf:167` (shared VPC); `R/data_warehouse_resources.tf:22-43,204-210`; `R/data_governance_resources.tf:295-316`; `R/cloud_composer.tf:228-290`; `R/data_lake_resources.tf:43`; `R/ingestion_resources.tf:134`; `R/data_share_resources.tf:51,385`; `R/data_share_deployment_evidence.tf:168,187`; `R/modules/data_share_destination/main.tf:18` |
| `google_service_account_iam_member` | additive | `R/source_infrastructure.tf:43,50,190,197` (Composer actAs/tokenCreator on source SAs); `R/ingestion_resources.tf:118`; `R/data_share_resources.tf:38`; `R/modules/data_share_destination/main.tf:10` |
| `google_bigquery_dataset_iam_member` | additive | `R/bigquery_table_consumer_iam.tf:84` (consumers); `R/data_share_resources.tf:101`; `R/data_share_deployment_evidence.tf:109`; `R/modules/data_share_destination/main.tf:49,59,68` |
| `google_bigquery_table_iam_member` | additive | `R/bigquery_table_consumer_iam.tf:75` |
| `google_bigquery_dataset_access` | additive (one access entry per resource; cannot import or adopt an existing entry, see 3b) | `R/data_warehouse_resources.tf:142` (`authorized_mv`); `R/data_share_resources.tf:591` (`data_share_publication`) |
| `google_bigquery_datapolicy_data_policy_iam_member` | additive | `R/data_governance_resources.tf:466` (masked readers) |
| `google_storage_bucket_iam_member` | additive | `R/data_share_deployment_evidence.tf:146`; `R/data_warehouse_resources.tf:230,238`; `R/modules/data_share_destination/main.tf:106,112,118` |
| `google_secret_manager_secret_iam_member` | additive | `R/data_governance_resources.tf:364`; `R/modules/data_share_destination/main.tf:151` |
| `google_artifact_registry_repository_iam_member` | additive | `R/ingestion_resources.tf:141,149`; `R/source_infrastructure.tf:260`; `R/data_share_resources.tf:59,68` |
| `google_project_iam_custom_role` | role definition | `R/data_governance_resources.tf:287`; `R/data_share_deployment_evidence.tf:94,133,154,176`; `R/data_share_resources.tf:228,241,374` |
| **Module `iam = {role = [members]}`** (lic-modules `bigquery-dataset`, `secret-manager`, `gcs` etc.; module source NOT on disk, so semantics UNVERIFIED but R/ comments call it authoritative) | **authoritative per role** | `R/data_warehouse_resources.tf:165` ("Single authoritative binding for roles/bigquery.dataEditor", comment `:163-164`); `R/data_governance_resources.tf:79-92` (policy tag `iam`, "one authoritative"); `:231,241,251`; `R/data_lake_resources.tf:35`; `R/orchestration_resources.tf:111`; `R/modules/raw_source/main.tf:12,27,39,67,92`; `R/modules/api_source/main.tf:37,48,59,81,98`; `R/data_governance_resources.tf:486` (`dataplex_lake_iam`) |
| Module `iam_bindings_additive` | additive | `R/data_governance_resources.tf:270` |

Rule of thumb (from the code): `*_iam_member` and `iam_bindings_additive` add one member and leave others alone. Module `iam` maps own the whole role on that resource: any member not in the map is removed on apply. Never put a `*_iam_member` for the same role on a resource that has an `iam` map entry for it (`R/data_warehouse_resources.tf:163-164`).

### 3b. The silver_mdm incident rule (2026-12-03, t-9120b283)

Rule (from the master instructions, not re-verified by me): moving an existing grant between `google_bigquery_dataset_iam_member` and `google_bigquery_dataset_access` cannot be imported or adopted; apply failed with "existing object already found". Need a proven migration path (`moved`/`import`/`removed`, no destroy-then-create gap) before merging such a change.

Current code on this checkout: the only `silver_mdm` reference in R/ is the `ext_semarchy` consumer: `datasets_with_table_role = ["bronze_sam","silver_mdm"]`, role `roles/bigquery.dataViewer`, member `group:gcp-sso-ext-semarchy@lombardins.com` (`R/dev/external_bigquery_consumers.tf:276-283`). `datasets_with_table_role` expands to `dataset_grants` (`:418-421`), which becomes `google_bigquery_dataset_iam_member.external_consumer` (`R/bigquery_table_consumer_iam.tf:84-90`), key `ext_semarchy|silver_mdm|roles/bigquery.dataViewer|<idx>` (`:55`). So **it uses `google_bigquery_dataset_iam_member` now** (additive). There is no `google_bigquery_dataset_access` for `silver_mdm` in R/ (grep of `silver_mdm` in `*.tf,*.md`: one hit). The checkout is IN FLIGHT, so whether `main` still has the `_iam_member` form, or whether the incident change was reverted, is UNVERIFIED. The `dataset_access` type is used here only for authorized materialised views and data-share publication (`R/data_warehouse_resources.tf:142`, `R/data_share_resources.tf:591`). Never convert consumer grants to `dataset_access`.

## 4. How to make the common changes

### 4a. Consumer map shape and keys

Edit only `R/dev/external_bigquery_consumers.tf` (dev) or `R/prd/external_bigquery_consumers.tf` (prd): "Edit this file only; main.tf stays stable" (`dev/external_bigquery_consumers.tf:15`). Add an entry to `local.external_bq_consumers` (`:267`). Fields:

| Field | Meaning | Cite |
| --- | --- | --- |
| key (map key) | Consumer id; becomes part of every `for_each` key | `R/bigquery_table_consumer_iam.tf:36,55`; `R/dev/external_bigquery_consumers.tf:393-394` |
| `service_account_email` | Misnamed: accepts `serviceAccount:`, `group:`, `user:` prefix or a bare SA email (bare gets `serviceAccount:`); empty string = consumer skipped | `R/bigquery_table_consumer_iam.tf:20-28` |
| `grant_project_job_user` | true gives `roles/bigquery.jobUser` on the DWH project to that member (one binding per distinct member) | `:68-72,92-97` |
| `role` | default role for table and `datasets_with_table_role` grants (default dataViewer) | `dev/...:405,419` |
| `tables_by_dataset` | `{dataset = [tables]}`, table-level IAM on the DWH project only | `dev/...:19,401-407` |
| `cross_project_grants` | `[{project, dataset_id, table_id, role?}]` table grants in another project (e.g. dil) | `dev/...:20-21,410-415` |
| `datasets_with_table_role` | dataset ids, dataset-level IAM with `role`; DWH project only | `dev/...:22,419` |
| `dataset_grants` | `[{dataset_id, role, project?}]` explicit dataset-level grants | `dev/...:23,420` |
| `policy_tag_fine_grained_reader_tags` / `policy_tag_masked_reader_tags` | optional override; null/omit inherits tags by `default_consumer_access` | `dev/...:24-27,397-398`; `R/data_governance_resources.tf:59-69,104` |

Merge: `merge(expanded, var.bigquery_external_table_consumers)`, so tfvars wins on a duplicate key (`dev/...:424`; `prd/external_bigquery_consumers.tf:28`).

Why keys must not be renamed: the consumer key and index are the `for_each` key of each IAM resource (`R/bigquery_table_consumer_iam.tf:36-37,55-56`). A rename destroys the old binding and creates a new one (a window with no access, or a failure if the new one already exists). The `idx` suffix is also positional: reordering `dataset_grants` or `tables_by_dataset` entries changes keys (`:36,55`). Non-DWH grants have a different key shape (project segment) so legacy DWH keys stay stable (`:34-37`). Trap: dev key `"finance_si_data_studio_read "` has a trailing space (`R/dev/external_bigquery_consumers.tf:327`); it is a live key, copy it exactly, do not "fix" it in the same change as other work. Whether prd has the same key: UNVERIFIED.

Table-level vs dataset-level: table-level needs `tables_by_dataset` (and, to see the dataset in Explorer, a `metadataViewer` dataset grant, `dev/...:352-357`). Dataset-level uses `datasets_with_table_role` (one role for all) or `dataset_grants` (per-dataset role). Dataset-level `dataViewer` on a dataset gives all current and future tables.

Masked vs fine-grained reader: the data grant (dataViewer) only gives table access. Reading tagged columns unmasked needs `roles/datacatalog.categoryFineGrainedReader` on the policy tag (`R/data_governance_resources.tf:32,65-69,87-92`); masked reading needs the masked-reader role on the data policy (`R/data_governance_resources.tf:466`). By default every consumer inherits tags whose `default_consumer_access` is `fine_grained` (internal, public in the default map: `R/variables.tf:504-518`) as fine-grained and `masked` tags as masked (`:529-581`). To let a consumer see pii unmasked, set `policy_tag_fine_grained_reader_tags = ["internal","public","pii"]` (example `dev/...:334,344`). Caution: the tag binding replaces the whole member list for that role (`R/data_governance_resources.tf:83-84`); a consumer who is in the map is merged in, a human added by hand in the console is removed on apply.

## 4b. Common changes (recipes)

1. **Add a consumer**: add an entry in the file above using the shape in 4a; copy a neighbour, e.g. `ext_semarchy` (`dev/...:276-283`). Group principals are `group:<name>@lombardins.com`. Do dev first, then prd. Check `R/guides/EXTERNAL_BIGQUERY_CONSUMERS.md` (read before, `:75-84`).
2. **Add a policy tag**: add a key to `var.data_catalog_tags` (`R/variables.tf:482`, default map `:503-585`; the actual value may be overridden in tfvars: UNVERIFIED). Set `default_consumer_access` (validated `:592`, one of fine_grained/masked/none) and exactly one of `masking_type` or `masking_routine` (mutually exclusive, `:487-490`). Masking policies, consumer defaults and masked-reader IAM derive from it (`:493-494`; `R/data_governance_resources.tf:59-125`). Then tag columns in the dbt/contract layer (UNVERIFIED which repo).
3. **Add a source SA**: add the source to `db_data_sources` or `api_data_sources` in `R/dev/main.tf` (`:248-268`); the module creates the SAs and secret container (`R/modules/raw_source/main.tf:33-96`; `R/modules/api_source/main.tf:53-127`) and `R/source_infrastructure.tf` loops `for_each` over sources to add project roles (`:43-151,190-260`). Do not hand-write a per-source `google_project_iam_member`.
4. **Rotate a secret**: Terraform creates only the container; value is set out of band (see 7a). Add a new version in Secret Manager; no Terraform change. The INT64 salt is the one value Terraform sets and it has `ignore_changes` on `secret_data` (`R/data_governance_resources.tf:359-361`): changing it in TF does nothing, and changing the salt changes every masked hash (impact UNVERIFIED beyond `R/guides/INT64_CUSTOM_MASKING.md`, not re-read).
5. **Grant a human group read on a dataset**: add a consumer entry with `service_account_email = "group:<g>@lombardins.com"`, `role = "roles/bigquery.dataViewer"`, `datasets_with_table_role = [<dataset>]`, `grant_project_job_user = true` (example `gra_business_reporting`, `dev/...:268-275`). Do NOT use the module `iam` map for the dataset (authoritative, would remove others; `R/data_warehouse_resources.tf:163-164`). For humans at project level, PF YAML `iam_by_principals` is the place (`PF/data/projects/dev/*.yaml`, section 2); not re-verified here.

## 5. Config keys/contracts

| Key | Where consumed / validated |
| --- | --- |
| `external_bq_consumers.<key>.{service_account_email, role, tables_by_dataset, cross_project_grants, datasets_with_table_role, dataset_grants, grant_project_job_user, policy_tag_*_reader_tags}` | expansion `R/dev/external_bigquery_consumers.tf:393-424`; IAM `R/bigquery_table_consumer_iam.tf:19-97`; variable type `R/dev/variables.tf:223-224` (prd `R/prd/variables.tf:221-222`) |
| `data_catalog_tags.<tag>.{description, iam, masking_type, masking_routine, default_consumer_access}` | declared `R/variables.tf:482-502`; `default_consumer_access` validated `:592-594`; derived lists `R/data_governance_resources.tf:59-69,104` |
| data-share `policy_tag_fine_grained_reader_tags` | validated against `data_catalog_tags` and `fine_grained`: `R/variables.tf:343-363` |
| `db_data_sources`, `api_data_sources` | `R/dev/main.tf:248-268` |
| `network_config` (null = no shared VPC) | `R/main.tf:137` |

## 6. Environments, branches and deploy path (who may apply Terraform)

- Nobody applies locally: pipelines own state, "Never `terraform apply` from a workstation" (`CR/domains/data-platform/reference/repository-and-branching.md:86`; `CI/README.md:19,49`). Apply runs in Cloud Build after merge to `main`.
- Pipelines are `lic-cicd-module-iac-pipeline` v4.0.3 blocks in `CI/main.tf`, SA paths in project `lic-prd-iac-core-0`.

| Pipeline | Repo, path | Cloud Build SA | Cite |
| --- | --- | --- | --- |
| `lic-dp-pf-pipeline` | `lic-data-platform-project-factory`, `main` (one pipeline deploys dev and prod YAML) | `lic-prd-bootstrap-0@lic-prd-iac-core-0` | `CI/main.tf:1128-1137` |
| `lic-dp-resources-dev-pipeline` | `lic-data-platform-resources`, `iac_code_path = dev/`, `main` | `lic-prd-bootstrap-0@lic-prd-iac-core-0` | `CI/main.tf:1154-1173` |
| `lic-dp-resources-prod-pipeline` | same repo, `iac_code_path = prd/`, `main` | `lic-prd-bootstrap-0@lic-prd-iac-core-0` | `CI/main.tf:1186-1206` |
| org project factory | `lic-project-factory` | `lic-prd-bootstrap-0` | `CI/main.tf:45-47` |
| other resman pipelines | various | `lic-dev-resman-pf-0`, `lic-prd-resman-0`, `lic-prd-resman-net-0`, `lic-prd-resman-sec-0` | `CI/main.tf:107,135,163,224` |

- Both resources pipelines fire on every merge to `main`: "There is no branch that reaches dev alone" (`CR/.../repository-and-branching.md:62-64`). Stage by directory: edit `dev/` only, merge, verify, then `prd/` in a second PR (`:66-70`).
- Inside the roots a different principal is named: `R/dev/main.tf:25,274` uses `lic-dev-resman-pf-0`; `PF/prd.tf:51` `lic-prd-resman-dppf-0`. How the pipeline SA (`bootstrap-0`) relates to these (impersonation?) is UNVERIFIED.
- **Roles held by these SAs: UNVERIFIED** (granted in org/bootstrap stages not read; `CI/secrets.tf`, `provider.tf`, `variables.tf` mention `roles/` but I did not read them).
- PF is non-authoritative (`PF/dev.tf:23`) and R/ owns per-source IAM "deliberately, so project factory cannot overwrite it" (`CR/.../repository-and-branching.md:43-44`).

## 7. IAM, service accounts, secrets (locations only)

### 7a. Secret lifecycle

| Secret | Container created by | Value set by | Readers | Cite |
| --- | --- | --- | --- | --- |
| `<source>-sql-server-credentials` (JDBC) | `module secret_manager` (lic-modules `secret-manager` v34.1.0), ingestion project | Out of band: module call passes only name and locations, no value or version | Dataproc SA `secretAccessor` via module `iam` (authoritative for that role on that secret) | `R/modules/raw_source/main.tf:84-97` |
| `<source>-api-credentials` (API) | same module, ingestion project | Out of band (CR: `gcloud secrets versions add`, one JSON object, `versions/latest`: `CR/.../identity-iam-and-secrets.md:54-60`) | `<source>-cr-sa` and the Composer worker SA, uniformly for all sources | `R/modules/api_source/main.tf:92-127` (comment `:101-112`) |
| data-share destination `credentials` | `google_secret_manager_secret`, user-managed replica, data-share project | Out of band; `ignore_changes` at `:244`, README `:36` | runtime SA `secretAccessor` (additive) | `R/modules/data_share_destination/main.tf:132-156` |
| INT64 masking salt | Terraform, governance project | Terraform sets first `secret_data`, then `ignore_changes` | Terraform SA `secretAccessor` | `R/data_governance_resources.tf:359-364` |

Consequence: a new source's secret exists but is empty until someone adds a version; rotation = new version, no Terraform change. `PF/custom_roles.tf` defines `DPSecretManagerCustomRole` (no payload read); who holds it is UNVERIFIED.

### 7b. Service account classes
- PF automation SAs (`rw ro fi gra dbt ifr lksf`): `PF/data/projects/dev/dev-dmt-dp-dil.yaml:354-370`; emails `PF/gcs-outputs.tf:85-99`.
- PF short-named SAs (`cloud-composer`, `trans-dataflow`, `dwh-dbt-sa`): `PF/db_ingestion_sa.tf:17-53`; roles `PF/db_ingestion_sa_iam.tf:12-41` (second hard-coded map).
- Per-source SAs, roles and Composer actAs/tokenCreator: table 3a. JDBC Dataproc SA gets `compute.securityAdmin` (`R/source_infrastructure.tf:96`).
- Data-share runtime SA per destination: `R/modules/data_share_destination/main.tf:10-120`.

### 7c. jobUser / dataViewer placement rules (from code)
- `roles/bigquery.jobUser` is a **project-level** grant on the **data warehouse project**: consumers only when `grant_project_job_user = true` (`R/bigquery_table_consumer_iam.tf:92-97`); source SAs (`R/source_infrastructure.tf:138,146,218,246`); Composer (`R/data_warehouse_resources.tf:28`). dataViewer without jobUser can read but not run queries (role semantics, not tested).
- Consumer `dataViewer` is at **table** or **dataset** level, never project level (`R/bigquery_table_consumer_iam.tf:75-90`). Table-level grants do not make the dataset browsable: add `metadataViewer` at dataset level (`R/dev/external_bigquery_consumers.tf:352-357`).
- `dataEditor` for source SAs: project level on DWH for the API CF SA (`R/source_infrastructure.tf:130,239`); on dataset via the authoritative `iam` map (`R/data_warehouse_resources.tf:163-165`).
- Cross-project consumer grants use a `project` field; jobUser stays on DWH (`R/bigquery_table_consumer_iam.tf:16,39,58,94`).

### 7d. Network
- Shared VPC when `var.network_config != null` (`R/main.tf:137`): `roles/compute.networkUser`, `roles/composer.sharedVpcAgent` (`R/main.tf:19-35,167`); Composer depends on them (`R/cloud_composer.tf:220`). Else per-project `net-vpc`, `net-vpc-firewall` and a router (lic-modules v34.1.0) (`R/ingestion_resources.tf:52-96`; NAT purpose of the router UNVERIFIED).
- Subnets pass to Composer as env vars (`R/cloud_composer.tf:51-56,113-114,203-204`).
- Private IP, firewall to on-prem sources, VPN/Interconnect, VPC Service Controls: **UNVERIFIED, not found.** Grep for `internal_ip_only|private_ip|vpn|perimeter` in R/ `*.tf,*.md` hit only a "VPN connection (if required)" comment (`R/scripts/README.md:672`). Network pipeline `lic-prd-resman-net-0` (`CI/main.tf:163`) targets a repo not read.

## 8. Invariants and traps

1. Consumer keys are `for_each` keys; never rename or reorder (4a). Trailing-space key at `R/dev/external_bigquery_consumers.tf:327`.
2. Consumer grants stay `*_iam_member`. Never swap type to `google_bigquery_dataset_access` (3b); that type is only for authorized MVs and share publication (`R/data_warehouse_resources.tf:142`, `R/data_share_resources.tf:591`).
3. Never add a `*_iam_member` for a role a module `iam` map owns on the same resource (`R/data_warehouse_resources.tf:163-164`); an `iam` entry removes members added elsewhere.
4. Policy tag member list is replaced, not appended: console additions vanish (`R/data_governance_resources.tf:83-84`).
5. Per-source IAM lives in R/, never PF (`CR/.../repository-and-branching.md:43-44`).
6. Merge to `main` applies dev and prd together (section 6).
7. PF has two hard-coded SA maps that "must match YAML iam:" (`PF/db_ingestion_sa_iam.tf:12`); `PF/data/projects/dev/dev-dmt-dp-dwh.yaml:211` references a **prd** dbt SA from dev (intent UNVERIFIED).
8. Credential values never in Terraform; only the INT64 salt (7a).
9. jobUser is a set of members: two consumer keys with the same member share one binding (`R/bigquery_table_consumer_iam.tf:68-72`).
10. R/ checkout is IN FLIGHT: verify against `main` before copying line numbers.

## 9. Tests and local validation
`R/modules/data_share_destination/tests/data_share_destination.tftest.hcl:195` asserts the secret IAM binding. `variables.tf` validations enforce tag names and `default_consumer_access` (`R/variables.tf:343-363,592`). No test of the consumer map found; other tests UNVERIFIED (not searched).

## 10. In-flight work and doc/code contradictions
- R/ is on `feature/semarchy-data-load-tests` with 3 dirty files: every R/ cite is IN FLIGHT. The `ext_semarchy` consumer (`dev/external_bigquery_consumers.tf:276-283`) may be part of it (UNVERIFIED).
- CR says `cr-sa` has `secretAccessor` on its own secret (`CR/.../identity-iam-and-secrets.md:22`); code also grants the Composer SA (`R/modules/api_source/main.tf:98-127`). Trust code.
- `PF/db_ingestion_sa_iam.tf` comment says roles come from YAML; they come from a hard-coded map (section 3, step 3).
- Both resources pipelines use the same SA `lic-prd-bootstrap-0` (`CI/main.tf:1162,1195`); R/ comments name `resman-pf-0`: relationship UNVERIFIED.

## 11. Stale or wrong claims in lic-cursor-rules (branch `feature/lic-engineering-context`, 2026-09-03)

| CR claim | Status |
| --- | --- |
| `cr-sa`: secretAccessor on its own secret (`identity-iam-and-secrets.md:22`) | Incomplete: Composer SA too (`R/modules/api_source/main.tf:98-127`) |
| Dataproc SA roles incl. `compute.securityAdmin` (`:21`) | Matches `R/source_infrastructure.tf:96` |
| Per-source IAM only in resources repo (`repository-and-branching.md:43`) | Matches `R/source_infrastructure.tf:59` |
| Pipelines on `main`, dev/prd by `iac_code_path` (`:54,62-64`) | Matches `CI/main.tf:1163,1173,1196,1206` |
| Secrets read `versions/latest` (`identity-iam-and-secrets.md:54`) | UNVERIFIED (driver code not read) |
| Tags drive masking, `SHA256`/`DEFAULT_MASKING_VALUE` (`governance-and-classification.md:15,29`) | Consistent with `R/variables.tf:487-490`; omits `masking_routine` |

## 12. Open questions (UNVERIFIED)
1. Roles of `lic-prd-bootstrap-0`, `lic-dev-resman-pf-0`, `lic-prd-resman-dppf-0`; how the pipeline SA reaches the deploy SA.
2. Does `main` of R/ match this checkout for consumers and `silver_mdm`; was the t-9120b283 change reverted?
3. `lic-modules` `bigquery-dataset` / `secret-manager` `iam` semantics (assumed authoritative per role; source not on disk).
4. Network: private IP, firewall to on-prem, VPN, VPC-SC (7d).
5. `R/prd/external_bigquery_consumers.tf` active consumers (only header and `:125-166` seen); trailing-space key in prd.
6. Who holds `DPSecretManagerCustomRole`.
7. Not read: `R/README.md`, `RESOURCE_REFERENCE.md`, `INT64_CUSTOM_MASKING.md`, `CI/secrets.tf`.
