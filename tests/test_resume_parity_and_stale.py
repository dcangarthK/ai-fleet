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

sys.path.insert(0, str(ROOT / "master" / "mcp"))
import server as mcp_server  # noqa: E402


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
        budget.save_rules(copy.deepcopy(budget.DEFAULT_RULES), "test")

    def spawn(self, agent, model, kind, **extra):
        body = {"agent": agent, "model": model, "kind": kind, "prompt": "admission parity",
                "mode": "read-only", "worktree": False, "no_gate_reason": "admission parity test"} | extra
        response = self.c.post("/api/tasks", json=body, headers=W)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def assert_spawn_is_resumed(self, agent, model, kind):
        """Spawn must be admitted, then the same task, settled as a failed run, must pass the resume admission."""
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

    def test_a_limit_failure_resumes_under_the_c10a_guard_exception(self):
        """A real limit failure on the first run's account and identity: the scheduled resume is admitted even
        when the model guard would refuse a new task (resume_not_new_admission, C10a)."""
        spawned = self.spawn("claude", "claude-fable-5-2", "review")
        job = FakeRunner.jobs[spawned["id"]]
        job.update(state="exited", exit_code=1, result="You've hit your usage limit. Resets at 9:00 AM.")
        wait_for(lambda: tasks.get_task(spawned["id"])["state"] == "failed")
        task = tasks.get_task(spawned["id"])
        with db() as c:
            c.execute("UPDATE tasks SET failure_reason='limit', resets_at=?, session_id=COALESCE(session_id, ?) "
                      "WHERE id=?", (time.time() + 600, "s-1", task["id"]))
            c.execute("INSERT OR REPLACE INTO agent_usage "
                      "(ts, task_id, run, agent, model, kind, account, identity, outcome) "
                      "VALUES (?,?,?,?,?,?,?,?,?)",
                      (time.time(), task["id"], 1, "claude", task["model"], task["kind"], task["account"],
                       budget.identity("claude", task["model"]), "ok"))
        body = copy.deepcopy(budget.DEFAULT_RULES)
        body["models"]["claude:claude-fable-*"].pop("accounts", None)  # the guard now refuses a new task
        budget.save_rules(body, "test")
        task = tasks.get_task(task["id"])
        self.assertEqual(tasks.continuation(task, resume=False)["outcome"], "refuse")
        self.assertEqual(tasks.continuation(task, resume=True)["outcome"], "admit")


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

    def add_task(self, task_id=ROOT, state="working", created_at=1000.0, parent_id=None, work_item=None):
        with db() as c:
            c.execute("INSERT OR REPLACE INTO tasks (id,parent_id,work_item,state,created_at,updated_at,hidden) "
                      "VALUES (?,?,?,?,?,?,0)",
                      (task_id, parent_id, work_item, state, created_at, created_at))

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
        presence.note_spawn("s1", self.ROOT)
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
        presence.note_spawn("s1", self.ROOT)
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
        presence.note_spawn("s1", self.ROOT)
        view = live.orchestrator_stale(now)
        self.assertTrue(view[self.ROOT]["stale"])
        self.assertEqual([e["data"]["state"] for e in events_of("fleet.orchestrator_stale")], ["started"])

    def test_the_alert_shows_on_live_until_it_is_cleared(self):
        now = 1000.0
        self.add_task(created_at=now - 600)
        self.seen("s1", now - 31 * 60)
        presence.note_spawn("s1", self.ROOT)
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
        presence.note_spawn("s1", self.ROOT)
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


    def test_a_stale_state_survives_a_restart_without_a_duplicate_started(self):
        now = 1000.0
        self.add_task(created_at=now - 600)
        self.seen("s1", now - 31 * 60)
        presence.note_spawn("s1", self.ROOT)
        live.orchestrator_stale(now)
        live.reset_state()  # a restart forgets memory; the event store keeps the state
        live.orchestrator_stale(now + 1)
        self.assertEqual([e["data"]["state"] for e in events_of("fleet.orchestrator_stale")], ["started"])
        self.add_task(state="done")
        live.reset_state()
        live.orchestrator_stale(now + 2)
        self.assertEqual([e["data"]["state"] for e in events_of("fleet.orchestrator_stale")],
                         ["started", "cleared"])
        self.assertEqual(events_of("fleet.orchestrator_stale")[-1]["data"]["reason"], "no_live_work")

    def test_a_controller_created_task_is_not_tied_to_an_unrelated_spawn(self):
        now = 1000.0
        self.add_task("t-5a1e0002", state="working", created_at=now - 600)
        presence.note_spawn("s1", "t-5a1e0003")  # a spawn that created a different item
        self.seen("s1", now - 31 * 60)
        self.assertEqual(live.orchestrator_stale(now), {})

    def test_a_child_spawned_by_a_fresh_session_takes_over_attribution(self):
        now = 1000.0
        self.add_task(self.ROOT, created_at=now - 600, work_item="audit-item")  # label, not the root id
        child = "t-5a1e0002"
        self.add_task(child, created_at=now - 500, parent_id=self.ROOT)
        presence.note_spawn("sA", self.ROOT, root_id=self.ROOT, work_item="audit-item", now=now - 600)
        presence.note_spawn("sB", child, root_id=self.ROOT, now=now - 60)
        self.seen("sA", now - 31 * 60)  # the original session is silent
        self.seen("sB", now - 60)  # the session that now drives the item is active
        view = live.orchestrator_stale(now)
        self.assertEqual(view[self.ROOT]["session"], "sB")
        self.assertFalse(view[self.ROOT]["stale"])
        self.assertEqual(events_of("fleet.orchestrator_stale"), [])

    def test_the_api_fleet_payload_carries_the_open_alert(self):
        now = 1000.0
        self.add_task(created_at=now - 600)
        self.seen("s1", now - 31 * 60)
        presence.note_spawn("s1", self.ROOT)
        live.orchestrator_stale(now)
        with mock.patch.object(controller.budget, "status", return_value={}):
            payload = controller.get_fleet()
        self.assertIn(self.ROOT, [a["work_item"] for a in payload["orchestrator_stale"]])


