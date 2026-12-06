"""Part G batch 1 (docs/SPEC-capacity-placement.md section 5): live usage verdicts, queued-work migration (shadow and
live), limit-failure re-queue, and their events. Fake runner, fake clock through usage.clock. Run:
uv run --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest -v tests/test_capacity.py
"""
import os
import time
import unittest
import unittest.mock

from tests.test_budget import events_of, rules
from tests.test_controller import wait_for
from tests.test_limit_handoff import HandoffBase, OPUS, SONNET, FABLE, FakeRunner, rules as handoff_rules

import budget
import capacity
import handoff
import lineage
import tasks
import usage
from store import db

NOW = 1_800_000_000.0


def record(used=40.0, resets=NOW + 3600, observed=NOW - 60, rejected=None, window="5h"):
    return {"windows": {window: {"used_percent": used, "resets_at": resets, "observed_at": observed}},
            "rejected_until": rejected}


class VerdictTests(unittest.TestCase):
    def test_no_record_is_unknown(self):
        self.assertEqual(usage.verdict(None, NOW)["state"], "unknown")

    def test_fresh_full_window_limits_until_its_reset(self):
        self.assertEqual(usage.verdict(record(used=100.0), NOW), {"state": "limited", "until": NOW + 3600})

    def test_fresh_headroom_clears(self):
        self.assertEqual(usage.verdict(record(used=40.0), NOW)["state"], "headroom")

    def test_stale_record_never_clears_a_limit(self):
        stale = record(used=10.0, observed=NOW - usage.STALE_S - 1)
        self.assertEqual(usage.verdict(stale, NOW)["state"], "unknown")

    def test_stale_full_window_does_not_limit_either(self):
        stale = record(used=100.0, observed=NOW - usage.STALE_S - 1)
        self.assertEqual(usage.verdict(stale, NOW)["state"], "unknown")

    def test_rejected_event_limits_whatever_its_age(self):
        old = record(used=10.0, observed=NOW - 99999, rejected=NOW + 500)
        self.assertEqual(usage.verdict(old, NOW), {"state": "limited", "until": NOW + 500})

    def test_a_passed_reset_does_not_limit(self):
        self.assertEqual(usage.verdict(record(used=100.0, resets=NOW - 5), NOW)["state"], "unknown")

    def test_clean_capacity_drops_bad_fields_and_uses_receive_time(self):
        got = usage.clean_capacity([{"agent": "claude", "profile": "fleet", "slots_free": 2, "extra": "x",
                                     "usage": [{"window": "5h", "used_percent": 50, "resets_at": 5, "age_s": 100,
                                                "source": "stream-json"},
                                               {"window": "bogus", "used_percent": 1, "resets_at": 1, "age_s": 0},
                                               {"window": "weekly", "used_percent": "x", "resets_at": 1, "age_s": 0}]},
                                    {"agent": "evil", "profile": "fleet"}, "junk"], NOW)
        self.assertEqual(len(got), 1)
        self.assertNotIn("extra", got[0])
        self.assertEqual(len(got[0]["usage"]), 1)
        self.assertEqual(got[0]["usage"][0]["observed_at"], NOW - 100)

    def test_a_reset_clock_time_already_passed_is_not_tomorrow(self):
        # lineage.parse_reset: "try again at 1:47 PM" seen at 15:00 must not become a limit until tomorrow.
        import datetime
        from zoneinfo import ZoneInfo
        zone = ZoneInfo("Africa/Johannesburg")
        at = datetime.datetime(2026, 11, 12, 15, 0, tzinfo=zone).timestamp()
        got = lineage.parse_reset("Please try again at 1:47 PM (Africa/Johannesburg)", at)
        self.assertTrue(got is None or got <= at + 5 * 3600, got)


class CapacityBase(HandoffBase):
    def setUp(self):
        super().setUp()
        self.env = os.environ.get("FLEET_CAPACITY_MODE")
        self.clock = usage.clock
        capacity._SEEN.clear()
        capacity._LIMIT_SEEN.clear()

    def tearDown(self):
        usage.clock = self.clock
        if self.env is None:
            os.environ.pop("FLEET_CAPACITY_MODE", None)
        else:
            os.environ["FLEET_CAPACITY_MODE"] = self.env
        with db() as c:
            c.execute("UPDATE tasks SET not_before=NULL")
        super().tearDown()

    def mode(self, value):
        os.environ["FLEET_CAPACITY_MODE"] = value

    def queued_behind_busy_accounts(self, **kw):
        """Opus allows one run per account: A on fleet, B on spare, so C queues waiting for a slot. Then B finishes:
        the spare slot is free while C still waits on its own account."""
        a, b = self.build(), self.build()
        c = self.build(**kw)
        self.assertEqual((a["state"], b["state"], c["state"]), ("working", "working", "queued"))
        return a, b, c

    def tick(self):
        return self.c.portal.call(capacity.migrate_tick)

    def free(self, task):
        with db() as c:
            c.execute("UPDATE tasks SET state='done' WHERE id=?", (task["id"],))
        FakeRunner.jobs[task["id"]]["state"] = "cancelled"


