# Common changes: file ingestion

Source: `references/evidence.md` section 4 (digest `docs/research/lombard-skills/digests/file-ingestion.md`, section 4).
Paths are relative to the Lombard root (`~/lombard`). Checkout facts: `FIP` branch `main`, HEAD `cf0bab1`, clean
(digest section 0). Almost all data changes live in `file-ingestion-contracts`, which is NOT on disk. Every step that
depends on it is UNVERIFIED. `FIP` changes only runtime behaviour or runtime infra.

## 1. Onboard a new file dataset (UNVERIFIED where it depends on the contracts repo)

Files, in edit order:

1. Contract YAML: `contracts/<domain>/<name>_contract.yaml` in `file-ingestion-contracts` (UNVERIFIED layout;
   `FIP/tests/README.md:48,58`). Keys: `name`, `version`, `fields[name,type,mode,description]`, optional
   `sheet_patterns`, optional `cleanup` (`FIP/ingestion/validator.py:18-90`). Real shape: `FIP/dev/contract.yaml`,
   `FIP/dev/example_contracts/contract_csv.yaml`. Use only field names that survive BQ column sanitising
   (`ingestion/utils/bq_column_names.py`, UNVERIFIED body).
2. Config fragment: `configs/<area>/<name>_config.yaml` (UNVERIFIED; `FIP/tests/integration/README.md:35,37`). Add a
   `datasets:` entry with `id`, `file_pattern` (regex, `re.match` on `gs://bucket/path`), `contract_path`,
   `target{project_id,dataset_id,table_id}`, `reader_options`, optional `sheet_targets`, `large_files_accepted`,
   `allow_duplicate`, `duplicate_window_days`, `process_category`, `source_origin`, `table_options`
   (`FIP/ingestion/config.py:37-50,87-156`). Example: `FIP/dev/config.yaml:14-57`.
   **Place the entry before any broader pattern. First match wins** (`FIP/ingestion/config.py:192-196`).
   Fragments are merged into the one `config.yaml` that `CONFIG_PATH` points at, by the contracts repo's merge/sync
   process (`FIP/DEPLOYMENT_GUIDE.md:89-92`, UNVERIFIED).
3. Source bucket and Eventarc trigger: `file-ingestion-contracts` Terraform (`FIP/TERRAFORM_SYNC_GUIDE.md:46-57`,
   `FIP/DEPLOYMENT_GUIDE.md:110-123`). Exact variable names: UNVERIFIED. A bucket without a trigger never calls
   `/events`. A trigger without a matching `file_pattern` gives `CONFIG_MISS` (`FIP/ingestion/main.py:1237-1299`).
4. Target dataset and table: `ensure_dataset` (location from `DEFAULT_LOCATION`) and `ensure_table_and_alter_schema`
   with `table_options` partitioning and clustering (`FIP/ingestion/bq_loader.py:91-98,134-185`). Runtime SA needs
   `bigquery.jobUser` on the ingestion project and write on the target (`FIP/terraform/bigquery.tf:11-20`). Whether the
   contracts repo grants target datasets (`dwh`/`dlh` projects): UNVERIFIED.
5. Policy tags, only if columns carry them: `DATA_POLICY_TAGS` outputs from `lic-data-platform-resources`
   (`LP/dev/outputs.tf:7`, `LP/prd/outputs.tf:7`); tag-setter role `LP/data_governance_resources.tf:290-298`. Exact
   wiring in the contract: UNVERIFIED.

Check: dry run on dev. `POST /ingest {"gcs_uri": "...", "dry_run": true}` (`FIP/ingestion/main.py:439-450`; dry run
also in `capabilities.yaml:191`). Integration pattern: dedicated bucket with no Eventarc trigger; the test POSTs a
synthetic event to the new revision URL (`FIP/tests/integration/README.md:47`).

Merge flow: contracts repo `release/.*` goes to `dev-dp-file-contracts`; `main` goes to `prd-dp-file-contracts`
(`CICD/main.tf:1831,1837,1930`; prd branch from an earlier read, not re-read).

## 2. Change a contract or schema

1. Additive change: add the column to the contract `fields`. On the next load `ensure_table_and_alter_schema` adds any
   missing column; it never removes or retypes one; a REQUIRED new column is added as NULLABLE
   (`FIP/ingestion/bq_loader.py:134-169`). Bump the contract `version` (a missing version only warns:
   `FIP/ingestion/validator.py:46-62`).
