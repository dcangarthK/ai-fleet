# Digest: security, IAM, service accounts, secrets and data governance (Lombard data platform), as built

Evidence digest for an agent skill. Citations are `repo/path:line`. `R/` = `lic-data-platform-resources`, `PF/` = `lic-data-platform-project-factory`, `CI/` = `lic-cicd-pipelines`, `CR/` = `lic-cursor-rules`. Anything not confirmed is marked UNVERIFIED.

## 0. Provenance and limits

- **R/** checkout is branch `feature/semarchy-data-load-tests`, 3 uncommitted files (orchestrator checkout table). Everything cited from R/ is therefore **IN FLIGHT** relative to what is deployed; I could not run git, so I cannot say which of the 3 files are dirty or which lines differ from `dev`/`main`. Treat every R/ line number as "as on this checkout".
- **PF/** is `main` @ d724799, clean (checkout table): treat as the deployed shape.
- Read so far (full text): `R/bigquery_table_consumer_iam.tf`, `R/data_governance_resources.tf`, `R/variables.tf:470-700`, `R/main.tf:15-172`, `R/data_warehouse_resources.tf:15-242`, `R/source_infrastructure.tf:1-200`, `R/modules/data_share_destination/main.tf:1-170`, `R/modules/api_source/main.tf:1-130`, `R/dev/main.tf`, `R/dev/external_bigquery_consumers.tf` (head + grep of active lines), `R/guides/EXTERNAL_BIGQUERY_CONSUMERS.md`, `PF/dev.tf`, `PF/db_ingestion_sa.tf`, `PF/db_ingestion_sa_iam.tf`, `PF/custom_roles.tf`, `PF/gcs-outputs.tf`, `PF/data/projects/dev/dev-dmt-dp-dil.yaml`, `PF/data/projects/dev/dev-dmt-dp-dwh.yaml:205-318`.
- Not yet read when this section was last updated: see section 12 (kept current). No secret values were opened; only Terraform that names secret ids.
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
## 6. Environments, branches and deploy path

Partial (stopped at time cap). README says developers never run Terraform locally; init/plan/apply run in Cloud Build after merge to `main` (`CI/README.md:19,49`). Pipelines are `lic-cicd-module-iac-pipeline` module blocks, each with a `service_account` and `branch` (`CI/main.tf:34-48`, `:94-108`). Bootstrap SA `lic-prd-bootstrap-0` runs the management, project-factory (repo name `lic-project-factory`), bootstrap pipelines (`CI/main.tf:19,47,194`). `lic-dev-resman-pf-0` is the dev data-platform deploy SA (`R/dev/main.tf:25,274`); `lic-prd-resman-dppf-0` the prd one (`PF/prd.tf:51`). The CI/ pipeline blocks for `lic-data-platform-resources` and PF were NOT located before the stop: UNVERIFIED which pipeline applies them.
## 7. IAM, service accounts, secrets (locations only)
## 8. Invariants and traps
## 9. Tests and local validation
## 10. In-flight work and doc/code contradictions
## 11. Stale or wrong claims in lic-cursor-rules
## 12. Open questions (UNVERIFIED)

Sections 4, 5, 7, 8, 9, 10, 11 are NOT written; run stopped at cap. Still to do: `CI/main.tf` data-platform pipeline blocks; `R/data_share_resources.tf:591` (`google_bigquery_dataset_access`) and `R/modules/data_share_destination`; `R/prd/external_bigquery_consumers.tf`; `R/README.md`, `RESOURCE_REFERENCE.md`; `CR/domains/data-platform` IAM claims; `lic-modules` `bigquery-dataset` `iam` (authoritative?) source, not on disk.
Leads found: key `"finance_si_data_studio_read "` has a trailing space (`R/dev/external_bigquery_consumers.tf:327`), so renaming it recreates bindings; `PF/data/projects/dev/dev-dmt-dp-dwh.yaml:211` references a prd dbt SA; `R/data_warehouse_resources.tf:163-164` warns against a parallel `dataset_iam_member` beside the authoritative `iam` map; `R/data_governance_resources.tf:83-84` says the per-tag binding replaces the whole member list; INT64 salt secret ignores `secret_data` changes (`:359-361`).
