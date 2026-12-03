# Lombard API ingestion: evidence digest (PARTIAL, INCOMPLETE)

Status: this digest was stopped early by the owner. Only sections 1, 3 (partly), 4 (partly), 7 (partly), 9 (partly) and 12 (partly) have evidence. Sections 2, 5, 6, 8, 10, 11 and 13 are NOT written. Do not build a skill from this file alone.

## Read-access limits (read this first)

- Bash was refused for every path outside this worktree, so no `git log`, `git status` or `git show <branch>:<path>` could run. Git state below comes from reading `.git` metadata files with the Read tool.
- Everything cited below was read from the WORKING TREE of `lic-data-api-ingestion`, which is on `feature/semarchy-ingestion`. Code that differs on `release/1.2` is UNVERIFIED. Treat all of it as IN FLIGHT until compared with the deployed branch.
- Not read at all: `lic-data-contracts`, `lic-data-platform-resources`, `/lombard/docs/*`, `lic-cursor-rules` (so no stale-claims list exists), orchestration `ingestion_config.py`, `gcs_to_bq_utils.py`, `cloud_run_utils.py`, `constants.py`, `run_gate.py`, the validator, and every YAML config.

## Repo state

| Repo | Branch | HEAD | Dirty? |
|---|---|---|---|
| lic-data-api-ingestion | feature/semarchy-ingestion | ba5d3f5 (lic-data-api-ingestion/.git/HEAD, .git/logs/HEAD last entry) | UNVERIFIED (task brief says dirty; `git status` not runnable) |
| lic-data-orchestration | not read (local branches `lic-main`, `lic-release/1.2` exist) | not read | not read |
| lic-data-contracts, lic-data-platform-resources, lic-cursor-rules | not read | not read | not read |

Other api-ingestion refs (lic-data-api-ingestion/.git/refs): local `release/1.2` = 25c175b; `origin/release/1.2` = aba9a2e (same sha as local `feature/semarchy-load-pack`); `origin/main` = f65c536; local `main` = 20a642a. Whether aba9a2e carries Semarchy work is UNVERIFIED.

## 1. What the pattern is

The runtime is a Cloud Run Job (lic-data-api-ingestion/src/api_ingestion/main.py:1). Airflow's operator injects all context as environment variables (main.py:3, models.py `JobArguments.from_env` lines 475-491). The job pulls from a source API and writes raw bytes and gzipped NDJSON to a GCS raw bucket, then writes one telemetry row to BigQuery (main.py:5-13). Contract validation and the BigQuery bronze load are separate Airflow tasks, not part of the job (main.py:14; lic-data-orchestration/scripts/templates/api_ingestion_dag_template.py:386-476). The image is `connector` in Artifact Registry repo `api-ingestion` (lic-data-api-ingestion/cloudbuild.yaml:22). Composer runs the DAGs (template uses Airflow decorators; Composer itself UNVERIFIED).

## 3. Flow of one run (partial; runtime job only)

1. Args and config: `JobArguments.from_env`, then `ResourceConfig.from_dict(json.loads(RESOURCE_CONFIG))` (main.py:36-38). The resource YAML reaches the job as a JSON env var built by `build_cloud_run_env_overrides(... resource_config=rm.config_data)` (template:333-349).
2. Watermark: `watermark.resolve_watermark` (main.py:58; watermark.py:61). See section 9.
3. Credentials: `gcp_utils.get_api_credentials(project, secret_name)` reads `projects/{p}/secrets/{name}/versions/latest`, parses JSON, adds `_secret_project_id` and `_secret_name` (gcp_utils.py:88-104).
4. Auth strategy: `auth.get_auth_strategy`, registry keys `api_key, bearer, basic, oauth2, sage_xml_session, adaptive_credentials` (auth/__init__.py:11-18).
5. Request loop: `connector.run_extraction` (connector.py:93). Retry adapter: 3 retries, backoff 1, statuses 429/500/502/503/504, all methods incl. POST; 429 dropped for `adaptive_credentials` (connector.py:118-133). `_request_with_auth_refresh` does pre-emptive `ensure_fresh`, and one retry after HTTP 401 or body-level SESSION_EXPIRED (connector.py:28-70).
6. Pagination: `paginators.get_paginator`, keys `date_window, cursor, keyset, offset, body_offset, page_number, link_header, next_link, page_size_xml, adaptive_streaming, none` (paginators/__init__.py:17-29).
7. Parse: `adapters.get_adapter`, formats `json, xml, csv, ndjson, text, adaptive_export_csv, adaptive_hierarchy` (adapters/__init__.py:11-19).
8. Landing write under `api/{source}/{scope_path}/{YYYY-MM-DD of data_interval_end}/`: `raw/response-NNN.<ext>`, `data/part-NNN.jsonl.gz`, `quarantine/part-NNN.jsonl.gz` (connector.py:189-190, 327, 365, 374-376). Empty `{}` structs are pruned before write (gcp_utils.py:139-158). Each record gets `_source_name, _scope_path, _data_interval_end, _ingestion_timestamp, _page_number` (connector.py:339-343).
9. Required-field quarantine is opt-in: `bronze_contract.quarantine_missing_required` (models.py:195; connector.py:358-361; record_quarantine.py:65). Quarantined rows carry `_quarantine_reason` (record_quarantine.py:22, 84).
10. Status and exit: NO_NEW_DATA (0), CONTRACT_FAILURE (2, all rows quarantined), PARSE_ERROR (3), SUCCESS (0), ERROR (1) (main.py:99-128; models.py:544-547). Slack alert on ERROR, CONTRACT_FAILURE, PARSE_ERROR (main.py:30-32, 135, 141-142). Telemetry written in `finally` to table `api_ingestion` (main.py:144-149).

