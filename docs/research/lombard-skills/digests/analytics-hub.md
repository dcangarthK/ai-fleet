# Digest: lic-data-analytics-hub (Lombard Analytics Hub repo), as is

Evidence digest for an agent skill. Citations are `repo/path:line`. `AH/` = `lic-data-analytics-hub`. Anything not confirmed is marked UNVERIFIED.

## 0. Provenance and limits (read first)

- Repo path read: `/Users/duncansynthesis.co.za/lombard/gcp-data-platform/lic-data-analytics-hub`. All files read (README, 3 guides, `dev/`, `prd/`, 3 modules, CODEOWNERS, .gitignore). No CLAUDE.md or AGENTS.md exist. No pipeline YAML, no tests and no CI config exist inside this repo (Glob of the whole tree shows none).
- **Branch:** `main` (`AH/.git/HEAD:1`). **HEAD:** `2bcca33` (`AH/.git/refs/heads/main:1`, equals `origin/main` in `AH/.git/refs/remotes/origin/main:1`). Reflog: clone at 82220579, then `pull --ff-only` to 2bcca33 (`AH/.git/logs/HEAD:1-2`).
- **Dirty or clean: UNVERIFIED.** The `git` CLI needed approval in this session and was not run. I read `.git` files directly. File contents below are the working tree, assumed equal to 2bcca33.
- **Recent history (section 10) is mostly UNVERIFIED.** Commit objects are packed, so I could not read `git log`. Only ref names and the reflog are available.
- Other repos read: `lic-cicd-pipelines/main.tf` (pipeline modules for this repo), `lic-data-platform-resources` (README, providers.tf, guides, governance comment), `lic-data-platform-project-factory` (DSH yaml for `ahcdq`; outside the stated list, but the AH design depends on it), `docs/` (grep). The pipeline module source `lic-cicd-module-iac-pipeline` v4.0.3 is not on disk, so what a pipeline run actually does (plan, apply, Sonar) is UNVERIFIED beyond the module call arguments.
- IN FLIGHT (not on main; contents unreadable, only names known, `AH/.git/packed-refs:2-9`, `AH/.git/FETCH_HEAD:2-10`): `feature/ahcdq-subscribe-impersonation`, `credeq-ah-dev-outbound-test`, `credeq-prod-ah-subscription`, `dbt-linked-dataset-access`, `fix-optional-destination-validation`, `fix-publication-contains-null`, `initial-scaffold-credeq-dev`, `ah-partner-config-pattern`, `fix-publication-output-views`. Their state relative to main is UNVERIFIED. Names suggest they are probably merged (main already contains impersonation, dbt access and optional-destination validation), but that is inference.

## 1. What it is and where it sits

`lic-data-analytics-hub` is the Terraform control plane for BigQuery Analytics Hub at Lombard, both directions (`AH/README.md:3`). **Outbound:** Lombard publishes a `share_*` dataset of contract-derived authorized views to a private exchange and listing, and grants a partner's service account `roles/analyticshub.subscriber` (`AH/guides/ANALYTICS_HUB.md:10`). **Inbound:** Lombard subscribes to a partner's listing as a per-partner automation service account (`ahcdq` for Credeq) and the linked dataset lands in the Data Share (DSH) project as `bronze_*` (`AH/guides/ANALYTICS_HUB.md:61-66,108`). It sits at the "share edge" of the data platform: `lic-data-platform-resources` owns the data plane (DWH tables, contracts GCS, REST/file data share, Composer), the project factory creates the DSH projects and `ahcdq`, bootstrap holds the Domain Restricted Sharing allowlist, and this repo owns exchanges, listings, subscriptions and the `share_*` views (`AH/guides/AH_REPO_OWNERSHIP_AND_CONNECTIONS.md:11-25,140-142`). It was split out of resources because `google_bigquery_analytics_hub_listing_subscription` needs provider >= 6.20 and resources stays on 5.x (`AH/README.md:7`; `lic-data-platform-resources/providers.tf:19-25`; `docs/2026-06-25-gcp-cloud-engineer-interview-questions.md:666-672`, which dates the split to 16 Nov 2026).

Projects (by project-factory key, ids read from GCS outputs at plan time): DWH `dev-dmt-dp-dwh` / `prd-dmt-dp-dwh` (source tables), DSH `dev-dmt-dp-dsh` / `prd-dmt-dp-dsh` (publisher and subscriber, `lic-dev-dmt-dp-dsh` / `lic-prd-dmt-dp-dsh` per guide, `AH/dev/main.tf:27-30`, `AH/prd/main.tf:27-30`, `AH/guides/ANALYTICS_HUB.md:13-14`). Location `africa-south1` (`AH/dev/variables.tf:1-9`).

## 2. Repo layout

