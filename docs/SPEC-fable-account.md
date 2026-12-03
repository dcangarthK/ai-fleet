# SPEC: Fable 5.2 on the fleet account only

Status: approved by the owner and built (2026-12-03). Live once the owner lists accounts on the Fable rule (Rollout 5).
Supersedes: the "Fable on any kind is refused" part of `docs/SPEC-token-gaps-2026-11-17.md` G1 (item 1).
Rule 0 (Fable never builds, fixes or tests) is unchanged.

## Why

Owner, 2026-12-03: Fable 5.2 is now available on the Claude **fleet** account (`claude@master/fleet`) and should be
usable in the fleet permanently. It is **not** available on the spare account (`claude/spare`). A Fable task placed or
handed off onto spare would fail at the provider, so the controller must never place one there.

Today Fable is refused everywhere by the hard-coded model guard (`budget.model_guard` → `FABLE_RULE`), and only the
owner's per-task `budget_override` lets it through. The live rules (v12) already admit
`claude:claude-fable-*` for review, re_review, final_review and security_review (max 2 at a time).

## Design

A model rule may carry an **account allowlist**:

```json
"claude:claude-fable-*": {"tier": "premium", "max_concurrent": 2,
                          "kinds": ["review", "re_review", "final_review", "security_review"],
                          "accounts": ["claude@master/fleet"]}
```

- `accounts` is optional and works for any model rule. Each entry is an account key as `budget.account_key()` builds
  it (`agent/label` or `agent@node/profile`) and must pass `budget.valid_hold_key()`. No glob patterns.
- Absent or empty `accounts` means every account (today's behaviour) for every model **except Fable**.
- **Fable guard (hard-coded, replaces `FABLE_RULE`):** a Fable identity is refused unless the rule entry it matches
  has a non-empty `accounts` list. The refusal reads
  `"fable runs only on accounts listed in its rule's accounts (none listed): refused (owner override only)"`.
  So Fable is never enabled on every account by accident, and the owner controls the list on the Budget page.
- Rule 0 stays hard-coded and still refuses Fable for build, fix and test, override aside (unchanged).

## Where

| File | Change |
|---|---|
| `master/controller/budget.py` | Validate `accounts` in the rules (bad key → rules rejected with a message). `model_guard`: replace the blanket Fable refusal with the "needs an accounts list" check (it needs the matched rule entry, so pass the entry or the rules in). `admit()`: inside `place()`, skip any account not in the entry's `accounts` (when set); if every account is skipped, raise `Refusal(409, "<model> runs only on <accounts>; none is available")`. Fallback reroutes apply the same filter to the target entry. Add `DEFAULT_RULES` `accounts: ["claude@master/fleet"]` on the Fable entry (seed only; live rules are changed by the owner, see Rollout). |
| `master/controller/handoff.py` | `_candidates_on` (limit handoff and stall reroute) and `resources()` skip a slot whose account is not in the rule's `accounts`. `slot_enabled` shows a Fable slot on an allowed account (the allowlist is the evidence, so the Budget/Live pages show it). |
| `master/controller/task_admission.py` | A task pinned with `profile` to an account that the model's `accounts` excludes is a 400 before admission, naming the allowed accounts. |
| `master/controller/intel.py` | Add `claude:claude-fable-5-2` to `CANDIDATES`; add it to `KIND_PREFERENCE` for `review` (after Sonnet) and for `final_review`/`security_review` (after Codex, before Opus). `FABLE_NEVER` stays. A Fable candidate whose allowed accounts are all limited or absent is ineligible with that reason. |
| `master/controller/reviewer.py` | Add `claude-fable-5-2` to `CLAUDE_MODELS` after Sonnet; for Fable return `profile` of the allowed account (`fleet`). Remove the "Fable is excluded" wording. |
| `master/controller/batch.py` | No behaviour change (`FABLE_NEVER_BUILDS` stays); check that review rows naming Fable now admit. |
| `master/mcp/server.py` | No change. |
| Docs | `docs/SPEC-token-gaps-2026-11-17.md` G1 item 1: point at this spec. `CLAUDE.md` Paid-model budget: Fable reviews allowed, fleet account only. |

## Acceptance criteria

1. Fable `review`, `re_review`, `final_review` and `security_review` admit **without** `budget_override` when the
   Fable rule lists `claude@master/fleet`, and the decision's account is `claude@master/fleet`.
2. With spare free and fleet at its Fable concurrency cap, a Fable task **waits** for a fleet slot; it never lands
   on `claude/spare`.
3. With fleet limited, a Fable task waits (or is refused under `on_limit: refuse`) and is never placed on spare.
4. A limit handoff or stall reroute of a Fable task never offers a `claude/spare` slot; other candidates (a
   different model on spare) are still offered where the rules allow.
5. `spawn_task(agent="claude", model="claude-fable-5-2", profile="spare", kind="review")` → 400 naming the allowed
   accounts.
6. Fable rule with no `accounts` (or empty) → every Fable task refused with the new guard text; `budget_override`
   still admits it (owner's escape hatch, as today).
7. Fable `build`, `fix`, `test` still refused (rule 0), with or without `accounts`.
8. Sonnet, Haiku, Opus and Codex placement is unchanged when their rules carry no `accounts` (existing tests pass
   untouched apart from the ones that assert Fable is refused everywhere).
9. Rules with a malformed `accounts` entry (glob, unknown agent, not a list) are rejected on save with a message.
10. `model="auto"` for `review` can rank Fable; for `build` it never does.
11. `reviewer.propose` can return Fable on profile `fleet`, never on spare, and never when Fable built the work.
12. Resources/Live show a Fable row on `claude@master/fleet` and none on `claude/spare`.

## Test cases (write first, failing)

- `tests/test_model_guard.py`: AC 1, 6, 7 (replace the "Fable refused on every kind" cases).
- `tests/test_budget.py`: AC 2, 3, 8, 9 (placement with two accounts: fleet and spare).
- `tests/test_limit_handoff.py`, `tests/test_stall.py`: AC 4.
- `tests/test_controller.py` (or the admission test file): AC 5.
- `tests/test_intel.py`: AC 10.
- reviewer tests (`tests/test_pipeline.py` or a new `tests/test_reviewer.py`): AC 11.
- `tests/test_capacity.py` / `tests/test_budget_page_truth.py`: AC 12.
- UI tests that hard-code "Fable refused" (`ui/src/lib/*.test.ts`): update only if they break.

## Rollout

1. Owner commits the pending local edits to `budget.py` / `tests/test_model_guard.py` (Opus-high exception) first,
   so the build branch starts from them.
2. Build (Sonnet, fleet account, medium) in a fleet worktree, gate `scripts/gate.sh`.
3. Review: Codex `security_review` (terra, high): this changes a hard-coded cost guard.
4. Merge, restart controller.
5. Owner adds `"accounts": ["claude@master/fleet"]` to the Fable rule on the Budget page (rules v13). Until then
   Fable stays refused (AC 6), so merging alone changes nothing.
6. Smoke: one small Fable `review` task; check Live shows it on `claude@master/fleet`.
