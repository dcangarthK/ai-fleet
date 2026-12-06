"""Orchestrator rules stay written down (docs/SPEC-controller-intelligence.md C9, C10e; AC 24, AC 30).

CLAUDE.md is tracked and always checked. The fleet-batch skill is not tracked by git (.gitignore), so its
checks skip when the file is absent from the checkout.
Run: python3 -m unittest tests/test_orchestrator_rules.py
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = {
    "CLAUDE.md": ROOT / "CLAUDE.md",
    "fleet-batch skill": ROOT / ".claude" / "skills" / "fleet-batch" / "SKILL.md",
}

# rule name -> key phrase or list of phrases, all required (matched case-insensitively, whitespace collapsed)
RULES = {
    "c9_work_item_on_spawn": "name `work_item` on every spawn",
    "c9_record_decision": "`record_decision` in the same turn",
    "c9_get_plan_after_compaction": "after a compaction, call `get_plan(work_item)`",
    "c9_dry_run": "`dry_run` before a paid spawn",
    "c9_accept_partial": "without `accept_partial` and a reason",
    "c9_options_with_cost": "options with cost and reversibility",
    "c9_no_hand_copy": "never hand-copy fleet output",
    "c10e_read_fleet_status": ["read `fleet_status` before each wave", "`used_percent`", "`resets_at`"],
    "c10e_planned_on_limit": ["read `planned`", "`wait`: set your own wake-up for `planned.at`", "`left`: re-send with `message_task`"],
    "c10e_check_after_reset": "\"resume scheduled\" is a plan, not a result",
    "c10e_never_end_turn_owed": "never end a turn with work owed",
    "m4_owner_wait_is_blocked": ["next step is an owner decision", "status `blocked`, never `open`"],
    "c10e_stuck_gate": "gate has shown no result for longer than the gate timeout",
    # docs/SPEC-tandem-audit-fixes-2026-12-05.md T1
    "t1_batched_owner_ask": ["one owner question covers spec approval, build, merge and install", "never ask again for each step"],
    "t1_standing_envelope": "under about 200 changed lines, no new permissions or wire changes",
    "t1_queue_while_waiting": "queue every step that does not depend on the answer",
    "t1_device_check": ["confirm the new build is the one running", "one numbered checklist"],
    "t1_logging_with_fix": "ships its logging in the same build as the fix",
    "t1_owed_check": "never silently dropped",
    "t1_build_sizing": ["one build task per spec part", "more than about 8 files", "read its `cap` field"],
    "t1_one_item_per_chat": ["start a fresh session for the next work item", "never drive the same work item",
                              "merges into one repo happen one at a time", "FLEET_CLAIM_RELEASE=<work item>"],
    "t1_audit_pack": ["over 60 kb is split by area or condensed", "`kind=\"audit\"`"],
    "t1_gate_doc": ["gate=\"<gate profile name, e.g. fleet-gate>\"", "`gate_profiles`"],
    "t1_budget_refusal_final": "never relabel a task's kind",
    "t1_no_real_install": "never run install, packaging or login-item scripts against the owner's real machine",
    "t1_edit_tools": ["not `sed -i`, heredocs or `python3 -` scripts", "one command per bash call"],
    # docs/SPEC-session-audit-fixes-2026-12-06.md S6
    "s6_done_with_merge": "set to `done` in the same turn as its merge",
    "s6_owner_check_in_closing_question": ["goes in the closing question", "never a tool call that waits on the owner"],
    "s6_web_research_not_review": ["web research is done by the orchestrator or a `kind=\"audit\"` task", "never a `review` task"],
}

# CLAUDE.md only (not batch-loop rules, so not mirrored in the fleet-batch skill)
CLAUDE_ONLY_RULES = {
    "s6_compact_instructions": ["## compact instructions", "work item", "task ids", "revisions",
                                "device recipes by file reference", "open owner questions"],
    # docs/SPEC-session-audit-2026-12-05-fixes.md U6, U8.3
    "u6_stale_tools": ["`fleet_status` returns `mcp.stale` true", "tell the owner once",
                       "list the task ids you cannot close", "start the next batch in a fresh session",
                       "never work around the missing parameter"],
    "u8_review_of": ["every review names `review_of`", "never lands on the model that wrote the work"],
}


def _norm(text):
    return re.sub(r"\s+", " ", text).lower()


def _make(fname, path, rule, phrase):
    def test(self):
        if not path.exists() and fname != "CLAUDE.md":
            self.skipTest(f"{fname} not present in this checkout")
        text = _norm(path.read_text())  # a missing CLAUDE.md raises and fails
        for ph in ([phrase] if isinstance(phrase, str) else phrase):
            self.assertIn(_norm(ph), text, f"{fname} lost rule {rule}: {ph}")
    return test


class OrchestratorRules(unittest.TestCase):
    pass


for _f, _p in FILES.items():
    for _r, _ph in RULES.items():
        _slug = re.sub(r"\W+", "_", _f)
        setattr(OrchestratorRules, f"test_{_slug}_{_r}", _make(_f, _p, _r, _ph))
for _r, _ph in CLAUDE_ONLY_RULES.items():
    setattr(OrchestratorRules, f"test_CLAUDE_md_{_r}", _make("CLAUDE.md", FILES["CLAUDE.md"], _r, _ph))

if __name__ == "__main__":
    unittest.main()