class FleetStatusView(unittest.TestCase):
    """V6.2: the trimmed MCP fleet_status view keeps the field /api/fleet carries."""

    def test_trimmed_fleet_status_keeps_orchestrator_stale(self):
        alert = [{"type": "fleet.orchestrator_stale", "work_item": "t-5a1e0001", "state": "open"}]
        saved = mcp_server._controller
        mcp_server._controller = lambda *a, **k: json.dumps(
            {"nodes": [], "assignments": [], "budget": {}, "orchestrator_stale": alert})
        try:
            out = json.loads(mcp_server.fleet_status())
        finally:
            mcp_server._controller = saved
        self.assertEqual(out["orchestrator_stale"], alert)


class SpawnAttribution(unittest.TestCase):
    """V6.2: the task id is recorded only after an accepted bridge spawn, never for a refusal or a dry run."""

    @classmethod
    def setUpClass(cls):
        fresh_loop_state()
        store.init_db()
        cls.ctx = TestClient(controller.app, base_url="http://127.0.0.1")
        cls.c = cls.ctx.__enter__()
        budget.save_rules(copy.deepcopy(budget.DEFAULT_RULES), "test")

    @classmethod
    def tearDownClass(cls):
        settle_all()
        budget.save_rules(copy.deepcopy(budget.DEFAULT_RULES), "test")
        cls.ctx.__exit__(None, None, None)

    def setUp(self):
        settle_all()
        with db() as c:
            c.execute("DELETE FROM events WHERE type='fleet.orchestrator_stale'")
            c.execute("DELETE FROM tasks")
            c.execute("DELETE FROM resume_schedule")
        presence.reset()
        live.reset_state()

    def post(self, **body):
        payload = {"prompt": "spawn attribution", "mode": "read-only", "worktree": False,
                   "no_gate_reason": "spawn attribution test"} | body
        return self.c.post("/api/tasks", json=payload,
                           headers={**W, "x-fleet-session": "s1"})

    def spawn_rows(self):
        with db() as c:
            return [dict(r) for r in c.execute("SELECT * FROM spawn_tasks")]

    def test_an_accepted_bridge_spawn_is_tied_to_its_item_and_its_fleet_status(self):
        response = self.post(agent="claude", model="claude-sonnet-5-5", kind="review")
        self.assertEqual(response.status_code, 200, response.text)
        task_id = response.json()["id"]
        rows = self.spawn_rows()
        self.assertEqual([(r["task_id"], r["session"]) for r in rows], [(task_id, "s1")])
        presence.SESSIONS["s1"]["last_seen"] = time.time() - 31 * 60
        live.orchestrator_stale(time.time())
        with mock.patch.object(controller.budget, "status", return_value={}):
            payload = self.c.get("/api/fleet", headers=W).json()
        self.assertIn(task_id, [a["work_item"] for a in payload["orchestrator_stale"]])

    def test_an_accepted_spawn_response_keeps_its_json_content_type(self):
        response = self.post(agent="claude", model="claude-sonnet-5-5", kind="review")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.headers.get("content-type", "").startswith("application/json"),
                        response.headers.get("content-type"))

    def test_a_refused_post_records_no_spawn(self):
        response = self.post(agent="gemini", kind="review")
        self.assertNotEqual(response.status_code, 200)
        self.assertEqual(self.spawn_rows(), [])

    def test_a_dry_run_post_records_no_spawn(self):
        response = self.post(agent="claude", model="claude-sonnet-5-5", kind="review", dry_run=True)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json().get("dry_run"))
        self.assertEqual(self.spawn_rows(), [])


if __name__ == "__main__":
    unittest.main()
