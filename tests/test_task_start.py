"""Dashboard fixes D3a/D3b (docs/SPEC-dashboard-fixes.md, AC 8, 9, 10): a busy runner (429) is a wait, not a failure;
any other refusal at start fails the task with failure_reason "start_refused". Run:
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_task_start.py
"""
import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "master" / "controller"))
from tests.test_controller import TMP  # noqa: E402,F401  (sets up the controller test environment)

import budget  # noqa: E402
import capacity  # noqa: E402
import task_nodes  # noqa: E402
import task_run  # noqa: E402
import task_state  # noqa: E402
from store import db, init_db  # noqa: E402

init_db()
REAL_SCHEDULE_RETRY = task_run._schedule_retry  # Base.setUp replaces it; one test needs the real one
START = 1_000_000.0
TASK_ID = "t-start01"


def insert_queued(task_id=TASK_ID):
    with db() as c:
        c.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        c.execute("DELETE FROM events WHERE task_id=?", (task_id,))
        c.execute("INSERT INTO tasks (id, title, agent, model, prompt, mode, repo, worktree, node_id, state, "
                  "created_at, updated_at, runs, policy, instructions) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (task_id, "start test", "ollama", "m", "p", "auto-edit", None, 0, "n1", "queued",
                   START, START, 0, json.dumps({}), ""))


def event_data_of(task_id, kind):
    with db() as c:
        rows = c.execute("SELECT data FROM events WHERE task_id=? AND type=?", (task_id, kind)).fetchall()
    return [json.loads(r["data"]) for r in rows]


def events_of(task_id, kind=None):
    with db() as c:
        rows = c.execute("SELECT type FROM events WHERE task_id=?", (task_id,)).fetchall()
    return [r["type"] for r in rows if kind is None or r["type"] == kind]


