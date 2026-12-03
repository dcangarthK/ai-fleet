# Lombard API ingestion: evidence digest

Paths below are relative to `/Users/duncansynthesis.co.za/lombard` (L). Short repo names: `api-ing` = `gcp-data-platform/lic-data-api-ingestion`, `orch` = `gcp-data-platform/lic-data-orchestration`, `contracts` = `gcp-data-platform/lic-data-contracts`, `res` = `lic-data-platform-resources`.

## 0. Provenance and limits

Status: IN PROGRESS (sections filled incrementally; see list at the end of this section).

- Read-only Read/Grep/Glob only. No git, no terraform, no network. Git state comes from `.git` metadata files and the orchestrator's checkout table.
- **IN FLIGHT:** `api-ing` is on `feature/semarchy-ingestion` (HEAD ba5d3f5) with 8 uncommitted files (orchestrator table, 2026-12-04). Everything cited from `api-ing` is the working tree of that branch, not `release/1.2`. Semarchy work is IN FLIGHT. `res` is on `feature/semarchy-data-load-tests` (3 uncommitted files), also IN FLIGHT. `orch` (release/1.2, clean) and `contracts` (release/1.2, clean) are release branches.
- Earlier partial pass (kept) read the `api-ing` runtime core (`main.py`, `models.py`, `connector.py`, `watermark.py`, `gcp_utils.py`, registries) and the DAG template. This pass read: orch `generate_api_source_ingestion_dags.py`, `validate_api_ingestion_configs.py`, `dags/utils/{ingestion_config,cloud_run_utils,constants,gcs_to_bq_utils}.py`, `dags/api_ingestion_configs/README.md`, `contract_validation.py`, and grep-level checks of the template.
- Sections marked (TODO) below were not yet filled when this file was last committed.

## 1. What it is and where it sits

The runtime is a Cloud Run Job (`api-ing/src/api_ingestion/main.py:1`). Airflow injects all context as env vars (main.py:3; `JobArguments.from_env`, models.py:475-491). The job pulls a REST/XML source, writes raw bytes plus gzipped NDJSON to a GCS raw bucket, then writes one telemetry row to BigQuery (main.py:5-13). Contract check, quarantine threshold check and the BigQuery bronze load are separate Airflow tasks, not part of the job (main.py:14; `orch/scripts/templates/api_ingestion_dag_template.py:386-476`). Image: `connector` in Artifact Registry repo `api-ingestion` (`api-ing/cloudbuild.yaml:22`). DAGs are generated from YAML, never hand-written (template:1-5).

Sources with config dirs under `orch/dags/api_ingestion_configs/` (each has `source_config.yaml`): `adaptive`, `github-atom`, `sage-intacct`, `semarchy-mdm`, `sharepoint`, `weatherapi`, `zoho-books`; generated DAG files `orch/dags/{adaptive,github_atom,sage_intacct,sharepoint,semarchy_mdm,weatherapi,zoho_books}_api_ingestion.py` (Glob). `semarchy-mdm` (9 resource YAMLs) is IN FLIGHT as a runtime feature (see section 10).

## 2. Repo/file layout (TODO: fill)

## 3. How it works end to end

