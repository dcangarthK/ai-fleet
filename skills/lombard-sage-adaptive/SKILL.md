---
id: lombard-sage-adaptive
name: lombard-sage-adaptive
version: 1
description: Use when a task touches the Sage Intacct or Workday Adaptive integration: lic-data-ccds-integration repo, CCDS scripts, ~/lombard/integration docs, Intacct or Adaptive APIs.
agents: [claude, codex, opencode]
risk: prompt-only
---
# Sage Intacct and Workday Adaptive integrations

Two independent things. (A) CCDS: JavaScript pasted into Adaptive's integration UI, pulls Intacct REST, no BigQuery. Repo `lic-data-ccds-integration` (`CCDS/`). (B) Platform: Adaptive and Intacct as API-ingestion sources into bronze BigQuery (`ORCH/` = `gcp-data-platform/lic-data-orchestration`, `API/` = `gcp-data-platform/lic-data-api-ingestion`, `CON/` = `gcp-data-platform/lic-data-contracts`). Paths are relative to the Lombard root (`~/lombard`). Facts: digest of 2026-12-04; CCDS on `feature/CIM-667` with 17 uncommitted files (IN FLIGHT), `API/` on `feature/semarchy-ingestion` with 8 uncommitted files (IN FLIGHT), `ORCH/` and `CON/` on `release/1.2` clean.

## Stop rules
- The `lombard-guard` rules apply (no commit, no push, no secrets, no apply).
- Never open these credential locations: `~/lombard/intacct` (Postman environment with credentials), any Postman environment file (for example `~/lombard/Intacct.postman_environment.json`), and `CCDS/ccds-local-test/config.json` (local test config, gitignored, holds credentials) (`CCDS_BUSINESS_RULES.md:731`; `ccds-local-test/README.md:43`). `config.example.json` is the safe template.
- Credentials live in Secret Manager `adaptive-api-credentials` (`export_data.yaml:6`) and `sage-intacct-api-credentials` (`journal_entry_lines.yaml:6`); CCDS uses Adaptive Data Source Settings (`Client ID`, `Client Secret`, `Username`, `Token URL`, `Scope`), never the repo (`MergedIntacctCCDSEnriched.js:196-203`; `AUTHENTICATION.md:13`).
- Never hand-edit `ORCH/dags/adaptive_api_ingestion.py` or `sage_intacct_api_ingestion.py`: generated, "DO NOT EDIT" (`:1-5`). Edit `source_config.yaml` and regenerate.
- Never use the attached credential (`ai.https.authorizedRequest`): GW-0034 (`MergedIntacctCCDSEnriched.js:176-179`).
- Never widen the state filter for calc tables: they are forced to posted-only (`MergedIntacctCCDSEnriched.js:854-871`).
- Do not run `node run-export.js` live (real Intacct, needs `config.json`); use `SI_SOURCE=fixtures` (`ccds-local-test/README.md:19-41`).
- Never call `reload_table` for Adaptive `export_data` (`06.3-adaptive.md:144-148`).

## Where things are
| Thing | Path | For |
|---|---|---|
| Business rules (win over plans) | `CCDS/CCDS_BUSINESS_RULES.md` | Baseline (`:758-759`) |
| Canonical CCDS trio | `CCDS/adaptive-ccds-scripts/MergedIntacct{Config,Transform,CCDS}Enriched.js` | Config, rules, query, emit (`CCDS_BUSINESS_RULES.md:9-19`) |
| Older sets, not baseline | `.../Intacct{Config,Transform,CCDS}Enriched.js`, `*_no_state_filtering.js`, `prod/*`, backups | Older or copies (`CCDS_BUSINESS_RULES.md:17-19`; `prod/intacct_adaptive_integration/ccdenriched:65`) |
| Local harness | `CCDS/ccds-local-test/` | `run-export.js`, `ai-shim.js`, `test-*.js` (`README.md:1-45`) |
| Generated DAGs | `ORCH/dags/{adaptive,sage_intacct}_api_ingestion.py` | Output only |
| Source and resource configs | `ORCH/dags/api_ingestion_configs/{adaptive,sage-intacct}/` | `source_config.yaml` (schedule, gate) plus one YAML per resource (`04.1:106-107`) |
| Run gate | `ORCH/dags/utils/run_gate.py`, `run_gate_calendar.yaml` | Gate predicate, ZA holiday overrides (`run_gate.py:345-364`) |
| Generator, validator | `ORCH/scripts/generate_api_source_ingestion_dags.py`, `validate_api_ingestion_configs.py` | Render and check configs |
| Contracts | `CON/api_data_contracts/{adaptive,sage-intacct}/*.yaml` | Bronze contracts (adaptive has 4, sage-intacct about 38) |
| Engine, docs | `API/src/api_ingestion/` (behaviour UNVERIFIED); `API/docs/confluence/06.{2,3}-*.md` | Engine, platform docs |
| Terraform source list | `lic-data-platform-resources/{dev,prd}/main.tf` `api_data_sources` | prd has `adaptive` only; dev has both (`prd/main.tf:261-266`; `dev/main.tf:260-265`) |

