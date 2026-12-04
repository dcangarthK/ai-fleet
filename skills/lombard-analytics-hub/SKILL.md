---
id: lombard-analytics-hub
name: lombard-analytics-hub
version: 1
description: Use when a task touches the lic-data-analytics-hub repo, BigQuery Analytics Hub exchanges, listings, subscribers/subscriptions or their YAML/Terraform config.
agents: [claude, codex, opencode]
risk: prompt-only
---
# Lombard Analytics Hub control plane

Terraform repo `lic-data-analytics-hub` (`AH/` below). It runs BigQuery Analytics Hub both ways: outbound exchanges/listings of `share_*` views, inbound subscriptions as a per-partner SA (`AH/README.md:3`). Other paths are relative to the Lombard root (`~/lombard`) as in the digest.
Facts come from branch `main`, HEAD `2bcca33`, clean; nothing IN FLIGHT. Full evidence: `references/evidence.md`.

## Stop rules

- The `lombard-guard` rules apply (no commit, no push, no secrets, no apply). Plans need the state, project-factory and contracts buckets; offline, only `terraform fmt -check -recursive` works.
- Do not change the type of `google_bigquery_dataset_access.source` (DWH view authorization) and do not manage the same authorization from `lic-data-platform-resources`. The resource is declared at `AH/modules/governed_bigquery_publication/main.tf:164-175`. That the type cannot adopt existing entries comes from the 2026-12-03 incident (t-9120b283, "existing object already found", recorded in the ai-fleet master instructions), not from those lines: prove a migration path from the provider docs before any move.
- Do not rename or remove an exchange key (`exchange_id`) or listing key (`exchange/listing`): both are `prevent_destroy = true` and the plan fails (`AH/modules/analytics_hub/analytics_hub_resources.tf:78-80,119-121`). Migration path UNVERIFIED; stop and report.
- Do not rename `${partner}_${product}` keys, `share_dataset_id` or table keys: they recreate the dataset, views and DWH authorization (`PARTNER_OUTBOUND_CONFIG.md:30-35`).
- Do not rename a subscription map key: the linked dataset is `bronze_<key>`, so it re-subscribes and breaks readers (`AH/modules/analytics_hub_inbound/main.tf:6-9`).
- Do not widen access unless the brief says so: `viewer_members`, `subscriber_members`, `restrict_query_result_export = false`, `linked_dataset_iam.role = roles/bigquery.dataEditor` (digest section 6). Keep `log_query_user_email` false until privacy approves (`AH/modules/analytics_hub/variables.tf:150-156`).
- Never grant TokenCreator on `ah*` SAs to developer groups. Never reuse DSH `rw`/`ro` SAs or a REST `data_share_destination` dataset for a listing (`AH/guides/ANALYTICS_HUB.md:110-111,51-52`).
- `dev/` and `prd/` are independent copies with separate state. Edit each deliberately; both deploy from `main` (`AH/README.md:7-9`).

## Where things are

| Thing | Path (under `AH/`) | For |
| --- | --- | --- |
| Outbound registry | `{dev,prd}/analytics_hub_partners.tf` | `ah_partners` map, expansion locals to publications and exchanges |
| Inbound registry | `{dev,prd}/analytics_hub_subscriptions.tf` | `analytics_hub_subscriptions` map |
| Inbound module call | `{dev,prd}/inbound.tf` | one `module "ah_inbound_<sa>"` per subscriber SA, plus output |
| Root wiring | `{dev,prd}/main.tf` | backend, project-factory reads, locals, `check`, `module "analytics_hub"` |
| Providers | `{dev,prd}/providers.tf` | google `>= 6.20.0, < 7.0.0`, alias `ah_inbound_ahcdq` |
| Variables | `{dev,prd}/variables.tf` | `region`, `location` africa-south1, `deletion_protection` true |
| Outbound module | `modules/analytics_hub/` | exchanges, listings, IAM; validations in `variables.tf` |
| Publication module | `modules/governed_bigquery_publication/` | `share_*` dataset, contract views, DWH authorization |
| Inbound module | `modules/analytics_hub_inbound/` | subscription, linked-dataset IAM |
| Guides | `guides/{ANALYTICS_HUB,AH_REPO_OWNERSHIP_AND_CONNECTIONS,PARTNER_OUTBOUND_CONFIG}.md` | recipes, repo split, key stability |
| Pipelines | `lic-cicd-pipelines/main.tf:1209-1274` | `lic-dp-ah-{dev,prd}-pipeline` |