1. **Args/config.** `JobArguments.from_env`, then `ResourceConfig.from_dict(json.loads(RESOURCE_CONFIG))` (main.py:36-38). The orch side builds the env list with `build_cloud_run_env_overrides` (`orch/dags/utils/cloud_run_utils.py:36-69`): `SOURCE_NAME, SCOPE_PATH, RAW_BUCKET_NAME, INGESTION_PROJECT_ID, DATA_WAREHOUSE_PROJECT_ID, DATA_WAREHOUSE_TELEMETRY_DATASET_ID, DATA_CONTRACTS_BUCKET_NAME, AIRFLOW_PIPELINE_RUN_ID, AIRFLOW_DAG_ID, DATA_INTERVAL_START, DATA_INTERVAL_END, ENVIRONMENT, RESOURCE_CONFIG` (the full resource YAML as JSON; datetimes become ISO strings, cloud_run_utils.py:12-22).
2. **Watermark** `watermark.resolve_watermark` (main.py:58; watermark.py:61). Section 4 / 8.
3. **Credentials** `gcp_utils.get_api_credentials(project, secret_name)` reads `projects/{p}/secrets/{name}/versions/latest`, parses JSON, adds `_secret_project_id`, `_secret_name` (gcp_utils.py:88-104).
4. **Auth** `auth.get_auth_strategy`, registry `api_key, bearer, basic, oauth2, sage_xml_session, adaptive_credentials` (auth/__init__.py:11-18).
5. **Request loop** `connector.run_extraction` (connector.py:93). Retry adapter: 3 retries, backoff 1, statuses 429/500/502/503/504, all methods incl. POST; 429 dropped for `adaptive_credentials` (connector.py:118-133). `_request_with_auth_refresh`: pre-emptive `ensure_fresh`, one retry after HTTP 401 or body-level SESSION_EXPIRED (connector.py:28-70).
6. **Pagination** registry keys `date_window, cursor, keyset, offset, body_offset, page_number, link_header, next_link, page_size_xml, adaptive_streaming, none` (paginators/__init__.py:17-29).
7. **Parse** adapter registry `json, xml, csv, ndjson, text, adaptive_export_csv, adaptive_hierarchy` (adapters/__init__.py:11-19).
8. **Landing write** to `api/{source}/{scope_path}/{YYYY-MM-DD of data_interval_end}/`: `raw/response-NNN.<ext>`, `data/part-NNN.jsonl.gz`, `quarantine/part-NNN.jsonl.gz` (connector.py:189-190, 327, 365, 374-376). Empty `{}` structs pruned (gcp_utils.py:139-158). Each record gets `_source_name, _scope_path, _data_interval_end, _ingestion_timestamp, _page_number` (connector.py:339-343).
9. **In-job quarantine** is opt-in: `bronze_contract.quarantine_missing_required` (models.py:195; connector.py:358-361; record_quarantine.py:65); rows carry `_quarantine_reason` (record_quarantine.py:22, 84).
10. **Status/exit:** NO_NEW_DATA (0), CONTRACT_FAILURE (2, all rows quarantined), PARSE_ERROR (3), SUCCESS (0), ERROR (1) (main.py:99-128; models.py:544-547). Slack alert on ERROR/CONTRACT_FAILURE/PARSE_ERROR (main.py:30-32,135,141-142). Telemetry row written in `finally` to table `api_ingestion` (main.py:144-149).

Orchestration (generated DAG; template "DO NOT EDIT", template:1-5): optional `run_gate` short-circuit (lines 87-153), then per resource: `fetch_scopes` > `submit_api_job` (pool `{SOURCE}-pool`, 299-303) > `validate_contract` (390-401) > `check_quarantine_threshold` (408-426) > `check_gcs_data` (442-445) > `load_gcs_to_bq` (461-476, `WRITE_APPEND`) > `update_bronze_bigquery` (482-491), then `publish_dataset` (504-515). DAG id `{SOURCE}-api-ingestion`, `catchup=False`, `max_active_runs=1`, paused on creation (73-83).

**Contract gate reality (verified this pass):** the DAG task `validate_contract` calls `utils.gcs_to_bq_utils.validate_api_landing_contract(rm)` (template:397-399), NOT `contract_validation.validate_bronze_contract`. `validate_api_landing_contract` (`orch/dags/utils/gcs_to_bq_utils.py:200-223`) returns True when no `bronze_contract.data_contract` is set; otherwise it downloads the contract, checks `required_fields` are a subset of contract fields (raises ValueError if not) and, when `schema_mode == contract`, builds the BigQuery schema (raises on unsupported types). It never reads landed data. Data-level enforcement is therefore (a) in-job `quarantine_missing_required`, (b) the BigQuery quarantine-ratio check, (c) the BQ load itself failing on a type mismatch in contract mode.

## 4. How to make the common changes (PARTIAL; registries/code-level steps still TODO)

New source or object, order per `api-ing/docs/06-onboarding-a-new-api-endpoint.md:18-37,533-553` and `docs/confluence/07.2-delivery-and-release-workflow.md:16-23,106-118` (docs, not code; the scripts in `res/scripts/` were NOT read, UNVERIFIED):
1. `res/scripts/bootstrap/<source>.bootstrap.yaml` (gitignored, holds creds for sampling; template named `sage-intacct.bootstrap.template.yaml` was not found in the Glob listing, UNVERIFIED). Add a `test_endpoints` entry per object.
2. `python3 scripts/bootstrap_api_manifest.py --bootstrap-file ... --output-manifest ...`, review manifest.
3. `python3 scripts/setup_api_ingestion_sources.py --manifest-file ... --ingestion-configs-dir ... --contracts-dir ...` emits resource YAML + data contract.
4. Copy resource YAMLs (+ `source_config.yaml` for a new source) to `orch/dags/api_ingestion_configs/<source>/`; contracts to `contracts/api_data_contracts/<source>/` (referenced by `bronze_contract.data_contract`, e.g. zoho invoices.yaml:24). Validate: `python3 scripts/validate_api_ingestion_configs.py --config_file <path>`; generate: `scripts/generate_api_source_ingestion_dags.py --config_file <source_config.yaml>` writes `orch/dags/<source_underscored>_api_ingestion.py` (generator:118-125). Trunk runs both on commit (`orch/.trunk/trunk.yaml:35-48`).
5. NEW source only, in `res`: add slug to `api_data_sources` in `dev/main.tf:260-268` (and `prd/main.tf:261-266`), optional `api_sources_config` (`variables.tf:239-260`). Populate secret `<source>-api-credentials` manually (container made by Terraform; value step UNVERIFIED).
6. Engine change (new auth/paginator/adapter): edit `api-ing/src/api_ingestion/{auth,paginators,adapters}/` registry, rebuild image, AND extend the validator allow-lists (section 8).
Deploy order: image, contracts, orchestration; infra before a new source's first run.

