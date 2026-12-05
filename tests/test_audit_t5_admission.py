"""T5.3 of docs/SPEC-tandem-audit-fixes-2026-12-05.md: the gate refusal lists the node's valid profiles. Run:
uv run --with fastapi --with uvicorn --with httpx python -m unittest -v tests/test_audit_t5_admission.py
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "master" / "controller"))

import task_nodes  # noqa: E402


def node(profiles):
    return {"id": "n1", "name": "n1", "status": "approved",
            "runner": {"version": 2, "agents": {"claude": "/x"}, "gate_profiles": profiles}}


class GateProfiles(unittest.TestCase):
    def why(self, profiles, gate="nope"):
        with mock.patch.object(task_nodes, "runner_offline", return_value=None):
            return task_nodes.eligible(node(profiles), "claude", None, "read-only", gate)

    def test_refusal_names_node_and_valid_profiles(self):
        self.assertEqual(self.why(["pytest", "go", "api"]), "gate profile nope not on node n1; valid: api, go, pytest")

    def test_no_profiles_says_none(self):
        self.assertEqual(self.why([]), "gate profile nope not on node n1; valid: none")

    def test_known_profile_is_fine(self):
        self.assertIsNone(self.why(["pytest"], gate="pytest"))


if __name__ == "__main__":
    unittest.main()
