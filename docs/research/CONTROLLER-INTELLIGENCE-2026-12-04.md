# A smarter controller: lessons from the MDM review-loop session (2026-12-04)

Status: proposal, for the owner's decision. Nothing built.
Authors: Claude (orchestrator, Opus 5.5) for the analysis; DeepSeek (`opencode` map task t-bcfae6a7, $<0.05) mapped
the controller's decision surface; Codex reviews the design (see "Review"). The client data in the source session is
left out; only orchestration behaviour is described.

## 1. What went wrong

**Source.** One orchestrator session on 2026-12-03, 14:15–20:56, onboarding an outbound MDM wave across four repos.
In 6.7 hours it had about 50 owner messages, and about 18 of those were corrections or complaints. It went through
about 17 context compactions. An estimated 8–10 paid tasks were wasted (cancelled after finishing, capped,
respawned or refused). A change merged earlier by the fleet broke a shared dev `terraform apply` for other teams. The
full catalogue (M1–M24) is in the session scratchpad and is summarised here.

| # | Pattern | Mistakes | Cost |
|---|---|---|---|
| 1 | **Said "go", "safe" or "done" without checking the real state.** A commit greenlight was given with 5 required files unstaged. "GO" was given while 16 referenced contracts did not exist at plan time. "Safe to apply" was said while naming the risk. Six files merged unformatted against CI's pinned formatter. | M12 M14 M15 M16 M20 M22 | Highest: the owner found each failure in his own plan, apply or CI run. |
| 2 | **Unproven IaC resource-type swap.** Fleet task t-9120b283 moved a grant to a resource type that cannot import an existing entry. It merged, and the first apply destroyed the old grant. The orchestrator then advised deleting a Terraform-managed entry in the console. | M21 M23 | Broke a shared repo's dev apply; about 1.5 h of owner time. |
| 3 | **Lost the goal across compactions.** The orchestrator commented out publications instead of publishing the wave-1 contracts it was there to test. Owner decisions had to be restated, and the final decision changed three times. | M7 M17 M24 | Many repeated owner restatements. |
| 4 | **Wrong spawn parameters.** A repo path the runner refuses. The wrong base branch: build and review were cancelled after finishing and respawned. Duplicate build/review pairs. Fable spawned although the guard refuses it. | M2 M5 M11 | 5–7 wasted tasks. |
| 5 | **Process bypass.** In-session subagents did write work. Fleet output was copied into the owner's checkout with no review or gate. Reviews ran outside the fleet record. | M3 M6 M9 | Owner: "your role as the controller is to ensure we don't commit untested work from the fleet". |
| 6 | **Open-ended briefs.** 5+ investigation tasks on one IAM question the owner had already answered. A builder read stale copies of the source of truth. | M4 M10 M16 | About 5 tasks, 30 min. |
| 7 | **Controller gaps, not judgement.** `complete_task` accepts a `capped` task. `message_task` returns 409 while a task works. No UI control for the override the refusal tells you to use. No liveness signal for a running CLI agent. | M1 M8 M13 M18 | Wrong owner instructions; a task record lost. |
| 8 | **Options shown too late.** Trade-offs (revert-only vs revert+import) were laid out only after the owner asked twice. | M24 | Decision churn. |

**Diagnosis.** Patterns 1–6 and 8 are orchestrator *judgement*, not controller code. The controller's "intelligence"
today is about money and placement: budget rules, model guards, ranking, limit handoff. It does nothing about
correctness. No controller check stands between "a fleet task finished" and "the owner is told to commit or apply". So
every correctness decision rests on one long chat session, which loses context each time it compacts. Pattern 7 is
plain controller bugs.

## 2. What the research says