Orchestration (template, "DO NOT EDIT", generated by `scripts/generate_api_source_ingestion_dags.py`, template:1-5): optional `run_gate` short-circuit (lines 87-153), then per resource `fetch_scopes` > `submit_api_job` (pool `{SOURCE}-pool`, lines 299-303) > `validate_contract` > `check_quarantine_threshold` (BigQueryCheckOperator on `records_quarantined / (landed+quarantined) * 100 < quarantine_threshold_pct`, lines 408-426) > `check_gcs_data` > `load_gcs_to_bq` (`WRITE_APPEND`, line 473) > `update_bronze_bigquery`, then `publish_dataset` (lines 493-515). DAG id `{SOURCE}-api-ingestion`, `catchup=False`, `max_active_runs=1`, paused on creation (lines 73-83). So DAGs are generated, not hand-written (template:3-4); the generator script itself was NOT read.

## 4. Config surface (partial; runtime dataclasses only, models.py)

Top level `ResourceConfig` (models.py:287-370): `scope_path, ingestion_mode, target_table_name, watermark{field, format, initial, filter_param, filter_template}, load_strategy (incremental|full), api_config, bronze_contract, bronze_table_config, limits, runtime_chunking, adaptive_export_data, adaptive_sheet_data, adaptive_transactions` (from_dict, lines 373-434). `watermark.initial` is required when `filter_param` is set (models.py:384-392). Default initial is `2020-01-01T00:00:00Z` (line 400).

`api_config` (lines 229-261): `auth_secret, auth_type, auth_param, auth_scheme, auth_grant_type, auth_scope, auth_token_params, auth_refresh_buffer_seconds (300), persist_rotated_refresh_token, base_url, endpoint, request_method, timeout_seconds (60), request_headers (Jinja-rendered, connector.py:507-533), request_params, response, pagination, resource_scoping, request_body`.

`pagination` (lines 16-53): `type, page_size (100), max_polls, stall_threshold, window_param_start/end, window_format, cursor_response_path, cursor_request_param, next_link_path, sort_key, sort_key_param, offset_param, limit_param, page_param, size_param, watermark_field, data_key, has_more_key`.

`response` (lines 80-134): `format, records_path, streaming, flatten, flatten_max_depth, csv_delimiter, csv_has_header, xml_strip_namespaces, pivot_period_columns, hierarchy_record_tag, hierarchy_max_depth, hierarchy_emit_attributes, hierarchy_emit_children`.

`request_body` (lines 57-76): `type none|json|xml|form, template_path, inline, content_type`. `resource_scoping.type`: `none|api|config|adaptive_versions|adaptive_dimensions|adaptive_sheets` (lines 144-180). `bronze_contract`: `data_contract, required_fields, quarantine_threshold_pct (5.0), schema_mode autodetect|contract, quarantine_missing_required` (183-212). `limits`: `max_pages_per_run, max_records_per_run (0 = unlimited), max_response_bytes (50 MB)` (222-225). `runtime_chunking`: `enabled, strategy, window_size, max_parallel_chunks` (265-283); the runtime ignores it, the DAG factory reads it.