class Base(unittest.TestCase):
    def setUp(self):
        insert_queued()
        self.now = START
        self.calls = []
        self.answers = []  # each item: an exception to raise, or a job dict to return
        self.wakeups = []
        task_run._busy.clear()

        async def runner_call(node, method, path, body=None):
            self.calls.append((method, path))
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
            mock.patch.object(task_run, "_schedule_retry", lambda task_id, delay: self.wakeups.append((task_id, delay))),
            mock.patch.object(capacity, "restart_requeued", mock.AsyncMock(return_value=True)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(task_run._busy.clear)

    def attempt(self):
        async def go():
            async with task_state._locks[TASK_ID]:
                return await task_run.try_start(task_state.get_task(TASK_ID))
        return asyncio.run(go())

    def row(self):
        return task_state.get_task(TASK_ID)


def busy():
    return task_nodes.RunnerError(429, "runner: busy")


class BusyRunner(Base):
    def test_busy_then_ok_reaches_working_without_failed_event(self):  # AC 8
        self.answers = [busy(), {"id": TASK_ID, "state": "working"}]
        self.attempt()
        self.assertEqual(self.row()["state"], "queued")
        self.now += task_run.BUSY_RETRY_S
        self.assertTrue(self.attempt())
        self.assertEqual(self.row()["state"], "working")
        self.assertEqual(events_of(TASK_ID, "task.failed"), [])

    def test_busy_wait_reads_runner_busy_retrying(self):  # AC 8
        self.answers = [busy()]
        self.attempt()
        self.assertEqual(self.row()["error"], "runner busy, retrying")

    def test_busy_wait_leaves_not_before_and_budget_wait_null(self):  # AC 9
        self.answers = [busy()]
        for _ in range(3):
            self.attempt()
            self.now += task_run.BUSY_RETRY_S
            row = self.row()
            self.assertEqual((row["not_before"], row["budget_wait"]), (None, None))

    def test_busy_schedules_one_wakeup_at_retry_interval(self):
        self.answers = [busy()]
        self.attempt()
        self.assertEqual(self.wakeups, [(TASK_ID, task_run.BUSY_RETRY_S)])

    def test_attempt_before_retry_at_does_not_call_runner(self):  # AC 9
        self.answers = [busy()]
        self.attempt()
        self.assertEqual(len(self.calls), 1)
        self.now += task_run.BUSY_RETRY_S - 1
        self.assertFalse(self.attempt())
        self.assertEqual(len(self.calls), 1)

    def test_attempt_before_retry_at_keeps_error_untouched(self):
        self.answers = [busy()]
        self.attempt()
        task_state.update(TASK_ID, error="sentinel")
        self.now += 1
        self.attempt()
        self.assertEqual(self.row()["error"], "sentinel")

    def test_always_busy_stays_queued_over_25_attempts_in_ten_minutes(self):  # AC 9
        self.answers = [busy()]
        for _ in range(25):
            self.attempt()
            self.now += 24  # 25 attempts spread over ten minutes
            row = self.row()
            self.assertEqual((row["state"], row["not_before"], row["budget_wait"]), ("queued", None, None))
        self.assertEqual(len(self.calls), 25)

    def test_always_busy_never_goes_through_restart_requeued(self):  # AC 9
        self.answers = [busy()]
        task_state.update(TASK_ID, runs=1)
        for _ in range(5):
            self.attempt()
            self.now += task_run.BUSY_RETRY_S
        capacity.restart_requeued.assert_not_called()

    def test_busy_past_give_up_fails_with_start_refused(self):  # AC 9
        self.answers = [busy()]
        self.attempt()
        self.now += task_run.BUSY_GIVE_UP_S
        self.attempt()
        row = self.row()
        self.assertEqual((row["state"], row["failure_reason"]), ("failed", "start_refused"))
        self.assertIn("runner busy for too long", row["error"])

    def test_busy_just_before_give_up_still_queued(self):
        self.answers = [busy()]
        self.attempt()
        self.now += task_run.BUSY_GIVE_UP_S - 1
        self.attempt()
        self.assertEqual(self.row()["state"], "queued")

    def test_success_clears_busy_entry(self):
        self.answers = [busy(), {"id": TASK_ID, "state": "working"}]
        self.attempt()
        self.now += task_run.BUSY_RETRY_S
        self.attempt()
        self.assertNotIn(TASK_ID, task_run._busy)

    def test_task_leaving_queued_clears_busy_entry(self):
        self.answers = [busy()]
        self.attempt()
        task_state.update(TASK_ID, state="cancelled")
        self.attempt()
        self.assertNotIn(TASK_ID, task_run._busy)

    def test_busy_state_is_not_kept_after_restart(self):
        self.answers = [busy(), {"id": TASK_ID, "state": "working"}]
        self.attempt()
        task_run._busy.clear()  # a controller restart: the map is empty, the task tries again at once
        self.assertTrue(self.attempt())


class RefusedStart(Base):
    def test_403_fails_with_start_refused_and_runner_reason(self):  # AC 10
        self.answers = [task_nodes.RunnerError(403, "path not allowed")]
        self.attempt()
        row = self.row()
        self.assertEqual((row["state"], row["failure_reason"]), ("failed", "start_refused"))
        self.assertEqual(row["error"], "could not start: path not allowed")

    def test_400_fails_with_start_refused(self):
        self.answers = [task_nodes.RunnerError(400, "bad request")]
        self.attempt()
        self.assertEqual(self.row()["failure_reason"], "start_refused")

    def test_refusal_clears_busy_entry(self):
        self.answers = [busy(), task_nodes.RunnerError(403, "no")]
        self.attempt()
        self.now += task_run.BUSY_RETRY_S
        self.attempt()
        self.assertNotIn(TASK_ID, task_run._busy)

    def test_unreachable_runner_stays_starting(self):  # the 502 path is unchanged
        self.answers = [task_nodes.RunnerError(502, "runner unreachable", transport=True)]
        self.attempt()
        row = self.row()
        self.assertEqual(row["state"], "starting")
        self.assertEqual(self.wakeups, [])


class StaleBusyEntry(Base):
    def test_busy_entry_dropped_when_task_held_for_another_reason(self):  # M1
        self.answers = [busy()]
        self.attempt()
        self.now += task_run.BUSY_RETRY_S
        with mock.patch.object(budget, "start_wait", lambda task, now=None: ("budget", "waiting for budget")):
            self.attempt()
        self.assertNotIn(TASK_ID, task_run._busy)

    def test_one_busy_answer_after_long_hold_is_not_failed(self):  # M1
        self.answers = [busy()]
        self.attempt()
        self.now += task_run.BUSY_RETRY_S
        with mock.patch.object(budget, "start_wait", lambda task, now=None: ("budget", "waiting for budget")):
            self.attempt()
        self.now += task_run.BUSY_GIVE_UP_S + 1
        self.attempt()
        self.assertEqual(self.row()["state"], "queued")

    def test_retry_of_task_no_longer_queued_drops_busy_entry(self):  # M1
        self.answers = [busy()]
        self.attempt()
        task_state.update(TASK_ID, state="cancelled")
        asyncio.run(task_run._retry_queued(TASK_ID))
        self.assertNotIn(TASK_ID, task_run._busy)


class RealWakeup(Base):
    def test_early_wakeup_reschedules_for_remaining_time(self):  # M2
        timers = []

        async def go():
            loop = asyncio.get_running_loop()
            with mock.patch.object(loop, "call_later", lambda delay, fn: timers.append((delay, fn))), \
                    mock.patch.object(task_run, "_schedule_retry", REAL_SCHEDULE_RETRY):
                self.answers = [busy()]
                async with task_state._locks[TASK_ID]:
                    await task_run.try_start(task_state.get_task(TASK_ID))
                self.now += 5  # the wake-up fires early
                timers[0][1]()
                for _ in range(5):
                    await asyncio.sleep(0)
        asyncio.run(go())
        self.assertEqual([round(d) for d, _ in timers], [task_run.BUSY_RETRY_S, task_run.BUSY_RETRY_S - 5])


class WakeupAfterBusy(Base):
    def test_429_on_wakeup_leaves_exactly_one_new_timer(self):
        timers = []

        async def go():
            loop = asyncio.get_running_loop()
            with mock.patch.object(loop, "call_later", lambda delay, fn: timers.append((delay, fn))), \
                    mock.patch.object(task_run, "_schedule_retry", REAL_SCHEDULE_RETRY):
                self.answers = [busy()]
                async with task_state._locks[TASK_ID]:
                    await task_run.try_start(task_state.get_task(TASK_ID))
                self.now += task_run.BUSY_RETRY_S  # on time: the wake-up makes a real attempt and gets 429
                timers[0][1]()
                for _ in range(5):
                    await asyncio.sleep(0)
        asyncio.run(go())
        self.assertEqual(len(timers), 2)


class QuietStarting(Base):
    def test_25_busy_attempts_emit_one_starting_event(self):  # M4
        self.answers = [busy()]
        for _ in range(25):
            self.attempt()
            self.now += task_run.BUSY_RETRY_S
        self.assertEqual(len(events_of(TASK_ID, "task.starting")), 1)


class RefusalRecord(Base):
    def test_refusal_event_and_row_carry_start_refused_without_resets_at(self):  # M3
        self.answers = [task_nodes.RunnerError(403, "usage limit reached, resets at 5pm")]
        self.attempt()
        row = self.row()
        self.assertEqual((row["failure_reason"], row["resets_at"]), ("start_refused", None))
        self.assertEqual(event_data_of(TASK_ID, "task.failed")[0]["failure_reason"], "start_refused")


if __name__ == "__main__":
    unittest.main()
