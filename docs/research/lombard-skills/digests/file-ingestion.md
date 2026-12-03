# Digest: file ingestion (GCS files to BigQuery), as built. PARTIAL

Evidence digest for an agent skill. Citations are `repo/path:line`. `FIP/` = `file-ingestion-pattern`, `CICD/` = `lic-cicd-pipelines`, `CR/` = `lic-cursor-rules`. Anything not confirmed is marked UNVERIFIED. **Stopped at the time cap: sections 0, 1, 3, 6, 7, 8, 10, 11, 12 hold real findings; sections 2, 4, 5, 9 are thin or empty.**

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

## 2. Repo/file layout (thin)

| Path | Purpose |
| --- | --- |
| `FIP/ingestion/main.py` | Flask routes, dedup, large-file routing, archive copy, status metadata |
| `FIP/ingestion/config.py` | `DatasetConfig`, `SheetTarget`, `TableOptions`, `Env` |
| `FIP/ingestion/validator.py` | `ContractLoader`, `DataFrameValidator` (polars) |
| `FIP/ingestion/{bq_loader,reader,large_file_job,chunked_*}.py`, `cleanup/` | present, NOT read |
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

## 5. Config keys/contracts (partial)

| Key | Consumed at |
| --- | --- |
| `CONFIG_PATH` (gs:// or local) | `config.py:210`; set by Terraform `run.tf:96` to `gs://<project>-file-ingestion-config/<var.config_path>` |
| `LARGE_FILE_THRESHOLD_MB` (150), `MAX_FILE_SIZE_HARD_GB` (15), `LARGE_FILE_JOB_NAME` | `main.py:44-56,66` |
| `PROCESSED_BUCKET`, `TEMP_BUCKET`, `LOAD_STAGING_BUCKET` | `run.tf:100-101`, `job.tf:36-38` |
| `INGESTION_PROJECT_ID`, `WAREHOUSE_PROJECT_ID` | `main.py:378`, `run.tf:103-104` |
| `max_concurrency` (default 1), scaling per env | `run.tf:123-127`; defaults 0-2/0-5/0-10 per README:41 |

## 6. Environments, branches and deploy path

- Pipelines (`CICD/main.tf`): dev `dev-dp-file-ingestion` branch `release/.*`, backend `lic-dev-dmt-dp-dil-state` prefix `file-ingestion-pattern` (:1779-1817); prd `prd-dp-file-ingestion` branch `main`, `lic-prd-dmt-dp-dil-state` (:1873-1913). An older `dev-dmt-file-contracts` module uses branch `dev` (:865-870), which is the "two dev triggers" hazard in CR docs (it is the contracts repo, not `FIP`; CR wording is imprecise).
- App deploy: `FIP/terraform/cloudbuild.tf:40-62` defines a Cloud Build trigger running `cloudbuild-with-integration-tests.yaml`: build, run integration tests against the container, tag `COMMIT_SHA` and `latest`, push, `gcloud run services update` (`cloudbuild-with-integration-tests.yaml:129-163`). Infra via Terraform pipeline from CICD. Whether both trigger paths are active at once is UNVERIFIED.
- Terraform: google provider `>= 5.40, < 6.0` (`main.tf:9-18`); modules from `git@bitbucket.org:lombardinsurance/lic-modules.git` (`gcs.tf:2`, `run.tf:76`). Bitbucket module source versus GitHub CI is a possible breakage point: UNVERIFIED.
- Project IDs seen: `lic-dev-dmt-ingestion` (cloudbuild yaml :6) versus `lic-dev-dmt-dp-ing-0` (other docs) versus `lic-dev-dmt-dp-dil` state buckets. Which is the live file-ingestion project is UNVERIFIED.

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
- Only SUCCESS triggers the archive copy; PARTIAL_FAILURE does not (`main.py:1772-1783`).

## 9. Tests and local validation (not read)

Files exist under `FIP/tests/` (chunked reader, eventarc validation, polars pipeline, utils, integration with `run_integration_tests.py`). Local run: `CONFIG_PATH=dev/config.yaml gunicorn -b :8080 ingestion.main:app` (`README.md:322-329`). README names `tests/test_column_mapping.py` and `test_excel_structure.py` (:273-290); I did not confirm they exist.

## 10. In-flight work and doc/code contradictions

- No in-flight work found for `FIP` (clean checkout). Remote branches listed in `FIP/.git/packed-refs:2-14` (e.g. `feature/cleanup`, `release/1.0`) are unread.
- README says files over 150 MB are rejected with 413 (`README.md:6,39`); code routes them to a job (204) and 413s only above 15 GB (`main.py:741-765`). Trust code.
- README says pandas (`:152`); code uses polars (`main.py:9`, `validator.py:8`).
- Docs call the repo `file-ingestion-poc` (`DEPLOYMENT_GUIDE.md:4`).

## 11. Stale or wrong claims in lic-cursor-rules

- `CR/.../file-ingestion.md:78-82` repeats `ingestion-run-sa`; code uses `<project>-fi` (`service_acc.tf:2-3`).
- `:87-91` "two dev triggers on dev and release/.*" is not what CICD shows for `FIP` (single dev trigger on `release/.*`, `CICD/main.tf:1784`); the `dev` branch trigger is on the contracts repo (:870).
- `:38-40` large-file behaviour matches code.

## 12. Open questions (UNVERIFIED)

1. Contents of `file-ingestion-contracts` (not on disk): real config files, bucket names, Eventarc triggers.
2. Is `e220a7a` (origin/main) the same as local `cf0bab1`?
3. Does a GCS-to-BQ or SharePoint-file path exist in `lic-data-orchestration`? The `gcs_to_bq_utils.py` hits are API/JDBC loads, unread.
4. Which ingestion project is live; Bitbucket vs GitHub as canonical host.
5. The `/events:delete` UPDATE logic, `bq_loader.py`, large-file job code, cleanup module.
