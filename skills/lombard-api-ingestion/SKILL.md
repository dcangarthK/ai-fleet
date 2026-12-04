---
id: lombard-api-ingestion
name: lombard-api-ingestion
version: 1
description: Use when onboarding or changing a REST or API source on Lombard: api_ingestion_configs YAML, source_config, bootstrap manifest, api-credentials secret, lic-data-api-ingestion.
agents: [claude, codex, opencode]
risk: prompt-only
---
# Lombard API ingestion

A Cloud Run job pulls a REST or XML source into GCS raw. Airflow validates the landing, then loads BigQuery bronze.
Repos: `api-ing`, `orch`, `ct`, `res` (short names below). Facts come from `references/evidence.md`, checkout state:
`api-ing` on `feature/semarchy-ingestion` HEAD ba5d3f5, 8 uncommitted files (IN FLIGHT); `res` on
`feature/semarchy-data-load-tests`, 3 uncommitted files (IN FLIGHT); `orch` and `ct` on `release/1.2`, clean; digest 2026-12-04.

Paths are relative to the Lombard root `~/lombard`. Short names: `api-ing` = gcp-data-platform/lic-data-api-ingestion,
`orch` = gcp-data-platform/lic-data-orchestration, `ct` = gcp-data-platform/lic-data-contracts,
`res` = lic-data-platform-resources. `handover` = `docs/semarchy-inbound-handover/HANDOVER.md`.
`sharepoint handover` = `docs/2026-11-11-sharepoint-api-ingestion-handover.md`.

## Stop rules

The `lombard-guard` rules apply (no commit, no push, no secrets, no apply).

- Never hand-edit `orch/dags/<source>_api_ingestion.py`. It is generated; the template says DO NOT EDIT
  (`orch/scripts/templates/api_ingestion_dag_template.py:1-5`). Regenerate instead.
- Never hand-copy configs or contracts. Use `res/scripts/onboard_api_sources.sh <source>` (`onboard_api_sources.sh:59-69`).
- Never pass `--no-validate`. Pass `--no-regen-dag` only for staged onboarding when the brief says so, and regenerate after (`onboard_api_sources.sh:59-69`). Skipping regeneration leaves resources unscheduled (`:62-64`).
- Never pass `--allow-todo`, and never onboard a resource that still holds `TODO_set_watermark_field` or `TODO_set_initial_watermark_iso8601`
  (`onboard_api_sources.sh:16-17, 48-50`).
- Never read or commit `res/scripts/bootstrap/<source>.bootstrap.yaml`. It is local, gitignored and holds credentials
  (`evidence.md` section 4.1 step 1).
- Never write a secret value anywhere. Secret `<source>-api-credentials` is created empty by Terraform
  (`res/modules/api_source/locals.tf:6`, `main.tf:92-127`). Name the location only.
- Never rename a source slug, resource or `target_table_name` on an existing source. Derived names are at
  `res/modules/api_source/main.tf:28-162`. The digest has no migration proof (UNVERIFIED): stop and report.
- Never bypass validator allow-lists. Unknown keys fail on purpose (`validate_api_ingestion_configs.py:402-421`).
  A new runtime key needs `models.py` and the validator in the same change.
- Never emit two query params with the same key in an endpoint template. Repeated keys collapse into one scope key
  and the run reports `SUCCESS` with data loss (FG1, `handover:141-142`, IN FLIGHT).
- Never set `quarantine_threshold_pct: 0.0` (`handover:168, 257`, PF2).

## Where things are

