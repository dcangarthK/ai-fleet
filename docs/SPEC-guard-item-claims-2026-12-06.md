# Spec: orchestrator guard claims per work item, not per repo

Status: approved by the owner on 2026-12-06 ("Approve, build"): build, merge on a green gate and an approving
review, then the live check. The owner did not answer the open questions in section 6, so the proposed defaults
apply: 5-minute merge lease, G3.1 kept, no dashboard release in this spec. Owner asked for the spec on 2026-12-06
("Option 1, then spec the per-work-item claim"). Written against main `d148971`.

## 1. Problem

`.claude/hooks/orchestrator_guard.py` lets one orchestrator session claim a whole repo. `handle_spawn` (line 169)
stores `record["repo"]`, and `live_claimant` (line 127) refuses any other session's spawn or merge in that repo
while the holder was seen in the last 30 minutes (`CLAIM_TTL_SECONDS`, line 23). Every hook event from the holder,
including a refused spawn, renews `last_seen` (`refresh`, line 145).

On 2026-12-06 three sessions needed ai-fleet at once: one for work item `session-audit-7e4448ff`, two for
`session-audit-2026-12-05` (a gate session and its fresh replacement). Codex and DeepSeek were free, but no build
could be spawned for over an hour, because each session's attempts renewed its own claim and blocked the others.
The original orchestrator of `session-audit-2026-12-05` could not spawn either (two compactions) and had no way to
hand its claim to the fresh session.

The rule the guard protects is in CLAUDE.md: "One work item per orchestrator chat" and "Two chats never write to
the same repo at once". Fleet builds run in their own worktrees and branches, so two sessions spawning builds for
different work items do not write the same files. The shared resources are narrower: one work item's plan and
tasks, and the main branch at merge time.

U9 of `docs/SPEC-session-audit-2026-12-05-fixes.md` (not built yet) would make this worse if built on the repo-wide
claim: its point 2 keeps a claim alive while the holder's work item is stored `blocked`, which would lock the whole
repo for as long as any item waits on the owner. This spec replaces the claim scope of U9; U9's fencing token and
its "claim survives owner waits" rule are kept, per work item.

## 2. Facts checked (main `d148971`)

- State file `~/.ai-fleet/orchestrator-sessions.json`: `sessions[<session id>] = {last_seen, compactions,
  work_item, repo}`. One work item and one repo per session.
- A spawn with a different `work_item` from the session's own is already refused (line 178).
- A session with two or more compactions is refused every spawn (line 180) but keeps its repo claim while it stays
  active.
- `handle_merge` (line 278) checks the repo claim, then the waiver, then the task's gate. A branch behind main gives
  a note only (line 318).
- The hook sees `Bash` commands and `spawn_task` calls (`.claude/settings.json`), nothing else. It reads a marker in
  a Bash command today: `FLEET_GATE_WAIVER`.
- Unverified: whether the task record returned by `GET /api/tasks/<id>` always carries `work_item` (G3 depends on
  it; the builder checks and reports before coding G3).

## 3. Changes

Files: `.claude/hooks/orchestrator_guard.py`, `tests/test_orchestrator_guard.py`, `CLAUDE.md` (one rule line),
`tests/test_orchestrator_rules.py` if the CLAUDE.md line is pinned there. Nothing else.

### G1. Spawn claims are per (repo, work item)
A spawn is refused only when another live session holds a claim on the same repo and the same work item. Message:
`work item <item> in <repo> is driven by session <id> (last seen <n> min ago)`. Spawns for a different work item in
the same repo are allowed. The existing "one work item per session" refusal stays.

### G2. A session that cannot spawn does not hold a claim
A session with two or more compactions no longer blocks other sessions' spawns or merges for its work item. Its
record stays (for the log and for its own merge refusal under G4).

### G3. Merges are one at a time per repo, and belong to the item's holder
1. A merge of `fleet/t-…` is refused when another live session holds the claim on that task's work item (read from
   the task record). With no live holder, or when the merging session is the holder, the check passes.
2. A merge takes a repo merge lease: `repos[<repo>].merge = {session, since}`, live for 5 minutes. Another session's
   merge in the same repo during the lease is refused with `repo <repo> is being merged by session <id>; retry
   after <time>`. The holder's own further merges renew it. The lease is not renewed by other hook events.
3. If the controller cannot be reached, or the task has no work item, check 1 is skipped (fail open, logged) and
   check 2 still applies.

### G4. Fencing token per work item (replaces U9 points 1 and 3)
Each grant of an item claim takes the next value of a counter that only grows, stored as
`items["<repo>\n<item>"] = {session, token, since}`. A session whose token is older than the item's current one is
refused at merge: `work item <item> was taken over by session <id> at <time>; re-read main and the plan before
merging`. `FLEET_GATE_WAIVER` does not override this refusal.

