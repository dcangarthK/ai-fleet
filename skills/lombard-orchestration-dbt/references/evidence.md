# Digest: orchestration (Composer/Airflow DAG generation), data contracts and dbt, as built

## Contents

- 0. Provenance and limits
- 1. What it is and where it sits
- 2. Repo/file layout
- 3. How it works end to end
- 3.1 Source config -> DAG (JDBC). Never hand-written.
- 3.2 Source config -> DAG (API)
- 3.3 Generated-DAG rule: evidence
- 3.4 Bronze table metadata
- 3.5 Contracts repo (CON): three variants, three layouts
- 3.6 dbt (DBT/ = STALE CHECKOUT, main `d17e45f`, 2025-10-16; everything below may have moved on)
- 4. How to make the common changes
- 5. Config keys and contracts
- 6. Environments, branches and deploy path
- 7. IAM, service accounts, secrets (locations only)
- 8. Invariants and traps
- 9. Tests and local validation
- 10. In-flight work and doc/code contradictions
- 11. Stale or wrong claims in lic-cursor-rules for this area
- 12. Open questions (UNVERIFIED)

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

### 3.6 dbt (DBT/ = STALE CHECKOUT, main `d17e45f`, 2025-10-16; everything below may have moved on)
1. dbt is **dbt Cloud**, not dbt-core in Composer or Cloud Run: ORCH README says DAGs "integrate with ... dbt Cloud" (`ORCH/README.md:3`); `DbtCloudRunJobOperator` is used with a `job_id` (`ORCH/dags/dbt_cloud_job_runner.py:41-48`); `dbt_project.yml` has `dbt-cloud: project-id` (`DBT/dbt_project.yml:56-58`). Profiles/targets are **not in the repo** (no profiles.yml in Glob); target schema `production` or `development` is referenced by the macro and sources (`DBT/macros/generate_schema_name.sql:21`, `DBT/dbt_project.yml:54`). Credentials/connection live in dbt Cloud: UNVERIFIED.
2. **Trigger:** `dbt_cloud_job_runner` is scheduled on Airflow Datasets `<ORCHESTRATION_BUCKET_URL>/airflow_datasets/<source>` for `UPSTREAM_SOURCES = ["marshall-surety", "legacy-data-warehouse"]`; it runs only after **all** listed datasets updated, and runs `dbt build --vars '<json>'` with a 15 min timeout (`ORCH/dags/dbt_cloud_job_runner.py:17-48`). The datasets are emitted by the ingestion DAGs' last task (3.1 step 5, 3.2 step 3). Vars come from `build_dbt_environment_variables()` (`ORCH/dags/utils/dbt_cloud_utils.py:10`, policy tags).
3. **Manual:** `dbt_cloud_targeted_model_build` (`schedule=None`) builds one model by selector `warehouse.<layer>.<domain>.<model>` with optional `+` up/downstream and full-refresh (`ORCH/dags/dbt_cloud_targeted_model_build.py:18-23,87-108`). Its docstring warns full-refresh with upstream/downstream can break consumers (`:82-84`).
4. **Layers:** `models/silver/<domain>/` and `models/gold/<domain>/`, both `materialized: table`, labelled `medallion_layer`; bronze has no dbt models, only `sources/bronze_<source>/<schema>__<table>.yml` (`DBT/dbt_project.yml:13,37-51`; Glob). `model-paths` includes `sources`. Dataset = `<layer>_<domain>` (e.g. `silver_marshall_surety`) in prod/dev targets, prefixed with the user's dev schema in dbt Cloud IDE (`generate_schema_name.sql:14-26`). Source database is `lic-prd-dp-data-warehouse` when `target.schema == 'production'`, else `lic-dev-dp-data-warehouse` (`dbt_project.yml:54`).
5. **Model naming seen:** silver `dedup__<entity>` (latest-per-key from bronze, partitioned by `_load_date`; `DBT/models/silver/marshall_surety/dedup__division.sql:1-11`), `scd__<entity>` (SCD2 with `scd_future_date` var = 9999-12-31, `dbt_project.yml:65`), `fact__exposure`, legacy-DW `dbo__dim_*`/`dbo__fact_*`, `utilities/date_spine`; gold `fact__exposure_daily_v1.sql` with `latest_version: 1` and `contract.enforced: true` (`DBT/models/gold/marshall_surety/fact__exposure_daily.yml:2-7`; README says versioning is "currently implemented at the gold layer", `DBT/README.md:35-37`). Shared macros: `deduplicate_bronze_table`, `scd_type_2_column_logic`, `generate_surrogate_key_farm_fingerprint`, `generate_date_key`, `partition_filter_with_lookback` (Glob of `macros/`).
6. **Tests/governance:** column `data_tests` (`not_null`, `unique`) and `policy_tags` using vars `INTERNAL/PUBLIC/RESTRICTED_POLICY_TAG` on every column (`fact__exposure_daily.yml:12-16`; var definitions `dbt_project.yml:67-70` hold hard-coded **dev** taxonomy ids in project `lic-dev-dp-data-gov`). Source freshness: warn 1 day, error 2 days on `_ingestion_timestamp` (`DBT/sources/bronze_marshall_surety/bnd__bond.yml:6-10`). `persist_docs` and `on_schema_change: append_new_columns` are on (`dbt_project.yml:31-35`). Lint: `.sqlfluff` present (content not read).
7. Docs: `DOCS/Adaptive-Silver_and_Gold-dbt-strategy.md` (silver = dedup + dimensional + fact; gold = pattern A BI dims/facts, pattern B metric marts; headings at `:26-98`), `DOCS/dim-fact-catalog-shared.md` and `-template.md`, `DOCS/2026-05-21-adaptive-dbt-silver-*.md` (all headings only; bodies not read: UNVERIFIED). Rule of thumb in cursor-rules: "Technical -> silver. Business -> gold" (`lic-cursor-rules/domains/data-platform/skills/dbt-models/canonical/SKILL.md:20`).

