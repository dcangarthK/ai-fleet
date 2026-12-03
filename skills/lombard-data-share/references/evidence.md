# Digest: Lombard Data Share (egress) pattern, as built

## Contents

- 0. Provenance and limits
- 1. What it is and where it sits
- 2. Repo/file layout
- 3. How it works end to end
- 4. How to make the common changes
- 5. Config keys and contracts
- 6. Environments, branches and deploy path
- 7. IAM, service accounts, secrets (locations only)
- 8. Invariants and traps
- 9. Tests and local validation
- 10. In-flight work and doc/code contradictions
- 11. Stale or wrong claims in lic-cursor-rules
- 12. Open questions (UNVERIFIED)

Evidence digest for an agent skill. Citations are `repo/path:line`. `DS/` = `gcp-data-platform/lic-data-share-pattern`, `RES/` = `lic-data-platform-resources`, `DOCS/` = `/Users/duncansynthesis.co.za/lombard/docs`. Anything not confirmed is marked UNVERIFIED.

## 0. Provenance and limits

- Sections 0-12 are filled (session 2). Section 1 is raw findings from session 1; sections 2-12 are organised from them plus session 2 reading.
- Read: `DS/README.md`, `DS/docs/ARCHITECTURE.md`, `DS/docs/ONBOARDING.md`, `DS/docs/confluence/07.2-delivery-release-and-branching.md`, `DS/src/data_share/config.py`, `DS/src/data_share/contracts/validator.py`, `DS/cloudbuild*.yaml`, `DS/terraform/{cloudbuild,variables}.tf`, `DOCS/DATA_SHARE_PATTERN.md`, `DOCS/DATA_SHARE_RESOURCES_BUILD_CHECKLIST.md`, `RES/data_share_resources.tf`, `RES/modules/data_share_destination/{main,locals}.tf`, `RES/variables.tf:262-469`, `RES/{dev,prd}/data_share_destinations.tf`, `lic-cicd-pipelines/main.tf:1499-1578`, `lic-data-contracts/{src/data_share_contract_validation.py,data_share_contracts/README.md}`, `lic-data-orchestration/dags/data_share_configs/{README.md,zoho-egress/contacts.yaml}`.
- Session 2 also read: `DS/src/data_share/{runner.py:123-422,main.py}`, `DS/docs/runbooks/data-share.md` (parts), `DS/docs/ONBOARDING.md:31-293`, `RES/data_share_deployment_evidence.tf` (resource list only), `RES/scripts/onboard_data_share.sh` (usage), orchestration DAG template, publisher and generator (greps and DAG template `:100-194`), `lic-cicd-pipelines/main.tf:1499-1578`, project-factory validator, lic-cursor-rules grep.
- NOT read: gate and delivery/adapter source, `DS/tools/runtime_deployment/*` bodies, FAST generator, contracts publisher internals, `state/`, runner after line 422, DSH project YAML bodies, test contents. Listed in section 12.
- **IN FLIGHT:** `RES` checkout is `feature/semarchy-data-load-tests` with 3 uncommitted files; I could not tell which. Treat `RES/dev/data_share_destinations.tf` (mdm entries) as possibly in flight, not necessarily deployed. `DS` is `release/1.2` with 1 uncommitted file (unidentified).

## 1. What it is and where it sits

Raw findings, cited, unorganised.

