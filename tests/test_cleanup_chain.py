"""S4 (docs/SPEC-session-audit-fixes-2026-12-06.md): cleanup_task on a task whose worktree a continuation took over
acts on the newest task of the chain and reports both ids.

Run this file in its own process:
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest -v tests/test_cleanup_chain.py
"""
import unittest

from tests.test_controller import FakeRunner, W
from tests.test_limit_handoff import HandoffBase

import tasks
from store import db


class CleanupChainTests(HandoffBase):
    def _chain(self):
        root = self.build()
        with db() as c:
            c.execute("UPDATE tasks SET state='capped', branch='fleet/root', result='h' WHERE id=?", (root["id"],))
        first = self.c.portal.call(tasks.auto_continue, root["id"])
        with db() as c:
            c.execute("UPDATE tasks SET state='capped', branch='fleet/root', result='h' WHERE id=?", (first,))
        second = self.c.portal.call(tasks.auto_continue, first)
        with db() as c:
            c.execute("UPDATE tasks SET state='failed' WHERE id=?", (second,))
        return root["id"], first, second

    def _cleaned(self):
        return [p for (_m, p) in getattr(FakeRunner, "calls", []) if p.endswith("/cleanup")]

    def test_cleanup_of_root_acts_on_newest_continuation(self):
        root, _first, second = self._chain()
        r = self.c.post(f"/api/tasks/{root}/cleanup?force=true", headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        out = r.json()
        self.assertEqual(out["id"], second)
        self.assertEqual(out["cleanup_of"], {"requested": root, "acted_on": second})
        self.assertTrue(tasks.get_task(second)["cleaned_at"])

    def test_cleanup_of_plain_task_reports_itself(self):
        task = self.build()
        with db() as c:
            c.execute("UPDATE tasks SET state='failed' WHERE id=?", (task["id"],))
        out = self.c.post(f"/api/tasks/{task['id']}/cleanup?force=true", headers=W).json()
        self.assertEqual(out["cleanup_of"], {"requested": task["id"], "acted_on": task["id"]})


if __name__ == "__main__":
    unittest.main()
