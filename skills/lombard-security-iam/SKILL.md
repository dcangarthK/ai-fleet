---
id: lombard-security-iam
name: lombard-security-iam
version: 1
description: Use when a Lombard task involves IAM, service accounts, secrets, policy tags, BigQuery consumer access, CI deployment identities, or network controls.
agents: [claude, codex, opencode]
risk: prompt-only
---
# Lombard security and IAM

Use this for Terraform-declared security in `lic-data-platform-project-factory`, `lic-data-platform-resources`, and `lic-cicd-pipelines`. All paths are relative to `~/lombard`.
PF facts are from clean `main` at `d724799`; R facts are IN FLIGHT from `feature/semarchy-data-load-tests` with three dirty files. Verify R against `main` before relying on it. See `references/evidence.md` section 0.
Short names: `PF` = `lic-data-platform-project-factory`, `R` = `lic-data-platform-resources`, `CI` = `lic-cicd-pipelines`, `CR` = `lic-cursor-rules` (`CR/...` = `CR/domains/data-platform/reference/`).

## Stop rules

The `lombard-guard` rules apply (no commit, no push, no secrets, no apply).

- Do not hand-edit `service-accounts.json` or project JSON outputs; PF writes them to the GCS outputs bucket. `PF/gcs-outputs.tf:103-108,144-149`
- Do not add standalone per-source `google_project_iam_member` resources; source modules and source loops own that IAM. `R/source_infrastructure.tf:43-151,190-260`
- Do not add a `*_iam_member` for a role a module `iam` map owns on that resource; the `iam` map is authoritative for the role. `R/data_warehouse_resources.tf:163-164`
- Do not rename consumer keys, reorder grant lists, or convert consumer grants to `google_bigquery_dataset_access`; prove a no-gap migration before moving an IAM resource. `R/bigquery_table_consumer_iam.tf:36,55`; `R/data_warehouse_resources.tf:142`; `R/data_share_resources.tf:591`
- Do not put credential values or source-secret versions in Terraform. `R/modules/raw_source/main.tf:84-97`; `R/modules/api_source/main.tf:92-127`

## Where things are

| Thing | Path | What it is for |
| --- | --- | --- |
| Project IAM and automation SAs | `PF/data/projects/{dev,prod}/*.yaml` | Project principals, short SA roles, automation SAs, buckets, and Shared VPC config. `PF/data/projects/dev/dev-dmt-dp-dil.yaml:247-345,354-370` |
| PF module calls and deployment principals | `PF/dev.tf`, `PF/prd.tf` | Project-factory configuration. `PF/dev.tf:21-23`; `PF/prd.tf:21-23` |
| PF hard-coded SAs and roles | `PF/db_ingestion_sa.tf`, `PF/db_ingestion_sa_iam.tf` | Short-named SAs and a separate hard-coded role map. `PF/db_ingestion_sa.tf:17-53,68-73`; `PF/db_ingestion_sa_iam.tf:12-41,55-60` |
| Published identity outputs | `PF/gcs-outputs.tf` | Writes service-account and project JSON outputs. `PF/gcs-outputs.tf:103-108,144-149` |
| Resource IAM principal map | `R/main.tf` | Member strings and Shared VPC bindings. `R/main.tf:46-102,167` |
| Source IAM | `R/source_infrastructure.tf`, `R/modules/{raw_source,api_source}/` | Per-source SAs, source IAM, secret containers. `R/source_infrastructure.tf:43-151,190-260`; `R/modules/raw_source/main.tf:33-96`; `R/modules/api_source/main.tf:53-127` |
| Consumer grants | `R/bigquery_table_consumer_iam.tf`, `R/{dev,prd}/external_bigquery_consumers.tf` | External consumer map and additive table, dataset, and jobUser grants. `R/bigquery_table_consumer_iam.tf:75-97`; `R/dev/external_bigquery_consumers.tf:393-424` |
| Governance | `R/data_governance_resources.tf`, `R/variables.tf` | Policy tags, masking, readers, salt secret, and validations. `R/variables.tf:482-495`; `R/data_governance_resources.tf:35-125` |
| DWH IAM | `R/data_warehouse_resources.tf` | Composer and dbt IAM, authorized materialized views. `R/data_warehouse_resources.tf:15-242` |
| Deploy pipelines | `CI/main.tf` | Cloud Build pipeline definitions and apply identities. `CI/main.tf:1128-1206` |

