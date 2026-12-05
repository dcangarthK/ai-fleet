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

if __name__ == "__main__":
    unittest.main()
