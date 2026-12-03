# Digest: orchestration (Composer/Airflow DAG generation), data contracts and dbt, as built

Evidence digest for an agent skill. Citations are `repo/path:line`. `ORCH/` = `gcp-data-platform/lic-data-orchestration`, `CON/` = `gcp-data-platform/lic-data-contracts`, `DBT/` = `gcp-data-platform/lic-data-dbt`, `DOCS/` = `lombard/docs`. Anything not confirmed is marked UNVERIFIED.

## 0. Provenance and limits

- **Checkout facts** (orchestrator table): ORCH `release/1.2` HEAD `eec50fe`, clean, last commit 2026-12-03; CON `release/1.2` HEAD `2081e95`, clean; DBT `main` `d17e45f`, **stale (2025-10-16)**. Note: the `.git` ref files in ORCH show local branches named `lic-release/1.2` and `lic-main` (`ORCH/.git/refs/heads/lic-release/1.2`, `ORCH/.git/refs/heads/lic-main`), so the real branch naming may carry a `lic-` prefix: UNVERIFIED which is checked out; I did not run git.
- Read so far (ORCH): `README.md`, `scripts/README.md`, `dags/ingestion_configs/README.md`, `dags/api_ingestion_configs/README.md`, `scripts/generate_jdbc_source_ingestion_dags.py`, `scripts/generate_api_source_ingestion_dags.py`, `scripts/validate_ingestion_configs.py`, both DAG templates, `dags/marshall_surety_ingestion.py` (head only), `dags/utils/{constants,ingestion_config,gcs_to_bq_utils,data_contract_utils,run_gate}.py`.
- **Not read yet** (updated below as I go): see end of this section.
- ORCH has **no `docs/` directory** on disk although `dags/ingestion_configs/README.md:119` links `docs/reload_table_walkthrough.md` and `dags/api_ingestion_configs/README.md:129-130` names `run-gate-implementation-plan.md` and `adaptive-onboarding-guide.md` (Glob `docs/**/*.md` found nothing). Treat those references as dangling.
- No CLAUDE.md/AGENTS.md at the ORCH root (Glob of top-level names found `README.md`, `pyproject.toml` only).

## 1. What it is and where it sits

`lic-data-orchestration` is the Airflow (Cloud Composer) DAG repo: "DAGs managed by Apache Airflow ... run on Google Cloud Composer and integrate with Google Dataproc, Google Cloud Run, and dbt Cloud" (`ORCH/README.md:3`). It holds (a) per-source ingestion DAGs that are **generated from YAML configs and then committed**, (b) hand-written utility/ops DAGs, (c) Data Share (outbound) DAGs, (d) a small `terraform/` folder (section 6).

Pipeline shape per ingestion source: source -> raw GCS bucket (Avro for JDBC, NDJSON `*.jsonl.gz` for API) -> BigQuery bronze dataset (load job in Airflow) -> bronze metadata refresh (`update_bronze_bigquery_table`). JDBC extraction runs as a PySpark job on an ephemeral Dataproc cluster (`ORCH/scripts/templates/jdbc_ingestion_dag_template.py:147-171,236-261`); API extraction runs as a Cloud Run Job (`ORCH/scripts/templates/api_ingestion_dag_template.py:366-372`). The extraction code itself lives in `lic-data-ingestion` / `lic-data-api-ingestion` (see `digests/db-ingestion.md`, `digests/api-ingestion.md`); this digest covers only the orchestration side.

## 2. Repo/file layout

