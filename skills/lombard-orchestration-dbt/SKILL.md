---
id: lombard-orchestration-dbt
name: lombard-orchestration-dbt
version: 1
description: Use when a Lombard task involves Composer or Airflow DAGs, ingestion configs or contracts, Data Share orchestration, or dbt models in lic-data-orchestration, lic-data-contracts, or lic-data-dbt.
agents: [claude, codex, opencode]
risk: prompt-only
---
# Lombard orchestration, contracts, and dbt

Use this for Composer ingestion DAGs, ingestion contracts, Data Share orchestration, and dbt. Paths below are relative to `~/lombard`.
The evidence is from ORCH `release/1.2` at `eec50fe`, clean, last commit 2026-12-03; CON `release/1.2` at `2081e95`, clean; DBT `main` at `d17e45f`, stale from 2025-10-16. Branch names may actually have an `lic-` prefix: UNVERIFIED.
ORCH is `gcp-data-platform/lic-data-orchestration`, CON is `gcp-data-platform/lic-data-contracts`, and DBT is `gcp-data-platform/lic-data-dbt`. DBT facts are stale; check its checkout before relying on them. `ORCH/README.md:3`

## Stop rules

The `lombard-guard` rules apply (no commit, no push, no secrets, no apply).

- Do not hand-edit generated ingestion or Data Share DAGs. Edit the YAML, validate it, regenerate the DAG, and include the regenerated file. `ORCH/scripts/generate_jdbc_source_ingestion_dags.py:118`; `ORCH/README.md:56-57`
- Do not bypass the config validators. A malformed JDBC table YAML is logged and skipped at DAG parse, rather than failing the DAG parse. `ORCH/dags/utils/ingestion_config.py:124-125`
- Do not move or rename JDBC table YAML files unless the source schema and source table should change: the parent directory is the schema and the file stem is the table name. `ORCH/dags/utils/ingestion_config.py:92-115`
- Do not edit a published Data Share contract version. Add a new semantic-versioned file instead. `CON/data_share_contracts/README.md:10-12`
- Do not delete a contract version while an ORCH table can still pin it. Contract publishing removes unmatched destination objects. `CON/terraform/main.tf:7-18`
- Do not put JDBC contract-generation credentials in files. They are shell environment variables `DATACONTRACT_SQLSERVER_USERNAME/PASSWORD`. `CON/README.md:52-61`

## Where things are

| Thing | Path | What it is for |
|---|---|---|
| JDBC source and table config | `gcp-data-platform/lic-data-orchestration/dags/ingestion_configs/<source>/` | `source_config.yaml` plus `<schema>/<table>.yaml`. `ORCH/dags/ingestion_configs/README.md:5-24` |
| API source and resource config | `gcp-data-platform/lic-data-orchestration/dags/api_ingestion_configs/<source>/` | `source_config.yaml` plus resource YAML. `ORCH/dags/api_ingestion_configs/README.md:30-37` |
| Generated and hand-written DAGs | `gcp-data-platform/lic-data-orchestration/dags/` | Generated source DAGs and hand-written operations/dbt DAGs. `ORCH/README.md:3` |
| Generators and validators | `gcp-data-platform/lic-data-orchestration/scripts/` | Generate and validate JDBC, API, and Data Share DAG configuration. `ORCH/scripts/README.md:50-53` |
| JDBC and API contracts | `gcp-data-platform/lic-data-contracts/data_contracts/`, `api_data_contracts/` | Contracts consumed by ingestion. `CON/README.md:3,11` |
| Data Share contracts | `gcp-data-platform/lic-data-contracts/data_share_contracts/<destination>/<entity>/` | Immutable semantic-versioned outbound contracts. `CON/data_share_contracts/README.md:3-21` |
| dbt models and sources | `gcp-data-platform/lic-data-dbt/models/`, `sources/` | Silver/gold models and bronze source definitions. `DBT/dbt_project.yml:13,37-51` |
| dbt trigger DAGs | `gcp-data-platform/lic-data-orchestration/dags/dbt_cloud_job_runner.py`, `dags/dbt_cloud_targeted_model_build.py` | Scheduled Dataset trigger and manual targeted build. `ORCH/dags/dbt_cloud_job_runner.py:17-48`; `ORCH/dags/dbt_cloud_targeted_model_build.py:18-23` |

