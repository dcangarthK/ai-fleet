"""Dashboard scenarios (docs/SPEC-dashboard-fixes.md, "Scenario tests", stories 1 to 5): the FastAPI app on a temporary
database, rows seeded the way the controller leaves them, and the console endpoints asked what they return. Only the
runner's HTTP answer is stubbed (the network seam); the start path, the state machine and the routes are the real ones.
Story 6 (merged, then cleaned by hand) is tests/test_task_wiring.py. Run:
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_scenarios_dashboard.py
"""
import asyncio
import json
import time
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from tests.test_controller import W, reset_limits, unmetered_claude_rules, wait_for
from tests.test_tasks_lineage import fresh_loop_state

import budget
import capacity
import controller
import task_nodes
import task_run
import task_state
import tasks
from store import db

START = 1_000_000.0


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._poll = tasks.POLL_SECONDS
        tasks.POLL_SECONDS = task_state.POLL_SECONDS = 0  # no background poll: the tests drive each start themselves
        fresh_loop_state()
        cls.ctx = TestClient(controller.app, base_url="http://127.0.0.1")
        cls.c = cls.ctx.__enter__()
        unmetered_claude_rules()
        wait_for(lambda: any(n["id"] == "master" and n["runner_ok"] for n in cls.c.get("/api/fleet").json()["nodes"]))

    @classmethod
    def tearDownClass(cls):
        tasks.POLL_SECONDS = task_state.POLL_SECONDS = cls._poll
        cls.ctx.__exit__(None, None, None)

    def setUp(self):
        reset_limits()
        with db() as c:
            c.execute("DELETE FROM tasks")
            c.execute("DELETE FROM events")
        self.n = 0

    def put(self, **kw):
        """Insert a task row the way the controller leaves it (a fixture, not an engine run)."""
        self.n += 1
        now = time.time()
        base = {"id": f"t-sc{time.time_ns() % 10**8}{self.n}", "title": "Fixture", "agent": "claude", "model": None,
                "prompt": "p", "mode": "auto-edit", "node_id": "master", "state": "done", "kind": "build",
                "created_at": now + self.n * 0.01, "updated_at": now}
        base |= {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in kw.items()}
        with db() as c:
            c.execute(f"INSERT INTO tasks ({','.join(base)}) VALUES ({','.join('?' * len(base))})", tuple(base.values()))
        return base["id"]

    def task(self, tid):
        return self.c.get(f"/api/tasks/{tid}").json()

    def needs_you(self):
        return self.c.get("/api/needs-you").json()


class CappedIsVisibleAndActionable(Base):
    """Story 1."""

    def test_capped_task_is_listed_with_its_label(self):
        tid = self.put(state="capped", ended_at=time.time())
        rows = {t["id"]: t for t in self.needs_you()["tasks"]}
        self.assertEqual(rows[tid]["display"]["label"], "Capped, needs a decision")

    def test_complete_with_no_body_on_a_capped_task_is_409(self):
        tid = self.put(state="capped", ended_at=time.time())
        self.assertEqual(self.c.post(f"/api/tasks/{tid}/complete", headers=W).status_code, 409)

    def test_resolve_takes_a_capped_task_off_the_needs_you_list(self):
        tid = self.put(state="capped", ended_at=time.time())
        resolved = self.c.post(f"/api/tasks/{tid}/resolve", json={"kind": "dismissed"}, headers=W)
        self.assertEqual(resolved.status_code, 200, resolved.text)
        self.assertNotIn(tid, [t["id"] for t in self.needs_you()["tasks"]])


class GateStatesPassThrough(unittest.TestCase):
    """Final review finding: the work detail API keeps timed_out and error (spec C10d)."""

    def test_timed_out_and_error_keep_their_state(self):
        import ui_api
        for state in ("timed_out", "error"):
            g = ui_api._gate_summary({"state": state, "output": "boom"})
            self.assertEqual((g["state"], g["passed"], g["tail"]), (state, False, "boom"))


class SupersededCappedIsNotNeedsYou(Base):
    """Final review finding: a capped task with a recorded resolution needs nothing from the owner."""

    def test_superseded_capped_is_absent_and_count_matches(self):
        root = self.put(state="done", kind="build")
        capped_open = self.put(state="capped", parent_id=root, link="retry", ended_at=time.time())
        capped_done = self.put(state="capped", parent_id=root, link="retry", ended_at=time.time(),
                               resolution={"kind": "resolved_by", "task_id": "t-later"})
        body = self.needs_you()
        ids = [t["id"] for t in body["tasks"]]
        self.assertIn(capped_open, ids)
        self.assertNotIn(capped_done, ids)
        counts = self.c.get("/api/counts").json()
        self.assertEqual((body["count"], counts["needs_you"]), (len(ids), len(ids)))

    def test_capped_with_a_later_successful_attempt_is_absent(self):
        root = self.put(state="done", kind="build", created_at=time.time() - 100)
        capped = self.put(state="capped", parent_id=root, link="fix", created_at=time.time() - 50, ended_at=time.time())
        self.put(state="done", parent_id=capped, link="fix", created_at=time.time())
        self.assertEqual(self.c.get(f"/api/tasks/{capped}").json()["display"]["label"].split(" by ")[0], "Superseded")
        self.assertNotIn(capped, [t["id"] for t in self.needs_you()["tasks"]])
        self.assertEqual(self.c.get("/api/counts").json()["needs_you"], self.needs_you()["count"])


