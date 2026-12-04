# Digest: file ingestion (GCS files to BigQuery), as built

## Contents

- 0. Provenance and limits
- 1. What it is and where it sits
- 2. Repo/file layout
- 3. How it works end to end
- 4. How to make the common changes (also in `changes.md`)
- 5. Config keys/contracts
- 6. Environments, branches and deploy path
- 7. IAM, service accounts, secrets
- 8. Invariants and traps
- 9. Tests and local validation
- 10. In-flight work and doc/code contradictions
- 11. Stale or wrong claims in lic-cursor-rules
- 12. Open questions (UNVERIFIED)

Evidence digest for an agent skill. Citations are `repo/path:line`. `FIP/` = `file-ingestion-pattern`, `CICD/` = `lic-cicd-pipelines`, `CR/` = `lic-cursor-rules`. Anything not confirmed is marked UNVERIFIED. `LP/` = `lic-data-platform-resources`. All sections filled in round 3; items depending on the missing `file-ingestion-contracts` repo are marked UNVERIFIED.

## 0. Provenance and limits

- Read in full: `FIP/README.md`, `DEPLOYMENT_GUIDE.md`, `TERRAFORM_SYNC_GUIDE.md`, `cloudbuild-with-integration-tests.yaml`, `terraform/{main,cloudbuild,gcs,run,job,bigquery,data,service_acc}.tf`, `terraform/terraform.tfvars`, `dev/config.yaml`, `dev/contract.yaml`, `ingestion/config.py`. Read most of `ingestion/main.py` (lines 1-1126, 1209-1358, 1530-1963) and `ingestion/validator.py:1-170`. Also `CICD/main.tf` (file-ingestion modules), `CR/domains/data-platform/reference/file-ingestion.md`, `CR/.../runbooks/onboard-file-source.md`, `docs/2026-11-11-sharepoint-api-ingestion-handover.md:1-120`.
- Round 2 also read: `ingestion/bq_loader.py` (91-240, 724-783, 1282-1309; method index by grep), `ingestion/large_file_job.py:1-485` (all of `main()`), `main.py:339-368,453-486,1500-1565`, `ingestion/cleanup/IMPLEMENTATION_SUMMARY.md:1-70`, `tests/README.md:1-70`, `tests/integration/README.md` (grep), `terraform/variables.tf:255-263`, `terraform/job.tf` (grep), `CICD/main.tf:1826-1861,1040-1054`, `LP/` grep (below), `docs/` grep, `CR/generated/claude/.../registries/{capabilities,pipelines.generated,repos,intake}.yaml` (grep + `capabilities.yaml:179-193`).
- NOT read: `ingestion/{reader,chunked_ingestion,chunked_reader,logging_utils}.py`, `ingestion/cleanup/{processor,functions,excel_reader}.py` (summary doc only), `ingestion/utils/*`, test bodies (listed only), `scripts/*`, `docs/sharepoint-sim/*`, `docs/DATA_PLATFORM_INGESTION.md` beyond a grep, `bq_loader.py` load methods (253-585) and log methods (585-723, 837-1281).
- `LP/` = `lic-data-platform-resources`. **Orchestration has no file-ingestion code or config:** grep `file_ingestion|file-ingestion` (case-insensitive) over `gcp-data-platform/lic-data-orchestration` returned no files. No Airflow DAG orchestrates this pattern; it is event-driven (section 3).
- **`file-ingestion-contracts` is not on disk** (not in the checkout table, not found under L). Everything about triggers, buckets and the real `config.yaml` is second-hand (README, CICD, tests) and UNVERIFIED in code. Expected shape is derived from `FIP`'s loader/validator and fixtures (sections 4, 5).
- `FIP` branch `main`, HEAD `cf0bab1` (checkout table), clean. `FIP/.git/packed-refs:10` lists `origin/main` as `e220a7a`, a different SHA. Whether the checkout is behind origin is **UNVERIFIED**: no file shows ancestry (git not allowed), and a differing remote-tracking SHA alone proves nothing about order. The clone came from Bitbucket (`FIP/.git/logs/refs/remotes/origin/HEAD:1`), while CICD wires it as `scm_provider = "github"` (`CICD/main.tf:1781`). Which host is canonical is UNVERIFIED.

## 1. What it is and where it sits

