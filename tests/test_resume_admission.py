"""C10a/C10b (docs/SPEC-controller-intelligence.md C10, AC 25 and 26): a scheduled limit resume is not a new
admission, and a resume that is left is visible to the orchestrator. Run (one file per process):
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_resume_admission.py
"""
import json
import sys
import time
import unittest
from pathlib import Path

from tests.test_controller import FakeRunner, W
from tests.test_limit_handoff import FABLE, HandoffBase, rules

import budget
import capacity
import handoff
import tasks
import tokens
from store import db

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "master" / "mcp"))
import server  # noqa: E402

FLEET_ACCOUNT, SPARE_ACCOUNT = "claude/owner-max", "claude/spare"


class ResumeBase(HandoffBase):
    """A Fable review admitted on the fleet account, stopped by a limit with a stored session, its reset passed."""

    def fable_rules(self, accounts=(FLEET_ACCOUNT,), kinds=None):
        body = rules()
        entry = body["models"]["claude:claude-fable-*"]
        entry["accounts"] = list(accounts)
        if kinds is not None:
            entry["kinds"] = list(kinds)
        self.put_rules(body)

    def limited_fable_review(self) -> tuple[dict, dict]:
        self.fable_rules()
        task = self.ok(agent="claude", model=FABLE, kind="review", mode="read-only", worktree=False)
        self.assertEqual((task["state"], task["account"]), ("working", FLEET_ACCOUNT))
        self.limit(task["id"])
        stored = tasks.get_task(task["id"])
        self.assertEqual((stored["state"], stored["session_id"]), ("failed", "s-1"))
        with db() as c:  # the reset has really passed: resume() re-checks admission on the real clock
            c.execute("UPDATE agent_usage SET resets_at=? WHERE task_id=?", (time.time() - 1, task["id"]))
        row = self.schedule(task["id"])
        self.assertEqual(row["state"], "scheduled")
        return task, row

    def guard_refuses_fable(self, kinds=None):
        """The 2026-12-04 state: the stored rules no longer clear Fable through the model guard."""
        self.fable_rules(accounts=(), kinds=kinds)

    def run_due(self, row):
        self.c.portal.call(handoff.run_due, row["at"] + 1)


