"""S4 (docs/SPEC-session-audit-fixes-2026-12-06.md): cleanup_task on a task whose worktree a continuation took over
acts on the newest task of the chain and reports both ids.

Run this file in its own process:
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest -v tests/test_cleanup_chain.py
"""
import unittest

from tests.test_controller import W
from tests.test_limit_handoff import HandoffBase

import task_run
import tasks
from store import db


class CleanupChainTests(HandoffBase):
    def _chain(self, last_state="failed"):
        root = self.build()
        with db() as c:
            c.execute("UPDATE tasks SET state='capped', branch='fleet/root', result='h' WHERE id=?", (root["id"],))
        first = self.c.portal.call(tasks.auto_continue, root["id"])
        with db() as c:
            c.execute("UPDATE tasks SET state='capped', branch='fleet/root', result='h' WHERE id=?", (first,))
        second = self.c.portal.call(tasks.auto_continue, first)
        with db() as c:
            c.execute("UPDATE tasks SET state=? WHERE id=?", (last_state, second))
        return root["id"], first, second

    def test_cleanup_of_root_acts_on_newest_continuation(self):
        root, _first, second = self._chain()
        r = self.c.post(f"/api/tasks/{root}/cleanup?force=true", headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        self.assertEqual(out["id"], second)
        self.assertEqual(out["cleanup_of"], {"requested": root, "acted_on": second})
        self.assertTrue(tasks.get_task(second)["cleaned_at"])

    def test_cleanup_of_root_while_continuation_active_is_409_and_removes_nothing(self):
        root, first, second = self._chain(last_state="working")
        calls = []
        real = task_run.task_nodes.runner_call

        async def spy(node, method, path, *a, **kw):
            calls.append(path)
            return await real(node, method, path, *a, **kw)

        task_run.task_nodes.runner_call = spy
        try:
            r = self.c.post(f"/api/tasks/{root}/cleanup?force=true", headers=W)
        finally:
            task_run.task_nodes.runner_call = real
        self.assertEqual(r.status_code, 409, r.text)
        self.assertFalse([p for p in calls if p.endswith("/cleanup")])
        for tid in (root, first, second):
            self.assertFalse(tasks.get_task(tid)["cleaned_at"])

    def test_non_continuation_child_is_not_part_of_the_chain(self):
        root = self.build()
        with db() as c:
            c.execute("UPDATE tasks SET state='failed' WHERE id=?", (root["id"],))
        child = self.build(parent_id=root["id"], link="retry")
        self.assertEqual(task_run.chain_tip(root["id"]), root["id"])
        self.assertEqual(task_run.chain_root(tasks.get_task(child["id"]))["id"], child["id"])

    def test_chain_root_with_missing_parent_returns_last_task_found(self):
        _root, first, _second = self._chain()
        with db() as c:
            c.execute("UPDATE tasks SET parent_id='t-gone' WHERE id=?", (first,))
        self.assertEqual(task_run.chain_root(tasks.get_task(first))["id"], first)

    def test_cleanup_of_plain_task_reports_itself(self):
        task = self.build()
        with db() as c:
            c.execute("UPDATE tasks SET state='failed' WHERE id=?", (task["id"],))
        out = self.c.post(f"/api/tasks/{task['id']}/cleanup?force=true", headers=W).json()
        self.assertEqual(out["cleanup_of"], {"requested": task["id"], "acted_on": task["id"]})


if __name__ == "__main__":
    unittest.main()