Projects: DWH `dev-dmt-dp-dwh`/`prd-dmt-dp-dwh` (sources), DSH `dev-dmt-dp-dsh`/`prd-dmt-dp-dsh` (publisher, subscriber) (`AH/dev/main.tf:27-30`). Contracts live as YAML in `lic-data-contracts` (`PARTNER_OUTBOUND_CONFIG.md:5-9`).

## How it runs end to end

1. A merge to `main` triggers both pipelines (`iac_code_path` `dev/` and `prd/`, module `lic-cicd-module-iac-pipeline?ref=v4.0.3`); prd depends on dev (`lic-cicd-pipelines/main.tf:1209-1274`). Plan/apply split and gates UNVERIFIED.
2. Each root reads the project-factory outputs and sets `ahcdq` email from `service-accounts.json["<env>-dmt-dp-dsh/ahcdq"]` (`AH/dev/main.tf:13-40`).
3. Outbound: `ah_partners` expands to publications (key `${partner}_${product}`) and exchanges (`AH/dev/analytics_hub_partners.tf:42-89`).
4. Per publication, the module creates the `share_*` dataset in DSH, reads each contract YAML from the contracts bucket, builds the view (`WHERE origin IS NULL OR LOWER(origin) NOT IN (excluded_origins)`), and authorizes it on the DWH source dataset (`governed_bigquery_publication/main.tf:3-175`).
5. Then exchange, exchange viewer binding, listing (restricted export, precondition `share_*`), listing subscriber binding (`analytics_hub_resources.tf:67-142`).
6. Output `analytics_hub_listing_resource_names` goes to the partner (`modules/analytics_hub/outputs.tf`).
7. Inbound: entries group by `subscriber_sa`; a `check` asserts none unknown (`AH/dev/main.tf:42-61`). `module "ah_inbound_ahcdq"` has `count` 1 when entries exist and provider `google.ah_inbound_ahcdq` (`AH/dev/inbound.tf:1-14`).
8. The module subscribes as `ahcdq`, linked dataset `bronze_<map_key>` unless `destination_dataset_id`, then adds `linked_dataset_iam` members as the deploy identity (`modules/analytics_hub_inbound/main.tf:35-74`). The DSH-to-DWH lander is outside this repo (`ANALYTICS_HUB.md:113-114`).

## Common changes

Edit `dev/` and `prd/` separately. Check: `terraform fmt -check -recursive`; plan only if the brief allows.

1. Add a table to an existing product (`PARTNER_OUTBOUND_CONFIG.md:15-19`). The DWH table and contract with SHA must exist first. Edit `{env}/analytics_hub_partners.tf`, under `ah_partners.<partner>.products.<product>.tables`, copy the shape at `AH/dev/analytics_hub_partners.tf:28-35`: `source_layer, source_dataset_id, source_table_id, publication_relation, contract_path, contract_sha256`. Optional per-table `excluded_origins` overrides the partner's (`:60`).
2. New outbound partner or listing (`PARTNER_OUTBOUND_CONFIG.md:23-25`). The partner customer ID must be in the DRS allowlist in `lic-bootstrap` first (owner action). Copy the partner block in `{env}/analytics_hub_partners.tf` (`AH/dev/analytics_hub_partners.tf:4-39`); the expansion locals need no edit. Keep `subscriber_members = []` until their SA exists, then `serviceAccount:<name>@<partner-project>.iam.gserviceaccount.com`. Partner gets `analytics_hub_listing_resource_names`.
3. New inbound subscription with existing SA `ahcdq`. Add one entry to `{env}/analytics_hub_subscriptions.tf`, shape `AH/dev/analytics_hub_subscriptions.tf:3-16`: `partner_slug, subscriber_sa, publisher_project_id, publisher_location, data_exchange_id, listing_id, destination_friendly_name, destination_description, linked_dataset_iam`. Role defaults to `roles/bigquery.dataViewer` (`modules/analytics_hub_inbound/variables.tf:40-43`). The partner must grant `ahcdq` on its listing first (`ANALYTICS_HUB.md:121`).
4. New inbound partner org (new SA `ah<code>`). Factory creates the SA (outside this repo, `dev-dmt-dp-dsh.yaml:126-138`). In `{env}`: add the name to `ah_inbound_subscriber_sa_names` (`main.tf:35`); add provider alias `ah_inbound_ah<code>` (pattern `providers.tf:24-28`); add `module "ah_inbound_ah<code>"` copying `inbound.tf:1-14`; add it to the output `merge(concat(...))` (`:16-22`, inference, not in the guide); add subscription rows. Write by hand: the guide's commented `ahacme` blocks do not exist.

