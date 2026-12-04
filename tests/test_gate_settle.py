"""C10d (docs/SPEC-controller-intelligence.md C10, AC 29): a runner gate that ended `timed_out` or `error` settles
the task to `review` with that gate state, and the task can be messaged. Run (one file per process):
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_gate_settle.py
"""
import unittest

from tests.test_controller import W
from tests.test_limit_handoff import FakeRunner, HandoffBase

import tasks
import task_state

BAD_GATES = {
    "timed_out": {"state": "timed_out", "exit_code": 124, "output_tail": "Ran 3 tests\ngate timed out after 1800 s"},
    "error": {"state": "error", "exit_code": None, "output_tail": "gate could not run: TypeError: boom"},
}


class GateSettleTests(HandoffBase):
    def settled_with_gate(self, gate: dict) -> dict:
        task = self.build()
        FakeRunner.jobs[task["id"]].update(state="exited", exit_code=0, result="built it", gate=dict(gate))
        self.c.portal.call(tasks.poll_task, task["id"])
        return tasks.get_task(task["id"])

    def test_bad_gate_settles_task_to_review(self):
        for state, gate in BAD_GATES.items():
            with self.subTest(gate=state):
                got = self.settled_with_gate(gate)

                self.assertEqual(got["state"], "review")

    def test_bad_gate_is_kept_as_gate_result(self):
        for state, gate in BAD_GATES.items():
            with self.subTest(gate=state):
                got = self.settled_with_gate(gate)

                self.assertEqual(got["gate_result"]["state"], state)

    def test_timed_out_gate_keeps_exit_code_124(self):
        got = self.settled_with_gate(BAD_GATES["timed_out"])

        self.assertEqual(got["gate_result"]["exit_code"], 124)

    def test_message_task_on_a_timed_out_gate_is_accepted(self):
        got = self.settled_with_gate(BAD_GATES["timed_out"])

        r = self.c.post(f"/api/tasks/{got['id']}/message", json={"text": "the gate timed out; check it"}, headers=W)

        self.assertEqual((r.status_code, r.json().get("state")), (200, "working"))

    def test_failed_gate_still_fails(self):
        got = self.settled_with_gate({"state": "failed", "exit_code": 1, "output_tail": "FAILED (failures=1)"})

        self.assertEqual(got["state"], "failed")

    def test_running_gate_keeps_task_working(self):
        got = self.settled_with_gate({"state": "running"})

        self.assertEqual(got["state"], "working")

    def test_stored_bad_gate_is_not_replaced_by_a_missing_one(self):
        task = {"gate": "pytest", "gate_result": {"state": "timed_out", "exit_code": 124}}

        stored = task_state.gate_field({"gate": None}, task)

        self.assertIn('"timed_out"', stored)


if __name__ == "__main__":
    unittest.main()