## How it runs end to end

1. Define JDBC source/table YAML or API source/resource YAML. JDBC generation scans `source_config.yaml`; API resource discovery uses recursive YAML paths excluding `source_config.yaml`. `ORCH/scripts/generate_jdbc_source_ingestion_dags.py:44-64`; `ORCH/dags/utils/ingestion_config.py:186-191`
2. Run the matching validator, then generator. JDBC renders `jdbc_ingestion_dag_template.py`; API renders `api_ingestion_dag_template.py`. `ORCH/scripts/generate_jdbc_source_ingestion_dags.py:86-119`; `ORCH/scripts/generate_api_source_ingestion_dags.py:120-125,153-181`
3. Composer parses the generated DAG. JDBC starts a Dataproc extraction branch and loads GCS data to bronze BigQuery; API starts mapped Cloud Run jobs and loads to bronze BigQuery. `ORCH/scripts/templates/jdbc_ingestion_dag_template.py:180-343`; `ORCH/scripts/templates/api_ingestion_dag_template.py:155-517`
4. The last ingestion task emits an Airflow Dataset. `dbt_cloud_job_runner` waits for all configured upstream datasets and runs a dbt Cloud job. `ORCH/scripts/templates/jdbc_ingestion_dag_template.py:157-171`; `ORCH/dags/dbt_cloud_job_runner.py:17-48`
5. Deploy mirrors the entire ORCH `dags/` tree to Composer and deletes bucket objects not present in git. `ORCH/terraform/main.tf:9-15,36-58`

## Common changes

Read `references/evidence.md` section 4 before changing one of these.

| Change | Edit in order | Check |
|---|---|---|
| Add JDBC table | 1. `CON/data_contracts/<source>/<schema>/<Table>_v<ver>.yaml`; 2. `ORCH/dags/ingestion_configs/<source>/<schema>/<table>.yaml` with `data_contract_version`. `CON/README.md:73-91`; `ORCH/dags/ingestion_configs/README.md:82` | Run `python scripts/validate_ingestion_configs.py` from ORCH. The table is discovered at parse time; regenerate if needed. `ORCH/dags/utils/ingestion_config.py:92-115` |
| Add API resource | 1. `CON/api_data_contracts/<source>/<resource>.yaml`; 2. `ORCH/dags/api_ingestion_configs/<source>/<resource>.yaml`. `CON/README.md:3,11`; `ORCH/dags/utils/ingestion_config.py:186-191` | Run `python scripts/validate_api_ingestion_configs.py`. `ORCH/scripts/README.md:50-53` |
| Add JDBC source DAG | 1. `ORCH/dags/ingestion_configs/<source>/source_config.yaml`; 2. table YAMLs; 3. regenerated `ORCH/dags/<source>_ingestion.py`. `ORCH/scripts/validate_ingestion_configs.py:514,533-544`; `ORCH/scripts/generate_jdbc_source_ingestion_dags.py:75-79,118-119` | Run `python scripts/generate_jdbc_source_ingestion_dags.py --config_file <path>`. Confirm the bronze-dataset Variable outside the repo. `ORCH/dags/utils/constants.py:18` |
| Add API source DAG or change run gate | 1. `ORCH/dags/api_ingestion_configs/<source>/source_config.yaml`; 2. regenerated `ORCH/dags/<source>_api_ingestion.py`. `ORCH/dags/api_ingestion_configs/README.md:30-37`; `ORCH/scripts/generate_api_source_ingestion_dags.py:120-125` | Run `python scripts/generate_api_source_ingestion_dags.py --config_file <path>`; for run gate, run `tests/dags/test_run_gate.py` and `tests/scripts/test_generate_api_source_dag_run_gate.py`. `ORCH/scripts/generate_api_source_ingestion_dags.py:142-145` |
| Version JDBC or Data Share contract | JDBC: 1. add `CON/data_contracts/<source>/<schema>/<Table>_v<new>.yaml`; 2. change `data_contract_version` in the ORCH table YAML. Data Share: 1. add `CON/data_share_contracts/<destination>/<entity>/v<semver>.yaml`; 2. edit `ORCH/dags/data_share_configs/<destination>/<entity>.yaml`. `ORCH/dags/utils/data_contract_utils.py:26-33`; `CON/data_share_contracts/README.md:10-12` | JDBC: do not rely on automated breaking-change detection; it is a TODO. Data Share: validate then generate the DAG; publish contracts first is UNVERIFIED. `CON/README.md:184-197`; `ORCH/README.md:56-57` |
| Add dbt model | Add silver `<name>.sql` and YAML with `data_tests` and `policy_tags`, or gold `<name>_v1.sql` and YAML with `latest_version` and enforced contract. Add bronze source YAML if needed. `DBT/dbt_project.yml:13,37-51`; `DBT/models/gold/marshall_surety/fact__exposure_daily.yml:2-16` | Run in dbt Cloud. If its ingestion should trigger dbt, add the source to `UPSTREAM_SOURCES`. `ORCH/dags/dbt_cloud_job_runner.py:17` |