## How it runs end to end

1. Declare project principals, automation SAs, and role-to-SA mappings in PF YAML. `PF/data/projects/dev/dev-dmt-dp-dil.yaml:247-345,354-370`
2. PF creates hard-coded short-named SAs separately and publishes all SA emails as JSON keyed by project and SA name. `PF/db_ingestion_sa.tf:17-53,68-73`; `PF/db_ingestion_sa_iam.tf:12-41,55-60`; `PF/gcs-outputs.tf:103-108,144-149`
3. R reads the JSON outputs and turns the selected identities into IAM member strings. `R/dev/main.tf:109-155`; `R/main.tf:46-102`
4. R source maps create JDBC or API source SAs, secret containers, project IAM, and Composer impersonation grants. `R/dev/main.tf:248-268`; `R/source_infrastructure.tf:43-151,190-260`; `R/modules/raw_source/main.tf:33-96`; `R/modules/api_source/main.tf:53-127`
5. Declare tags once; masking policies, consumer defaults, and masked-reader bindings derive from the tag map. `R/variables.tf:482-495`; `R/data_governance_resources.tf:35-125`
6. Expand `local.external_bq_consumers`, merge tfvars overrides, and create additive table, dataset, and DWH jobUser grants. `R/bigquery_table_consumer_iam.tf:75-97`; `R/dev/external_bigquery_consumers.tf:424`
7. Merge to `main`; the Cloud Build resources pipelines apply the `dev/` and `prd/` directory roots. `CI/main.tf:1154-1206`; `CR/.../repository-and-branching.md:62-70`

## Common changes

1. Add an external consumer: edit `R/dev/external_bigquery_consumers.tf`, then `R/prd/external_bigquery_consumers.tf` only after dev verification; read `R/guides/EXTERNAL_BIGQUERY_CONSUMERS.md` and check the expanded consumer contract. `R/dev/external_bigquery_consumers.tf:15,267,393-424`; `R/guides/EXTERNAL_BIGQUERY_CONSUMERS.md:75-84`
2. Add a policy tag: edit `R/variables.tf`, then tag columns in the dbt or contract layer, which is UNVERIFIED; check tag-name and access validation. `R/variables.tf:482-502,592-594`; `R/data_governance_resources.tf:59-125`
3. Add a source SA: edit `R/dev/main.tf` source maps; check the applicable source module and source-IAM loops create the identities, secret container, and roles. `R/dev/main.tf:248-268`; `R/source_infrastructure.tf:43-151,190-260`
4. Rotate a source secret: make no Terraform edit; add a Secret Manager version out of band and confirm the container readers. `R/modules/raw_source/main.tf:84-97`; `R/modules/api_source/main.tf:92-127`; `CR/.../identity-iam-and-secrets.md:54-60`
5. Grant a human group dataset read: edit the consumer map with a `group:` principal, dataset-level dataViewer, and DWH jobUser; check it does not use an authoritative module `iam` map. `R/dev/external_bigquery_consumers.tf:268-275`; `R/bigquery_table_consumer_iam.tf:75-97`; `R/data_warehouse_resources.tf:163-164`

Read `references/changes.md` before any of these changes for numbered, cited edit order and checks.

## Traps

