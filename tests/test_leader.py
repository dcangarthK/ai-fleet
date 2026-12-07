"""Part G req 11 leader continuity. Run this file in its own process (scripts/gate.sh convention)."""
import importlib
import json
import sqlite3
import time
import unittest

from tests.test_budget import events_of, rules
from tests.test_limit_handoff import HandoffBase, FABLE, OPUS, SONNET

import leader
import task_state
import tasks
from store import db


def slot(agent, model, state="free", until=None):
    account = "codex/owner-plus" if agent == "codex" else "claude/owner-max"
    return {"node": "master", "agent": agent, "profile": "fleet", "account": account,
            "concrete_model": model, "state": state, "until": until, "allowed_kinds": ["lead", "review"]}


class LeaderBase(HandoffBase):
    """Shared setup and helpers; holds no tests, so each test runs once."""

    @classmethod
    def setUpClass(cls):
        # HandoffBase.setUpClass enters the TestClient, which starts the lifespan; there controller.py:576-578 reads
        # tasks.POLL_SECONDS and would start tasks.poll_loop() and leader.loop(), racing these tests' own ticks.
        # Stop both for this file's classes only (task_run.py:598 sleeps on task_state.POLL_SECONDS) and restore the
        # values afterwards for any suite that shares the process.
        cls._poll_seconds = (tasks.POLL_SECONDS, task_state.POLL_SECONDS)
        tasks.POLL_SECONDS = 0.0
        task_state.POLL_SECONDS = 0.0
        try:
            super().setUpClass()
        except Exception:
            tasks.POLL_SECONDS, task_state.POLL_SECONDS = cls._poll_seconds
            raise

    @classmethod
    def tearDownClass(cls):
        try:
            super().tearDownClass()
        finally:
            tasks.POLL_SECONDS, task_state.POLL_SECONDS = cls._poll_seconds

    def setUp(self):
        super().setUp()
        with db() as c:
            c.execute("DELETE FROM plan_items")
            c.execute("DELETE FROM leader")
        self.saved_resources = leader.handoff.resources

    def tearDown(self):
        leader.handoff.resources = self.saved_resources
        with db() as c:
            c.execute("DELETE FROM plan_items")
            c.execute("DELETE FROM leader")
        super().tearDown()

    def age_plan_writes(self):
        """S1: a write inside LEAD_QUIET_SECONDS holds the item. These leader tests are about item choice and
        tick behaviour, so store the write as if its session had already gone quiet."""
        with db() as c:
            c.execute("UPDATE plan_items SET updated_at=?",
                      (time.time() - leader.LEAD_QUIET_SECONDS - 1,))

    def plan(self, steps=None):
        body = {"items": [{"work_item": "w-1", "next_steps": steps or ["delegate build"], "status": "open",
                           "lead": True}]}
        response = self.c.put("/api/plan", json=body, headers={"X-Fleet": "1", "X-Fleet-Scope": "operate"})
        self.assertEqual(response.status_code, 200, response.text)
        self.age_plan_writes()
        return response.json()

    def tick(self):
        return self.c.portal.call(leader.tick)

    def lead_count(self):
        with db() as c:
            return c.execute("SELECT COUNT(*) FROM tasks WHERE kind='lead'").fetchone()[0]