| Path | Purpose |
| --- | --- |
| `README.md` | Summary table, layout, go-live apply order (`AH/README.md:5-36`) |
| `guides/ANALYTICS_HUB.md` | Operator overview, inbound multi-partner recipe |
| `guides/AH_REPO_OWNERSHIP_AND_CONNECTIONS.md` | Split with resources, SAs, authorized-view flow, file map |
| `guides/PARTNER_OUTBOUND_CONFIG.md` | Why HCL maps, add table / onboard partner, key stability |
| `dev/`, `prd/` | Two Terraform roots (one state each) |
| `{dev,prd}/main.tf` | Backend, project-factory GCS reads, locals, `check`, `module "analytics_hub"` |
| `{dev,prd}/providers.tf` | google/google-beta `>= 6.20.0, < 7.0.0`, plus alias `ah_inbound_ahcdq` that impersonates `ahcdq` |
| `{dev,prd}/variables.tf` | `region`, `location` (africa-south1), `deletion_protection` (true), `project_factory_outputs` |
| `{dev,prd}/analytics_hub_partners.tf` | Outbound registry `ah_partners`, expanded to `analytics_hub_publications` and `analytics_hub_exchanges` |
| `{dev,prd}/analytics_hub_subscriptions.tf` | Inbound registry `analytics_hub_subscriptions` |
| `{dev,prd}/inbound.tf` | One `module "ah_inbound_<sa>"` per subscriber SA, plus output |
| `modules/analytics_hub/` | Outbound: exchanges, listings, IAM; calls the publication module (`analytics_hub_resources.tf`, `variables.tf`, `outputs.tf`, `providers.tf`) |
| `modules/analytics_hub_inbound/` | Inbound: subscription + linked-dataset IAM |
| `modules/governed_bigquery_publication/` | `share_*` dataset, contract-derived views, DWH view authorization |
| `.github/CODEOWNERS` | `*` owned by four named users (`AH/.github/CODEOWNERS:3`) |

## 3. How it works end to end

### Common root wiring (identical shape in dev and prd)

1. Backend: GCS bucket `lic-data-platform-resources`, prefix `analytics-hub/dev` or `analytics-hub/prd`, impersonating the env's `resman-dppf-0` SA (`AH/dev/main.tf:6-10`, `AH/prd/main.tf:6-10`).
2. Reads two JSON objects from project-factory outputs (default bucket `lic-prd-resman-dppf-0`, prefix `data-platform/outputs`): `dev-projects.json` / `prod-projects.json` and `service-accounts.json` (`AH/dev/main.tf:13-21`, `AH/dev/variables.tf:16-26`). Project ids come from keys `*-dmt-dp-dwh` and `*-dmt-dp-dsh`. The SA email for `ahcdq` comes from key `<env>-dmt-dp-dsh/ahcdq` (`AH/dev/main.tf:35-40`).
3. Contracts bucket is hardcoded: `lic-dev-dmt-dp-data-contracts` / `lic-prd-dmt-dp-data-contracts` (`AH/dev/main.tf:32`, `AH/prd/main.tf:32`).
4. `module "analytics_hub"` receives the publications and exchanges maps (`AH/dev/main.tf:63-74`). Inbound modules are separate (see below). Region and location are passed. `environment` is passed as `"dev"`/`"prd"`.

### Outbound (publisher side, DSH project)

Order inside `modules/analytics_hub`:
1. For each publication (`for_each = var.analytics_hub_publications`): `module.governed_bigquery_publication` (`AH/modules/analytics_hub/analytics_hub_resources.tf:50-65`). It creates:
   - `google_bigquery_dataset.publication` in DSH, labels `environment`, `purpose=analytics-hub-publication`, `delete_contents_on_destroy = !deletion_protection`, optional CMEK (`AH/modules/governed_bigquery_publication/main.tf:3-30`).
   - Reads each contract object from the contracts bucket (`data.google_storage_bucket_object_content.contract`, `.../main.tf:32-37`), parses YAML, builds a SELECT of the contract's named fields from `<dwh_project>.<source_dataset>.<source_table>` with a `WHERE origin_column IS NULL OR LOWER(origin) NOT IN (<excluded_origins>)` filter (`.../main.tf:74-83`).
   - `google_bigquery_table.view` per view, table id = `publication_relation`, standard SQL view (`.../main.tf:88-100`).
   - `google_bigquery_dataset_access.source` per view, which adds the view as an authorized view on the **DWH source dataset** (`.../main.tf:164-175`). Partners never get DWH dataset IAM (`AH/guides/AH_REPO_OWNERSHIP_AND_CONNECTIONS.md:123`).
2. `google_bigquery_analytics_hub_data_exchange.private` per exchange, with `prevent_destroy = true` (`analytics_hub_resources.tf:67-81`).
3. `google_bigquery_analytics_hub_data_exchange_iam_binding.viewer`: `roles/analyticshub.viewer` for `viewer_members` (only when non-empty) (`:83-95`).
4. `google_bigquery_analytics_hub_listing.bigquery` per `<exchange_id>/<listing_id>`, pointing at the publication dataset, `restricted_export_config { enabled = true, restrict_query_result = ... }`, `prevent_destroy = true`, precondition `startswith(shared_dataset_id, "share_")` (`:97-127`). Documentation is generated: contract URI, SHA-256, "Breaking changes create a new major-version listing", contact `data-platform@lombardins.com` (`:22-31`).
5. `google_bigquery_analytics_hub_listing_iam_binding.subscriber`: `roles/analyticshub.subscriber` for `subscriber_members` (only when non-empty) (`:129-142`).
6. Outputs: publications, exchange ids, `analytics_hub_listing_resource_names` (the string to send a partner), and two policy-tag handoff maps (`AH/modules/analytics_hub/outputs.tf`).