## 4. How to make the common changes
All DAG changes: edit YAML, run the validator then the generator, commit YAML **and** regenerated DAG together. Commands are run from `ORCH/` (`ORCH/scripts/README.md:50-53`; `ORCH/README.md:56-57` for Data Share).

| Change | Files to edit | Then |
| --- | --- | --- |
| **Add a table to an existing JDBC source** | New `dags/ingestion_configs/<source>/<schema>/<table>.yaml` (file stem = source table name; keys in `dags/ingestion_configs/README.md:~60-110`, incl. required `data_contract_version`). First add the contract `CON/data_contracts/<source>/<schema>/<Table>_v<ver>.yaml` (see below). | `python scripts/validate_ingestion_configs.py`; the source DAG file needs **no edit** because tables are discovered at parse time (`ingestion_config.py:92-115`), but regenerate if unsure (harmless; byte-identical when nothing changed is expected, UNVERIFIED for JDBC). Example: `dags/ingestion_configs/marshall-surety/` |
| **Add a table (resource) to an API source** | New `dags/api_ingestion_configs/<source>/<resource>.yaml` (nested path allowed, `ingestion_config.py:186-191`) + contract `CON/api_data_contracts/<source>/<resource>.yaml` | `python scripts/validate_api_ingestion_configs.py` |
| **Add a new source DAG (JDBC)** | New `dags/ingestion_configs/<source>/source_config.yaml` with per-env `start_date`, `interval`, `cluster_size` (`validate_ingestion_configs.py:514,533-544`) plus table YAMLs | `python scripts/generate_jdbc_source_ingestion_dags.py --config_file <path>`; commit `dags/<source_>ingestion.py`. Also needs bronze dataset id in Variable `DATA_WAREHOUSE_BRONZE_BIGQUERY_DATASETS_IDS` (`constants.py:18`) and the extraction side (see `digests/db-ingestion.md`) |
| **Add a new source DAG (API)** | `dags/api_ingestion_configs/<source>/source_config.yaml` per-env `start_date`, `schedule_interval`, `concurrency`, optional `run_gate` (`api_ingestion_configs/README.md:30-37`) | `python scripts/generate_api_source_ingestion_dags.py --config_file <path>`. Also needs the Cloud Run Job name in Variable `API_INGESTION_CLOUD_RUN_JOB_NAMES` or the DAG fails with `KeyError` (`cloud_run_utils.py:25-33`) and bronze dataset id in `API_INGESTION_BRONZE_BIGQUERY_DATASET_IDS` (`constants.py:67`) |
| **Change schedule or run gate** | `source_config.yaml` of that source: JDBC `interval`; API `schedule_interval` and `run_gate` block (validated by `_validate_run_gate_block`, `validate_api_ingestion_configs.py:239-319`; calendar predicates `:319-345`; IANA timezone `:346`; schedule `:130`) | Regenerate the DAG; the generator emits run-gate scaffolding if **either** env enables it (`generate_api_source_ingestion_dags.py:142-145`). Test: `tests/dags/test_run_gate.py`, `tests/scripts/test_generate_api_source_dag_run_gate.py` |
| **Add a JDBC contract** | `poetry run source-table-contract <source> <schema> <Table>` in CON (needs DB creds in shell env), then replace placeholders (`CON/README.md:73-91,140-153`) | Commit; Trunk lints on commit (`CON/.trunk/trunk.yaml:44-50`). Publish happens via Terraform (section 6) |
| **Version a JDBC contract** | Add a **new file** `<Table>_v<new>.yaml` next to the old one; then set `data_contract_version` in the table YAML in ORCH to the new version. Keep the old file until every table YAML has moved (pins are by exact filename, `data_contract_utils.py:26-33`) | There is no automated breaking-change check (`CON/README.md:184-197` TODO). Whether deleting the old file is expected: UNVERIFIED |
| **Add / version a Data Share contract** | New `CON/data_share_contracts/<dest>/<entity>/v<semver>.yaml`; never edit a published version (`CON/data_share_contracts/README.md:10-12`); config in `ORCH/dags/data_share_configs/<dest>/<entity>.yaml` | `python scripts/validate_data_share_configs.py` then `generate_data_share_dags.py` (`ORCH/README.md:56-57`); contract is pinned by SHA-256 so publish contracts first (UNVERIFIED ordering) |
| **Add a dbt model** (DBT is stale) | Silver: `models/silver/<domain>/<name>.sql` + `.yml` with `data_tests` and `policy_tags`; bronze source: `sources/bronze_<source>/<schema>__<table>.yml` (generate with `dbt run-operation generate_source`, then **remove the `database:` key**, `DBT/README.md:23-33`). Gold: `models/gold/<domain>/<name>_v1.sql` + yml with `latest_version`, `contract.enforced`. Reuse `deduplicate_bronze_table` / `scd_type_2_column_logic` | Run via dbt Cloud (dev IDE) then merge. A new source must be added to `UPSTREAM_SOURCES` in `ORCH/dags/dbt_cloud_job_runner.py:17` if its ingestion should trigger dbt |

