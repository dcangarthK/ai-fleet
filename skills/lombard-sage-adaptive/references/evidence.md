# Digest: Sage Intacct and Workday Adaptive integrations, as built

## Contents
- 0. Provenance and limits
- 1. What it is and where it sits
- 2. Repo/file layout
- 3. How it works end to end (3A CCDS, 3B Platform)
- 4. How to make the common changes
- 5. Config keys/contracts
- 6. Environments, branches and deploy path
- 7. IAM, service accounts, secrets
- 8. Invariants and traps
- 9. Tests and local validation
- 10. In-flight work and doc/code contradictions
- 11. Stale or wrong claims in lic-cursor-rules for this area
- 12. Open questions (UNVERIFIED)

Evidence digest for an agent skill. Citations are `repo/path:line`. `CCDS/` = `lic-data-ccds-integration`; `ORCH/` = `gcp-data-platform/lic-data-orchestration`; `API/` = `gcp-data-platform/lic-data-api-ingestion`; `CON/` = `gcp-data-platform/lic-data-contracts`; `L/docs` = `/Users/duncansynthesis.co.za/lombard/docs`. Anything not confirmed is UNVERIFIED.

Two distinct things: **(A) CCDS** (Intacct REST -> JS inside Adaptive Integration, no BigQuery) and **(B) platform** (Adaptive and Intacct as API-ingestion sources on GCP, into bronze BigQuery).

## 0. Provenance and limits
Read (all under `/Users/duncansynthesis.co.za/lombard`):
- CCDS (checkout `feature/CIM-667`, 17 uncommitted files: **IN FLIGHT**; which 17 files is not known to me, so any file below may be uncommitted): `CCDS_BUSINESS_RULES.md` (1-150, 715-760), `adaptive-ccds-scripts/MergedIntacctCCDSEnriched.js` (35-54, 165-240, 300-330, 815-890 + greps), `MergedIntacctConfigEnriched.js` (24-64, 170-209 + greps), `AUTHENTICATION.md` (greps), `IMPLEMENTATION_PLAN.md` (greps), `ccds-local-test/README.md` (1-90), greps of the harness `.js`, a grep of `prod/*`.
- Platform: `ORCH/dags/adaptive_api_ingestion.py` (1-110), `sage_intacct_api_ingestion.py` (1-90), `ORCH/dags/api_ingestion_configs/adaptive/{source_config,export_data}.yaml`, `sage-intacct/{source_config,journal_entry_lines}.yaml`, `ORCH/dags/utils/run_gate.py` (grep + 99-135, 345-378), `ORCH/scripts/generate_api_source_ingestion_dags.py` and `validate_api_ingestion_configs.py` (grep only), `API/docs/confluence/06.3-adaptive.md`, `06.2-sage-intacct.md` (28-36, 125-138), `04.1-onboard-a-source-or-endpoint.md` (80-121), `08.1-security-and-governance.md` (74-107), `lic-data-platform-resources/{dev,prd}/main.tf` (grep, prd 259-270), `lic-cursor-rules` grep.
- NOT read: `/Users/duncansynthesis.co.za/lombard/intacct` and `ccds-local-test/config.json` (forbidden); output/data files; `MergedIntacctTransformEnriched.js` rules in detail; `MAPPINGS_AND_TRANSFORMS.md`; `DATA_DICTIONARY.md`; adapter/auth python source in `API/src/api_ingestion/` (only listed); `API` tests (only listed); contract YAML contents; `ORCH/tests`; `L/docs` run-gate docs (grep found only Semarchy/interview material, nothing on Adaptive/Intacct gating).
- **`API/` checkout is `feature/semarchy-ingestion` with 8 uncommitted files (IN FLIGHT)**; `ORCH/` and `CON/` are `release/1.2` clean. `lic-data-dbt` is a stale 2025-10 checkout: grep for adaptive|intacct found **no match** there (UNVERIFIED that no consumer exists on newer branches).