Partner config: HCL in `{dev,prd}/analytics_hub_partners.tf`. `ah_partners.<partner>` holds exchange fields, `viewer_members`, `subscriber_members`, `excluded_origins`, and `products.<product>` with listing fields and `tables.<table>` (`AH/dev/analytics_hub_partners.tf:3-40`). Locals expand it: publication key = `"${partner_key}_${product_key}"`, exchange key = `partner.exchange_id`, listing key = `product.listing_id`; the listing's contract = the `primary_table`'s contract (`:42-89`). Contracts themselves are YAML in `lic-data-contracts`, published to GCS (`AH/guides/PARTNER_OUTBOUND_CONFIG.md:5-9`).

State today: **dev** has one partner `credeq` (exchange `lombard_afr_credeq_test`, product `ah_test_v1`, table `demo_entity` from `bronze_ah_credeq_test`) (`AH/dev/analytics_hub_partners.tf:3-39`). **prd** has `ah_partners = {}` (`AH/prd/analytics_hub_partners.tf:3`), so prd outbound is a no-op.

### Inbound (subscriber side, DSH project)

- Registry: `analytics_hub_subscriptions` map. Dev and prd each have one entry `credeq_cdqsa_lombard` with `subscriber_sa = "ahcdq"`; publisher project `cdq-dev-data-share-afr` (dev) / `cdq-prod-data-share-afr` (prd), exchange `credeq_afr_lombard`, listing `cdqsa_lombard` (`AH/dev/analytics_hub_subscriptions.tf:3-16`, `AH/prd/analytics_hub_subscriptions.tf:3-16`).
- Root `locals` group subscriptions by SA (`ah_subscriptions_by_sa`) and compute `ah_subscriptions_unknown_sa`; a `check "inbound_subscriber_sa_registered"` asserts none are unknown (`AH/dev/main.tf:42-61`).
- `inbound.tf`: `module "ah_inbound_ahcdq"` with `count = length(subscriptions for that SA) > 0 ? 1 : 0`, providers `google` and `google.subscriber = google.ah_inbound_ahcdq` (impersonates `ahcdq`) (`AH/dev/inbound.tf:1-14`, `AH/dev/providers.tf:24-28`).
- Module creates `google_bigquery_analytics_hub_listing_subscription.inbound` using the subscriber provider (so subscribe runs as `ahcdq`), destination dataset in DSH `bronze_<map_key>` unless `destination_dataset_id` is set, labels `partner`, `subscriber_sa`, `ah_inbound=true`, `managed_by=terraform` (`AH/modules/analytics_hub_inbound/main.tf:35-63`). Then `google_bigquery_dataset_iam_member.inbound_linked_dataset` per `linked_dataset_iam` entry, using the deploy identity, `depends_on` the subscription (`:65-74`).
- Per-partner SA needed because provider impersonation is static (`AH/guides/ANALYTICS_HUB.md:75-87`).
- Downstream (outside this repo): a DSH to DWH "lander" and bronze grants; the repo only references it (`AH/guides/ANALYTICS_HUB.md:113-114`). The cited `test_files/...` doc is a workspace file not read (UNVERIFIED).

## 4. How to make the common changes

All edits are in **both** `dev/` and `prd/` as needed (each env has its own copy; there is no shared config). Production requires its own entry.

### 4.1 Add a table to an existing product (outbound)

Touch: `{env}/analytics_hub_partners.tf` only (`AH/guides/PARTNER_OUTBOUND_CONFIG.md:15-19`). Precondition: the DWH table exists and the contract is published to the contracts bucket with its SHA. Entry under `ah_partners.<partner>.products.<product>.tables`:

```hcl
demo_entity = {
  source_layer         = "bronze"
  source_dataset_id    = "bronze_ah_credeq_test"
  source_table_id      = "demo_entity"
  publication_relation = "demo_entity_v1"
  contract_path        = "data_share_contracts/credeq-ah-test/demo-entity/v1.0.0.yaml"
  contract_sha256      = "<64 lowercase hex>"   # value present in the real file
}
```
(`AH/dev/analytics_hub_partners.tf:28-35`). Optional per-table `excluded_origins` overrides the partner one (`:60`).

### 4.2 Onboard a new outbound partner / publish a listing