class LeaderTests(LeaderBase):
    def test_handover_on_limit_to_codex(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("claude", OPUS)]
        first = self.tick()
        with db() as c:
            c.execute("UPDATE tasks SET state='failed',failure_reason='limit',resets_at=? WHERE id=?",
                      (time.time() + 3600, first["session_task_id"]))
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra"), slot("claude", SONNET)]
        next_leader = self.tick()
        self.assertEqual((next_leader["account"], next_leader["model"]), ("codex/owner-plus", "gpt-5.6-terra"))
        self.assertEqual(events_of("leader.assigned")[-1]["data"]["reason"], "account_limited")

    def test_falls_back_to_sonnet_when_codex_is_limited(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra", "limited", time.time() + 30),
                                                slot("claude", SONNET)]
        current = self.tick()
        self.assertEqual((current["account"], current["model"]), ("claude/owner-max", SONNET))

    def test_schedules_at_earliest_reset_when_none_has_capacity(self):
        self.plan()
        earlier = time.time() + 60
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra", "limited", earlier + 30),
                                                slot("claude", SONNET, "limited", earlier)]
        self.assertEqual(self.tick(), {"waiting_until": earlier})
        self.assertEqual(leader.record()["not_before"], earlier)

    def test_event_is_emitted_and_lead_prompt_is_capped(self):
        self.plan(["x" * 1000] * 50)
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        current = self.tick()
        event = events_of("leader.assigned")[-1]
        self.assertEqual(event["data"]["to"]["session_task_id"], current["session_task_id"])
        self.assertLessEqual(len(self.get(current["session_task_id"])["prompt"].encode()), 4096)
        self.assertEqual(self.get(current["session_task_id"])["launch_extra"]["max_turns"], 30)
        self.assertEqual(self.sent(current["session_task_id"])["policy"]["limits"]["task_minutes"], 30)

    def test_failed_lead_without_plan_progress_halts_instead_of_respawning(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        first = self.tick()
        with db() as c:
            c.execute("UPDATE tasks SET state='failed',failure_reason='error' WHERE id=?", (first["session_task_id"],))
        self.assertEqual(self.tick(), {"halted": True})
        self.assertEqual(leader.record()["session_task_id"], first["session_task_id"])

    def test_blocked_plan_item_does_not_start_a_leader(self):
        body = {"items": [{"work_item": "w-1", "next_steps": ["owner input"], "status": "blocked"}]}
        self.assertEqual(self.c.put("/api/plan", json=body, headers={"X-Fleet": "1", "X-Fleet-Scope": "operate"}).status_code, 200)
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        self.assertIsNone(self.tick())
        self.assertIsNone(leader.record())

    def test_limited_leader_is_cancelled_and_replaced_once(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        first = self.tick()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra", "limited", time.time() + 60),
                                                slot("claude", SONNET)]
        second = self.tick()
        self.assertEqual(self.get(first["session_task_id"])["state"], "cancelled")
        self.assertEqual(self.get(second["session_task_id"])["parent_id"], first["session_task_id"])
        self.assertEqual(second["model"], SONNET)

    def test_plan_item_update_requires_current_revision(self):
        initial = self.plan()
        item = initial["items"][0]
        changed = self.c.put("/api/plan/w-1", json={"next_steps": ["review"], "status": "open",
                                                      "revision": item["revision"]},
                             headers={"X-Fleet": "1", "X-Fleet-Scope": "operate"})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertGreater(changed.json()["revision"], initial["revision"])
        self.assertEqual(changed.json()["items"][0]["next_steps"], ["review"])
        stale = self.c.put("/api/plan/w-1", json={"next_steps": [], "status": "done", "revision": item["revision"]},
                           headers={"X-Fleet": "1", "X-Fleet-Scope": "operate"})
        self.assertEqual(stale.status_code, 409)

    def test_lead_kind_refuses_models_outside_the_allowlist(self):
        for agent, model in (("codex", "gpt-5.6-sol"), ("claude", FABLE), ("claude", "claude-haiku-5-5")):
            response = self.c.post("/api/tasks", json={"agent": agent, "model": model, "kind": "lead",
                                                         "prompt": "lead", "worktree": False}, headers={"X-Fleet": "1"})
            self.assertEqual(response.status_code, 400, response.text)

    def test_pending_codex_build_gets_a_claude_review_when_capacity_returns(self):
        build = self.ok(agent="codex", model="gpt-5.6-terra", kind="build", gate="pytest")
        with db() as c:
            c.execute("UPDATE tasks SET state='done' WHERE id=?", (build["id"],))
        body = {"items": [{"work_item": build["id"], "next_steps": [], "status": "pending_review"}]}
        self.assertEqual(self.c.put("/api/plan", json=body, headers={"X-Fleet": "1", "X-Fleet-Scope": "operate"}).status_code, 200)
        leader.handoff.resources = lambda **_: [slot("claude", SONNET)]
        self.assertIsNone(self.tick())
        plan = self.c.get("/api/plan", headers={"X-Fleet": "1", "X-Fleet-Scope": "operate"}).json()
        self.assertEqual(plan["items"][0]["status"], "review_queued")
        with db() as c:
            review = c.execute("SELECT * FROM tasks WHERE review_of=?", (build["id"],)).fetchone()
        self.assertIsNotNone(review)
        self.assertEqual(review["agent"], "claude")

    def test_failed_review_queue_does_not_stop_leader_tick(self):
        build = self.ok(agent="codex", model="gpt-5.6-terra", kind="build", gate="pytest")
        with db() as c:
            c.execute("UPDATE tasks SET state='done' WHERE id=?", (build["id"],))
        body = {"items": [{"work_item": build["id"], "next_steps": [], "status": "pending_review"},
                          {"work_item": "w-1", "next_steps": ["delegate build"], "status": "open", "lead": True}]}
        self.assertEqual(self.c.put("/api/plan", json=body, headers={"X-Fleet": "1", "X-Fleet-Scope": "operate"}).status_code, 200)
        self.age_plan_writes()
        leader.handoff.resources = lambda **_: [slot("claude", SONNET), slot("codex", "gpt-5.6-terra")]
        original = leader.tasks.create_task

        async def refuse_review(task, **kwargs):
            if task.kind == "review":
                raise leader.HTTPException(429, "review budget refused")
            return await original(task, **kwargs)

        leader.tasks.create_task = refuse_review
        try:
            current = self.tick()
        finally:
            leader.tasks.create_task = original
        self.assertEqual(current["model"], "gpt-5.6-terra")
        self.assertEqual(events_of("leader.review_skipped")[-1]["data"]["work_item"], build["id"])

    def test_existing_unresolved_review_is_reused(self):
        build = self.ok(agent="codex", model="gpt-5.6-terra", kind="build", gate="pytest")
        review = self.ok(agent="claude", model=SONNET, kind="review", mode="read-only", worktree=False,
                         review_of=build["id"], parent_id=build["id"], link="review")
        with db() as c:
            c.execute("UPDATE tasks SET state='done' WHERE id=?", (build["id"],))
        body = {"items": [{"work_item": build["id"], "next_steps": [], "status": "pending_review"}]}
        self.assertEqual(self.c.put("/api/plan", json=body, headers={"X-Fleet": "1", "X-Fleet-Scope": "operate"}).status_code, 200)
        leader.handoff.resources = lambda **_: [slot("claude", SONNET)]
        self.assertIsNone(self.tick())
        with db() as c:
            reviews = c.execute("SELECT id FROM tasks WHERE review_of=?", (build["id"],)).fetchall()
        self.assertEqual([row["id"] for row in reviews], [review["id"]])
        plan = self.c.get("/api/plan", headers={"X-Fleet": "1", "X-Fleet-Scope": "operate"}).json()
        self.assertEqual(plan["items"][0]["status"], "review_queued")

    def test_owner_only_actions_are_refused_to_operate_scope(self):
        self.plan()
        operate = {"X-Fleet": "1", "X-Fleet-Scope": "operate"}
        self.assertEqual(self.c.put("/api/budget/rules", json={"body": rules()}, headers=operate).status_code, 403)
        # The plan endpoint is deliberately available to an orchestrator, while task approval remains owner-only.
        task = self.ok(agent="claude", model=OPUS, kind="lead", mode="supervised", worktree=False)
        self.assertEqual(self.c.post(f"/api/tasks/{task['id']}/approve", headers=operate).status_code, 403)
    # docs/SPEC-lead-loop-limit.md L2: no respawn onto an account that just refused the lead on a limit.
    def fail_first(self, resets_at, ended_at):
        self.base = self.lead_count()  # other tests leave lead rows behind: count the ones made here
        self.plan()
        leader.handoff.resources = lambda **_: [slot("claude", OPUS)]
        first = self.tick()
        with db() as c:
            c.execute("UPDATE tasks SET state='failed',failure_reason='limit',resets_at=?,ended_at=? WHERE id=?",
                      (resets_at, ended_at, first["session_task_id"]))
        return first

    def test_unknown_reset_backs_off_fifteen_minutes(self):
        ended = time.time()
        self.fail_first(None, ended)
        for n in range(20):
            self.assertEqual(self.c.portal.call(leader.tick, ended + 10 + n * 40),
                             {"waiting_until": ended + leader.LEAD_LIMIT_BACKOFF})
        self.assertEqual(self.lead_count(), self.base + 1)
        self.assertEqual(leader.record()["not_before"], ended + leader.LEAD_LIMIT_BACKOFF)  # stored, not module state
        after = self.c.portal.call(leader.tick, ended + leader.LEAD_LIMIT_BACKOFF + 1)
        self.assertEqual(after["account"], "claude/owner-max")
        self.assertEqual(self.lead_count(), self.base + 2)

    def test_readable_reset_two_days_away_creates_no_lead(self):
        ended = time.time()
        reset = ended + 2 * 86400
        self.fail_first(reset, ended)
        for n in range(5):
            self.assertEqual(self.c.portal.call(leader.tick, ended + 60 * (n + 1)), {"waiting_until": reset})
        self.assertEqual(self.lead_count(), self.base + 1)

    def test_a_second_ready_slot_on_another_account_takes_the_lead(self):
        ended = time.time()
        self.fail_first(None, ended)
        other = slot("codex", "gpt-5.6-terra")
        leader.handoff.resources = lambda **_: [slot("claude", OPUS), other]
        current = self.c.portal.call(leader.tick, ended + 5)
        self.assertEqual(current["account"], "codex/owner-plus")
        self.assertEqual(events_of("leader.assigned")[-1]["data"]["reason"], "account_limited")


class LeaderItemChoiceTests(LeaderBase):
    """docs/SPEC-leader-item-choice.md M1 to M5. Time is passed through tick(now=...)."""
    H = {"X-Fleet": "1", "X-Fleet-Scope": "operate"}

    def setUp(self):
        super().setUp()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        # The controller's background leader.loop ticks every 3 s on the real clock (controller.lifespan). Between a
        # test's steps it would act on its own: e.g. replace a lead the test just limited, so the test's replacing
        # child got 409 "already resolved". loop() looks tick up by name each round, so these tests drive the only
        # ticks.
        self.real_tick = leader.tick

        async def idle(now=None):
            return None
        leader.tick = idle
        self.base = self.lead_count()

    def tearDown(self):
        leader.tick = self.real_tick
        with db() as c:  # tasks on these items would keep the leader off them in the next test
            c.execute("DELETE FROM tasks WHERE work_item IN ('w-1','w-2','w-a','w-b')")
        super().tearDown()

    def put_items(self, items):
        current = {i["work_item"]: i["revision"] for i in self.c.get("/api/plan", headers=self.H).json()["items"]}
        body = {"items": [{"work_item": n, "next_steps": steps, "status": status, "revision": current.get(n),
                           "lead": True}
                          for n, steps, status in items]}
        response = self.c.put("/api/plan", json=body, headers=self.H)
        self.assertEqual(response.status_code, 200, response.text)
        self.age_plan_writes()

    def written(self, at):
        with db() as c:
            c.execute("UPDATE plan_items SET updated_at=? WHERE work_item='w-1'", (at,))

    def work(self, item, state="working", created=None, ended=None, kind="build"):
        task = self.build(work_item=item)
        with db() as c:
            c.execute("UPDATE tasks SET state=?,created_at=?,ended_at=?,kind=? WHERE id=?",
                      (state, created if created is not None else time.time(), ended, kind, task["id"]))
        return task["id"]

    def at(self, now):
        return self.c.portal.call(self.real_tick, now)

    def settle_lead(self, task_id, reason="error"):
        with db() as c:
            c.execute("UPDATE tasks SET state='failed',failure_reason=?,ended_at=? WHERE id=?",
                      (reason, time.time(), task_id))

    def test_m1_item_with_an_active_task_gets_no_lead(self):
        self.plan()
        self.work("w-1")
        now = time.time()
        for n in range(20):
            self.assertIsNone(self.at(now + n * 3))
        self.assertEqual(self.lead_count(), self.base)

    def test_m1_recently_ended_task_blocks_and_old_one_does_not(self):
        self.plan()
        now = time.time()
        self.work("w-1", state="done", created=now - 3600, ended=now - 600)
        self.assertIsNone(self.at(now))
        self.assertEqual(self.lead_count(), self.base)
        self.assertIsNotNone(self.at(now + 31 * 60 - 600))  # 31 minutes after the end
        self.assertEqual(self.lead_count(), self.base + 1)

    def test_m1_second_item_is_led_when_the_first_is_busy(self):
        self.put_items([("w-1", ["a"], "open"), ("w-2", ["b"], "open")])
        self.work("w-1")
        current = self.at(time.time())
        self.assertEqual(leader.record()["lead_item"], "w-2")
        self.assertIsNotNone(current)

    def test_m1_lead_tasks_do_not_count_as_someone_working(self):
        self.plan()
        self.work("w-1", kind="lead")
        self.assertIsNotNone(self.at(time.time()))

    # docs/SPEC-session-audit-fixes-2026-12-06.md S1.1: a recent plan write holds the item.
    def test_s1_recent_plan_write_gets_no_lead(self):
        self.plan()
        now = time.time()
        self.written(now - 5 * 60)
        self.assertIsNone(self.at(now))
        self.assertEqual(self.lead_count(), self.base)

    def test_s1_plan_write_older_than_the_quiet_window_gets_a_lead(self):
        self.plan()
        now = time.time()
        self.written(now - 31 * 60)
        self.assertIsNotNone(self.at(now))
        self.assertEqual(self.lead_count(), self.base + 1)

    def _write_between_choice_and_create(self, sql, args):
        real = leader._lead_location

        def racing(item):
            with db() as c:  # a plan PUT commits after tick() chose the item, before the lead is created
                c.execute(sql, args)
            return real(item)
        leader._lead_location = racing
        self.addCleanup(setattr, leader, "_lead_location", real)

    def test_s1_plan_write_racing_the_lead_create_gets_no_lead(self):
        self.plan()
        now = time.time()
        self._write_between_choice_and_create("UPDATE plan_items SET updated_at=? WHERE work_item='w-1'", (now,))
        self.assertIsNone(self.at(now))
        self.assertEqual(self.lead_count(), self.base)

    def test_s1_item_closed_racing_the_lead_create_gets_no_lead(self):
        self.plan()
        now = time.time()
        self._write_between_choice_and_create("UPDATE plan_items SET status='blocked' WHERE work_item='w-1'", ())
        self.assertIsNone(self.at(now))
        self.assertEqual(self.lead_count(), self.base)

    def test_s1_plan_write_while_a_lead_ran_is_still_eligible(self):
        self.plan()
        now = time.time()
        self.work("w-1", kind="lead", created=now - 10 * 60, ended=None)
        self.written(now - 5 * 60)
        self.assertIsNotNone(self.at(now))
        self.assertEqual(self.lead_count(), self.base + 2)  # the manual lead and the one this tick starts

    def halt_on_b(self):
        self.put_items([("w-a", ["x"], "blocked"), ("w-b", ["y"], "open")])
        now = time.time()
        first = self.at(now)
        self.settle_lead(first["session_task_id"])
        self.assertEqual(self.at(now + 10), {"halted": True})
        return now

    def test_m2_halt_ignores_writes_and_decisions_on_other_items(self):
        now = self.halt_on_b()
        self.put_items([("w-a", ["changed"], "blocked")])
        self.c.post("/api/plan/w-a/decisions", json={"text": "d"}, headers=self.H)
        for n in range(5):
            self.assertEqual(self.at(now + 20 + n), {"halted": True})
        self.assertEqual(self.lead_count(), self.base + 1)

    def test_m2_change_to_the_halted_item_starts_a_lead(self):
        now = self.halt_on_b()
        self.put_items([("w-b", ["new step"], "open")])
        self.assertIsNotNone(self.at(now + 20))
        self.assertEqual(self.lead_count(), self.base + 2)

    def test_m2_halt_holds_with_fresh_module_state(self):
        now = self.halt_on_b()
        self.put_items([("w-a", ["changed"], "blocked")])
        self.assertEqual(self.at(now + 30), {"halted": True})  # nothing but the stored record is read
        self.assertEqual(leader.record()["lead_item"], "w-b")

    def test_m3_three_leads_per_item_per_hour_then_escalates(self):
        self.plan()
        now = time.time()
        for n in range(3):
            current = self.at(now + n * 100)
            self.assertIsNotNone(current)
            self.settle_lead(current["session_task_id"])
            self.put_items([("w-1", [f"step {n}"], "open")])  # progress, so the settle check does not halt
        before = len(events_of("leader.escalated"))
        self.assertEqual(self.at(now + 400), {"halted": True})
        self.assertEqual(self.at(now + 410), {"halted": True})
        escalated = events_of("leader.escalated")
        self.assertEqual(len(escalated), before + 1)
        self.assertEqual(escalated[-1]["data"]["reason"], "3 leads in an hour on w-1")
        self.assertEqual(self.lead_count(), self.base + 3)
        self.assertIsNotNone(self.at(now + 3601))
        self.assertEqual(self.lead_count(), self.base + 4)

    def test_m3_a_lead_that_failed_on_a_limit_is_not_counted(self):
        self.plan()
        now = time.time()
        for n in range(3):
            current = self.at(now + n * 100)
            self.settle_lead(current["session_task_id"], "limit" if n == 0 else "error")
            with db() as c:
                c.execute("UPDATE tasks SET resets_at=? WHERE id=?", (now + n * 100 + 1, current["session_task_id"]))
            self.put_items([("w-1", [f"step {n}"], "open")])
        self.assertIsNotNone(self.at(now + 400))
        self.assertEqual(self.lead_count(), self.base + 4)

    def test_m3_count_survives_a_restart(self):
        self.plan()
        now = time.time()
        for n in range(3):
            current = self.at(now + n * 100)
            self.settle_lead(current["session_task_id"])
            self.put_items([("w-1", [f"step {n}"], "open")])
        self.assertEqual(json_len(leader.record()["lead_log"]), 3)
        self.assertEqual(self.at(now + 500), {"halted": True})

    def test_blocked_item_is_never_led(self):
        self.put_items([("w-1", ["owner input"], "blocked")])
        self.assertIsNone(self.at(time.time()))
        self.assertEqual(self.lead_count(), self.base)

    def test_s1_lead_that_ended_before_the_write_does_not_release_the_hold(self):
        self.plan()
        now = time.time()
        self.work("w-1", state="done", created=now - 20 * 60, ended=now - 10 * 60, kind="lead")
        self.written(now - 5 * 60)
        self.assertIsNone(self.at(now))
        self.assertEqual(self.lead_count(), self.base + 1)  # only the ended lead made above

    def test_m5_halted_flag_is_cleared_when_the_session_task_is_active_again(self):
        self.plan()
        now = time.time()
        first = self.at(now)
        self.settle_lead(first["session_task_id"])
        self.assertEqual(self.at(now + 5), {"halted": True})
        with db() as c:  # a continuation of the same lead task puts it back to work
            c.execute("UPDATE tasks SET state='working',failure_reason=NULL WHERE id=?", (first["session_task_id"],))
        self.assertIsNone(self.at(now + 10))
        self.assertEqual(leader.record()["halted"], 0)

    def test_m5_a_successor_made_by_handoff_is_adopted_not_duplicated(self):
        self.plan()
        now = time.time()
        first = self.at(now)
        self.settle_lead(first["session_task_id"], "limit")
        with db() as c:
            c.execute("UPDATE tasks SET resets_at=? WHERE id=?", (now + 3600, first["session_task_id"]))
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra"), slot("claude", SONNET)]
        successor = self.ok(agent="claude", model=SONNET, kind="lead", worktree=False, repo=None,
                            parent_id=first["session_task_id"], replaces=first["session_task_id"])
        self.at(now + 2)
        self.assertEqual(self.lead_count(), self.base + 2)
        self.assertEqual(leader.record()["session_task_id"], successor["id"])

    def adopt_round(self, now, n, reason):
        """One lead limits, a handoff child exists for it; the tick adopts the child. Returns the child id."""
        self.assertIsNotNone(self.at(now))  # makes (or keeps) the root lead of this round
        root = leader.record()["session_task_id"]
        self.settle_lead(root, "limit")
        with db() as c:
            c.execute("UPDATE tasks SET resets_at=? WHERE id=?", (now + 3600, root))
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra"), slot("claude", SONNET)]
        child = self.ok(agent="claude", model=SONNET, kind="lead", worktree=False, repo=None, parent_id=root,
                        replaces=root)
        self.at(now + 1)
        self.assertEqual(leader.record()["session_task_id"], child["id"])
        self.at(now + 2)  # adopting again on a later tick must not count it twice
        self.settle_lead(child["id"], reason)
        if reason == "limit":
            with db() as c:
                c.execute("UPDATE tasks SET resets_at=? WHERE id=?", (now + 3600, child["id"]))
        self.put_items([("w-1", [f"step {n}"], "open")])
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        return child["id"]

    def test_m3_adopted_successors_count_toward_the_cap(self):
        self.plan()
        now = time.time()
        for n in range(3):
            self.adopt_round(now + n * 100, n, "error")
        log = leader.record()["lead_log"]
        self.assertEqual(json_len(log), 6)  # three roots (limited, uncounted) and three adopted children
        before = len(events_of("leader.escalated"))
        self.assertEqual(self.at(now + 500), {"halted": True})
        self.assertEqual(len(events_of("leader.escalated")), before + 1)

    def test_m3_adopted_successor_that_ended_on_a_limit_is_not_counted(self):
        self.plan()
        now = time.time()
        for n in range(3):
            self.adopt_round(now + n * 100, n, "limit" if n == 0 else "error")
        self.assertIsNotNone(self.at(now + 500))


class PlanWarningTests(LeaderBase):
    """S1.2: warn when an item that names the owner is stored open."""
    H = {"X-Fleet": "1", "X-Fleet-Scope": "operate"}
    WARNING = ("w-1 is open but a next step names the owner; store it blocked; the leader may start a paid lead only "
               "if it is also set to lead")

    def write(self, steps, status="open"):
        body = {"items": [{"work_item": "w-1", "next_steps": steps, "status": status}]}
        response = self.c.put("/api/plan", json=body, headers=self.H)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_open_item_naming_the_owner_warns(self):
        self.assertEqual(self.write(["Awaiting the OWNER decision"])["warnings"], [self.WARNING])

    def test_blocked_item_naming_the_owner_does_not_warn(self):
        self.assertEqual(self.write(["Awaiting the OWNER decision"], status="blocked")["warnings"], [])

    def test_open_item_without_owner_text_does_not_warn(self):
        self.assertEqual(self.write(["delegate build"])["warnings"], [])

    def test_update_route_warns_for_an_open_owner_waiting_item(self):
        initial = self.write(["delegate build"])
        response = self.c.put("/api/plan/w-1", json={"next_steps": ["waiting on owner"], "status": "open",
                                                      "revision": initial["items"][0]["revision"]},
                             headers=self.H)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["warnings"], [self.WARNING])