Not yet confirmed: which keys the orchestration validator (`scripts/validate_api_ingestion_configs.py`) enforces. Note `auth_type` comment in models.py:230 lists only four types, but the registry has six (auth/__init__.py:11-18); and `ScopeDiscoveryConfig.type` is wider than the template supports without `ADAPTIVE_SCOPING_ENABLED` (template:234-243).

## 7. Deploy (partial)

`cloudbuild.yaml`: lint `ruff check src/`, `pytest tests/unit/`, build, push tags `${SHORT_SHA}` and `latest` (cloudbuild.yaml:11-34). Defaults `_REGION=africa-south1`, `_INGESTION_PROJECT=lic-dev-dmt-dp-dil` (lines 37-39). Trigger-to-branch mapping not read.

## 9. Telemetry and state (partial)

- Table `api_ingestion` in the telemetry dataset; auto-created, day-partitioned on `data_interval_end`, clustered on `source_name, scope_path` (gcp_utils.py:168-194).
- Watermark source: latest row with `status='SUCCESS'` for the source and scope, ordered by `execution_timestamp DESC` (watermark.py:29-41).
- Rerun is detected by any row with the same `data_interval_end` (watermark.py:43-49); a rerun reuses the stored low watermark (watermark.py:164-177). A normal run sets low = previous high, falling back to `watermark.initial` when NULL (lines 178-196).
- `load_strategy=full` skips telemetry lookup entirely (watermark.py:85-97). A telemetry query error falls back to `initial_watermark` (lines 106-117).
- Idempotency caveat to check: bronze load is `WRITE_APPEND` (template:473), so a rerun appends. Dedup behaviour UNVERIFIED.

## 10. Tests (partial)

Unit tests are in `tests/unit/` (test_contract_validation, test_connector_*, test_request_body, test_sage_xml_session, test_scope_discovery and others). CI runs `pytest tests/unit/` after `poetry install --with dev --no-root` (cloudbuild.yaml:11-14). Ruff rule set pinned to `E4,E7,E9,F` (pyproject.toml:42). Local no-cloud run command not verified by execution.

## 11. Traps seen so far (partial)

- A NULL cursor renders as the string "None" and Sage returns 400 REST-1047; guarded at connector.py:144-165 and watermark.py:199-219.
- `next_link` sources must be `load_strategy: full`; hitting a page or record cap with a next page pending raises (connector.py:424-442; next_link.py:33-51).
- `contract_validation.validate_bronze_contract` downloads up to 3 data files but calls `DataContract(...).test()` without passing them, ignores `quarantine_threshold_pct`, and `total_records` sums blob bytes (contract_validation.py:72-77, 93). Whether the orchestration calls this function or its own `validate_api_landing_contract` was not checked. Possible defect, UNVERIFIED.
- The `main.py` docstring says validation happens in a later Airflow task (line 14), consistent with the template, but `bronze_contract.quarantine_missing_required` now also quarantines inside the job (connector.py:358).

## 6. Sources with config dirs (names only, from file listing)

`lic-data-orchestration/dags/api_ingestion_configs/`: `adaptive`, `github-atom`, `sage-intacct`, `sharepoint`, `semarchy-mdm`, `weatherapi`, `zoho-books`, each with a `source_config.yaml`. Matching DAG files: `dags/{adaptive,github_atom,sage_intacct,sharepoint,semarchy_mdm,weatherapi,zoho_books}_api_ingestion.py`. Which branch each is on is UNVERIFIED.

## 12. History (partial, from api-ingestion .git/logs/HEAD reflog, local clone only)

Most recent entries, newest last, short shas not recoverable from the reflog without full-sha truncation:
- 77d50ba "API support for sharepoint api/broker" on `feature/sharepoint-next-link-paginator` (pushed; merged state UNVERIFIED).
- e40de0f "fix(next_link): fail full snapshots when page or record cap hit with next page pending" on DSI-955 branch (pushed).
- 023a3f7 "Semarchy Ingestion - Runtime build, docs and tests" on `feature/semarchy-ingestion`: IN FLIGHT.
- ba5d3f5 "Semarchy MDM API documentation and sharrepoint documentaiton updates": IN FLIGHT, current HEAD.
- 8161279 "Patched the flattening structure for sage intacct api fields" (last on `feature/CIM-667-api-ingestion`).

Epoch timestamps were not converted; dates are UNVERIFIED.