## How it runs end to end
### A. CCDS (Intacct to Adaptive)
1. Adaptive runs the three scripts; each table is imported in an isolated context, so every ON table repeats its own Intacct pull and costs run time (`IMPLEMENTATION_PLAN.md:107,124`).
2. Auth: `AUTH_MODE = 'inscript'` default; the script mints an Intacct OAuth token (`client_credentials` plus `username`, scope `offline_access`) from Data Source Settings (`MergedIntacctCCDSEnriched.js:183-203`).
3. Query: POST `BASE_URL + /services/core/query`, body `{object, fields, start, size, filters, orderBy}`; `pageSize: 2000`, 1-based `start`, stops on a short page (`MergedIntacctCCDSEnriched.js:311-327`; `MergedIntacctConfigEnriched.js:24`).
4. Filters: `entryDate >=` start and `<=` end (settings `JE Start Date`/`JE End Date` win, else fiscal window `fyEndMonth: 6`, `months: 12`); state default `['posted']`; `$ne journalEntry.glJournal.id` for `excludeGlJournals` (default `['FAT']`) (`MergedIntacctCCDSEnriched.js:822-880`; `MergedIntacctConfigEnriched.js:44-54`).
5. Opening-balance seed: aggregate `sum:txnAmount` over the previous financial year, posted only (`MergedIntacctCCDSEnriched.js:46,417-420`).
6. Transform rulebook: `MergedIntacctTransformEnriched.js` (`CCDS_BUSINESS_RULES.md:30-41`).
7. Emit: `gl_for_adaptive` ON, `investment_for_adaptive` ON, `journal_entry_lines` OFF, `consolidated` OFF; setting `Emit <tableId>` wins; run Import Structure after an emit change (`CCDS_BUSINESS_RULES.md:115-131`).
8. Deploy (owner only, never an agent): the owner pastes or re-uploads all three files into Adaptive by hand, then Import Structure; date-only changes need no upload (`IMPLEMENTATION_PLAN.md:151`; `CCDS_BUSINESS_RULES.md:733-734`).

### B. Platform (Adaptive and Intacct to bronze)
1. The generator reads `source_config.yaml` and renders `dags/<source>_api_ingestion.py` (`generate_api_source_ingestion_dags.py:98-105,139-175`).
2. DAG: dev `0 6 * * *`, prod `0 4 * * *`, created paused (`adaptive_api_ingestion.py:47-87`).
3. Adaptive only: first task `run_gate` (`@task.short_circuit`). Dev 18th, prod 8th business day, `holiday_calendar: ZA`, `allow_manual_force_run: true` (`adaptive/source_config.yaml:8-30`). Manual and backfill runs bypass it (`run_gate.py:121-124`). `sage-intacct` has no gate (`sage-intacct/source_config.yaml:1-14`).
4. Adaptive: `fetch_scopes` calls `exportVersions` in the DAG run (Composer SA), fans out one Cloud Run run per ACTUALS/PLANNING importable version into `export_data`; all loads `load_strategy: full` (`06.3-adaptive.md:53-61,99-108`; `export_data.yaml:4,20-25`).
5. Intacct: POST `/services/core/query`, JSON body with `{{ watermark }}`, `{{ page_state.start }}`, `{{ page_state.size }}`; `body_offset` paginator, page 2000; incremental on `audit.modifiedDateTime` (`journal_entry_lines.yaml:12-46`; `06.2-sage-intacct.md:91-93`).
6. Output: GCS raw, then `bronze_<source>.<table>`; adaptive autodetect, sage `schema_mode: contract` (`06.3:114-117`; `journal_entry_lines.yaml:65`).