- **Scope correction:** the pattern is *egress*: a Cloud Run **Job** that publishes a contracted BigQuery relation from DSH to an external destination (Zoho Books conformance adapter, Semarchy MDM). It is NOT a partner-facing REST/file share (`DS/README.md:3-14`). Partner BigQuery sharing is Analytics Hub (other digest). Boundary: native BigQuery connector shares the same DSH publication boundary but does not invoke this Job (`DS/README.md:12-14`, `DS/docs/ARCHITECTURE.md:64-66`).
- **Flow:** DWH relation -> DSH `share_<dest>` authorized view -> Job (Composer executes with overrides) -> destination; evidence to GCS archive and BigQuery telemetry (`DOCS/DATA_SHARE_PATTERN.md:10-31`). Run sequence and 7 mandatory gates in order `source_ready, required_fields, duplicate_keys, classification, loop_prevention, volume, destination_ready` (`DS/README.md:56-115`). Zero rows = successful no-op (`:44-45`). Watermark advances only after reconciliation (`:51`).
- **Projects:** source view reads DWH only (`RES/data_share_resources.tf:584-586`); everything else in DSH (`lic-dev-dmt-dp-dsh` / `lic-prd-dmt-dp-dsh`, `DS/terraform/variables.tf:10-14`). Region africa-south1.
- **Registration surface (code):** `data_share_definitions` map in `RES/{dev,prd}/data_share_destinations.tf`, variable at `RES/variables.tf:262-456`. Per publication: `source_layer, source_project_id, source_dataset_id, source_table_id, publication_relation, contract_path, contract_sha256, excluded_origins` (`:291-300`). Example: `RES/dev/data_share_destinations.tf:5-30`. Prod has only `mdm` foundation, `delivery_strategy=null`, no publications (`RES/prd/data_share_destinations.tf:4-11`).
- **Resources per destination** (`RES/modules/data_share_destination/main.tf`): SA `<dest>-dsh-cr-sa` (`locals.tf:9`), dataset `share_<dest>`, archive bucket `<prefix>-<dest>-data-share-archive`, secret shell `<dest>-data-share-credentials` (no version; value out of band), Cloud Run Job `<prefix>-<dest>-data-share` only when `delivery_strategy=="rest"` (`main.tf:158-159`), `max_retries=0` (`:190`). Job image ignored by Terraform after create (`:244-246`).
- **View + authorization:** `google_bigquery_table.data_share_publication` view SQL is generated from contract fields, excludes `excluded_origins` case-insensitively, keeps NULL origins (`RES/data_share_resources.tf:506-517`); `google_bigquery_dataset_access.data_share_publication` authorizes the view on the DWH dataset (`:591-604`). Plan-time preconditions: contract SHA pin, major version from path, origin column non-nullable, DWH-only source (`:543-587`). Contract is read from the contracts bucket at plan time (`:318-323`), so contracts must be published before Resources apply (`DS/docs/ONBOARDING.md:69-70`).
- **Shared:** `data_share_telemetry` dataset with `export_runs`, `export_batch_attempts`, `export_batch_resolutions` (`RES/data_share_resources.tf:76-226`); Artifact Registry `data-share`; build SA `data-share-cb-sa` (`:18-33`).
- **Runtime config** (YAML at `lic-data-orchestration/dags/data_share_configs/<dest>/<entity>.yaml`, example `zoho-egress/contacts.yaml`) is validated by `DS/src/data_share/config.py:499-700`: https-only endpoints, secret must be a Secret Manager resource name (`:580`), `excluded_origins` must include the destination (`:639-652`), `publication_dataset == share_<dest>` and same project as telemetry (`:654-663`), pk/delta/origin in `selected_columns` (`:631-637`), contract path `data_share_contracts/<dest>/<entity>/vX.Y.Z.yaml` (`:691-700`), prod refuses non-`production_ready` adapters (`:598-604`), `bulk` refused (`:553-557`), TODO_ sentinels refused (`:471-496`).
- **Contract format** (runtime parser `DS/src/data_share/contracts/validator.py:101-217`; repo-side `lic-data-contracts/src/data_share_contract_validation.py:46-125`): keys `version, major_version, owner, steward, primary_key, delta_column, origin_column, fields[name,type,nullable,classification,destination_field,clear_value_approved?]`; classifications public/internal/restricted/confidential; `allow_partial_acceptance` must stay false. Files: `lic-data-contracts/data_share_contracts/<dest>/<entity>/vX.Y.Z.yaml` (present: zoho-egress/contacts, mdm/{credit-rating-agency,rating-scale,fund,reinsurance-treaty}, credeq-ah-test/demo-entity); schema `schemas/data_share_contract_v1.schema.json`. Published immutably by `src/publish_data_share_contracts.py` via `terraform/main.tf:47-68`; never edit a published version.
- **Enablement** is orchestration, not Terraform: `<env>.enabled` in `destination_config.yaml` plus `enabled` per entity; DAGs generated by `scripts/generate_data_share_dags.py --destination <d>`, never hand-edited (`lic-data-orchestration/dags/data_share_configs/README.md:50-111`).
- **Deploy path:** `lic-cicd-pipelines/main.tf:1500-1578` applies `DS/terraform/` for dev (`release/.*`, state `lic-dev-dmt-dp-dsh-state`) and prd (`main`). That root creates the DSH-local Cloud Build trigger `<env>-data-share-runtime-image-build` running `cloudbuild.yaml` (`DS/terraform/cloudbuild.tf:30-67`). Image deploy to Jobs labelled `auto_update_runtime=true` only when `runtime_deploy_mode=automatic`, dev-only (`DS/terraform/variables.tf:76-90`); prod via manual trigger `cloudbuild-deploy.yaml` (`deploy_runtime`/`rollback_runtime`, needs `_SOURCE_BUILD_ID`). Drift: `cloudbuild-drift.yaml` -> `tools.check_runtime_drift`, trigger optional (`terraform/cloudbuild.tf:109-138`). Resources CI applies dev and prd from `main` (`DS/docs/confluence/07.2...:49-54`, doc claim; UNVERIFIED in code).
- **Doc/code contradictions:** (1) `DOCS/DATA_SHARE_PATTERN.md:63-153` describes `data_share_destinations` list, `data_share_activation` auto-tfvars and `data_share_publications`; code uses the single `data_share_definitions` map (`RES/variables.tf:262`) and orchestration-owned enablement; trust code. (2) Switch table in `07.2:149-159` is dated 2026-10-07; `cloudbuild-drift.yaml` default project is dev while `cloudbuild-deploy.yaml` default is prd. Current switch values in `lic-cicd-pipelines` were NOT confirmed: the dev/prd module calls pass no `runtime_deploy_mode` etc. (`main.tf:1527-1533,1567-1573`), so the variable defaults (`disabled`/`false`) apply (inferred from the visible arguments; UNVERIFIED beyond that).
- **Never change by hand:** published contract versions; generated DAGs; the Job image (deployer owns it); secret values via Terraform; `excluded_origins`/gates; the authorized-view grant on DWH datasets; telemetry/archive (audit log) (`DS/docs/confluence/07.2...:180-191`).