1. Allowlist the partner Cloud Identity customer ID in `lic-bootstrap` DRS (`AH/guides/PARTNER_OUTBOUND_CONFIG.md:23`; `AH/guides/ANALYTICS_HUB.md:18-20`).
2. Copy the partner block in `{env}/analytics_hub_partners.tf`. Minimal shape (names only, from `AH/dev/analytics_hub_partners.tf:4-39`): keys `exchange_id`, `display_name`, `description`, `primary_contact`, optional `documentation`, `viewer_members`, `excluded_origins`, `subscriber_members`, then `products.<product> = { share_dataset_id, display_name, description, listing_id, listing_display_name, listing_description, restrict_query_result_export, primary_table, tables = {...} }`.
3. Leave `subscriber_members = []` until the partner SA exists, then add `serviceAccount:<name>@<partner-project>.iam.gserviceaccount.com` and apply (`AH/guides/PARTNER_OUTBOUND_CONFIG.md:25`; `AH/modules/analytics_hub/variables.tf:167`).
4. Send the partner the value of output `analytics_hub_listing_resource_names` (`AH/guides/PARTNER_OUTBOUND_CONFIG.md:26`).

Note: the second locals block (`analytics_hub_publications`, `analytics_hub_exchanges`) is copy-pasted per env and needs no edit; it is generic (`AH/prd/analytics_hub_partners.tf:5-52`).

### 4.3 Add an inbound subscription (existing partner SA `ahcdq`)

Touch `{env}/analytics_hub_subscriptions.tf` only. Real minimal entry (`AH/dev/analytics_hub_subscriptions.tf:3-16`): `credeq_cdqsa_lombard = { partner_slug = "credeq", subscriber_sa = "ahcdq", publisher_project_id = "cdq-dev-data-share-afr", publisher_location = "africa-south1", data_exchange_id = "credeq_afr_lombard", listing_id = "cdqsa_lombard", destination_friendly_name = "...", destination_description = "...", linked_dataset_iam = [ { member = "group:gcp-sso-dmt-admins@lombardins.com" } ] }`. `linked_dataset_iam` role defaults to `roles/bigquery.dataViewer` (`AH/modules/analytics_hub_inbound/variables.tf:40-43`). The partner must first grant `ahcdq` on its listing (`AH/guides/ANALYTICS_HUB.md:121`).

### 4.4 Onboard a new inbound partner organisation (new subscriber SA)

Guide steps (`AH/guides/ANALYTICS_HUB.md:77-84`), mapped to code:
1. Project factory: new `ah<code>` SA in DSH yaml with `bigquery.user` and TokenCreator for dppf/bootstrap (see `lic-data-platform-project-factory/data/projects/dev/dev-dmt-dp-dsh.yaml:126-138`). Outside this repo.
2. Add `"ah<code>"` to `ah_inbound_subscriber_sa_names` in `{env}/main.tf` (`:35`).
3. Add `provider "google" { alias = "ah_inbound_ah<code>" ... impersonate_service_account = local.ah_inbound_subscriber_emails["ah<code>"] }` to `{env}/providers.tf` (pattern `:24-28`).
4. Add `module "ah_inbound_ah<code>"` to `{env}/inbound.tf` (copy `AH/dev/inbound.tf:1-14`) and add it to the `merge(concat(...))` output expression (`:16-22`; **not** automatic, UNVERIFIED that the guide mentions it).
5. Add subscription rows with `subscriber_sa = "ah<code>"`.

The guide says the `ahacme` blocks are "commented" and can be copied (`AH/guides/ANALYTICS_HUB.md:86-87`); no such comments exist in the repo (see section 11).

### 4.5 Add or remove a viewer / subscriber

`viewer_members` and `subscriber_members` in the partner block. These are authoritative IAM bindings (see section 9).

## 5. Environments, branches, deploy

- Two roots, `dev/` and `prd/`, each with its own state: `gs://lic-data-platform-resources`, prefix `analytics-hub/dev` / `analytics-hub/prd` (`AH/README.md:7-9`; `AH/dev/main.tf:6-10`; `AH/prd/main.tf:6-10`). The same bucket as resources, different prefixes. Bucket owned by `lic-resman` (`AH/guides/AH_REPO_OWNERSHIP_AND_CONNECTIONS.md:25`).
- Backend impersonation: dev `lic-dev-resman-dppf-0@lic-prd-iac-core-0`, prd `lic-prd-resman-dppf-0@lic-prd-iac-core-0` (`AH/dev/main.tf:9`, `AH/prd/main.tf:9`).
- Pipelines are defined in `lic-cicd-pipelines/main.tf`: `lic-dp-ah-dev-pipeline` with `iac_code_path = "dev/"` and `lic-dp-ah-prd-pipeline` with `iac_code_path = "prd/"`; both `repository = "lic-data-analytics-hub"`, `branch = "main"`, module `lic-cicd-module-iac-pipeline` `?ref=v4.0.3`, trigger gen2, timeout 3600s, Sonar key `lombardinsurance_lic-data-analytics-hub`, `terraform_providers_cache = "lic-prd-gcp-dp-tf-cache-0"` (`lic-cicd-pipelines/main.tf:1209-1274`). Both run as `lic-prd-bootstrap-0@lic-prd-iac-core-0` (`:1228,1261`). The trigger descriptions say "IaC plan and deploy trigger" (`:1224,1257`). The prd pipeline `depends_on` the dev pipeline (`:1269-1272`). Dev pipeline registers the repo on the connection (`create_repository = true`, `:1222`).
- What a merge to `main` does: both pipelines are configured with `branch = "main"`, so a push/merge to main triggers dev and prd. Whether plans are separate from apply, whether apply needs approval, and what a PR triggers are all in the module source, which was **not available: UNVERIFIED**. There are no `release/*` branches for this repo (remote branches are only `main` and `feature/*`, `AH/.git/packed-refs`). Both envs deploy from the same branch, so there is no promotion gate in git between dev and prd (inferred from `branch = "main"` twice).
- Terraform `>= 1.9.5`; provider `>= 6.20.0, < 7.0.0` (`AH/dev/providers.tf:2-14`). `.terraform.lock.hcl` is git-ignored (`AH/.gitignore:4`), so provider versions float inside the range.
- `deletion_protection` default `true` in both envs (`AH/dev/variables.tf:11-14`); no tfvars checked in.
- Code owners: `*` -> four users; they must approve PRs "when require_code_owner_review is enforced" (`AH/.github/CODEOWNERS:1-3`). Whether the rule is enforced: UNVERIFIED.
- Go-live apply order (done-state UNVERIFIED): lic-github-org, link Cloud Build connection, lic-cicd-pipelines, apply this stack, cleanup PR in resources (`AH/README.md:30-36`). Resources is already on `>= 5.45.2, < 6.0.0` (`lic-data-platform-resources/providers.tf:24`).

