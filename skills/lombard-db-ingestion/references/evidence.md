# DB (JDBC) ingestion digest

## Contents

- 0. Provenance and limits
- 1. What it is and where it sits
- 2. Repo/file layout
- 3. How it works end to end
- 4. How to make the common changes
- 5. Config keys/contracts
- 6. Environments, branches and deploy path
- 7. IAM, service accounts, secrets (locations only)
- 8. Invariants and traps
- 9. Tests and local validation
- 10. In-flight work and doc/code contradictions
- 11. Stale or wrong claims in lic-cursor-rules (JDBC)
- 12. Open questions (UNVERIFIED)

Paths are relative to `/Users/duncansynthesis.co.za/lombard/` (L). Short names: `ING` = `gcp-data-platform/lic-data-ingestion`, `ORCH` = `gcp-data-platform/lic-data-orchestration`, `CON` = `gcp-data-platform/lic-data-contracts`, `RES` = `lic-data-platform-resources`, `CICD` = `lic-cicd-pipelines`, `CUR` = `lic-cursor-rules/domains/data-platform`. Every claim cites `path:line`; unconfirmed claims say UNVERIFIED.

## 0. Provenance and limits

- Read with Read/Grep/Glob only. `git` against L was refused, so **file contents of deployed branches (main, release/*) were never compared with the checkouts**. Branch and SHA come from `.git/HEAD` and `.git/refs`.
- Checkouts: ING = `feature/db-mds-patch` `ab972cb`, clean (`.git/HEAD:1`, `.git/refs/heads/feature/db-mds-patch:1`), **IN FLIGHT**. Its base is local `release/1.2`=`e1c7191`; remote `release/1.2`=`bd14a97` and `main`=`d207d82` (fetched 2026-12-03, `.git/logs/refs/remotes/origin/*`) are newer and unreadable, so ING facts below describe the in-flight tree, not what is deployed. ORCH and CON = `release/1.2`. RES = `feature/semarchy-data-load-tests`, **IN FLIGHT**. CICD = `main` (`82bbad3`).
- Read: ING `src/ingestion/*`, `terraform/*`, README; ORCH generator, template, validator, `dags/utils/*`, `terraform/main.tf`, tests listing; CON README, terraform, generator src; RES `modules/raw_source`, `dev|prd/main.tf`, `cloud_composer.tf`, `source_infrastructure.tf`, `guides/*`; CICD `main.tf:1347-1424` and all `branch=` lines; `docs/DATA_PLATFORM_INGESTION.md` JDBC part (`:319-382`); `CUR/reference/database-ingestion.md`, `runbooks/{onboard-jdbc-source,reload-a-table}.md`.
- Not read: `CUR/reference/orchestration.md`, `docs/reload_table_full_reload.md`, `ORCH/docs`, `data_contract_validator.py` internals, per-source table YAMLs, the two RES scripts below (only their names), CICD module `lic-cicd-module-iac-pipeline`.

## 1. What it is and where it sits

Orchestration generates one Airflow (Composer) DAG per JDBC source. Per table it submits a **Dataproc PySpark job** that validates a data contract against the source, reads via Spark JDBC, writes **Avro to a GCS raw bucket** and logs telemetry to BigQuery. Later DAG tasks check the GCS prefix, load Avro into **BigQuery bronze**, and update bronze table config.
- Cluster per DAG run, `<source>-cluster`, `use_if_exists=True`, internal IP only (`ORCH/scripts/templates/jdbc_ingestion_dag_template.py:109-155`).
- **SQL Server only**: other engines raise `ValueError` (`ING/src/ingestion/jdbc_incremental_load.py:344-347,400-402,1119-1121,1263-1265,1284-1286`). Driver `mssql-jdbc-12.10.1.jre8.jar` (template `:85-88`).
- Modes: `incremental` (watermark column) and `force_full`; **no CDC** (`models.py:84-89`).

## 2. Repo/file layout

| Repo | Files that matter |
|---|---|
| ING | `src/ingestion/jdbc_incremental_load.py` (whole job, `IncrementalDataLoader`), `models.py`, `data_contract_validator.py` (datacontract-cli), `spark_type_mapper.py`, `sql_query_manager.py` (loads `/opt/incremental_queries/<db_type>/`, `:13,37`), `incremental_queries/{bigquery_telemetry,sqlserver}/*.sql`, `initialisation_scripts/{pip-install,download-sql-queries}.sh`, `gcp_utils.py` (Secret Manager `:13-33`), `slack_alerts.py`, `jars/`, `terraform/ingestion_upload.tf`, `tests/test_spark_type_mapper.py` |
| ORCH | `scripts/generate_jdbc_source_ingestion_dags.py`, `scripts/templates/jdbc_ingestion_dag_template.py`, `scripts/validate_ingestion_configs.py`, `dags/ingestion_configs/<source>/{source_config.yaml,<schema>/<Table>.yaml}`, generated `dags/<source_underscored>_ingestion.py`, `dags/utils/{ingestion_config,gcs_to_bq_utils,gcs_utils,bronze_bigquery_config,dataproc_config,constants,resilient_dataproc_operators}.py`, `terraform/main.tf`, `tests/` |
| CON | `data_contracts/<source>/<schema>/<Table>_v<ver>.yaml` (`README.md:3,10`), `terraform/main.tf`, generator `src/{data_contracts_utils,ddl_to_data_contract}.py` |
| RES | `dev/main.tf`, `prd/main.tf` (`db_data_sources`), `modules/raw_source/`, `source_infrastructure.tf`, `cloud_composer.tf`, `ingestion_resources.tf`, `data_warehouse_resources.tf`, `guides/`, `scripts/{discover_database_tables,setup_multi_database_sources}.py` |
| CICD | `main.tf` pipeline modules |

Sources with `source_config.yaml` in ORCH: legacy-data-warehouse, marshall-surety, brivs050-dw, brivs050-dwstage, explore-ai, lhdat, lomdat, lvdat, fdw, mds; each has a generated DAG in `dags/`. Contracts exist for marshall-surety, lhdat, lomdat (743 files), mds (689, `mds/mdm/`), fdw (14), explore-ai (10) (grep count). `db_data_sources` lists lhdat, lomdat, lvdat, brivs050-dw, explore-ai, fdw, brivs050-dwstage, mds; marshall-surety and legacy-data-warehouse are commented out (`RES/dev/main.tf:248-259`, `prd/main.tf:249-260`).

## 3. How it works end to end

DAG per table (template `:179-312`): `sync_dataproc_pool` -> `create_dataproc_cluster` -> `submit_ingest_job__<schema>__<table>` (pool `<source>-pool`, 3 h timeout) -> `check_gcs_data__` -> `load_gcs_to_bq__` -> `update_bronze_bigquery__` -> optional `cleanup_reload_snapshots__` (only if `reload_table is True`, `:322-340`, runs only after a successful load `:321`) -> `delete_dataproc_cluster` (ALL_DONE, `:158-171`). Generated DAGs are paused on creation (`:101`).

Job steps (`jdbc_incremental_load.py`):
1. Spark session `:235-265`. Config `--config` JSON -> `IngestionConfig` `:267-288`, `models.py:68-104`.
2. Contract from `gs://<contracts bucket>/<source>/<schema>/<table>_v<version>.yaml` `:515-521`; exactly one model `:454-468`.
3. Credentials: secret `<source_system_name>-sql-server-credentials` in the ingestion project, JSON `username`/`password` `:330-342`. Server entry chosen by `--environment` (`development|production`, `:2287`) from the contract `servers` map `:212-233`. Host may be `host\instance` `:388-393`. URL `:410-441` with `encrypt=true;trustServerCertificate=true`.
4. **Contract validation, soft gate** (`:1852-1863`): `validate_data()` returns False on failure or exception (`data_contract_validator.py:61-92`). On failure data is still read (`SELECT *`, inferred schema), written to `.../failed/`, Slack alert sent, telemetry status `DATA_CONTRACT_FAILURE`, and `run()` **returns 2** (`:1955-1976`). `main` does `sys.exit(exit_code)` (`:2344`), so the Dataproc job ends non-zero. Resolved: "soft" means data is kept in `/failed/` and nothing is silently loaded; it does not mean the run succeeds. That the Dataproc job and then the Airflow submit task show FAILED on a non-zero exit is standard behaviour but UNVERIFIED in this code (`resilient_dataproc_operators.py:21-56` not read); if so, `check_gcs_data` and later tasks do not run. Only `/success/*.avro` is loaded (`template:264`).
5. Watermark (incremental) `:532-617` from BigQuery telemetry `jdbc_ingestion` (`:74`). A SUCCESS row for the same `data_interval_end` is reused (rerun); otherwise low = previous SUCCESS `high_watermark`, none = initial load. Because only SUCCESS rows count, a contract-failed interval is re-read next run. Bounds `_get_table_bounds` `:1418-1549`. NULL bounds -> `NO_NEW_DATA`, exit 0 `:1874-1887`.
6. Query `_build_query` `:766-873`: `DBC_RECVER`->BIGINT, decimal/numeric scale 0->BIGINT, legacy `datetime`->DATETIME2 (`:803-824`). WHERE initial `>= low AND <= high`, incremental `> low AND <= high` `:930-950`.
7. Read `_extract_data` `:963-1106`: `force_full`, `DBC_RECVER`, string-typed or no-schema columns use single-partition reads; otherwise `dbtable` subquery with `partitionColumn/lower/upper/numPartitions` `:1020-1073`; partitions `:1551-1626`. Needs `spark.executor.cores`/`instances` (`:1638-1641`; UNVERIFIED that the preset sets them).
8. Write `_write_to_gcs` `:1173-1225`: adds `_source_system_name,_source_schema,_source_table_name,_load_date,_ingestion_timestamp,_airflow_pipeline_run_id,_data_interval_start,_data_interval_end`; Avro, `overwrite`; `gs://<raw>/<schema>/<table>/<data_interval_end YYYY-MM-DDTHH-mm-ss>/<success|failed>/`. Avro name sanitising collisions raise `:1124-1171`.
9. Bronze load (`gcs_to_bq_utils.py`): AVRO, `autodetect`, logical types, decimals NUMERIC then BIGNUMERIC (`:476-518`); default `WRITE_APPEND` (`:439`), `reload_table` forces `WRITE_TRUNCATE` (`:469-474`); `ALLOW_FIELD_ADDITION` only on APPEND (`:508-511`), so new columns appear automatically, type changes do not. Integer range partitioning forces INT64 (`:533-559`). Table name `<schema>__<target_table_name>` (`:688-698`); prefix `<schema>/<table>/*/success/*.avro` (`:671-685`). `ValueError` if no `*.avro` matches (`:576-579`).
10. Telemetry `ExecutionSummary` via `insert_rows_json` `:1998-2019`; table auto-created, day-partitioned, clustered `:2021-2052`. Statuses SUCCESS, DATA_CONTRACT_FAILURE, ERROR, NO_NEW_DATA (`:1808`). Insert errors are logged, not raised (`:2016-2019`). Table `jdbc_ingestion` (`:74`) in dataset `ingestion_telemetry` (`RES/data_warehouse_resources.tf:156-159`, passed to Composer `cloud_composer.tf:39`).

## 4. How to make the common changes

| Change | Files (in order) | Real example |
|---|---|---|
| New table, existing source | (1) CON `data_contracts/<source>/<schema>/<Table>_v<ver>.yaml`, merge so `gcs_sync` publishes; (2) ORCH `dags/ingestion_configs/<source>/<schema>/<Table>.yaml`; (3) `python scripts/validate_ingestion_configs.py`. DAG file unchanged (tables found at parse time, `ingestion_config.py:74-137`). | `CON/data_contracts/marshall-surety/bnd/BondStatus_v0.0.1.yaml` |
| New source | (1) CON contracts; (2) RES add slug to `db_data_sources` in `dev/main.tf` and `prd/main.tf`, apply; (3) add secret version (below); (4) ORCH `source_config.yaml` + table YAMLs, run validator then `scripts/generate_jdbc_source_ingestion_dags.py`, commit the generated DAG; (5) ING only if new Python modules. | `RES/dev/main.tf:248-259` |
| Reload table | Table YAML `load_strategy: force_full` + `reload_table: true`, validator. Platform change, not a YAML key, to alter the 7-day prune window (`ORCH/dags/ingestion_configs/README.md:87-104`; `CUR/runbooks/reload-a-table.md:57-58`). | `ORCH/tests/dags/test_reload_dag_wiring.py:13` names `brivs050_dw` `IFRSFactExposure` as reload |
| Throttle one source | `source_config.yaml` `pool_slots` (-> template `pool_slots_override` `:61,67,141` -> `dataproc_config.py:147-177` `custom_slots`) | |
| Cluster size | `cluster_size` in `source_config.yaml` | presets `dataproc_config.py:83-126` |
| Add Python module to job | ING `src/ingestion/` plus template `PYTHON_FILE_URIS` (`:72-88`) | |
| Bulk configs for a database | RES `scripts/discover_database_tables.py` then `scripts/setup_multi_database_sources.py` (`guides/SETUP_MULTI_DATABASE_SOURCES.md:59-135`). Scripts exist (glob); what they emit and whether lhdat/lomdat/mds contracts came from them: UNVERIFIED. | |

Secret value: Terraform creates the secret empty (`RES/modules/raw_source/main.tf:84-97`, name `locals.tf:4`); someone must add a version, e.g. `gcloud secrets versions add <source>-sql-server-credentials --project=<ingestion project> --data-file=...` (`CUR/runbooks/onboard-jdbc-source.md:44-45`). Who does it: UNVERIFIED.

Contract generator: only knows legacy-data-warehouse and marshall-surety (`CON/src/data_contracts_utils.py:15-26`, `ddl_to_data_contract.py:31-72`). Output has placeholders `<OWNER>`, `<STATUS>`, `<FIELD_DESCRIPTION>` and `config.sqlserverType` per field (`marshall-surety/bnd/BondStatus_v0.0.1.yaml:1-45`).

## 5. Config keys/contracts

Table YAML (filename stem = source table, `ingestion_config.py:100-101`; allowed keys `validate_ingestion_configs.py:370-377`, required `:387`):

| Key | Req | Validated/consumed |
|---|---|---|
| `data_contract_version` | yes | `x.y.z` (`validate:102`; `models.py:75-81`) |
| `load_strategy` | yes | `incremental`/`force_full` (`validate:122`) |
| `incremental_column` | if incremental | forbidden for force_full (`validate:131-139`); contract needs `sqlserverType` for it (`jdbc..py:1361-1364`) |
| `target_table_name` | yes | bronze table name (`gcs_to_bq_utils.py:688-698`); snake_case rule in `ingestion_configs/README.md:84` not seen enforced: UNVERIFIED |
| `reload_table` | no | bool; true requires force_full (`validate:145-170`; `models.py:100-104`) |
| `bronze_table_config.partitioned_by` | no | column + `bigquery_column_type` timestamp/date/datetime/integer; temporal needs `grain`; integer needs `start,end,interval` (`validate:199-276`) |
| `bronze_table_config.clustering_fields` | no | max 4 (`validate:292`) |

`source_config.yaml`: `development` and `production` each need `start_date{year,month,day}`, `interval`, **`cluster_size`** in single_node, medium_single_node, large_single_node, small, medium, large (`validate:476-483,514`); optional `pool_slots` (`generate...py:96-98`). Dev and prod schedules >= 1 h apart (`validate:581`). Presets and pool slots: 1, 2, 3, 4, 8, 16 (`dataproc_config.py:83-126`).

Composer env vars feed `utils/constants.py`: raw buckets, bronze datasets, Dataproc SA map, telemetry dataset (`RES/cloud_composer.tf:28-63`; `constants.py:15-26,51-53`). Contract server host/port/database come from the contract, credentials only from the secret (`CON/README.md:52-61`).

## 6. Environments, branches and deploy path

Branch to environment, all from `CICD/main.tf` (module `lic-cicd-module-iac-pipeline` `?ref=v4.0.3`):

| Repo | dev pipeline (branch) | prd pipeline (branch) |
|---|---|---|
| ING | `dev-dp-ingestion-pipeline` (`release/.*`, `:1397,1406`) | `prd-dp-ingestion-pipeline` (`main`, `:1357,1367`) |
| ORCH | `dev-dp-orch-pipeline` (`release/.*`, `:1473,1482`) | `prd-dp-orch-pipeline` (`main`, `:1436,1446`) |
| CON | `dev-dp-contracts-pipeline` (`release/.*`, `:1322,1331`) | `prd-dp-contracts-pipeline` (`main`, `:1286,1296`) |
| RES | `lic-dp-resources-dev-pipeline` (**`main`**, `:1154,1163`) | `lic-dp-resources-prod-pipeline` (`main`, `:1186,1196`) |

So RES dev and prd both trigger from `main`; the other three deploy dev from `release/*` and prd from `main`. Both ING pipelines run Terraform in `terraform/` with project and bucket env vars: dev `lic-dev-dmt-dp-dil`, scripts bucket `lic-dev-dmt-dp-ingestion-scripts` (`:1419-1420`); prd `lic-prd-dmt-dp-dil`, `lic-prd-dmt-dp-ingestion-scripts` (`:1380-1381`). Whether a pipeline also runs tests: the module is not read, UNVERIFIED. `ORCH/.github` holds only `CODEOWNERS` (glob), so no GitHub Actions CI there.

What triggers what:
- ING: `terraform_data.gcs_sync` rsyncs `src/ingestion` to the scripts bucket with `--delete-unmatched-destination-objects` (`ING/terraform/ingestion_upload.tf:15-24`). Re-run input hashes only `**/*.py` (`:10-12`): **changing only a `.sql` file or a jar does not retrigger the sync** (resolved by reading the file). Dataproc init script downloads the `.sql` from the bucket, so such changes are not deployed until a `.py` changes or the resource is replaced.
- ORCH: `terraform_data.gcs_sync_dags` rsyncs the whole `dags/` dir to the Composer DAG prefix with delete (`ORCH/terraform/main.tf:9-15,42-54`); trigger hashes every file under `dags/` (`**`, `:44-50`), so YAML and generated DAG edits redeploy.
- CON: rsync `data_contracts/` to the contracts bucket with delete, retriggered by hash of `**/*.yaml` (`CON/terraform/main.tf:23-43`); deleting a contract in the repo deletes it from the bucket.
- Pool `<source>-pool` is created by RES Terraform with 1 slot (`RES/cloud_composer.tf:263-274`); `sync_dataproc_pool` only updates it and raises if missing (`dataproc_config.py:186-192`).
- `RES/guides/DEPLOYMENT_WORKFLOW.md:145-199` branch examples agree with CICD for ORCH; the guide itself says pipelines "need prefix update" (`:52-59`).

## 7. IAM, service accounts, secrets (locations only)

- Secret `<source>-sql-server-credentials` (ingestion project; accessor = Dataproc SA) `RES/modules/raw_source/main.tf:84-97`. Slack secret `slack-integration-config` (orchestration project; keys `bot_token`, `channels`) `slack_alerts.py:77-86`.
- `<source>-dproc-sa` (ingestion project): objectAdmin on raw, temp, config buckets; objectViewer on contracts and scripts (`raw_source/main.tf:33-58`). Composer SA gets serviceAccountUser and TokenCreator on each; each Dataproc SA gets dataproc.editor, dataproc.worker, compute.networkUser, logging.logWriter, monitoring.metricWriter, compute.securityAdmin (ingestion project) and bigquery.jobUser (warehouse project) (`source_infrastructure.tf:43-94,146-151`). Shared-VPC networkUser list per source `main.tf:19-32`.
- `<source>-cf-sa` is created in the **transformation** project (`raw_source/main.tf:61-66`) with objectViewer on raw, contracts and transformation-scripts buckets (`:75-79`); its comment says BigQuery loading and Dataplex tagging. No Cloud Function runs in ING Terraform (see section 10).
- TLS: `trustServerCertificate=true`, `hostNameInCertificate=*` (`jdbc..py:421,1001-1002`): certificate not verified.
- Network: no shared VPC -> VPC 10.10.0.0/24 with NAT (`RES/ingestion_resources.tf:52-84`); shared VPC -> subnets from `network_config` (dev `africa-south1/dev-dataplatform`, prd `prd-default`, `dev/main.tf:232-239`, `prd/main.tf:234-241`). Cluster tags `dataproc-cluster`, `allow-internal-traffic`, internal IP, idle delete 30 min (`dataproc_config.py:256-257,298`). Contracts and guides show a private address as source host (`RES/guides/DATABASE_CONNECTION_MAPPING.md:25,154`, a dev contract example). **How that address is routed from Dataproc (VPN, interconnect, firewall rules to port 1433) is UNVERIFIED**: grep for VPN/firewall/interconnect in `RES/guides` and `docs/DATA_PLATFORM_INGESTION.md` found nothing; the networking pipeline in CICD (`main.tf:159`) and RES `network_config` were not followed.

## 8. Invariants and traps

- Contract has exactly one model; its key is the SQL source table name (`jdbc..py:1250-1257`).
- `incremental_column` DB type only from contract `sqlserverType` (`:1361`).
- `timestamp`/`rowversion` map to Binary (`spark_type_mapper.py:138-139`); `DBC_RECVER` hard-coded BIGINT (`:803,2157`); decimal scale 0 -> LongType (`spark_type_mapper.py:165-166`). IN FLIGHT: `feature/db-mds-patch` commit `ab972cb` "DB - MDS - timestamp errors fix" is in this tree; its diff vs base is UNVERIFIED (no git), so do not assume the Binary mapping is deployed.
- Columns differing only by special characters collide after Avro sanitising and fail (`:1157-1168`).
- **Generated DAGs are overwritten**: the generator regenerates all sources when the template changes (`generate...py:135-140`); `CUR/reference/database-ingestion.md:90` and the runbook forbid hand edits. Resolved from code. A hand DAG would lack pool sync, reload cleanup and cluster delete.
- Job module list is hard-coded in the template (`:72-88`); a new module not added there is invisible to the job.
- Pins: template init action datacontract-cli 0.10.31 (`:126`) vs `pyproject.toml` `^0.10.28` (`ING/pyproject.toml:20`).
- A source absent from `db_data_sources` is absent from Composer env maps (`cloud_composer.tf:28-63`); the DAG breaks at runtime, exact error UNVERIFIED. DAG fails until RES is applied (pool).
- Repeated load of a successful interval with `WRITE_APPEND` can duplicate rows (code reasoning, untested). Raw write is `overwrite` per interval path (`:1218`).
- Reload prune deletes dated raw folders older than 7 days under that table's prefix, only after a successful load (`README.md:87-104`, template `:321-340`).
- Existing-version contract immutability is enforced only for data-share contracts (`CON/terraform/main.tf:45-47`); for JDBC UNVERIFIED. Bumping version = new file plus `data_contract_version` in the table YAML.
- If `/failed/` only exists for an interval, `execute_gcs_to_bq_load` raises on no avro (`gcs_to_bq_utils.py:576-579`); step 4 says the DAG likely never reaches it.
- Cluster-size/pool: tasks stuck queued = pool slots below concurrent submissions or pool missing (`CUR/reference/database-ingestion.md:85-86`, consistent with `dataproc_config.py:186-192`).

## 9. Tests and local validation

- ING: `pytest tests/test_spark_type_mapper.py` (no cloud; imports `src` via sys.path `:11`). Needs Java 17 and `poetry install` (`ING/README.md:22-52`). Trunk linters `.trunk/trunk.yaml:35-59` (pylint, ruff, black, bandit, flake8, checkov, trufflehog). No other tests found.
- ORCH (`pyproject.toml:10` python `>=3.10,<3.11`; no pytest config key found, so run `pytest tests/<file>` from repo root, UNVERIFIED if a plain `pytest` works): JDBC-relevant files `tests/scripts/test_validate_ingestion_configs.py`, `tests/dags/test_reload_dag_wiring.py` (static, airflow-free, reads generated `dags/brivs050_dw_ingestion.py`, `:1-17`), `tests/dags/test_gcs_to_bq_reload_table.py`, `tests/dags/test_cleanup_reload_snapshots.py`, `tests/dags/test_gcs_to_bq_source_format.py`, `tests/dags/test_bronze_description_truncation.py`. Others cover API, data-share, semarchy. Not run (no execution allowed); contents beyond the reload wiring test header not read.
- CON: `datacontract lint` via Trunk on `data_contracts/**/*.yaml` (`.trunk/trunk.yaml:45-51,73-80`).
- Config check: `python scripts/validate_ingestion_configs.py` in ORCH. `CUR` skill scripts `validate_name.py` and `check_source_onboarding.py` exist (`CUR/skills/lombard-data-platform/scripts/`); the latter checks on-disk artifacts only, GCP-side items stay unchecked (`runbooks/onboard-jdbc-source.md:75-77`). Proof a source ran = a telemetry row.

## 10. In-flight work and doc/code contradictions

IN FLIGHT: ING `feature/db-mds-patch` (above); RES `feature/semarchy-data-load-tests` (`RES` facts here come from that tree; `dev/main.tf` `db_data_sources` may differ on main). History from reflog only: after 2026-09 the only local ING commit is `ab972cb` (`.git/logs/HEAD:93`); earlier `051a38a` "Adding reload_table mechanism". Whether `ab972cb` is merged: UNVERIFIED.

Contradictions (code wins):
- `ORCH/dags/ingestion_configs/README.md:36-46` says source config needs only `start_date`, `interval`; code also requires `cluster_size` (`validate:514`). Same README: clustering max 3 (`:130,174`) vs 4 (`:242`) vs code 4 (`validate:292`). `ORCH/README.md:13` points to root `/ingestion_configs/`; real `dags/ingestion_configs/`.
- `ING/README.md:11`, `terraform/README.md:3` mention Cloud Run Functions; only Terraform resource is `terraform_data.gcs_sync` (`ingestion_upload.tf:7`).
- `models.py:122` ExecutionSummary docstring omits `NO_NEW_DATA`; `models.py:175` `exit_code` maps unknown status to 1 while `run()` returns 0 for NO_NEW_DATA (property use not checked).
- `RES/guides/ADD_NEW_SOURCE_GUIDE.md`: contract format `name/version/fields` and `contracts/` dir (`:100-129`) vs real `dataContractSpecification` under `data_contracts/`; two secret schemes (`:361-400`) vs one in code; per-table `sql_queries/` (`:455-481`) vs `incremental_queries/sqlserver/` only; presets list `:194` omits `medium_single_node`, `large_single_node`; `<source>-cf-sa` as "Cloud Function SA" `:59-62`.
- `RES/guides/DATABASE_CONNECTION_MAPPING.md:159-160` offers `{source}_db_username/_password` secrets as option A; code reads only the single JSON secret (section 3 step 3). Its `jdbc_incremental_load.py:549` line numbers do not match the current file.
- `docs/DATA_PLATFORM_INGESTION.md:319-380` JDBC part is stale against code: entry point `src/jdbc_incremental_load.py` (real `src/ingestion/`, `:321`); task names and order (`:326-347`, includes `update_metadata`, `ingest_tables` SparkSubmitOperator); pool slots standard/large/xlarge=4/8/16 (`:331`); per-table keys `source_table`, `incremental_field`, `initial_watermark`, `primary_keys`, `data_contract` and `load_strategy: incremental|full` (`:361-367`) vs real keys (section 5); GCS layout `YYYY-MM-DD/part-*.avro` without `success|failed` (`:373-379`); `source_config.yaml` "SA name" (`:356`). Treat that doc as history; it is a copy of a file also under `CUR/docs/history/`.

## 11. Stale or wrong claims in lic-cursor-rules (JDBC)

Checked `CUR/reference/database-ingestion.md` (last_reviewed 2026-09-03), `runbooks/onboard-jdbc-source.md`, `runbooks/reload-a-table.md`.

| Claim | Verdict | Evidence |
|---|---|---|
| "SQL Server, Postgres, MySQL, Oracle" (`database-ingestion.md:14`) | **STALE/WRONG**: SQL Server only | `jdbc..py:344-347,400-402` |
| Runtime SA `{source}-dproc-sa` ingestion project (`:28`) | confirmed | `raw_source/main.tf:33-58` |
| Loader SA `{source}-cf-sa` transformation project (`:29`) | confirmed exists; no consumer found in ING | `raw_source/main.tf:61-66` |
| Avro under `{SCHEMA}/{TABLE}/{data_interval_end}/success/` (`:30`) | confirmed (also `failed/`) | `jdbc..py:1173-1225` |
| Secret `{source}-sql-server-credentials` (`:31`) | confirmed | `:330-342`, `locals.tf:4` |
| Telemetry `ingestion_telemetry.jdbc_ingestion` (`:32`) | confirmed | `data_warehouse_resources.tf:159`; `jdbc..py:74` |
| `db_data_sources`, hyphens only (`:33`) | confirmed (list is in both dev and prd) | `RES/dev/main.tf:248-259`; slug rules `ADD_NEW_SOURCE_GUIDE.md:43-47` |
| Soft contract gate, "data lands, failure recorded in telemetry" (`:34`) | **incomplete**: also Slack alert, `/failed/` prefix and exit code 2 | `jdbc..py:1955-1976` |
| Pool dynamic, `sync_dataproc_pool` sets slots (`:35`); raises if pool missing (`:86`) | confirmed; Terraform creates pool with 1 slot | `dataproc_config.py:186-192`; `cloud_composer.tf:263-274` |
| Presets and slots table (`:60-67`) | confirmed slots; worker counts not checked | `dataproc_config.py:83-126` |
| `custom_slots` throttles one source (`:69`) | confirmed; YAML key is `pool_slots` | `generate...py:96-98`, template `:61,141` |
| `reload_table` requires `force_full`, rejected at CI and runtime (`:48`) | confirmed | `validate:145-170`; `models.py:100-104` |
| `reload_table` = `WRITE_TRUNCATE` + GCS prune (`:46`) | confirmed | `gcs_to_bq_utils.py:469-474`; template `:322-340` |
| Prune retention "a code constant", not a YAML key (`reload-a-table.md:57`) | consistent with README "7 days"; constant location not read | UNVERIFIED location |
| Onboard step 2: "add identifier to `db_data_sources` in `dev/main.tf`" (`onboard-jdbc-source.md:34`) | **incomplete**: prd list is separate and has the same sources | `prd/main.tf:249-260` |
| Onboard step 6: "`release/*` -> dev" (`:69`) | confirmed for ING, ORCH, CON; **not for RES** (dev from `main`) | CICD section 6 |
| Never hand-write/edit DAG (`:65`) | confirmed | section 8 |
| Order in runbook (infra, secret, contracts+configs, generate) | works; contracts must be merged before first run since job downloads them at run time | `jdbc..py:515-521` |
| Bronze "mirrors source, no bad-row filter" (`:91-92`) | consistent: soft gate quarantines to `/failed/` and does not load them | template `:264` |

## 12. Open questions (UNVERIFIED)

1. Dataproc and Airflow task status on job exit code 2 (read `resilient_dataproc_operators.py:21-80`).
2. Network path from Dataproc to private source hosts (VPN/firewall/port 1433): CICD `networking-pipeline` (`main.tf:159`) and RES `network_config` not followed.
3. Who writes the secret version, and who runs RES apply for a new source.
4. Whether `release/*` ORCH/ING pipelines run tests or lint before apply (CICD module not read).
5. Whether lhdat, lomdat, mds, fdw contracts came from `setup_multi_database_sources.py`.
6. Contents of `ab972cb` relative to its base; whether merged to `release/1.2` or `main` (remote heads newer, unreadable).
7. Whether `execute_gcs_to_bq_load` guards a duplicate load of an already loaded interval.
8. Whether `target_table_name` snake_case is enforced (README `:84`).
9. Whether `spark.executor.cores/instances` are set by the Dataproc preset (`jdbc..py:1638-1641`).
10. Location of the 7-day reload retention constant; `docs/reload_table_full_reload.md` and `CUR/reference/orchestration.md` not read.
