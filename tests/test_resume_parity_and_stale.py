"""V6 of docs/SPEC-audit-7e4448ff-fixes.md (audit recs 16, 17, 1): resume parity and the orchestrator-stale alert.

Run: uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' \
    python -m unittest tests/test_resume_parity_and_stale.py
"""
import copy
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "master" / "controller"))
from tests.test_controller import (  # noqa: E402,F401  (temp FLEET_DB and a fake runner, never ~/.ai-fleet)
    FakeRunner, W, fresh_loop_state, wait_for)

from fastapi.testclient import TestClient  # noqa: E402

import budget  # noqa: E402
import controller  # noqa: E402
import live  # noqa: E402
import presence  # noqa: E402
import store  # noqa: E402
import tasks  # noqa: E402
from store import db  # noqa: E402


def settle_all():
    """Finish every active task so one case's slot cannot defer the next (same helper shape as test_budget)."""
    with db() as c:
        ids = [r[0] for r in c.execute("SELECT id FROM tasks WHERE state IN "
                                       "('queued','starting','working','review','awaiting_approval')")]
        if ids:
            c.execute("UPDATE tasks SET state='done', failure_reason=NULL WHERE id IN (%s)" % ",".join("?" * len(ids)), ids)
        c.execute("UPDATE tasks SET resets_at=NULL WHERE failure_reason='limit'")
        c.execute("UPDATE agent_usage SET resets_at=NULL WHERE outcome='limit'")
    budget.RESERVED.clear()
    for job in FakeRunner.jobs.values():
        if job["state"] == "running":
            job["state"] = "cancelled"


class ResumeParity(unittest.TestCase):
    """V6.1: what spawn admission admits, `continuation(resume=True)` admits, for every paid model rule."""

    @classmethod
    def setUpClass(cls):
        fresh_loop_state()
        cls.ctx = TestClient(controller.app, base_url="http://127.0.0.1")
        cls.c = cls.ctx.__enter__()
        FakeRunner.agents["codex"] = "/x/codex"  # a Codex spawn needs a configured agent (test_budget.py:337)
        cls.c.post("/api/refresh", headers=W)
        wait_for(lambda: any(n["id"] == "master" and n["runner_ok"] for n in cls.c.get("/api/fleet").json()["nodes"]))
        budget.save_rules(copy.deepcopy(budget.DEFAULT_RULES), "test")

    @classmethod
    def tearDownClass(cls):
        settle_all()
        FakeRunner.agents["codex"] = None
        budget.save_rules(copy.deepcopy(budget.DEFAULT_RULES), "test")
        cls.ctx.__exit__(None, None, None)

    def setUp(self):
        settle_all()

    def tearDown(self):
        settle_all()

    def spawn(self, agent, model, kind):
        body = {"agent": agent, "model": model, "kind": kind, "prompt": "admission parity",
                "mode": "read-only", "worktree": False, "no_gate_reason": "admission parity test"}
        response = self.c.post("/api/tasks", json=body, headers=W)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def assert_spawn_is_resumed(self, agent, model, kind):
        """Spawn must be admitted, then the same task, settled as a limit failure, must pass the resume admission."""
        spawned = self.spawn(agent, model, kind)
        job = FakeRunner.jobs.get(spawned["id"])
        self.assertIsNotNone(job, "the spawn never reached the runner")
        job.update(state="exited", exit_code=1)
        wait_for(lambda: tasks.get_task(spawned["id"])["state"] == "failed")
        task = tasks.get_task(spawned["id"])
        verdict = tasks.continuation(task, resume=True, now=time.time())
        self.assertEqual(verdict["outcome"], "admit", f"{agent}/{model}/{kind}: {verdict}")

    def test_fable_spawn_is_admitted_by_a_scheduled_resume(self):
        self.assert_spawn_is_resumed("claude", "claude-fable-5-2", "review")  # on its listed fleet account

    def test_opus_spawn_is_admitted_by_a_scheduled_resume(self):
        self.assert_spawn_is_resumed("claude", "claude-opus-5-5", "review")

    def test_sonnet_spawn_is_admitted_by_a_scheduled_resume(self):
        self.assert_spawn_is_resumed("claude", "claude-sonnet-5-5", "build")

    def test_codex_spawn_is_admitted_by_a_scheduled_resume(self):
        self.assert_spawn_is_resumed("codex", "gpt-5.6-terra", "final_review")


def events_of(kind):
    with db() as c:
        return [dict(r) | {"data": json.loads(r["data"] or "{}")}
                for r in c.execute("SELECT * FROM events WHERE type=? ORDER BY id", (kind,))]