## 6. Identity, IAM and security

Service accounts / principals:

| Principal | Role / purpose | Evidence |
| --- | --- | --- |
| `lic-{dev,prd}-resman-dppf-0@lic-prd-iac-core-0` | Terraform state backend identity | `AH/dev/main.tf:9`, `AH/prd/main.tf:9` |
| `lic-prd-bootstrap-0@lic-prd-iac-core-0` | Pipeline runner (both envs) | `lic-cicd-pipelines/main.tf:1228,1261` |
| `ahcdq` (`<env>-dmt-dp-dsh/ahcdq`) | Inbound subscriber, impersonated by the `ah_inbound_ahcdq` provider. In the factory it has `roles/bigquery.user` AND `roles/analyticshub.subscriptionOwner` on DSH; TokenCreator on it for dppf + prd bootstrap | `AH/dev/providers.tf:24-28`; `lic-data-platform-project-factory/data/projects/dev/dev-dmt-dp-dsh.yaml:83-86,133-138`; prod yaml `:83-86,131-136` |
| `group:gcp-sso-dmt-admins@lombardins.com` | Exchange viewer (dev outbound), linked dataset viewer (inbound); in factory `roles/analyticshub.admin` on DSH | `AH/dev/analytics_hub_partners.tf:10`; `AH/dev/analytics_hub_subscriptions.tf:13`; factory dev yaml `:41-42` |
| `lic-{dev,prd}-dmt-dp-dwh-dbt@...` | Reads the linked dataset (dbt) | `AH/dev/analytics_hub_subscriptions.tf:14`, `AH/prd/analytics_hub_subscriptions.tf:14` |
| Partner subscriber SA (dev) `dev-subscriber-sa@cdq-dev-data-share-afr` | `roles/analyticshub.subscriber` on the listing | `AH/dev/analytics_hub_partners.tf:12-14`; `analytics_hub_resources.tf:140` |

Who can subscribe (outbound): only members in `subscriber_members` (group, user or serviceAccount principals, regex `^(group|user|serviceAccount):\S+$`, `AH/modules/analytics_hub/variables.tf:187-200`). Allowlist also depends on org policy Domain Restricted Sharing: the partner Cloud Identity customer ID must be in `lic-bootstrap` (`AH/guides/ANALYTICS_HUB.md:18-20`; project IDs are not valid there). The actual allowlist content was not read.

What partners can see: only the authorized views in `share_*`, no DWH IAM (`AH/guides/AH_REPO_OWNERSHIP_AND_CONNECTIONS.md:123`). Views exclude rows whose origin column matches `excluded_origins` (loop prevention, `AH/modules/governed_bigquery_publication/main.tf:82`). Origin column must be non-nullable and `SELECT *` is blocked (`:147-160`). Listings restrict query result export by default (`restrict_query_result_export` default `true`, `AH/modules/analytics_hub/variables.tf:134`); the dev Credeq test sets `false` (`AH/dev/analytics_hub_partners.tf:24`). `log_query_user_email` must stay `false` "until privacy approves" (`variables.tf:150-156`).

Policy tags / masking: the module has `masked_reader_tags` and `fine_grained_reader_tags` and outputs handoff maps for `lic-data-platform-resources` governance (`AH/modules/analytics_hub/outputs.tf:26-34`). But `data_catalog_tags` defaults to `{}` and the env roots do not pass it (`AH/dev/main.tf:63-74`), and tags must be in that map (`variables.tf:202-224`). Result: as wired, any non-empty tag list fails validation, so no masking or fine-grained policy-tag access is granted via this repo. The partner-block expansion never sets those tags (`AH/dev/analytics_hub_partners.tf:76-86`). Resources governance says AH policy-tag subscribers are "owned by lic-data-analytics-hub" (`lic-data-platform-resources/data_governance_resources.tf:85`), but the code in that range merges only external-consumer and data-share maps (`:86-94`); whether it consumes AH outputs: UNVERIFIED. Interview doc claims masking and column-level security carry to subscribers (`docs/2026-06-25-gcp-cloud-engineer-interview-questions.md:675`), which is design commentary, not verified here.

