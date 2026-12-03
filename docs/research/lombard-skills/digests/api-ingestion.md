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

## 2. Repo/file layout

| Path (under L) | What | Evidence |
|---|---|---|
| `gcp-data-platform/lic-data-api-ingestion/src/api_ingestion/` | Runtime: `main.py`, `models.py`, `connector.py`, `watermark.py`, `gcp_utils.py`, `record_quarantine.py`, `contract_validation.py`, packages `auth/`, `paginators/`, `adapters/` (IN FLIGHT branch) | sections 1, 3 |
| `.../lic-data-api-ingestion/{cloudbuild.yaml,terraform/,tests/unit/,docs/}` | Image build; Terraform root (placeholder image, `placeholder.tf:1-20`, plus `cloudbuild.tf`, `main.tf`); unit tests; docs | cloudbuild.yaml:11-34; terraform glob |
| `gcp-data-platform/lic-data-orchestration/dags/api_ingestion_configs/<source>/` | `source_config.yaml` (schedule, concurrency, optional run_gate) plus one `<resource>.yaml` per object | section 1; sharepoint/source_config.yaml:1-14 |
| `.../lic-data-orchestration/dags/<source_underscored>_api_ingestion.py` | GENERATED DAG, never hand-edited | template:1-5 |
| `.../lic-data-orchestration/scripts/{validate_api_ingestion_configs.py,generate_api_source_ingestion_dags.py,templates/api_ingestion_dag_template.py}` | Validator (allow-lists), generator, DAG template | section 8 |
| `.../lic-data-orchestration/dags/utils/{cloud_run_utils,constants,gcs_to_bq_utils,ingestion_config,run_gate}.py` + `run_gate_calendar.yaml` | DAG-side helpers; run gate predicates; holiday overrides file next to the module (`run_gate.py:38-40`) | |
| `gcp-data-platform/lic-data-contracts/api_data_contracts/<source>/<resource>.yaml` | Datacontract-spec 0.9.3 per resource (`zoho-books/invoices.yaml:1`: `dataContractSpecification: 0.9.3`, `models.<name>.fields.<f>.{type,required,description}`). Sources present: `adaptive, github-atom, sage-intacct, semarchy-mdm, sharepoint, test-source, weatherapi, zoho-books` (Glob). Sibling dirs `data_contracts/` (marshall-surety, DB sources) and `sql/` are the JDBC path, not this one | Glob |
| `lic-data-platform-resources/scripts/` | Onboarding generators: `bootstrap_api_manifest.py` (~5170 lines), `setup_api_ingestion_sources.py` (452 lines), `onboard_api_sources.sh`, `description_resolver.py`; `scripts/descriptions/<source>.yaml` seeds field descriptions (`bootstrap_api_manifest.py:4917-4923`); output default `scripts/generated/` (`setup_api_ingestion_sources.py:14-18`) | scripts read this pass |
| `lic-data-platform-resources/modules/api_source/` and `{dev,prd}/main.tf` | Per-source infrastructure; `api_data_sources` list | section 7 |
| `lic-cicd-pipelines/main.tf:1580-1669` | The two api-ingestion CI/CD pipelines | section 6 |

**Contracts repo reality:** `bronze_contract.data_contract` is a repo-relative path `api_data_contracts/<source>/<resource>.yaml` (default written by the generator, `setup_api_ingestion_sources.py:186-192`; sharepoint `broker_listing.yaml:27`). The contracts repo checkout is `release/1.2` and already holds `semarchy-mdm/*_gd.yaml` (8 files: classification_node_gd, classification_scheme_gd, country_gd, credit_rating_agency_gd, currency_gd, data_rule_gd, rating_scale_gd, value_map_gd), so Semarchy contracts are on the release branch while the Semarchy runtime is IN FLIGHT. Contract fields carry `required: true/false` and placeholder descriptions `TODO - Confirm field description from vendor API docs.` (invoices.yaml:12-19).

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

## 4. How to make the common changes

Paths: `orch` = `gcp-data-platform/lic-data-orchestration`, `ct` = `gcp-data-platform/lic-data-contracts`, `api-ing` runtime. Validator = `orch/scripts/validate_api_ingestion_configs.py` (V). Trunk runs validator and generator on commit (`orch/.trunk/trunk.yaml:35-48`, earlier pass). Never edit the generated `orch/dags/<source>_api_ingestion.py` by hand.

