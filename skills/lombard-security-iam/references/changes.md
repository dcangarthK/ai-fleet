# IAM and security change recipes

All paths are relative to `~/lombard`. Read the cited evidence before editing. `R/` is IN FLIGHT on `feature/semarchy-data-load-tests`; verify against `main` before relying on an R/ line. See `evidence.md` section 0 for the checkout-state evidence.

## 1. Add an external BigQuery consumer

1. Read `R/guides/EXTERNAL_BIGQUERY_CONSUMERS.md` before changing a consumer. `R/guides/EXTERNAL_BIGQUERY_CONSUMERS.md:75-84`
2. Edit `R/dev/external_bigquery_consumers.tf`; add the entry to `local.external_bq_consumers`, preserving the consumer key and list order. `R/dev/external_bigquery_consumers.tf:15,267`; `R/bigquery_table_consumer_iam.tf:36,55`
3. After dev is verified, edit `R/prd/external_bigquery_consumers.tf` in a separate production change. `CR/.../repository-and-branching.md:66-70`
4. Check that the principal prefix, `grant_project_job_user`, data-grant shape, and policy-tag access match the consumer contract. `R/bigquery_table_consumer_iam.tf:20-28,68-97`; `R/dev/external_bigquery_consumers.tf:393-424`; `R/data_governance_resources.tf:59-69,104`

## 2. Add a policy tag

1. Edit `R/variables.tf`; add the tag to `var.data_catalog_tags` and set `default_consumer_access`. `R/variables.tf:482-502,592-594`
2. Set exactly one of `masking_type` or `masking_routine`. `R/variables.tf:487-490`
3. Tag the corresponding columns in the dbt or contract layer. The repository and file are UNVERIFIED. `R/variables.tf:493-494`; `R/data_governance_resources.tf:59-125`
4. Check the tag-name and `default_consumer_access` validations. `R/variables.tf:343-363,592`

## 3. Add a source service account

1. Edit `R/dev/main.tf`; add the source to `db_data_sources` or `api_data_sources`. `R/dev/main.tf:248-268`
2. Do not add standalone per-source IAM resources; let `R/source_infrastructure.tf` create the source IAM through its source loops. `R/source_infrastructure.tf:43-151,190-260`
3. Check the applicable module creates the source service accounts and secret container. `R/modules/raw_source/main.tf:33-96`; `R/modules/api_source/main.tf:53-127`
4. Add the secret value out of band after the container exists; do not put a value or version in Terraform. `R/modules/raw_source/main.tf:84-97`; `R/modules/api_source/main.tf:92-127`

## 4. Rotate a secret

1. Do not edit Terraform for a normal source-secret rotation; the source modules create the container only. `R/modules/raw_source/main.tf:84-97`; `R/modules/api_source/main.tf:92-127`
2. Add a new Secret Manager version out of band. `CR/.../identity-iam-and-secrets.md:54-60`
3. For the INT64 masking salt, do not expect a Terraform value edit to rotate it because `secret_data` has `ignore_changes`; confirm impact before changing the salt. `R/data_governance_resources.tf:359-361`; `R/guides/INT64_CUSTOM_MASKING.md` is not re-read, impact UNVERIFIED.

## 5. Grant a human group dataset read access

1. Read `R/guides/EXTERNAL_BIGQUERY_CONSUMERS.md` before editing the consumer map. `R/guides/EXTERNAL_BIGQUERY_CONSUMERS.md:75-84`
2. Edit `R/dev/external_bigquery_consumers.tf`; add a `group:<name>@lombardins.com` consumer with `roles/bigquery.dataViewer`, `datasets_with_table_role`, and `grant_project_job_user = true`. `R/dev/external_bigquery_consumers.tf:268-275`; `R/bigquery_table_consumer_iam.tf:92-97`
3. Do not add the group to a dataset module `iam` map; that map is authoritative for its role. `R/data_warehouse_resources.tf:163-164`
4. Check the group has a dataViewer grant at dataset level and jobUser on the DWH project, not dataViewer at project level. `R/bigquery_table_consumer_iam.tf:75-97`
