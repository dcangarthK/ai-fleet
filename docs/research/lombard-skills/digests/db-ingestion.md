# DB (JDBC) ingestion digest — PARTIAL (stopped early on owner request)

**STATUS: INCOMPLETE.** Sections 1-5 and 9-10 are partly covered; sections 6-8, 11-13 are mostly NOT YET READ. Target size (18-28 KB) not met. Every claim cites `repo/path:line`; anything unconfirmed says UNVERIFIED. Paths are relative to `/Users/duncansynthesis.co.za/lombard/`.

## 0. Access limits and repo state

- **`git` against the Lombard repos was refused** (permission), and Bash cannot leave this worktree. All reading was via file Read/Glob/Grep. Branch/sha come from `.git/HEAD`, `.git/refs`, `.git/logs`. `git show <branch>:<path>` was impossible, so **deployed-branch (main / release/*) file contents were never compared to the working trees**. Dirty/clean = UNVERIFIED for every repo.
- Not yet read at all: `lic-data-contracts`, `lic-data-platform-resources`, `docs/DATA_PLATFORM_INGESTION.md`, `lic-cursor-rules/...` (database-ingestion.md, onboard-jdbc-source.md, reload-a-table.md). No CLAUDE.md/AGENTS.md read in any runtime repo (none found in ingestion root listing).

| Repo | Branch checked out | HEAD | Notes |
|---|---|---|---|
| gcp-data-platform/lic-data-ingestion | `feature/db-mds-patch` (`.git/HEAD:1`) | `ab972cb` (`.git/refs/heads/feature/db-mds-patch:1`) | Pushed (`.git/logs/refs/remotes/origin/feature/db-mds-patch:1`). Local `release/1.2`=`e1c7191`, local `main`=`6d2b9bf`; **remote** `release/1.2`=`bd14a97`, `main`=`d207d82` (fetched 2026-12-03 per `.git/logs/refs/remotes/origin/*`), i.e. newer than the checkout and unreadable. Everything below about ingestion code is therefore IN FLIGHT state (feature branch on top of `e1c7191`). |
| gcp-data-platform/lic-data-orchestration | `release/1.2` (`.git/HEAD:1`) | not read | |
| gcp-data-platform/lic-data-contracts | `release/1.2` | not read | |
| lic-data-platform-resources | `feature/semarchy-data-load-tests` | not read | IN FLIGHT branch |
| lic-cursor-rules | `feature/lic-engineering-context` | not read | |

## 1. What the pattern is

Orchestration generates one Airflow DAG per JDBC source (Composer). Per table it submits a **Dataproc PySpark job** (not Dataflow/Beam/Cloud Run) that validates a data contract against the source DB, reads via Spark JDBC, writes **Avro to a GCS raw bucket**, and records telemetry in BigQuery. Separate DAG tasks then check the GCS prefix, load Avro to a **BigQuery bronze** table, and update bronze table config.
- Runtime: Dataproc cluster created per DAG run, `cluster_name = <source>-cluster`, `use_if_exists=True`, internal IP only (`lic-data-orchestration/scripts/templates/jdbc_ingestion_dag_template.py:109-155`).
- Only engine supported: **SQL Server**. Everything else raises `ValueError` (`lic-data-ingestion/src/ingestion/jdbc_incremental_load.py:344-347, 400-402, 1119-1121, 1263-1265, 1284-1286`). Driver jar `mssql-jdbc-12.10.1.jre8.jar` (`.../jars/`, template `:85-88`).
- Modes: `incremental` (watermark on a column) and `force_full`. **No CDC** (only these two accepted: `models.py:84-89`).

## 2. Repo layout (verified parts)

lic-data-ingestion:
- `src/ingestion/jdbc_incremental_load.py` — the whole job (CLI, `IncrementalDataLoader`).
- `models.py` — `IngestionConfig`, `WatermarkInfo`, `ExecutionSummary`.
- `data_contract_validator.py` — wraps datacontract-cli `DataContract.test()`.
- `spark_type_mapper.py` — contract/SQL Server type to Spark type.
- `sql_query_manager.py` — loads `.sql` from `/opt/incremental_queries/<db_type>/` (`:13,37`).
- `incremental_queries/{bigquery_telemetry,sqlserver}/*.sql` — watermark and bounds SQL.
- `initialisation_scripts/{pip-install.sh,download-sql-queries.sh}` — Dataproc init actions.
- `slack_alerts.py`, `gcp_utils.py` (Secret Manager read, `:13-33`), `log_handler.py`, `jars/`.
- `terraform/ingestion_upload.tf` — rsyncs `src/ingestion` to the scripts bucket.
- `tests/test_spark_type_mapper.py` — the only test file found. No README detail, no docs/, no Dockerfile, no CI pipeline file found at repo root (glob; UNVERIFIED for hidden CI config).

lic-data-orchestration (verified): `scripts/generate_jdbc_source_ingestion_dags.py`, `scripts/templates/jdbc_ingestion_dag_template.py`, `scripts/validate_ingestion_configs.py`, `dags/ingestion_configs/<source>/{source_config.yaml,<schema>/<Table>.yaml}`, `dags/utils/{ingestion_config,gcs_to_bq_utils,gcs_utils,bronze_bigquery_config,dataproc_config,constants,resilient_dataproc_operators}.py`, generated `dags/<source_with_underscores>_ingestion.py`, `tests/`, `.trunk/trunk.yaml`, `.github/CODEOWNERS`.

## 3. Flow of one run

DAG per table (`template:179-312`): `sync_dataproc_pool` -> `create_dataproc_cluster` -> `submit_ingest_job__<schema>__<table>` (pool `<source>-pool`, 3 h timeout) -> `check_gcs_data__...` -> `load_gcs_to_bq__...` (`write_disposition="WRITE_APPEND"` passed, `:289`) -> `update_bronze_bigquery__...` -> optional `cleanup_reload_snapshots__...` (only if `reload_table is True`, `:322-340`) -> `delete_dataproc_cluster` (trigger ALL_DONE, `:158-171`).

Job steps in `jdbc_incremental_load.py` (`IncrementalDataLoader`):
1. **Spark session** `_create_spark_session` `:235-265` (adaptive on, `datetimeRebaseModeInWrite=CORRECTED`).
2. **Config**: `--config` JSON -> `IngestionConfig.from_dict` `:267-288`; validation `models.py:68-104`.
3. **Contract download** from `gs://<contracts bucket>/<source>/<schema>/<table>_v<version>.yaml` `:515-521`. Exactly one model required `:454-468`.
4. **Credentials**: Secret `<source_system_name>-sql-server-credentials` in the **ingestion** project, JSON with `username`/`password` `:330-342`. Server entry chosen by `--environment` (`development|production`, `:2287`) from the contract `servers` map `:212-233`. Host may be `host\instance` `:388-393`. JDBC URL built `:410-441` with `encrypt=true;trustServerCertificate=true`.
5. **Contract validation first (soft gate)** `run()` `:1852-1863`: `validate_data()` returns False on failure or exception (`data_contract_validator.py:61-92`). Failure does not abort: data is still extracted with `SELECT *` and schema inference, written to `.../failed/`, Slack alert sent, exit code 2 (`:1955-1976`, query `:839-845`).
6. **Watermark** (incremental only) `_get_watermark_info` `:532-617` uses BigQuery telemetry `jdbc_ingestion` (`:74`). Rerun if a SUCCESS row exists for the same `data_interval_end` (reuse its watermarks). Else low = previous SUCCESS `high_watermark`; none -> initial load. Bounds from source via `_get_table_bounds` `:1418-1549` (`incremental_bounds_query.sql`, `full_load_bounds_query.sql`). NULL bounds -> `NO_NEW_DATA`, exit 0 `:1874-1887`.
7. **Query**: `_build_query` `:766-873`. Casts: `DBC_RECVER`->BIGINT, decimal/numeric scale 0->BIGINT, legacy `datetime`->DATETIME2 (`:803-824`). Incremental WHERE: initial `>= low AND <= high`, incremental `> low AND <= high` `:930-950`.
8. **Parallel read** `_extract_data` `:963-1106`: `force_full` and `DBC_RECVER` and string-typed or no-schema columns use single-partition `query` reads; otherwise `dbtable` subquery with `partitionColumn/lower/upper/numPartitions` `:1020-1073`. Partition count `_calculate_optimal_partitions` `:1551-1626` (cores x4, capped by range heuristics; small ranges max 2). Needs `spark.executor.cores` and `spark.executor.instances` set (`:1638-1641`; UNVERIFIED that the Dataproc preset sets them).
9. **Landing write** `_write_to_gcs` `:1173-1225`: adds `_source_system_name,_source_schema,_source_table_name,_load_date,_ingestion_timestamp,_airflow_pipeline_run_id,_data_interval_start,_data_interval_end`; Avro, `mode("overwrite")`; path `gs://<raw>/<schema>/<table>/<data_interval_end as YYYY-MM-DDTHH-mm-ss>/<success|failed>/`. Column names sanitised for Avro, collisions raise `:1124-1171`.
10. **Bronze load** is in Composer (`gcs_to_bq_utils.execute_gcs_to_bq_load`): only `/success/*.avro` is loaded (`template:264`). Function body NOT YET READ.
11. **Telemetry** `ExecutionSummary` row inserted with `insert_rows_json` `:1998-2019`; table auto-created, day-partitioned on `data_interval_end`, clustered by source_system/schema/table `:2021-2052`. Statuses: SUCCESS, DATA_CONTRACT_FAILURE, ERROR, NO_NEW_DATA (`:1808`). Exit codes 0/1/2 (`:1845`). Insert errors are only logged, not raised (`:2016-2019`).

## 4. Config surface

Table YAML (`dags/ingestion_configs/<source>/<schema>/<Table>.yaml`; filename stem = source table, `ingestion_config.py:100-101`). Allowed keys, `validate_ingestion_configs.py:370-377`; required `:387`:

| Key | Req | Rule (file:line) |
|---|---|---|
| `data_contract_version` | yes | `x.y.z` (`validate:102`; `models.py:75-81`); default `"unspecified"` fails the regex |
| `load_strategy` | yes | `incremental` or `force_full` (`validate:122`) |
| `incremental_column` | if incremental | required for incremental, forbidden for force_full (`validate:131-139`); must have `sqlserverType` in contract (`jdbc..py:1361-1364`) |
| `target_table_name` | yes | not otherwise validated in code read; README says snake_case (`ingestion_configs/README.md:84`), UNVERIFIED enforced |
| `reload_table` | no | bool; true requires force_full (`validate:145-170`; `models.py:100-104`); note `models.py` does not read `target_table_name` or `bronze_table_config` (extra keys ignored) |
| `bronze_table_config.partitioned_by` | no | `column`, `bigquery_column_type` in timestamp/date/datetime/integer; temporal needs `grain` in hour/day/month/year; integer needs int `start,end,interval` (`validate:199-276`) |
| `bronze_table_config.clustering_fields` | no | list of strings, **max 4 in code** (`validate:292`) |

Source YAML `source_config.yaml`: `development` and `production`, each requires `start_date{year,month,day}`, `interval` (cron/@alias/`None`), **`cluster_size`** in single_node, medium_single_node, large_single_node, small, medium, large (`validate:476-483, 514`); optional `pool_slots` (`generate_jdbc...py:96-98`). Dev and prod must be >= 1 h apart (`validate:581`).

## 5. Onboarding

DAGs are **generated, not hand-written**: `python scripts/generate_jdbc_source_ingestion_dags.py [--config_file <path>]` renders `scripts/templates/jdbc_ingestion_dag_template.py` into `dags/<source with - -> _>_ingestion.py` (`generate...py:74-121`), and regenerates all sources if the template changes (`:135-140`). Generated DAGs are paused on creation (`template:101`). Whether CI runs the generator or the output is committed: generated files exist in `dags/` (e.g. `mds_ingestion.py`), so committed; CI wiring UNVERIFIED.

Add a table to an existing source (orchestration): add `dags/ingestion_configs/<source>/<schema>/<Table>.yaml`; run `validate_ingestion_configs.py`. DAG file needs no change (tables discovered at parse time, `ingestion_config.py:74-137`). Also needs a contract file `<source>/<schema>/<table>_v<ver>.yaml` in the contracts bucket (repo/path in lic-data-contracts NOT YET READ).
New source: add `source_config.yaml`, table YAMLs, run generator; also needs per-source infra (SA, secrets, buckets, bronze dataset; keys in `utils/constants.py` e.g. `DATA_LAKE_RAW_BUCKET_NAMES`, `DATA_WAREHOUSE_BRONZE_BIGQUERY_DATASETS_IDS`, `INGESTION_DATAPROC_SOURCE_SERVICE_ACCOUNTS` used by template). Resources-repo changes NOT YET READ. Example names only: source `mds`, schema/table dirs under `dags/ingestion_configs/mds/`.

## 6. Sources today (config dirs with `source_config.yaml`, lic-data-orchestration/dags/ingestion_configs)

legacy-data-warehouse, marshall-surety, brivs050-dw, brivs050-dwstage, explore-ai, lhdat, lomdat, lvdat, fdw, mds. Matching DAG files seen in `dags/`: legacy_data_warehouse, marshall_surety, brivs050_dw, brivs050_dwstage, explore_ai, lhdat, lomdat, lvdat, fdw, mds. Per-source specifics NOT YET READ (lhdat has 100+ table YAMLs; mds is the subject of the in-flight branch).

## 7. Environments / deploy (partial)

- Ingestion scripts: `terraform_data.gcs_sync` runs `gcloud storage rsync --recursive --delete-unmatched-destination-objects src/ingestion gs://<ingestion_scripts_bucket>/` (`terraform/ingestion_upload.tf:15-24`). **Trap:** re-run trigger hashes only `**/*.py` (`:10-12`), so a change to only `.sql` or jars does not retrigger the sync.
- Job file list is hard-coded in the template (`:72-88`): new modules must be added to `PYTHON_FILE_URIS` or the job will not see them.
- Pip packages pinned in the template init action (`:126`, datacontract-cli 0.10.31) differ from `pyproject.toml` (`^0.10.28`, `:20`).
- Orchestration deploy to Composer, branch-to-environment mapping, CI pipelines: NOT YET READ.

## 8. Identity, secrets, network (partial)

Secrets: `<source>-sql-server-credentials` (ingestion project) and `slack-integration-config` (orchestration project, keys `bot_token`, `channels`) (`jdbc...py:332`, `slack_alerts.py:77-86`). Per-source Dataproc SA map `INGESTION_DATAPROC_SOURCE_SERVICE_ACCOUNTS` from Composer (`template:336`). Private connectivity: cluster `internal_ip_only=True` (`template:121`); firewall/VPN/Terraform in resources repo NOT YET READ.

## 9. Telemetry and state

Telemetry table `<dw project>.<telemetry dataset>.jdbc_ingestion` (`jdbc...py:74, 2009`). Idempotency: rerun of the same `data_interval_end` reuses stored watermarks (`:550-582`) and GCS write is `overwrite` of that interval path (`:1218`); BQ side is WRITE_APPEND so a re-load of a successful interval can duplicate rows (UNVERIFIED, depends on `execute_gcs_to_bq_load`). Reload: `reload_table: true` + `force_full` -> WRITE_TRUNCATE and prune raw snapshots older than 7 days (`ingestion_configs/README.md:87-104`, template `:322-340`); runbook comparison NOT YET DONE. Backfill procedure: NOT YET READ.

## 10. Tests / lint

Ingestion: pytest (`tests/test_spark_type_mapper.py`, no cloud needed, imports `src` via sys.path `:11`); Trunk linters (`.trunk/trunk.yaml:35-59`: pylint, ruff, black, bandit, flake8, checkov, trufflehog...); pytest cache present. Orchestration tests exist under `tests/{dags,scripts}` (e.g. `test_validate_ingestion_configs.py`, `test_reload_dag_wiring.py`, `test_gcs_to_bq_reload_table.py`); not read. How to run locally: needs Java 17 + `poetry install` (`lic-data-ingestion/README.md:22-52`).

## 11. Invariants and traps (verified so far)

- Contract has exactly one model, and its key is the source table name used in SQL (`jdbc...py:1250-1257`).
- Contract failure is not fatal: data lands in `/failed/` and exit 2; the DAG loads only `/success/` (`:1955-1976`, `template:264`).
- `incremental_column` DB type comes only from contract `sqlserverType`; no fallback (`:1361`).
- SQL Server `timestamp`/`rowversion` map to Binary (`spark_type_mapper.py:138-139`); `DBC_RECVER` is hard-coded to BIGINT in query and schema (`:803, 2157`).
- decimal/numeric scale 0 -> LongType (BQ INT64) (`spark_type_mapper.py:165-166`).
- Columns differing only by special characters collide after Avro sanitising and fail the run (`:1157-1168`).
- TLS: `trustServerCertificate=true`, `hostNameInCertificate=*` (`:421, 1001-1002`) — certificate not verified.

## 12. History (reflog only; full `git log` unavailable)

Reflog covers local commits only (`lic-data-ingestion/.git/logs/HEAD`). After 2026-09-01 the only local commit is `ab972cb` "DB - MDS - timestamp errors fix" on `feature/db-mds-patch` (`.git/logs/HEAD:93`, epoch 1793880458, about early Nov 2026). Earlier: `051a38a` "Adding reload_table mechanism" (epoch 1785153462, before Sept). `feature/db-mds-patch` is pushed; **merged or not: UNVERIFIED** (remote main/release moved after, unreadable). Its likely content (Binary mapping for `timestamp`, `tests/test_spark_type_mapper.py` mentioning mds/mdm `LastChgTS`) is inferred, not diffed: UNVERIFIED. Orchestration/contracts/resources history: NOT READ.

## 13. Stale or contradictory (found so far)

- `lic-data-orchestration/dags/ingestion_configs/README.md:36-46` says source config needs only `start_date` and `interval`; code also requires `cluster_size` (`validate:514`, `generate...py:89`).
- Same README says clustering max 3 (`:130,174`) and "up to 4" (`:242`); code allows 4 (`validate:292`).
- Orchestration `README.md:13` points to `/ingestion_configs/` at repo root; real path is `dags/ingestion_configs/`.
- `lic-data-ingestion/README.md:11` and `terraform/README.md:3` mention cloud function / Cloud Run Functions; the only Terraform resource is `terraform_data.gcs_sync` (`ingestion_upload.tf:7`).
- `models.py:122` ExecutionSummary docstring omits `NO_NEW_DATA`; `models.py:175` `exit_code` maps unknown status to 1 (so NO_NEW_DATA reports 1 via that property while `run()` returns 0 — property use not checked).
- `jdbc_incremental_load.py:34-35` docstring says credentials are set for datacontract via env; consistent. Docstring `:515` comment lacks `/` between schema and table; the code has it.
- `lic-cursor-rules` claims: NOT CHECKED. Open: CI/deploy for both repos, contracts repo layout, per-source infra, reload runbook.