## 2. Repo/file layout

| Concern | Path (repo-relative) | Notes |
|---|---|---|
| Job entrypoint | `DS/src/data_share/main.py:30-39,81-109,112` | Reads 8 env vars (`DESTINATION, ENTITY, CONFIG_URI, CONFIG_SHA256, DATA_CONTRACTS_BUCKET_NAME, RUN_ID, DATA_INTERVAL_END, ENVIRONMENT`), loads config by URI + SHA (`:133-137`) |
| Run orchestration | `DS/src/data_share/runner.py:123` (`run_export`) | gates, window, batches, evidence |
| Gates | `DS/src/data_share/gates/{source_ready,required_fields,duplicate_keys,classification,loop_prevention,volume,destination_ready}.py` | order in README, see 3 |
| Destination adapters | `DS/src/data_share/destinations/{json_records.py,zoho_books/}`, `delivery/`, `auth/{base,api_key}.py` | Semarchy adapter exists per tests (`tests/contract/test_semarchy_adapter.py`); source file not read |
| State/evidence | `DS/src/data_share/{state,archive,source}/`, `interval_manifest`, `budget` | BigQuery telemetry + GCS archive |
| Runtime deploy tooling | `DS/tools/{check_runtime_drift,deploy_runtime,rollback_runtime}.py`, `DS/tools/runtime_deployment/{cloud_run,deploy,deployment_lock,drift,evidence,ledger,models}.py` | |
| Operator tools | `DS/tools/{resolve_indeterminate_batch,acknowledge_missing_candidates,validate_selected_destination,semarchy_tieout,capture_semarchy_load_evidence}.py` | |
| Docs | `DS/docs/{ARCHITECTURE,ONBOARDING}.md`, `DS/docs/runbooks/{data-share,mdm}.md`, `DS/docs/confluence/07.2-delivery-release-and-branching.md` | |
| Runtime image + DSH Terraform | `DS/cloudbuild*.yaml`, `DS/terraform/` | applied by lic-cicd-pipelines (section 6) |
| Infra registration | `RES/{dev,prd}/data_share_destinations.tf` (`data_share_definitions`), `RES/variables.tf:262-456`, `RES/data_share_resources.tf`, `RES/modules/data_share_destination/`, `RES/data_share_deployment_evidence.tf` | |
| Onboarding helper | `RES/scripts/onboard_data_share.sh` | stages configs+contracts only, never edits Terraform (`:2-3`) |
| Orchestration configs | `lic-data-orchestration/dags/data_share_configs/<dest>/{destination_config.yaml,<entity>.yaml}` | |
| Orchestration scripts | `lic-data-orchestration/scripts/{generate_data_share_dags.py,validate_data_share_configs.py,publish_data_share_configs.py,templates/data_share_dag_template.py}`; publish wired in `lic-data-orchestration/terraform/main.tf:3-31` | |
| Contracts | `lic-data-contracts/data_share_contracts/<dest>/<entity>/vX.Y.Z.yaml`, `src/data_share_contract_validation.py` | |
| DSH projects | `lic-data-platform-project-factory/data/projects/{dev/dev-dmt-dp-dsh,prod/prd-dmt-dp-dsh}.yaml` | |