## Traps

- Validations to match: dataset `^share_[a-z][a-z0-9_]*$`; `contract_path` `^data_share_contracts/[a-z0-9-]+/[a-z0-9-]+/v[0-9]+\.[0-9]+\.[0-9]+\.yaml$`; `contract_sha256` `^[0-9a-f]{64}$`; non-empty `excluded_origins`; `source_layer` bronze/silver/gold (`modules/analytics_hub/variables.tf:79-110`).
- Members match `^(group|user|serviceAccount):\S+$` (`modules/analytics_hub/variables.tf:187-200`). Inbound rules: `subscriber_sa` `^ah[a-z0-9]{2,28}$`, destination `^bronze_[a-z][a-z0-9_]*$`, more in `references/evidence.md` section 7 (`modules/analytics_hub_inbound/variables.tf:21-79`).
- Contract SHA pin: a changed or stale object fails plan; breaking changes need a new major (`governed_bigquery_publication/main.tf:107-111`; `analytics_hub_resources.tf:28`). Other plan checks: `major_version` equals path major, origin non-nullable, no `*` (`main.tf:107-160`).
- `iam_binding` on exchange viewer and listing subscriber is authoritative; console grants are wiped on apply (`analytics_hub_resources.tf:83-95,129-142`).
- An unregistered `subscriber_sa` may only warn and the subscription is silently skipped (`check` block, `AH/dev/main.tf:42-48`; warning behaviour UNVERIFIED). A new SA needs name, provider alias and module together.
- Emptying an SA's subscriptions destroys `module.ah_inbound_ahcdq[0]` and unsubscribes (`AH/dev/inbound.tf:3`).
- `linked_dataset_iam` keys include the list index; reordering recreates members (inferred, `modules/analytics_hub_inbound/main.tf:11-20`).
- If `<env>-dmt-dp-dsh/ahcdq` vanishes from factory outputs, every plan in that root fails (`AH/dev/providers.tf:27`).
- Provider ceiling: AH `>= 6.20, < 7.0`; resources must stay `< 6.0.0` (`lic-data-platform-resources/providers.tf:24`).
- Expansion locals are copy-pasted per env (`AH/dev/analytics_hub_partners.tf:42-89`, `AH/prd/analytics_hub_partners.tf:5-52`). Prd has `ah_partners = {}` but a live inbound Credeq PROD subscription. Contracts bucket is hardcoded (`AH/dev/main.tf:32-33`).
- Policy tags: `data_catalog_tags` is unwired, so any non-empty `masked_reader_tags`/`fine_grained_reader_tags` fails validation; this repo applies no masking (`AH/dev/main.tf:63-74`; `variables.tf:202-224`).
- Dev Credeq test tear-down needs `prevent_destroy` lifted first (`AH/dev/analytics_hub_partners.tf:9`).

## Not known

- Pipeline module `lic-cicd-module-iac-pipeline` v4.0.3 is not on disk: PR triggers, plan-vs-apply split, approval gates, Sonar gate are UNVERIFIED. `PARTNER_OUTBOUND_CONFIG.md:19` says "terraform apply in this repo"; real flow UNVERIFIED.- Whether `check` failures block a plan, and CODEOWNERS enforcement (`.github/CODEOWNERS:1-3`): UNVERIFIED.
- Migration path for renaming exchange or listing keys (`moved` or state work): UNVERIFIED. Prove it from provider docs first.
- Whether DWH datasets have inline `access` that conflicts with `google_bigquery_dataset_access`: UNVERIFIED. Resources also uses that type (`data_share_resources.tf:591`, `data_warehouse_resources.tf:142`).
- Resources says policy-tag subscribers are "owned by lic-data-analytics-hub" (`data_governance_resources.tf:85`), but its code merges only other maps (`:86-94`). Whether it reads AH outputs: UNVERIFIED.
- Owner of dev outbound source `bronze_ah_credeq_test.demo_entity`: UNVERIFIED. DRS allowlist contents not read.
- Doc mismatches (trust the code): the resources guide names `dev|prd/analytics_hub.tf` (now `analytics_hub_subscriptions.tf`); `ahcdq` also holds `analyticshub.subscriptionOwner` (`dev-dmt-dp-dsh.yaml:83-84`).

## References

- `references/evidence.md`: full cited digest. Read the section for your change: 3 flow, 4 recipes, 6 IAM, 7 rules, 9 invariants, 11 doubts.