class ResumeAdmissionTests(ResumeBase):
    def test_scheduled_resume_with_guard_refusing_resumes_same_session(self):
        task, row = self.limited_fable_review()
        self.guard_refuses_fable()

        self.run_due(row)

        self.assertEqual(len(self.posts(task["id"], "message")), 1)

    def test_scheduled_resume_with_guard_refusing_ends_done(self):
        task, row = self.limited_fable_review()
        self.guard_refuses_fable()

        self.run_due(row)

        self.assertEqual((self.schedule(task["id"])["state"], self.get(task["id"])["state"]), ("done", "working"))

    def test_scheduled_resume_starts_no_new_task(self):
        task, row = self.limited_fable_review()
        self.guard_refuses_fable()

        self.run_due(row)

        self.assertEqual(self.children(task["id"]), [])

    def test_scheduled_resume_on_a_different_account_is_left_with_the_reason(self):
        task, row = self.limited_fable_review()
        self.guard_refuses_fable()
        with db() as c:  # the task now names an account it was not first admitted on
            c.execute("UPDATE tasks SET account=? WHERE id=?", (SPARE_ACCOUNT, task["id"]))

        self.run_due(row)

        got = self.schedule(task["id"])
        self.assertEqual((got["state"], budget.FABLE_RULE in got["reason"]), ("left", True))

    def test_scheduled_resume_when_rule_lists_another_account_is_left(self):
        task, row = self.limited_fable_review()
        self.fable_rules(accounts=(SPARE_ACCOUNT,))

        self.run_due(row)

        got = self.schedule(task["id"])
        self.assertEqual((got["state"], SPARE_ACCOUNT in got["reason"]), ("left", True))

    def test_scheduled_resume_of_a_kind_no_longer_allowed_is_left_with_the_reason(self):
        task, row = self.limited_fable_review()
        self.guard_refuses_fable(kinds=["final_review"])

        self.run_due(row)

        got = self.schedule(task["id"])
        self.assertEqual((got["state"], got["reason"].startswith("admission refused: ")), ("left", True))

    def test_scheduled_resume_without_a_session_is_not_a_resume(self):
        task, row = self.limited_fable_review()
        self.guard_refuses_fable()
        stored = dict(tasks.get_task(task["id"]), session_id=None)

        verdict = tasks.continuation(stored, resume=True)

        self.assertEqual(verdict["outcome"], "refuse")

    def test_scheduled_resume_still_waits_for_a_limit(self):
        task, row = self.limited_fable_review()
        self.guard_refuses_fable()
        later = time.time()
        with db() as c:  # another run on the same account hit the limit again
            c.execute("INSERT INTO agent_usage (ts,task_id,run,agent,model,identity,outcome,resets_at,account) "
                      "VALUES (?,?,?,?,?,?,?,?,?)", (later, "t-other9", 1, "claude", FABLE, "claude:" + FABLE,
                                                     "limit", later + 3600, FLEET_ACCOUNT))

        verdict = tasks.continuation(tasks.get_task(task["id"]), resume=True)

        self.assertEqual((verdict["outcome"], verdict["wait"]), ("defer", "limit"))

    def test_message_before_scheduled_resume_gets_normal_admission(self):
        """C10a: the override is for the controller's own scheduled resume only; an ordinary /message that takes
        the task lock first is refused by the guard and neither applies nor consumes it."""
        task, row = self.limited_fable_review()
        self.guard_refuses_fable()

        r = self.c.post(f"/api/tasks/{task['id']}/message", json={"text": "go on"}, headers=W)

        self.assertEqual((r.status_code, budget.FABLE_RULE in r.text), (409, True), r.text)
        self.assertEqual(self.posts(task["id"], "message"), [])
        self.run_due(row)
        self.assertEqual(len(self.posts(task["id"], "message")), 1)

    def test_continuation_without_resume_keeps_the_guard(self):
        task, _row = self.limited_fable_review()
        self.guard_refuses_fable()

        verdict = tasks.continuation(tasks.get_task(task["id"]))

        self.assertEqual((verdict["outcome"], verdict["reason"]), ("refuse", budget.FABLE_RULE))


class ContextCappedTests(ResumeBase):
    """docs/SPEC-review-caps-2026-12-05.md R2 (T4, controller half): no resume of a session at 80% of its cap."""

    def audit(self, last_context):
        self.fable_rules(kinds=["review", "re_review", "final_review", "security_review", "audit"])
        task = self.ok(agent="claude", model=FABLE, kind="audit", mode="read-only", worktree=False)
        self.assertEqual(task["state"], "working")
        with db() as c:
            c.execute("UPDATE tasks SET last_context=? WHERE id=?", (last_context, task["id"]))
        return task

    def test_continuation_refuses_at_80_percent_of_the_kind_cap_and_admits_below(self):
        task = self.audit(120_000)  # audit cap is 150,000
        verdict = tasks.continuation(tasks.get_task(task["id"]))
        self.assertEqual(verdict["outcome"], "refuse")
        self.assertTrue(verdict["reason"].startswith("context_capped"), verdict)
        with db() as c:
            c.execute("UPDATE tasks SET last_context=119999 WHERE id=?", (task["id"],))
        self.assertEqual(tasks.continuation(tasks.get_task(task["id"]))["outcome"], "admit")

    def test_a_build_at_90_percent_of_its_cap_is_still_admitted(self):
        # Fix round 1, MED 2: only review kinds are refused (pipeline fix rounds resume builds).
        task = self.build()
        with db() as c:
            c.execute("UPDATE tasks SET last_context=? WHERE id=?",
                      (int(0.9 * tokens.context_cap("build")), task["id"]))
        verdict = tasks.continuation(tasks.get_task(task["id"]))
        self.assertFalse(str(verdict["reason"]).startswith("context_capped"), verdict)
        self.assertNotEqual(verdict["outcome"], "refuse", verdict)

    def test_a_15k_report_is_stored_and_served_whole(self):
        # Fix round 1, LOW (T8 at controller level): the full task record keeps a 15,000-character result.
        task = self.audit(None)
        report = "R" * 15_000
        FakeRunner.jobs[task["id"]].update(state="exited", exit_code=0, result=report, gate={"state": "skipped"})
        self.c.portal.call(tasks.poll_task, task["id"])
        self.assertEqual(self.get(task["id"])["result"], report)

    def test_a_task_that_never_reported_a_context_is_not_refused(self):
        task = self.audit(None)
        self.assertEqual(tasks.continuation(tasks.get_task(task["id"]))["outcome"], "admit")

    def test_a_refused_scheduled_restart_ends_in_error_not_a_retry(self):
        task = self.audit(130_000)
        with db() as c:
            c.execute("UPDATE tasks SET state='queued', not_before=? WHERE id=?",
                      (time.time() + 3600, task["id"]))  # try_start leaves it alone; the test calls restart_requeued
        self.assertFalse(self.c.portal.call(capacity.restart_requeued, tasks.get_task(task["id"])))
        stored = tasks.get_task(task["id"])
        self.assertEqual(stored["state"], "failed")
        self.assertIn("context_capped", stored["error"])
        self.assertEqual(self.posts(task["id"], "message"), [])


