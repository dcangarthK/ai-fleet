---
id: lombard-file-ingestion
name: lombard-file-ingestion
version: 1
description: Use when a task touches file drops, uploads, large files, landing or source buckets, GCS file loads to BigQuery, backfill or file contracts on the Lombard data platform.
agents: [claude, codex, opencode]
risk: prompt-only
---
# Lombard file ingestion (GCS files to BigQuery)

Paths are relative to the Lombard root (`~/lombard`). Pattern: event-driven GCS file to BigQuery loader (Flask on
Cloud Run plus a Cloud Run Job for large files). Repos: `file-ingestion-pattern` (FIP, runtime and infra) and
`file-ingestion-contracts` (NOT ON DISK: triggers, buckets, config, contracts).
Facts from the evidence digest, FIP branch `main`, HEAD `cf0bab1`, clean (digest section 0). Items marked UNVERIFIED
are not checked; check them before you rely on them.

## Stop rules

The `lombard-guard` rules apply (no commit, no push, no secrets, no apply).

- Do not hand-edit `dev/config.yaml`: it holds real-looking partner patterns, do not copy it as a template (`FIP/dev/config.yaml:14-946`).
- Do not reorder `datasets:` carelessly. The first `file_pattern` that `re.match`es wins (`FIP/ingestion/config.py:192-196`).
- Do not use `force` or `allow_duplicate` to reload data that already loaded. There is no row-level upsert, so rows double (`FIP/ingestion/bq_loader.py:224-`, body past 240 UNVERIFIED).
- Do not expect a removed, renamed or retyped column to be handled. The loader only adds columns (`FIP/ingestion/bq_loader.py:142`); plan the BQ DDL change by hand.
- Do not move or re-type existing Terraform resources (buckets, triggers, the job) without a proven `moved`/`import` path (`lombard-guard`).
- Do not route SharePoint through this pattern. It is the API pattern (`docs/2026-11-11-sharepoint-api-ingestion-handover.md:1,56`).
- Do not put secret values in a brief or report. None were found in the files read (digest section 7).

## Where things are

| Thing | Path | For |
|---|---|---|
| Flask service | `FIP/ingestion/main.py` | Routes `/events`, `/ingest`, `/backfill`, `/events:delete` (`:26,439,453,489,838`) |
| Config loader | `FIP/ingestion/config.py` | `DatasetConfig`, `TableOptions`, `Env` (`:37-50,87-156`) |
| Contract validator | `FIP/ingestion/validator.py` | `ContractLoader`, `DataFrameValidator` (`:18-90,146-158`) |
| BQ loader | `FIP/ingestion/bq_loader.py` | Table create and add-column (`:134`), `row_hash` (`:187`), loads (`:224-350`), duplicate queries (`:724,837,951`), `deactivate_rows_by_sha` (`:1282`) |
| Large-file job | `FIP/ingestion/large_file_job.py` | Cloud Run Job entry, env-driven `main()` (`:43`) |
| Cleanup (optional) | `FIP/ingestion/cleanup/` | Runs only if contract sets `cleanup.enabled` (`main.py:279`) |
| Dev examples | `FIP/dev/config.yaml`, `FIP/dev/contract.yaml`, `FIP/dev/example_contracts/` | Shape reference only (`FIP/dev/config.yaml:14-57`) |
| Terraform | `FIP/terraform/{run,job,gcs,bigquery,variables,service_acc,cloudbuild}.tf` | Service, job, buckets, log dataset, SA, build trigger |
| Build and deploy | `FIP/cloudbuild-with-integration-tests.yaml` | Build, integration test, tag, deploy (`:129-163`) |
| Contracts repo | `file-ingestion-contracts` (not on disk) | `contracts/<domain>/`, `configs/<area>/`, `terraform/` (UNVERIFIED, `FIP/tests/README.md:48`) |
| Pipelines | `CICD/main.tf:1773-1957` | dev `dev-dp-file-ingestion`, prd `prd-dp-file-ingestion`, contracts `dev-dp-file-contracts` (`:1831`), `prd-dp-file-contracts` (`:1930`) |

## How it runs end to end

1. A file lands in a source bucket owned by the contracts repo. Eventarc (GCS finalize) posts via Pub/Sub to `/events` (`FIP/README.md:11,42`). Event-driven, not scheduled.
2. `/events` reads bucket, name, generation. Non-`OBJECT_FINALIZE` returns 204 (`main.py:515-524,548-566`).
3. Size from metadata. Large `.xlsx/.xls` over threshold: status `failure`, 204 (`main.py:574-587`).
4. Event dedup on bucket, name, generation; seen returns 204 (`main.py:590-624`). Large file in an unsupported format: 204 (`main.py:60,627-639`).
5. Config match: `re.match(file_pattern, gs://bucket/path)`, first wins (`config.py:192-196`). Large file without `large_files_accepted`: 204 (`main.py:648-657`).
6. Log row `PROCESSING_STARTED` (`main.py:704-721`). Over `MAX_FILE_SIZE_HARD_GB` (15): 413, no retry (`:739-753`). At or above `LARGE_FILE_THRESHOLD_MB` (150): start the job, 204 (`:755-765`). Else load in-service (`:767-768`).
7. Small path `_ingest_single` (`main.py:1209`): no config match gives `CONFIG_MISS` and status `failure` (`:1237-1299`). Per sheet: SHA-256 duplicate check (`:1551-1553`), validate and cast (`:1588-1595`), load partitioned by `load_datetime`, default MONTH (`:1602-1607`).
8. Only on SUCCESS: server-side copy to `PROCESSED_BUCKET` as `{src_bucket}/{src_dir}/{YYYYMMDD}/{HHMMSS}/{filename}` (`main.py:143-183,1772-1778`). Metadata `ingestion_status`=success/failure (`:1925-1928`). HTTP 200, or 207 if a sheet failed (`:1932`).
9. Timeouts return 500 so Pub/Sub retries. Other exceptions return 204, not retried (`main.py:769-835`).