Things that widen access:
- `linked_dataset_iam.role` may be `roles/bigquery.dataEditor` as well as `dataViewer`/`metadataViewer` (`AH/modules/analytics_hub_inbound/variables.tf:74`).
- Adding members to `viewer_members` or `subscriber_members` (exchange visibility / listing subscribe).
- Setting `restrict_query_result_export = false` (`AH/dev/analytics_hub_partners.tf:24`).
- Adding a view of a new source table adds an authorized-view entry on that DWH dataset (`.../main.tf:164-175`).
- Guide rule: do not grant TokenCreator on partner `ah*` SAs to developer groups, do not reuse DSH `rw`/`ro` (`AH/guides/ANALYTICS_HUB.md:110-111`).
- `ahcdq` has `subscriptionOwner` in the factory yaml; the AH guides say only `bigquery.user` (section 11).

## 7. Naming conventions and validation rules (enforced in code)

Outbound, `modules/analytics_hub/variables.tf`:
- Publication dataset id `^share_[a-z][a-z0-9_]*$`, <= 1024 chars, >= 1 view; one dataset id per publication (`:79-94`); also checked in `governed_bigquery_publication/variables.tf:8-17` and by preconditions (`analytics_hub_resources.tf:123`, `.../main.tf:26`).
- `source_layer` in `bronze|silver|gold`; source dataset/table/relation `^[A-Za-z_][A-Za-z0-9_]*$`; `contract_path` `^data_share_contracts/[a-z0-9-]+/[a-z0-9-]+/v[0-9]+\.[0-9]+\.[0-9]+\.yaml$`; `contract_sha256` `^[0-9a-f]{64}$`; `excluded_origins` non-empty (`:96-110`).
- Exchange id `^[A-Za-z][A-Za-z0-9_]*$` (`:142-148`). Listing must reference a publication dataset and a view with the same contract path and SHA (`:170-185`). Members must be group/user/serviceAccount (`:187-200`).
- Contract content checks (plan-time preconditions on each view): SHA of the fetched object equals the pin; `major_version` in YAML equals the major in the path; >= 1 named field; fields are BQ identifiers and unique (case-insensitive); `primary_key`, `delta_column`, `origin_column` are contract fields; origin column non-nullable; source project equals the DWH project; no `*` in query (`governed_bigquery_publication/main.tf:107-160`).

Inbound, `modules/analytics_hub_inbound/variables.tf`:
- `subscriber_sa` `^ah[a-z0-9]{2,28}$` (`:21-24`); subscription map key and `partner_slug` `^[a-z][a-z0-9_]*$`; destination (if set) `^bronze_[a-z][a-z0-9_]*$`; exchange and listing ids `^[A-Za-z][A-Za-z0-9_]*$`; publisher project id `^[a-z][a-z0-9-]{4,28}[a-z0-9]$` (`:48-67`).
- `linked_dataset_iam` role in `dataViewer|metadataViewer|dataEditor` (`:69-79`).
- Every subscription's `subscriber_sa` must equal the module's (`check`, `main.tf:28-33`) and be registered at the root (`check`, `dev/main.tf:56-61`).
- Convention (guide): SA names `ah` + short partner code; linked dataset `bronze_<map_key>` (`AH/guides/ANALYTICS_HUB.md:59,108`). Listing dataset must be a dedicated `share_*`; REST `data_share_destination` datasets and their SAs are never reused (`:51-52`).

## 8. Tests, checks and CI gates

