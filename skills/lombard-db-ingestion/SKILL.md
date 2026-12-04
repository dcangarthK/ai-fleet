---
id: lombard-db-ingestion
name: lombard-db-ingestion
version: 1
description: Use when onboarding or changing a SQL Server (JDBC) database source on the Lombard data platform: source config, table YAML, contract, connection secret, schedule, reload.
agents: [claude, codex, opencode]
risk: prompt-only
---
# Lombard DB (JDBC) source ingestion

Paths are relative to `~/lombard`. Repo short names: ING = `gcp-data-platform/lic-data-ingestion`, ORCH = `gcp-data-platform/lic-data-orchestration`, CON = `gcp-data-platform/lic-data-contracts`, RES = `lic-data-platform-resources`, CICD = `lic-cicd-pipelines`, CUR = `lic-cursor-rules/domains/data-platform`.
One Composer DAG per source, one Dataproc PySpark job per table: Avro to GCS raw, then BigQuery bronze. Facts are from the digest `references/evidence.md` (remote fetch 2026-12-03), read from checkouts without git: ING `feature/db-mds-patch` `ab972cb` clean, **IN FLIGHT**; ORCH and CON `release/1.2`; RES `feature/semarchy-data-load-tests`, **IN FLIGHT**; CICD `main` `82bbad3`.
## Stop rules

