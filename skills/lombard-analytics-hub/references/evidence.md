# Digest: lic-data-analytics-hub (Lombard Analytics Hub repo), as is

## Contents

- 0. Provenance and limits
- 1. What it is and where it sits
- 2. Repo layout
- 3. How it works end to end
- 4. How to make common changes
- 5. Environments, branches, deploy
- 6. Identity, IAM and security
- 7. Naming conventions and validation rules (in code)
- 8. Tests, checks and CI gates
- 9. Invariants and traps
- 10. Recent history since 2026-09-01
- 11. Contradictions and open questions

Evidence digest for an agent skill. Citations are `repo/path:line`. `AH/` = `lic-data-analytics-hub`. Anything not confirmed is marked UNVERIFIED.

## 0. Provenance and limits

- Repo read: `/Users/duncansynthesis.co.za/lombard/gcp-data-platform/lic-data-analytics-hub`. Everything was readable. No CLAUDE.md or AGENTS.md. No tests, pipeline YAML or CI config inside the repo.
- **Branch:** `main`, tracking `origin/main`. **HEAD:** `2bcca33`. **Status: clean** (`git status -sb` printed only `## main...origin/main`). No uncommitted work. All feature branches (#1 to #9) are merged by PR into main (section 10), so nothing below is IN FLIGHT.
- Other sources read: `lic-cicd-pipelines/main.tf` (pipeline module calls), `lic-data-platform-resources` (README, providers.tf, guides, governance comment, `google_bigquery_dataset_access` uses), `lic-data-platform-project-factory` DSH yamls (needed for `ahcdq`; outside the stated list), `docs/` (grep). The pipeline module source `lic-cicd-module-iac-pipeline` v4.0.3 is not on disk, so pipeline behaviour beyond its call arguments is UNVERIFIED.

## 1. What it is and where it sits

`lic-data-analytics-hub` is the Terraform control plane for BigQuery Analytics Hub (AH), both directions (`AH/README.md:3`). **Outbound:** Lombard publishes a `share_*` dataset of contract-derived authorized views to a private exchange and listing, and grants the partner's SA `roles/analyticshub.subscriber` (`AH/guides/ANALYTICS_HUB.md:10`). **Inbound:** Lombard subscribes to a partner listing as a per-partner automation SA (`ahcdq` for Credeq); the linked dataset lands in the Data Share (DSH) project as `bronze_*` (`AH/guides/ANALYTICS_HUB.md:61-66,108`). It is the "share edge": `lic-data-platform-resources` owns the data plane (DWH tables, contracts GCS, REST/file share), the project factory creates DSH and `ahcdq`, `lic-bootstrap` holds the Domain Restricted Sharing (DRS) allowlist, and this repo owns exchanges, listings, subscriptions and `share_*` views (`AH/guides/AH_REPO_OWNERSHIP_AND_CONNECTIONS.md:11-25,140-142`). It was split out because `google_bigquery_analytics_hub_listing_subscription` needs provider >= 6.20 while resources stays on 5.x (`AH/README.md:7`; `lic-data-platform-resources/providers.tf:19-25`).

Projects come from project-factory keys: DWH `dev-dmt-dp-dwh`/`prd-dmt-dp-dwh` (outbound sources), DSH `dev-dmt-dp-dsh`/`prd-dmt-dp-dsh` (publisher and subscriber) (`AH/dev/main.tf:27-30`, `AH/prd/main.tf:27-30`). Location `africa-south1` (`AH/dev/variables.tf:1-9`).

## 2. Repo layout

| Path | Purpose |
| --- | --- |
| `README.md`, `guides/{ANALYTICS_HUB,AH_REPO_OWNERSHIP_AND_CONNECTIONS,PARTNER_OUTBOUND_CONFIG}.md` | Overview, inbound recipe, repo split and authorized-view flow, outbound partner config and key stability |
| `{dev,prd}/main.tf` | Backend, project-factory GCS reads, locals, `check`, `module "analytics_hub"` |
| `{dev,prd}/providers.tf` | google/google-beta `>= 6.20.0, < 7.0.0` + alias `ah_inbound_ahcdq` (impersonates `ahcdq`) |
| `{dev,prd}/variables.tf` | `region`, `location` (africa-south1), `deletion_protection` (true), `project_factory_outputs` |
| `{dev,prd}/analytics_hub_partners.tf` | Outbound registry `ah_partners`, expanded to `analytics_hub_publications` + `analytics_hub_exchanges` |
| `{dev,prd}/analytics_hub_subscriptions.tf` | Inbound registry `analytics_hub_subscriptions` |
| `{dev,prd}/inbound.tf` | One `module "ah_inbound_<sa>"` per subscriber SA + output |
| `modules/analytics_hub/` | Exchanges, listings, IAM; calls the publication module |
| `modules/analytics_hub_inbound/` | Subscription + linked-dataset IAM |
| `modules/governed_bigquery_publication/` | `share_*` dataset, contract-derived views, DWH view authorization |
| `.github/CODEOWNERS` | `*` owned by four users (`:3`) |

## 3. How it works end to end

**Root wiring (same shape dev/prd).** Backend `gs://lic-data-platform-resources`, prefix `analytics-hub/<env>`, impersonating the env `resman-dppf-0` SA (`AH/dev/main.tf:6-10`). Reads `dev-projects.json`/`prod-projects.json` and `service-accounts.json` from the project-factory outputs bucket (`lic-prd-resman-dppf-0`, prefix `data-platform/outputs`) (`AH/dev/main.tf:13-21`, `AH/dev/variables.tf:16-26`). `ahcdq` email = `service-accounts.json["<env>-dmt-dp-dsh/ahcdq"]` (`AH/dev/main.tf:35-40`). Contracts bucket hardcoded `lic-dev-dmt-dp-data-contracts` / `lic-prd-dmt-dp-data-contracts` (`AH/dev/main.tf:32`).

**Outbound (DSH project), in order** (`AH/modules/analytics_hub/analytics_hub_resources.tf`):
1. Per publication, `module.governed_bigquery_publication` (`:50-65`): dataset `share_*` in DSH with labels and `delete_contents_on_destroy = !deletion_protection` (`governed_bigquery_publication/main.tf:3-30`); reads each contract YAML from the contracts bucket (`:32-37`); view SQL = contract fields from `<dwh>.<dataset>.<table>` with `WHERE origin IS NULL OR LOWER(origin) NOT IN (excluded_origins)` (`:74-83`); `google_bigquery_table.view` named `publication_relation` (`:88-100`); `google_bigquery_dataset_access.source` authorizes the view on the DWH source dataset (`:164-175`). Partners never get DWH IAM (`AH_REPO_OWNERSHIP_AND_CONNECTIONS.md:123`).
2. `google_bigquery_analytics_hub_data_exchange.private`, `prevent_destroy = true` (`:67-81`).
3. `..._data_exchange_iam_binding.viewer`: `roles/analyticshub.viewer` for `viewer_members` when non-empty (`:83-95`).
4. `google_bigquery_analytics_hub_listing.bigquery` per `<exchange>/<listing>`; `restricted_export_config { enabled = true, restrict_query_result = ... }`; `prevent_destroy`; precondition `share_*` (`:97-127`). Generated documentation includes contract URI, SHA-256, "Breaking changes create a new major-version listing" (`:22-31`).
5. `..._listing_iam_binding.subscriber`: `roles/analyticshub.subscriber` for `subscriber_members` when non-empty (`:129-142`).
6. Outputs include `analytics_hub_listing_resource_names` (hand to partner) and two policy-tag handoff maps (`modules/analytics_hub/outputs.tf`).

**Partner config.** `ah_partners.<partner>` has exchange fields, members, `excluded_origins`, `products.<product>` (listing fields, `primary_table`, `tables`) (`AH/dev/analytics_hub_partners.tf:3-40`). Locals expand it: publication key `"${partner_key}_${product_key}"`, exchange key `exchange_id`, listing key `listing_id`; the listing's contract = the `primary_table` contract (`:42-89`). Contracts are YAML in `lic-data-contracts` (`PARTNER_OUTBOUND_CONFIG.md:5-9`). Today dev has one partner `credeq` (exchange `lombard_afr_credeq_test`, product `ah_test_v1`, table `demo_entity`); **prd has `ah_partners = {}`** (`AH/prd/analytics_hub_partners.tf:3`).

**Inbound (DSH project).** Registry entries (dev and prd each have `credeq_cdqsa_lombard`, `subscriber_sa = "ahcdq"`, publisher `cdq-dev-data-share-afr` / `cdq-prod-data-share-afr`, exchange `credeq_afr_lombard`, listing `cdqsa_lombard`) (`AH/dev/analytics_hub_subscriptions.tf:3-16`, `AH/prd/analytics_hub_subscriptions.tf:3-16`). Root groups them by SA and a `check` asserts none unknown (`AH/dev/main.tf:42-61`). `module "ah_inbound_ahcdq"` has `count = length(...) > 0 ? 1 : 0` and `google.subscriber = google.ah_inbound_ahcdq` (`AH/dev/inbound.tf:1-14`). The module creates `google_bigquery_analytics_hub_listing_subscription.inbound` as `ahcdq`, destination `bronze_<map_key>` unless `destination_dataset_id`, labels `partner`, `subscriber_sa`, `ah_inbound`, `managed_by` (`modules/analytics_hub_inbound/main.tf:35-63`), then `google_bigquery_dataset_iam_member.inbound_linked_dataset` per `linked_dataset_iam` as the deploy identity (`:65-74`). One SA per partner because provider impersonation is static (`ANALYTICS_HUB.md:75-87`). The DSH-to-DWH lander is outside this repo (`ANALYTICS_HUB.md:113-114`).

## 4. How to make common changes

Edit each env separately (`dev/` and `prd/` are independent copies).

**4.1 Add a table to an existing product** (`PARTNER_OUTBOUND_CONFIG.md:15-19`): DWH table and contract (with SHA) must exist; add under `ah_partners.<partner>.products.<product>.tables` in `{env}/analytics_hub_partners.tf`. Real entry (`AH/dev/analytics_hub_partners.tf:28-35`):
```hcl
demo_entity = {
  source_layer = "bronze", source_dataset_id = "bronze_ah_credeq_test", source_table_id = "demo_entity"
  publication_relation = "demo_entity_v1"
  contract_path   = "data_share_contracts/credeq-ah-test/demo-entity/v1.0.0.yaml"
  contract_sha256 = "<64 lowercase hex>"
}
```
Optional per-table `excluded_origins` overrides the partner's (`:60`).

**4.2 New outbound partner / listing.** (1) Allowlist partner customer ID in `lic-bootstrap` DRS (`PARTNER_OUTBOUND_CONFIG.md:23`). (2) Copy the partner block in `{env}/analytics_hub_partners.tf`; keys: `exchange_id, display_name, description, primary_contact, documentation, viewer_members, excluded_origins, subscriber_members, products.<p> = { share_dataset_id, display_name, description, listing_id, listing_display_name, listing_description, restrict_query_result_export, primary_table, tables }` (`AH/dev/analytics_hub_partners.tf:4-39`). (3) Keep `subscriber_members = []` until their SA exists, then add `serviceAccount:<name>@<partner-project>.iam.gserviceaccount.com` (`PARTNER_OUTBOUND_CONFIG.md:25`). (4) Send them `analytics_hub_listing_resource_names`. The expansion locals need no edit.

**4.3 New inbound subscription (existing SA `ahcdq`).** Add one entry to `{env}/analytics_hub_subscriptions.tf` (shape: `AH/dev/analytics_hub_subscriptions.tf:3-16`): `partner_slug, subscriber_sa, publisher_project_id, publisher_location, data_exchange_id, listing_id, destination_friendly_name, destination_description, linked_dataset_iam = [{ member = "group:gcp-sso-dmt-admins@lombardins.com" }]`. Role defaults to `roles/bigquery.dataViewer` (`modules/analytics_hub_inbound/variables.tf:40-43`). Partner must grant `ahcdq` on its listing first (`ANALYTICS_HUB.md:121`).

**4.4 New inbound partner org (new SA).** Steps from `ANALYTICS_HUB.md:77-84`, mapped to code: factory creates `ah<code>` SA + `bigquery.user` + TokenCreator for dppf/bootstrap (see `dev-dmt-dp-dsh.yaml:126-138`, outside this repo); add the name to `ah_inbound_subscriber_sa_names` (`{env}/main.tf:35`); add provider alias `ah_inbound_ah<code>` (pattern `providers.tf:24-28`); add `module "ah_inbound_ah<code>"` (copy `inbound.tf:1-14`) and include it in the output `merge(concat(...))` (`:16-22`; my inference, the guide does not list this step); add subscription rows. The guide's "commented `ahacme` blocks" do not exist (section 11).

## 5. Environments, branches, deploy

- Two roots with separate state: prefix `analytics-hub/dev` and `analytics-hub/prd` in `gs://lic-data-platform-resources` (shared bucket with resources, owned by `lic-resman`) (`AH/README.md:7-9`; `AH_REPO_OWNERSHIP_AND_CONNECTIONS.md:25`). Backend SAs: `lic-dev-resman-dppf-0@lic-prd-iac-core-0`, `lic-prd-resman-dppf-0@lic-prd-iac-core-0` (`AH/dev/main.tf:9`, `AH/prd/main.tf:9`).
- Pipelines in `lic-cicd-pipelines/main.tf:1209-1274`: `lic-dp-ah-dev-pipeline` (`iac_code_path = "dev/"`) and `lic-dp-ah-prd-pipeline` (`"prd/"`), both `repository = "lic-data-analytics-hub"`, `branch = "main"`, module `lic-cicd-module-iac-pipeline?ref=v4.0.3`, timeout 3600s, Sonar key `lombardinsurance_lic-data-analytics-hub`, run as `lic-prd-bootstrap-0@lic-prd-iac-core-0` (`:1228,1261`). Trigger descriptions: "IaC plan and deploy trigger" (`:1224,1257`). Prd depends on dev pipeline (`:1269-1272`).
- Both envs trigger from `main`; there are no `release/*` branches (remote branches: `main` and merged `feature/*`). So a merge to main is configured to trigger both dev and prd. Plan-vs-apply split, approval gates and PR triggers live in the module source: UNVERIFIED.
- Terraform `>= 1.9.5`, provider `>= 6.20.0, < 7.0.0` (`AH/dev/providers.tf:2-14`); `.terraform.lock.hcl` is git-ignored (`AH/.gitignore:4`). `deletion_protection` defaults true (`AH/dev/variables.tf:11-14`).
- CODEOWNERS applies "when require_code_owner_review is enforced" (`.github/CODEOWNERS:1-3`); enforcement UNVERIFIED.

## 6. Identity, IAM and security

| Principal | Role / purpose | Evidence |
| --- | --- | --- |
| `lic-{dev,prd}-resman-dppf-0@lic-prd-iac-core-0` | State backend identity | `AH/dev/main.tf:9` |
| `lic-prd-bootstrap-0@lic-prd-iac-core-0` | Pipeline runner, both envs | `lic-cicd-pipelines/main.tf:1228,1261` |
| `ahcdq` (`<env>-dmt-dp-dsh/ahcdq`) | Inbound subscriber via impersonation. Factory gives it `bigquery.user` and `analyticshub.subscriptionOwner` on DSH; TokenCreator on it for dppf + prd bootstrap | `AH/dev/providers.tf:24-28`; `dev-dmt-dp-dsh.yaml:83-86,133-138`; `prd-dmt-dp-dsh.yaml:83-86,131-136` |
| `group:gcp-sso-dmt-admins@lombardins.com` | Exchange viewer (dev outbound), linked dataset viewer; factory `analyticshub.admin` on DSH | `AH/dev/analytics_hub_partners.tf:10`; `AH/dev/analytics_hub_subscriptions.tf:13` |
| `lic-{dev,prd}-dmt-dp-dwh-dbt@...` | dbt reads the linked dataset | `AH/dev/analytics_hub_subscriptions.tf:14`, `AH/prd/...:14` |
| Partner SA (dev: `dev-subscriber-sa@cdq-dev-data-share-afr`) | `roles/analyticshub.subscriber` on the listing | `AH/dev/analytics_hub_partners.tf:12-14`; `analytics_hub_resources.tf:140` |

- **Who can subscribe (outbound):** only `subscriber_members`, regex `^(group|user|serviceAccount):\S+$` (`modules/analytics_hub/variables.tf:187-200`), and the partner customer ID must be in the DRS allowlist in `lic-bootstrap` (`ANALYTICS_HUB.md:18-20`; allowlist content not read).
- **What partners see:** only `share_*` authorized views; rows with excluded origins are filtered (`governed_bigquery_publication/main.tf:82`); `SELECT *` blocked, origin column must be non-nullable (`:147-160`). Query-result export is restricted by default (`variables.tf:134`); the dev Credeq test sets it false (`AH/dev/analytics_hub_partners.tf:24`). `log_query_user_email` must stay false until privacy approves (`variables.tf:150-156`).
- **Policy tags / masking:** `masked_reader_tags`/`fine_grained_reader_tags` exist with handoff outputs for resources governance (`outputs.tf:26-34`), but `data_catalog_tags` defaults `{}` and the roots do not pass it (`AH/dev/main.tf:63-74`), and tags must be keys of it (`variables.tf:202-224`). As wired, any non-empty tag list fails validation, so this repo applies no masked/fine-grained access. Resources says AH policy-tag subscribers are "owned by lic-data-analytics-hub" (`data_governance_resources.tf:85`), but the code there merges only external-consumer and data-share maps (`:86-94`); consumption of AH outputs UNVERIFIED.
- **Widening access:** `linked_dataset_iam.role` may be `roles/bigquery.dataEditor` (`analytics_hub_inbound/variables.tf:74`); adding `viewer_members`/`subscriber_members`; `restrict_query_result_export = false`; every new view adds an authorized-view entry on a DWH dataset (`governed_bigquery_publication/main.tf:164-175`). Guide rules: never grant TokenCreator on `ah*` SAs to developer groups, never reuse DSH `rw`/`ro` (`ANALYTICS_HUB.md:110-111`).

## 7. Naming conventions and validation rules (in code)

Outbound (`modules/analytics_hub/variables.tf`): dataset id `^share_[a-z][a-z0-9_]*$`, <= 1024, >= 1 view, unique (`:79-94`); `source_layer` in bronze/silver/gold, identifiers `^[A-Za-z_][A-Za-z0-9_]*$`, `contract_path` `^data_share_contracts/[a-z0-9-]+/[a-z0-9-]+/v[0-9]+\.[0-9]+\.[0-9]+\.yaml$`, `contract_sha256` `^[0-9a-f]{64}$`, non-empty `excluded_origins` (`:96-110`); exchange id `^[A-Za-z][A-Za-z0-9_]*$` (`:142-148`); each listing must match a publication's dataset, contract path and SHA (`:170-185`).

Contract preconditions at plan (`governed_bigquery_publication/main.tf:107-160`): fetched SHA equals pin; YAML `major_version` equals path major; >= 1 named field; BigQuery identifiers, unique; `primary_key`, `delta_column`, `origin_column` are fields; origin non-nullable; source project equals DWH project; no `*`.

Inbound (`modules/analytics_hub_inbound/variables.tf`): `subscriber_sa` `^ah[a-z0-9]{2,28}$` (`:21-24`); map key and `partner_slug` `^[a-z][a-z0-9_]*$`; destination if set `^bronze_[a-z][a-z0-9_]*$`; exchange/listing ids `^[A-Za-z][A-Za-z0-9_]*$`; publisher project `^[a-z][a-z0-9-]{4,28}[a-z0-9]$` (`:48-67`); IAM role in dataViewer/metadataViewer/dataEditor (`:69-79`); subscription's `subscriber_sa` must equal the module's (`main.tf:28-33`) and be registered at the root (`dev/main.tf:56-61`). Convention: SA `ah` + partner code; linked dataset `bronze_<map_key>` (`ANALYTICS_HUB.md:59,108`).

## 8. Tests, checks and CI gates

- No tests in the repo. Sonar is configured in the pipeline call (`lic-cicd-pipelines/main.tf:1230`); its gate UNVERIFIED.
- Checks are Terraform-native: variable validations, resource preconditions, two `check` blocks. `check` blocks surface as warnings in Terraform (language behaviour; UNVERIFIED for this repo), so an unregistered `subscriber_sa` may only warn and the subscription is silently not created (excluded from every `ah_subscriptions_by_sa`, `AH/dev/main.tf:42-48`).
- Offline: `terraform fmt -check -recursive` needs no cloud. `init`/`validate`/`plan` need provider download and the state, project-factory-output and contracts buckets (`AH/dev/main.tf:6-21`); not run here (rules). `# trunk-ignore` comments suggest Trunk linting (`governed_bigquery_publication/main.tf:1`).

## 9. Invariants and traps

1. **Publication key / share dataset.** Key `${partner}_${product}` is the module address; `share_dataset_id` the dataset id. Renaming either recreates dataset and views (`PARTNER_OUTBOUND_CONFIG.md:30-35`; `AH/dev/analytics_hub_partners.tf:44-47`).
2. **Exchange/listing keys** (`exchange_id`, `exchange/listing`) have `prevent_destroy = true` (`analytics_hub_resources.tf:78-80,119-121`): a rename or removal fails the plan; needs `moved` or state work (migration path UNVERIFIED). The dev note "Tear down after Credeq revoke/delete cycle" (`AH/dev/analytics_hub_partners.tf:9`) requires lifting this first.
3. **Table key** rename recreates that view and its DWH authorization (`PARTNER_OUTBOUND_CONFIG.md:34`).
4. **`google_bigquery_dataset_access` cannot adopt existing entries.** DWH view authorization uses it (`governed_bigquery_publication/main.tf:164-175`). Master CLAUDE.md records the 2026-12-03 incident (t-9120b283) where swapping to this type failed with "existing object already found". Do not change its type or double-manage the same authorization from resources (resources uses the type too: `data_share_resources.tf:591`, `data_warehouse_resources.tf:142`; whether DWH datasets have conflicting inline `access`: UNVERIFIED).
5. **Authoritative bindings.** Exchange viewer and listing subscriber use `iam_binding`, replacing the whole role member list (`analytics_hub_resources.tf:83-95,129-142`); console grants are wiped on apply.
6. **Subscription key = linked dataset name** (`bronze_<key>`, `analytics_hub_inbound/main.tf:6-9`). Renaming re-subscribes to a new dataset and breaks readers of the old name (lander, dbt).
7. **`linked_dataset_iam` keys include the list index** (`main.tf:11-20`); reordering/inserting recreates IAM members (inferred).
8. **Module `count`**: emptying the SA's subscriptions destroys `module.ah_inbound_ahcdq[0]` and unsubscribes (`AH/dev/inbound.tf:3`).
9. **SA registry.** Subscription SAs need entry in `ah_inbound_subscriber_sa_names`, a provider alias and a module, else silently skipped (section 8). The alias reads `service-accounts.json["<env>-dmt-dp-dsh/ahcdq"]`; if that key vanishes from the factory outputs every plan in that root fails (`AH/dev/providers.tf:27`).
10. **Contract SHA pin.** A changed or stale object fails plan (`governed_bigquery_publication/main.tf:107-111`); breaking changes need a new major (`analytics_hub_resources.tf:28`).
11. **Provider ceiling.** AH `>= 6.20, < 7.0`; resources must stay `< 6.0.0` (`lic-data-platform-resources/providers.tf:24`). Lockfile ignored.
12. **Per-env duplication.** Expansion locals are copy-pasted (`AH/dev/analytics_hub_partners.tf:42-89` vs `AH/prd/analytics_hub_partners.tf:5-52`); prd has no outbound partner but a live inbound Credeq PROD subscription (`AH/prd/analytics_hub_subscriptions.tf:3-16`). Hardcoded contracts bucket and SA prefix (`AH/dev/main.tf:32-33`).
13. **Never reuse** a REST `data_share_destination` dataset or SA for a listing (`ANALYTICS_HUB.md:51-52`).

## 10. Recent history since 2026-09-01 (`git log`, main, newest first)

- `2bcca33` 2026-12-03 Merge PR #9 `ah-partner-config-pattern`
- `f1e00be` 2026-12-03 Rename inbound config to `analytics_hub_subscriptions.tf`, trim comments
- `a3f158e` 2026-12-03 Add partner-centric HCL config for outbound shares
- `4c05f04` 2026-12-03 Merge PR #8; `c71270a` fix `analytics_hub_publications` output to use `view_ids`
- `3458abe` 2026-12-03 Merge PR #7; `a6e87fd` fix view precondition rejecting null with `contains()`
- `8222057` 2026-12-03 Merge PR #6; `28fe9e7` add Credeq DEV outbound test listing
- `4cd2249` 2026-11-24 Merge PR #5; `e6faf05` subscribe `ahcdq` to Credeq PROD listing
- `1fd8822` 2026-11-19 Merge PR #4; `d880a5b` grant DWH dbt SA `dataViewer` on Credeq linked dataset
- `91265f9` 2026-11-18 Merge PR #3; `c73b8b2` fix optional `destination_dataset_id` validation rejecting null
- `a12ee62` 2026-11-18 Merge PR #2; `659df9f` subscribe as per-partner `ah*` SAs via provider impersonation
- `34126bc` 2026-11-18 Merge PR #1; `9aa68b9` 2026-11-17 add CODEOWNERS; `34ec4df` merge org auto-init
- `5e4b31c` / `c238079` 2026-11-16 Initial Analytics Hub control plane with Credeq DEV inbound subscription

Whole history is 2026-11-16 to 2026-12-03; the repo is new. The cicd pipelines were added 16 Nov per `docs/2026-06-25-gcp-cloud-engineer-interview-questions.md:671-672`.

## 11. Contradictions and open questions

1. **`ahacme` blocks.** Guide says copy the "commented `ahacme` blocks" (`ANALYTICS_HUB.md:86-87`); none exist in code (grep). Write new partners by hand.
2. **Stale file names.** Resources guide says AH has `dev|prd/analytics_hub.tf` (`lic-data-platform-resources/guides/ANALYTICS_HUB.md:9`); it does not (commit `f1e00be` renamed inbound config to `analytics_hub_subscriptions.tf`). AH's ownership guide lists `analytics_hub_resources.tf` and `analytics_hub_subscriptions.tf` as "root" files (`:160-161`), but the first is in `modules/analytics_hub/` and subscriptions are per-env.
3. **`ahcdq` roles.** Docs say `bigquery.user` only (`lic-data-platform-resources/README.md:372`); factory also grants `roles/analyticshub.subscriptionOwner` (`dev-dmt-dp-dsh.yaml:83-84`, prod same lines).
4. **Env label.** Module doc says "development or production" (`modules/analytics_hub/variables.tf:17`); roots pass `"dev"`/`"prd"` (`AH/dev/main.tf:68`).
5. **"terraform apply in this repo"** (`PARTNER_OUTBOUND_CONFIG.md:19`) vs apply by Cloud Build on main; exact flow UNVERIFIED.
6. **Policy-tag ownership** is claimed by both guides and resources; nothing visibly applies it, and `data_catalog_tags` is unwired (section 6).
7. **Dev outbound source** `bronze_ah_credeq_test.demo_entity` (`AH/dev/analytics_hub_partners.tf:30-32`) not found in `lic-data-platform-resources`; owner UNVERIFIED.
8. **Open:** PR vs merge pipeline behaviour, Sonar gate, whether `check` failures block, DRS allowlist contents, whether the `test_files/*` workspace docs cited in the guides exist (`ANALYTICS_HUB.md:114,131`).
