"""Controller scenario tests (docs/SPEC-controller-intelligence.md "Test cases", Scenario tests, stories 1 to 6).
Each test drives the FastAPI app end to end on the suite's temporary database with the fake runner, as an
orchestrator would: put_plan, record_decision, spawn, the runner finishing a job, complete. Nothing under test is
mocked. Run this file in its own process (scripts/gate.sh convention):
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_scenarios_controller.py
"""
import sqlite3
import time
import unittest

from fastapi.testclient import TestClient

from tests.test_controller import FakeRunner, W, reset_limits, unmetered_claude_rules, wait_for
from tests.test_tasks_lineage import fresh_loop_state

import controller
import tasks
from store import db

REPO = "/abs/greeter"
TABLES = ("tasks", "events", "decisions", "intel_decisions", "agent_usage", "plan_decisions")


def table_counts() -> dict:
    out = {}
    with db() as c:
        for table in TABLES:
            try:
                out[table] = c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.OperationalError:  # made lazily (intel_decisions): absent means empty
                out[table] = 0
    return out


class Scenario(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fresh_loop_state()
        cls.ctx = TestClient(controller.app, base_url="http://127.0.0.1")
        cls.c = cls.ctx.__enter__()
        unmetered_claude_rules()
        wait_for(lambda: any(n["id"] == "master" and n["runner_ok"] for n in cls.c.get("/api/fleet").json()["nodes"]))

    @classmethod
    def tearDownClass(cls):
        cls.ctx.__exit__(None, None, None)

    def setUp(self):
        reset_limits()
        self.item = f"greeter-{time.time_ns()}"
        self.addCleanup(self.drop_item_tasks)

    def drop_item_tasks(self):
        """Leave the shared node free for the next story: a still-working task from one story would queue the next."""
        with db() as c:
            c.execute("DELETE FROM tasks WHERE work_item=?", (self.item,))

    # ---- the orchestrator's moves ----
    def put_plan(self, contract):
        body = {"items": [{"work_item": self.item, "next_steps": ["build"], "status": "open", "contract": contract}]}
        r = self.c.put("/api/plan", json=body, headers=W)
        self.assertEqual(r.status_code, 200, r.text)

    def record_decision(self, text, supersedes=None):
        body = {"text": text} | ({"supersedes": supersedes} if supersedes else {})
        r = self.c.post(f"/api/plan/{self.item}/decisions", json=body, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["decisions"][-1]["id"]

    def spawn(self, **extra):
        body = {"agent": "claude", "prompt": "Build the greeter", "repo": REPO, "kind": "build", "gate": "pytest",
                "work_item": self.item} | extra
        return self.c.post("/api/tasks", json=body, headers=W)

    def runner_finishes(self, task_id, **job):
        """The fake runner reports the job ended; the controller polls it as its loop would."""
        FakeRunner.jobs[task_id].update({"state": "exited", "exit_code": 0, "result": "done",
                                         "gate": {"state": "passed"}} | job)
        self.c.portal.call(tasks.poll_task, task_id)
        return self.c.get(f"/api/tasks/{task_id}").json()

    # ---- stories ----
    def test_lost_decision_only_the_decision_in_force_reaches_the_brief(self):
        self.put_plan({"goal": "Greet users by name"})
        first = self.record_decision("Greet in English only")
        self.record_decision("Greet in the user's language", supersedes=first)
        r = self.spawn()
        self.assertEqual(r.status_code, 200, r.text)
        prompt = r.json()["prompt"]
        self.assertIn("Goal: Greet users by name", prompt)
        self.assertIn("Greet in the user's language", prompt)
        self.assertNotIn("Greet in English only", prompt)

    def test_duplicate_spawn_is_refused_until_the_first_settles(self):
        self.put_plan({"goal": "Greet users"})
        first = self.spawn()
        self.assertEqual(first.status_code, 200, first.text)
        first_id = first.json()["id"]
        second = self.spawn()
        self.assertEqual(second.status_code, 409)
        self.assertIn(f"duplicate of {first_id}", second.json()["detail"])
        self.assertEqual(self.runner_finishes(first_id)["state"], "review")
        third = self.spawn()
        self.assertEqual(third.status_code, 200, third.text)

    def test_wrong_repo_is_400_and_leaves_no_task(self):
        self.put_plan({"repos": [{"repo": REPO, "target_branch": "main"}]})
        before = table_counts()["tasks"]
        r = self.spawn(repo="/abs/wrong")
        self.assertEqual(r.status_code, 400)
        self.assertIn(f"is not a repo of work item {self.item} ({REPO})", r.json()["detail"])
        self.assertEqual(table_counts()["tasks"], before)

    def test_capped_is_not_done_until_accepted_as_partial(self):
        self.put_plan({"goal": "Greet users"})
        # No worktree: a capped build with one is auto-continued (task_run.auto_continue), i.e. "Handed off".
        task_id = self.spawn(worktree=False).json()["id"]
        self.assertEqual(self.runner_finishes(task_id, state="capped", exit_code=None, gate=None)["state"], "capped")
        refused = self.c.post(f"/api/tasks/{task_id}/complete", headers=W)
        self.assertEqual(refused.status_code, 409)
        accepted = self.c.post(f"/api/tasks/{task_id}/complete", headers=W,
                               json={"accept_partial": True, "reason": "half the greeter is enough for now"})
        self.assertEqual(accepted.status_code, 200, accepted.text)
        view = self.c.get(f"/api/tasks/{task_id}").json()
        self.assertEqual((view["state"], view["display"]["label"]), ("done", "Accepted as partial"))

    def test_dry_run_previews_without_writing_then_the_real_spawn_runs(self):
        self.put_plan({"goal": "Greet users", "repos": [{"repo": REPO}]})
        before = table_counts()
        wrong_dry = self.spawn(repo="/abs/wrong", dry_run=True)
        self.assertEqual(table_counts(), before)
        wrong_real = self.spawn(repo="/abs/wrong")
        self.assertEqual((wrong_dry.status_code, wrong_dry.json()), (wrong_real.status_code, wrong_real.json()))
        ok_dry = self.spawn(dry_run=True)
        self.assertEqual((ok_dry.status_code, ok_dry.json()["ok"]), (200, True))
        self.assertEqual(table_counts(), before)
        real = self.spawn()
        self.assertEqual(real.status_code, 200, real.text)

    def test_resume_after_compaction_one_read_returns_the_contract(self):
        self.put_plan({"goal": "Greet users", "repos": [{"repo": REPO, "target_branch": "main"}]})
        first = self.record_decision("Use plain text")
        self.record_decision("Use Markdown", supersedes=first)
        view = self.c.get(f"/api/plan/{self.item}", headers=W).json()
        self.assertEqual((view["contract"]["goal"], view["contract"]["repos"], [d["text"] for d in view["decisions"]]),
                         ("Greet users", [{"repo": REPO, "target_branch": "main"}], ["Use Markdown"]))


if __name__ == "__main__":
    unittest.main()