1. The `lombard-guard` rules apply (no commit, no push, no secrets, no apply). Digest "commit" and "merge" steps are owner steps: edit the working tree, list the files.
2. Never hand-edit generated DAGs `ORCH/dags/<source_underscored>_ingestion.py`. The generator rewrites all sources when the template changes (`generate_jdbc_source_ingestion_dags.py:135-140`). Hand edits lack pool sync, reload cleanup and cluster delete (`CUR/reference/database-ingestion.md:90`).
3. Never bypass validation. Run `python scripts/validate_ingestion_configs.py` in ORCH after every config edit (a local rule of this skill; the validator's allowed keys are at `validate_ingestion_configs.py:370-377`, required keys at `:387`).
4. Never write a secret value into a file, prompt or report. Name only the secret `<source>-sql-server-credentials` and its JSON keys `username`, `password` (`jdbc_incremental_load.py:330-342`).
5. Do not rename a source slug or remove a `db_data_sources` entry. The slug builds `<source>-sql-server-credentials` (`RES/modules/raw_source/main.tf:84-97`, `locals.tf:4`), `<source>-dproc-sa` (`raw_source/main.tf:33-58`) and `<source>-pool` (`RES/cloud_composer.tf:263-274`). Moving a managed resource needs a proven migration path.
6. Do not edit a published contract version in place. Bump = new `_v<ver>.yaml` plus `data_contract_version` in the table YAML (`CON/terraform/main.tf:45-47` enforces immutability for data-share only; JDBC UNVERIFIED).

## Where things are

| Cite as | Path (under repo) | What it is for |
|---|---|---|
| `jdbc_incremental_load.py` | ING `src/ingestion/` | Whole Spark job: watermark, read, contract check, write, telemetry |
| `models.py` | ING `src/ingestion/` | `IngestionConfig`, `ExecutionSummary`, statuses |
| `jdbc_ingestion_dag_template.py` | ORCH `scripts/templates/` | DAG template: one task chain per table |
| `generate_jdbc_source_ingestion_dags.py` | ORCH `scripts/` | Writes generated DAGs; reads `pool_slots` |
| `validate_ingestion_configs.py` | ORCH `scripts/` | Validates source and table YAML |
| `source_config.yaml` | ORCH `dags/ingestion_configs/<source>/` | Per-source schedule, `cluster_size`, `pool_slots` |
| `<Table>.yaml` | ORCH `dags/ingestion_configs/<source>/<schema>/` | Per-table load config |
| `dataproc_config.py`, `gcs_to_bq_utils.py` | ORCH `dags/utils/` | Cluster presets and pool sync; GCS Avro to bronze |
| `<Table>_v<ver>.yaml` | CON `data_contracts/<source>/<schema>/` | Data contract: servers, fields |
| `db_data_sources` | RES `dev/main.tf:248-259`, `prd/main.tf:249-260` | Source list per environment |
| `main.tf` | RES `modules/raw_source/` | Per-source secret, SAs, buckets |
| `cloud_composer.tf` | RES | Composer env maps, pool with 1 slot |
| `ingestion_upload.tf` | ING `terraform/` | Syncs `src/ingestion` to scripts bucket |

## How it runs end to end

1. Composer parses the generated DAG; tables are found at parse time (`ORCH/dags/utils/ingestion_config.py:74-137`). Generated DAGs are paused on creation (`jdbc_ingestion_dag_template.py:101`).
2. Per table: `sync_dataproc_pool` -> `create_dataproc_cluster` -> `submit_ingest_job__<schema>__<table>` -> `check_gcs_data__` -> `load_gcs_to_bq__` -> `update_bronze_bigquery__` -> optional `cleanup_reload_snapshots__` (`jdbc_ingestion_dag_template.py:179-312`).
3. Job reads the table contract at `gs://<contracts bucket>/<source>/<schema>/<table>_v<version>.yaml` (`jdbc_incremental_load.py:515-521`). Server entry is chosen by `--environment` (`jdbc_incremental_load.py:2287`).
4. Watermark from telemetry table `ingestion_telemetry.jdbc_ingestion`: reuse a SUCCESS row for the same interval, else low = previous SUCCESS `high_watermark` (`jdbc_incremental_load.py:532-617`). NULL bounds = `NO_NEW_DATA`, exit 0 (`jdbc_incremental_load.py:1874-1887`).
5. Read via Spark JDBC with partitions (`jdbc_incremental_load.py:963-1106`). Contract check is a soft gate (`jdbc_incremental_load.py:1852-1863`, `1955-1976`).
6. Write Avro to `gs://<raw>/<schema>/<table>/<data_interval_end>/<success|failed>/` (`jdbc_incremental_load.py:1173-1225`).
7. Bronze load reads only `/success/*.avro` (`jdbc_ingestion_dag_template.py:264`).

## Common changes

Steps and citations: `references/evidence.md` section 4 (no `changes.md`: that section is short).

1. **New table, existing source.** Edit in order: (a) CON `data_contracts/<source>/<schema>/<Table>_v<ver>.yaml`; (b) ORCH `dags/ingestion_configs/<source>/<schema>/<Table>.yaml`; (c) run `validate_ingestion_configs.py`. Do not edit the DAG. Check: validator passes. Contract must be merged before the first run (`jdbc_incremental_load.py:515-521`).
2. **New source.** Edit in order: (a) CON contracts; (b) RES add the slug to `db_data_sources` in both `dev/main.tf` and `prd/main.tf` (separate lists, `prd/main.tf:249-260`); (c) owner adds the secret version (below); (d) ORCH `source_config.yaml` and table YAMLs, validate, then `python scripts/generate_jdbc_source_ingestion_dags.py`; (e) ING only if new Python modules. Check: validator; generated DAG present; a telemetry row proves the source ran (`CUR/runbooks/onboard-jdbc-source.md:75-77`).
3. **Reload a table.** In the table YAML set `load_strategy: force_full` and `reload_table: true`, then validate (`validate_ingestion_configs.py:145-170`). Load uses `WRITE_TRUNCATE` (`gcs_to_bq_utils.py:469-474`). Check: validator; cleanup runs only after a successful load (`jdbc_ingestion_dag_template.py:321-340`).
4. **Throttle one source.** Set `pool_slots` in `source_config.yaml` (`generate_jdbc_source_ingestion_dags.py:96-98`). Allowed: 1, 2, 3, 4, 8, 16 (`dataproc_config.py:83-126`). Check: validator. Stuck-queued tasks: `CUR/reference/database-ingestion.md:85-86`.
5. **Cluster size.** Set `cluster_size` for `development` and `production` in `source_config.yaml`. Presets: `dataproc_config.py:83-126`. Check: validator (`validate_ingestion_configs.py:476-483,514`).

**Secret (owner step).** Terraform creates `<source>-sql-server-credentials` empty (`RES/modules/raw_source/main.tf:84-97`). The owner adds a version with JSON `username`/`password` (`CUR/runbooks/onboard-jdbc-source.md:44-45`). Who does it: UNVERIFIED.

## Traps

- Only SQL Server is supported; other engines raise `ValueError` (`jdbc_incremental_load.py:344-347,400-402`). `CUR/reference/database-ingestion.md:14` is stale.
- A contract failure writes data to `/failed/`, sends Slack, and exits 2 (`jdbc_incremental_load.py:1955-1976`, `2344`). Nothing in `/failed/` is loaded (`jdbc_ingestion_dag_template.py:264`).
- Only SUCCESS rows move the watermark, so a contract-failed interval is re-read next run (`jdbc_incremental_load.py:532-617`).
- `reload_table: true` requires `force_full`; `incremental_column` is forbidden with `force_full` (`validate_ingestion_configs.py:131-170`; `ING/src/ingestion/models.py:100-104`).
- Contract has exactly one model, keyed by SQL source table name (`jdbc_incremental_load.py:1250-1257`). `incremental_column` DB type comes only from contract `sqlserverType` (`jdbc_incremental_load.py:1361`).
- Credentials: secret only. Host, port, database: contract `servers` map (`CON/README.md:52-61`). Host may be `host\instance` (`jdbc_incremental_load.py:388-393`).
- TLS: `trustServerCertificate=true`, `hostNameInCertificate=*`; certificate not verified (`jdbc_incremental_load.py:421,1001-1002`).
- Generated DAGs are overwritten by the generator (`generate_jdbc_source_ingestion_dags.py:135-140`).
- Job module list is hard-coded; a module not in `PYTHON_FILE_URIS` is invisible (`jdbc_ingestion_dag_template.py:72-88`).
- Changing only a `.sql` or jar does not redeploy ING; the hash covers `**/*.py` (`ING/terraform/ingestion_upload.tf:10-12,15-24`).
- ORCH and CON syncs use delete; removing a contract file removes it from the bucket (`CON/terraform/main.tf:23-43`; ORCH `terraform/main.tf:9-15,42-54`).
- A source missing from `db_data_sources` is missing from Composer maps (`RES/cloud_composer.tf:28-63`). Exact runtime error: UNVERIFIED.
- Pool `<source>-pool` must exist (Terraform makes 1 slot); sync raises if missing (`dataproc_config.py:186-192`).
- Dev and prod schedules must be at least 1 hour apart (`validate_ingestion_configs.py:581`).
- Column names differing only in special characters collide after Avro sanitising and fail (`jdbc_incremental_load.py:1157-1168`).
- New columns appear on append; type changes do not (`gcs_to_bq_utils.py:508-511`).
- Repeated load of a successful interval with `WRITE_APPEND` can duplicate rows (code reasoning, not tested).
- Reload prune deletes dated raw folders older than 7 days, only after a successful load (`ORCH/dags/ingestion_configs/README.md:87-104`).
- Contract generator knows only legacy-data-warehouse and marshall-surety; output has placeholders (`<OWNER>`, `<STATUS>`) to fill (`CON/src/data_contracts_utils.py:15-26`).
- `timestamp`/`rowversion` map to Binary (`spark_type_mapper.py:138-139`), IN FLIGHT on `feature/db-mds-patch`. Do not assume it is deployed.
- Docs disagree with code (`cluster_size` required, `validate_ingestion_configs.py:514`; clustering max 4, `:292`). Code wins.

## Not known

- **IN FLIGHT.** ING `feature/db-mds-patch` (`ab972cb`): deployed contents unknown; remote `release/1.2` (`bd14a97`) and `main` (`d207d82`) unreadable. Check the deploy branch first.
- **IN FLIGHT.** RES `feature/semarchy-data-load-tests`: `db_data_sources` may differ on `main`. Check `dev/main.tf` and `prd/main.tf` on `main`.
- UNVERIFIED: Dataproc and Airflow status on exit code 2 (`resilient_dataproc_operators.py:21-56` not read); network path from Dataproc to private source hosts (VPN, firewall, port 1433); who adds secret versions and runs RES apply; whether release pipelines run tests or lint (CICD module not read); whether lhdat, lomdat, mds, fdw contracts came from `setup_multi_database_sources.py`; whether `target_table_name` must be snake_case (`ORCH/dags/ingestion_configs/README.md:84`); whether a duplicate load of a loaded interval is guarded; whether presets set `spark.executor.cores` (`jdbc_incremental_load.py:1638-1641`).
- Stale, do not use: `docs/DATA_PLATFORM_INGESTION.md:319-382`; `RES/guides/ADD_NEW_SOURCE_GUIDE.md`.
- Deploy branch: release/* deploys dev for ORCH, ING, CON; RES dev deploys from `main` (`CICD/main.tf:1154-1163`). `CUR/runbooks/onboard-jdbc-source.md:69` says release/*.

## References

- `references/evidence.md`: full cited digest with contents list. Read the section for your change; sections 10 and 12 list open items.
