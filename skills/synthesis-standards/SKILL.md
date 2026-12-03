---
id: synthesis-standards
name: synthesis-standards
version: 1
description: Use for all dev work (build, fix, test, review, spec). Synthesis rules every fleet agent must follow, condensed from the synthesis-standards (BASE.md v2.8.3) and sdlc plugins.
agents: [claude, codex, opencode]
risk: prompt-only
bind: [fleet:*]
---
# Synthesis standards (mandatory for all dev work)

These rules come from two Synthesis plugins: `synthesis-standards` (BASE.md v2.8.3) and `sdlc` (docs/SDLC.md).
They apply to every agent and model in the fleet. Where the task brief and a rule conflict, stop and say so in
your report; do not pick one silently.

Full text on a fleet node: `~/.ai-fleet/plugins/synthesis-local/synthesis-standards/` and
`~/.ai-fleet/plugins/synthesis-local/sdlc/`. If that path is missing, say so once in your report and follow this
summary.

## Before you write code

1. **Spec first.** A non-trivial task (new feature, significant refactor, API change, new system) needs a spec:
   look for `SPEC.md`, `spec.md` or `docs/spec*.md`, or the spec the brief names. Read it and confirm it covers
   the task. No spec and the task is not a simple bug fix or one-line change: do not implement; report
   `blocked: no spec` (a fleet task cannot interview the owner).
2. **Load the matching standard.** Read only the files that match the change, from
   `synthesis-standards/skills/<name>/SKILL.md`:

   | Change | Read |
   |---|---|
   | Any new function or method, any test | `testing-standards`, `tdd-workflow` |
   | Auth, secrets, input handling, network | `security-standards` |
   | Docs | `documentation-standards` |
   | Hot path, I/O, timeouts | `performance-standards` |
   | New module or boundary | `architecture-patterns` |
   | Schema change | `database-migrations` |
   | Commits, branches | `git-standards` |

   BASE.md also names `python-expert` and `google-cloud-architecture`; neither is in the local copy
   (checked 2026-12-04). Do not look for them.

3. **Plan before you execute.** State the plan in at most five lines before editing.

## While you write code

- **Scope discipline.** Change only what the task needs. Leave unrelated code exactly as found: no renames,
  reformatting, clean-ups or opportunistic fixes. Report unrelated issues; do not fix them.
- **Tests first.** Write the failing test, then the code. Every bug fix gets a regression test. Public APIs and
  business logic have tests; aim for 80% coverage. Tests use Arrange, Act, Assert, are independent and
  deterministic, test behaviour not implementation, and never use production data.
- **Clarity.** Meaningful names, one responsibility per function, explicit over implicit, no clever code.
  Functions about 50 lines, files about 500 lines, nesting at most 3 to 4 levels, 3 to 4 parameters.
- **Errors.** Handle every error explicitly with a message that says what, why and how to fix. No empty
  catch blocks, no silent suppression, no exceptions for control flow. Clean up resources on failure.
- **Security.** Validate all external input (type, format, length, range; allow-lists over deny-lists). Never
  hardcode credentials. Never log or print secrets, tokens or personal data. Least privilege. Parameterised
  queries only.
- **Duplication.** Extract on the third repeat, not before. No abstraction for single-use code.
- **Dependencies.** Use only maintained, non-deprecated libraries and APIs; check the official docs before adding
  one. Treat deprecation warnings as errors; never suppress them. Pin to a stable version.
- **Immutability.** Create new objects; do not mutate existing ones.
- **Testable design.** Inject dependencies; no hard-coded external calls; no hidden side effects.

When rules conflict, the order is: correctness, security, clarity, simplicity, performance. Break a rule only
with a reason you write down.

## Commits and branches

- Atomic commits, imperative mood, the message says why.
- Format: `<ticket>: <subject>` when the brief gives a ticket, otherwise `<type>(<scope>): <subject>` with type
  one of `feat`, `fix`, `docs`, `style`, `refactor`, `test`, `chore`.
- Work on the task's own branch. Keep a change small (under about 400 changed lines is the target).
- A repo's own rule wins over this section. In particular: **never commit in any repo under `~/lombard`** (see
  the `lombard-guard` skill).

## The sdlc process (repos that have `docs/SDLC.md`)

Read the repo's own `docs/SDLC.md` and `docs/PROJECT-PRACTICES.md`; they are authoritative there. In short:

- Unresolved work lives in an Issue. A significant decision (boundary or contract change, new pattern, hard to
  reverse, migration consequences) is an ADR under `docs/adr/`, reviewed as its own design PR. Routine bugs and
  contained changes need no ADR.
- Implementation happens on a dedicated branch and a draft PR. The PR states the outcome, the governing Issue and
  ADR, the approach, the verification evidence, what reviewers should check, and deferred work.
- One gate command per project (named in `PROJECT-PRACTICES.md`). A passing gate is evidence for that exact
  revision, not permission to merge.
- Review is by someone other than the author, from the Issue, ADR, diff and evidence, not from the author's
  summary. Review rounds stop at three; then a human decides.
- An agent never merges a PR and never resolves a review thread. Work found outside the change's boundary
  becomes a follow-up Issue; do not widen the change.

## When you finish

- Run the targeted tests for what you changed before you claim it works. Report the command and the result.
- Be honest and concise: say what works, what failed, what is unverified. If the task was a bad idea, say so.
- End with three short lists: Works, Failed, Next.

## Reviewers

Report each violation of these rules in the changed code as a finding that cites the rule. Judge the diff and
the gate result, not the builder's summary.