class OrchestratorStale(unittest.TestCase):
    """V6.2: a live work item whose spawning orchestrator has not been seen for 30 minutes (or the env override)."""

    ROOT = "t-5a1e0001"

    @classmethod
    def setUpClass(cls):
        store.init_db()

    def setUp(self):
        with db() as c:
            c.execute("DELETE FROM events WHERE type='fleet.orchestrator_stale'")
            c.execute("DELETE FROM tasks")
            c.execute("DELETE FROM resume_schedule")
        presence.reset()
        live.reset_state()

    def add_task(self, task_id=ROOT, state="working", created_at=1000.0):
        with db() as c:
            c.execute("INSERT OR REPLACE INTO tasks (id,state,created_at,updated_at,hidden) VALUES (?,?,?,?,0)",
                      (task_id, state, created_at, created_at))

    def add_resume(self, task_id=ROOT):
        with db() as c:
            c.execute("INSERT OR REPLACE INTO resume_schedule (task_id, at, reschedules, state, reason, updated_at, run) "
                      "VALUES (?,?,0,'scheduled','limit',?,1)", (task_id, 2000.0, 1500.0))

    def seen(self, session, last_seen):
        presence.SESSIONS[session] = {"session": session, "model": None, "account_label": None,
                                      "last_seen": last_seen}

    def test_a_stale_spawner_raises_one_alert_until_it_is_seen_again(self):
        now = 1000.0
        self.add_task(created_at=now - 600)
        self.seen("s1", now - 31 * 60)
        presence.note_spawn("s1", now - 600)
        live.orchestrator_stale(now)
        self.assertEqual([e["data"]["state"] for e in events_of("fleet.orchestrator_stale")], ["started"])
        live.orchestrator_stale(now + 1)  # no second event while the state has not changed
        self.assertEqual(len(events_of("fleet.orchestrator_stale")), 1)
        self.seen("s1", now + 2)  # the session is seen again
        live.orchestrator_stale(now + 2)
        self.assertEqual([e["data"]["state"] for e in events_of("fleet.orchestrator_stale")],
                         ["started", "cleared"])
        self.assertEqual(events_of("fleet.orchestrator_stale")[-1]["data"]["reason"], "orchestrator_seen")

    def test_an_item_with_no_live_work_clears_the_alert(self):
        now = 1000.0
        self.add_task(created_at=now - 600)
        self.seen("s1", now - 31 * 60)
        presence.note_spawn("s1", now - 600)
        live.orchestrator_stale(now)
        self.add_task(state="done")
        live.orchestrator_stale(now + 1)
        self.assertEqual([e["data"]["state"] for e in events_of("fleet.orchestrator_stale")],
                         ["started", "cleared"])
        self.assertEqual(events_of("fleet.orchestrator_stale")[-1]["data"]["reason"], "no_live_work")

    def test_a_scheduled_resume_counts_as_live_work(self):
        now = 1000.0
        self.add_task(state="failed", created_at=now - 600)
        self.add_resume()
        self.seen("s1", now - 31 * 60)
        presence.note_spawn("s1", now - 600)
        view = live.orchestrator_stale(now)
        self.assertTrue(view[self.ROOT]["stale"])
        self.assertEqual([e["data"]["state"] for e in events_of("fleet.orchestrator_stale")], ["started"])

    def test_the_alert_shows_on_live_until_it_is_cleared(self):
        now = 1000.0
        self.add_task(created_at=now - 600)
        self.seen("s1", now - 31 * 60)
        presence.note_spawn("s1", now - 600)
        live.orchestrator_stale(now)
        mine = [a for a in live.alerts() if a["type"] == "fleet.orchestrator_stale"
                and a["work_item"] == self.ROOT]
        self.assertEqual([(a["state"], a["resolved_by"]) for a in mine], [("open", None)])
        self.seen("s1", time.time())
        live.orchestrator_stale(time.time())
        mine = [a for a in live.alerts(include_resolved=True) if a["type"] == "fleet.orchestrator_stale"
                and a["work_item"] == self.ROOT]
        self.assertEqual([(a["state"], a["resolved_by"]) for a in mine], [("resolved", "orchestrator_seen")])

    def test_the_threshold_comes_from_the_environment(self):
        now = 1000.0
        self.add_task(created_at=now - 600)
        self.seen("s1", now - 11 * 60)
        presence.note_spawn("s1", now - 600)
        with mock.patch.dict(os.environ, {"FLEET_ORCH_STALE_MINUTES": "10"}):
            self.assertTrue(live.orchestrator_stale(now)[self.ROOT]["stale"])
        self.seen("s1", now - 9 * 60)
        with mock.patch.dict(os.environ, {"FLEET_ORCH_STALE_MINUTES": "10"}):
            self.assertFalse(live.orchestrator_stale(now + 1)[self.ROOT]["stale"])

    def test_an_item_with_no_recorded_spawner_is_not_judged(self):
        now = 1000.0
        self.add_task(created_at=now - 600)
        self.assertEqual(live.orchestrator_stale(now), {})
        self.assertEqual(events_of("fleet.orchestrator_stale"), [])


if __name__ == "__main__":
    unittest.main()