## 1. What it is and where it sits
**(A) CCDS.** A JavaScript script trio pasted into Adaptive's integration UI; it authenticates to Intacct REST, pulls posted GL lines, applies Finance rules and lands staging tables the Adaptive loader maps (`CCDS/CCDS_BUSINESS_RULES.md:23-44`). Pasted into Adaptive by hand: `CCDS/adaptive-ccds-scripts/IMPLEMENTATION_PLAN.md:151`, `CCDS/README.md:15`. It sits **outside** the GCP pipeline: the scope doc calls the BigQuery pipeline production and the CCDS a parallel spike (`lic-cursor-rules/domains/data-platform/docs/history/2026-06-24-ccds-sage-intacct-adaptive-scope.md:75-79,379`, dated 2026-06-24 and says "No script written yet" at line 13: stale, see section 11). `CCDS_BUSINESS_RULES.md:7` says the Merged scripts are "implemented in the live CCDS".

**(B) Platform.** Generated Airflow DAGs `adaptive-api-ingestion` and `sage-intacct-api-ingestion` fan out Cloud Run jobs (`api_ingestion` engine) that pull vendor APIs to GCS raw, then load `bronze_adaptive.*` / sage bronze tables (`ORCH/dags/adaptive_api_ingestion.py:43-45,78`; `API/docs/confluence/06.3-adaptive.md:114-117`). Adaptive is a **source** here (export planning/actuals out of Adaptive), Intacct likewise. Direction is opposite to CCDS (CCDS pushes Intacct into Adaptive). The two pipelines are independent code.

Prod deployment: `adaptive` is in prd `api_data_sources`, `sage-intacct` is **not** (`lic-data-platform-resources/prd/main.tf:261-266`; dev lists both, `dev/main.tf:260-265`). That repo checkout is `feature/semarchy-data-load-tests` (IN FLIGHT), so main may differ.

## 2. Repo/file layout
| Path | What | Cite |
|---|---|---|
| `CCDS/adaptive-ccds-scripts/MergedIntacct{Config,Transform,CCDS}Enriched.js` | Canonical trio per business rules; adds `investment_for_adaptive` and retained-income overlay | `CCDS_BUSINESS_RULES.md:9-19`; `MergedIntacctCCDSEnriched.js:47,63` |
| `.../Intacct{Config,Transform,CCDS}Enriched.js` | Older "Enriched" trio. Business rules say do NOT use as baseline | `CCDS_BUSINESS_RULES.md:17-19` |
| `.../*_no_state_filtering.js` | Variant without state filter (not opened beyond file list) | file list; UNVERIFIED purpose |
| `.../IntacctCCDS.js`, `IntacctTransform.js` | Base pair (README documents Base+Enriched pairs) | `README.md` (not re-read); file list |
| `.../prod/intacct_adaptive_integration/{config,transform,ccdenriched}`, `prod/engineers_testing/{config,transformations,ccdsenriched}` | Extension-less copies; `ccdenriched` has `outputs` WITHOUT `investment_for_adaptive` (older than Merged) | `prod/intacct_adaptive_integration/ccdenriched:65` |
| `.../backup-scripts-adaptive-28-7/`, `adaptive-ccds-scripts copy/` | Backups/copies | file list |
| `.../AUTHENTICATION.md`, `IMPLEMENTATION_PLAN.md`, `MAPPINGS_AND_TRANSFORMS.md`, `DATA_DICTIONARY.md`, `RETAINED_INCOME_PLAN.md`, `CONFIG_DATE_OVERRIDE_HOWTO.md`, `OPENING_BALANCE_PLAN.md`, `FINANCE_DATA_CHECKS.md` | Docs/plans | file list |
| `CCDS/CCDS_BUSINESS_RULES.md` | Solution-baseline rules (wins over plans) | `:758-759` |
| `CCDS/ccds-local-test/` | Node harness: `run-export.js`, `ob-post-run-export.js`, `ob-post2-export.js`, `ai-shim.js`, `context.js`, `test-*.js`; `config.json` is secret (not read), `config.example.json` exists | `ccds-local-test/README.md:1-45` |
| `ORCH/dags/adaptive_api_ingestion.py`, `sage_intacct_api_ingestion.py` | Generated DAGs, "DO NOT EDIT" | `:1-5` |
| `ORCH/dags/api_ingestion_configs/{adaptive,sage-intacct}/` | `source_config.yaml` (schedule + gate) + one YAML per resource | `04.1:106-107` |
| `ORCH/dags/utils/run_gate.py`, `run_gate_calendar.yaml` | Gate predicates; ZA holiday overrides | `run_gate.py:40,164-200,345-364` |
| `ORCH/scripts/generate_api_source_ingestion_dags.py`, `validate_api_ingestion_configs.py` | Generator + validator | grep |
| `CON/api_data_contracts/adaptive/{accounts,export_data,levels,versions}.yaml`; `.../sage-intacct/*.yaml` (about 38 incl. companions, e.g. `journal_entry_lines.yaml`) | Bronze contracts | Glob |
| `API/src/api_ingestion/{adapters/adaptive_*.py, auth/{adaptive_credentials,sage_xml_session,oauth2}.py, scope_discovery/adaptive_*.py, paginators/{body_offset,adaptive_streaming}.py}` | Engine pieces | Glob; behaviour UNVERIFIED (docs only) |