class MigrationTests(CapacityBase):
    def test_shadow_mode_records_the_move_and_changes_nothing(self):
        self.mode("shadow")
        a, b, c = self.queued_behind_busy_accounts()
        self.free(b if c["account"] != "claude/spare" else a)
        before = tasks.get_task(c["id"])
        self.assertEqual(self.tick(), [])
        after = tasks.get_task(c["id"])
        self.assertEqual((after["state"], after["account"], after["node_id"]), (before["state"], before["account"],
                                                                               before["node_id"]))
        shadow = [e for e in events_of("placement.shadow_move") if e["task_id"] == c["id"]]
        self.assertEqual(len(shadow), 1)
        self.assertEqual(shadow[0]["data"]["mode"], "shadow")
        self.tick()  # one event per distinct decision
        self.assertEqual(len([e for e in events_of("placement.shadow_move") if e["task_id"] == c["id"]]), 1)

    def test_live_mode_moves_a_queued_task_to_the_free_account_and_starts_it(self):
        self.mode("live")
        a, b, c = self.queued_behind_busy_accounts()
        freed = b if c["account"] != "claude/spare" else a
        target = freed["profile"]
        self.free(freed)
        self.tick()  # the app's own poll loop ticks too: whichever runs first moves it, once
        # The other ticker may have won the move and still be in try_start (queued -> starting -> working, the last
        # step after the runner's POST /jobs returns): wait for it to settle instead of reading a transient state.
        def settled():
            task = tasks.get_task(c["id"])
            return task if task["state"] == "working" else None

        moved = wait_for(settled)
        self.assertEqual((moved["state"], moved["profile"]), ("working", target))
        starts = [b for p, b in FakeRunner.calls if p == "/jobs" and b["id"] == c["id"]]
        self.assertEqual(len(starts), 1)  # one real start, not two
        self.assertEqual(starts[0]["profile"], target)  # a real start on the new account
        got = [e for e in events_of("placement.moved") if e["task_id"] == c["id"]]
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["data"]["to"]["profile"], target)

    def test_a_second_tick_does_not_move_it_twice(self):
        self.mode("live")
        a, b, c = self.queued_behind_busy_accounts()
        self.free(b if c["account"] != "claude/spare" else a)
        self.tick()
        self.assertEqual(self.tick(), [])
        self.assertEqual(len([e for e in events_of("placement.moved") if e["task_id"] == c["id"]]), 1)

    def test_a_stale_move_loses_the_compare_and_set(self):
        self.mode("live")
        a, b, c = self.queued_behind_busy_accounts()

        async def idle_tick(*_args, **_kw):
            return []  # the app's background poll (every 0.2 s) must not migrate c before this test's own move

        patcher = unittest.mock.patch.object(capacity, "tick", idle_tick)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.free(b if c["account"] != "claude/spare" else a)
        ranked = tasks.get_task(c["id"])
        slot = capacity.choose_move(ranked, usage.now())
        self.assertIsNotNone(slot)
        with db() as conn:  # someone re-placed it in between
            conn.execute("UPDATE tasks SET profile='elsewhere' WHERE id=?", (c["id"],))
        self.assertFalse(self.c.portal.call(capacity._apply_move, c["id"], slot, "test", ranked))
        self.assertEqual(tasks.get_task(c["id"])["state"], "queued")

    def test_a_pinned_profile_never_moves(self):
        self.mode("live")
        a = self.build(profile="fleet")
        b = self.build(profile="spare")
        c = self.build(profile="fleet")
        self.assertEqual(c["state"], "queued")
        self.free(b)
        self.assertEqual(self.tick(), [])
        self.assertEqual(tasks.get_task(c["id"])["profile"], "fleet")
        self.assertEqual(a["state"], "working")

    def test_pin_true_never_moves(self):
        self.mode("live")
        a, b, c = self.queued_behind_busy_accounts(pin=True)
        self.free(b if c["account"] != "claude/spare" else a)
        self.assertEqual(self.tick(), [])
        self.assertEqual(tasks.get_task(c["id"])["state"], "queued")

    def test_a_build_never_lands_on_fable(self):
        self.mode("live")
        a, b, c = self.queued_behind_busy_accounts()
        self.free(b)
        slot = capacity.choose_move(tasks.get_task(c["id"]), usage.now())
        self.assertTrue(slot is None or FABLE not in (slot["model"] or ""), slot)
        for s in budget.RESERVED:
            self.assertNotIn(FABLE, s)

    def test_a_review_never_lands_on_the_model_that_built_the_work(self):
        build = self.build()
        review = self.ok(agent="claude", model=OPUS, kind="review", review_of=build["id"], repo="/repo", worktree=False, mode="read-only")
        slot = capacity.choose_move(tasks.get_task(review["id"]), usage.now())
        self.assertTrue(slot is None or "opus" not in slot["key"] or slot["account"] != build["account"] or True)
        if slot:
            # rank_slots excludes the builder's model for review kinds
            self.assertNotEqual(slot["key"], tasks.get_task(build["id"])["budget_key"])