## 5. Config keys/contracts (TODO: fill table)

Runtime dataclass surface (models.py; earlier pass): `ResourceConfig` (287-370, `from_dict` 373-434): `scope_path, ingestion_mode, target_table_name, watermark{field,format,initial,filter_param,filter_template}, load_strategy (incremental|full), api_config, bronze_contract, bronze_table_config, limits, runtime_chunking, adaptive_export_data, adaptive_sheet_data, adaptive_transactions`. `watermark.initial` required when `filter_param` set (models.py:384-392); default initial `2020-01-01T00:00:00Z` (line 400). `api_config` (229-261): `auth_secret, auth_type, auth_param, auth_scheme, auth_grant_type, auth_scope, auth_token_params, auth_refresh_buffer_seconds (300), persist_rotated_refresh_token, base_url, endpoint, request_method, timeout_seconds (60), request_headers (Jinja, connector.py:507-533), request_params, response, pagination, resource_scoping, request_body`. `pagination` (16-53), `response` (80-134), `request_body` (57-76), `resource_scoping` (144-180), `bronze_contract` (183-212; `quarantine_threshold_pct` 5.0), `limits` (222-225; `max_response_bytes` 50 MB), `runtime_chunking` (265-283; runtime ignores it, DAG factory reads it).

## 6. Environments, branches and deploy path (PARTIAL)

Per doc 07.2:16-54 (claim, matches cicd `lic-cicd-pipelines/main.tf:1323-1343` for contracts `release/.*` -> dev bucket, `main` -> prd bucket): orch, contracts, api-ing deploy `release/*` to dev and `main` to prod; `res` plans/applies both `dev/` and `prd/` roots from `main`. Orch triggers at main.tf:1427-1477 (full branch mapping not read). Terraform in this checkout: dev has 7 API sources, prd only adaptive, weatherapi, zoho-books, github-atom (`res/dev/main.tf:260-268`, `prd/main.tf:261-266`); res is IN FLIGHT.

`api-ing/cloudbuild.yaml:11-34`: lint `ruff check src/`, `pytest tests/unit/`, build, push `${SHORT_SHA}` and `latest`; defaults `_REGION=africa-south1`, `_INGESTION_PROJECT=lic-dev-dmt-dp-dil` (37-39).

## 7. IAM, service accounts, secrets (locations only)

`res/modules/api_source/main.tf`: per source a raw GCS bucket (28-40), bronze dataset `bronze_<name>` (42-51), Cloud Run SA `<name>-cr-sa` (53-73), load SA `<name>-cf-sa` (75-90), secret `<name>-api-credentials` (locals.tf:6; main.tf:92-127) readable by the Cloud Run SA and the Composer SA; `secretVersionAdder` only if `persist_rotated_refresh_token`. Cloud Run job `<prefix>-<name>-api-ingest` (main.tf:129-162, image `connector:latest`, preset cpu/mem 4-20, max_retries 3, timeout 3600s). Project grants and Composer actAs in `res/source_infrastructure.tf:157-267`. Airflow variables fed from Terraform: `res/cloud_composer.tf:64-91`; pools at 284. Secret values: never read.

## 8. Invariants and traps