## 5. Config keys and contracts
| Key / object | Where | Validated or consumed at |
| --- | --- | --- |
| JDBC source `start_date`, `interval`, `cluster_size`, `pool_slots` (per env) | `ORCH/dags/ingestion_configs/<source>/source_config.yaml` | validator `validate_ingestion_configs.py:514,533-544`; generator `generate_jdbc_source_ingestion_dags.py:89-108` |
| API source `start_date{year,month,day}`, `schedule_interval`, `concurrency` (positive int), `run_gate` | `ORCH/dags/api_ingestion_configs/<source>/source_config.yaml` | `validate_api_ingestion_configs.py:140-239` (start_date `:168`, concurrency `:183`, schedule `:130`) |
| Table `data_contract_version` (`x.y.z`, required) | table YAML | `data_contract_utils.py:26-33` raises `ValueError` if empty |
| API table `bronze_table_config` (`partitioned_by{column,bigquery_column_type,grain}`, `clustering_fields` list of strings; integer partition needs `start`,`end`,`interval`) | resource YAML | `validate_api_ingestion_configs.py:43-127`; applied by `bigquery_table_config.py:15-63` |
| `reload_table` (bool) | table YAML | triggers snapshot cleanup branch (`jdbc_ingestion_dag_template.py`, 3.1 step 5) |
| Airflow Variables `DATA_CONTRACTS_BUCKET_NAME`, `ORCHESTRATION_BUCKET_URL`, `DATA_WAREHOUSE_BRONZE_BIGQUERY_DATASETS_IDS`, `API_INGESTION_BRONZE_BIGQUERY_DATASET_IDS`, `API_INGESTION_CLOUD_RUN_JOB_NAMES`, `INGESTION_PROJECT`, `DATA_POLICY_TAGS` | Composer (set outside repo: UNVERIFIED where) | `ORCH/dags/utils/constants.py:18,22,39,43,67,72,85` |
| `DBT_DEPLOYMENT_JOB_ID` | **commented out** in constants (`constants.py:41`) yet imported by both dbt DAGs (`dbt_cloud_job_runner.py:8`, `dbt_cloud_targeted_model_build.py:8`) | see trap 8.9 |
| JDBC contract keys | section 3.5 | `datacontract lint` (`CON/.trunk/trunk.yaml:44-50`) |
| Data Share contract | `schemas/data_share_contract_v1.schema.json` | `src.data_share_contract_validation` (`CON/.trunk/trunk.yaml:62-68`) |