## Traps

- Generated DAG edits are overwritten by generation. `ORCH/scripts/generate_jdbc_source_ingestion_dags.py:118`
- A `data_contract_version` typo becomes a missing contract at runtime; no cross-repo CI check was found: UNVERIFIED. `ORCH/dags/utils/data_contract_utils.py:26-33`
- A new API source also needs the Cloud Run job map and bronze dataset map Airflow Variables. `ORCH/dags/utils/cloud_run_utils.py:25-33`; `ORCH/dags/utils/constants.py:67`
- Enabling API run gate in only one environment changes the generated DAG because it renders when either environment enables it. `ORCH/scripts/generate_api_source_ingestion_dags.py:142-145`
- `dbt_cloud_job_runner` blocks until every `UPSTREAM_SOURCES` Dataset arrives. `ORCH/dags/dbt_cloud_job_runner.py:17-32`
- `DBT_DEPLOYMENT_JOB_ID` is imported but commented out in constants; check Composer import errors before relying on dbt triggering. `ORCH/dags/utils/constants.py:41`; `ORCH/dags/dbt_cloud_job_runner.py:8`; `ORCH/dags/dbt_cloud_targeted_model_build.py:8`
- Do not trust a green `datacontract lint` alone: exit code 1 is accepted. `poetry run test-contracts <source>` reaches live SQL Server and needs credentials/network; do not run it from an agent. `CON/.trunk/trunk.yaml:50-51`; `CON/README.md:97-173`
- Remove `database:` from a generated dbt bronze-source YAML; the database is dynamic. `DBT/README.md:23-33`

## Not known

- DBT is a stale 2025-10 checkout. Check its current branch, revision, models, dbt Cloud definitions, and profiles before changing dbt. `DBT/dbt_project.yml:56-58`
- Branch-to-environment mapping, CI pipeline, Composer names, bucket names, and the location of Airflow Variable provisioning are UNVERIFIED. Check the current resources/CI checkout and deployment configuration. `ORCH/terraform/README.md:36-43`
- The Data Share template source was not found; only a stale `.pyc` was seen: UNVERIFIED. Check `ORCH/scripts/templates/` before regenerating Data Share DAGs.
- Whether JDBC regeneration without YAML changes is byte-identical is UNVERIFIED. Inspect the generated diff.
- ORCH README links to absent `docs/` files. Do not rely on those links; inspect the code/configuration instead. `ORCH/dags/ingestion_configs/README.md:119`; `ORCH/dags/api_ingestion_configs/README.md:129-130`

## References

- `references/evidence.md`: full cited digest. Read its section 4 for a common change, section 5 for config keys, and sections 8 to 12 for traps and unknowns.