2. Remove, rename or retype a column: NOT handled by the pipeline (`FIP/ingestion/bq_loader.py:142`, "never remove
   columns"). A renamed field becomes a new empty column; the old one stays. A file missing an old column is an error
   (`FIP/ingestion/validator.py:146-158`). Plan a manual BQ DDL change outside this pattern (UNVERIFIED how Lombard
   does it).
3. Extra columns in a file do not fail; they go to the JSON column `extra_columns` (`validator.py:128,165`). Add the
   column to the contract to make it typed.
4. Sheet workbooks: contract per sheet via `sheet_targets`/`sheet_patterns` (`FIP/dev/config.yaml:14-57`,
   `validator.py` sheet_patterns).
5. Whether the service reads config/contract per request or caches per instance: UNVERIFIED (`_load_config(env)` at
   `FIP/ingestion/main.py:456`). After a contract change, assume a new revision may be needed until checked.

Check: dry run as in section 1, then a load of a test file on dev.

## 3. Accept large files

1. Set `large_files_accepted: true` on the dataset entry (`FIP/ingestion/main.py:648-657`; the job re-checks it,
   `FIP/ingestion/large_file_job.py:111-123`). Without it a file at or above `LARGE_FILE_THRESHOLD_MB` (default 150)
   gets 204 and is not loaded.
2. Check the format: `.csv/.txt/.json/.ndjson` only (`FIP/ingestion/main.py:60,627-639`). Large Excel is never loaded
   (`main.py:574-587`). The job picks NDJSON for `.json/.ndjson`, else CSV with `,` and utf-8 hard-coded
   (`large_file_job.py:238-243,262-266`). A `;`-separated or non-UTF-8 large CSV fails.
3. Contract must exist: empty `contract_path` fails the job (`large_file_job.py:213-223`).
4. Infra: job needs `LARGE_FILE_PROCESSING_ENABLED=true`, else it exits 1 with no work (`large_file_job.py:62-75`).
   Terraform default `true` (`FIP/terraform/variables.tf:259-263`); both IaC pipelines set it true (`CICD/main.tf:1805,1901`).
   Job timeout default `5400s` (`variables.tf:256`); cpu/memory `large_file_job_cpu`/`large_file_job_memory`
   (`FIP/terraform/job.tf:51-52`). Raise these in `FIP/terraform` and via pipeline env `TF_VAR_*`
   (`CICD/main.tf:1805-1813`).
5. Hard cap 15 GB (`MAX_FILE_SIZE_HARD_GB`): 413 at the service (`main.py:739-753`) and again in the job
   (`large_file_job.py:125-142`). To raise it, set Terraform variable `max_file_size_hard_gb` (`FIP/terraform/job.tf:47`).
   Whether memory and timeout then suffice: UNVERIFIED.

Check: dry run; then confirm the job execution and `ingestion_status` metadata on the object (`success` or `failure`).

## 4. Backfill a date range

1. Dry run first: `POST /backfill {"bucket","prefix","start_date","end_date","dry_run":true}`. All four of bucket,
   prefix, start, end are required; `start < end`; ISO dates (`FIP/ingestion/main.py:454-474`).
2. Backfill lists blobs by GCS `time_created` in the window and calls `_ingest_single` for each, synchronously inside
   one HTTP request (`main.py:477-486`). Keep the window small. A timeout returns 500 (Cloud Run timeout value:
   UNVERIFIED; `run.tf` not re-read).
3. Large files in the window: `_ingest_single` applies the same size routing as events (UNVERIFIED for the return
   payload of job starts). Backfill large files individually.
4. Existing successes are skipped as duplicates unless `force: true`. `force` on already-loaded files double-loads:
   no row-level upsert (`load_dataframe` appends; `bq_loader.py:224-`, body past line 240 UNVERIFIED).
5. Alternative for a few files: re-copy the object within the bucket so Eventarc fires again (new generation; dedup is
   on bucket+name+generation, `main.py:590-624`). Not verified against a real run.

## 5. Reprocess a failed file

1. A failed file is NOT moved. It stays in the source bucket (`FIP/ingestion/main.py:1925-1928`). Find it by object
   metadata `ingestion_status=failure` or by log rows with `validation_status` (`bq_loader.py`, log tables
   `ingestion_logs`/`ingestion_steps`, `FIP/terraform/run.tf:98-105`).
2. Fix the contract or config (section 2 or section 1), or the file.
3. Re-run: re-upload the file (new generation, new event), or `POST /ingest {"gcs_uri": "gs://..."}`
   (`main.py:439-450`).
4. `force: true` is needed only when the same content already succeeded (`main.py:366-368`, status `BYPASS`). A failure
   is not a duplicate: the duplicate rule counts only previous status `SUCCESS` or `DUPLICATE` for the same SHA, target
   and sheet (`main.py:1500-1502`; `bq_loader.py:724-776`).
5. Undo a successful load: delete the object in the source bucket. `/events:delete` marks the rows `is_active = FALSE`
   by `file_sha256` (`bq_loader.py:1282-1300`; `main.py:838-1031`). Re-uploaded after delete is treated as new
   (`main.py:1503-1510`).

Check: the log row shows `SUCCESS`; the object metadata shows `ingestion_status=success`; for a SUCCESS on the small
path, the object is copied to `PROCESSED_BUCKET` (`main.py:1772-1778`).