## 3. How it works end to end
### 3A. CCDS (Intacct -> Adaptive)
1. Adaptive calls the three scripts; **each declared table is imported in an isolated script context**, so every ON table repeats its own Intacct JE pull (`CCDS/adaptive-ccds-scripts/IMPLEMENTATION_PLAN.md:107,124`; `CCDS_BUSINESS_RULES.md:131-132`).
2. **Auth.** `AUTH_MODE = 'inscript'` default (`MergedIntacctCCDSEnriched.js:183`): the script mints its own Intacct OAuth token (`client_credentials` + `username`, scope `offline_access`) from Data Source Settings (`Client ID`, `Client Secret`, `Username`, `Token URL`, `Scope`) falling back to a `TOKEN` block (`:184-203`). The `attached` path (`ai.https.authorizedRequest`, `:236-237`) is documented as failing with GW-0034 (`:176-179`). `AUTHENTICATION.md:46-75` agrees; `ccds-local-test/README.md:155` mentions `ai.authorizedRequest` as the Adaptive path (wrong/stale; trust code).
3. **Query.** POST `BASE_URL + /services/core/query` with body `{object, fields, start, size, filters, orderBy}`; pages of `pageSize: 2000` (config `MergedIntacctConfigEnriched.js:24`); loop stops when a page is short (`MergedIntacctCCDSEnriched.js:311-327`). Pagination is `start`/`size` in the JSON body (1-based `start`).
4. **Filters** (`jeFilters`, `:822-850`): `entryDate >= start`, `entryDate <= end`; JE Start/End Date settings win, else the fiscal window (`fyEndMonth: 6`, `months: 12`) (`MergedIntacctConfigEnriched.js:44`; `CCDS_BUSINESS_RULES.md:84-87`); state filter from `stateFilter` (default `['posted']`; only `journal_entry_lines` may widen, calc tables are rail-forced to posted-only) (`Config:46-54`; `CCDS:856-880`); `$ne journalEntry.glJournal.id` for each of `excludeGlJournals` (default `['FAT']`) (`CCDS:842-847`). Posted-only reason: drafts broke tie-out (`Config:47-49`).
5. **Opening-balance seed**: aggregate query `sum:txnAmount` grouped by account/department/txnType/employee/class/ADAPTIVE_INVEST_MODEL over the previous financial year, `state: 'posted'` (`CCDS:46`, `:417-420`). `IMPLEMENTATION_PLAN.md:126` says the core query "has no GROUP BY/SUM": contradicted by the code (section 10).
6. **Transform** (rulebook in `MergedIntacctTransformEnriched.js`; rules summarised at `CCDS_BUSINESS_RULES.md:30-41`): sign by account type, treaty-year account suffix, swinger `_A`/`_L`, BS closing vs IS movement, opening seed, retained-income overlay (`retainedIncome` config `CCDS:47`; account objects `closedToAccount`/`closingAccount` `:483`), month spine to fiscal year end.
7. **Tables** (default emit, `CCDS_BUSINESS_RULES.md:115-120`, `Config:178-183`): `gl_for_adaptive` ON (primary load table), `investment_for_adaptive` ON (IS only, fund grain), `journal_entry_lines` OFF, `consolidated` OFF. Override per table with Data Source Setting `Emit <tableId>`; the setting wins if the param exists (`CCDS_BUSINESS_RULES.md:124-129`; `Config:173-175`). After any emit change run **Import Structure** (`:131`).