## 6. Environments, branches and deploy path
- **No Cloud Build / GitHub Actions workflow in ORCH or CON**: Glob of `cloudbuild*`, `.github/**` found only `ORCH/.github/CODEOWNERS`. Deploy is **Terraform**, run by something outside these repos (CI in `lic-cicd-pipelines` or the resources repo: UNVERIFIED, not read).
- **ORCH deploy:** `terraform_data.gcs_sync_dags` runs `gcloud storage rsync --recursive --delete-unmatched-destination-objects dags/ <composer dag_gcs_prefix>`; the target is looked up from the Composer environment `var.cloud_composer_environment_name` in `var.region` (default `africa-south1`); it re-runs when any file under `dags/` changes (`ORCH/terraform/main.tf:9-15,36-58`; `variables` per `ORCH/terraform/README.md:36-43`). Before that, `publish_data_share_configs` uploads Data Share configs to `var.orchestration_bucket_name` as immutable content-addressed objects (`main.tf:4-8,18-34,57`). Terraform ~>1.9.5, google ~>7.6.0 (`terraform/README.md:11-15`).
- **CON deploy:** `terraform_data.gcs_sync` + `publish_data_share_contracts` to `var.bucket_name` (section 3.5; `CON/terraform/main.tf`).
- **Consequence:** the whole `dags/` tree is mirrored, including `ingestion_configs/*.yaml`, `utils/`, and `data_share_configs/`; anything in the Composer bucket not in git is deleted. Which branch maps to which environment (dev/prod) is **UNVERIFIED** (checkouts are `release/1.2`; `.git` refs show `lic-main`, `lic-release/1.2`, `feature/CIM-173` in CON: `CON/.git/refs/heads/`).
- **dbt:** dbt Cloud deployment job, triggered from Composer (3.6). dbt Cloud project id 11244 (`DBT/dbt_project.yml:58`).
- CODEOWNERS: all four named owners for `*` in ORCH (`ORCH/.github/CODEOWNERS:3`); CON CODEOWNERS: UNVERIFIED not read.

## 7. IAM, service accounts, secrets (locations only)
- **UNVERIFIED: not read** for service accounts and IAM; they are provisioned in `lic-data-platform-resources`/project factory, not in ORCH/CON/DBT.
- Secrets locations: JDBC creds for contract generation are shell env vars `DATACONTRACT_SQLSERVER_USERNAME/PASSWORD` (`CON/README.md:52-61`; never put values in files). API source credentials are consumed by the Cloud Run job (see `digests/api-ingestion.md`). dbt Cloud warehouse credentials live in dbt Cloud (UNVERIFIED). `build_cloud_run_env_overrides` passes env to Cloud Run (`cloud_run_utils.py:36`; contents not read).
- Policy tag taxonomy ids are committed in `dbt_project.yml:67-70` (identifiers, not secrets) and dev-project specific.
- The README for CON puts the on-prem SQL Server hosts/IPs in the repo (`CON/README.md:177-180`) and contract `servers:` blocks (`DIVISIONS_v0.0.1.yaml:12-33`): internal addresses, do not copy outwards.

## 8. Invariants and traps
1. Never hand-edit a generated DAG; edit YAML and regenerate, commit both (3.3). Terraform `--delete-unmatched-destination-objects` removes anything else (`ORCH/terraform/main.tf:11`).
2. JDBC table = file stem and schema = parent dir; wrong names point to the wrong source table (`ingestion_config.py:92-115`).
3. A table YAML that fails to parse is logged and skipped, not failed (`ingestion_config.py:124-125`): always run the validator and confirm the task exists in the DAG.
4. Contract file name is built, not looked up: `<source_table_name>_v<data_contract_version>.yaml` under `<source>/<schema>/` in the bucket (`data_contract_utils.py:26-33`). A version typo = missing-contract failure at run time, not at PR time (no cross-repo CI check found: UNVERIFIED).
5. API contract has no version suffix; changing it in place changes the running pipeline at the next publish. Data Share contracts are immutable per version (3.5).
6. Contracts publish with `--delete-unmatched-destination-objects`: deleting a versioned contract file from git deletes it from the bucket while ORCH tables may still pin it (`CON/terraform/main.tf:7-18`).
7. A new API source needs two Airflow Variables (Cloud Run job map, bronze dataset map) beyond YAML (3.2/4).
8. Run gate is rendered if **either** env enables it (`generate_api_source_ingestion_dags.py:142-145`), so enabling in dev alone changes the prod DAG file shape.
9. **Code contradiction (high):** `DBT_DEPLOYMENT_JOB_ID` is imported by both dbt DAGs but its definition is commented out in `constants.py:41`; as read, `from utils.constants import DBT_DEPLOYMENT_JOB_ID` would raise `ImportError` at DAG parse (inferred from reading, I did not run it; may be defined elsewhere is ruled out by Grep of `*.py`). Check Composer import errors before relying on dbt triggering.
10. `dbt_cloud_job_runner` waits for **all** `UPSTREAM_SOURCES` datasets (`:17-32`); one stalled source blocks dbt. Dbt build timeout 15 min (`:44`).
11. Trunk `datacontract lint` exit code 1 is treated as success (`CON/.trunk/trunk.yaml:50-51`): do not trust a green lint alone; run `poetry run test-contracts <source>`.
12. dbt: remove `database:` from generated source YAML (set dynamically, `DBT/README.md:33`); bronze is never modelled in dbt; never skip silver (`SKILL.md` in cursor-rules `:67-74`, a claim not verified against DBT).
13. Dangling doc links in ORCH READMEs (section 0).

