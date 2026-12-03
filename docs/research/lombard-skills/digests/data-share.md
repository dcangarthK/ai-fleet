# Digest: Lombard Data Share (egress) pattern, as built

Evidence digest for an agent skill. Citations are `repo/path:line`. `DS/` = `gcp-data-platform/lic-data-share-pattern`, `RES/` = `lic-data-platform-resources`, `DOCS/` = `/Users/duncansynthesis.co.za/lombard/docs`. Anything not confirmed is marked UNVERIFIED.

## 0. Provenance and limits

- **STOPPED AT TIME CAP: PARTIAL DIGEST.** Only sections 0 and 1 hold content; sections 2-12 are pending. Raw findings are in section 1.
- Read: `DS/README.md`, `DS/docs/ARCHITECTURE.md`, `DS/docs/ONBOARDING.md`, `DS/docs/confluence/07.2-delivery-release-and-branching.md`, `DS/src/data_share/config.py`, `DS/src/data_share/contracts/validator.py`, `DS/cloudbuild*.yaml`, `DS/terraform/{cloudbuild,variables}.tf`, `DOCS/DATA_SHARE_PATTERN.md`, `DOCS/DATA_SHARE_RESOURCES_BUILD_CHECKLIST.md`, `RES/data_share_resources.tf`, `RES/modules/data_share_destination/{main,locals}.tf`, `RES/variables.tf:262-469`, `RES/{dev,prd}/data_share_destinations.tf`, `lic-cicd-pipelines/main.tf:1499-1578`, `lic-data-contracts/{src/data_share_contract_validation.py,data_share_contracts/README.md}`, `lic-data-orchestration/dags/data_share_configs/{README.md,zoho-egress/contacts.yaml}`.
- NOT read: `DS/src` runner/gates/delivery/destinations, `DS/tools/runtime_deployment/*` (drift), `DS/docs/runbooks/data-share.md`, `RES/data_share_deployment_evidence.tf`, `RES/scripts/*` (FAST generator, `onboard_data_share.sh`), orchestration generator/publisher/validator scripts, contracts publisher, project-factory DSH yamls, lic-cursor-rules (section 11).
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

(pending)

## 3. How it works end to end

(pending)

## 4. How to make the common changes

(pending)

## 5. Config keys and contracts

(pending)

## 6. Environments, branches and deploy path

(pending)

## 7. IAM, service accounts, secrets

(pending)

## 8. Invariants and traps

(pending)

## 9. Tests and local validation

(pending)

## 10. In-flight work and doc/code contradictions

(pending)

## 11. Stale or wrong claims in lic-cursor-rules

(pending)

## 12. Open questions (UNVERIFIED)

(pending)