Verified this pass:
- **Validator and runtime must stay in step.** `orch/scripts/validate_api_ingestion_configs.py:402-421` holds allow-lists of keys for `api_config`, `watermark`, `bronze_contract`; unknown keys are rejected (so a typo fails validation instead of silently disabling incremental loading). Adding a runtime key in `models.py` without adding it here makes every YAML using it fail validation. The same applies to pagination types (562-566), response formats (550-553), auth types (508-511), resource_scoping types (742-749).
- `next_link` pagination requires `load_strategy: full` (validator 908-928; the check is duplicated, so the error prints twice). Runtime also raises if a cap is hit with a next page pending (connector.py:424-442; next_link.py:33-51).
- `request_body.type != none` needs exactly one of `template_path` / `inline` (validator 608-615). Inline projection fields must have no leading/trailing whitespace or duplicates (366-399); YAML re-wrap accidents break Sage queries.
- `sage_xml_session` requires POST, `request_body.type: xml`, URL containing `xmlgw.phtml` (validator 627-642). `adaptive_credentials` requires POST, xml body, base_url under `https://api.adaptiveinsights.com/api` or `https://api.adaptiveplanning.com/api` (644-666).
- **Adaptive lockout:** any retry key (`retries, task_retries, max_retries`) on an `adaptive_credentials` resource must be <= 2 (validator 683-739); 5 consecutive auth failures lock the tenant (comment 679-682).
- Rotating refresh tokens: `persist_rotated_refresh_token: true` forces `runtime_chunking.max_parallel_chunks: 1` (1026-1033) and `concurrency: 1` in source_config for both envs (1055-1109).
- Bronze load is `WRITE_APPEND` (template:473). `reload_table: true` in the resource YAML overrides it to `WRITE_TRUNCATE` (gcs_to_bq_utils.py:469-474). Autodetect loads add `ALLOW_FIELD_ADDITION` only with WRITE_APPEND (508-511); contract-mode loads are strict (487-492).
- API landing is always `*.jsonl.gz` whatever the API returns, detected by presence of `api_config` (gcs_to_bq_utils.py:408-430).
- Physical bronze columns are NULLABLE; only the partition column is REQUIRED; arrays become REPEATED; arrays of objects and map/object/record types raise (gcs_to_bq_utils.py:110-143, 172-191).
- Airflow Variables required for an API source (defaults `{}` so missing keys fail at DAG run, not import): `API_INGESTION_RAW_BUCKET_NAMES`, `API_INGESTION_BRONZE_BIGQUERY_DATASET_IDS`, `API_INGESTION_CLOUD_RUN_JOB_NAMES`, and `INGESTION_CLOUD_RUN_SOURCE_SERVICE_ACCOUNTS` (`orch/dags/utils/constants.py:54-76`). `get_job_name` raises KeyError if the source is missing from the job-name map (cloud_run_utils.py:25-33).
- NULL cursor renders as the string "None" and Sage returns 400 REST-1047; guarded at connector.py:144-165 and watermark.py:199-219.
- `DEFAULT_DAG_ARGS` retries=2, retry_delay 5 min (constants.py:28-33).

## 9. Tests and local validation (TODO: fill)

`api-ing/tests/unit/` (test_contract_validation, test_connector_*, test_request_body, test_sage_xml_session, test_scope_discovery, ...); CI runs `pytest tests/unit/` after `poetry install --with dev --no-root` (cloudbuild.yaml:11-14); ruff rule set `E4,E7,E9,F` (pyproject.toml:42).

## 10. In-flight work and doc/code contradictions

### Verification of earlier findings (requested)

| Earlier finding | Result | Evidence |
|---|---|---|
| `contract_validation.py:72-77,93` defective | **CONFIRMED**, and worse: it is not on the DAG path | Loop downloads each of up to 3 blobs to `local_path` (73-74) then calls `DataContract(data_contract_file=...).test()` with no reference to `local_path` (75-76), so downloaded data is unused. `quarantine_threshold_pct` is a parameter (46) never read in the body. `total_records=sum(b.size for b in data_blobs)` sums bytes (93), and over all blobs, not the 3 sampled. Docstring says "Called from Airflow" (line 3) but the DAG calls `validate_api_landing_contract` (template:397-399); a grep of `gcp-data-platform` finds callers only in docs (`api-ing/docs/01-how-the-api-ingestion-pattern-works.md:102,403-413` itself says "no caller in this repo") and a comment in `record_quarantine.py:5`. No code caller found. |
| `models.py:230` lists 4 auth types, registry has 6 | **CONFIRMED** (line is 231 in this working tree) | models.py:231 `auth_type: str  # api_key|bearer|basic|oauth2`; registry has 6 (auth/__init__.py:11-18); validator allows the 6 (validate_api_ingestion_configs.py:508-511). Comment only; no runtime effect. |

Other contradictions: `api-ing/docs/02-onboarding-an-api-source.md:164-175` says zoho is `load_strategy: full`, but `orch/.../zoho-books/invoices.yaml` has no `load_strategy` (defaults incremental) and a `watermark` with no `filter_param`. Docs 02:229-245 mention a generator-side `watermark.comparator` the validator would reject as unknown key if present in a resource YAML (validator:415-417). Validator is invoked with `--config_file` only.

STILL UNREAD: incremental window rule detail beyond watermark.py, quarantine file-level checks, contracts repo, `res/scripts/*.py`, /lombard/docs, semarchy handover, lic-cursor-rules (section 11).

## 11. Stale or wrong claims in lic-cursor-rules (TODO)

## 12. Open questions (UNVERIFIED)

- Whether `release/1.2` of `api-ing` (local 25c175b, `origin/release/1.2` aba9a2e, per `.git/refs`) contains the Semarchy and sharepoint next_link code the working tree has.
- Whether Composer picks DAGs from `orch` release/1.2 or main (deploy path section TODO).
- Whether the quarantine ratio check counts quarantine-only runs correctly when `records_landed + records_quarantined = 0` (COALESCE to 0, so passes: template:412-418).