- **Most multi-agent failures come from system design and verification, not from model capability.** The MAST study
  sorted 14 failure modes from 1,600+ traces into three groups: system design, inter-agent misalignment and task
  verification. It argues for structural fixes over better prompts.
  [arXiv 2503.13657](https://arxiv.org/abs/2503.13657v3),
  [NeurIPS 2025](https://neurips.cc/virtual/2025/poster/121528),
  [project page](https://sky.cs.berkeley.edu/project/mast/).
  Our patterns 1 and 5 are its "task verification" group exactly.
- **The LLM proposes; deterministic code decides.**
  - Policy engines check every action against rules before it runs
    ([ToolGuard / policy adherence](https://arxiv.org/html/2507.16459v2),
    [DZone](https://dzone.com/articles/enterprise-ai-agent-guardrails)).
  - A persisted state machine is the only authority on what may happen next, and it returns a readable 409 for an
    out-of-order step ([loan-agent write-up](https://dev.to/pablets/build-a-production-grade-conversational-loan-agent-langgraph-mcp-and-durable-banking-1kmc)).
  - A recent paper argues the control layer over coding agents should be deterministic: hash-chained audit, a phase
    state machine with requirement→file→test traceability. It argues against "more LLM orchestration"
    ([arXiv 2606.26924](https://arxiv.org/pdf/2606.26924)).
  - Keep the model in one node and the rest as testable code
    ([Stack Overflow blog](https://stackoverflow.blog/2026/10/07/part-1-make-your-ai-agents-boring-the-determinism-layer/)).
- **Context is decisions, not messages.** Subagents given only a summary miss upstream decisions; "actions carry
  implicit decisions" ([Cognition](https://cognition.ai/blog/dont-build-multi-agents)). Anthropic's lead-agent design
  gives each delegate an objective, an output format, its sources and its boundaries
  ([Anthropic](https://www.anthropic.com/engineering/multi-agent-research-system)).
  - Our M10 (stale sources) and M17 (goal lost) are this failure.
- **Trust nothing a worker says; verify.** Silent false success ("all tests pass" with a coverage gap) is the most
  cited production failure ([dev.to postmortem](https://dev.to/dibi8/multi-agent-pipeline-postmortem-5-ways-subagent-orchestration-goes-wrong-2026-i0e),
  [Splunk](https://www.splunk.com/en_us/blog/artificial-intelligence/multi-agent-system-failures.html)).
- **Durable state, idempotent starts.** Workflow engines replay from an event log. Retries still need an explicit
  "new work or recovering existing work?" policy ([Temporal](https://temporal.io/blog/durable-execution-means-deciding-what-survives-failure.md),
  [Temporal AI docs](https://docs.temporal.io/ai)).
  - Our M5 duplicates and M18 "is it still running?" are this failure.
- **Escalate at thresholds and before irreversible actions**, with a human approval step
  ([OpenAI guide](https://cdn.openai.com/business-guides-and-resources/a-practical-guide-to-building-agents.pdf),
  [OpenAI guardrails docs](https://developers.openai.com/api/docs/guides/agents/guardrails-approvals)).

Most sources above are practitioner blogs and 2025–26 preprints. Only MAST and the Anthropic and Cognition posts are
primary, widely cited sources. The direction is consistent across all of them.

**Conclusion.** Don't make the controller "smarter" by adding an LLM to its decisions. Make the controller the
deterministic authority on *correctness* as it already is on *budget*. It should hold the goal and the owner's
decisions durably, and refuse the out-of-order or unverified step with a readable reason. The orchestrator LLM stays
the proposer.

## 3. What the controller is today (DeepSeek map, verified)

Checked against source on 2026-12-04:

- **Admission covers money, not correctness.** `task_admission.create_task` runs about 30 checks: brief, kind, mode,
  profile pin, model guard, rule 0, accounts, placement, independence, prompt size. None of them reads the plan or
  work item. Nothing checks the repo path (only `batch.py:71` and the map kind do), the base branch, or a duplicate
  active task.
- **`capped` counts as RESUMABLE** (`task_state.py:38`), so `complete` (`tasks.py:523`) marks a capped task done (M1).
- **`message` on a working task is a 409** (`tasks.py:464`), and nothing queues the message (M8).
- **`complete` accepts every RESUMABLE state** (`tasks.py:523-528`), not only `capped`. It can also mark `failed`,
  `blocked` and `interrupted` tasks done (Codex review).
- **The same rules are written in several places:**
  - `REVIEW_KINDS` is defined 4 times: `budget.py:21`, `briefs.py:9`, `intel_routes.py:20`, `loopheal.py:17`.
  - Builder independence is re-implemented in `task_admission.check_independence`, `handoff.rank_slots`,
    `reviewer._excluded_by_builder` and `batch.check_reviewer`.
  - The model guard and rule 0 are also re-implemented in `budget.admit` and `handoff.rank_slots`.
    `reviewer._profile_for` repeats the model guard but not rule 0.
- **Tasks have no `work_item` field.** `TaskIn` (`task_admission.py:26-68`) and the MCP `spawn_task` can't send one.
  The durable plan holds only `work_item`, `next_steps`, status and revision (`leader.py:22-69`). So no task can be
  tied to a plan item today.
- **No record of what was reviewed or merged.** Task records keep the runner-reported branch, but not the reviewed
  head/base SHAs or a merge record (`task_state.py:154-166`).
- **`handoff._insert` creates tasks without `create_task`'s checks** (brief, profile pin, link, prompt split). It
  reuses the source row's gate, policy and mode.
- **Some transitions write state with no event or by two paths:**
  - No event: `handoff.claim`/`unclaim`, and `handed_off` written on the source by `_insert` or `replaces`.
  - Can be silent: `stall.stop(quiet=True)`.
  - Two paths each for `failed→queued`, `review→done` and `queued→working`.
  - The dashboard investigation (separate session) covers how these show up on screen.
- **Several things the orchestrator sends are taken on trust:**
  - `gate` is any string (validated only by runner v2 profiles).
  - `re_review`'s `origin_kind` is self-declared.
  - `paths` is silently dropped on non-map kinds.
  - `set_chain` accepts any model/profile with no model guard.
- **`report_activity` can't record work on the fleet account.** It accepts only slot labels, and the fleet account
  has no label: `fleet` and `claude@master/fleet` both return 400 "unknown account label".

## 4. Proposals

Ranked by cost avoided per unit of build effort. Each names the mistakes it would have prevented. "Refuse" means a
409/400 with a reason that names the fix and who can make it.

### P1 Correctness gate before "go" (patterns 1, 5; M6 M12 M16 M19 M20) — highest value

**Prerequisite: provenance.** Record immutable **attestations** of `(repo, base_sha, head_sha, diff_hash, gate
result, verdict, reviewer model)`:
- the runner reports the head SHA and diff hash when a build settles;
- a review is recorded against the exact `head_sha` it read;
- a merge done by the orchestrator records the merged SHAs.

Today none of this exists (section 3), and `review_of`/parent lineage (`task_admission.py:450-457`,
`controller.py:1960-1969`) can't show which SHA was reviewed. Without it, P1 would either pass false merges or reject
ordinary pipeline work. File names are no merge proof: they miss conflict resolutions, generated files, cherry-picks
and concurrent changes on the target (Codex review).

**Then** a controller tool, `verify(work_item, action, target)`, where `action` is `commit`, `merge` or `apply` and
`target` is a branch or worktree path. It returns PASS/FAIL per check and records a `verifications` row with an id.
The checks:

1. **Approved ancestry.** Every fleet commit on `target` since base is covered by an APPROVE attestation, from a model
   other than the builder's, with a passing gate. The check compares commit ancestry and diff hashes, not file names.
   Anything on `target` that no attestation covers is listed: a hand edit, a missing file, an excluded file (M12 M19).
2. **CI parity.** Run the repo's CI lint and format commands at their pinned versions. The gate profile is declared per
   repo (`gate_profiles`) and derived from the CI config once, by hand; it is not guessed per run.
3. **IaC warning** (P2) when the diff touches IaC files.

**Rule for the orchestrator:** never tell the owner "go", "safe" or "commit" without a PASS `verify` id in the same
message. The controller can't police chat, so this is a CLAUDE.md rule plus a visible record: Live shows each verify
and its result.

**Optional enforcement:** for merges the orchestrator does, `complete_task` on a build refuses without a PASS verify
for its branch. For repos the owner commits himself, an *owner-installed* pre-commit hook can query `verify`. That is
his choice; models never install hooks in his repos.

### P2 IaC change guard (pattern 2; M21 M23)

A diff classifier in the controller, plain text with no LLM. On a `.tf` diff where a `resource "<type>" "<name>"` is
removed and an address with the same name is added under a different type (or an address moves with no `moved` block),
it flags the change as **possibly state-migrating**. This is a **warning and a review template, not proof**:
Terraform address changes include modules, `count`/`for_each`, same-type renames, import blocks, provider replacement
behaviour and state that already differs from config. No text diff can prove state is preserved (Codex review).

- **Review brief.** The brief gets a mandatory section: "prove the migration path from provider docs or source.
  `moved`, `import` or `removed` supported? Any destroy-then-create gap?" The verdict must answer it, or the review
  counts as CHANGES. Route to Codex (`review`), as MASTER-INSTRUCTIONS 2026-12-03 requires. Don't relabel it
  `security_review`: infra migration is not a security review, and the two kinds have separate budget routing
  (`batch.py:28-31`, `budget.py:36-43`).
- **Owner review.** A flagged change needs the owner's recorded decision (P3) plus machine-readable evidence: a
  `terraform plan -json` with no delete action on the old address, or the owner accepting the destroy.
- **Pilot first.** Run it non-blocking for a few weeks, then make it a `verify` failure.

### P3 Work-item contract: durable goal and decisions (patterns 3, 6, 8; M4 M7 M10 M17 M24)

**Prerequisite: linkage.** Add an optional `work_item` field to `TaskIn` and to the MCP `spawn_task`. Migrate the
`plan_items` schema, and define who may write each field and the CAS semantics (`put_plan` revisions already exist,
`leader.py:48-56`). Without that key, the branch refusal, brief injection, investigation counting and duplicate
detection below have nothing reliable to key on (Codex review).

Extend `plan_items` with fields the orchestrator writes once and the controller keeps:

- `goal` (one sentence), `repos` with `target_branch` per repo.
- `sources_of_truth` (paths a builder must read).
- `excluded` (files or paths the owner ruled out).
- `decisions[]`: an immutable history, `{id, at, by, text, supersedes}`, written by a new MCP tool
  `record_decision`. The "current" view follows `supersedes` links; nothing is deleted or rewritten.
- `open_questions[]`.

**Use at spawn time.** This closes the "no spawn-time check reads the plan" gap.

- A spawn with `work_item` gets the goal, decisions, sources and exclusions prepended to its brief automatically, so
  no hand-copying is needed (M10).
- A spawn whose `repo` or base branch disagrees with the work item's `target_branch` is refused (M5).

**Use at resume.** `get_plan(work_item)` returns the contract in under 1 KB, so a resumed or compacted orchestrator
re-reads decisions, not chat (M7 M17). Restated owner decisions become a `record_decision` call instead of being
re-derived.

**Investigation budget.** Each open question has a controller-issued id and a cost/time budget, defaulting to 2
read-only tasks or about $1. A spawn tagged with the question past its budget is refused with "escalate to the owner
with what you know" (M4). The cap only counts tagged spawns, so the brief template must require the tag on read-only
work inside a work item. A reworded untagged spawn bypasses it; Live shows untagged read-only tasks under a work
item.

### P4 Spawn preflight (pattern 4; M2 M5 M11)

Inside `create_task`, before admission:

- **Repo check.** `repo` must be absolute and inside the selected node's repo allowlist, checked on that node. An
  allowlist, not an arbitrary existence probe, so admission can't be used to map a node's filesystem.
- **Duplicate refusal by intent key, not title.** Pipeline and leader tasks have repetitive titles on purpose. The
  leader already dedupes pending reviews by lineage (`leader.py:211-242`), and pipelines adopt a just-created build
  (`controller.py:2022-2037`). So the key is an explicit idempotency/intent key `(work_item, repo, kind, role)`. An
  active task with the same key is a 409 naming it (M5).
  - Exempt: limit handoffs, stall reroutes, `replaces` continuations, distinct review rounds, pipeline/leader-created
    tasks.
  - Override: `allow_duplicate` with a reason, recorded in `decisions`.
- **`dry_run=true`.** Returns the admission decision (model, account, guard result, placement) without creating a
  task. It must be side-effect free: no slot reservation, no `decisions` row, no event. Its answer is a preview that
  may be stale a second later, not a guarantee (M11). It is not called from `leader`/pipeline paths, which keep calling
  `create_task` directly.
- **Refusals name the fix and the actor**, e.g. "owner only: Budget page → Fable rule → accounts". They never point at
  a control that doesn't exist (M13). Add a test that every refusal text naming a UI control matches a real UI route.

### P5 One rule module, one state writer (map findings; prevents drift)

Two parts, at different risk levels. Neither is a "pure move" (Codex review): the imports already depend on each
other. `task_admission` imports `handoff` lazily for independence, and `handoff` uses task-layer constants.

- **5a, low risk: shared pure helpers.**
  - Extract `REVIEW_KINDS`, the model-guard predicate, rule 0 and the builder-independence predicate into one module
    with no imports from the task layer.
  - Have `budget`, `handoff`, `reviewer`, `batch`, `intel_routes`, `briefs` and `loopheal` call it.
  - Four copies of the independence check is how a reviewer proposal and admission come to disagree.
- **5b, later: transactional lifecycle operations.**
  - `handoff.claim`/`_insert` write `resolution` inside an atomic insert-plus-claim transaction
    (`handoff.py:1077-1127`). Keep that atomicity.
  - Add domain operations (`claim`, `hand_off`, `stall_stop`) that commit first and then emit an event. Don't force
    these writes through the generic `transition`.
  - `_insert` reuses the shared validators where they apply to a handoff.
  - Merge the duplicate paths for `failed→queued` and `review→done` here. This also feeds the dashboard truth problems
    the separate investigation found.
- Validate `gate` against `gate_profiles` on every runner version. Refuse `paths` on non-map kinds instead of
  dropping it. Run `set_chain` entries through the model guard.

### P6 State truth and small controller fixes (pattern 7; M1 M8 M13 M18)

- **Completion rules.** `complete_task` succeeds by default only from `review`. From `capped`, `failed`, `blocked` or
  `interrupted` it is refused unless `accept_partial=true` with a reason and an outcome, recorded on the task. The
  trimmed view says "capped: no verdict" (M1). Today every RESUMABLE state completes.
- **Messages to a working task.** Don't add a generic queue yet. The pipeline deliberately treats an active builder as
  non-messageable and has its own deferred-fix state (`controller.py:1987-2013`). A blind queue could deliver stale
  instructions after the task has produced a result, been handed off or been superseded (Codex review). Instead:
  - Make the 409 say what to do: "task working; wait_tasks then message, or cancel".
  - Later, add messages tied to a run/session id that are dropped on supersession or handoff, merged with the
    pipeline's deferred fixes, with a runner delivery contract (M8).
- **Heartbeat.** `task_status` shows `last_output_at` from the runner's job log mtime, so the orchestrator can tell
  "running quietly" from "dead" (M18). Unverified: whether the runner exposes log mtime today. The map didn't read
  `nodes/runner.py`.
- **Activity labels.** `report_activity` accepts an account key as well as a label, and the fleet account gets a
  label.
- Budget page: an explicit per-task override control, if the owner wants one (M13). Otherwise refusal texts must stop
  pointing at one.

### P7 Orchestrator protocol: rules, not code (all patterns)

Add to `fleet-batch` and CLAUDE.md, each tied to the mistake it prevents:

1. **Verify before you claim.** "Go", "safe", "done" and "commit" need a PASS `verify` id (P1). A risk you name is a
   blocker until checked, never a footnote (M22).
2. **Present options when the fix has alternatives.** One message, a table of options with cost, irreversibility and
   number of applies, and a recommendation, before the owner asks (M24).
3. **Write decisions down at once.** Each owner decision is a `record_decision`, in the same turn (M7).
4. **One batch per session.** At a compaction or every ~2 h, `put_plan` and hand off to a fresh session. The source
   session had about 17 compactions, and the rule already exists but was ignored. Possible controller nudge: presence
   headers show a session's age, and MCP replies add "long session: hand off" past a threshold. That needs a check of
   what presence records (unverified).
5. **Never hand-copy fleet output into an owner checkout.** Merge a reviewed branch, or don't move it (M6).

## 5. Rollout and measurement

Order revised after the Codex review: process first, then narrow fixes, then provenance, and the gates last, because
they depend on provenance.

| Batch | Contents | Builder | Review |
|---|---|---|---|
| 0 | P7 rules (fleet-batch skill, CLAUDE.md) | orchestrator, docs only | Fable read of the wording |
| A | P6 completion rules, refusal and 409 wording, activity labels; P2 as a non-blocking warning and review template | Sonnet | Sonnet (Codex not needed) |
| B | P3 linkage (`work_item` on tasks, `plan_items` migration, `record_decision`, brief injection) + idempotency keys; then P4 preflight on top | Sonnet | Codex (design-level) |
| C | P5a shared pure helpers | DeepSeek (map first, >10 files) | Codex (reviews DeepSeek builds) |
| D | Provenance attestations (runner head SHA/diff hash, reviewed SHA, merge record); then P1 `verify`; P2 becomes a `verify` check | Sonnet; Opus only if the owner names it | Codex `security_review` (it gates merges) |
| E | P5b transactional lifecycle ops, message delivery contract | Sonnet | Codex |

Each batch is spec-first per the pipeline, and the owner approves the spec before any build.

**Measures, before and after, per orchestrator session:**
- owner corrections per hour;
- wasted paid tasks (cancelled after finishing, duplicate, refused);
- compactions per batch;
- `verify` FAIL→fix catches (each one is a "go" the owner didn't have to debunk);
- post-merge breakages traced to fleet tasks.

## 6. Open risks

- **P1 can't stop words.** It makes a false "go" visible and checkable, not impossible. Hard enforcement only exists
  where the controller performs the action (merge/complete).
- **P1, P3 and P7 reduce judgement failures; they don't remove them** (Codex review).
- **P3 brief injection grows every prompt in the work item.** Cap the injected block at about 1 KB and inject only
  the current (non-superseded) decisions. The history stays intact.
- **P2 is a heuristic text match.** It catches type swaps, not every state-moving change, such as `for_each` key
  changes. It is a warning, not proof.
- **Duplicate refusal (P4) may block a legitimate parallel task.** Hence the exemptions and an override with a
  recorded reason.

## Review

- **Codex design review**, t-57b42425 (gpt-5.6-terra, medium): **CHANGES**. 17 findings, all adopted:
  - P1 moved onto provenance attestations instead of file-set equality.
  - P2 became a warning, an owner review and a plan-JSON check, with no relabel to `security_review`.
  - P3/P4 got a `work_item` field and idempotency keys as prerequisites.
  - The P4 repo check uses a node allowlist; `dry_run` is side-effect free.
  - Decisions stay immutable with `supersedes`.
  - P5 was split into pure helpers and transactional ops.
  - P6 completion rules cover every RESUMABLE state; the message queue is deferred.
  - Rollout reordered.
  - Codex confirmed the section-3 claims, with one correction: `reviewer._profile_for` repeats the model guard, not
    rule 0.
