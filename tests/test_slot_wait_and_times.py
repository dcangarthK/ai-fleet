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
import capacity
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

    def blocked_task(self) -> str:
        """A real Codex task that ran once, then blocked on a denied tool (so it has a session to resume)."""
        task = self.spawn()
        self.assertEqual(task["state"], "working")
        task_id = task["id"]

        async def mark_blocked():
            async with tasks._locks[task_id]:
                with db() as c:
                    c.execute("UPDATE tasks SET state='blocked', failure_reason='denied', exit_code=0, "
                              "denials=? WHERE id=?", (json.dumps([{"tool_name": "Bash"}]), task_id))
                FakeRunner.jobs[task_id].update(state="exited", exit_code=0)

        self.c.portal.call(mark_blocked)
        return task_id

    def slot_deferred(self) -> tuple[dict, str]:
        """A working task holding the only Codex slot, and a blocked task whose auto-approved resume is deferred."""
        subject = self.blocked_task()
        holder = self.spawn()
        self.assertEqual(holder["state"], "working")
        task = tasks.get_task(subject)
        task["policy"] = {**task.get("policy", {}),
                          "auto_approve": {"denied_tools": True, "agents": ["codex"]}}
        self.c.portal.call(tasks.auto_approve_denials, task)
        self.assertEqual(tasks.get_task(subject)["state"], "queued")
        return holder, subject

    def test_a_slot_deferral_is_queued(self):
        _holder, subject = self.slot_deferred()
        row = self.c.get(f"/api/tasks/{subject}").json()
        self.assertEqual(row["state"], "queued")
        self.assertEqual(row["budget_wait"], "slot")
        self.assertEqual(row["error"], "waiting for a codex slot")
        self.assertEqual(row["display"], {"tone": "running", "label": "Queued"})

    def test_the_wait_result_is_queued_not_blocked(self):
        _holder, subject = self.slot_deferred()
        waited = self.c.get(f"/api/tasks/wait?ids={subject}&timeout=1").json()
        self.assertEqual(waited["tasks"][0]["state"], "queued")
        self.assertEqual(waited["tasks"][0]["error"], "waiting for a codex slot")

    def test_a_slot_wait_is_not_counted_as_needs_you(self):
        _holder, subject = self.slot_deferred()
        needs = self.c.get("/api/needs-you").json()
        self.assertNotIn(subject, [t["id"] for t in needs["tasks"]])
        counts = self.c.get("/api/counts").json()
        self.assertEqual(counts["by_state"].get("blocked", 0), 0)
        self.assertEqual(counts["by_state"].get("queued", 0), 1)
        queued = next(r for r in self.c.get("/api/live").json()["queue"] if r["task_id"] == subject)
        self.assertEqual((queued["wait"], queued["reason"], queued["until"]),
                         ("slot", "waiting for a codex slot", None))

    def test_a_freed_slot_resumes_the_deferred_task(self):
        holder, subject = self.slot_deferred()
        FakeRunner.jobs[holder["id"]].update(state="exited", exit_code=0, gate={"state": "passed", "exit_code": 0})
        self.c.portal.call(tasks.poll_task, holder["id"])
        self.c.portal.call(capacity.tick)
        wait_for(lambda: tasks.get_task(subject)["state"] == "working")

        row = tasks.get_task(subject)
        self.assertEqual(row["state"], "working")
        self.assertIsNone(row["budget_wait"])
        self.assertEqual(row["runs"], 2)  # the resume runs the session again; a fresh start would stay at 1
        starts = [b for path, b in FakeRunner.calls if path == "/jobs" and b.get("id") == subject]
        self.assertEqual(len(starts), 1)  # no fresh job: the session was continued with a message
        self.assertTrue(any(path == f"/jobs/{subject}/message" for path, _ in FakeRunner.calls))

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