| Path (under `ORCH/`) | Purpose |
| --- | --- |
| `dags/ingestion_configs/<source>/source_config.yaml` + `<schema>/<table>.yaml` | JDBC source + per-table config (`dags/ingestion_configs/README.md:5-24`) |
| `dags/api_ingestion_configs/<source>/source_config.yaml` + `<resource>.yaml` | API source + per-resource config. Sources on disk: adaptive, github-atom, sage-intacct, semarchy-mdm, sharepoint, weatherapi, zoho-books (Glob) |
| `dags/data_share_configs/<destination>/destination_config.yaml` + `<entity>.yaml` | Outbound Data Share configs (`mdm`, `zoho-egress` on disk) |
| `dags/<source>_ingestion.py`, `dags/<source>_api_ingestion.py` | **Generated** DAGs, committed (e.g. `dags/marshall_surety_ingestion.py`, `dags/adaptive_api_ingestion.py`) |
| `dags/mdm_data_share.py`, `dags/zoho_egress_data_share.py` | Generated Data Share DAGs |
| `dags/{airflow_monitoring,dbt_cloud_job_runner,dbt_cloud_targeted_model_build,delete_archived_bronze_table,recreate_bronze_table}.py` | Hand-written ops/dbt Cloud DAGs |
| `dags/utils/` | `constants.py`, `ingestion_config.py`, `gcs_to_bq_utils.py`, `data_contract_utils.py`, `bronze_bigquery_config.py`, `bigquery_table_config.py`, `gcs_utils.py`, `run_gate.py` (+ `run_gate_calendar.yaml` per README), `cloud_run_utils.py`, `dataproc_config.py`, `resilient_dataproc_operators.py`, `runtime_chunking.py`, `adaptive_scope_discovery.py`, `data_share_*.py`, `dbt_cloud_utils.py`, `slack_callbacks.py` (Glob) |
| `scripts/templates/{jdbc,api,data_share}_*_dag_template.py` | Jinja2 templates (data_share template present only as a stale `.pyc`; source not in Glob output: UNVERIFIED) |
| `scripts/generate_{jdbc_source_ingestion,api_source_ingestion,data_share}_dags.py`, `scripts/validate_{ingestion,api_ingestion,data_share}_configs.py`, `scripts/publish_data_share_configs.py` | Generators, validators, Data Share publisher (Glob) |
| `tests/dags/*`, `tests/scripts/*` | pytest suite (section 9) |
| `terraform/{main,variables,providers}.tf`, `terraform/README.md` | Terraform stub for publishing configs (section 6) |
| `.github/CODEOWNERS`, `.trunk/configs/*` | Code owners; Trunk lint configs (ruff, flake8, pylint, yamllint, tflint) |
| `pyproject.toml`, `poetry.lock` | Poetry deps (`ORCH/README.md:24-45`) |

## 3. How it works end to end

