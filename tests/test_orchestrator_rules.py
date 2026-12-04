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

# rule name -> short stable key phrase (matched case-insensitively, whitespace collapsed)
RULES = {
    "c9_work_item_on_spawn": "name `work_item` on every spawn",
    "c9_record_decision": "`record_decision` in the same turn",
    "c9_get_plan_after_compaction": "`get_plan(work_item)` after a compaction",
    "c9_dry_run": "`dry_run` before a paid spawn",
    "c9_accept_partial": "without `accept_partial` and a reason",
    "c9_options_with_cost": "options with cost and reversibility",
    "c9_no_hand_copy": "never hand-copy fleet output",
    "c10e_read_fleet_status": "read `fleet_status` before each wave",
    "c10e_planned_on_limit": "read `planned`",
    "c10e_check_after_reset": "\"resume scheduled\" is a plan, not a result",
    "c10e_never_end_turn_owed": "never end a turn with work owed",
    "c10e_stuck_gate": "gate has shown no result for longer than the gate timeout",
}


def _norm(text):
    return re.sub(r"\s+", " ", text).lower()


def _make(fname, path, rule, phrase):
    def test(self):
        if not path.exists():
            self.skipTest(f"{fname} not present in this checkout")
        self.assertIn(_norm(phrase), _norm(path.read_text()), f"{fname} lost rule {rule}")
    return test


class OrchestratorRules(unittest.TestCase):
    pass


for _f, _p in FILES.items():
    for _r, _ph in RULES.items():
        _slug = re.sub(r"\W+", "_", _f)
        setattr(OrchestratorRules, f"test_{_slug}_{_r}", _make(_f, _p, _r, _ph))

if __name__ == "__main__":
    unittest.main()