## 3. How it works end to end

1. **Registration (Terraform, Resources).** One `data_share_definitions` entry per destination creates SA, `share_<dest>` dataset, authorized view per publication, archive bucket, secret shell, and (REST) the Cloud Run Job (section 1; `RES/modules/data_share_destination/main.tf:158-159`). Contract bytes are read from the contracts bucket at plan time and SHA-checked (`RES/data_share_resources.tf:318-323,543-587`).
2. **Orchestration generates and publishes config.** `publish_data_share_configs.py` copies each entity YAML to `gs://<bucket>/data_share_configs/<dest>/<entity>/<sha256>.yaml`, i.e. content-addressed (`lic-data-orchestration/scripts/publish_data_share_configs.py:14-20`); run from a `terraform_data` resource whose triggers include file hashes (`lic-data-orchestration/terraform/main.tf:18-31`). The DAG is generated from `data_share_dag_template.py`; it is `<dest>-data-share` (`:56`), `catchup=False` (`:61`), and only instantiated when `DAG_CONFIG[ENVIRONMENT]["enabled"]` (`:185-193`); a missing `DATA_SHARE_JOB_NAME_PREFIX` fails that DAG (`:188-192`).
3. **Composer task per entity.** `plan_chunks` plans window ends (`:100-107`, truncates to `max_chunks`); each `chunk_NNN` task runs `CloudRunExecuteJobOperator` with `deferrable=False` and container env overrides carrying destination, entity, `config_uri` (`<orch bucket>/data_share_configs/<dest>/<entity>/<sha>.yaml`), `config_sha256`, contracts bucket, `run_id`, `data_interval_end`, environment (`:109-153`). Chunks run strictly in order (`:166-175`); optional entity dependencies enforced `done >> plan` (`:179-181`). `@task(retries=0)` (`:109`).
4. **Job start.** `main.py` parses env (missing/invalid -> exit 1, `:117-120`), loads config requiring the SHA to match and checks job identity equals config identity (`:133-143`).
5. **`run_export`** (`DS/src/data_share/runner.py:123-`): (a) arg/config identity check (`:128-131`); (b) non-REST strategy goes through `build_delivery` (no silent REST fallthrough, `:132-135`); (c) REST: execution-budget check against the Job timeout (`:137-147`); (d) read contract from `gs://<contracts bucket>/<contract.path>` with `expected_sha256` (`:163-167`) and `validate_relation` (`:168`); (e) `BigQueryState.resolve_window` (watermark window, `:173-182`) and `start_run` (`:183`); (f) refuse to run if unresolved batch states exist for destination+entity (`assert_no_unarchived_acceptance`, `assert_no_unresolved_indeterminate` when adapter not idempotent, and for async adapters pending/unfinished dispatch/unfinished interval) (`:212-236`); (g) `source_ready` gate then schema check (failure recorded as `required_fields`) (`:240-260`); (h) candidate and unknown-origin counts (`:261-263`); (i) remaining gates via `build_gates(config)`, skipping `destination_ready` when 0 candidates, and building delivery (secret/OAuth) only at `destination_ready` (`:287-299`); (j) 0 candidates -> `finish_no_data` (successful no-op, watermark advances) (`:362-370`); (k) per batch: idempotency `build_batch_key`, skip already-accepted batches on rerun (`:395-421`), then deliver, archive, record (loop body after `:422` NOT read: UNVERIFIED).
6. **Async adapters (Semarchy)** snapshot candidates once, enforce a GCS interval manifest and refuse reruns whose source changed (`:305-360`). Batches already dispatched must be reproduced; otherwise `UnresolvedOutcomeError` (operator reconciliation).
7. **Unresolved batches** (`INDETERMINATE`, `ACCEPTED_UNARCHIVED`, `PENDING`, undispatched ops) block every run for that destination+entity until an operator appends a resolution (`DS/docs/runbooks/data-share.md:34-75`, tool `tools/resolve_indeterminate_batch.py`). Rerunning does not help (`:59-62`).
8. **Evidence.** BigQuery telemetry `data_share_telemetry.{export_runs,export_batch_attempts,export_batch_resolutions}`; GCS archive (manifest, payload, requests, receipts) (`DS/docs/ONBOARDING.md:262-273`).

