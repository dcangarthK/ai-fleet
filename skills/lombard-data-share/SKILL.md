---
id: lombard-data-share
name: lombard-data-share
version: 1
description: Use when a task touches the lic-data-share-pattern repo or sends platform data out to another system: egress, share contracts, share DAGs, data_share_definitions, destinations.
agents: [claude, codex, opencode]
risk: prompt-only
---
# Lombard data share (egress)

Egress pattern: a Cloud Run Job publishes a contracted BigQuery relation from DSH to an external destination (Zoho Books conformance adapter, Semarchy MDM). It is not a partner REST/file share; partner BigQuery sharing is Analytics Hub (`lombard-analytics-hub`) (`DS/README.md:3-14`).
Paths are relative to `~/lombard`. `DS/` = `gcp-data-platform/lic-data-share-pattern`, `RES/` = `lic-data-platform-resources`.
Facts come from session-2 reads. IN FLIGHT: `RES` was on `feature/semarchy-data-load-tests` with 3 uncommitted files, `DS` on `release/1.2` with 1 uncommitted file (neither identified).

## Stop rules

- The `lombard-guard` rules apply (no commit, no push, no secrets, no apply). Agents produce working-tree diffs only; the owner commits, opens every PR and runs every command that changes anything.
- Never edit a published contract version or re-publish other bytes under one path; publish a new `vX.Y.Z.yaml` (`DS/docs/ONBOARDING.md:173-175`).
- Never hand-edit generated DAGs; run `python scripts/generate_data_share_dags.py --destination <d>` (`lic-data-orchestration/dags/data_share_configs/README.md:50-111`).
- Never put secret values in Terraform, Git or config. The owner adds a version to `<dest>-data-share-credentials` (`ONBOARDING.md:202-215`).
- Never change the Job image by hand or in Terraform; the deployer owns it (`RES/modules/data_share_destination/main.tf:244-246`; `DS/docs/confluence/07.2-delivery-release-and-branching.md:180-191`).
- Never weaken `excluded_origins` or the gates, and never touch the authorized-view grant on DWH datasets, telemetry or archive (`07.2:180-191`).
- Never add retries (Job `max_retries=0`, `main.tf:190`; Airflow `retries=0`, `data_share_dag_template.py:109`).
- Never use `--allow-todo` with `--resources-repo` (`RES/scripts/onboard_data_share.sh:24-25`).
- Do not trust the registration sections of `DOCS/DATA_SHARE_PATTERN.md:63-153`. Code uses `data_share_definitions` (`RES/variables.tf:262`).

## Where things are

| Thing | Path | For |
|---|---|---|
| Job entrypoint | `DS/src/data_share/main.py:30-39,81-109` | reads 8 env vars, loads config by URI and SHA |
| Run logic | `DS/src/data_share/runner.py:123` (`run_export`) | gates, window, batches, evidence |
| Config validator | `DS/src/data_share/config.py:499-700` | entity YAML rules |
| Adapters | `DS/src/data_share/destinations/{json_records.py,zoho_books/}`, `delivery/`, `auth/` | Semarchy adapter source not read |
| Operator tools | `DS/tools/{resolve_indeterminate_batch,acknowledge_missing_candidates,validate_selected_destination}.py` | resolve blocked batches |
| DSH Terraform, image build | `DS/terraform/`, `DS/cloudbuild*.yaml` | applied by `lic-cicd-pipelines/main.tf:1500-1578` |
| Registration | `RES/{dev,prd}/data_share_destinations.tf` (`data_share_definitions`), `RES/variables.tf:262-456` | one entry per destination |
| Shared resources, views | `RES/data_share_resources.tf` | telemetry dataset, views, grants |
| Per-destination module | `RES/modules/data_share_destination/` | SA, dataset, bucket, secret shell, Job |
| Onboarding helper | `RES/scripts/onboard_data_share.sh` | stages configs and contracts, never Terraform (`:2-3`) |
| Orchestration configs | `lic-data-orchestration/dags/data_share_configs/<dest>/{destination_config.yaml,<entity>.yaml}` | enablement and runtime config |
| Orchestration scripts | `lic-data-orchestration/scripts/{generate_data_share_dags.py,validate_data_share_configs.py,publish_data_share_configs.py}` | generate, validate, publish |
| Contracts | `lic-data-contracts/data_share_contracts/<dest>/<entity>/vX.Y.Z.yaml`; check `src/data_share_contract_validation.py:46-125` | immutable once published |