- R facts are IN FLIGHT; verify R against `main`, including `silver_mdm` consumer state, before copying code or line references. `R/dev/external_bigquery_consumers.tf:276-283`
- Consumer keys and grant-list indexes are Terraform addresses; renaming or reordering can remove access or collide with an existing binding. `R/bigquery_table_consumer_iam.tf:36-37,55-56`
- The dev key `finance_si_data_studio_read ` has a trailing space; preserve it. `R/dev/external_bigquery_consumers.tf:327`
- A bare SA email becomes `serviceAccount:`; an empty consumer email skips the consumer. `R/bigquery_table_consumer_iam.tf:20-28`
- `roles/bigquery.jobUser` is DWH-project-level, while consumer dataViewer is table or dataset level, never project level. `R/bigquery_table_consumer_iam.tf:75-97`
- A table grant does not make a dataset browsable; add dataset-level metadataViewer when that is required. `R/dev/external_bigquery_consumers.tf:352-357`
- Policy-tag IAM replaces its role member list; console additions disappear on apply. `R/data_governance_resources.tf:83-84`
- Fine-grained and masked reads require separate policy-tag or data-policy access in addition to table data access. `R/data_governance_resources.tf:32,65-69,87-92,466`
- Per-source IAM belongs in R, not PF. `CR/.../repository-and-branching.md:43-44`
- PF short-named SA roles are a hard-coded map that must match YAML IAM. `PF/db_ingestion_sa_iam.tf:12-41,55-60`
- A new source secret is empty until someone adds a version; ordinary rotations add a version without Terraform. `R/modules/raw_source/main.tf:84-97`; `R/modules/api_source/main.tf:92-127`
- Duplicate consumer keys for the same member share one jobUser binding. `R/bigquery_table_consumer_iam.tf:68-72`
- Both resources pipelines deploy on each merge to `main`; stage with a dev-only change, then a separate prd PR. `CR/.../repository-and-branching.md:62-70`
- Do not infer private IP, on-prem firewall, VPN, Interconnect, VPC Service Controls, or NAT purpose; they are UNVERIFIED. `R/main.tf:137`; `R/ingestion_resources.tf:52-96`; `R/scripts/README.md:672`

## Not known

- UNVERIFIED: the roles and impersonation relationship among `lic-prd-bootstrap-0`, `lic-dev-resman-pf-0`, and `lic-prd-resman-dppf-0`. Read the organization/bootstrap stages before changing pipeline identity access. `CI/main.tf:1128-1206`; `R/dev/main.tf:25,274`; `PF/prd.tf:51`
- UNVERIFIED: whether R `main` matches the IN FLIGHT checkout for `silver_mdm`, `ext_semarchy`, or any consumer map. Check R `main` and its working tree first. `R/dev/external_bigquery_consumers.tf:276-283`
- UNVERIFIED: module `iam` semantics because `lic-modules` source was not on disk; confirm module source before treating a new module map as authoritative. `R/data_warehouse_resources.tf:163-165`
- UNVERIFIED: active production consumers and whether the trailing-space key exists in prd. Read `R/prd/external_bigquery_consumers.tf` before a prd change. `R/prd/external_bigquery_consumers.tf:125-166`
- UNVERIFIED: who holds `DPSecretManagerCustomRole`; inspect its bindings before relying on it. `PF/custom_roles.tf`
- UNVERIFIED: private networking, on-prem firewall, VPN, Interconnect, and VPC Service Controls; inspect the network repo and pipeline target before changing network controls. `CI/main.tf:163`
- Code contradicts or exceeds CR documentation: API secret access includes the Composer SA, not only `cr-sa`; trust code. `CR/.../identity-iam-and-secrets.md:22`; `R/modules/api_source/main.tf:98-127`
- Code contradicts the PF role-file comment: its roles are hard-coded rather than sourced from YAML; inspect both maps when changing a short-named SA. `PF/db_ingestion_sa_iam.tf:12-41,55-60`

## References

- `references/evidence.md`: Read the section named for the change to recover the full digest and every cited detail.
- `references/changes.md`: Read before a consumer, tag, source-SA, secret-rotation, or human-group access change for exact edit order and checks.