### 3B. Platform (Adaptive / Intacct -> bronze)
1. Generator reads each `ORCH/dags/api_ingestion_configs/<source>/source_config.yaml` and renders `dags/<source>_api_ingestion.py` (`generate_api_source_ingestion_dags.py:98-105,139-175`).
2. DAG: schedule dev `0 6 * * *`, prod `0 4 * * *`, `catchup=False`, `max_active_runs=1`, created paused (`adaptive_api_ingestion.py:47-87`).
3. **Run gate (adaptive only)**: first task `run_gate` is `@task.short_circuit` (`:100`). Config: `business_day_of_month`, dev **18th**, prod **8th** business day, `holiday_calendar: ZA`, `applies_to_period: previous_month`, tz `Africa/Johannesburg`, `allow_manual_force_run: true` (`adaptive/source_config.yaml:8-30`; rendered `adaptive_api_ingestion.py:52-70`). Manual and backfill runs bypass the gate when force is allowed (`run_gate.py:121-124`). Holidays = `python-holidays` plus `run_gate_calendar.yaml` extras/suppressions (`run_gate.py:352-364`). Rationale: pull after month-end close (`06.3-adaptive.md:94-97`). `sage-intacct` has **no** run gate (`sage-intacct/source_config.yaml:1-14`; DAG has no gate import, `sage_intacct_api_ingestion.py:1-52`).
4. Adaptive: `fetch_scopes` calls Adaptive `exportVersions` inside the DAG run (Composer SA) and fans out one Cloud Run run per ACTUALS/PLANNING importable version into `export_data`; metadata resources `accounts`, `levels`, `versions` are full snapshots (`06.3-adaptive.md:53-61,99-101`; `export_data.yaml:20-25`). XML request body from Jinja template `adaptive/exportData.xml.j2` (in engine repo) with business-owned account filter list `adaptive_export_data.accounts` (`export_data.yaml:17-19,46-75`). All Adaptive loads are `load_strategy: full`, no watermark (`export_data.yaml:4`; `06.3:103-108`).
5. Intacct: POST `/services/core/query`, JSON body templated with `{{ watermark }}`, `{{ page_state.start }}`, `{{ page_state.size }}` placeholders; `body_offset` paginator page 2000; incremental on `audit.modifiedDateTime` (`journal_entry_lines.yaml:12-46`). Seven parents incremental, companions full (`06.2-sage-intacct.md:91-93`). Contract mode (`journal_entry_lines.yaml:65`).
6. Output: GCS `api/<source>/<source>/<scope>/<date>/...`; BigQuery `bronze_<source>.<table>`; adaptive autodetect + `ALLOW_FIELD_ADDITION`, sage contract-mode (`06.3:114-117`; `journal_entry_lines.yaml:65`).

