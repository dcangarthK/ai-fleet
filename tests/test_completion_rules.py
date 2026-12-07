"""Completion rules (docs/SPEC-controller-intelligence.md C1, C2, AC 1 to 5; docs/SPEC-dashboard-fixes.md D5, AC 16).
Run: uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_completion_rules.py
"""
import json
import time
import unittest

from fastapi.testclient import TestClient

from tests.test_controller import W, reset_limits, unmetered_claude_rules, wait_for
from tests.test_tasks_lineage import fresh_loop_state

import controller
from store import db

CLOSED_WITHOUT_RESULT = ("capped", "failed", "blocked", "interrupted")


class Base(unittest.TestCase):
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
        self.n = 0

    def put(self, **kw):
        """Insert a task row directly (a fixture, not an engine run)."""
        self.n += 1
        now = time.time()
        base = {"id": f"t-cr{time.time_ns() % 10**9}{self.n}", "title": "Fixture", "agent": "claude", "model": None,
                "prompt": "p", "mode": "auto-edit", "node_id": "master", "state": "failed", "failure_reason": "error",
                "created_at": now + self.n * 0.01, "updated_at": now, "ended_at": now, "exit_code": 1}
        base |= {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in kw.items()}
        if base["state"] in ("queued", "working"):
            base["not_before"] = now + 3600
        with db() as c:
            c.execute(f"INSERT INTO tasks ({','.join(base)}) VALUES ({','.join('?' * len(base))})", tuple(base.values()))
        return base["id"]

    def complete(self, tid, body=None):
        return self.c.post(f"/api/tasks/{tid}/complete", headers=W, **({"json": body} if body is not None else {}))

    def events(self, tid, type_):
        return [e for e in self.c.get("/api/events/list?after=0&limit=5000").json()
                if e["task_id"] == tid and e["type"] == type_]

    def row(self, tid):
        return self.c.get(f"/api/tasks/{tid}").json()


