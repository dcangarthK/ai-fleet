"""V4 (docs/SPEC-audit-7e4448ff-fixes.md): a slot wait is `queued`, never `blocked`, and times say when.

Run this file in its own process (scripts/gate.sh convention):
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_slot_wait_and_times.py
"""
import datetime
import json
import time
import unittest
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from tests.test_controller import FakeRunner, W, reset_limits, unmetered_claude_rules, wait_for
from tests.test_tasks_lineage import fresh_loop_state

import budget
import controller
import lineage
import tasks
from store import db

SAST = ZoneInfo("Africa/Johannesburg")


def epoch(y, mo, d, h, mi, tz=SAST) -> float:
    return datetime.datetime(y, mo, d, h, mi, tzinfo=tz).timestamp()


class SlotWaitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fresh_loop_state()
        cls.ctx = TestClient(controller.app, base_url="http://127.0.0.1")
        cls.c = cls.ctx.__enter__()
        unmetered_claude_rules()
        FakeRunner.agents["codex"] = "/x/codex"  # the fake node has no Codex otherwise, so spawn is refused
        cls.c.post("/api/refresh", headers=W)
        wait_for(lambda: any(n["id"] == "master" and n["runner_ok"] for n in cls.c.get("/api/fleet").json()["nodes"]))

    @classmethod
    def tearDownClass(cls):
        FakeRunner.agents["codex"] = None
        cls.ctx.__exit__(None, None, None)

    def setUp(self):
        reset_limits()
        with db() as c:
            c.execute("UPDATE tasks SET state='done' "
                      "WHERE state IN ('queued','starting','working','awaiting_approval')")
        for job in FakeRunner.jobs.values():
            if job["state"] == "running":
                job["state"] = "cancelled"

    def spawn(self, **body):
        base = {"agent": "codex", "prompt": "x", "repo": "/abs/repo", "kind": "build", "gate": "pytest"}
        r = self.c.post("/api/tasks", json=base | body, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def put_blocked(self) -> str:
        """A blocked Codex task whose policy pre-approves denied tools: the automatic resume is what gets deferred."""
        now = time.time()
        row = {"id": f"t-sw{time.time_ns() % 10 ** 9}", "title": "Blocked", "agent": "codex", "prompt": "x",
               "mode": "auto-edit", "repo": "/abs/repo", "worktree": 1, "gate": "pytest", "node_id": "master",
               "state": "blocked", "failure_reason": "denied", "created_at": now, "updated_at": now, "ended_at": now,
               "exit_code": 1, "denials": json.dumps([{"tool_name": "Bash"}]),
               "policy": json.dumps({"auto_approve": {"agents": ["codex"], "denied_tools": True}}),
               "budget_key": "codex", "budget_identity": "codex", "kind": "build",
               "account": "codex@master/fleet", "approved_tools": "[]", "skills": "[]"}
        with db() as c:
            c.execute(f"INSERT INTO tasks ({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
        return row["id"]

    def test_a_slot_deferral_is_queued_in_the_row_the_wait_and_needs_you(self):
        first = self.spawn()
        self.assertEqual(first["state"], "working")  # holds Codex's only slot; the re-approval is deferred for it
        task_id = self.put_blocked()
        self.c.portal.call(tasks.auto_approve_denials, tasks.get_task(task_id))

        # The task status row: queued with a queued reason, never blocked.
        row = self.c.get(f"/api/tasks/{task_id}").json()
        self.assertEqual(row["state"], "queued")
        self.assertEqual(row["budget_wait"], "slot")
        self.assertEqual(row["error"], "waiting for a codex slot")
        self.assertEqual(row["display"], {"tone": "running", "label": "Queued"})

        # What wait_tasks reads: the controller's wait endpoint, never a settled/blocked answer.
        waited = self.c.get(f"/api/tasks/wait?ids={task_id}&timeout=1").json()
        self.assertEqual(waited["tasks"][0]["state"], "queued")
        self.assertEqual(waited["tasks"][0]["error"], "waiting for a codex slot")
        self.assertTrue(waited["timed_out"])  # a slot wait is still active, not settled

        # The Live "needs you" count and its queue row.
        needs = self.c.get("/api/needs-you").json()
        self.assertNotIn(task_id, [t["id"] for t in needs["tasks"]])
        counts = self.c.get("/api/counts").json()
        self.assertEqual(counts["by_state"].get("blocked", 0), 0)
        self.assertEqual(counts["by_state"].get("queued", 0), 1)
        queued = next(r for r in self.c.get("/api/live").json()["queue"] if r["task_id"] == task_id)
        self.assertEqual((queued["wait"], queued["reason"], queued["until"]),
                         ("slot", "waiting for a codex slot", None))

    def test_a_slot_deferral_says_no_time_but_a_reset_does(self):
        slot = tasks.NotAdmitted({"outcome": "defer", "until": time.time() + 60,
                                  "reason": "waiting for a codex slot", "wait": "slot"})
        self.assertEqual(slot.detail, "waiting for a codex slot")
        self.assertNotIn("try again", slot.detail)

        reset = tasks.NotAdmitted({"outcome": "defer", "until": time.time() + 3600,
                                   "reason": "codex limited until 7:00 PM", "wait": "limit"})
        self.assertIn("try again after", reset.detail)
        self.assertRegex(reset.detail,
                         r"try again after (?:\d{1,2} [A-Z][a-z]{2} )?\d{1,2}:\d{2} [AP]M \S+")


class TimeFormatTests(unittest.TestCase):
    NOW = epoch(2026, 12, 6, 12, 0)

    def test_clock_names_the_zone_always_and_the_date_when_not_today(self):
        self.assertEqual(lineage.clock(epoch(2026, 12, 6, 19, 0), SAST, self.NOW), "7:00 PM SAST")
        self.assertEqual(lineage.clock(epoch(2026, 12, 7, 9, 0), SAST, self.NOW), "7 Dec 9:00 AM SAST")

    def test_budget_clock_uses_the_same_format(self):
        ts = epoch(2026, 12, 7, 9, 0)
        self.assertEqual(budget.clock(ts, SAST, self.NOW), lineage.clock(ts, SAST, self.NOW))
        self.assertEqual(budget.clock(epoch(2026, 12, 6, 19, 0), SAST, self.NOW), "7:00 PM SAST")


if __name__ == "__main__":
    unittest.main()