## 4. How to make the common changes
| Change | Files to edit | Real cited example / notes |
|---|---|---|
| **Add a field or dimension to the CCDS** | `MergedIntacctConfigEnriched.js` `requiredFields['general-ledger/journal-entry-line']` (and `jelFieldsInvestment` for the fund table, and `groupFields` of `openingBalance` if the opening seed must carry it) then the column mapping/transform in `MergedIntacctTransformEnriched.js`; docs `MAPPINGS_AND_TRANSFORMS.md`, `DATA_DICTIONARY.md`. Re-upload **all three Merged files** (`CCDS_BUSINESS_RULES.md:733`) and run Import Structure | `Config:198-209` lists forced fields, e.g. `journalEntry.glJournal.id` and `dimensions.class.nsp::ADAPTIVE_INVEST_MODEL`; `jelFieldsInvestment` `Config:187-192`; opening groupFields `CCDS:46`. Non-trivial: the mapping file that declares columns was not read (UNVERIFIED location). Investment must stay out of Level actuals grain (`CCDS_BUSINESS_RULES.md:59`) |
| **Add a CCDS table** | Declare in the table list of `MergedIntacctCCDSEnriched.js` and add an `outputs` key in `Config`; add mapping + transform branch | Model: `{ tableId: 'investment_for_adaptive', object: 'investment-for-adaptive', source: 'general-ledger/journal-entry-line', mode: 'investment' }` at `CCDS:63`; default flag `CCDS:72`; `Config:178-183`. Each ON table = own Intacct pull (`CCDS_BUSINESS_RULES.md:131-132`). Missing `outputs` key means ON (`Config:171`) |
| **Change the period** | Prefer Data Source Settings `JE Start Date` / `JE End Date` (no upload); permanent change in `Config` `period` (`months`, `fyEndMonth`) | `Config:44`; `CCDS_BUSINESS_RULES.md:84-99,727-731`. Set BOTH dates for historic tests; opening seed follows the start date (`:90-96`). `months:0` and no dates pulls full history (`Config:39`) |
| **Change the state filter** | `Config` `stateFilter` | `Config:54`; example override in comment `byTable: { journal_entry_lines: 'all' }`. Logic: `CCDS:856-880`. Aggregates and any table with no `State` column cannot widen past posted (`CCDS:854-871`) |
| **Change the run-gate day** | `ORCH/dags/api_ingestion_configs/adaptive/source_config.yaml` `nth_business_day` under the right env; regenerate the DAG with `scripts/generate_api_source_ingestion_dags.py --config_file ...`; validator `validate_api_ingestion_configs.py`; deploy per section 6 | Prod 8 at `adaptive/source_config.yaml:26`, dev 18 at `:11`; rendered `adaptive_api_ingestion.py:56,68`. Add a holiday via `ORCH/dags/utils/run_gate_calendar.yaml` (`run_gate.py:353-364`). Never hand-edit the generated DAG (`:4`) |
| **Add an Adaptive or Intacct endpoint** | Platform flow (`04.1-onboard-a-source-or-endpoint.md:80-100`): bootstrap entry (file in `lic-data-platform-resources/scripts/`, real ones gitignored) -> generate manifest -> emit -> onboard into `ORCH` (`<source>/<resource>.yaml`, regenerated DAG) and `CON` (`api_data_contracts/<source>/<resource>.yaml`) -> PR `feature/*` -> `release/*` (dev) -> `main` (prod). Order: API image, contracts, orchestration (`:115-116`) | Model Intacct config: `sage-intacct/journal_entry_lines.yaml` (fields `:17-38`, pagination `:42-46`, `required_fields` `:49-63`). Model Adaptive: `adaptive/export_data.yaml`. Adaptive is verb-based: a new "endpoint" is a Jinja XML template in the **engine** repo (`06.3:137-138`). Verify entity-gating per endpoint (`06.2:126-129`) |