## 4. How to make the common changes

General order (`DS/docs/ONBOARDING.md:55-72`): **contract -> Resources -> secret version -> orchestration (disabled) -> runtime image if code changed -> enable dev (separate PR) -> prove -> promote**. Contracts first because the Resources plan reads and SHA-checks them (`:69-70`). Agents cannot apply Terraform or run gcloud; produce PRs and tell the owner what to run.

### 4a. Onboard a new destination
1. Check change type (`ONBOARDING.md:33-37`): a new API shape needs an adapter built and tested first (`DS/src/data_share/destinations/`; adapter name goes in `delivery.adapter`).
2. Generate (FAST path, `ONBOARDING.md:74-123`; generator source in `RES/scripts/` NOT read: UNVERIFIED). Stage with `ORCHESTRATION_REPO=... DATA_CONTRACTS_REPO=... RES/scripts/onboard_data_share.sh <dest> [--entity e] [--resources-repo p --environment dev|prd] [--dry-run] [--validate] [--regen-dag]` (`onboard_data_share.sh:13-42`). It writes orchestration configs and contracts only; the HCL entry is pasted by hand (`:38-41`).
3. Contracts PR: `lic-data-contracts/data_share_contracts/<dest>/<entity>/v1.0.0.yaml`; wait for publish (`ONBOARDING.md:164-175`).
4. Resources PR: add the destination to `data_share_definitions` in `RES/dev/data_share_destinations.tf` (example `zoho-egress`, lines 5-30: `delivery_strategy="rest"`, `auto_update_runtime`, `policy_tag_fine_grained_reader_tags`, `publications.<entity>{source_*, publication_relation, contract_path, contract_sha256, excluded_origins}`). Excluded origins must include the destination itself (`DS/src/data_share/config.py:639-652`).
5. Secret: the owner adds a version to `<dest>-data-share-credentials` (`ONBOARDING.md:202-215`); never via Terraform/Git.
6. Orchestration PR with `enabled: false` (`ONBOARDING.md:217-230`): `dags/data_share_configs/<dest>/destination_config.yaml`, `<entity>.yaml`, regenerated DAG (`python scripts/generate_data_share_dags.py --destination <dest>`, `generate_data_share_dags.py:162-165`). Validate with `scripts/validate_data_share_configs.py`.
7. Separate PR enables dev (4d).

### 4b. Add a published view/contract to an existing destination
Same artefacts for one entity: new contract file, new entry under that destination's `publications` map in Resources, new `<entity>.yaml` in orchestration, regenerate DAG (`ONBOARDING.md:35`). Precedent: four `mdm` entities (credit-rating-agency, rating-scale, fund, reinsurance-treaty) beside `zoho-egress/contacts` (`lic-data-contracts/data_share_contracts/`); the `mdm` Resources entries are in the IN FLIGHT checkout (section 0).

### 4c. Change a contract (SHA-256 pin)
Published versions are immutable (`ONBOARDING.md:173-175`). Publish a **new** version file (e.g. `v1.1.0.yaml`; the major version is derived from the path and checked by Resources and runtime: `RES/data_share_resources.tf:543-587`, `DS/src/data_share/config.py:691-700`), compute its SHA-256, and update **every** pin: `contract_path` + `contract_sha256` in the Resources entry, and the contract path/SHA in the orchestration entity YAML (the entity config is re-published at a new content-addressed URI, `publish_data_share_configs.py:14-20`, then the DAG regenerated). Order: contract publish -> Resources apply -> orchestration. Runtime refuses on SHA mismatch (`runner.py:164-167`). The watermark is keyed by contract major version (`runner.py:176-180`): what a major bump does to the window is UNVERIFIED (read `state/bigquery_state.py`).