class BreakerBase(LeaderBase):
    """docs/SPEC-session-audit-2026-12-05-fixes.md U1, U2, U10.1. Time is passed through tick(now=...); the breaker's
    jitter is pinned to 0 so every wait is exact."""
    H = {"X-Fleet": "1", "X-Fleet-Scope": "operate"}
    ADMIN = {"X-Fleet": "1"}  # a local client without a scope header is admin

    def setUp(self):
        super().setUp()
        self.real_tick = leader.tick

        async def idle(now=None):
            return None
        leader.tick = idle  # only this test's ticks run (see LeaderItemChoiceTests.setUp)
        self.real_jitter = leader._jitter
        leader._jitter = lambda: 0.0
        self.base = self.lead_count()

    def tearDown(self):
        leader.tick = self.real_tick
        leader._jitter = self.real_jitter
        with db() as c:
            c.execute("DELETE FROM tasks WHERE work_item IN ('w-1','w-2') OR kind='lead'")
        super().tearDown()

    def fresh_module(self):
        """Re-run leader.py in place: nothing but the stored record can carry state across."""
        importlib.reload(leader)
        self.real_tick = leader.tick

        async def idle(now=None):
            return None
        leader.tick = idle
        self.real_jitter = leader._jitter
        leader._jitter = lambda: 0.0

    def at(self, now):
        return self.c.portal.call(self.real_tick, now)

    def put_items(self, items):
        current = {i["work_item"]: i["revision"] for i in self.c.get("/api/plan", headers=self.H).json()["items"]}
        body = {"items": [{"work_item": n, "next_steps": steps, "status": status, "revision": current.get(n),
                           "lead": True}
                          for n, steps, status in items]}
        response = self.c.put("/api/plan", json=body, headers=self.H)
        self.assertEqual(response.status_code, 200, response.text)
        self.age_plan_writes()

    def newest_lead(self):
        with db() as c:
            row = c.execute("SELECT id FROM tasks WHERE kind='lead' ORDER BY created_at DESC, rowid DESC LIMIT 1").fetchone()
        return row["id"] if row else None

    def fail(self, task_id, at, reason="limit", resets_at=None):
        with db() as c:
            c.execute("UPDATE tasks SET state='failed',failure_reason=?,resets_at=?,ended_at=? WHERE id=?",
                      (reason, resets_at, at, task_id))