## How it runs end to end

1. Resources creates per destination: SA `<dest>-dsh-cr-sa`, dataset `share_<dest>`, authorized view per publication, archive bucket, secret shell, and the Job only when `delivery_strategy=="rest"` (`RES/modules/data_share_destination/main.tf:158-159`).
2. Resources reads the contract from the contracts bucket at plan time and checks the SHA (`RES/data_share_resources.tf:318-323,543-587`).
3. Orchestration publishes each entity YAML to `gs://<bucket>/data_share_configs/<dest>/<entity>/<sha256>.yaml` (`publish_data_share_configs.py:14-20`).
4. The DAG `<dest>-data-share` is only instantiated when `DAG_CONFIG[ENVIRONMENT]["enabled"]`; `catchup=False` (`data_share_dag_template.py:56,61,185-193`).
5. `plan_chunks` plans windows; each `chunk_NNN` runs `CloudRunExecuteJobOperator` with env overrides, strictly in order (`:100-175`).
6. `main.py` parses env (bad env exits 1), loads config requiring SHA match, checks identity (`main.py:117-143`).
7. `run_export` (`runner.py:123-422`): identity check; read contract with `expected_sha256`; resolve watermark window; refuse if unresolved batch states exist; `source_ready`; schema check; count candidates; remaining gates in order `required_fields, duplicate_keys, classification, loop_prevention, volume, destination_ready` (`DS/README.md:56-115`).
8. Zero candidates is a successful no-op and the watermark advances (`runner.py:362-370`). Otherwise per batch: idempotent batch key, skip batches already accepted, deliver, archive, record (`:395-421`). Code after `:422` was not read.
9. Evidence goes to BigQuery `data_share_telemetry` and the GCS archive (`DS/docs/ONBOARDING.md:262-273`).

## Common changes

Order for any new share: contract, Resources, secret version, orchestration (disabled), runtime image if code changed, enable dev (separate PR), prove, promote (`ONBOARDING.md:55-72`).

1. **New destination.** If the API shape is new, build and test an adapter first (`DS/src/data_share/destinations/`, `ONBOARDING.md:33-37`). Stage with `ORCHESTRATION_REPO=... DATA_CONTRACTS_REPO=... RES/scripts/onboard_data_share.sh <dest> [--entity e] [--dry-run] [--validate] [--regen-dag]` (`:13-42`). Then, as separate changes the owner commits and raises: contracts PR (`v1.0.0.yaml`), Resources PR (`data_share_definitions` entry, example `RES/dev/data_share_destinations.tf:5-30`; paste HCL by hand, `onboard_data_share.sh:38-41`), owner adds secret version, orchestration PR with `enabled: false`. Check: `scripts/validate_data_share_configs.py`.
2. **New entity on an existing destination.** New contract file, new entry in that destination's `publications` map in Resources, new `<entity>.yaml`, regenerate the DAG (`ONBOARDING.md:35`).
3. **Change a contract.** Publish a new version file; update `contract_path` and `contract_sha256` in the Resources entry and the contract path and SHA in the orchestration entity YAML; regenerate the DAG. Order: contract publish, Resources, orchestration (`RES/data_share_resources.tf:543-587`, `config.py:691-700`, `runner.py:164-167`).
4. **Enable or disable.** Edit `<env>.enabled` in `destination_config.yaml` and `enabled` in the entity YAML, regenerate the DAG; the owner commits both in their own PR (`data_share_configs/README.md:50-111`, `ONBOARDING.md:244-255`). Disabling leaves Job, view and secret in place.
5. **Promote dev to prd.** Repeat the full order for prd: `RES/prd/data_share_destinations.tf` entry, prd secret version, prd image via the manual deploy trigger, then prd `enabled` (`ONBOARDING.md:281-287`). Do not promote conformance adapters (Zoho) (`ONBOARDING.md:39-41,283-284`).
6. **Config validation errors.** Rules in `config.py:499-700`: https-only endpoints, secret is a Secret Manager resource name (`:580`), pk, delta and origin columns in `selected_columns` (`:631-637`).