class CompleteTests(Base):
    def test_review_completes_to_done(self):
        t = self.put(state="review", failure_reason=None, exit_code=0)
        r = self.complete(t)
        self.assertEqual((r.status_code, r.json()["state"]), (200, "done"))

    def test_done_is_idempotent_and_writes_nothing(self):
        t = self.put(state="done", failure_reason=None, exit_code=0, updated_at=1000.0)
        before = len(self.events(t, "task.done"))
        r = self.complete(t)
        self.assertEqual((r.status_code, r.json()["state"]), (200, "done"))
        self.assertEqual(self.row(t)["updated_at"], 1000.0)
        self.assertEqual(len(self.events(t, "task.done")), before)

    def test_complete_twice_is_200_both_times_with_one_state_change(self):
        t = self.put(state="review", failure_reason=None, exit_code=0)
        first, second = self.complete(t), self.complete(t)
        self.assertEqual((first.status_code, second.status_code), (200, 200))
        self.assertEqual(len(self.events(t, "task.done")), 1)

    def test_no_body_on_a_state_without_result_is_409_with_text_and_state_unchanged(self):
        for state in CLOSED_WITHOUT_RESULT:
            with self.subTest(state=state):
                t = self.put(state=state)
                r = self.complete(t)
                self.assertEqual(r.status_code, 409)
                self.assertEqual(r.json()["detail"], f"{t} is {state}: it has no accepted result. Pass accept_partial=true "
                                 "with a reason to close it anyway, or message it to continue")
                self.assertEqual(self.row(t)["state"], state)

    def test_accept_partial_with_reason_completes_and_records_it(self):
        for state in CLOSED_WITHOUT_RESULT:
            with self.subTest(state=state):
                t = self.put(state=state)
                r = self.complete(t, {"accept_partial": True, "reason": "  good enough  "})
                self.assertEqual((r.status_code, r.json()["state"]), (200, "done"))
                events = self.events(t, "task.accepted_partial")
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["data"]["from_state"], state)
                self.assertEqual(events[0]["data"]["reason"], "good enough")
                self.assertEqual(events[0]["data"]["actor"], "local")
                resolution = self.row(t)["resolution"]
                self.assertEqual((resolution["kind"], resolution["from_state"], resolution["reason"]),
                                 ("accepted_partial", state, "good enough"))

    def test_accept_partial_keeps_a_handoff_resolution_but_still_writes_the_event(self):
        handoff = {"kind": "handed_off", "task_id": "t-next", "at": 1.0}
        t = self.put(state="capped", resolution=handoff)
        r = self.complete(t, {"accept_partial": True, "reason": "taken over"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.row(t)["resolution"], handoff)
        self.assertEqual(len(self.events(t, "task.accepted_partial")), 1)

    def test_accept_partial_keeps_an_existing_resolution_of_another_kind_untouched_by_kind(self):
        """Only 'no resolution' gets the accepted_partial resolution; a dismissal is not replaced."""
        t = self.put(state="failed", resolution={"kind": "dismissed", "at": 1.0})
        self.assertEqual(self.complete(t, {"accept_partial": True, "reason": "ok"}).status_code, 200)
        self.assertEqual(self.row(t)["resolution"]["kind"], "dismissed")

    def test_accept_partial_with_empty_or_blank_reason_is_400_and_state_unchanged(self):
        for reason in ("", "   "):
            with self.subTest(reason=reason):
                t = self.put(state="capped")
                self.assertEqual(self.complete(t, {"accept_partial": True, "reason": reason}).status_code, 400)
                self.assertEqual(self.row(t)["state"], "capped")

    def test_accept_partial_with_over_long_reason_is_400(self):
        t = self.put(state="capped")
        self.assertEqual(self.complete(t, {"accept_partial": True, "reason": "x" * 301}).status_code, 400)
        self.assertEqual(self.row(t)["state"], "capped")

    def test_accept_partial_with_a_300_character_reason_is_accepted(self):
        t = self.put(state="capped")
        self.assertEqual(self.complete(t, {"accept_partial": True, "reason": "x" * 300}).status_code, 200)

    def test_accept_partial_false_is_the_same_as_no_body(self):
        t = self.put(state="capped")
        self.assertEqual(self.complete(t, {"accept_partial": False, "reason": "fine"}).status_code, 409)

    def test_accept_partial_does_not_open_other_states(self):
        for state in ("working", "queued", "cancelled"):
            with self.subTest(state=state):
                t = self.put(state=state, failure_reason=None, exit_code=None)
                self.assertEqual(self.complete(t, {"accept_partial": True, "reason": "ok"}).status_code, 409)
                self.assertEqual(self.row(t)["state"], state)


class MessageTests(Base):
    def test_message_to_a_working_task_is_409_naming_wait_tasks_and_cancel_task(self):
        t = self.put(state="working", failure_reason=None, exit_code=None)
        r = self.c.post(f"/api/tasks/{t}/message", headers=W, json={"text": "hello"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"], f"{t} is working: wait_tasks until it settles, then message it, or cancel_task")

    def test_message_to_each_active_state_names_wait_tasks(self):
        for state in ("queued", "awaiting_approval", "starting"):
            with self.subTest(state=state):
                t = self.put(state=state, failure_reason=None, exit_code=None)
                r = self.c.post(f"/api/tasks/{t}/message", headers=W, json={"text": "hello"})
                self.assertEqual(r.status_code, 409)
                self.assertIn("wait_tasks", r.json()["detail"])

    def test_message_to_a_done_task_keeps_todays_text(self):
        t = self.put(state="done", failure_reason=None, exit_code=0)
        r = self.c.post(f"/api/tasks/{t}/message", headers=W, json={"text": "hello"})
        self.assertEqual((r.status_code, r.json()["detail"]), (409, "can't message a task that is done"))


if __name__ == "__main__":
    unittest.main()