- A Flask app on Cloud Run (`FIP/ingestion/main.py:26`, endpoints `/ingest` :439, `/backfill` :453, `/events` :489, `/events:delete` :838, `/` health :1936). It loads GCS files into BigQuery, driven by a YAML config of regex-routed datasets plus per-dataset data contracts (`FIP/ingestion/config.py:37-50,192-196`).
- **Live vs prototype: it is the current implementation, not a superseded prototype, on this evidence:** (a) `CICD/main.tf:1773-1819` (dev, branch `release/.*`) and `:1863-1915` (prd, branch `main`) run IaC pipelines on repo `file-ingestion-pattern`; (b) the pipeline env vars `TF_VAR_large_file_*`, `max_file_size_hard_gb`, `chunk_*` (`:1805-1813`) match variables the code reads (`main.py:44-56`, `run.tf:107-112`); (c) `CR/.../file-ingestion.md` calls it current. Whether the latest image is actually applied in dev/prd is UNVERIFIED (no cloud access). Last commit 2026-05-15 means no code change since; it does not mean stale.
- Two-repo split: `FIP` = runtime + infra (Cloud Run, logs dataset, temp/processed/staging buckets); `file-ingestion-contracts` = Eventarc triggers, source buckets, config/contract bucket, target datasets (`FIP/TERRAFORM_SYNC_GUIDE.md:46-57`, `FIP/terraform/terraform.tfvars:14`). CICD has pipelines for both (`CICD/main.tf:1822-1861,1918-1957`; the contracts one sets `TF_VAR_enable_config_sync=true`).
- **SharePoint is NOT part of this pattern.** `grep -i sharepoint` over all of `FIP` found nothing. SharePoint ingestion is the API pattern (Microsoft Graph list items, `lic-data-api-ingestion`, DAG `sharepoint_api_ingestion.py`): `docs/2026-11-11-sharepoint-api-ingestion-handover.md:1,56`. No SharePoint-drive-file to GCS path was found. Do not route SharePoint onboarding through `FIP`.

## 2. Repo/file layout

| Path | Purpose |
| --- | --- |
| `FIP/ingestion/main.py` | Flask routes, dedup, large-file routing, archive copy, status metadata |
| `FIP/ingestion/config.py` | `DatasetConfig`, `SheetTarget`, `TableOptions`, `Env` |
| `FIP/ingestion/validator.py` | `ContractLoader`, `DataFrameValidator` (polars) |
| `FIP/ingestion/bq_loader.py` | `BigQueryLoader`: table create/alter-add-columns (`:134`), `row_hash` (`:187`), insert/parquet/ndjson loads (`:224-350`), log tables `ingestion_logs`/`ingestion_steps` (`:585,1062,1133,1206`), duplicate queries (`:724,837,951`), `deactivate_rows_by_sha` (`:1282`) |
| `FIP/ingestion/large_file_job.py` | Entry point of the Cloud Run Job for large files (env-driven `main()`, `:43`); uses `chunked_ingestion.py`, `chunked_reader.py` |
| `FIP/ingestion/reader.py` | file readers (not read) |
| `FIP/ingestion/cleanup/{processor,functions,excel_reader,types}.py` | optional contract-driven cleanup (string/date/numeric/null/dedup/Excel metadata); only active when the contract sets `cleanup.enabled` (`main.py:279`, `cleanup/IMPLEMENTATION_SUMMARY.md:4`) |
| `FIP/ingestion/utils/{bq_column_names,duplicate_check,enrichment,gcs_metadata,hashing}.py` | helpers (not read) |
| `FIP/tests/` | see section 9 |
| `FIP/scripts/` | e.g. `get_revision_url.py` (`tests/integration/README.md:175`); not read |
| `file-ingestion-contracts/{contracts,configs,terraform}` | NOT ON DISK; layout inferred from `FIP/tests/README.md:48`, `tests/integration/README.md:35`, `CICD/main.tf:1847` (`iac_code_path = "terraform/"`) |
| `FIP/terraform/*.tf` | Cloud Run service, large-file Cloud Run Job, buckets, log dataset, Cloud Build trigger |
| `FIP/cloudbuild-with-integration-tests.yaml` | build, integration test, tag, deploy |
| `FIP/dev/config.yaml`, `dev/contract.yaml`, `dev/example_*` | local/dev examples (see trap in section 8) |

## 3. How it works end to end

