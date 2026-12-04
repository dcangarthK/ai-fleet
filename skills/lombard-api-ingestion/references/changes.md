# Common changes: lombard-api-ingestion

Paths are relative to `~/lombard`. Short names: `api-ing`, `orch`, `ct` (contracts), `res`, as in `evidence.md` section 0.
Citations are copied from `references/evidence.md`. Items marked UNVERIFIED or IN FLIGHT stay so. Agents do not commit
in `~/lombard` (lombard-guard rule 1): the owner commits config, contract and generated DAG together.

## 1. Onboard a new API source

Cited: evidence section 4.1. Use the script path. Do not copy files by hand.

1. In `res`, write `scripts/bootstrap/<source>.bootstrap.yaml`. It is local, gitignored and holds credentials. Do not read or commit it. Add one `test_endpoints` entry per resource (`sharepoint handover:116-127`).
2. Run `python3 scripts/bootstrap_api_manifest.py --bootstrap-file <f> --output-manifest <m> --probe off` (flags `bootstrap_api_manifest.py:4841-4923`). Use `--probe off` (IN FLIGHT, `handover:143-145`). Review the manifest by hand (`handover:139-148`).
3. Fix in the manifest: OAuth2 needs `auth_refresh_buffer_seconds` (`handover:147, 252`, IN FLIGHT). `EFFECTIVE_FROM`-style `date`/`double` fields need a hand edit (`handover:146, 252-253`, IN FLIGHT).
4. Run `python3 scripts/setup_api_ingestion_sources.py --manifest-file <m> --ingestion-configs-dir <d> --contracts-dir <d>` (`setup_api_ingestion_sources.py:431-448`). Default schedule: dev `0 6 * * *`, prd `0 4 * * *`, concurrency 1, start 2026-01-01 (`setup_api_ingestion_sources.py:40-51`).
5. Fix every `TODO` description and classification in the contract. Set `watermark.initial` on purpose. Do not set `quarantine_threshold_pct: 0.0` (`handover:168, 257`, finding PF2).
6. Run `scripts/onboard_api_sources.sh <source>` in `res`. It needs env `DATA_CONTRACTS_REPO` and `ORCHESTRATION_REPO` (`onboard_api_sources.sh:74-78`). It refuses resources that still hold `TODO_set_watermark_field` or `TODO_set_initial_watermark_iso8601` (`onboard_api_sources.sh:16-17, 48-50`). It copies configs to `orch/dags/api_ingestion_configs/<source>/` and contracts to `ct/api_data_contracts/<source>/`, validates, and regenerates the DAG (`onboard_api_sources.sh:59-69`). Flags: `--resource`, `--overwrite`, `--skip-contracts`, `--skip-configs`, `--dry-run`.
7. NEW source only: add the slug to `api_data_sources` in `res/dev/main.tf:260-268` and `res/prd/main.tf:261-266` (prd when promoted). Terraform creates the empty secret `<source>-api-credentials`. The value is set out of band. Record the location only (`evidence.md` section 4.1 step 6, section 7).
8. Deploy order: image (only if the engine changed), then contracts, then orchestration. Infra in `res` goes before the first run (`evidence.md` section 4.1 step 8).

**Check:** in `orch`, `python3 scripts/validate_api_ingestion_configs.py --config_file <path>`. Confirm the generated `orch/dags/<source_underscored>_api_ingestion.py` changed in the same change set (`onboard_api_sources.sh:62-64`). Confirm `res` with plan or validate only (lombard-guard rule 5).

## 2. Add an endpoint or table to an existing source

Cited: evidence section 4.2.

1. Add the object to the source's bootstrap file. Re-run steps 2-4 of change 1 with `--resource <name>`, so existing resources are not regenerated. Or copy a sibling resource YAML, for example `orch/dags/api_ingestion_configs/weatherapi/forecast.yaml:1-36`, to `orch/dags/api_ingestion_configs/<source>/<resource>.yaml`.
2. Add `ct/api_data_contracts/<source>/<resource>.yaml`. Set `bronze_contract.data_contract` to that repo-relative path (`api_data_contracts/<source>/<resource>.yaml`, `setup_api_ingestion_sources.py:186-192`).
3. Set `bronze_contract.required_fields` as a subset of the contract's fields. The code raises if not (`gcs_to_bq_utils.py:200-223`). The handover says the opposite (see `SKILL.md` Not known).
4. Run `scripts/onboard_api_sources.sh <source> --resource <name>` in `res` (`evidence.md` section 4.2 step 3).
5. Do not change `res` for an existing source. Its bucket, dataset and service accounts already exist (`evidence.md` section 4.2 step 4).
6. Add allow-list entries in the validator only if the new resource uses a key or type the validator does not know. Otherwise none (section 4.2 step 4).

**Check:** `python3 scripts/validate_api_ingestion_configs.py --config_file <resource.yaml>` in `orch`. Confirm the generated DAG changed.

## 3. Change the load strategy, watermark, schedule or run gate

Cited: evidence section 4.6. There are three levers only. There is no free-form window.