### 4d. Enable / disable a share
Enablement is orchestration only: `<env>.enabled` in `destination_config.yaml` plus `enabled` per entity (`lic-data-orchestration/dags/data_share_configs/README.md:50-111`); a disabled env instantiates no DAG (`data_share_dag_template.py:185-186`). Regenerate the DAG and commit both files (`ONBOARDING.md:244-255`); the DAG starts paused on first discovery. There is no Terraform activation file in code (section 10). Disabling leaves Job, view and secret in place; what removing a `data_share_definitions` entry destroys is UNVERIFIED and needs owner review.

### 4e. Promote dev -> prd
Repeat the full order for prd (`ONBOARDING.md:281-287`): contract, `RES/prd/data_share_destinations.tf` entry (today only an `mdm` foundation with `delivery_strategy=null`: `RES/prd/data_share_destinations.tf:4-11`), prd secret version, prd runtime image via the manual deploy trigger (prod never auto-deploys: `ONBOARDING.md:239`, `DS/terraform/variables.tf:76-90`), then orchestration prd `enabled`. Prod config validation refuses adapters that are not `production_ready` (`DS/src/data_share/config.py:598-604`); conformance adapters (Zoho) must not be promoted (`ONBOARDING.md:39-41,283-284`). Whether contracts need a separate prd publish is UNVERIFIED.

## 5. Config keys and contracts

| Key / file | Where set | Validated/consumed at |
|---|---|---|
| `data_share_definitions.<dest>.{delivery_strategy,auto_update_runtime,task_timeout_seconds,policy_tag_fine_grained_reader_tags,publications}` | `RES/{dev,prd}/data_share_destinations.tf` | `RES/variables.tf:262-456`; Job only when `delivery_strategy=="rest"` (`modules/data_share_destination/main.tf:158-159`) |
| `publications.<e>.{source_layer,source_project_id,source_dataset_id,source_table_id,publication_relation,contract_path,contract_sha256,excluded_origins}` | same | `RES/variables.tf:291-300`; preconditions `RES/data_share_resources.tf:543-587` |
| `<dest>/destination_config.yaml` (`<env>.enabled`, schedule, etc.) | orchestration | generator `generate_data_share_dags.py:75-143`; template `DAG_CONFIG[ENVIRONMENT]` (`:59,186`) |
| `<dest>/<entity>.yaml` (endpoint, secret, source, contract, delivery, batching, limits, archive, telemetry) | orchestration | `DS/src/data_share/config.py:499-700` (section 1) |
| Contract YAML fields | contracts repo | `lic-data-contracts/src/data_share_contract_validation.py:46-125`; runtime `DS/src/data_share/contracts/validator.py:101-217` |
| Job env (8 required, `RUNTIME_IMAGE_*`, `DATA_SHARE_EXECUTION_TIMEOUT_SECONDS`) | DAG overrides / deployer / Resources | `main.py:30-78` |
| `runtime_deploy_mode` (`automatic`/`disabled`, default `disabled`; `automatic` only in dev), `runtime_drift_check_enabled` (default false) | `DS/terraform/variables.tf:76-95` | `DS/terraform/cloudbuild.tf` |
| `data_share_deployment_query_enabled` | Resources vars | `RES/data_share_deployment_evidence.tf:177` |

## 6. Environments, branches and deploy path

| Piece | Trigger / branch | Evidence |
|---|---|---|
| DSH runtime Terraform (`DS/terraform/`) | prd: `main`; dev: `release/.*`; state buckets `lic-{prd,dev}-dmt-dp-dsh-state`, prefix `data-share-pattern`; runs as the `lic-prd-bootstrap-0` SA | `lic-cicd-pipelines/main.tf:1500-1578` |
| Env vars passed | only `TF_VAR_{data_share_project_id,environment,cloudbuild_connection_id,cloudbuild_repository_id,branch_name}` | `lic-cicd-pipelines/main.tf:1527-1533,1567-1573`. A grep of all of `lic-cicd-pipelines` for `runtime_deploy`, `auto_update` and `drift` found only README/unrelated hits, so **the variable defaults apply**: `runtime_deploy_mode=disabled`, drift check false (`DS/terraform/variables.tf:76-95`). Auto-update of Jobs is OFF in both envs per this code. (Could still be set in a tfvars file or console inside `DS`; not searched: UNVERIFIED.) |
| Runtime image build | DSH-local Cloud Build trigger `<env>-data-share-runtime-image-build` -> `cloudbuild.yaml` | `DS/terraform/cloudbuild.tf:30-67` |
| Prod image deploy | manual trigger `cloudbuild-deploy.yaml` (`deploy_runtime`/`rollback_runtime`, needs `_SOURCE_BUILD_ID`) | `07.2` doc; tools `DS/tools/deploy_runtime.py` |
| Drift | `cloudbuild-drift.yaml` -> `tools.check_runtime_drift`; trigger optional | `DS/terraform/cloudbuild.tf:109-138` |
| Resources | dev/prd files applied by the Resources pipeline | doc claim only (`07.2:49-54`); not located in `lic-cicd-pipelines`: UNVERIFIED |
| Contracts, orchestration | `release/1.2` checkouts; contracts publish via `lic-data-contracts/terraform/main.tf:47-68`; orchestration publishes configs via `terraform/main.tf:3-31` | |