1. File lands in a source bucket owned by `file-ingestion-contracts`; Eventarc (GCS finalize) via Pub/Sub posts to `/events` (`FIP/README.md:11,42,259-262`). **Trigger is event-driven, not scheduled.** Manual `/ingest` and date-range `/backfill` exist (`main.py:439-486`).
2. `/events` extracts bucket/name/generation from the Pub/Sub attributes; non-`OBJECT_FINALIZE` is skipped with 204 (`main.py:515-524,548-566`).
3. Object size read from metadata. Large `.xlsx/.xls` over the threshold: status metadata `failure`, 204 (`:574-587`).
4. Event dedup on (bucket, name, generation) via `has_recent_successful_event`, 204 if seen (`:590-624`). Large files in other formats than csv/txt/json/ndjson: 204 (`:60,627-639`).
5. Config resolved by `re.match(file_pattern, gs://bucket/path)`, **first matching dataset wins** (`config.py:192-196`). Large file with `large_files_accepted` false: 204 (`main.py:648-657`).
6. A `PROCESSING_STARTED` row is written to the log table (`:704-721`). Over `MAX_FILE_SIZE_HARD_GB` (default 15): 413, no retry (`:739-753`). Otherwise at or above `LARGE_FILE_THRESHOLD_MB` (default 150): start Cloud Run Job `LARGE_FILE_JOB_NAME`, return 204 (`:755-765`, `_start_large_file_job` :63-123). Else run `_ingest_single` in-service (`:767-768`).
7. `_ingest_single` (`:1209`): no config match -> log `FAILURE`/`CONFIG_MISS`, set object status metadata `failure`, 204 (`:1237-1299`). Per sheet/file: SHA-256 duplicate check (`:1551-1553`; `allow_duplicate` and re-upload bypass), contract validate and cast (`:1588-1595`), load into table partitioned by `load_datetime`, default MONTH (`:1602-1607`).
8. Success only: server-side copy to `PROCESSED_BUCKET` as `{src_bucket}/{src_dir}/{YYYYMMDD}/{HHMMSS}/{filename}` (`:143-183,1772-1778`). Final object custom metadata `ingestion_status` = success/failure (`:1925-1928`); HTTP 200, or 207 if any sheet failed (`:1932`).
9. Errors: timeouts return 500 so Pub/Sub retries (`:769-790`); any other exception returns 204 and is not retried (`:791-835`).
10. Delete events: `/events:delete` finds latest successes per target and marks them DELETE; skips if the same hash was re-uploaded (`:838-1031`). The `is_active = FALSE` UPDATE is described in `FIP/README.md:266`; I did not read that code (UNVERIFIED).

**Large-file path (Cloud Run Job, `large_file_job.py:43-485`).** Reads `GCS_URI`/`BUCKET`/`OBJECT_NAME`; exits 1 (writes `failure` metadata) on: processing disabled (`:62-75`), no `CONFIG_PATH` (`:84-94`), no dataset match (`:99-109`), `large_files_accepted` false (`:111-123`), over hard limit (`:125-142`), no `contract_path` (`:213-223`), no staging bucket (`:226-236`). Then: md5 duplicate check against the last SUCCESS for the destination table (`:152-196`); chunked read, validate, write NDJSON to `LOAD_STAGING_BUCKET` under `load-staging/` (`:259-293`); BQ load of those NDJSON files with schema from contract plus `file_sha256, load_datetime, execution_id, sheet_name` (`:299-325`); update sha, count rows, SUCCESS only if BQ count equals validated count (`:371-424`); log row; metadata `success` (`:470-471`). It does not copy to `PROCESSED_BUCKET` (no such reference in the file; grep of `getenv` shows none).

**Schema/contract handling.** Contract YAML/JSON with `name`, `version`, `fields[name,type,mode,description]`, optional `sheet_patterns`, optional `cleanup` (`validator.py:18-90`). Missing contract version only warns (`:46-62`). Missing columns are an error (`:146-158`); matching is case-insensitive (`:142-155`); extra columns go to a JSON column `extra_columns` (`:128,165-`). Added columns: `load_datetime`, `execution_id`, `sheet_name`, `file_sha256` (`main.py:313-331`), `row_hash` (README:247), `source_bucket_path`, `ingestion_log_id` (`validator.py:129-130`).

**Quarantine / error path.** No quarantine bucket or table exists (grep `quarantine` in `FIP`: no hits). A failed file stays in the source bucket and nothing moves. The evidence is: log row with `validation_status` (`VALIDATION_FAILURE` :1915, `LOAD_FAILURE` :1794, `EMPTY_FILE` :1691, `CONFIG_MISS` :1272), a `ingestion_steps` row, and the object's `ingestion_status` metadata. Logs go to dataset `LOG_DATASET`, table `ingestion_logs` plus `ingestion_steps` (`run.tf:98-105`).

## 4. How to make the common changes

**Where things live.** Almost every data change is in `file-ingestion-contracts` (not on disk), not in `FIP`. Evidence for its layout, all second-hand: contracts at `contracts/<domain>/<name>_contract.yaml` (`FIP/tests/README.md:48,58`, example `contracts/group_reporting/consort_trial_balance_contract.yaml`); config fragments at `configs/<area>/<name>_config.yaml`, merged into the one `config.yaml` that `CONFIG_PATH` points at, by "the contracts repo's merge/sync process" (`FIP/tests/integration/README.md:35,37`; `DEPLOYMENT_GUIDE.md:89-92`); the contracts pipeline runs with `TF_VAR_enable_config_sync=true` (`CICD/main.tf:1855`). Config bucket: `gs://<project>-file-ingestion-config/<config_path>` (`FIP/terraform/run.tf:96`; dev example `cloudbuild-with-integration-tests.yaml:15`). Treat every filename below as UNVERIFIED until that repo is available. `FIP` changes only for runtime behaviour (code) or runtime infra.

### 4.1 Onboard a new file dataset (UNVERIFIED where it depends on the contracts repo)