| Thing | Path | For |
|---|---|---|
| Job entry, exit codes, telemetry | `api-ing/src/api_ingestion/main.py` | `:99-128` exit codes; `:144-149` telemetry |
| Config dataclasses | `api-ing/src/api_ingestion/models.py` | `ResourceConfig` 287-434; `ApiConfig` 229-261 |
| HTTP loop, retries, landing | `api-ing/src/api_ingestion/connector.py` | `run_extraction` 93; retries 118-133 |
| Watermark | `api-ing/src/api_ingestion/watermark.py` | `resolve_watermark` 61 |
| Auth, paginator, adapter registries | `auth/__init__.py:11-18`, `paginators/__init__.py:17-29`, `adapters/__init__.py:11-19` | engine types |
| In-job contract helper | `api-ing/src/api_ingestion/contract_validation.py` | NOT on the DAG path (section 8 below) |
| Source config | `orch/dags/api_ingestion_configs/<source>/` | `source_config.yaml` plus one `<resource>.yaml` each |
| Validator | `orch/scripts/validate_api_ingestion_configs.py` | `--config_file <path>` |
| Generator | `orch/scripts/generate_api_source_ingestion_dags.py` | `--config_file <source_config.yaml>` (`:118-125`) |
| DAG template and helpers | `orch/scripts/templates/api_ingestion_dag_template.py`; `orch/dags/utils/{cloud_run_utils,gcs_to_bq_utils,constants,run_gate}.py` | task graph; env; load; Airflow vars; gate |
| Data contract | `ct/api_data_contracts/<source>/<resource>.yaml` | datacontract spec 0.9.3 |
| Onboarding scripts | `res/scripts/bootstrap_api_manifest.py`, `setup_api_ingestion_sources.py`, `onboard_api_sources.sh` | sample, write YAML, copy and regenerate |
| Infra | `res/modules/api_source/main.tf`; `res/dev/main.tf:260-268`; `res/prd/main.tf:261-266` | bucket, dataset, SAs, secret, job, pool |
| CI | `lic-cicd-pipelines/main.tf:1580-1669` | dev on `release/.*`, prd on `main` |

## How it runs end to end

1. Airflow passes env to the job; `RESOURCE_CONFIG` is the resource YAML as JSON (`orch/dags/utils/cloud_run_utils.py:36-69`; `api-ing/src/api_ingestion/main.py:36-38`).
2. Optional `run_gate` short-circuits the DAG (template:87-153; `orch/dags/utils/run_gate.py:99-134`).
3. Per resource: `fetch_scopes`, then `submit_api_job` on pool `<SOURCE>-pool` (template:299-303).
4. Job: watermark (`watermark.py:61`); credentials from `projects/{p}/secrets/{name}/versions/latest` (`gcp_utils.py:88-104`); auth; request loop (`connector.py:93`).
5. Paginate and parse. Landing: `api/{source}/{scope_path}/{YYYY-MM-DD}/raw/`, `data/part-NNN.jsonl.gz`, `quarantine/` (`connector.py:189-190, 327, 365`).
6. Job exit: 0 SUCCESS or NO_NEW_DATA; 1 ERROR; 2 CONTRACT_FAILURE (all rows quarantined); 3 PARSE_ERROR (`main.py:99-128`; `models.py:544-547`).
7. DAG: `validate_contract` (template:390-401, config alignment only) then `check_quarantine_threshold` (408-426) then `check_gcs_data` (442-445) then `load_gcs_to_bq`, `WRITE_APPEND` (461-476) then `update_bronze_bigquery` (482-491) then `publish_dataset` (504-515).
8. DAG id `{SOURCE}-api-ingestion`; `catchup=False`; `max_active_runs=1`; paused on creation (template:73-83).

## Common changes

Full numbered steps and checks: `references/changes.md`.

1. **Onboard a new source:** bootstrap, review manifest, setup, `onboard_api_sources.sh`. New source only: `res` slug. Check: validator, generator.
2. **Add an endpoint to an existing source:** resource YAML, contract, `onboard_api_sources.sh <source> --resource <name>`. Check: validator, `required_fields` subset.
3. **Change load strategy, watermark, schedule or run gate:** `load_strategy`, `watermark`, `source_config.yaml`. New keys need `models.py` and validator together. Check: validator.
4. **Engine change (auth type, paginator, adapter):** register in `api-ing`, extend validator lists, unit test, rebuild image. Check: `ruff check src/`, `pytest tests/unit/`, validator.

## Traps