class LeftVisibleTests(ResumeBase):
    """AC 26: the trimmed task_status / wait_tasks views carry planned.action == "left" with the reason."""

    def setUp(self):
        super().setUp()
        self.saved_http = (server.httpx.request, server.httpx.get, server.httpx.stream)
        client = self.c

        def request(method, url, json=None, headers=None, timeout=None):
            return client.request(method, url.removeprefix(server.CONTROLLER), json=json, headers=headers)

        def get(url, headers=None, timeout=None):
            return client.get(url.removeprefix(server.CONTROLLER), headers=headers)

        server.httpx.request, server.httpx.get = request, get

    def tearDown(self):
        server.httpx.request, server.httpx.get, server.httpx.stream = self.saved_http
        super().tearDown()

    def left_task(self) -> dict:
        task, row = self.limited_fable_review()
        self.fable_rules(accounts=(SPARE_ACCOUNT,))
        self.run_due(row)
        self.assertEqual(self.schedule(task["id"])["state"], "left")
        return task

    def test_task_status_trimmed_shows_left(self):
        task = self.left_task()

        planned = json.loads(server.task_status(task["id"]))["planned"]

        self.assertEqual(planned["action"], "left")

    def test_task_status_trimmed_carries_the_reason(self):
        task = self.left_task()

        planned = json.loads(server.task_status(task["id"]))["planned"]

        self.assertEqual(planned["reason"], self.schedule(task["id"])["reason"])

    def test_wait_tasks_trimmed_shows_left_with_reason(self):
        task = self.left_task()

        [view] = json.loads(server.wait_tasks([task["id"]], timeout_seconds=5, any_of=True))["tasks"]

        self.assertEqual((view["planned"]["action"], view["planned"]["reason"]),
                         ("left", self.schedule(task["id"])["reason"]))

    def test_blocked_wait_tasks_wakes_when_the_schedule_goes_left(self):
        task, row = self.limited_fable_review()
        self.fable_rules(accounts=(SPARE_ACCOUNT,))
        test = self
        streamed = []

        class Stream:
            """The controller's SSE stream: the scheduled resume runs (and is left) while the MCP waits."""
            def __init__(self, method, url, headers=None, timeout=None):
                streamed.append(url)
                self.after = int(url.rsplit("after=", 1)[1])

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def iter_lines(self):
                yield "retry: 3000"
                test.run_due(row)
                with db() as c:
                    rows = c.execute("SELECT * FROM events WHERE id > ? ORDER BY id", (self.after,)).fetchall()
                for r in rows:
                    event = {"id": r["id"], "task_id": r["task_id"], "type": r["type"], "data": json.loads(r["data"])}
                    yield f"id: {r['id']}"
                    yield "data: " + json.dumps(event)
                    yield ""

        server.httpx.stream = Stream

        out = json.loads(server.wait_tasks([task["id"]], timeout_seconds=30, any_of=True))

        self.assertEqual((len(streamed), out["timed_out"], out["tasks"][0]["planned"]["action"]), (1, False, "left"))


if __name__ == "__main__":
    unittest.main()