1. Write the contract YAML: `name`, `version`, `fields[name,type,mode,description]`, optional `sheet_patterns`, optional `cleanup` (`validator.py:18-90`). Real shape: `FIP/dev/contract.yaml`, `FIP/dev/example_contracts/contract_csv.yaml` (used by `tests/test_polars_pipeline.py:111`). Use only field names that survive BQ column sanitising (`ingestion/utils/bq_column_names.py`, UNVERIFIED body).
2. Add a `datasets:` entry: `id`, `file_pattern` (regex against `gs://bucket/path`, `re.match`), `contract_path`, `target{project_id,dataset_id,table_id}`, `reader_options`, optional `sheet_targets`, `large_files_accepted`, `allow_duplicate`, `duplicate_window_days`, `process_category`, `source_origin`, `table_options` (`config.py:37-50,87-156`). Real example: `FIP/dev/config.yaml:14-57` (one contract and table per sheet). Put the entry **before** any broader pattern, because the first match wins (`config.py:192-196`).
3. Source bucket and Eventarc trigger: in `file-ingestion-contracts` Terraform (`FIP/TERRAFORM_SYNC_GUIDE.md:46-57`, `DEPLOYMENT_GUIDE.md:110-123`). A bucket without a trigger never calls `/events`; a trigger without a matching `file_pattern` yields `CONFIG_MISS` (`main.py:1237-1299`). Exact Terraform variable names: UNVERIFIED.
4. Target dataset: `ensure_dataset` creates it (location from `DEFAULT_LOCATION`) and `ensure_table_and_alter_schema` creates the table with `table_options` partitioning/clustering (`bq_loader.py:91-98,134-185`). The runtime SA needs `bigquery.jobUser` on the ingestion project and write on the target (`FIP/terraform/bigquery.tf:11-20`); whether target datasets (in `dwh`/`dlh` projects) are granted by the contracts repo is UNVERIFIED.
5. If columns carry policy tags: `DATA_POLICY_TAGS` outputs come from `LP` (`LP/dev/outputs.tf:7`, `LP/prd/outputs.tf:7`); the SA's tag-setter role is `LP/data_governance_resources.tf:290-298`. Exact wiring in the contract: UNVERIFIED.
6. Test on dev before merging: `POST /ingest {"gcs_uri": "...", "dry_run": true}` (`main.py:439-450`; dry run is described in `capabilities.yaml:191`). Integration pattern: a dedicated bucket with no Eventarc trigger, test POSTs a synthetic event to the new revision URL (`FIP/tests/integration/README.md:47`).
7. Merge flow: contracts repo `release/.*` -> dev pipeline `dev-dp-file-contracts`; `main` -> prd `prd-dp-file-contracts` (`CICD/main.tf:1831,1837,1930`; prd branch from the earlier read, not re-read).

### 4.2 Change a contract or schema

- **Additive changes are automatic.** On a load, `ensure_table_and_alter_schema` adds any contract column missing from the BQ table; it never removes or retypes one, and a REQUIRED new column is added as NULLABLE (`bq_loader.py:134-169`). Bump the contract `version`; a missing version only warns (`validator.py:46-62`).
- **Removing, renaming or retyping a column is not handled.** Nothing drops or alters existing columns (`bq_loader.py:142`: "never remove columns"). A renamed field becomes a new empty column; the old one stays. The file's old column would be a "missing column", which is an error (`validator.py:146-158`). Plan a manual BQ DDL change outside this pattern (UNVERIFIED how Lombard does it).
- **Extra columns in the file** do not fail; they go into the JSON column `extra_columns` (`validator.py:128,165`). So a new source column appears silently there until the contract lists it.
- The service reads config/contract at request time or cached per instance: UNVERIFIED (`_load_config(env)` at `main.py:456`; caching not read). After a contract change, assume a fresh revision may be needed until checked.
- Sheet-level workbooks: contract per sheet via `sheet_targets`/`sheet_patterns` (`dev/config.yaml:14-57`, `validator.py` sheet_patterns).

### 4.3 Accept large files