### G5. A claim survives owner waits, per item only (U9 point 2)
An item claim does not expire while its session has a task in an active state for that work item, or the work item
is stored `blocked`. Otherwise the 30-minute idle expiry applies. The controller reads follow U9's design: 0.4 s
timeout, an error counts as "not held", never under the state lock.
Because G1 scopes the claim to the item, a `blocked` item no longer locks the repo.

### G6. Explicit handover
A session releases its own claim by running a Bash command that contains `FLEET_CLAIM_RELEASE=<work item>` (same
pattern as `FLEET_GATE_WAIVER`; for example `FLEET_CLAIM_RELEASE=<item> true`). The hook clears that session's
claim on the item at once and logs it. A session can release only its own claim. After a release the next session
to spawn for the item gets a new token (G4), so the old session's merges are refused.
This is how a fresh session takes over an item that is `blocked` (G5) or whose orchestrator is still open.

### G7. Refused attempts do not renew a claim
A hook event that ends in a refusal does not update the refused session's `last_seen` for claim purposes. Only an
allowed spawn or merge, or an ordinary non-refused event, renews it.

### G8. Rule text
CLAUDE.md "One work item per orchestrator chat" bullet: replace "Two chats never write to the same repo at once"
with "Two chats never drive the same work item, and merges into one repo happen one at a time (the guard enforces
both). To hand an item to a fresh session, release it with `FLEET_CLAIM_RELEASE=<work item>`."

### Kept as is
Fail-open on internal errors, the lock timeout, the compaction rules, the gate checks at merge, the waiver log.
Old state files (records with `repo` and no `items`) are read without error; an old-style record counts as a claim
on its own `work_item` only.

## 4. Acceptance tests (in `tests/test_orchestrator_guard.py`, clock and controller reads injected)

1. A claims item X in repo R. B spawns for item Y in R: allowed. B spawns for X in R: refused, message names A.
2. A has two compactions and item X. B spawns for X: allowed, B gets a higher token.
3. A holds X. B (holding Y) merges a task of X: refused. B merges a task of Y: allowed.
4. A merges at t. B merges its own item's task at t + 2 min: refused with the lease message. At t + 6 min: allowed.
5. A claims X and idles 40 minutes with X stored `blocked`: B's spawn for X is refused; B's spawn for Y is allowed.
6. A idles 40 minutes, no active task, X not blocked: B claims X; A's later merge of an X task is refused, also
   with `FLEET_GATE_WAIVER` set; B's merge is allowed.
7. A runs `FLEET_CLAIM_RELEASE=X true`: B's spawn for X is allowed at once. `FLEET_CLAIM_RELEASE=Y` from A (not
   its item) changes nothing.
8. B is refused three times over 40 minutes while A is idle and unblocked: A's claim still expires at 30 minutes
   from A's last allowed event; B's refusals did not keep any claim of B alive.
9. Controller unreachable: spawn rules still work from local state; merge check G3.1 is skipped and logged; no
   exception leaves the hook.
10. A state file in today's format loads; its record blocks only its own work item.
11. All existing tests in the file still pass, changed only where they assert the repo-wide refusal.

## 5. Pipeline

- One build task, security-sensitive (the guard gates merges). It replaces task H (U9) of
  `session-audit-2026-12-05`; H is not built separately.
- Tests first, in the same task. Gate `fleet-gate`.
- Review by Codex (`kind="security_review"`, terra, high), so the builder is not Codex: Sonnet or Opus when a Claude
  account is free, DeepSeek otherwise is not suitable (not bounded, security-sensitive). If no Claude account is
  free, Codex builds and a Claude model reviews in session.
- The builder edits only the worktree copy of the hook. The live hook changes when the branch is merged; every
  open orchestrator session then runs the new code on its next hook event. Merge when no other session is mid-merge.
- After merge: one live check with two sessions on two work items (both spawns allowed), and one handover with
  `FLEET_CLAIM_RELEASE`.

## 6. Open questions for the owner

1. Merge lease length: 5 minutes proposed. Shorter risks two merges inside one post-merge gate run; longer makes
   sessions wait.
2. G3.1 (only the item's holder merges its tasks): keep, or allow any session to merge a gated branch?
3. Should a release (G6) also be possible from the dashboard, for a session that was closed without releasing and
   whose item is stored `blocked`? Not in this spec; without it such an item is taken over only after the owner
   sets it to `open` and 30 idle minutes pass.

## 7. Not in this spec

Changes to the controller, `budget.py` or `nodes/runner.py`; a server-side claim store; the dashboard.