## 9. Tests and local validation
- ORCH: pytest suite under `tests/dags/` (reload wiring, run gate, contract schema, runtime chunking, bronze description truncation, smoke tests of generated API and Data Share DAGs) and `tests/scripts/` (validators, generators, publisher, `test_terraform_publishing_wiring.py`) (Glob). Python `>=3.10,<3.11`, Poetry (`ORCH/pyproject.toml:10`). The exact command (`poetry run pytest ...`) is not documented in READMEs I read: UNVERIFIED. Trunk lint via `trunk install; trunk git-hooks sync` (`ORCH/README.md:15-21`).
- Local validation sequence: validator script -> generator script -> `git diff` shows only intended DAG changes -> `tests/dags/test_generated_*_dags_smoke.py` (names only; content not read).
- CON: Trunk lint (`datacontract lint`, data-share validator), `poetry run test-contracts` against live SQL Server (needs network/creds, never run from an agent). No pytest seen: UNVERIFIED.
- DBT: `dbt deps`, `dbt build` in dbt Cloud; column `data_tests`; sqlfluff config. No `tests/` directory in Glob.

## 10. In-flight work and doc/code contradictions
- ORCH/CON checkouts are release branches (`release/1.2`), clean: deployed-ish, not in flight. No in-flight work detected in these three repos from the checkout table; CON has a local branch `feature/CIM-173` (name only, contents not read: UNVERIFIED).
- Contradictions: (a) ORCH READMEs reference docs that do not exist (section 0). (b) `ORCH/dags/ingestion_configs/README.md` says JDBC and API both generate DAGs but only the API template has a DO NOT EDIT banner (3.3). (c) `DBT_DEPLOYMENT_JOB_ID` import vs comment (trap 9). (d) CON README examples use a placeholder path `api_data_contracts/Source(Addaptive or Sage Inracct)/stories.yaml` (`CON/README.md:166`) and `stories.yaml` is not in the Glob listing. (e) CON README says validators/TODO for breaking change; nothing enforces it.
- DBT is a 2025-10 snapshot: Adaptive/Sage Intacct/Semarchy silver-gold models described in 2026 docs (`DOCS/2026-05-21-adaptive-dbt-*`) are **not** in this checkout (Glob of `models/` shows only marshall_surety, legacy_data_warehouse, utilities); the current dbt repo state is unknown.

## 11. Stale or wrong claims in lic-cursor-rules for this area
Read only the heading/boundary lines of `lic-cursor-rules/domains/data-platform/skills/dbt-models/canonical/SKILL.md` (branch `feature/lic-engineering-context`, 2026-09-03, older). Its "bronze has no dbt models" matches DBT `sources/`-only bronze (Glob); its claim that macros `deduplicate_bronze_table`/`scd_type_2_column_logic` exist matches DBT `macros/silver/`. Not verified: the model catalog in `registries/dbt-models.generated.yaml`, and the orchestration/contracts skills (not grepped beyond dbt). UNVERIFIED for everything else.

## 12. Open questions (UNVERIFIED)
1. Which CI/pipeline runs `terraform apply` for ORCH and CON, and which branch maps to dev vs prod (`lic-cicd-pipelines` not read).
2. Value of per-environment `bucket_name`, `orchestration_bucket_name`, Composer environment names.
3. Where the Airflow Variables are set and whether `DBT_DEPLOYMENT_JOB_ID` exists on current main (trap 9).
4. Whether any CI cross-checks `data_contract_version` in ORCH against files in CON.
5. Exact pytest command and whether tests run in CI; data_share DAG template source (only a `.pyc` seen).
6. `schemas/data_share_contract_v1.schema.json` existence; CON CODEOWNERS; sqlfluff rules; dbt Cloud job definitions and profiles.
7. Contents of `docs/dim-fact-catalog-shared.md` and the dbt strategy docs beyond headings; current dbt repo (post-2025-10).
8. Whether regenerating JDBC DAGs without YAML changes yields a byte-identical file.