1. Set `large_files_accepted: true` on the dataset entry (`main.py:648-657`; the job re-checks it, `large_file_job.py:111-123`). Without it, a file at or above `LARGE_FILE_THRESHOLD_MB` (default 150) gets 204 and is not loaded.
2. Format must be `.csv/.txt/.json/.ndjson` (`main.py:60,627-639`); large Excel is never loaded (`:574-587`). The job picks NDJSON for `.json/.ndjson`, else CSV with `,` separator and utf-8 hard-coded (`large_file_job.py:238-243,262-266`), so a `;`-separated or non-UTF-8 large CSV fails.
3. Contract must exist: `contract_path` empty fails the job (`large_file_job.py:213-223`).
4. Infra: job needs `LARGE_FILE_PROCESSING_ENABLED=true`, otherwise it exits 1 doing nothing (`large_file_job.py:62-75`). Terraform default is `true` (`terraform/variables.tf:259-263`), and both IaC pipelines set it true (`CICD/main.tf:1805,1901`). Job timeout default `5400s` (`variables.tf:256`), cpu/memory `large_file_job_cpu/memory` (`job.tf:51-52`); raise these in `FIP/terraform` and via pipeline env `TF_VAR_*` (`CICD/main.tf:1805-1813`).
5. Hard cap 15 GB (`MAX_FILE_SIZE_HARD_GB`): 413 at the service (`main.py:739-753`), and again in the job (`large_file_job.py:125-142`). Raising it is a Terraform variable `max_file_size_hard_gb` (`job.tf:47`); whether memory/timeout then suffice is UNVERIFIED.
6. Large path differences, see section 8: no archive copy, md5-based duplicate check, no `row_hash`/`source_bucket_path` columns in its schema (`large_file_job.py:301-306`).

### 4.4 Backfill

- Event-driven ingestion only sees new objects. For history: `POST /backfill {"bucket","prefix","start_date","end_date", "dry_run", "force"}`; all four of bucket, prefix, start, end are required, `start < end`, ISO dates (`main.py:454-474`). It lists blobs by **GCS `time_created`** within the window and calls `_ingest_single` for each, **synchronously inside one HTTP request** (`:477-486`). A large window will hit the Cloud Run request timeout (value UNVERIFIED; `run.tf` timeout not re-read) and a timeout returns 500, which Pub/Sub does not drive here because this is a manual call.
- It does not honour the large-file job path as a separate step: `_ingest_single` applies the same size routing as events (UNVERIFIED for the return payload of job starts). Backfill large files individually.
- Prefer `dry_run:true` first. Existing successes are skipped as duplicates unless `force:true` (below). Backfill already-loaded files with `force` and you double-load them: no row-level upsert exists (`load_dataframe` appends; `bq_loader.py:224-`, UNVERIFIED body past 240).
- Alternative for a handful of files: re-copy the objects within the bucket so Eventarc fires per object (new generation; dedup is on bucket+name+generation, `main.py:590-624`). Not verified against a real run.

### 4.5 Reprocess a failed file

- A failed file is **not moved**: it stays in the source bucket (section 3). Find it by object metadata `ingestion_status=failure` (`main.py:1925-1928`, `large_file_job.py` `set_ingestion_status_metadata`) or by log rows with `validation_status` in the log table (section 3).
- A failure is **not** a duplicate: the duplicate rule counts only a previous status `SUCCESS` or `DUPLICATE` for the same SHA, target and sheet (`main.py:1500-1502`; `bq_loader.py:724-776` uses the latest `log_sequence` row and requires `SUCCESS`). So after fixing the contract/config (4.2) or the file, either re-upload (new generation, new event) or `POST /ingest {"gcs_uri": "gs://..."}` (`main.py:439-450`). `force:true` is only needed when the same content did succeed before (`main.py:366-368`: status `BYPASS`).
- Timeouts (500) are retried by Pub/Sub on their own; other exceptions return 204 and are never retried (`main.py:769-835`), so those need a manual `/ingest`.
- A **partially loaded** failure: `PARTIAL_FAILURE` loads the sheets that passed and does not archive the file (`main.py:1772-1783`). Re-running without `force` skips sheets already `SUCCESS` (per sheet SHA key, `bq_loader.py:767-776` `sheet_name` clause) and loads the rest: inferred, UNVERIFIED by a test.
- Load failure mid-insert: the large job counts rows after load and fails on mismatch (`large_file_job.py:397-424`) but does not delete the rows it loaded, and the failure status is not SUCCESS, so a retry loads again: possible duplicate rows. Same-file rollback code not found; UNVERIFIED (`"no BQ load or rollback yet"` comment at `large_file_job.py:212`).
- To undo a successful load: delete the object in the source bucket; `/events:delete` marks the rows `is_active = FALSE` by `file_sha256` (`bq_loader.py:1282-1300`; `main.py:838-1031`). Deleted-then-re-uploaded files are treated as new (`main.py:1503-1510`).

## 5. Config keys/contracts

Dataset entry keys (`config.py:37-50,87-156`): see 4.1. Contract keys: 4.1 step 1. Table options consumed at `bq_loader.py:111-123` (`time_partitioning{type,field}`, `clustering_fields`); default partition `load_datetime` MONTH (`main.py:1602-1607`). Dedup keys: `allow_duplicate` (`main.py:1552`), `duplicate_window_days` (`main.py:1511`, `large_file_job.py:160`). Request flags `dry_run`, `force`, `gcs_uri` (`/ingest`), `bucket/prefix/start_date/end_date` (`/backfill`) at `main.py:439-486`. Job env: `GCS_URI|BUCKET+OBJECT_NAME`, `GENERATION`, `CONFIG_PATH`, `LOG_DATASET` (default `ingestion_logs`), `LOG_TABLE`, `DEFAULT_LOCATION`, `LARGE_FILE_PROCESSING_ENABLED` (`large_file_job.py:37-47,84,146-150,226`). `BQ_ROW_HASH_SLICE_ROWS` default 8192 (`bq_loader.py:211`).

