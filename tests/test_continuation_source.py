"""S3 (docs/SPEC-session-audit-fixes-2026-12-06.md): a continuation takes its brief from the root of the chain,
and the work item is passed on, through two continuations in a row.

Run this file in its own process:
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest -v tests/test_continuation_source.py
"""
import unittest
from unittest.mock import AsyncMock, patch

from tests.test_limit_handoff import HandoffBase

import task_run
import tasks
from store import db


class ContinuationSourceTests(HandoffBase):
    @classmethod
    def setUpClass(cls):
        # The tests cap tasks by hand and call auto_continue themselves. The app's poll loop would continue the
        # same task first, either through continuation_sweep (task_run.py:501) or through poll_task's capped branch
        # (task_run.py:243), leaving the test with no child. Patch both before the lifespan starts so no background
        # tick can run the real functions.
        cls._poll_task = patch.object(task_run, "poll_task", AsyncMock(return_value=None))
        cls._poll_task.start()
        cls.addClassCleanup(cls._poll_task.stop)
        cls._sweep = patch.object(task_run, "continuation_sweep", AsyncMock(return_value=[]))
        cls._sweep.start()
        cls.addClassCleanup(cls._sweep.stop)
        super().setUpClass()

    def _cap(self, task_id, handoff):
        with db() as c:
            c.execute("UPDATE tasks SET state='capped', branch='fleet/root', result=? WHERE id=?", (handoff, task_id))

    def test_two_continuations_carry_the_whole_root_brief_and_work_item(self):
        root_brief = "ROOT-BRIEF:" + "r" * (5_000 - len("ROOT-BRIEF:"))
        self.assertEqual(len(root_brief.encode()), 5_000)
        root = self.build(prompt=root_brief)
        with db() as c:
            c.execute("UPDATE tasks SET work_item='item-s3' WHERE id=?", (root["id"],))
        self._cap(root["id"], "first handoff " + "h" * 3_000)
        first = self.c.portal.call(tasks.auto_continue, root["id"])
        self.assertTrue(first)
        self._cap(first, "second handoff " + "x" * 9_000)
        second = self.c.portal.call(tasks.auto_continue, first)
        self.assertTrue(second)

        child = tasks.get_task(second)
        self.assertIn(root_brief, child["prompt"])
        self.assertEqual(child["prompt"].count("Original task:"), 1)  # the root brief, not a brief inside a brief
        self.assertIn(f"capped task {first}", child["prompt"])
        self.assertIn("second handoff", child["prompt"])
        self.assertLessEqual(len(child["prompt"].encode()), tasks.CONTINUATION_PROMPT_MAX)
        self.assertEqual(child["work_item"], "item-s3")
        self.assertEqual(tasks.get_task(first)["work_item"], "item-s3")


if __name__ == "__main__":
    unittest.main()