## 5. Config keys/contracts
| Key | Meaning | Consumed/validated at |
|---|---|---|
| `CONFIG.period.{startDate,endDate,months,fyEndMonth,excludeGlJournals}` | JE window and excluded GL journals | `Config:44`; `CCDS:822-850` |
| `CONFIG.stateFilter.{defaultStates,byTable}` | Source-side state filter | `Config:54`; `CCDS:856-880` |
| `CONFIG.openingBalance.*` (`enabled,groupFields,amountField,state,size,startDate,endDate`) | Previous-FY seed | `CCDS:46,417-420` |
| `CONFIG.retainedIncome.*` | 212101 overlay | `CCDS:47,155,374` |
| `CONFIG.outputs` and setting `Emit <tableId>` | Which tables land | `Config:178-183`; `CCDS_BUSINESS_RULES.md:124-129` |
| `CONFIG.pageSize` | 2000 | `Config:24`; `CCDS:139` |
| Settings `JE Start Date`, `JE End Date`, `Period Months`, `Base URL` | names read by script | `Config:58` |
| Settings `Client ID`, `Client Secret`, `Username`, `Token URL`, `Scope` | Intacct auth | `CCDS:196-203` |
| `source_config.yaml` `<env>.run_gate.{enabled,type,nth_business_day,holiday_calendar,applies_to_period,timezone,allow_manual_force_run}` | Gate | validated `validate_api_ingestion_configs.py:185-187,239-265`; consumed `run_gate.py:99-134` |
| `source_config.yaml` `<env>.{schedule_interval,concurrency,start_date}` | DAG schedule | `generate_api_source_ingestion_dags.py:164-175`; `validate...:130` |
| Resource YAML `api_config.{auth_secret,auth_type,base_url,endpoint,request_body,pagination,resource_scoping,response}` | Pull definition | `journal_entry_lines.yaml:5-46`; `export_data.yaml:5-25` |
| `bronze_contract.{data_contract,required_fields,quarantine_threshold_pct,schema_mode}` | Contract binding | `journal_entry_lines.yaml:47-65` (`schema_mode: contract`); adaptive has none (autodetect) `06.3:116` |
| `adaptive_export_data.{accounts,version_is_default,include_unmapped_items}` | Business-owned export filter | `export_data.yaml:46-74` |
| `limits.max_response_bytes` | 50 MB per scope | `export_data.yaml:42-45` |

## 6. Environments, branches and deploy path
- **CCDS**: no pipeline. Deploy = paste/re-upload the three script files into Adaptive, then Import Structure (`IMPLEMENTATION_PLAN.md:151`; `CCDS_BUSINESS_RULES.md:131,733`). Date-only changes need no upload (`:733-734`). **Which file set is deployed in Adaptive: UNVERIFIED.** `CCDS_BUSINESS_RULES.md:9-19` says Merged; `prod/intacct_adaptive_integration/ccdenriched:65` is a pre-Merged shape; the repo has no deploy record.
- **Platform**: `feature/*` -> `release/*` (dev) -> `main` (prod) (`04.1:98-99`). Order: API image -> contracts -> orchestration (`:115-116`). DAGs are created paused; unpause deliberately (`:117-118`). Dev and prod share one generated DAG file with per-env behaviour (`adaptive_api_ingestion.py:92-98`). Terraform source list: `lic-data-platform-resources/{dev,prd}/main.tf` `api_data_sources` (sage-intacct dev only).
- Orchestration `release/1.2` is what I read; the generator's source of truth is `source_config.yaml`, so editing the DAG alone is lost (`adaptive_api_ingestion.py:4`).

## 7. IAM, service accounts, secrets
Locations only, no values.
- Adaptive creds: Secret Manager `adaptive-api-credentials` (`export_data.yaml:6`), auth type `adaptive_credentials`; Adaptive locks after 5 failed logins (`06.3:30-31`).
- Intacct creds: Secret Manager `sage-intacct-api-credentials` (`journal_entry_lines.yaml:6`); OAuth `client_credentials` with required `username` token param (`06.2:31-33`); rotating refresh token written back as new secret versions via `secretVersionAdder`, enabled per source with `persist_rotated_refresh_token` (`08.1:102-104`).
- One Cloud Run SA per source (scoped to its secret, raw bucket, BQ jobs); the **Composer SA also reads the secret** for task-time `fetch_scopes` (`08.1:76-79`; `06.3:33-34`). Raw buckets: Cloud Run SA writes, Composer reads (`08.1:80-81`). Grants live in `lic-data-platform-resources` (`modules/api_source/`, `04.1:111`).
- CCDS creds: Adaptive Data Source Settings (Client ID/Secret/Username/Base URL), never in the shared Config script or repo (`CCDS_BUSINESS_RULES.md:731`; `AUTHENTICATION.md:13`). Local harness creds in gitignored `ccds-local-test/config.json` (`README.md:43`). `CCDS/intacct` holds a Postman environment with creds: do not open.
- Bootstrap files with real creds are gitignored, generation only (`08.1:93,100`).

