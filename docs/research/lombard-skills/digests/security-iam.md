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

## 4. How to make the common changes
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