## 7. IAM, service accounts, secrets (locations only)

- Per-destination runtime SA `<dest>-dsh-cr-sa` (`RES/modules/data_share_destination/locals.tf:9`); gets access to its own secret only (`DS/docs/runbooks/data-share.md:241-243`) and reads only its authorized `share_<dest>` view, no direct DWH access (`ONBOARDING.md:194-195`).
- Build SA `data-share-cb-sa` (`RES/data_share_resources.tf:18-33`); the image-Cloud-Build SA `data_share_image_cloudbuild` holds ledger-writer, deployment-lock and runtime-deployer custom roles (`RES/data_share_deployment_evidence.tf:94-171`).
- Credential: Secret Manager `<dest>-data-share-credentials` in the DSH project; shell by Terraform, version added by a person (`ONBOARDING.md:202-215`). Config holds only the resource name, validated at `DS/src/data_share/config.py:580`. Egress credentials stay separate from ingestion credentials (`ONBOARDING.md:214-215`).
- DSH projects: `validate_project_factory.py:121-162,254-297` requires `gcp-sso-dmt-admins` roles, IAM bindings for the `rw/ro/ahcdq` automation accounts (`roles/run.admin`, `secretmanager.secretAccessor`, `artifactregistry.writer`, `bigquery.user`, ...) and those three automation SAs. Budget names `lic-{dev,prd}-dmt-dp-data-share-bud` (`dev-dmt-dp-dsh.yaml:117`, `prd-dmt-dp-dsh.yaml:115`). Individual SA emails not read: UNVERIFIED.

## 8. Invariants and traps

1. **Do not trust the registration sections of `DOCS/DATA_SHARE_PATTERN.md`**: wrong vocabulary (section 10). Code: `data_share_definitions`.
2. **Contracts before Resources**; a plan against an unpublished or different-bytes contract fails (`ONBOARDING.md:69-70`; `RES/data_share_resources.tf:318-323`).
3. **Never edit a published contract version** or re-publish different bytes under one path (`ONBOARDING.md:173-175`).
4. **Pins must agree in three places** (contract bytes, Resources `contract_sha256`, orchestration entity); runtime loads by expected SHA (`runner.py:164-167`).
5. **Loop prevention**: `excluded_origins` must include the destination; the view excludes them case-insensitively but keeps NULL origins (`RES/data_share_resources.tf:506-517`; config `:639-652`). Origin column must be non-nullable (`:543-587`).
6. **DWH-only source**; publication dataset must be `share_<dest>` in the same project as telemetry (`config.py:654-663`).
7. **Never hand-edit generated DAGs**; regenerate (`dags/data_share_configs/README.md:50-111`). Enable in a separate PR from creation (`ONBOARDING.md:244`).
8. **Unresolved batches block every run for the destination+entity**; rerun does nothing, resolve with the tool (`runbook:34-62`). Async adapters: rerun the earlier interval with its original `data_interval_end`, do not trigger a fresh window (`runbook:47-52`).
9. **No retries**: Job `max_retries=0` (`main.tf:190`), Airflow `retries=0` (`template:109`). Do not add retries; an `INDETERMINATE` mutation may have committed.
10. **Job image is ignored by Terraform after create** (`main.tf:244-246`); change it only through the deployer (`07.2`).
11. **TODO_ sentinels rejected** in deployable config (`config.py:471-496`); `--allow-todo` is for non-deployable drafts and incompatible with `--resources-repo` (`onboard_data_share.sh:24-25`).
12. `bulk` delivery refused (`config.py:553-557`); only `rest` gets a Job (`main.tf:158-159`). Native BigQuery share does not invoke the Job (`ARCHITECTURE.md:64-66`).
13. Zero rows is a success and advances the watermark (`runner.py:362-370`); not a failure.
14. First apply that adds a custom IAM role may fail once with "Role ... does not exist in the resource's hierarchy"; rerun unchanged (`ONBOARDING.md:197-200`).
15. Do not treat the in-flight Resources checkout as deployed state (section 0).