## 8. Invariants and traps
1. **Merged vs non-Merged scripts.** Business rules say Merged is the baseline and the others lack grain, fiscal fill, opening seed, retained income (`CCDS_BUSINESS_RULES.md:17-19`); but the READMEs and the harness `run-export.js` still load non-Merged names (`ccds-local-test/run-export.js:119`). Confirm which set before editing; update **all three** of a set together (`:733`).
2. **Isolated contexts**: no shared cache between tables; every ON table repeats the Intacct pull, so enabling tables costs run time (`IMPLEMENTATION_PLAN.md:107`).
3. **Posted only.** Drafts must not enter calc tables; the state filter cannot be widened for tables without a `State` column (`CCDS:854-871`; `Config:47-53`).
4. **Both JE dates for historic runs.** One date fills the other from today; opening seed window keys off the start date (`CCDS_BUSINESS_RULES.md:87-96`).
5. **`months:0` without dates is a full-history pull** (very slow) (`Config:39`; `CCDS:837`).
6. **Upper bound of the seed window**: with `$lt` use the first day of next month, not the 30th (`ccds-local-test/README.md:83-85`).
7. **Intacct REST v1 has no `departmentId` on department**; Level uses `dimensions.department.name` (`CCDS_BUSINESS_RULES.md:101-103`).
8. **Page size 2000 is Intacct max** (`Config:24`); `start` is 1-based (`CCDS:312`).
9. **Do not inject the attached Adaptive credential**: GW-0034 (`CCDS:176-179`).
10. **Generated DAGs**: never hand-edit; change `source_config.yaml` and regenerate (`adaptive_api_ingestion.py:3-4`). Gate on if enabled in EITHER env, rendered once with per-env behaviour (`generate...:139-144`; DAG `:103-107`).
11. **Gate bypass**: manual and backfill runs skip the gate (`run_gate.py:121-124`), so an "early" run in dev is not a gate bug.
12. **Adaptive `export_data` replay**: several mapped prefixes write one table; `reload_table` is unsafe (WRITE_TRUNCATE collisions); rebuild via staging + atomic replace (`06.3:144-148`).
13. **Account filters in `adaptive_export_data.accounts` are business decisions**; placeholders must be replaced before onboarding (`06.3:133-136`).
14. **Intacct entity gating**: some parents return 0 rows without `X-IA-API-Param-Entity` (static `LMB01`); verify per endpoint (`06.2:126-129`).
15. **Do not move managed resources** (e.g. IAM) between Terraform types without a proven migration (master rules; relevant when touching `api_data_sources` grants).

## 9. Tests and local validation
- CCDS harness (`CCDS/ccds-local-test/`): `node run-export.js` live pull to `output/*.xls` (needs `config.json`), `SI_SOURCE=fixtures node run-export.js` offline replay (`README.md:19-41`); `node ob-post-run-export.js` and `ob-post2-export.js --env prod` (`OB_POST2_RUNNER.md:17`). Adaptive's `ai.*` runtime is shimmed (`ai-shim.js`) and `context` mocked (`README.md:9-10`). The live paths hit real Intacct; use fixtures where possible. Unit-style scripts load the Merged transform in a VM: `test-retained-income-overlay.js:9-16`, `test-adaptive-invest-model.js:7-14`, plus `test-signed-amount.js`, `test-ob-window.js`, `test-investment-for-adaptive.js`, `test-swinger-category-netting.js` etc. (file list; how to run them and pass/fail convention UNVERIFIED).
- Platform: `API/tests/unit/test_adapters.py`, `test_paginators.py`, `test_connector.py`, `test_watermark.py`, `test_models_scoping.py` (Grep hits for adaptive/intacct); `ORCH/tests/scripts/test_validate_api_ingestion_configs.py`, `ORCH/tests/dags/test_api_contract_schema.py`. Not run, not read.
- Config validation: `ORCH/scripts/validate_api_ingestion_configs.py` (run gate shape at `:185-187,239`).