- **Tests: none in the repo** (no test dirs, no tftest, no CI files; section 0). Sonar is configured in the pipeline module call (`lic-cicd-pipelines/main.tf:1230`); its quality gate: UNVERIFIED.
- Built-in Terraform checks: variable `validation` blocks, resource `precondition`s and two `check` blocks (sections 3 and 7). Note: Terraform `check` blocks report warnings, not errors (Terraform language behavior; UNVERIFIED for this repo's Terraform version `>= 1.9.5`). So an unregistered `subscriber_sa` may produce only a warning, and that subscription would silently not be created (it is excluded from every `ah_subscriptions_by_sa`, `AH/dev/main.tf:42-48`).
- Contract preconditions need the contracts bucket at plan time (data source read), so a complete plan needs cloud access.
- Local without cloud: `terraform fmt -check -recursive` works offline. `terraform init -backend=false` needs to download providers (network), and `terraform validate` needs init; both are untested here and I did not run them (rules forbid it). Variable validations only fire at plan/validate with real values; the module's validations can be exercised with a local test harness, but none ships. A real `plan` needs the state bucket, project-factory outputs bucket and contracts bucket (`AH/dev/main.tf:6-21`). UNVERIFIED which of `.trunk` linters the owner uses; `# trunk-ignore` comments suggest Trunk (`AH/modules/governed_bigquery_publication/main.tf:1`).

## 9. Invariants and traps

1. **Publication key / share dataset.** Key `${partner}_${product}` is the `module.governed_bigquery_publication[...]` address; `share_dataset_id` is the dataset id. Renaming either destroys and recreates the dataset and views (`AH/guides/PARTNER_OUTBOUND_CONFIG.md:30-35`; `AH/dev/analytics_hub_partners.tf:44-47`). Dataset has `delete_contents_on_destroy = !deletion_protection` (false while protection is on) (`governed_bigquery_publication/main.tf:10`).
2. **Exchange and listing keys.** Exchange map key = `exchange_id`; listing key = `exchange/listing` (`analytics_hub_resources.tf:6-15,67-69,97-98`). Both resources have `prevent_destroy = true` (`:78-80,119-121`): a rename or removal makes the plan fail instead of silently destroying; it must be handled with `moved` blocks or state surgery. The dev partner note says "Tear down after Credeq revoke/delete cycle" (`AH/dev/analytics_hub_partners.tf:9`), which requires removing `prevent_destroy` first. A migration path is UNVERIFIED.
3. **View key.** `tables.<table>` key renames recreate that view and its `google_bigquery_dataset_access` authorization (`AH/guides/PARTNER_OUTBOUND_CONFIG.md:34`). Views have `deletion_protection` per variable (`main.tf:93`).
4. **`google_bigquery_dataset_access` cannot adopt existing entries.** The DWH view authorization uses this type (`governed_bigquery_publication/main.tf:164-175`). The master instruction records an incident where this type failed with "existing object already found" when replacing `google_bigquery_dataset_iam_member` (`~/.claude/CLAUDE.md`, 2026-12-03, t-9120b283). Do not move this resource to a different type, and do not also manage the same view authorization from resources. The same type is used by REST data share in resources (`lic-data-platform-resources/data_share_resources.tf:591`, `data_warehouse_resources.tf:142`). Whether the DWH source datasets declare inline `access` blocks that could conflict: UNVERIFIED.
5. **Authoritative IAM bindings.** `..._exchange_iam_binding` (role `analyticshub.viewer`) and `..._listing_iam_binding` (role `analyticshub.subscriber`) replace the full member list for that role (`analytics_hub_resources.tf:83-95,129-142`). Manual grants in the console are removed on next apply. Members are sorted.
6. **Subscription key = linked dataset name.** Default dataset is `bronze_<map_key>` (`analytics_hub_inbound/main.tf:6-9`). Renaming the key or `destination_dataset_id` re-subscribes into a new dataset; downstream landers/dbt that read `bronze_credeq_cdqsa_lombard` would break (naming per `AH/guides/ANALYTICS_HUB.md:94-95,108`).
7. **`linked_dataset_iam` keys include list index** (`"${sub}|${member}|${role}|${idx}"`, `analytics_hub_inbound/main.tf:11-20`). Reordering or inserting entries changes keys and recreates IAM members (brief gap in access). Inferred from the code.
8. **Module `count`.** `module.ah_inbound_ahcdq` exists only when `ahcdq` has >= 1 subscription (`AH/dev/inbound.tf:3`). Emptying the map destroys the module and the subscription (unsubscribes).
9. **Subscriber SA registry.** An SA used in a subscription must be in `ah_inbound_subscriber_sa_names`, have a provider alias and a module; otherwise the subscription is silently skipped (see section 8). The provider alias reads `local.ah_inbound_subscriber_emails["ahcdq"]` from `service-accounts.json`, so if the project factory key `<env>-dmt-dp-dsh/ahcdq` disappears, every plan in that root fails (`AH/dev/providers.tf:27`, `AH/dev/main.tf:37-40`).
10. **Contract SHA pin.** If the contract object in GCS changes, or the pin is stale, plan fails on the precondition (`governed_bigquery_publication/main.tf:107-111`). Breaking changes require a new major listing (`analytics_hub_resources.tf:28`); the path major must equal the YAML `major_version` (`main.tf:113-117`).
11. **Provider ceiling.** Roots and modules are pinned `>= 6.20.0, < 7.0.0` (`providers.tf`); resources must stay `< 6.0.0`. Do not import AH resources back into resources (`lic-data-platform-resources/providers.tf:19-25`). `.terraform.lock.hcl` is ignored, so provider versions are not locked in git.
12. **Shared state bucket.** Same bucket as resources; keep prefixes `analytics-hub/dev|prd` distinct (`AH/README.md:8-9`).
13. **Per-env duplication.** `dev/` and `prd/` are separate copies. A fix in one is not in the other. The `analytics_hub_partners.tf` expansion locals are duplicated (`AH/dev/analytics_hub_partners.tf:42-89` vs `AH/prd/analytics_hub_partners.tf:5-52`). Do not assume prd mirrors dev: prd has no outbound partners but a live inbound Credeq PROD subscription (`AH/prd/analytics_hub_subscriptions.tf:3-16`).
14. **Hardcoded ids.** Contracts bucket, `dsh_sa_prefix`, factory output bucket (`AH/dev/main.tf:32-33`, `AH/dev/variables.tf:22-25`).
15. **Do not reuse** a REST `data_share_destination` dataset or runtime SA for a listing (`AH/guides/ANALYTICS_HUB.md:51-52`); listing preconditions enforce `share_*`.

## 10. Recent history since 2026-09-01

`git log` could not be run (approval required, see section 0). What can be stated with evidence:
- `2026-12-03`: local clone created at 8222057, then fast-forwarded to `2bcca33` (reflog epoch 1796307736 to 1796338082, `AH/.git/logs/HEAD:1-2`; `origin/main` fetch also moved 8222057 to 2bcca33, `AH/.git/logs/refs/remotes/origin/main:1`). Timestamps converted from epoch; content of the 8222057..2bcca33 range UNVERIFIED.
- Mid-Nov 2026 (`16 Nov`): AH split into its own repo with dev/prd IaC pipelines (`docs/2026-06-25-gcp-cloud-engineer-interview-questions.md:671-672`). Date from a doc, no sha.
- Branch names imply the work sequence (initial scaffold, Credeq dev outbound test, impersonation, dbt linked-dataset access, optional-destination validation, publication fixes, prod subscription, partner config pattern); no shas verified except tips in `packed-refs` (e.g. `659df9f` ahcdq-subscribe-impersonation, `d880a5b` dbt-linked-dataset-access, `e6faf05` credeq-prod-ah-subscription, `c73b8b2` fix-optional-destination-validation, `a6e87fd` fix-publication-contains-null, `9aa68b9` initial-scaffold-credeq-dev, `2e3d708` credeq-ah-dev-outbound-test; `AH/.git/packed-refs:2-8`). Whether each is merged: UNVERIFIED.

A follow-up with working `git log --since=2026-09-01` is needed to complete this section.

## 11. Contradictions between docs and code, and open questions

1. **Missing `ahacme` blocks.** Guide says "Copy the commented `ahacme` blocks when the next org onboards" (`AH/guides/ANALYTICS_HUB.md:86-87`). No `ahacme` text exists in code or comments; only the guide mentions it (grep). New partners have to be written by hand.
2. **File name in resources guide.** Resources says AH has `dev|prd/analytics_hub.tf` (`lic-data-platform-resources/guides/ANALYTICS_HUB.md:9`). The AH repo has `analytics_hub_partners.tf`, `analytics_hub_subscriptions.tf`, `main.tf` and `inbound.tf`; no `analytics_hub.tf`. AH's own ownership guide also names `analytics_hub_resources.tf` and `analytics_hub_subscriptions.tf` at "root" (`AH_REPO_OWNERSHIP_AND_CONNECTIONS.md:160-161`), but `analytics_hub_resources.tf` is in `modules/analytics_hub/` and `analytics_hub_subscriptions.tf` is per-env, not the inbound module.
3. **`ahcdq` roles.** Guides: factory gives `ahcdq` `bigquery.user` (and TokenCreator for dppf/bootstrap) (`ANALYTICS_HUB.md:21-24`; resources README `:372`: "`roles/bigquery.user` only"). Factory yaml also grants `roles/analyticshub.subscriptionOwner` to `ahcdq` (dev yaml `:83-84`, prod yaml `:83-84`). Docs are stale or incomplete.
4. **Environment label.** Module doc says `environment` is "development or production" (`AH/modules/analytics_hub/variables.tf:17`); roots pass `"dev"`/`"prd"` (`AH/dev/main.tf:68`), so dataset labels carry `dev`/`prd`.
5. **"Apply in this repo".** The operator guide speaks of `terraform apply in this repo` (`PARTNER_OUTBOUND_CONFIG.md:19`); in practice apply is by Cloud Build pipelines on `main` (`lic-cicd-pipelines/main.tf:1209-1274`); exact flow UNVERIFIED.
6. **Policy tags handoff.** Guides say policy-tag IAM for subscribers is handed to resources governance (`variables.tf:46-52`; `ANALYTICS_HUB.md:41`), while resources governance says it is "owned by lic-data-analytics-hub" (`data_governance_resources.tf:85`). Nobody visibly applies it; and `data_catalog_tags` is not wired from the roots (section 6). Open question: who grants masked-reader access to AH subscribers if a partner needs it?
7. **README "Does not own ... DWH data plane"** is correct, but `bronze_ah_credeq_test.demo_entity` (the dev outbound source, `AH/dev/analytics_hub_partners.tf:30-32`) was not found in `lic-data-platform-resources`; its owner is UNVERIFIED.
8. **Dev test teardown vs `prevent_destroy`** (section 9, item 2).
9. **Open questions:** dirty/clean status of the working tree; full history since 2026-09-01; pipeline behavior on PR vs merge (plan-only vs apply, approvals); whether Sonar gates; whether `check` failures block the pipeline; whether the DRS allowlist has the Credeq customer ID (guide gives it, `ANALYTICS_HUB.md:20`); contents of the in-flight remote branches; whether the `test_files/*` workspace docs referenced by the guides exist (`AH/guides/ANALYTICS_HUB.md:114,131`).