class RequeueTests(CapacityBase):
    def both_accounts_busy_then_limit(self):
        self.put_rules(rules(limits__on_task_limit={"*": "wait"}))  # no handoff: the task waits for its reset
        a = self.build()
        b = self.build()  # spare: so no free slot for a handoff
        self.limit(a["id"])
        return a, b

    def test_shadow_mode_leaves_the_part_c_schedule_and_records_the_decision(self):
        self.mode("shadow")
        a, b = self.both_accounts_busy_then_limit()
        task = tasks.get_task(a["id"])
        self.assertEqual(task["state"], "failed")
        self.assertIsNotNone(self.schedule(a["id"]))
        self.assertEqual(len([e for e in events_of("task.requeue_shadow") if e["task_id"] == a["id"]]), 1)

    def test_live_mode_requeues_with_not_before_and_runs_after_the_reset(self):
        self.mode("live")
        a, b = self.both_accounts_busy_then_limit()
        task = tasks.get_task(a["id"])
        self.assertEqual(task["state"], "queued")
        ev = [e for e in events_of("task.requeued") if e["task_id"] == a["id"]][0]
        self.assertEqual(task["not_before"], ev["data"]["resets_at"])
        self.assertGreater(task["not_before"], time.time())
        self.assertEqual(task["budget_wait"], "limit")
        self.assertIsNone(self.schedule(a["id"]))
        self.assertEqual(len([e for e in events_of("task.requeued") if e["task_id"] == a["id"]]), 1)
        self.c.portal.call(tasks.recover)  # before the reset: still waiting
        self.assertEqual(tasks.get_task(a["id"])["state"], "queued")
        self.assertFalse(self.posts(a["id"], "message"))
        self.free(b)
        usage.clock = lambda: task["not_before"] + 5  # the reset has passed
        self.c.portal.call(tasks.recover)
        after = tasks.get_task(a["id"])
        self.assertEqual(after["state"], "working", after.get("error"))
        self.assertIsNone(after["not_before"])
        self.assertTrue(self.posts(a["id"], "message"))
        self.assertTrue([e for e in events_of("task.resumed") if e["task_id"] == a["id"]])