## Traps

- Contracts must be published before the Resources plan, or the plan fails (`ONBOARDING.md:69-70`; `RES/data_share_resources.tf:318-323`).
- The SHA pin must agree in three places: contract bytes, Resources `contract_sha256`, orchestration entity (`runner.py:164-167`).
- `excluded_origins` must include the destination itself (`config.py:639-652`). The view excludes origins case-insensitively and keeps NULL origins; the origin column must be non-nullable (`RES/data_share_resources.tf:506-517,543-587`).
- Source must be DWH only; publication dataset is `share_<dest>` in the same project as telemetry (`RES/data_share_resources.tf:584-586`; `config.py:654-663`).
- Unresolved batches (`INDETERMINATE`, `ACCEPTED_UNARCHIVED`, `PENDING`) block every run for that destination and entity. Rerun does nothing; resolve with `tools/resolve_indeterminate_batch.py` (`DS/docs/runbooks/data-share.md:34-75`).
- Async adapters (Semarchy): rerun the earlier interval with its original `data_interval_end`, never a fresh window (`runbook:47-52`; `runner.py:305-360`).
- An `INDETERMINATE` mutation may have committed, so retries are unsafe (`main.tf:190`).
- `TODO_` sentinels are rejected in deployable config (`config.py:471-496`).
- `bulk` delivery is refused (`config.py:553-557`). Only `rest` gets a Job (`main.tf:158-159`). Native BigQuery share does not invoke the Job (`DS/docs/ARCHITECTURE.md:64-66`).
- Prod refuses adapters that are not `production_ready` (`config.py:598-604`).
- First apply that adds a custom IAM role may fail once with "Role ... does not exist in the resource's hierarchy"; rerun unchanged (`ONBOARDING.md:197-200`).
- Egress credentials stay separate from ingestion credentials (`ONBOARDING.md:214-215`).
- Moving or renaming a `data_share_definitions` entry or its resources needs a proven migration path first (see `lombard-guard`).

## Not known

- IN FLIGHT (`feature/semarchy-data-load-tests`): the `mdm` entries in `RES/dev/data_share_destinations.tf`, `semarchy_tieout.py` and `capture_semarchy_load_evidence.py` may be ahead of deployed state. Run `git status` and `git branch --show-current` before relying on them. `RES/prd/data_share_destinations.tf:4-11` has only an `mdm` foundation with `delivery_strategy=null`.
- UNVERIFIED: runner after `:422`, gate and adapter source, Semarchy adapter and per-adapter `production_ready` flags. Read them before changing delivery behaviour.
- UNVERIFIED: which pipeline applies Resources dev and prd (the `07.2:49-54` doc claim is not found in `lic-cicd-pipelines`).
- UNVERIFIED: effect of a contract major bump on the watermark window (keyed by major version, `runner.py:176-180`). Read `state/bigquery_state.py`.
- UNVERIFIED: what removing a `data_share_definitions` entry destroys. Needs owner review.
- UNVERIFIED: runtime deploy switches. cicd passes no `runtime_deploy_mode`, so defaults (`disabled`, drift false) should apply (`DS/terraform/variables.tf:76-95`; `lic-cicd-pipelines/main.tf:1527-1533,1567-1573`). The `07.2:149-159` switch table is dated 2026-10-07. Check tfvars inside `DS`. What `auto_update_runtime=true` does while mode is `disabled` is unknown.
- UNVERIFIED: generated DAG file name (`ONBOARDING.md:224` says `dags/<destination>_data_share.py`; template `dag_id` is `<dest>-data-share`).
- UNVERIFIED: that `data_share_activation` and `data_share_publications` appear nowhere in Resources code. Trust code over `DOCS/DATA_SHARE_PATTERN.md`.
- UNVERIFIED: exact test commands and test contents.

## References

- `references/evidence.md`: full cited digest. Read section 4 for change steps, section 5 for config keys, section 6 for deploy path, section 8 for invariants, section 12 for open questions.