## 10. In-flight work and doc/code contradictions
- IN FLIGHT: `CCDS` is on `feature/CIM-667` with 17 uncommitted files; `API` on `feature/semarchy-ingestion` with 8 uncommitted; `lic-data-platform-resources` on a feature branch. Anything above sourced from those may not be deployed.
- READMEs describe Base + Enriched pairs; `CCDS_BUSINESS_RULES.md:17-19` names the Merged trio canonical; repo also has `*_no_state_filtering.js` and `prod/` copies (section 2).
- `ccds-local-test/README.md:25-28` says export has three sheets (`accounts`, `journal_entry_lines`, `swinger_balances`); business rules say `accounts`/`swinger_balances` are not delivered in production (`CCDS_BUSINESS_RULES.md:134-136`). Trust the rules + code.
- `IMPLEMENTATION_PLAN.md:126` says `/services/core/query` has no aggregates; the script sends `sum:txnAmount` (`MergedIntacctCCDSEnriched.js:417-420`; harness README `:64-66` uses `sum:baseAmount`). Trust code. (The earlier finding cited `IntacctCCDSEnriched.js:400`; not re-checked in the non-Merged file.)
- `AUTHENTICATION.md:46-75` (in-script mint works, attached fails) vs `ccds-local-test/README.md:155` (`ai.authorizedRequest`): trust the script (`CCDS:183-240`).
- `06.2-sage-intacct.md:29-30` says sage-intacct is absent from prod: confirmed against `prd/main.tf:261-266` on the checked-out branch.
- Gate day: dev 18 / prod 8 in both YAML and generated DAG (consistent).

## 11. Stale or wrong claims in lic-cursor-rules for this area
- `lic-cursor-rules/domains/data-platform/docs/history/2026-06-24-ccds-sage-intacct-adaptive-scope.md:13`: "No script written yet"; scripts now exist (section 2). Same file `:75-79,379` frames CCDS as parallel/experimental spike; `CCDS_BUSINESS_RULES.md:7` says implemented in the live CCDS. Treat as superseded.
- `lic-cursor-rules/.../reference/platform-map.md:76-77` lists API contracts for adaptive and sage-intacct: consistent with `CON` Glob.
- `.../run-gate-expansion-design.md:122,139` documents "Adaptive (today)" and a proposed Sage Intacct quarterly gate: not read in detail; no Intacct gate exists in the code (`sage-intacct/source_config.yaml:1-14`).
- `.../reference/identity-iam-and-secrets.md:78-79` and `api-ingestion.md:74` on Adaptive scope-discovery grants: consistent with `08.1:76-79`; discovery drivers named `adaptive_versions/dimensions/sheets` match files in `API/src/.../scope_discovery/` (Glob).

## 12. Open questions (UNVERIFIED)
1. Which script set (Merged vs `prod/` vs root Enriched) is actually pasted in Adaptive prod. Read `CCDS/README.md`, `SCRIPTS_OVERVIEW.md`, and ask the owner.
2. Which 17 files are uncommitted on `feature/CIM-667`.
3. Where the table/column mapping is declared (likely `MergedIntacctTransformEnriched.js` or `MAPPINGS_AND_TRANSFORMS.md`); needed for "add a field".
4. Purpose and use of `*_no_state_filtering.js`.
5. Exact CLI to regenerate a DAG and to run the validator (flags read from `generate_api_source_ingestion_dags.py:205-221` only partly: `--config_file`).
6. Adapter and auth behaviour in `API/src` (docs only).
7. Contract field lists in `CON` and any dbt/gold model consuming bronze_adaptive or sage tables (`lic-data-dbt` stale checkout has none; newer branches unknown).
8. Whether `L/docs` has an Adaptive/Intacct run-gate or sync-date doc (grep of `run gate|sync date` found only Semarchy/interview files).
9. Sage `sage-intacct` on prod `main` branch of resources repo (read only the feature-branch checkout).
10. Whether Adaptive prod gate day 8 is honoured relative to Intacct period close (business, not code).