### 3.1 Source config -> DAG (JDBC). Never hand-written.
1. Operator adds/edits `dags/ingestion_configs/<source>/source_config.yaml` (required per-env keys `start_date`, `interval`, `cluster_size`, validated at `scripts/validate_ingestion_configs.py:514,533-544`).
2. `python scripts/generate_jdbc_source_ingestion_dags.py` scans every `dags/ingestion_configs/*/source_config.yaml` (`generate_jdbc_source_ingestion_dags.py:44-64`), renders `scripts/templates/jdbc_ingestion_dag_template.py` with Jinja2 (`:86-109`) and writes `dags/<source with - -> _>_ingestion.py` (`:75-79,118-119`). It strips the trunk-ignore header lines (`:112-115`). Optional `--config_file` regenerates one source, or all sources if the template path is passed (`:131-159`). The generator reads `cluster_size`, `interval`, `start_date`, optional `pool_slots` (`:89-108`).
3. The **generated file is committed**: e.g. `dags/marshall_surety_ingestion.py:54-67` has the literal env dicts copied from `dags/ingestion_configs/marshall-surety/source_config.yaml:1-15`. The JDBC template has **no "DO NOT EDIT" banner** (`jdbc_ingestion_dag_template.py:1-8`) whereas the API template does (`api_ingestion_dag_template.py:1-5`). Hand edits to a generated DAG are overwritten on regeneration (inferred from the generator writing the file with mode `w`, `generate_jdbc_source_ingestion_dags.py:118`).
4. At parse time the DAG calls `discover_source_configs(SOURCE_NAME)` (`jdbc_ingestion_dag_template.py:74`), which walks `dags/ingestion_configs/<source>/<schema>/*.yaml` and builds one `TableConfig` per file; the **file stem is the source table name** and the directory is the source schema (`dags/utils/ingestion_config.py:92-115`). A YAML parse error is logged and the table is silently skipped (`ingestion_config.py:124-125`), so a broken table YAML drops the table from the DAG instead of failing parse: trap.
5. Per table the DAG builds a parallel branch (`jdbc_ingestion_dag_template.py:180-343`): `sync_dataproc_pool` -> `create_dataproc_cluster` -> `submit_ingest_job__<schema>__<table>` (pool `<source>-pool`, 3 h timeout) -> `check_gcs_data__...` -> `load_gcs_to_bq__...` (WRITE_APPEND) -> `update_bronze_bigquery__...` -> optional `cleanup_reload_snapshots__...` (only when `reload_table is True`) -> `delete_dataproc_cluster` (trigger `ALL_DONE`, emits an Airflow `Dataset` `<ORCHESTRATION_BUCKET_URL>/airflow_datasets/<source>`, `:157-171`). Dag id `<source>-ingestion`, `catchup=False`, `max_active_runs=1`, `is_paused_upon_creation=True`, default retries 2 (`:93-104`; `dags/utils/constants.py:28-33`).
6. The Spark job receives the whole table config as `--config <json>` plus the contracts bucket, telemetry dataset and run ids (`jdbc_ingestion_dag_template.py:194-233`). Contract validation and telemetry writes happen **inside that job**, not in the DAG (see 3.4/3.5).

### 3.2 Source config -> DAG (API)
1. `dags/api_ingestion_configs/<source>/source_config.yaml` has per-env `start_date`, `schedule_interval`, `concurrency`, optional `run_gate` (`dags/api_ingestion_configs/README.md:30-37`).
2. `python scripts/generate_api_source_ingestion_dags.py [--config_file ...]` renders `scripts/templates/api_ingestion_dag_template.py` to `dags/<source with - -> _>_api_ingestion.py` (`generate_api_source_ingestion_dags.py:120-125,153-181`). It renders the run-gate scaffolding if **either** env has `run_gate.enabled` (`:142-145`) and the Adaptive scope-discovery imports only if some resource uses `auth_type: adaptive_credentials` or an `adaptive_*` scoping type (`:41-79`).
3. DAG id `<source>-api-ingestion` (`api_ingestion_dag_template.py:74`). Per resource YAML (all `*.yaml` except `source_config.yaml`, recursive; resource name = relative path without suffix, `ingestion_config.py:186-191`): `fetch_scopes` -> mapped `submit_api_job` (Cloud Run Job via `CloudRunExecuteJobOperator`, pool `<source>-pool`) -> `validate_contract` -> `check_quarantine_threshold` (BigQuery check) -> `check_gcs_data` -> mapped `load_gcs_to_bq` (WRITE_APPEND) -> `update_bronze_bigquery` -> `publish_dataset` (`ALL_DONE`, Dataset `.../airflow_datasets/<source>-api`) (`:155-517`).
4. Cloud Run Job name comes from `get_job_name(SOURCE_NAME)` (`api_ingestion_dag_template.py:48`; implementation in `dags/utils/cloud_run_utils.py`, not yet read: UNVERIFIED how it resolves `API_INGESTION_CLOUD_RUN_JOB_NAMES`, `constants.py:72-76`).

(Sections 3.3 run gate, 3.4 bronze load, 3.5 contract gate and telemetry follow; sections 4-12 are being filled in.)

## 4. How to make the common changes
## 5. Config keys and contracts
## 6. Environments, branches and deploy path
## 7. IAM, service accounts, secrets (locations only)
## 8. Invariants and traps
## 9. Tests and local validation
## 10. In-flight work and doc/code contradictions
## 11. Stale or wrong claims in lic-cursor-rules
## 12. Open questions (UNVERIFIED)