- Validator and runtime must agree. Pagination (`validate_api_ingestion_configs.py:562-566`), response format (`:550-553`), auth (`:508-511`) and `resource_scoping` (`:742-749`) are allow-lists.
- `next_link` needs `load_strategy: full` (`:908-928`). A cap hit with a next page pending raises (`connector.py:424-442`; `paginators/next_link.py:33-51`).
- `filter_param` requires `initial` (`models.py:384-392`). Without `filter_param` the window is not sent to the API (`weatherapi/forecast.yaml:33-36`).
- `load_strategy: full` returns an empty watermark (`watermark.py:85-97`). Backfill is a re-run of the interval; no cursor replay (`watermark.py:81-83`).
- NULL cursor renders as the string "None"; Sage returns 400 REST-1047. Guarded at `connector.py:144-165`, `watermark.py:199-219`.
- `persist_rotated_refresh_token: true` forces concurrency 1 (`validate_api_ingestion_configs.py:1026-1033, 1055-1109`).
- `adaptive_credentials`: any retry key must be 2 or less (`:683-739`). Five auth failures lock the tenant (`:679-682`).
- `request_body.type` other than `none` needs exactly one of `template_path` or `inline` (`:608-615`). Inline projection fields: no spaces at the ends, no duplicates (`:366-399`).
- The DAG contract gate reads no data: it checks `required_fields` and builds the schema (`gcs_to_bq_utils.py:200-223`; template:397-399).
- Row-level quarantine is inert: `records_quarantined` is never set (PF1, `handover:167`). Quarantine is opt-in in the job (`connector.py:358-361`).
- Contract-mode load is strict (`gcs_to_bq_utils.py:487-492`). `reload_table: true` gives `WRITE_TRUNCATE` (`:469-474`).
- Bronze: only the partition column is REQUIRED; other columns NULLABLE. Arrays become REPEATED. Arrays of objects and map, object or record types raise (`gcs_to_bq_utils.py:110-143, 172-191`).
- Schema comes from the first record only; sparse columns are missed. Add them to the contract by hand (`sharepoint handover:109-110`).
- `limits.max_pages_per_run` must exceed the expected page count (`sharepoint handover:128`).
- Probe misses `$offset`/`$limit` and falls back to `type: none` (`handover:143-145, 250`). Use `--probe off`.
- `force_include_field_types` accepts only string, int, float, boolean, timestamp (`handover:146, 252-253`, IN FLIGHT).
- Missing Airflow Variable fails at run, not import (`orch/dags/utils/constants.py:54-76`). Unknown source raises KeyError (`cloud_run_utils.py:25-33`).
- Retry envelope can reach 48 attempts (`handover:171`).

## Not known

- IN FLIGHT: Semarchy runtime and fixes are on the two feature branches above. The 8 and 3 uncommitted files are not identified. Check with read-only `git status` and `git branch --show-current` before relying on a line.
- UNVERIFIED: whether `api-ing` `release/1.2` holds the `next_link` and Semarchy code. Check its log, read-only; never fetch.
- CONTRADICTION: `sharepoint handover:109-110` says unknown `required_fields` names are ignored; `gcs_to_bq_utils.py:200-223` raises. Trust the checkout function.
- CONTRADICTION: cursor-rules (`reference/api-ingestion.md:32`) call the contract gate HARD. The DAG path does not read data (above).
- CONTRADICTION: `reference/api-ingestion.md:57-60` says strip metadata from contracts. Generator adds them (`setup_api_ingestion_sources.py:53-79`). `_build_contract` (293-340) not read: UNVERIFIED.
- CONTRADICTION: `api-ing/docs/02-onboarding-an-api-source.md:164-175` says zoho is `load_strategy: full`; its YAML has no key, so incremental.
- Stale comment: `models.py:231` lists 4 of 6 auth types. Registry has 6. No runtime effect.
- UNVERIFIED: which file validates `bronze_table_config`; whether bootstrap auth, paginator or format code needs edits for new types; whether the validator silently ignores unknown `source_config.yaml` keys (`handover:149`).
- UNVERIFIED: watermark rerun semantics and cursor on zero-row runs (`handover:159-160`; `watermark.py:120+` not read).
- UNVERIFIED: image build trigger (`api-ing/terraform/cloudbuild.tf` not read); whether Composer reads DAGs from `orch` `release/1.2` or `main`.
- UNVERIFIED: whether the quarantine ratio check passes on zero rows (`template:412-418`).

## References

- `references/evidence.md`: full cited digest with contents. Read section 3 for the run path, 4 for changes, 5 for keys, 8 for traps, 10-12 for open items.
- `references/changes.md`: numbered steps, edit order and checks for the four common changes.