## Common changes
Cited table: `references/evidence.md` section 4.
1. Add a CCDS field or dimension: edit `MergedIntacctConfigEnriched.js` `requiredFields['general-ledger/journal-entry-line']` (also `jelFieldsInvestment` for the fund table, `openingBalance.groupFields` if the seed must carry it), then the mapping and transform in `MergedIntacctTransformEnriched.js`, then `MAPPINGS_AND_TRANSFORMS.md` and `DATA_DICTIONARY.md`. Re-upload all three Merged files, run Import Structure. Location of the column mapping is UNVERIFIED. Examples: `Config:187-209`; `CCDS:46`. Keep investment out of the Level actuals grain (`CCDS_BUSINESS_RULES.md:59`). Check: fixtures replay.
2. Add a CCDS table: declare it in the table list of `MergedIntacctCCDSEnriched.js` (model at `:63`, default flag `:72`), add an `outputs` key in Config, add mapping and transform branch. A missing `outputs` key means ON (`Config:171`). 
3. Change the period: set Data Source Settings `JE Start Date` and `JE End Date` (no upload); permanent change in Config `period` (`months`, `fyEndMonth`) (`CCDS_BUSINESS_RULES.md:84-99`). Set both for historic tests.
4. Change the state filter: Config `stateFilter` (`:54`); logic `MergedIntacctCCDSEnriched.js:856-880`.
5. Change the Adaptive run-gate day: edit `adaptive/source_config.yaml` `nth_business_day` under the right env (prod `:26`, dev `:11`), regenerate with `scripts/generate_api_source_ingestion_dags.py --config_file ...`, run `validate_api_ingestion_configs.py`. Holidays: `run_gate_calendar.yaml`. Full CLI flags UNVERIFIED beyond `--config_file`.
6. Add an endpoint: bootstrap entry, generate manifest, onboard into `ORCH` (`<source>/<resource>.yaml`) and `CON` (`api_data_contracts/<source>/<resource>.yaml`), the owner commits and raises the PR `feature/*` to `release/*` (dev) to `main` (prod); order: API image, contracts, orchestration; unpause deliberately (`04.1:80-118`). Models: `journal_entry_lines.yaml`, `export_data.yaml`. Adaptive is verb-based: a new endpoint is a Jinja XML template in the engine repo (`06.3:137-138`).

## Traps
- Rules name Merged canonical, but READMEs and `ccds-local-test/run-export.js:119` load non-Merged names. Update all three of a set together (`CCDS_BUSINESS_RULES.md:17-19,733`).
- Posted only: drafts broke tie-out; a table with no `State` column cannot widen (`MergedIntacctCCDSEnriched.js:854-871`; `Config:47-53`).
- One JE date fills the other from today; the seed keys off the start date (`CCDS_BUSINESS_RULES.md:87-96`).
- `months:0` with no dates is a full-history pull, very slow (`Config:39`; `CCDS:837`).
- Seed window upper bound with `$lt`: first day of next month (`ccds-local-test/README.md:83-85`).
- Intacct REST v1 has no `departmentId` on department; use `dimensions.department.name` (`CCDS_BUSINESS_RULES.md:101-103`).
- Gate is on if enabled in either env (`generate_api_source_ingestion_dags.py:139-144`). An early dev run is a manual or backfill bypass, not a gate bug (`run_gate.py:121-124`).
- Adaptive `export_data`: several prefixes write one table; rebuild via staging plus atomic replace (`06.3:144-148`).
- `adaptive_export_data.accounts` is a business decision; replace placeholders before onboarding (`06.3:133-136`).
- Some Intacct parents return 0 rows without `X-IA-API-Param-Entity`; verify per endpoint (`06.2:126-129`).
- Adaptive locks after 5 failed logins (`06.3:30-31`).
- Trust code over docs: `IMPLEMENTATION_PLAN.md:126` (no aggregates), `ccds-local-test/README.md:155` and `:25-28` are wrong or stale (`CCDS_BUSINESS_RULES.md:134-136`).

## Not known
- Which CCDS file set is pasted in Adaptive prod: UNVERIFIED, no deploy record. Read `CCDS/README.md`, `SCRIPTS_OVERVIEW.md`, ask the owner.
- Which 17 files are uncommitted on `CCDS` `feature/CIM-667`: IN FLIGHT. Run `git status` first.
- `API/` adapter and auth behaviour: docs only.
- `lic-data-platform-resources` on `feature/semarchy-data-load-tests` (IN FLIGHT): `sage-intacct` missing from prd may differ on `main`.
- Purpose of `*_no_state_filtering.js`: UNVERIFIED.
- Test run commands and pass/fail convention for `test-*.js`: UNVERIFIED. Platform tests (`API/tests/unit/`, `ORCH/tests/`) not run, not read.
- Any dbt consumer of `bronze_adaptive` or sage tables: UNVERIFIED.

## References
- `references/evidence.md`: full cited digest. Read the section named for your change (section 4 for changes, 5 for config keys, 8 for traps, 10 for contradictions).