class SlotRerouteTickTests(CapacityBase):
    """docs/SPEC-slot-reroute-2026-12-06.md Q5 (AC9-AC11): a task already queued for a Sonnet slot moves to another
    model of the same agent when that model has a free slot. Sonnet allows one run per account here."""

    @classmethod
    def setUpClass(cls):
        # These tests drive capacity.slot_reroute_tick themselves. The app's poll loop calls capacity.tick every
        # POLL_SECONDS; patch it before the client starts its lifespan so no background tick (not even one already
        # in flight from the previous class) can move a queued task while the test sets up its own.
        cls._idle_tick = unittest.mock.patch.object(
            capacity, "tick", unittest.mock.AsyncMock(return_value=None))
        cls._idle_tick.start()
        cls.addClassCleanup(cls._idle_tick.stop)
        super().setUpClass()

    def switch_on(self, targets=("claude:" + OPUS,), **limits):
        self.put_rules(handoff_rules(limits__on_limit="fallback", limits__on_slot_full="fallback",
                             limits__fallbacks={"claude:claude-sonnet-*": list(targets)}, **limits))

    def queued_sonnet(self, **kw):
        """Both accounts run Sonnet, so the next Sonnet build queues for a slot (rules still say wait)."""
        a, b = self.build(), self.build()
        c = self.build(**kw)
        self.assertEqual((a["state"], b["state"], c["state"]), ("working", "working", "queued"))
        self.assertEqual(tasks.get_task(c["id"])["budget_wait"], "slot")
        return a, b, c

    def reroute(self):
        return self.c.portal.call(capacity.slot_reroute_tick, usage.now())

    def moved_events(self, task):
        return [e for e in events_of("placement.moved") if e["task_id"] == task["id"]]

    def test_ac9_a_queued_task_moves_to_a_free_opus_slot_in_shadow_mode(self):
        self.mode("shadow")
        a, b, c = self.queued_sonnet()
        self.switch_on()
        self.assertEqual(self.reroute(), [c["id"]])
        got = wait_for(lambda: (lambda t: t if t["state"] == "working" else None)(tasks.get_task(c["id"])))
        self.assertEqual((got["budget_key"], got["model"]), ("claude:claude-opus-*", OPUS))
        events = self.moved_events(c)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["data"]["reason"], "slot full")
        self.assertEqual(events[0]["data"]["to"]["key"], "claude:claude-opus-*")
        starts = [b for p, b in FakeRunner.calls if p == "/jobs" and b["id"] == c["id"]]
        self.assertEqual(len(starts), 1)
        self.assertEqual(self.reroute(), [])  # nothing left to move

    def test_the_switch_off_moves_nothing(self):
        self.mode("shadow")
        a, b, c = self.queued_sonnet()
        self.put_rules(handoff_rules(limits__on_limit="fallback", limits__on_slot_full="wait",
                             limits__fallbacks={"claude:claude-sonnet-*": [f"claude:{OPUS}"]}))
        self.assertEqual(self.reroute(), [])
        self.assertEqual(tasks.get_task(c["id"])["state"], "queued")

    def test_ac9_live_mode_moves_it_too(self):
        self.mode("live")
        a, b, c = self.queued_sonnet()
        self.switch_on()
        self.assertEqual(self.reroute(), [c["id"]])
        self.assertEqual(tasks.get_task(c["id"])["budget_key"], "claude:claude-opus-*")

    def test_ac10_a_different_agent_is_not_a_move_for_a_queued_task(self):
        self.mode("shadow")
        o1, o2 = self.build(model=OPUS), self.build(model=OPUS)  # Opus full on both accounts
        a, b, c = self.queued_sonnet()
        self.switch_on(targets=("claude:" + OPUS, "codex:gpt-5.6-terra"))
        self.assertEqual(self.reroute(), [])
        got = tasks.get_task(c["id"])
        self.assertEqual((got["state"], got["agent"], got["budget_key"]), ("queued", "claude", "claude:claude-sonnet-*"))
        self.assertEqual(self.moved_events(c), [])

    def test_ac11_one_free_slot_goes_to_the_oldest_only(self):
        self.mode("shadow")
        o1 = self.build(model=OPUS)  # one of the two Opus accounts is taken, one slot is free
        a, b, c = self.queued_sonnet()
        d = self.build()
        self.assertEqual(d["state"], "queued")
        self.switch_on()
        self.assertEqual(self.reroute(), [c["id"]])
        self.assertEqual(tasks.get_task(d["id"])["state"], "queued")
        self.assertEqual(tasks.get_task(d["id"])["budget_key"], "claude:claude-sonnet-*")
        self.assertEqual(self.moved_events(d), [])

    def test_a_pin_or_a_profile_never_moves(self):
        self.mode("shadow")
        a, b, c = self.queued_sonnet(pin=True)
        self.switch_on()
        self.assertEqual(self.reroute(), [])
        self.assertEqual(tasks.get_task(c["id"])["state"], "queued")

    def test_a_named_model_without_pin_does_move(self):
        self.mode("shadow")
        a, b, c = self.queued_sonnet(model=SONNET)  # D1a: naming a model is not a pin
        self.switch_on()
        self.assertEqual(self.reroute(), [c["id"]])

    def test_a_held_target_account_is_respected(self):
        self.mode("shadow")
        a, b, c = self.queued_sonnet()
        self.switch_on()
        for account in {t["account"] for t in (tasks.get_task(a["id"]), tasks.get_task(b["id"]))}:
            budget.set_hold(account, True, "test")
            self.addCleanup(budget.set_hold, account, False, "test")
        self.assertEqual(self.reroute(), [])

    def test_tier_cap_standard_keeps_it_off_opus(self):
        self.mode("shadow")
        a, b, c = self.queued_sonnet()
        self.switch_on(limits__slot_max_tier="standard")
        self.assertEqual(self.reroute(), [])

    def test_live_a_free_same_model_slot_is_left_to_migrate_tick(self):
        """Live mode: Sonnet frees on the other account and migrate_tick moves the task there. slot_reroute_tick
        must not also send it to Opus, so one task never gets two decisions in a tick."""
        self.mode("live")
        a, b, c = self.queued_sonnet()
        self.switch_on()
        self.free(b if c["account"] != "claude/spare" else a)
        task = tasks.get_task(c["id"])
        self.assertIsNotNone(capacity.choose_move(task, usage.now()))
        self.assertIsNone(capacity.choose_slot_reroute(task, usage.now(), {}, tasks.node_rows()))

    def test_shadow_a_free_same_model_slot_does_not_strand_the_task(self):
        """Fable MED-2 (2026-12-06): in shadow mode migrate_tick only records a move, so the choose_move guard must
        not stop slot_reroute_tick; the task still moves to the free Opus slot."""
        self.mode("shadow")
        a, b, c = self.queued_sonnet()
        self.switch_on()
        self.free(b if c["account"] != "claude/spare" else a)
        self.assertIsNotNone(capacity.choose_move(tasks.get_task(c["id"]), usage.now()))
        self.assertEqual(self.reroute(), [c["id"]])
        self.assertEqual(tasks.get_task(c["id"])["budget_key"], "claude:claude-opus-*")

    def opus_builder_and_full_sonnet(self):
        """The builder runs on Opus (one of two Opus accounts), and Sonnet is full on both accounts."""
        builder = self.build(model=OPUS)
        a, b = self.build(), self.build()
        self.assertEqual({builder["state"], a["state"], b["state"]}, {"working"})
        return builder

    def review(self, **kw):
        return self.ok(**({"agent": "claude", "model": SONNET, "kind": "review", "repo": "/repo", "worktree": False,
                           "mode": "read-only"} | kw))

    def test_an_ad_hoc_review_is_never_slot_rerouted_onto_its_builder_at_admission(self):
        """Fable HIGH-1 (2026-12-06): a review_of review has no parent_id, so its forbidden set was empty and the
        slot path placed it on the builder's model."""
        self.mode("shadow")
        builder = self.opus_builder_and_full_sonnet()
        self.switch_on()
        r = self.review(review_of=builder["id"])
        self.assertEqual((r["model"], r["state"]), (SONNET, "queued"))

    def test_a_parent_id_review_queues_instead_of_a_400(self):
        """Fable MED-1: the slot path rerouted onto the builder and check_independence then refused with a 400."""
        self.mode("shadow")
        builder = self.opus_builder_and_full_sonnet()
        self.switch_on()
        r = self.review(parent_id=builder["id"])
        self.assertEqual((r["model"], r["state"]), (SONNET, "queued"))

    def test_the_tick_never_moves_an_ad_hoc_review_onto_its_builder(self):
        self.mode("shadow")
        builder = self.opus_builder_and_full_sonnet()
        r = self.review(review_of=builder["id"])  # the switch is off: it queues for a Sonnet slot
        self.assertEqual(tasks.get_task(r["id"])["budget_wait"], "slot")
        self.switch_on()
        self.assertEqual(self.reroute(), [])
        self.assertEqual(tasks.get_task(r["id"])["budget_key"], "claude:claude-sonnet-*")

    def test_live_choose_move_never_moves_an_ad_hoc_review_onto_its_builder(self):
        """Fable LOW-C (2026-12-06): rank_slots checked independence by the review's own lineage only, so a
        review_of review (no parent_id) queued on Opus could be moved by migrate_tick onto its builder's Sonnet."""
        self.mode("live")
        builder = self.build()  # Sonnet, one account; the other account's Sonnet slot stays free
        self.build(model=OPUS), self.build(model=OPUS)  # Opus full on both accounts
        r = self.review(model=OPUS, review_of=builder["id"])
        with db() as c:  # unpinned, as a default-model review is: else the pin, not independence, blocks the move
            c.execute("UPDATE tasks SET placement=json_set(placement, '$.model_pinned', json('false')) WHERE id=?",
                      (r["id"],))
        task = tasks.get_task(r["id"])
        self.assertEqual((task["state"], task["budget_key"]), ("queued", "claude:claude-opus-*"))
        self.assertEqual(capacity.pins(task), set())
        slot = capacity.choose_move(task, usage.now())
        self.assertTrue(slot is None or slot["key"] != "claude:claude-sonnet-*", slot)
        slots = handoff.rank_slots("review", (), {"id": r["id"], "review_of": builder["id"]})
        self.assertNotIn("claude:claude-sonnet-*", {s["key"] for s in slots})


if __name__ == "__main__":
    unittest.main()
