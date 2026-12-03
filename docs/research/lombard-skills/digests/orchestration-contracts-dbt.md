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

Cloud Run Job name resolution (answers the UNVERIFIED above): `get_job_name` is a plain dict lookup in the Airflow Variable `API_INGESTION_CLOUD_RUN_JOB_NAMES` and raises `KeyError("Missing Cloud Run Job mapping ...")` for an unmapped source (`ORCH/dags/utils/cloud_run_utils.py:25-33`; Variable read at `ORCH/dags/utils/constants.py:72`). A new API source therefore needs the Variable updated (set outside this repo: UNVERIFIED where).

### 3.3 Generated-DAG rule: evidence
- Data Share README: "never edit a generated DAG by hand"; regeneration is byte-identical; commit the regenerated DAG with the config change (`ORCH/dags/data_share_configs/README.md:100-110`).
- API template carries a DO NOT EDIT banner (`api_ingestion_dag_template.py:1-5`); the JDBC template does not (`jdbc_ingestion_dag_template.py:1-8`), but the same generate-and-commit flow applies (`scripts/README.md:50-53`). The rule for JDBC is therefore convention + generator overwrite, not a banner.
- Terraform syncs the whole `dags/` folder and **deletes** anything not in git (3.7), so a hand edit made in the Composer bucket is lost on the next apply.

### 3.4 Bronze table metadata
`update_bronze_bigquery_table` (`dags/utils/bronze_bigquery_config.py:56`, logic `:90`) applies field descriptions, tags and the table description from the data contract model (`:165,206,260`), truncating over-long text for BigQuery (`:31`). Partition/cluster settings come from `get_bigquery_table_config(table_config)` (`dags/utils/bigquery_table_config.py:15`, partition extraction `:63`). `gcs_utils.py` holds `check_gcs_data_exists` (`:21`) and `cleanup_reload_snapshots` (`:131`; used only when `reload_table` is true, see 3.1 step 5). Details of each not read beyond signatures: UNVERIFIED.

### 3.5 Contracts repo (CON): three variants, three layouts
| Variant | Path | Consumed by | Evidence |
| --- | --- | --- | --- |
| JDBC / SQL Server | `data_contracts/<source>/<schema>/<Table>_v<x.y.z>.yaml` (case of table as in source, e.g. `DIVISIONS_v0.0.1.yaml`) | Spark job + DAG; orchestration builds the name `<source_table_name>_v<data_contract_version>.yaml` from the table YAML's `data_contract_version` | `ORCH/dags/utils/data_contract_utils.py:26-33`; `CON/data_contracts/marshall-surety/usr/DIVISIONS_v0.0.1.yaml` |
| API bronze NDJSON | `api_data_contracts/<source>/<resource>.yaml` (**no version in the filename**; sage-intacct uses `__` for nested resources, e.g. `ap_bills__lines.yaml`) | API job `validate_contract` step | `CON/README.md:3,11`; Glob of `api_data_contracts/` |
| Data Share outbound | `data_share_contracts/<destination>/<entity>/v<semver>.yaml`; schema `schemas/data_share_contract_v1.schema.json`; **not** processed by `datacontract-cli` | Data Share DAGs, pinned by file SHA-256 | `CON/data_share_contracts/README.md:3-21` |

JDBC contract keys seen in a real file: `dataContractSpecification: 1.2.0`, `id`, `info{title,version,status,description,owner,contact}`, `servers{production,development,local}` (type sqlserver, database, schema, host, port, driver), `models.<TABLE>{description,type,fields.<COL>{type,required,description,classification,config.sqlserverType}}` (`CON/data_contracts/marshall-surety/usr/DIVISIONS_v0.0.1.yaml:1-45`). Generated placeholders `<OWNER>`, `<STATUS>`, `<TABLE_DESCRIPTION>`, `<FIELD_DESCRIPTION>` must be replaced by a human (`CON/README.md:140-153`); the example file still has them (`:6-11`). The `schemas/` directory was not in my Glob output (Glob capped at 100 files): UNVERIFIED that it exists.

**Generating a JDBC contract** (needs DB credentials in env vars `DATACONTRACT_SQLSERVER_*`, set in the shell, never in repo; `CON/README.md:52-61`): `poetry run source-table-contract <source> <schema> <Table>` does extract DDL -> generate contract -> validate against the source DB (`:73-91`). Bulk: `discover-tables`, `ddl-extract`, `ddl-to-data-contract`, `test-contracts` (`:97-173`). Supported servers: `legacy-data-warehouse`, `marshall-surety` only (`:175-182`).

**Versioning / breaking change:** the file suffix carries the version, orchestration pins it per table (`data_contract_version`, `ORCH/dags/ingestion_configs/README.md:82`, "semantic versioning, x.y.z"). No rule or CI check for breaking changes exists: the README lists `datacontract diff|changelog|breaking` as a **TODO** (`CON/README.md:184-197`). Data Share versions are immutable: "Change the semantic version rather than editing a version that has already been published" (`CON/data_share_contracts/README.md:10-12`) and the publisher "refuses changed bytes at an existing path" (`CON/terraform/main.tf:45-46`). For JDBC/API there is no immutability enforcement that I found: UNVERIFIED.

**Publish:** Terraform `terraform_data.gcs_sync` runs `gcloud storage rsync --recursive --delete-unmatched-destination-objects` of `data_contracts/` to the bucket root (excluding the api/data_share prefixes) and `api_data_contracts/` to `gs://<bucket>/api_data_contracts/` (`CON/terraform/main.tf:5-19,23-43`); `publish_data_share_contracts` runs `python3 -m src.publish_data_share_contracts --source-dir ... --bucket ...` (`:47-70`). Bucket = `var.bucket_name` (`CON/terraform/variables.tf:6`); per-environment values are not in this repo (UNVERIFIED: set in the resources/CI repo). Consumers read it via Airflow Variable `DATA_CONTRACTS_BUCKET_NAME` (`ORCH/dags/utils/constants.py:22`). Note `--delete-unmatched-destination-objects`: a contract removed from git is removed from the bucket.

**CI/lint:** Trunk runs `datacontract lint` on `data_contracts/**` and `api_data_contracts/**` only (`CON/.trunk/trunk.yaml:44-50,73-80`) and `src.data_share_contract_validation --contract` for Data Share YAML (`:62-68`). Trap: the datacontract linter has `success_codes: [0, 1]` (`:50-51`), so exit code 1 does not fail the check; whether lint errors are still surfaced is UNVERIFIED (README says failures are shown, `CON/README.md:26-34`). No pytest suite seen in CON (Glob showed `src/` only): UNVERIFIED.

(Sections 3.6 run gate details and 3.7 deploy follow in section 6.)

## 4. How to make the common changes
## 5. Config keys and contracts
## 6. Environments, branches and deploy path
## 7. IAM, service accounts, secrets (locations only)
## 8. Invariants and traps
## 9. Tests and local validation
## 10. In-flight work and doc/code contradictions
## 11. Stale or wrong claims in lic-cursor-rules
## 12. Open questions (UNVERIFIED)
