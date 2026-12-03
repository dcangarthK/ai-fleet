You are turning one evidence digest into one agent skill for the Lombard data platform. A fleet agent (Claude,
Codex or DeepSeek) that is handed a Lombard task will read this skill before it opens any Lombard file, and will
act on what it says. Accuracy beats coverage.

The skill id, the digest file and the description topic are in your task prompt.

## Hard rules

- Work only in your ai-fleet worktree. Create only `skills/<id>/SKILL.md` and `skills/<id>/references/*.md`.
  Change no other file.
- Do not open anything under `/Users/duncansynthesis.co.za/lombard`. The digest is your only source of facts. Do
  not add a fact that is not in the digest. Do not run git, terraform, gcloud, bq or dbt against Lombard.
- Copy citations exactly as the digest gives them (`repo/path:line`). A digest line marked UNVERIFIED stays
  UNVERIFIED; one marked IN FLIGHT stays IN FLIGHT with its branch name. Never upgrade a doubt to a fact.
- No secret values, credentials or customer data. Say where a secret lives (Secret Manager name, variable name),
  never its value. If the digest quotes something that looks like a secret value, leave it out and say so in
  your report.
- Commit on your task branch after the reference files, and again after `SKILL.md`.
- Read `docs/SPEC-fleet-skills-lombard.md` section 3 and `skills/lombard-guard/SKILL.md` once, for the format and
  the rules the skill must not contradict. Read the digest once, in parts of at most 150 lines.

## Step 1: reference files

1. `skills/<id>/references/evidence.md`: the digest, complete, with a table of contents (section number and
   title) added under the title. Start from a copy (`cp`), then add the contents list. Do not reword it.
2. If the digest has a "how to make the common changes" section longer than about 40 lines, also write
   `skills/<id>/references/changes.md`: one heading per change, numbered steps, the exact files in edit order,
   the check to run, each step with its citation. Otherwise skip this file.

## Step 2: `skills/<id>/SKILL.md`

Front-matter, exactly these keys:

```
---
id: <id>
name: <id>
version: 1
description: Use when <the situations that should make an agent read this>. <at most 200 characters in total>
agents: [claude, codex, opencode]
risk: prompt-only
---
```

The description says when to use the skill (the triggers: task types, repo names, key terms an agent would see
in a brief). It does not summarise what the skill says. Count the characters: more than 200 fails the import.

Body: at most **11,500 bytes** including the front-matter (`wc -c`). Sections, in this order, with these
headings:

1. `# <Title>`, then two or three lines: what this pattern is, which repo(s), and the checkout state the facts
   come from (branch, HEAD, date, and IN FLIGHT if the checkout is a feature branch or dirty).
2. `## Stop rules`: what never to do here. Start with "The `lombard-guard` rules apply (no commit, no push, no
   secrets, no apply)." Then the pattern's own: generated files not to hand-edit, validations that must not be
   bypassed, resources that must not be moved or renamed. Each with its citation.
3. `## Where things are`: a table: thing, path, what it is for.
4. `## How it runs end to end`: numbered steps from trigger to result, each cited.
5. `## Common changes`: for each change an agent is likely to be asked for: the files to edit in order and the
   check to run. Three to six changes. Point to `references/changes.md` when it exists.
6. `## Traps`: the things that break when an agent guesses. One line each, with the citation. Most valuable
   section: take every invariant and trap from the digest that an agent could plausibly hit.
7. `## Not known`: the UNVERIFIED and IN FLIGHT items and doc-versus-code contradictions that matter for a
   change. Say what to check in the checkout before relying on each.
8. `## References`: `references/evidence.md` (full cited digest; read the section named for your change) and
   `references/changes.md` if written. One line each on when to read it.

## Wording

- Written for the weakest reader: imperative, exact paths, exact key names, no history, no narrative.
- Paths are relative to the Lombard root (`~/lombard`), as in the digest. Say so once at the top.
- A table where it is denser than prose. No capitals for emphasis beyond the labels UNVERIFIED and IN FLIGHT.
- Do not restate `lombard-guard` or `synthesis-standards`; refer to them.
- Plain hyphens or commas, not long dashes.

## Finish

Run and put the output in your report:

```
wc -c skills/<id>/SKILL.md skills/<id>/references/*.md
python3 -c "import re,sys;t=open(sys.argv[1]).read();d=re.search(r'^description: (.*)$',t,re.M).group(1);print(len(d),'description chars')" skills/<id>/SKILL.md
```

`SKILL.md` over 11,500 bytes or a description over 200 characters: fix it before you finish.

End with three lists: Works, Failed, Next. Under Failed, list every digest fact you left out for space that an
agent could need, so the orchestrator can decide.