class LeaderBreakerTests(BreakerBase):
    def run_refusing(self, start, until, resets_at=None):
        """One slot that refuses every lead on a limit: each created lead fails at once. Returns creation times."""
        times = []
        steps = [start + n * 1.2 for n in range(500)]  # 500 ticks over the first 10 minutes
        t = start + 600
        while t < until:
            steps.append(t)
            t += 30
        for now in steps:
            before = self.lead_count()
            self.at(now)
            if self.lead_count() > before:
                times.append(now)
                self.fail(self.newest_lead(), now, resets_at=resets_at)
        return times

    def test_u1_three_creations_open_the_breaker_and_probe_waits_double(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("claude", OPUS)]
        start = time.time()
        times = self.run_refusing(start, start + 5 * 3600)
        self.assertLessEqual(len([t for t in times if t < start + 600]), 3)
        self.assertGreaterEqual(len(times), 5, times)
        self.assertGreaterEqual(times[3] - times[2], 15 * 60)
        self.assertGreaterEqual(times[4] - times[3], 30 * 60)
        gaps = [b - a for a, b in zip(times, times[1:])]
        for earlier, later in zip(gaps, gaps[1:]):  # each reopening doubles, up to four hours
            self.assertGreaterEqual(later, min(2 * earlier, 4 * 3600) - 30)
        log = json.loads(leader.record()["lead_log"])
        self.assertTrue(all(e["account"] == "claude/owner-max" and e["reason"] for e in log), log)

    def test_u1_a_known_reset_blocks_creation_until_it_passes(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("claude", OPUS)]
        start = time.time()
        reset = start + 2 * 86400
        first = self.at(start)
        self.fail(first["session_task_id"], start, resets_at=reset)
        for n in range(1, 300):
            self.at(start + n * 570)  # every 9.5 minutes for two days
        self.assertEqual(self.lead_count(), self.base + 1)
        self.assertIn("session_task_id", self.at(reset + 1))

    def forget_session(self):
        with db() as c:  # the record no longer names the refusing lead, so only the breaker remembers it
            c.execute("UPDATE leader SET session_task_id=NULL WHERE id=1")

    def test_u1_breaker_holds_even_when_the_record_forgets_the_lead(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        start = time.time()
        reset = start + 2 * 86400
        for n in range(3):
            current = self.at(start + n * 60)
            self.assertIn("session_task_id", current, current)
            self.fail(current["session_task_id"], start + n * 60 + 1, resets_at=reset)
            self.forget_session()
        for n in range(50):
            self.at(start + 200 + n * 3000)  # until about two days later
        self.assertEqual(self.lead_count(), self.base + 3)
        breakers = json.loads(leader.record()["breakers"])
        self.assertEqual(breakers["codex/owner-plus"]["until"], reset)

    def test_u1_probe_that_ends_on_a_limit_reopens_the_breaker_doubled(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("claude", OPUS)]
        start = time.time()
        first = self.at(start)
        self.fail(first["session_task_id"], start)
        self.assertIn("session_task_id", self.at(start + 900 + 1))  # the probe after the first wait
        self.fail(self.newest_lead(), start + 901)
        self.at(start + 902)  # settles the probe: the breaker reopens for 30 minutes
        self.fresh_module()
        for n in range(1, 59):
            self.at(start + 902 + n * 30)
        self.assertEqual(self.lead_count(), self.base + 2)
        self.assertIn("session_task_id", self.at(start + 902 + 1800 + 1))

    def seed_log(self, count, now):
        entries = [{"id": f"t-seed{n}", "item": "w-old", "at": now - 60 * (n + 1),
                    "account": "codex/owner-plus" if n % 2 else "claude/owner-max", "reason": "plan_progressed"}
                   for n in range(count)]
        with db() as c:  # the whole-leader log, not lead_log: lead_log is pruned for an item outside the plan
            c.execute("INSERT INTO leader (id,plan_revision,halted,lead_creations) VALUES (1,0,0,?)",
                      (json.dumps(entries),))

    def test_u1_ten_creations_halt_the_whole_leader_once(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        now = time.time()
        self.seed_log(9, now)
        before = len(events_of("leader.breaker"))
        tenth = self.at(now)
        self.assertIn("session_task_id", tenth)
        breaker = events_of("leader.breaker")
        self.assertEqual(len(breaker), before + 1)
        self.assertEqual(breaker[-1]["data"]["counts"], {"codex/owner-plus": 5, "claude/owner-max": 5})
        alerts = self.c.get("/api/live").json()["alerts"]
        self.assertIn("leader.breaker", [a["type"] for a in alerts if a["state"] == "open"])
        self.fail(tenth["session_task_id"], now + 1, reason="error")
        self.fresh_module()
        for n in range(1, 40):
            with db() as c:  # progress on the item, so nothing but the breaker stands in the way
                c.execute("UPDATE plan_items SET revision=revision+1 WHERE work_item='w-1'")
            self.assertEqual(self.at(now + n * 90).get("halted"), "breaker")
        self.assertEqual(self.lead_count(), self.base + 1)
        self.assertEqual(len(events_of("leader.breaker")), before + 1)
        self.assertIn("session_task_id", self.at(now + 3601))

    def test_u1_old_log_entries_read_as_unknown(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        now = time.time()
        with db() as c:
            c.execute("INSERT INTO leader (id,plan_revision,halted,lead_log) VALUES (1,0,0,?)",
                      (json.dumps([{"id": "t-old", "item": "w-1", "at": now - 60}]),))
        self.assertIn("session_task_id", self.at(now))
        old = [e for e in json.loads(leader.record()["lead_log"]) if e["id"] == "t-old"][0]
        self.assertEqual((old["account"], old["reason"]), ("unknown", "unknown"))

    def test_u1_old_format_log_entries_count_toward_the_hourly_halt(self):
        self.plan()
        self.put_items([("w-1", ["lead this"], "open"), ("w-2", ["not yet"], "open")])
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        now = time.time()
        old = [{"id": f"t-old{n}", "item": "w-2", "at": now - 60 * (n + 1)} for n in range(9)]
        with db() as c:  # rows written before the breaker carry no account and no reason
            c.execute("INSERT INTO leader (id,plan_revision,halted,lead_log) VALUES (1,0,0,?)",
                      (json.dumps(old),))
        before = len(events_of("leader.breaker"))
        tenth = self.at(now)
        self.assertIn("session_task_id", tenth)
        breaker = events_of("leader.breaker")
        self.assertEqual(len(breaker), before + 1)
        self.assertEqual(breaker[-1]["data"]["counts"]["unknown"], 9)

    def test_u1_limit_replacement_adopted_by_handoff_is_logged(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        now = time.time()
        first = self.at(now)
        self.fail(first["session_task_id"], now, resets_at=now + 3600)
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra"), slot("claude", SONNET)]
        child = self.ok(agent="claude", model=SONNET, kind="lead", worktree=False, repo=None,
                        parent_id=first["session_task_id"], replaces=first["session_task_id"])
        self.at(now + 1)
        self.assertEqual(leader.record()["session_task_id"], child["id"])
        entry = [e for e in json.loads(leader.record()["lead_log"]) if e["id"] == child["id"]][0]
        self.assertEqual(entry["account"], "claude/owner-max")
        self.assertEqual(entry["reason"], "account_limited")

    def test_u1_adopted_lead_counts_after_its_item_leaves_the_plan(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        now = time.time()
        root = self.at(now)["session_task_id"]
        self.fail(root, now, resets_at=now + 3600)
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra"), slot("claude", SONNET)]
        child = self.ok(agent="claude", model=SONNET, kind="lead", worktree=False, repo=None,
                        parent_id=root, replaces=root)
        self.at(now + 1)  # adopts the handoff child
        self.at(now + 2)  # a later adopt tick must not log the child twice
        creations = json.loads(leader.record()["lead_creations"])
        self.assertEqual([e["id"] for e in creations].count(child["id"]), 1)
        self.put_items([("w-1", ["paused"], "blocked")])
        self.at(now + 3)  # closing the item prunes its lead_log entries only
        self.assertEqual([e for e in json.loads(leader.record()["lead_log"]) if e["id"] == child["id"]], [])
        stored = json.loads(leader.record()["lead_creations"])
        self.assertEqual([e["id"] for e in stored].count(child["id"]), 1)
        seeds = [{"id": f"t-seed{n}", "account": "codex/owner-plus", "at": now - 60 * (n + 1),
                  "item": "w-old", "revision": 0} for n in range(7)]
        with db() as c:  # nine creations inside the hour, the adopted child among them
            c.execute("UPDATE leader SET lead_creations=? WHERE id=1", (json.dumps(stored + seeds),))
        self.fail(child["id"], now + 4, reason="error")
        self.put_items([("w-1", ["after the adopt"], "open")])
        before = len(events_of("leader.breaker"))
        tenth = self.at(now + 10)
        self.assertIn("session_task_id", tenth)
        self.assertEqual(len(events_of("leader.breaker")), before + 1)

    def test_u1_jitter_never_negative(self):
        for _ in range(2000):
            self.assertGreaterEqual(self.real_jitter(), 0.0)
            self.assertLessEqual(self.real_jitter(), 0.1)

    def test_u1_jitter_at_maximum_gives_fifteen_minutes_plus_ten_percent(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        leader._jitter = lambda: 0.1
        now = time.time()
        for n in range(3):
            current = self.at(now + n * 10)
            self.assertIn("session_task_id", current, current)
            if n < 2:
                self.fail(current["session_task_id"], now + n * 10 + 1, reason="error")
                with db() as c:
                    c.execute("UPDATE plan_items SET revision=revision+1 WHERE work_item='w-1'")
        breakers = json.loads(leader.record()["breakers"])
        self.assertEqual(breakers["codex/owner-plus"]["until"], now + 20 + 15 * 60 * (1 + 0.1))

    def test_u1_churn_counts_every_creation_on_the_account(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        now = time.time()
        for n in range(3):  # a new plan revision each time: the account still churns
            current = self.at(now + n * 10)
            self.assertIn("session_task_id", current, current)
            if n < 2:
                self.fail(current["session_task_id"], now + n * 10 + 1, reason="error")
                with db() as c:
                    c.execute("UPDATE plan_items SET revision=revision+1 WHERE work_item='w-1'")
        breakers = json.loads(leader.record()["breakers"])
        self.assertEqual(breakers["codex/owner-plus"]["until"], now + 20 + 15 * 60)

    def test_m3_open_blocked_open_does_not_count_old_leads(self):
        self.plan()
        now = time.time()
        first = self.at(now)
        self.fail(first["session_task_id"], now, reason="error")
        for n in range(1, 4):
            self.put_items([("w-1", [f"blocked {n}"], "blocked")])
            self.assertIsNone(self.at(now + n * 10))
            self.put_items([("w-1", [f"again {n}"], "open")])
            current = self.at(now + n * 10 + 1)
            self.assertIn("session_task_id", current, current)
            self.fail(current["session_task_id"], now + n * 10 + 2, reason="error")
        self.assertEqual(self.lead_count(), self.base + 4)


class LeaderRecordTests(BreakerBase):
    def test_u2_lead_row_carries_the_work_item(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        current = self.at(time.time())
        self.assertEqual(self.get(current["session_task_id"])["work_item"], "w-1")

    def test_u2_record_failure_cancels_the_task(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        real = leader._write_record

        def broken(*args, **kwargs):
            raise sqlite3.OperationalError("disk I/O error")
        leader._write_record = broken
        before = len(events_of("leader.record_failed"))
        try:
            reply = self.at(time.time())
        finally:
            leader._write_record = real
        lead = self.newest_lead()
        self.assertEqual(self.get(lead)["state"], "cancelled")
        failed = events_of("leader.record_failed")
        self.assertEqual(len(failed), before + 1)
        self.assertEqual(failed[-1]["task_id"], lead)
        self.assertEqual(failed[-1]["data"]["task_id"], lead)
        self.assertEqual(reply, {"record_failed": lead})
        self.assertIsNone(leader.record())
        count = self.lead_count()
        self.assertIn("session_task_id", self.at(time.time() + 1))
        self.assertEqual(self.lead_count(), count + 1)

    def test_u2_a_raising_cancel_still_emits_record_failed(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        real_write, real_cancel = leader._write_record, leader.tasks.cancel

        def broken(*args, **kwargs):
            raise sqlite3.OperationalError("disk I/O error")

        async def bad_cancel(task_id):
            raise RuntimeError("cancel failed")
        leader._write_record = broken
        leader.tasks.cancel = bad_cancel
        before = len(events_of("leader.record_failed"))
        try:
            reply = self.at(time.time())
        finally:
            leader._write_record = real_write
            leader.tasks.cancel = real_cancel
        lead = self.newest_lead()
        self.assertEqual(reply, {"record_failed": lead})
        failed = events_of("leader.record_failed")
        self.assertEqual(len(failed), before + 1)
        self.assertEqual(failed[-1]["data"]["task_id"], lead)
        self.assertIs(failed[-1]["data"]["cancelled"], False)

    def test_u2_an_emit_failure_still_cancels_the_task(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        real_write, real_emit = leader._write_record, leader.emit

        def broken(*args, **kwargs):
            raise sqlite3.OperationalError("disk I/O error")

        def bad_emit(*args, **kwargs):
            raise sqlite3.OperationalError("database unavailable")
        leader._write_record = broken
        leader.emit = bad_emit
        try:
            reply = self.at(time.time())
        finally:
            leader._write_record = real_write
            leader.emit = real_emit
        lead = self.newest_lead()
        self.assertEqual(reply, {"record_failed": lead})
        self.assertEqual(self.get(lead)["state"], "cancelled")

    def test_u2_a_second_concurrent_lead_on_the_item_is_still_refused(self):
        self.plan()
        first = self.ok(agent="claude", model=OPUS, kind="lead", worktree=False, repo=None, work_item="w-1")
        response = self.c.post("/api/tasks", json={"agent": "claude", "model": OPUS, "kind": "lead",
                                                   "prompt": "lead", "worktree": False, "repo": None,
                                                   "work_item": "w-1"}, headers={"X-Fleet": "1"})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(first["work_item"], "w-1")


class LeaderHoldTests(BreakerBase):
    def hold(self, until, reason="observe M1/M2", headers=None):
        return self.c.post("/api/leader/hold", json={"until": until, "reason": reason}, headers=headers or self.H)

    def test_u10_hold_stops_every_tick(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        now = time.time()
        response = self.hold(now + 3600)
        self.assertEqual(response.status_code, 200, response.text)
        for n in range(20):
            reply = self.at(now + n * 3)
            self.assertEqual(reply["held"]["reason"], "observe M1/M2")
            self.assertEqual(reply["held"]["until"], now + 3600)
        self.assertEqual(self.lead_count(), self.base)
        live = self.c.get("/api/live").json()["leader"]
        self.assertEqual((live["hold"]["until"], live["hold"]["reason"]), (now + 3600, "observe M1/M2"))

    def test_u10_setting_needs_operate_scope(self):
        self.assertEqual(self.hold(time.time() + 60, headers={"X-Fleet": "1", "X-Fleet-Scope": "view"}).status_code, 403)
        self.assertIsNone(leader.record())

    def test_u10_operate_cannot_lift_a_hold_but_admin_can(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        now = time.time()
        self.assertEqual(self.hold(now + 3600).status_code, 200)
        self.assertEqual(self.hold(None, headers=self.H).status_code, 403)
        self.assertIn("held", self.at(now + 1))
        lifted = self.hold(None, headers=self.ADMIN)
        self.assertEqual(lifted.status_code, 200, lifted.text)
        self.assertIsNone(self.c.get("/api/live").json()["leader"]["hold"])
        self.assertIn("session_task_id", self.at(now + 2))

    def test_u10_expired_hold_is_ignored(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        now = time.time()
        self.assertEqual(self.hold(now + 60).status_code, 200)
        self.assertIn("session_task_id", self.at(now + 120))

    def test_u10_hold_needs_a_future_time_and_a_reason(self):
        self.assertEqual(self.hold(time.time() - 1).status_code, 400)
        self.assertEqual(self.hold(time.time() + 60, reason=" ").status_code, 400)

    def test_u10_admin_lift_clears_the_breaker_halt(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        now = time.time()
        entries = [{"id": f"t-seed{n}", "item": "w-old", "at": now - 60 * (n + 1),
                    "account": "claude/owner-max", "reason": "plan_progressed"} for n in range(9)]
        with db() as c:
            c.execute("INSERT INTO leader (id,plan_revision,halted,lead_creations) VALUES (1,0,0,?)",
                      (json.dumps(entries),))
        tenth = self.at(now)
        self.assertIn("session_task_id", tenth)
        self.assertIsNotNone(leader.record()["breaker_until"])
        self.fail(tenth["session_task_id"], now + 1, reason="error")
        with db() as c:
            c.execute("UPDATE plan_items SET revision=revision+1 WHERE work_item='w-1'")
        self.assertEqual(self.hold(None, headers=self.ADMIN).status_code, 200)
        self.assertIsNone(leader.record()["breaker_until"])
        self.assertIn("session_task_id", self.at(now + 2))

    def test_u10_admin_lift_resolves_the_breaker_alert(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        now = time.time()
        entries = [{"id": f"t-seed{n}", "item": "w-old", "at": now - 60 * (n + 1),
                    "account": "claude/owner-max", "reason": "plan_progressed"} for n in range(9)]
        with db() as c:
            c.execute("INSERT INTO leader (id,plan_revision,halted,lead_creations) VALUES (1,0,0,?)",
                      (json.dumps(entries),))
        self.assertIn("session_task_id", self.at(now))

        def open_types():
            return [a["type"] for a in self.c.get("/api/live").json()["alerts"] if a["state"] == "open"]
        self.assertIn("leader.breaker", open_types())
        self.assertEqual(self.hold(None, headers=self.ADMIN).status_code, 200)
        self.assertNotIn("leader.breaker", open_types())

    def test_u10_operate_can_extend_but_not_shorten(self):
        now = time.time()
        self.assertEqual(self.hold(now + 3600).status_code, 200)
        self.assertEqual(self.hold(now + 1800).status_code, 403)
        self.assertEqual(self.hold(now + 7200).status_code, 200)
        self.assertEqual(leader.record()["hold_until"], now + 7200)

    def test_u10_infinity_and_nan_are_refused(self):
        # httpx's json= encoder refuses inf/nan, so send the tokens a JSON client really can send: Python's parser
        # accepts Infinity/NaN and pydantic turns them into float inf/nan; the handler rejects both as non-finite.
        headers = self.H | {"Content-Type": "application/json"}
        for token in ("Infinity", "NaN"):
            response = self.c.post("/api/leader/hold", content=f'{{"until": {token}, "reason": "x"}}', headers=headers)
            self.assertEqual(response.status_code, 400, (token, response.text))
        self.assertIsNone(leader.record())

    def test_u10_hold_survives_fresh_module_state(self):
        self.plan()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        now = time.time()
        self.assertEqual(self.hold(now + 3600).status_code, 200)
        self.fresh_module()
        reply = self.at(now + 1)
        self.assertEqual((reply["held"]["until"], reply["held"]["reason"]), (now + 3600, "observe M1/M2"))

    def test_u10_expired_hold_is_not_shown_live(self):
        now = time.time()
        self.assertEqual(self.hold(now + 3600).status_code, 200)
        with db() as c:
            c.execute("UPDATE leader SET hold_until=? WHERE id=1", (time.time() - 1,))
        self.assertIsNone(self.c.get("/api/live").json()["leader"]["hold"])


class LeaderOptInTests(LeaderBase):
    """docs/SPEC-session-audit-2026-12-05-fixes.md U3 option A: leading is opt-in per plan item (2026-12-07)."""
    H = {"X-Fleet": "1", "X-Fleet-Scope": "operate"}

    def setUp(self):
        super().setUp()
        leader.handoff.resources = lambda **_: [slot("codex", "gpt-5.6-terra")]
        self.real_tick = leader.tick

        async def idle(now=None):
            return None
        leader.tick = idle  # only this test's ticks run (see LeaderItemChoiceTests.setUp)
        self.base = self.lead_count()

    def tearDown(self):
        leader.tick = self.real_tick
        with db() as c:  # tasks on these items would keep the leader off them in the next test
            c.execute("DELETE FROM tasks WHERE work_item IN ('w-1','w-old')")
        super().tearDown()

    def at(self, now):
        return self.c.portal.call(self.real_tick, now)

    def write(self, lead=None):
        """One open item with next steps; `lead` is omitted from the body unless a test asks for it."""
        item = {"work_item": "w-1", "next_steps": ["delegate build"], "status": "open"}
        if lead is not None:
            item["lead"] = lead
        response = self.c.put("/api/plan", json={"items": [item]}, headers=self.H)
        self.assertEqual(response.status_code, 200, response.text)
        self.age_plan_writes()
        return response.json()

    def test_open_item_with_lead_unset_gets_no_lead_in_twenty_ticks(self):
        written = self.write()
        self.assertIs(written["items"][0]["lead"], False)
        now = time.time()
        for n in range(20):
            self.assertIsNone(self.at(now + n * 3))
        self.assertEqual(self.lead_count(), self.base)

    def test_open_item_with_lead_true_gets_a_lead_on_the_next_tick(self):
        written = self.write(lead=True)
        self.assertIs(written["items"][0]["lead"], True)
        current = self.at(time.time())
        self.assertIn("session_task_id", current)
        self.assertEqual(leader.record()["lead_item"], "w-1")
        self.assertEqual(self.lead_count(), self.base + 1)

    def test_a_row_written_before_the_column_reads_as_false(self):
        with db() as c:  # the pre-U3 column set: no `lead`, so the ALTERed default applies
            c.execute("INSERT INTO plan_items (work_item,next_steps,status,updated_at,revision) VALUES (?,?,?,?,?)",
                      ("w-old", json.dumps(["delegate build"]), "open",
                       time.time() - leader.LEAD_QUIET_SECONDS - 1, 1))
        item = next(i for i in leader._items() if i["work_item"] == "w-old")
        self.assertIs(item["lead"], False)
        self.assertIsNone(self.at(time.time()))
        self.assertEqual(self.lead_count(), self.base)

    def test_put_plan_without_lead_keeps_the_stored_true(self):
        written = self.write(lead=True)
        body = {"items": [{"work_item": "w-1", "next_steps": ["next"], "status": "open",
                           "revision": written["items"][0]["revision"]}]}
        response = self.c.put("/api/plan", json=body, headers=self.H)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIs(response.json()["items"][0]["lead"], True)

    def test_update_plan_item_without_lead_keeps_the_stored_true(self):
        written = self.write(lead=True)
        response = self.c.put("/api/plan/w-1", json={"next_steps": ["next"], "status": "open",
                                                      "revision": written["items"][0]["revision"]},
                              headers=self.H)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIs(response.json()["items"][0]["lead"], True)

    def test_put_plan_with_explicit_lead_false_clears_the_stored_true(self):
        written = self.write(lead=True)
        body = {"items": [{"work_item": "w-1", "next_steps": ["next"], "status": "open", "lead": False,
                           "revision": written["items"][0]["revision"]}]}
        response = self.c.put("/api/plan", json=body, headers=self.H)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIs(response.json()["items"][0]["lead"], False)

    def test_update_plan_item_can_clear_the_flag(self):
        written = self.write(lead=True)
        response = self.c.put("/api/plan/w-1", json={"next_steps": ["next"], "status": "open", "lead": False,
                                                      "revision": written["items"][0]["revision"]},
                              headers=self.H)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIs(response.json()["items"][0]["lead"], False)
        self.assertIsNone(self.at(time.time()))


def json_len(raw):
    return len(json.loads(raw or "[]"))


if __name__ == "__main__":
    unittest.main()