class RunnerStartBase(Base):
    """Tasks that go through the real start path; only the runner's answer is scripted."""

    def setUp(self):
        super().setUp()
        self.now = START
        self.answers = []  # each item: an exception to raise, or a job dict to return
        task_run._busy.clear()

        async def runner_call(node, method, path, body=None):
            answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
            if isinstance(answer, Exception):
                raise answer
            return answer

        patches = [
            mock.patch.object(task_run.capacity_usage, "clock", lambda: self.now),
            mock.patch.object(task_nodes, "node_of", lambda t: {"id": "n1"}),
            mock.patch.object(task_nodes, "eligible", lambda *a, **k: None),
            mock.patch.object(task_nodes, "temporary_reason", lambda *a, **k: None),
            mock.patch.object(task_nodes, "budget_support", lambda n: False),
            mock.patch.object(task_nodes, "profile_support", lambda n: False),
            mock.patch.object(task_nodes, "runner_call", runner_call),
            mock.patch.object(budget, "start_wait", lambda task, now=None: (None, None)),
            mock.patch.object(task_run, "_schedule_retry", lambda task_id, delay: None),
            mock.patch.object(capacity, "restart_requeued", mock.AsyncMock(return_value=True)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(task_run._busy.clear)
        self.tid = self.put(state="queued", agent="ollama", model="m", node_id="n1", repo=None, worktree=0,
                            created_at=START, updated_at=START, runs=0, policy={}, instructions="")

    def attempt(self):
        async def go():
            async with task_state._locks[self.tid]:
                return await task_run.try_start(task_state.get_task(self.tid))
        return asyncio.run(go())

    def event_types(self):
        events = self.c.get("/api/events/list?after=0&limit=5000").json()
        return [e["type"] for e in events if e["task_id"] == self.tid]


class BusyRunner(RunnerStartBase):
    """Story 2."""

    def test_busy_then_ok_ends_working(self):
        self.answers = [task_nodes.RunnerError(429, "runner: busy"), {"id": self.tid, "state": "working"}]
        self.attempt()
        self.now += task_run.BUSY_RETRY_S
        self.attempt()
        self.assertEqual(self.task(self.tid)["state"], "working")

    def test_busy_then_ok_logs_no_failure(self):
        self.answers = [task_nodes.RunnerError(429, "runner: busy"), {"id": self.tid, "state": "working"}]
        self.attempt()
        self.now += task_run.BUSY_RETRY_S
        self.attempt()
        self.assertNotIn("task.failed", self.event_types())

    def test_a_task_waiting_on_a_busy_runner_is_not_in_needs_you(self):
        self.answers = [task_nodes.RunnerError(429, "runner: busy")]
        self.attempt()
        self.assertEqual(self.needs_you()["count"], 0)


class RefusedStart(RunnerStartBase):
    """Story 3."""

    def test_a_403_reads_could_not_start_with_the_reason(self):
        self.answers = [task_nodes.RunnerError(403, "path not allowed")]
        self.attempt()
        self.assertEqual(self.task(self.tid)["display"]["label"], "Could not start: path not allowed")


class ReviewAfterBuild(Base):
    """Story 4."""

    def setUp(self):
        super().setUp()
        passed = {"state": "passed", "exit_code": 0, "output_tail": "12 tests OK"}
        self.build = self.put(state="review", gate_result=passed, branch="fleet/build")
        self.review = self.put(state="review", kind="review", parent_id=self.build, review_of=self.build,
                               link="review", mode="read-only", gate_result=None)

    def test_the_review_reads_review_finished(self):
        self.assertEqual(self.task(self.review)["display"]["label"], "Review finished")

    def test_the_work_item_gate_summary_is_the_builds(self):
        attempts = self.c.get(f"/api/work/{self.build}").json()["attempts"]
        self.assertTrue(attempts[0]["gate"]["passed"])

    def test_the_gateless_review_does_not_overwrite_it_with_a_gate(self):
        attempts = self.c.get(f"/api/work/{self.build}").json()["attempts"]
        self.assertIsNone(attempts[1]["gate"])

    def test_the_counts_split_the_review_from_the_build(self):
        review = self.c.get("/api/counts").json()["review"]
        self.assertEqual(review, {"finished": 1, "ready": 1, "merged_check": 0})


class CountsBeyondTheSlice(Base):
    """Story 5."""

    def setUp(self):
        super().setUp()
        now = time.time()
        self.needy = [self.put(state=s, created_at=now - 100_000 + i)
                      for i, s in enumerate(("awaiting_approval", "blocked", "capped"))]  # the oldest three
        for i in range(397):
            self.put(state="done", created_at=now - 50_000 + i)

    def test_the_console_slice_misses_them(self):
        newest = {t["id"] for t in self.c.get("/api/tasks?limit=300").json()}
        self.assertTrue(set(self.needy).isdisjoint(newest))

    def test_needs_you_still_counts_three(self):
        self.assertEqual(self.needs_you()["count"], 3)

    def test_counts_agree_with_the_table(self):
        body = self.c.get("/api/counts").json()
        with db() as c:
            stored = c.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        self.assertEqual((body["total"], sum(body["by_state"].values()), body["needs_you"]), (stored, stored, 3))


class ChildIdOpensItsWorkItem(Base):
    """E1: a child task id answers 404 naming its root; that root opens the work item with the child as an attempt."""

    def test_child_id_points_at_the_root_whose_item_lists_it(self):
        root = self.put(state="done")
        child = self.put(state="failed", parent_id=root, kind="fix")
        miss = self.c.get(f"/api/work/{child}")
        self.assertEqual((miss.status_code, miss.json()["root_id"]), (404, root))
        item = self.c.get(f"/api/work/{miss.json()['root_id']}").json()
        self.assertIn(child, [a["id"] for a in item["attempts"]])


if __name__ == "__main__":
    unittest.main()