1. **Load strategy.** Set `load_strategy: full` or `incremental` in the resource YAML (`orch/dags/api_ingestion_configs/sharepoint/broker_listing.yaml:4`). `full` skips telemetry and returns an empty watermark (`api-ing/src/api_ingestion/watermark.py:85-97`). `next_link` must be `full` (`orch/scripts/validate_api_ingestion_configs.py:908-928`).
2. **Watermark block.** Keys: `field, format, initial, filter_param, filter_template` (validator `_ALLOWED_WATERMARK_KEYS`, `validate_api_ingestion_configs.py:415-417`). `format` is `iso8601`, `unix_ms` or `date` (`validate_api_ingestion_configs.py:463`). Set `filter_param` and `filter_template` together (`validate_api_ingestion_configs.py:469-492`). `initial` is required when `filter_param` is set (`api-ing/src/api_ingestion/models.py:384-392`). Without `filter_param` the window is not sent to the API (`orch/dags/api_ingestion_configs/weatherapi/forecast.yaml:33-36`).
3. **New watermark key.** Edit `api-ing/src/api_ingestion/models.py` (`ResourceConfig.from_dict`) and `validate_api_ingestion_configs.py:415-417` in the same change. Otherwise every YAML that uses it fails validation.
4. **Schedule and concurrency.** Set `schedule_interval` and `concurrency` per env in `orch/dags/api_ingestion_configs/<source>/source_config.yaml`. Keep `concurrency: 1` when `persist_rotated_refresh_token: true` (`validate_api_ingestion_configs.py:1055-1109`).
5. **Run gate (optional).** Types are in `orch/dags/utils/run_gate.py:45-51`. A new type goes in `run_gate.py` (`_PREDICATES`, `_ALLOWED_GATE_TYPES`) and in `validate_api_ingestion_configs.py:220` (`run_gate.py:42-44`).
6. **Backfill.** Re-run the Airflow interval. There is no cursor replay (`watermark.py:81-83`).

**Check:** validator on the changed YAML. Generator: `python3 scripts/generate_api_source_ingestion_dags.py --config_file <source_config.yaml>` in `orch` (`generate_api_source_ingestion_dags.py:118-125`).

## 4. Engine change: add an auth type, paginator or adapter

Cited: evidence sections 4.3 to 4.5. This edits `api-ing` code. Edit only the files the brief lists (lombard-guard rule 3). Then rebuild the image.

### 4a. Auth type

1. Add a strategy module in `api-ing/src/api_ingestion/auth/` and register it in `auth/__init__.py:11-18`.
2. Add new keys only in `api-ing/src/api_ingestion/models.py` `ApiConfig`. Line 231 lists 4 of 6 types; the comment is stale.
3. Validator: add the type to the tuple at `validate_api_ingestion_configs.py:508-511`. Add per-type rules (patterns: `:627-642`, `:644-666`). If new `api_config` keys exist, add them to `_ALLOWED_API_CONFIG_KEYS` (`:407-414`).
4. Add a unit test in `api-ing/tests/unit/` (pattern `test_sage_xml_session`).
5. Bootstrap support: `res/scripts/bootstrap_api_manifest.py` `_build_session` (1542) and `_oauth2_token` (1446). Whether a new type needs a change there is UNVERIFIED.
6. Document the secret payload shape per type. Source: `lic-cursor-rules` identity-iam-and-secrets, not read (UNVERIFIED).
7. Rebuild the image (Cloud Build on merge; trigger UNVERIFIED). If the type rotates tokens, apply the concurrency 1 rule (`validate_api_ingestion_configs.py:1026-1033, 1055-1109`).

### 4b. Paginator

1. Add a class in `api-ing/src/api_ingestion/paginators/` and register it in `paginators/__init__.py:17-29`.
2. Add new keys in `models.py` `PaginationConfig` (16-53).
3. Validator: add the type to the list at `validate_api_ingestion_configs.py:562-566`. Add per-type rules (pattern `next_link`: `load_strategy: full`, `:908-928`).
4. Honour the cap: raise if `max_pages_per_run` or `max_records_per_run` is hit with a next page pending (pattern `paginators/next_link.py:33-51`, `connector.py:424-442`).
5. Unit test. Bootstrap sampler (`bootstrap_api_manifest.py`, `_sample_all_next_link_pages` 579): whether it needs an update is UNVERIFIED.
6. Rebuild the image.

### 4c. Adapter (response format)

1. Add an adapter in `api-ing/src/api_ingestion/adapters/` and register it in `adapters/__init__.py:11-19`.
2. Add keys in `models.py` `ResponseConfig` (80-134).
3. Validator: add the format to `validate_api_ingestion_configs.py:550-553`. Add `_ALLOWED_API_CONFIG_KEYS` entries if `response` gains keys (`:407-414`).
4. Landing stays `jsonl.gz` whatever the format (`gcs_to_bq_utils.py:408-430`). No DAG change.
5. Contract field inference is in `bootstrap_api_manifest.py` (`_infer_fields_from_json` 396, `_infer_fields_from_xml` 930, `_infer_fields_from_csv` 1147). A new format needs a hand-written contract unless added there (UNVERIFIED).
6. Unit test. Rebuild the image.

**Check for all of 4a-4c:** in `api-ing`, `ruff check src/` and `pytest tests/unit/` (`api-ing/cloudbuild.yaml:11-14`; ruff rule set `E4,E7,E9,F`, `pyproject.toml:42`). In `orch`, validate a sample YAML that uses the new type.
