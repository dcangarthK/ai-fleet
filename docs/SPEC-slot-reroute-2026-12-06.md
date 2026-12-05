# Spec: reroute when a model's slots are full

Status: draft, awaiting owner OK (2026-12-06). Nothing built.

## 0. Why

Owner, 2026-12-06: "We use all the allowed models from the fleet and not wait." Budget rules v15 (same day) set
`limits.on_limit: "fallback"` with a fallback list per model, so a task now moves to another model when its own is
**limited**. It still waits when its model is only **busy** (every slot taken). That case is what stopped work
earlier the same day: Sonnet had no free slot, and the owner had to name Opus by hand.

Checked in source on 2026-12-06 (main 829afe1):

| Fact | Where |
|---|---|
| `place()` returns `(account, "slot", "waiting for a ... slot")` when an account is not limited but full. Admission treats that as placed, so the fallback loop never runs. | `master/controller/budget.py:1209-1238`, `:1290-1293` |
| The fallback loop runs only when `place()` returns nothing (every account limited). It already skips opencode, rule 0, the model guard, kinds the target does not allow, `forbidden` (reviewer independence) and targets that cannot be placed. | `budget.py:1294-1323` |
| A pinned `profile` passes `reroute=False`, so it never moves. | `master/controller/task_admission.py:626` |
| Queued tasks already waiting for a slot are moved only by `capacity.migrate_tick`. It works only in live capacity mode (`FLEET_CAPACITY_MODE`, default `shadow`), only on the same node and agent, never to a dearer tier, and it treats a named model as pinned (`model_pinned = bool(t.model)`). | `capacity.py:76-113, 200-228`; `usage.py:26-32`; `task_admission.py:692` |
| The controller's LaunchAgent does not set `FLEET_CAPACITY_MODE`. `fleet.db` has 0 `placement.moved` events and 6 `placement.shadow_move` events, the last in November. | plist, `events` table |
| Tiers in v15: Haiku and opencode are cheap; Sonnet and `claude:*` are standard; Opus, Fable and Codex are premium. | live rules v15 |

The result: a task that finds its model full queues behind it, even when another allowed model is idle.

## 1. Scope

In: `master/controller/budget.py` (admission), `master/controller/capacity.py` (tasks already queued), and the
`limits` schema plus its validation and the Budget page field. Tests in `tests/test_budget.py` and
`tests/test_capacity*.py`.

Out:
- limit handoffs of running tasks (`handoff.py`)
- stall reroutes
- the opencode rules (opencode is never a source or a target, as today)
- switching `FLEET_CAPACITY_MODE` to live
- node placement

## 2. Requirements

### Q1. New rule `limits.on_slot_full`

- The value is `"wait"` or `"fallback"`. Validation rejects anything else, the same way it does for `on_limit`.
- When the field is missing, the controller uses `"wait"`, which is today's behaviour. Stored rules up to v15 keep
  working unchanged.
- `"fallback"` uses the same `limits.fallbacks` list as `on_limit`; there is no second list.
- Once this is built, the owner turns it on by saving `"fallback"` as a new rules version on the Budget page (or
  through the PUT, as with v15).

### Q2. Admission tries the fallbacks when every allowed account is full

When `place()` returns wait `"slot"`, `on_slot_full` is `"fallback"`, `reroute` is true and the agent is not opencode,
admission walks the source key's fallback list in order. It takes the first target that both:

- passes every check the limit loop applies today (forbidden pairs, rule 0, the model guard, kinds, accounts), and
- places with **no wait at all**: a free slot on an account that is not limited.

The decision is then:
- `routed_from` = the original identity.
- `routed_why` = `"slot full: <source label>"`.
- The audit event is `budget.rerouted` with `cause: "slot_full"`. The limit path keeps `cause: "limit"`.
- The Opus default effort applies after the reroute, as it already does.

If no target has a free slot, the task keeps its original slot wait on its own model. It never moves to another
model's queue.

Implementation note: move the fallback loop into one helper, for example
`_first_fallback(..., need_free_slot: bool)`, so the limit path and the slot path cannot drift apart. The limit path
keeps its current acceptance: it takes a target that only waits for a slot.

### Q3. Tier cap for slot reroutes

A slot reroute is never to a scarcer tier than the one named in `limits.slot_max_tier`.
- The default is `"premium"`. With v15 that allows Sonnet to Opus and Opus to Codex, and rule 0 and the kind lists
  still apply.
- With `"standard"`, Sonnet can never become Opus just because it is busy.

This setting does not apply to limit reroutes.

Owner decision D2 below chooses the value to store.

### Q4. Pins

A slot reroute never happens when:
- `profile` is set (as today), or
- `pin: true` is set (new: admission also passes `reroute=False` for `pin`), or
- the task is a resume or fix round of an existing task (`budget.admission()` already passes `reroute=False`).

A named `model` without `pin` **is** rerouted, the same as on the limit path today. D1 lets the owner choose
otherwise.

### Q5. Tasks already queued for a slot

Q2 covers new tasks only. A task that was queued for a slot before another model freed up must also move.

- A new `capacity.slot_reroute_tick(now)` runs from the same poll loop as `migrate_tick`. It runs in **both**
  capacity modes, because `on_slot_full` controls it, not `FLEET_CAPACITY_MODE`.
- It picks tasks with `state='queued'`, `budget_wait='slot'`, `runs=0`, no `profile` and no `pin`. For each one,
  oldest first, it calls the Q2 helper with the task's original kind, model and `forbidden` set.