Verified correction to the docs (sections 4.7 and 10): the copy step is `res/scripts/onboard_api_sources.sh <source>`, not a manual copy. It needs env `DATA_CONTRACTS_REPO` and `ORCHESTRATION_REPO` (script:74-78), refuses resources still holding `TODO_set_watermark_field` / `TODO_set_initial_watermark_iso8601` sentinels unless `--allow-todo` (16-17, 48-50), copies configs and contracts (flags `--resource`, `--overwrite`, `--skip-contracts`, `--skip-configs`, `--dry-run`), and by default validates and regenerates the DAG (`--regen-dag` default ON, 59-69; `--no-validate`, `--no-regen-dag` to skip). `setup_api_ingestion_sources.py` itself validates only `source_name`, non-empty `resources`, `resource_name`, `api_config.{auth_secret,auth_type,base_url}`, `endpoint` (not for `adaptive_credentials`) and `auth_param` for `api_key` (`setup_api_ingestion_sources.py:343-393`). Pagination, response format, keys and watermark are NOT checked there; only V catches them (sharepoint handover §5 item 4 says the same, `docs/2026-11-11-sharepoint-api-ingestion-handover.md:112`).

### 4.1 Onboard a new API source (files in order)
1. `res/scripts/bootstrap/<source>.bootstrap.yaml` (local, gitignored, holds creds; never commit or read). `test_endpoints` entries (per-resource `endpoint, resource_name, list_records_path, load_strategy, pagination{...}`, example `docs/2026-11-11-sharepoint-api-ingestion-handover.md:116-127`).
2. `python3 scripts/bootstrap_api_manifest.py --bootstrap-file <f> --output-manifest <m>` (flags `bootstrap_api_manifest.py:4841-4923`: `--resource` (repeat), `--probe auto|on|off` (default auto), `--probe-budget 30`, `--probe-budget-run 250`, `--schedule-interval-dev/-prod`, `--start-date`, `--concurrency`, `--with-run-gate '<type>:<n>[:<cal>[:<tz>]]'`, `--run-gate-envs` (default `production`), `--descriptions-dir`). Review the manifest by hand: the Semarchy findings FG1-FG8 (probe misses `$offset`, one-value type inference, OAuth2 omits `auth_refresh_buffer_seconds`) mean the manifest is a draft (`docs/semarchy-inbound-handover/HANDOVER.md:139-148`; IN FLIGHT status of the fixes UNVERIFIED).
3. `python3 scripts/setup_api_ingestion_sources.py --manifest-file <m> --ingestion-configs-dir <d> --contracts-dir <d>` writes `source_config.yaml`, `<resource>.yaml`, and contract `<resource>.yaml` (`setup_api_ingestion_sources.py:431-448`). Default source_config: dev `0 6 * * *`, prd `0 4 * * *`, concurrency 1, start 2026-01-01 (40-51).
4. `scripts/onboard_api_sources.sh <source>` (above) writes into `orch/dags/api_ingestion_configs/<source>/` and `ct/api_data_contracts/<source>/`, runs V and the generator -> `orch/dags/<source_underscored>_api_ingestion.py`. Commit config + contract + generated DAG together; the script warns that skipping regeneration leaves resources unscheduled (script:62-64).
5. Fix TODO descriptions and classifications; set `watermark.initial` deliberately; do not use `quarantine_threshold_pct: 0.0` (finding PF2, handover:168, 257).
6. NEW source only, `res`: add the slug to `api_data_sources` in `dev/main.tf:260-268` (`prd/main.tf:261-266` when promoted; the module then creates bucket, bronze dataset, `<name>-cr-sa`, `<name>-cf-sa`, empty secret `<name>-api-credentials`, Cloud Run job, Airflow pool; section 7). Populate the secret value out of band (location only).
7. Allow-lists that must also change: ONLY if the source needs a value V rejects. A source using existing auth/pagination/format/scoping types needs no allow-list change. Otherwise see 4.3-4.5. Source-level: `source_config.yaml` keys and `run_gate.type` (V:220 `_ALLOWED_GATE_TYPES`, V:227 `_ALLOWED_APPLIES_TO`). Handover V1: V silently ignores unknown `source_config.yaml` keys (e.g. `readiness`) (HANDOVER.md:149; unverified in V).
8. Deploy order: image (if engine changed), contracts, orchestration; infra (`res`) before the first run. Airflow Variables come from Terraform (section 8).

### 4.2 Add an endpoint/table to an existing source
1. Add the object to the source's bootstrap file and re-run steps 2-3 of 4.1 with `--resource <name>` (so existing resources are not regenerated), or write `orch/dags/api_ingestion_configs/<source>/<resource>.yaml` by copying a sibling (e.g. `weatherapi/forecast.yaml:1-36`: `scope_path`, `ingestion_mode: scheduled_pull`, `target_table_name`, `api_config`, `bronze_contract`, `bronze_table_config`, `limits`, `watermark`).
2. Add `ct/api_data_contracts/<source>/<resource>.yaml` and point `bronze_contract.data_contract` at it (`api_data_contracts/weatherapi/forecast.yaml`).
3. `onboard_api_sources.sh <source> --resource <name>` (validate and regenerate DAG). The generated DAG file must change in the same commit.
4. No `res` change: the source's bucket, dataset and SA already exist. Allow-lists: none unless a new key or type is used. `required_fields` must be a subset of contract fields or `validate_contract` raises (`gcs_to_bq_utils.py:200-223`).