| Key | Consumed at |
| --- | --- |
| `large_file_processing_enabled` (TF, default true) | `variables.tf:259-263` -> env `job.tf:46` -> `large_file_job.py:37-39` |
| `large_file_job_timeout` (default `5400s`) | `variables.tf:256` |
| `CONFIG_PATH` (gs:// or local) | `config.py:210`; set by Terraform `run.tf:96` to `gs://<project>-file-ingestion-config/<var.config_path>` |
| `LARGE_FILE_THRESHOLD_MB` (150), `MAX_FILE_SIZE_HARD_GB` (15), `LARGE_FILE_JOB_NAME` | `main.py:44-56,66` |
| `PROCESSED_BUCKET`, `TEMP_BUCKET`, `LOAD_STAGING_BUCKET` | `run.tf:100-101`, `job.tf:36-38` |
| `INGESTION_PROJECT_ID`, `WAREHOUSE_PROJECT_ID` | `main.py:378`, `run.tf:103-104` |
| `max_concurrency` (default 1), scaling per env | `run.tf:123-127`; defaults 0-2/0-5/0-10 per README:41 |

## 6. Environments, branches and deploy path

- Pipelines (`CICD/main.tf`): dev `dev-dp-file-ingestion` branch `release/.*`, backend `lic-dev-dmt-dp-dil-state` prefix `file-ingestion-pattern` (:1779-1817); prd `prd-dp-file-ingestion` branch `main`, `lic-prd-dmt-dp-dil-state` (:1873-1913). An older `dev-dmt-file-contracts` module uses branch `dev` (:865-870), which is the "two dev triggers" hazard in CR docs (it is the contracts repo, not `FIP`; CR wording is imprecise).
- App deploy: `FIP/terraform/cloudbuild.tf:40-62` defines a Cloud Build trigger running `cloudbuild-with-integration-tests.yaml`: build, run integration tests against the container, tag `COMMIT_SHA` and `latest`, push, `gcloud run services update` (`cloudbuild-with-integration-tests.yaml:129-163`). Infra via Terraform pipeline from CICD. Whether both trigger paths are active at once is UNVERIFIED.
- Terraform: google provider `>= 5.40, < 6.0` (`main.tf:9-18`); modules from `git@bitbucket.org:lombardinsurance/lic-modules.git` (`gcs.tf:2`, `run.tf:76`). Bitbucket module source versus GitHub CI is a possible breakage point: UNVERIFIED.
- Project IDs: the IaC pipelines pass `TF_VAR_ingestion_project_id=lic-dev-dmt-dp-dil` for dev (`CICD/main.tf:1849`, contracts pipeline; the pattern pipeline's equivalent at `:1805-1813`, not re-read) and `LP` consumers reference `lic_dev_dmt_dp_dil_file_ingestion_logs` in the "ingestion (dil) project" (`LP/dev/external_bigquery_consumers.tf:263-264`). So the live dev ingestion project is `lic-dev-dmt-dp-dil` on this evidence. `lic-dev-dmt-ingestion` in `cloudbuild-with-integration-tests.yaml:6` (and the integration-test trigger name) is probably legacy: UNVERIFIED.
- Contracts pipelines: dev `dev-dp-file-contracts` branch `release/.*`, backend `lic-dev-dmt-dp-dil-state` prefix `file-ingestion-contract` (singular) (`CICD/main.tf:1831,1837,1857-1860`); prd `prd-dp-file-contracts` (`:1930`).
- No Airflow/Composer involvement: orchestration repo has no file-ingestion hits (section 0).

## 7. IAM, service accounts, secrets

- Runtime SA is a project-factory-managed SA named `<ingestion_project_id>-fi`, read as a data source, not created (`FIP/terraform/service_acc.tf:1-4`). README's `ingestion-run-sa` is stale (`README.md:388`; `run.tf:83`).
- Grants: `bigquery.jobUser` on the ingestion project (`bigquery.tf:16-20`), `dataEditor` on the log dataset (`:11-13`), `objectAdmin` on temp/processed/staging buckets (`gcs.tf`). Cloud Build SA gets `serviceAccountUser` on it (`service_acc.tf:9-13`).
- Governance: `lic-data-platform-resources` grants the file-ingestion SA a custom "policy tag setter" role (`data_governance_resources.tf:281,290-298`; `main.tf:72`).
- No secrets in the files read. Log dataset for consumers: `lic_dev_dmt_dp_dil_file_ingestion_logs` (`lic-data-platform-resources/dev/external_bigquery_consumers.tf:264`).

## 8. Invariants and traps

- `file_pattern` is `re.match` and the first hit wins, so a broad pattern shadows later entries (`config.py:192-196`).
- Event handler returns 204 for most failures, so 204 does not mean loaded (`main.py:624,657,765,835`).
- Large files need `large_files_accepted: true` (`:648`); large Excel is never supported (`:574-587`).
- `dev/config.yaml` holds sandbox/real-looking partner patterns (`lic-sbx-dmt`, `lic-partnerships`); do not treat as a template (`dev/config.yaml:14-946`).
- Only SUCCESS triggers the archive copy; PARTIAL_FAILURE does not (`main.py:1772-1783`). The large-file job never archives (`large_file_job.py`, no PROCESSED_BUCKET use).
- **Same-path re-upload of identical content reloads it.** If the SHA matches a prior SUCCESS but the object still exists and its latest status for that URI is SUCCESS, `is_reupload` is set and the duplicate verdict is cancelled (`main.py:1531-1553`). The SHA check therefore mainly catches the same content at a different path or after a failure state. No row-level upsert exists, so a re-upload can double rows unless the downstream layer filters on `is_active`/`file_sha256`.
- **Duplicate rules differ by path.** Small path: SHA-256 per target and sheet, status SUCCESS/DUPLICATE, with `duplicate_window_days` (`main.py:1500-1526`). Large job: md5 equals the last success of the *destination table* (`large_file_job.py:154-171`), so a different file with identical content as the last one is skipped, and it only compares with the single latest success.
- Schema evolution is add-only; a missing contract column in a later file is an error (`bq_loader.py:134-169`, `validator.py:146-158`).
- `file_pattern` is case-sensitive `re.match` on the full URI (`config.py:192-196`); a pattern without `^gs://bucket/` anchors can match other buckets.
- Large CSV is read with a fixed `,` and utf-8 (`large_file_job.py:262-266`), whatever `reader_options` says for small files (`reader_options` use by the job: UNVERIFIED, not passed there).
- Terraform default `large_file_processing_enabled=true` but the job code defaults to false when the env is missing (`variables.tf:262`, `large_file_job.py:39`); a job deployed outside Terraform silently does nothing and exits 1.
- Missing `ingestion_log` access makes `has_successful_ingestion` return False, i.e. "not a duplicate" (`bq_loader.py:741-758`): a permission loss leads to double loads, not failures.
- `sheet_targets` ingest per sheet; a file can end `PARTIAL_FAILURE` with HTTP 207 (`main.py:1932`).

## 9. Tests and local validation

Files confirmed present (Glob): `tests/test_{chunked_reader,consort_cleanup_pipeline,eventarc_validation,polars_pipeline,utils_bq_column_names,utils_duplicate_check,utils_gcs_metadata,utils_hashing}.py`, `tests/integration/{run_integration_tests,event_payload,test_event_payload}.py`, fixtures `tests/integration/fixtures/{success,contract_fail}.csv`, `tests/requirements.txt`. **`tests/test_column_mapping.py` and `test_excel_structure.py`, named by `README.md:273-290`, do not exist** (Glob of `tests/**`). Test bodies not read.

| What | How | Needs |
| --- | --- | --- |
| Polars regression (no pandas-style `df["col"]=`) | `pytest tests/test_polars_pipeline.py -v` (`tests/README.md:8`) | no GCS/BQ; skips if `dev/example_contracts/contract_csv.yaml` missing (`test_polars_pipeline.py:111-113`) |
| Consort cleanup end-to-end | `python3 tests/test_consort_cleanup_pipeline.py` (`tests/README.md:17`) | a local xlsx under `test_files/` and the contracts repo checked out as sibling dir (`tests/README.md:47-48,55-58`); skips if contract missing (`test_consort_cleanup_pipeline.py:89-90`). README says pandas+openpyxl, though the app uses polars |
| Deps | `pip install -r tests/requirements.txt` (`tests/README.md:70`) | |
| Integration | build/deploy a revision, then `INTEGRATION_BUCKET=... REVISION_URL=$(python scripts/get_revision_url.py --project <p> [--region africa-south1]) python3 tests/integration/run_integration_tests.py` (`tests/integration/README.md:63,82,90,187`) | live GCP, and an integration-test entry merged into the real config (`:35-47`); Cloud Build trigger `lic-dev-dmt-ingestion-docker-integration-tests` (`:114`) |
| Local service | `CONFIG_PATH=dev/config.yaml gunicorn -b :8080 ingestion.main:app` (`README.md:322-329`) | still calls real BigQuery/GCS unless `dry_run` |
| Contract-only check | no standalone linter found; `ContractLoader().load(path)` then `DataFrameValidator(contract)` is what tests use (`large_file_job.py:299-300`, `test_polars_pipeline.py:116`) | |

The Cloud Build pipeline runs integration tests before tagging and deploying (`cloudbuild-with-integration-tests.yaml:129-163`). There is no unit test for the large-file job or `/backfill` found by filename.

## 10. In-flight work and doc/code contradictions

- No in-flight work found for `FIP` (clean checkout). Remote branches listed in `FIP/.git/packed-refs:2-14` (e.g. `feature/cleanup`, `release/1.0`) are unread.
- README says files over 150 MB are rejected with 413 (`README.md:6,39`); code routes them to a job (204) and 413s only above 15 GB (`main.py:741-765`). Trust code.
- README says pandas (`:152`); code uses polars (`main.py:9`, `validator.py:8`, `bq_loader.py:187` `pl.DataFrame`). `tests/README.md:31` also lists pandas.
- README service account `ingestion-run-sa` (`README.md:388`) versus code `<ingestion_project_id>-fi` (`terraform/service_acc.tf:2-3`; `run.tf:83`).
- README says `tests/test_column_mapping.py` and `test_excel_structure.py` exist (`README.md:273-290`); they do not (section 9).
- Large-file job message "not set up yet" and the README's "rejected" framing are both superseded by `variables.tf:259-263` default true.
- `cleanup/IMPLEMENTATION_SUMMARY.md:19` lists `cleanup/logging_utils.py`; Glob of `ingestion/cleanup/` shows no such file (it has `types.py`, `functions.py`, `processor.py`, `excel_reader.py`, `__init__.py`).
- Docs call the repo `file-ingestion-poc` (`DEPLOYMENT_GUIDE.md:4`).
- `LP/data_lake_resources.tf:57-85` creates "temp bucket for SAM file ingestion" (plus Reinsurance Treaties and Credit Ratings variants); the strategy docs name "SAM feeds" as the file ingestion use (`docs/dp-strat-ops-technical-data-platform-strategy.md:41-49`). Whether those buckets are source buckets for this pattern: UNVERIFIED (names say temp).

## 11. Stale or wrong claims in lic-cursor-rules

- `CR/.../file-ingestion.md:78-82` repeats `ingestion-run-sa`; code uses `<project>-fi` (`service_acc.tf:2-3`).
- `:87-91` "two dev triggers on dev and release/.*" is not what CICD shows for `FIP` (single dev trigger on `release/.*`, `CICD/main.tf:1784`); the `dev` branch trigger is on the contracts repo (:870).
- `:38-40` large-file behaviour matches code.
- `CR/generated/claude/lombard-data-platform/registries/pipelines.generated.yaml:68-89`: "MULTIPLE TRIGGERS for file-ingestion-pattern/dev: dev-dmt-file-ingestion->'dev', dev-dp-file-ingestion->'release/.*'". `CICD/main.tf` at HEAD `82bbad3` has no `dev-dmt-file-ingestion` (grep: only `dev-dp-file-ingestion` `:1779`); the `dev` branch trigger that exists is `dev-dmt-file-contracts` (`:865`). Stale or from another CICD revision.
- `CR/.../registries/capabilities.yaml:183-189`: threshold/hard limit/413/`large_files_accepted`/`LARGE_FILE_PROCESSING_ENABLED` claims match the code (`main.py:44-56,648,739-765`; `large_file_job.py:62`). "Dedup is by SHA-256" is true for the small path only; the large job uses md5 (`large_file_job.py:154-171`). "Bypass with force" is true for `/ingest` and `/backfill` (`main.py:447,464`).
- `repos.yaml:123` lists Parquet and XML as supported; large path supports only csv/txt/json/ndjson (`main.py:60`); small-file support for parquet/xml: UNVERIFIED (`reader.py` not read).
- `CR/.../registries/capabilities.yaml:193` and CR runbooks assume `file-ingestion-contracts` exists; consistent with CICD, but the repo is not on disk here.

## 12. Open questions (UNVERIFIED)

1. Contents of `file-ingestion-contracts` (not on disk): real config files, bucket names, Eventarc triggers.
2. Is `e220a7a` (origin/main) the same as local `cf0bab1`?
3. Orchestration: no file-ingestion code or config (grep, section 0). A GCS-to-BQ helper in orchestration, if any, is a separate (API/JDBC) path and unread.
4. Bitbucket vs GitHub as canonical host (the clone is from Bitbucket; CICD says GitHub; modules are sourced from Bitbucket).
5. Rollback or cleanup of rows after a failed or mismatched large-file load; `load_dataframe` append behaviour past `bq_loader.py:240`; whether config/contracts are cached per instance.
6. Names of Terraform variables and files in `file-ingestion-contracts` for buckets and Eventarc triggers; how contract-level policy tags are declared.
7. Request timeout of the Cloud Run service (affects `/backfill` window size).
8. Are the SAM "temp" buckets in `LP/data_lake_resources.tf:57-85` sources for this pattern?
9. Small-file support for parquet/xml (`reader.py`).