## 9. Tests and local validation

- `DS/tests/` (about 47 files): config (`unit/test_config.py`), gates, runner, main, idempotency, window/state, archive (create-only), delivery REST/factory, Zoho adapter (`unit/`, `contract/`, `integration/test_zoho_books_http.py`), Semarchy (`unit/test_semarchy_*.py`, `contract/test_semarchy_adapter.py`), runtime deployment (`unit/test_runtime_deployment_*.py`, `contract/test_cloudbuild_runtime_deployment.py`), reference examples, resolution tool.
- Orchestration: `scripts/validate_data_share_configs.py`; `onboard_data_share.sh --validate/--regen-dag` (`:26-27`). Contracts: `lic-data-contracts/src/data_share_contract_validation.py`. Project factory: `scripts/validate_project_factory.py`.
- Exact test commands (Makefile/pyproject) NOT read: UNVERIFIED. Test contents not read.
- Live proof checklist: `ONBOARDING.md:257-279`.

## 10. In-flight work and doc/code contradictions

- **IN FLIGHT:** `RES` on `feature/semarchy-data-load-tests` (3 uncommitted files, unidentified); `DS` has 1 uncommitted file. Semarchy/mdm entries and tools (`semarchy_tieout.py`, `capture_semarchy_load_evidence.py`) may be ahead of deployed state.
- **Known mismatch:** `DOCS/DATA_SHARE_PATTERN.md:63-153` describes a `data_share_destinations` list, `data_share_activation` auto-tfvars and `data_share_publications`. The code uses the single `data_share_definitions` map (`RES/variables.tf:262`, `RES/dev/data_share_destinations.tf:4`), and the file header says orchestration owns whether a destination can run (`RES/dev/data_share_destinations.tf:1-2`). I did not re-grep Resources for `data_share_activation` this session beyond the files read: UNVERIFIED that it appears nowhere. Trust code.
- `DS/docs/confluence/07.2:149-159` switch table dated 2026-10-07; code defaults are `disabled`/`false` and cicd passes no override (section 6). `cloudbuild-drift.yaml` default project is dev, `cloudbuild-deploy.yaml` default is prd (section 1).
- `ONBOARDING.md:224` names `dags/<destination>_data_share.py`; the template builds `dag_id=<dest>-data-share` (`:56`). Actual generated file name not verified: UNVERIFIED.

## 11. Stale or wrong claims in lic-cursor-rules

Grep of `lic-cursor-rules` (branch `feature/lic-engineering-context`, last commit 2026-09-03) for "data share":
- `domains/data-platform/reference/platform-map.md:69` and `domains/data-platform/registries/repos.yaml:166` say `dsh` is "reserved; `data_share_resources.tf` is currently empty". **Wrong now**: the file holds telemetry dataset, views and IAM (`RES/data_share_resources.tf:18-33,76-226,506-604`). Same text is copied under `generated/{claude,codex,cursor}/.../platform-map.md`.
- No skill there describes the egress Job, `data_share_definitions`, contracts or the Composer DAG. Other hits (`shaping-doc` skill, `application-access.md:82` on `credeq_data_share_*` tables) are unrelated mentions, not read further.

## 12. Open questions (UNVERIFIED)

1. `run_export` after `runner.py:422` (deliver, archive, reconcile, watermark) and the gate and adapter source: read `DS/src/data_share/{runner.py,gates/*,delivery/rest.py,destinations/*}`.
2. FAST generator source and manifest format in `RES/scripts/`.
3. Which pipeline applies Resources dev/prd and on what branch.
4. Effect of a contract major bump on watermark/window (`state/bigquery_state.py`).
5. What `auto_update_runtime=true` does while `runtime_deploy_mode=disabled`.
6. Semarchy adapter source and per-adapter `production_ready` flags.
7. Per-env contract bucket/path, SA emails, Airflow pool name and schedule values.
8. What removing a destination from `data_share_definitions` destroys.
9. Identity of the uncommitted files in `RES` and `DS`.
10. Whether `data_share_activation` / `data_share_publications` exist anywhere in Resources code.