### 4.3 Add an auth type
Files in order: (1) new strategy module in `api-ing/src/api_ingestion/auth/` and register it in the registry `auth/__init__.py:11-18`; (2) `api-ing/src/api_ingestion/models.py` `ApiConfig` (new keys only; comment at line 231 lists 4 of 6 types, stale); (3) **V: auth-type tuple `validate_api_ingestion_configs.py:508-511` and any per-type rules (pattern: sage_xml_session 627-642, adaptive_credentials 644-666); if new `api_config` keys, `_ALLOWED_API_CONFIG_KEYS` V:407-414**; (4) `api-ing/tests/unit/` test (pattern `test_sage_xml_session`); (5) bootstrap support `res/scripts/bootstrap_api_manifest.py` `_build_session` (1542) and `_oauth2_token` (1446) hold auth-specific code; whether a new type needs a change there is UNVERIFIED; `setup_api_ingestion_sources.py:378-393` only requires `auth_secret, auth_type, base_url`; (6) secret payload shape documented per type (see `lic-cursor-rules/.../identity-iam-and-secrets.md`, not read); (7) rebuild the image (Cloud Build on merge, section 6), then roll configs. If the type rotates tokens, V:1026-1033 and 1055-1109 force concurrency 1 (section 8).

### 4.4 Add a paginator
(1) New class in `api-ing/src/api_ingestion/paginators/`, registered in `paginators/__init__.py:17-29`; (2) `models.py` `PaginationConfig` (16-53) for new keys; (3) **V: pagination type list `validate_api_ingestion_configs.py:562-566` plus per-type rules (pattern: `next_link` requires `load_strategy: full`, V:908-928)**; (4) honour the cap rule: raise if `max_pages_per_run`/`max_records_per_run` hit with a next page pending (pattern `paginators/next_link.py:33-51`, `connector.py:424-442`); (5) unit test; (6) bootstrap sampler `bootstrap_api_manifest.py` (`_sample_all_next_link_pages` 579, probes) is separate code: UNVERIFIED whether it needs updating; (7) rebuild image.

### 4.5 Add an adapter (response format)
(1) New adapter in `api-ing/src/api_ingestion/adapters/`, registered `adapters/__init__.py:11-19`; (2) `models.py` `ResponseConfig` (80-134); (3) **V: response format list `validate_api_ingestion_configs.py:550-553`** (and `_ALLOWED_API_CONFIG_KEYS`, V:407-414, if `response` gains keys; unknown keys fail); (4) landing stays `jsonl.gz` whatever the format (`gcs_to_bq_utils.py:408-430`), so no DAG-side change; (5) field inference for the contract is in `bootstrap_api_manifest.py` (`_infer_fields_from_json` 396, `_infer_fields_from_xml` 930, `_infer_fields_from_csv` 1147): a new format needs a hand-written contract unless added there (UNVERIFIED); (6) unit test; rebuild image. Cursor/keyset paginators parse JSON only, so XML/CSV adapters need offset, page_number, date_window or link_header (cursor-rules claim, `reference/api-ingestion.md:64-66`; consistent with the Adaptive/Sage XML sources using non-cursor paginators, not re-verified in code).

### 4.6 Change the incremental window
Only three levers exist, none is a free-form "window":
- **Strategy:** `load_strategy: full` skips telemetry and returns an empty watermark (`watermark.py:85-97`); default is `incremental` (models.py:373-434). `next_link` and snapshot sources must be `full` (V:908-928).
- **Watermark block:** keys `field, format, initial, filter_param, filter_template` (V `_ALLOWED_WATERMARK_KEYS` 415-417); `format` one of `iso8601, unix_ms, date` (V:463); `filter_param` and `filter_template` must be set together (V:469-492); runtime requires `initial` when `filter_param` is set (models.py:384-392). Without `filter_param` the run is NOT filtered at the API (weatherapi/forecast.yaml:33-36 has only field/format/initial; the window is not sent). A new watermark key means editing `models.py` (ResourceConfig.from_dict) AND V:415-417.
- **Schedule/interval:** `schedule_interval` and `concurrency` in `source_config.yaml` per env, optional `run_gate` (`run_gate.py:45-51` types). A new gate type must be added to both `run_gate.py` `_PREDICATES` / `_ALLOWED_GATE_TYPES` and V:220 (comment `run_gate.py:42-44`). Window start comes from the last successful telemetry high watermark, same-`data_interval_end` reruns replay the old window (cursor-rules claim; handover findings R3, R4 say the code deviates: zero-row runs do not advance the cursor and a rerun can regress it, `HANDOVER.md:159-160`, UNVERIFIED against current code).
- Backfill: re-run the Airflow interval; there is no cursor replay (`watermark.py:81-83`).

### 4.7 Earlier doc-sourced recipe (kept; superseded by 4.1 where they differ)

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