- When the helper returns a target **of the same agent**, it moves the row with the same compare-and-set as
  `_apply_move`, emits `placement.moved` with `reason: "slot full"`, then calls `tasks.try_start`.
  - This covers Sonnet to Opus to Fable to Haiku: every Claude model on one node and runner.
- A move to a different agent (Claude to Codex) is **not** done for a task that is already queued. Its node,
  instructions and runner were resolved for the first agent. Only admission (Q2) changes the agent, because there
  the whole placement is resolved fresh. Reason: the `capacity.py` docstring, "Moves stay on the task's own node ...
  and its own agent".
- Each tick tracks how many slots it has handed out (`claimed`, as `migrate_tick` does), so it never gives one free
  slot to two tasks.
- The owner's hold (`budget.held_accounts()`) is respected, as in `choose_move`.

### Q6. Order and fairness

- The FIFO order for a model's slot is unchanged (`start_wait` counts older queued tasks).
- A task that moves leaves that queue, so the tasks behind it move up.
- A slot reroute does not jump ahead of tasks already queued for the target model: it needs `running + older
  queued < max` on the target, where `place()` today checks `running < max`.

## 3. Acceptance criteria

Unit tests use the existing rules and `running_count` fakes in `tests/test_budget.py` and `tests/test_capacity*.py`.

| # | Given | Then |
|---|---|---|
| AC1 | No `on_slot_full` in the rules; Sonnet full | The task queues with wait `slot` on Sonnet, as today |
| AC2 | `on_slot_full: fallback`; Sonnet full on every account; Opus free | Admitted on Opus, no wait; `routed_from` is Sonnet; `budget.rerouted` with `cause: slot_full`; effort is the Opus default for the kind |
| AC3 | As AC2, but Opus is also full | Queued on Sonnet with wait `slot`; not moved to Opus's queue |
| AC4 | As AC2, kind `build`, the next free target is Fable | Fable skipped (rule 0); the next allowed target is taken, or the task queues |
| AC5 | As AC2, but `forbidden` holds Opus (a review of an Opus build) | Opus skipped |
| AC6 | As AC2, but `profile` is set, or `pin: true` | No reroute; wait `slot` |
| AC7 | `slot_max_tier: standard`; Sonnet full; Opus free; Haiku free | Opus skipped; Haiku taken if it allows the kind |
| AC8 | Opus has 1 free slot and 1 older task queued for Opus | No slot reroute to Opus (Q6) |
| AC9 | A Sonnet task is queued for a slot; an Opus slot frees up; capacity mode is shadow | `slot_reroute_tick` moves the task to Opus (`placement.moved`, reason `slot full`) and starts it |
| AC10 | As AC9, but the only free target is Codex | Not moved; the task stays queued |
| AC11 | Two queued Sonnet tasks; one Opus slot frees up | Exactly one moves (the oldest) |
| AC12 | `on_limit` path (every account limited), with `on_slot_full` set or not | Behaviour unchanged; the existing limit-fallback tests pass unchanged |
| AC13 | Rules with `on_slot_full: "maybe"` or `slot_max_tier: "gold"` | PUT rejected with a validation message |
| AC14 | A resume through `budget.admission()` while its account is full | Defers on `slot` as today; never rerouted |

Gate: `fleet-gate` (scripts/gate.sh). The builder runs only the targeted test files.

## 4. Owner decisions

- **D1. A named model without `pin`.**
  - (a) Reroute it, the same as the limit path (recommended; matches "use all allowed models").
  - (b) Treat it as pinned, the same as the capacity mover does.
  - With (b) most orchestrator spawns would never reroute, because they name a model.
- **D2. `slot_max_tier` to store with the switch-on.**
  - `premium` (recommended; Sonnet to Opus when Sonnet is busy, which is what you asked for on 2026-12-06).
  - `standard` (only same-tier or cheaper).
- **D3. Switch-on.** After the merge, the orchestrator saves rules v16 with `on_slot_full: "fallback"` and the D2
  tier. Say if you would rather flip it yourself on the Budget page.

## 5. Build plan

One build task:
- Files: `budget.py`, `capacity.py`, the rules validation and the Budget page field, and the two test files.
- Builder: `model="auto"` (Sonnet expected).
- Review: one reviewer from a different model (Opus, or Codex since this changes routing design).
- Then merge `--no-ff`, run one gate, restart the controller, and save rules v16 (D3).
- Live check: with Sonnet full, a Sonnet `draft`/`build` spawn starts on Opus at once and shows `routed_from` on the
  Live page.

## 6. Risks

- **More premium spend.** Sonnet's overflow now goes to Opus instead of waiting. `slot_max_tier` and the daily soft
  and hard budgets still limit it, but the cost rises on busy days.
- **Codex is scarce.** Codex is one of Opus's fallback targets in v15, and rule 1 calls it the scarcest model. Q3
  with `premium` lets a busy Opus overflow to Codex for kinds Codex allows (`build`, `review`, `final_review`,
  `security_review`). If that is unwanted, remove Codex from Opus's and Sonnet's fallback lists in v16. That is a
  rules edit, not a code change.
- **Shadow mode.** Q5 acts even though the capacity mover is in shadow mode. It is one narrow move (same agent, queued,
  never started) with the same compare-and-set as the existing move. UNVERIFIED: whether the shadow-mode
  `migrate_tick` and `slot_reroute_tick` can both record a decision for the same task in one tick. The builder must
  check this and order them so that only one of them acts on a task.
