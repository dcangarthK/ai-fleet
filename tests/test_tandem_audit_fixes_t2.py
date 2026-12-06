"""T2 acceptance tests for the 2026-12-05 Tandem audit fixes.

Run this file in its own process:
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest -v tests/test_tandem_audit_fixes_t2.py
"""
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from tests.test_controller import FakeRunner, W
from tests.test_limit_handoff import HandoffBase

import budget
import task_nodes
import task_run
import tasks
from store import db


class TandemAuditT2Tests(HandoffBase):
    @classmethod
    def setUpClass(cls):
        # These tests put tasks in 'capped' by hand and then continue or resume them. Two background paths would
        # act on the same task: continuation_sweep (task_run.py:501) and poll_task's capped branch (task_run.py:243),
        # which auto-continues any task it saw 'working' when the tick started. Patch both before the client starts
        # its lifespan, so the poll loop never runs the real functions and there is no in-flight tick to race.
        cls._poll_task = patch.object(task_run, "poll_task", AsyncMock(return_value=None))
        cls._poll_task.start()
        cls.addClassCleanup(cls._poll_task.stop)
        cls._sweep = patch.object(task_run, "continuation_sweep", AsyncMock(return_value=[]))
        cls._sweep.start()
        cls.addClassCleanup(cls._sweep.stop)
        super().setUpClass()

    def test_continuation_keeps_original_prompt_and_messages_before_trimming_handoff(self):
        original = "original-" + "p" * 5_000
        source = self.build(prompt=original)
        with db() as c:
            c.execute("UPDATE tasks SET state='capped', branch='fleet/source' WHERE id=?", (source["id"],))
        response = self.c.post(f"/api/tasks/{source['id']}/message", json={"text": "owner-message: finish T2"}, headers=W)
        self.assertEqual(response.status_code, 200, response.text)
        with db() as c:
            c.execute("UPDATE tasks SET state='capped', branch='fleet/source', result=? WHERE id=?",
                      ("handoff-" * 10_000, source["id"]))

        child_id = self.c.portal.call(tasks.auto_continue, source["id"])

        child = tasks.get_task(child_id)
        self.assertIn(original, child["prompt"])
        self.assertIn("owner-message: finish T2", child["prompt"])
        self.assertIn("Handoff summary was cut", child["prompt"])
        self.assertLessEqual(len(child["prompt"].encode()), tasks.CONTINUATION_PROMPT_MAX)

    def test_approve_denials_resume_is_not_message_history(self):
        task = self.build()
        with db() as c:
            c.execute("UPDATE tasks SET state='capped' WHERE id=?", (task["id"],))
        self.c.portal.call(lambda: task_run.resume(tasks.get_task(task["id"]), "Approved: Bash. Continue the task.", [],
                           reset_auto_approvals=True))
        self.assertEqual(tasks.get_task(task["id"])["message_history"], [])

    def test_long_message_history_keeps_original_prompt_whole(self):
        original = "original-" + "p" * 5_000
        source = self.build(prompt=original)
        history = [f"old-{i}-" + "m" * 1_000 for i in range(30)] + ["newest-message"]
        import json
        with db() as c:
            c.execute("UPDATE tasks SET state='capped', branch='fleet/source', result='handoff', message_history=?"
                      " WHERE id=?", (json.dumps(history), source["id"]))
        prompt = task_run.continuation_prompt(tasks.get_task(source["id"]), source["id"])
        self.assertIn(original, prompt)
        self.assertIn("newest-message", prompt)
        self.assertNotIn("old-0-", prompt)
        self.assertIn("older message(s) dropped", prompt)
        self.assertLessEqual(len(prompt.encode()), tasks.CONTINUATION_PROMPT_MAX)

    def test_durable_context_over_8k_fits_whole_and_only_handoff_is_cut(self):
        original = "original-" + "p" * 4_000
        source = self.build(prompt=original)
        history = [f"msg-{i}-" + "m" * 1_000 for i in range(6)]
        import json
        with db() as c:
            c.execute("UPDATE tasks SET state='capped', branch='fleet/source', result=?, message_history=?"
                      " WHERE id=?", ("handoff-" + "h" * 20_000, json.dumps(history), source["id"]))
        prompt = task_run.continuation_prompt(tasks.get_task(source["id"]), source["id"])
        self.assertIn(original, prompt)
        for message in history:
            self.assertIn(message, prompt)
        self.assertNotIn("dropped", prompt)
        self.assertIn("Handoff summary was cut", prompt)
        self.assertLessEqual(len(prompt.encode()), tasks.CONTINUATION_PROMPT_MAX)

    def test_capped_job_keeps_cap_and_displays_context_limit(self):
        task = self.build(worktree=False)
        FakeRunner.jobs[task["id"]].update(
            state="capped", exit_code=0, result="stopped", gate={"state": "skipped"},
            cap={"reason": "context", "context": 155_000, "limit": 150_000},
        )

        self.c.portal.call(tasks.poll_task, task["id"])

        row = self.get(task["id"])
        self.assertEqual(row["cap"]["reason"], "context")
        self.assertEqual(row["display"]["label"], "Capped: context 155k / 150k")

    def test_unreachable_event_is_once_per_outage_and_rearms_after_good_poll(self):
        task = self.build()
        task_run.clear_unreachable(task["id"])
        before = len(self._events(task["id"]))
        failed = HTTPException(503, "runner error")
        with patch.object(task_nodes, "runner_call", new=AsyncMock(side_effect=failed)):
            for _ in range(10):
                self.c.portal.call(task_run._poll_task, task["id"])
        self.assertEqual(len(self._events(task["id"])), before + 1)

        self.c.portal.call(task_run._poll_task, task["id"])
        with patch.object(task_nodes, "runner_call", new=AsyncMock(side_effect=failed)):
            self.c.portal.call(task_run._poll_task, task["id"])
        self.assertEqual(len(self._events(task["id"])), before + 2)

    def test_codex_tokens_without_reported_cost_get_an_estimate(self):
        task = self.ok(agent="codex", model="gpt-5.6-terra", kind="build", gate="pytest")
        FakeRunner.jobs[task["id"]].update(
            state="exited", exit_code=0, gate={"state": "passed"},
            usage={"input": 1_000_000, "cached": 2_000_000, "output": 500_000,
                   "cost_usd": None, "model": "gpt-5.6-terra"},
        )

        self.c.portal.call(tasks.poll_task, task["id"])

        with db() as c:
            row = c.execute("SELECT cost_usd, cost_source FROM agent_usage WHERE task_id=?", (task["id"],)).fetchone()
        self.assertEqual(row["cost_source"], "estimate")
        self.assertEqual(row["cost_usd"], budget.estimate_codex_cost("gpt-5.6-terra", 1_000_000, 2_000_000, 500_000))

    @staticmethod
    def _events(task_id):
        with db() as c:
            return list(c.execute("SELECT id FROM events WHERE task_id=? AND type='task.unreachable'", (task_id,)))


if __name__ == "__main__":
    unittest.main()