Large path (`large_file_job.py:43-485`): exits 1 with failure metadata if processing is disabled, no `CONFIG_PATH`, no match, not accepted, over hard limit, no contract, or no staging bucket (`:62-142,213-236`). Then md5 duplicate check (`:152-196`), chunked NDJSON to `LOAD_STAGING_BUCKET` (`:259-293`), BQ load (`:299-325`), count check, SUCCESS only if counts match (`:371-424`). It does not archive.

## Common changes

Full steps with citations: `references/changes.md`.

| Change | Files in order | Check |
|---|---|---|
| Onboard a dataset | contract YAML, then `datasets:` entry (before broader patterns), then source bucket and Eventarc trigger (contracts repo) | `POST /ingest {"gcs_uri","dry_run":true}` on dev |
| Add or change a column | contract `fields` and `version` | Dry run; additive only |
| Accept large files | dataset `large_files_accepted: true`; infra `large_file_*` and `TF_VAR_*` | Job execution; object `ingestion_status` |
| Backfill a window | `POST /backfill` with `dry_run:true` first, small window | Log rows; no double load |
| Reprocess a failed file | fix contract or config, then re-upload or `POST /ingest` | Log `SUCCESS`; object `ingestion_status=success` |

## Traps

- A 204 from `/events` does not mean loaded (`main.py:624,657,765,835`).
- Large Excel is never loaded (`main.py:574-587`).
- Large CSV is read as `,` and utf-8 only, whatever `reader_options` says (`large_file_job.py:262-266`).
- Same-path re-upload of identical content reloads it (`main.py:1531-1553`).
- Large job duplicate check is md5 against only the last SUCCESS for the destination table (`large_file_job.py:154-171`). Small path is SHA-256 per target and sheet (`main.py:1500-1526`).
- A failed file is not moved; it stays in the source bucket (`main.py:1925-1928`). No quarantine exists (grep, digest section 3).
- PARTIAL_FAILURE does not archive (`main.py:1772-1783`).
- Large job with `LARGE_FILE_PROCESSING_ENABLED` unset exits 1 and does nothing (`large_file_job.py:39,62-75`).
- Missing `ingestion_log` access returns "not a duplicate", so permission loss causes double loads (`bq_loader.py:741-758`).
- `/events:delete` marks rows `is_active = FALSE` by SHA (`bq_loader.py:1282-1300`; `main.py:838-1031`).
- Backfill uses GCS `time_created` and runs synchronously in one request (`main.py:477-486`).
- Extra columns in a file go to `extra_columns`, silently (`validator.py:128,165`).
- Missing contract column in a later file is an error (`validator.py:146-158`).
- `file_pattern` is case-sensitive and unanchored unless you anchor it. It can match another bucket (`config.py:192-196`).

## Not known

- UNVERIFIED: contents of `file-ingestion-contracts` (not on disk). Check it is on disk and read its configs, bucket names and triggers before relying on section "Common changes".
- UNVERIFIED: whether dev and prd run the latest image. Check the deployed revision.
- UNVERIFIED: Cloud Run request timeout (limits backfill window). Check `FIP/terraform/run.tf`.
- UNVERIFIED: whether contracts are cached per instance (`main.py:456`).
- UNVERIFIED: rollback of a partial large-file load (`large_file_job.py:212`).
- UNVERIFIED: whether `LP/data_lake_resources.tf:57-85` SAM temp buckets are sources. Names say temp.
- Doc vs code: README says 413 above 150 MB; code routes to the job and 413s only above 15 GB. Trust code (`main.py:741-765`).
- Doc vs code: README service account `ingestion-run-sa`; code `<ingestion_project_id>-fi` (`FIP/terraform/service_acc.tf:1-4`).
- Doc vs code: README says pandas; code uses polars (`main.py:9`).
- Repo host: clone is Bitbucket, CICD says GitHub (`CICD/main.tf:1781`). UNVERIFIED which is canonical.
- Stale: `lic-cursor-rules` pipelines registry lists `dev-dmt-file-ingestion` (`pipelines.generated.yaml:68-89`). Not in `CICD/main.tf`.
- Live dev ingestion project is `lic-dev-dmt-dp-dil` on this evidence; `lic-dev-dmt-ingestion` is probably legacy (UNVERIFIED).

## References

- `references/evidence.md`: full cited digest with contents. Read the section named for your change (section 4 for changes, 8 for traps, 12 for open questions).
- `references/changes.md`: numbered steps per change, with citations and checks. Read before any onboarding, schema, large-file, backfill or reprocess change.
