"""Part F round 2 (docs/SPEC-dashboard-truth.md 2.1, requirements 1-3): one state -> label -> tone matrix, used by
/api/tasks, /api/work and the Live chain stages. Fixture work items per spec section 5.
Run: uv run --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest -v tests/test_dashboard_display.py
"""
import json
import threading
import time
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from tests.test_controller import W, reset_limits, unmetered_claude_rules, wait_for
from tests.test_tasks_lineage import fresh_loop_state

import controller
import lineage
import task_admission
import task_nodes
import task_run
import task_state
import task_view
import tasks
from store import db

NOW = 1_800_000_000.0


def ds(merge_hint=None, **kw):
    base = {"id": "t-1", "state": "failed", "agent": "claude", "failure_reason": None, "resets_at": None,
            "resolution": None, "ended_at": NOW - 10}
    return lineage.display_status(base | kw, now=NOW, merge_hint=merge_hint)


class MatrixTests(unittest.TestCase):
    """The pure part of the matrix (rows 2-4, 8, 10-16)."""

    def test_settled_resolutions(self):
        self.assertEqual(ds(resolution={"kind": "done_elsewhere", "commit": "ec2ab20", "by": "me"}),
                         {"tone": "resolved", "label": "Done elsewhere · ec2ab20"})
        self.assertEqual(ds(resolution={"kind": "handed_off", "task_id": "t-new"}),
                         {"tone": "resolved", "label": "Handed off → t-new"})
        self.assertEqual(ds(resolution={"kind": "dismissed"}), {"tone": "muted", "label": "Dismissed"})
        self.assertEqual(ds(resolution={"kind": "resolved_by", "task_id": "t-2"}),
                         {"tone": "muted", "label": "Superseded by t-2"})

    def test_unsettled_rows(self):
        self.assertEqual(ds(state="blocked"), {"tone": "attention", "label": "Blocked: needs approval"})
        self.assertEqual(ds(state="awaiting_approval"), {"tone": "attention", "label": "Blocked: needs approval"})
        self.assertEqual(ds(failure_reason="limit", resets_at=NOW + 600)["tone"], "paused")
        self.assertEqual(ds(failure_reason="limit", resets_at=NOW - 600),
                         {"tone": "attention", "label": "Limit cleared: resume or hand off"})
        self.assertEqual(ds(state="interrupted"), {"tone": "attention", "label": "Interrupted"})
        self.assertEqual(ds(failure_reason="error"), {"tone": "attention", "label": "Failed: error"})
        self.assertEqual(ds(state="cancelled"), {"tone": "muted", "label": "Cancelled"})
        self.assertEqual(ds(state="review"), {"tone": "ok", "label": "Ready for review"})
        self.assertEqual(ds(state="done"), {"tone": "ok", "label": "Done"})
        self.assertEqual(ds(state="queued"), {"tone": "running", "label": "Queued"})


class CappedAndReviewLabels(unittest.TestCase):
    """Dashboard D2, D3b, D4c (pure part): AC 4, 10, 15."""

    def test_unresolved_capped_needs_a_decision(self):
        self.assertEqual(ds(state="capped"), {"tone": "attention", "label": "Capped, needs a decision"})

    def test_capped_handed_off_keeps_the_resolution_label(self):
        self.assertEqual(ds(state="capped", resolution={"kind": "handed_off", "task_id": "t-new"}),
                         {"tone": "resolved", "label": "Handed off → t-new"})

    def test_capped_accepted_as_partial(self):
        self.assertEqual(ds(state="capped", resolution={"kind": "accepted_partial", "reason": "ok"}),
                         {"tone": "resolved", "label": "Accepted as partial"})

    def test_accepted_partial_reads_the_same_on_a_done_task(self):
        self.assertEqual(ds(state="done", resolution={"kind": "accepted_partial"}),
                         {"tone": "resolved", "label": "Accepted as partial"})

    def test_start_refused_shows_the_runner_reason(self):
        self.assertEqual(ds(failure_reason="start_refused", error="could not start: path not allowed"),
                         {"tone": "attention", "label": "Could not start: path not allowed"})

    def test_start_refused_uses_the_first_line_and_at_most_80_characters(self):
        shown = ds(failure_reason="start_refused", error="Could not start: " + "x" * 200 + "\nsecond line")["label"]
        self.assertEqual(shown, "Could not start: " + "x" * 80)

    def test_start_refused_without_text_still_reads_could_not_start(self):
        self.assertEqual(ds(failure_reason="start_refused", error=None)["label"], "Could not start")

    def test_read_only_review_reads_review_finished(self):
        for kind in ("review", "re_review", "final_review", "security_review", "check"):
            with self.subTest(kind=kind):
                self.assertEqual(ds(state="review", kind=kind), {"tone": "resolved", "label": "Review finished"})

    def test_task_with_review_of_reads_review_finished(self):
        self.assertEqual(ds(state="review", kind="build", review_of="t-9"),
                         {"tone": "resolved", "label": "Review finished"})

    def test_build_with_unmerged_commits_is_ready_for_review(self):
        self.assertEqual(ds(state="review", kind="build"), {"tone": "ok", "label": "Ready for review"})

    def test_merged_unproven_hint(self):
        self.assertEqual(ds(state="review", kind="build", merge_hint="merged_unproven"),
                         {"tone": "attention", "label": "Merged? check"})

    def test_no_branch_hint(self):
        self.assertEqual(ds(state="review", kind="build", merge_hint="no_branch"),
                         {"tone": "attention", "label": "Branch gone: check"})

    def test_resolution_beats_the_hint(self):
        self.assertEqual(ds(state="review", kind="build", merge_hint="no_branch", resolution={"kind": "dismissed"}),
                         {"tone": "muted", "label": "Dismissed"})

    def test_read_only_kind_beats_the_hint(self):
        self.assertEqual(ds(state="review", kind="review", merge_hint="no_branch")["label"], "Review finished")

    def test_gate_failed_with_merged_branch(self):
        self.assertEqual(ds(failure_reason="gate_failed", merge_hint="merged"),
                         {"tone": "attention", "label": "Merged after failure: check"})

    def test_gate_failed_without_hint_stays_failed_gate(self):
        self.assertEqual(ds(failure_reason="gate_failed")["label"], "Failed: gate")

    def test_resolved_gate_failed_ignores_the_merged_hint(self):
        self.assertEqual(ds(failure_reason="gate_failed", merge_hint="merged", resolution={"kind": "dismissed"})["label"],
                         "Dismissed")

    def test_resolution_targets_treat_capped_like_failed(self):
        items = {"t-a": {"id": "t-a", "state": "capped", "link": "build", "parent_id": None, "resolution": None},
                 "t-b": {"id": "t-b", "state": "review", "link": "retry", "parent_id": "t-a", "resolution": None}}
        self.assertEqual(lineage.resolution_targets(items["t-b"], items), ["t-a"])


class DisplayBase(unittest.TestCase):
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
        base = {"id": f"t-dd{time.time_ns() % 10**9}{self.n}", "title": "Fixture", "agent": "claude", "model": None,
                "prompt": "p", "mode": "auto-edit", "node_id": "master", "state": "failed", "failure_reason": "error",
                "created_at": now + self.n * 0.01, "updated_at": now, "ended_at": now, "exit_code": 1}
        base |= {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in kw.items()}
        with db() as c:
            c.execute(f"INSERT INTO tasks ({','.join(base)}) VALUES ({','.join('?' * len(base))})", tuple(base.values()))
        return base["id"]

    def api_task(self, tid):
        return self.c.get(f"/api/tasks/{tid}").json()["display"]

    def list_task(self, tid):
        return next(t for t in self.c.get("/api/tasks?limit=500").json() if t["id"] == tid)["display"]

    def work(self, root):
        item = next(i for i in self.c.get("/api/work?limit=500").json() if i["root_id"] == root)
        return item, {a["id"]: a["display"] for a in item["attempts"]}

    def stages(self, root):
        chain = next(c for c in self.c.get("/api/live").json()["chains"] if c.get("root_id") == root)
        return chain["stages"]

    def same_everywhere(self, tid, root, label, tone):
        want = {"tone": tone, "label": label}
        self.assertEqual(self.api_task(tid), want)
        self.assertEqual(self.list_task(tid), want)
        self.assertEqual(self.work(root)[1][tid], want)
        stage = next(s for s in self.stages(root) if s.get("task_id") == tid)
        self.assertEqual(stage["display"], want)


class FixtureWorkItems(DisplayBase):
    def test_done_elsewhere(self):
        t = self.put(resolution={"kind": "done_elsewhere", "commit": "ec2ab20", "by": "Sonnet"})
        self.same_everywhere(t, t, "Done elsewhere · ec2ab20", "resolved")

    def test_handed_off(self):
        t = self.put(resolution={"kind": "handed_off", "task_id": "t-next", "agent": "claude"})
        self.same_everywhere(t, t, "Handed off → t-next", "resolved")

    def test_dismissed(self):
        t = self.put(resolution={"kind": "dismissed"})
        self.same_everywhere(t, t, "Dismissed", "muted")

    def test_merged_with_failed_attempts_is_never_failed_or_red(self):
        root = self.put(outcome={"kind": "merged", "commit": "ec2ab20", "at": time.time()}, state="done",
                        failure_reason=None, exit_code=0)
        gate = self.put(parent_id=root, link="fix", failure_reason="gate_failed")
        good = self.put(parent_id=root, link="review", state="review", failure_reason=None, exit_code=0)
        want = {"tone": "ok", "label": "Merged · ec2ab20"}
        self.assertEqual(self.api_task(gate), want)
        self.assertEqual(self.work(root)[1][gate], want)
        self.assertEqual(self.work(root)[0]["display"], want)
        # row 1 wins for every state: a finished attempt of a merged item reads Merged too, on every surface
        self.assertEqual(self.api_task(good), want)
        self.assertEqual(self.list_task(good), want)
        self.assertEqual(self.work(root)[1][good], want)

    def test_superseded_by_later_success_without_a_stored_resolution(self):
        root = self.put(link="build", state="failed")
        later = self.put(parent_id=root, link="retry", state="review", failure_reason=None, exit_code=0)
        self.same_everywhere(root, root, f"Superseded by {later}", "muted")

    def test_failed_attempt_with_retry_child_still_running_reads_retried(self):
        root = self.put()
        child = self.put(parent_id=root, link="retry", state="working", failure_reason=None, exit_code=None)
        self.same_everywhere(root, root, f"Retried as {child}", "resolved")

    def test_auto_approved_first_run_is_not_blocked(self):
        """The resume event stores how the earlier run ended; an auto-approved denial is not 'Blocked'."""
        t = self.put(state="working", failure_reason=None, exit_code=None, runs=2)
        with db() as c:
            c.execute("INSERT INTO events (ts,task_id,type,data) VALUES (?,?,?,?)",
                      (time.time() + 5, t, "task.resumed", json.dumps(
                          {"run": 2, "from": "blocked", "failure_reason": "denied", "auto_approved": True,
                           "display": {"tone": "attention", "label": "Blocked: needs approval"}})))
        first = self.work(t)[0]["attempts"][0]
        self.assertEqual(first["display"], {"tone": "muted", "label": "Auto-approved and resumed"})

    def test_blocked_now_is_blocked(self):
        t = self.put(state="blocked", failure_reason="denied")
        self.same_everywhere(t, t, "Blocked: needs approval", "attention")

    def test_cancelled_chain_reads_cancelled_not_failed(self):
        root = self.put(state="cancelled", failure_reason="cancelled")
        self.same_everywhere(root, root, "Cancelled", "muted")

    def test_interrupted_until_settled(self):
        t = self.put(state="interrupted", failure_reason="interrupted")
        self.same_everywhere(t, t, "Interrupted", "attention")
        with db() as c:
            c.execute("UPDATE tasks SET resolution=? WHERE id=?", (json.dumps({"kind": "dismissed"}), t))
        self.same_everywhere(t, t, "Dismissed", "muted")

    def test_limited_and_requeued(self):
        """A limit-paused attempt that was requeued shows the retry, in every vocabulary."""
        root = self.put(failure_reason="limit", resets_at=time.time() + 3600)
        child = self.put(parent_id=root, link="retry", state="queued", failure_reason=None, exit_code=None)
        self.same_everywhere(root, root, f"Retried as {child}", "resolved")

    def test_hidden_keeps_its_label(self):
        t = self.put(resolution={"kind": "dismissed"}, hidden=1)
        self.assertEqual(self.api_task(t), {"tone": "muted", "label": "Dismissed"})
        self.assertEqual(self.list_task(t), {"tone": "muted", "label": "Dismissed"})

    def test_unresolved_capped_reads_needs_a_decision_everywhere(self):
        t = self.put(state="capped", failure_reason=None, exit_code=0)
        self.same_everywhere(t, t, "Capped, needs a decision", "attention")

    def test_capped_with_a_retry_child_reads_retried(self):
        root = self.put(state="capped", failure_reason=None, exit_code=0)
        child = self.put(parent_id=root, link="retry", state="working", failure_reason=None, exit_code=None)
        self.same_everywhere(root, root, f"Retried as {child}", "resolved")

    def test_capped_with_a_later_success_reads_superseded(self):
        root = self.put(state="capped", failure_reason=None, exit_code=0, link="build")
        later = self.put(parent_id=root, link="retry", state="review", failure_reason=None, exit_code=0)
        self.same_everywhere(root, root, f"Superseded by {later}", "muted")

    def test_list_row_carries_superseded_by(self):
        root = self.put(state="capped", failure_reason=None, exit_code=0, link="build")
        later = self.put(parent_id=root, link="retry", state="review", failure_reason=None, exit_code=0)
        lone = self.put(state="capped", failure_reason=None, exit_code=0)
        rows = {r["id"]: r for r in self.c.get("/api/tasks", headers=W).json()}
        self.assertEqual(rows[root]["superseded_by"], later)
        self.assertIsNone(rows[lone]["superseded_by"])

    def test_resolve_on_a_capped_task_is_200(self):
        t = self.put(state="capped", failure_reason=None, exit_code=0)
        r = self.c.post(f"/api/tasks/{t}/resolve", json={"kind": "dismissed"}, headers=W)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(task_state.get_task(t)["resolution"]["kind"], "dismissed")

    def test_outcome_merged_on_a_capped_root_moves_it_to_done(self):
        t = self.put(state="capped", failure_reason=None, exit_code=0)
        r = self.c.post(f"/api/tasks/{t}/outcome", json={"kind": "merged", "commit": "ec2ab20"}, headers=W)
        self.assertEqual((r.status_code, r.json()["state"]), (200, "done"))

    def test_start_refused_row_reads_could_not_start(self):
        t = self.put(failure_reason="start_refused", error="could not start: path not allowed")
        self.same_everywhere(t, t, "Could not start: path not allowed", "attention")

    def test_review_kind_in_review_reads_review_finished_on_every_surface(self):
        t = self.put(state="review", kind="review", failure_reason=None, exit_code=0)
        self.same_everywhere(t, t, "Review finished", "resolved")

    def test_task_with_review_of_reads_review_finished_through_the_work_view(self):
        root = self.put(state="review", kind="build", failure_reason=None, exit_code=0)
        rev = self.put(parent_id=root, link="review", state="review", kind="build", review_of=root,
                       failure_reason=None, exit_code=0)
        self.assertEqual(self.work(root)[1][rev], {"tone": "resolved", "label": "Review finished"})

    def test_build_in_review_reads_ready_for_review(self):
        t = self.put(state="review", kind="build", failure_reason=None, exit_code=0)
        self.same_everywhere(t, t, "Ready for review", "ok")

    def test_merge_hint_is_on_the_row_and_changes_the_label(self):
        t = self.put(state="review", kind="build", failure_reason=None, exit_code=0)
        lineage.MERGE_HINTS = {t: "merged_unproven"}
        try:
            self.assertEqual(self.c.get(f"/api/tasks/{t}").json()["merge_hint"], "merged_unproven")
            self.assertEqual(self.api_task(t), {"tone": "attention", "label": "Merged? check"})
            self.assertEqual(self.work(t)[1][t], {"tone": "attention", "label": "Merged? check"})
        finally:
            lineage.MERGE_HINTS = {}

    def test_row_without_a_hint_has_no_merge_hint_key(self):
        t = self.put(state="review", kind="build", failure_reason=None, exit_code=0)
        self.assertNotIn("merge_hint", self.c.get(f"/api/tasks/{t}").json())

    def test_gate_failed_task_with_merged_hint(self):
        t = self.put(failure_reason="gate_failed")
        lineage.MERGE_HINTS = {t: "merged"}
        try:
            self.assertEqual(self.c.get(f"/api/tasks/{t}").json()["merge_hint"], "merged")
            self.same_everywhere(t, t, "Merged after failure: check", "attention")
        finally:
            lineage.MERGE_HINTS = {}

    def test_review_task_with_a_resolution_keeps_it_whatever_the_hint(self):
        t = self.put(state="review", kind="build", failure_reason=None, exit_code=0, resolution={"kind": "dismissed"})
        lineage.MERGE_HINTS = {t: "no_branch"}
        try:
            self.assertEqual(self.api_task(t), {"tone": "muted", "label": "Dismissed"})
        finally:
            lineage.MERGE_HINTS = {}

    def test_live_stage_label_comes_from_display_not_state(self):
        root = self.put(state="done", failure_reason=None, exit_code=0)
        stage = self.stages(root)[0]
        self.assertEqual(stage["display"], {"tone": "ok", "label": "Done"})

    def test_merged_item_stage_reads_merged(self):
        root = self.put(outcome={"kind": "merged", "commit": "ec2ab20", "at": time.time()}, state="done",
                        failure_reason=None, exit_code=0)
        self.assertEqual(self.stages(root)[0]["display"], {"tone": "ok", "label": "Merged · ec2ab20"})

    def resumed_event(self, task, **data):
        with db() as c:
            c.execute("INSERT INTO events (ts,task_id,type,data) VALUES (?,?,?,?)",
                      (time.time() + 5, task, "task.resumed", json.dumps(data)))

    def first_run(self, root, task):
        item = self.work(root)[0]
        return [a for a in item["attempts"] if a["id"] == task][0]["display"]

    def test_earlier_run_of_a_limit_paused_task_is_not_paused_once_resumed(self):
        t = self.put(state="review", failure_reason=None, exit_code=0, runs=2)
        self.resumed_event(t, run=2, **{"from": "failed"}, failure_reason="limit",
                           display={"tone": "paused", "label": "Paused: limit, resets 7:30 PM"})
        self.assertEqual(self.first_run(t, t), {"tone": "muted", "label": "Resumed"})

    def test_earlier_run_blocked_then_approved_reads_approved_and_resumed(self):
        t = self.put(state="working", failure_reason=None, exit_code=None, runs=2)
        self.resumed_event(t, run=2, **{"from": "blocked"}, failure_reason="denied",
                           display={"tone": "attention", "label": "Blocked: needs approval"})
        self.assertEqual(self.first_run(t, t), {"tone": "muted", "label": "Approved and resumed"})

    def test_only_the_last_run_of_a_task_is_current(self):
        """A task resumed twice from blocked and now in review: three entries, only the last is the current run."""
        t = self.put(state="review", failure_reason=None, exit_code=0, runs=3)
        for number in (2, 3):
            self.resumed_event(t, run=number, **{"from": "blocked"}, failure_reason="denied")
        attempts = [a for a in self.work(t)[0]["attempts"] if a["id"] == t]
        self.assertEqual([a["run"] for a in attempts], [1, 2, 3])
        self.assertEqual([a["state"] for a in attempts], ["blocked", "blocked", "review"])
        self.assertEqual([a["current"] for a in attempts], [False, False, True])

    def test_a_task_with_one_run_is_current(self):
        t = self.put(state="blocked", failure_reason="denied")
        self.assertEqual([a["current"] for a in self.work(t)[0]["attempts"]], [True])

    def test_earlier_run_in_a_merged_item_reads_merged(self):
        root = self.put(outcome={"kind": "merged", "commit": "ec2ab20", "at": time.time()}, state="done",
                        failure_reason=None, exit_code=0)
        child = self.put(parent_id=root, link="fix", state="review", failure_reason=None, exit_code=0, runs=2)
        self.resumed_event(child, run=2, **{"from": "failed"}, failure_reason="error",
                           display={"tone": "attention", "label": "Failed: error"})
        self.assertEqual(self.first_run(root, child), {"tone": "ok", "label": "Merged · ec2ab20"})

    def test_starting_reads_starting(self):
        # The controller's recovery poll starts any queued/starting row it finds; keep this fixture mid-start so
        # the reads below see the state under test, not 'Working' because a poll round won the race.
        with patch.object(task_run, "start", new=AsyncMock()):
            t = self.put(state="starting", failure_reason=None, exit_code=None)
            self.same_everywhere(t, t, "Starting", "running")

    def test_cancelled_pipeline_strip_is_not_red(self):
        import live
        strip = live.pipeline_strip({"state": "cancelled", "history": [{"state": "building"}, {"state": "cancelled"}]})
        self.assertEqual(strip[-1]["display"], {"tone": "muted", "label": "Cancelled"})
        self.assertNotEqual(strip[-1]["state"], "failed")
        failed = live.pipeline_strip({"state": "failed", "history": [{"state": "building"}, {"state": "failed"}]})
        self.assertEqual(failed[-1]["display"]["tone"], "attention")


class BatchTests(DisplayBase):
    def test_query_count_does_not_grow_with_rows(self):
        # The controller's background loops share this process and query through the same modules while a
        # measurement is running (e.g. a poll round's singular SELECT). Count only the measuring thread's
        # statements: the measurement is list_tasks' own work, not whatever a poll tick happens to run beside it.
        owner = threading.get_ident()

        def queries(n):
            ids = [self.put() for _ in range(n)]
            count = {"n": 0}
            real = tasks.db

            class Counting:
                def __init__(self):
                    self.cm = real()

                def __enter__(self):
                    conn = self.cm.__enter__()

                    def trace(sql):
                        if threading.get_ident() == owner:
                            count["n"] += 1

                    conn.set_trace_callback(trace)
                    return conn

                def __exit__(self, *a):
                    return self.cm.__exit__(*a)

            mods = (tasks, task_state, task_nodes, task_view, task_run, task_admission)  # each binds db itself now
            for m in mods:
                m.db = Counting
            try:
                got = tasks.list_tasks(limit=2000)
            finally:
                for m in mods:
                    m.db = real
            self.assertTrue(set(ids) <= {t["id"] for t in got})
            return count["n"]

        queries(1)  # warm-up: first calls initialise lazily
        small = queries(5)
        large = queries(60)
        self.assertEqual(small, large, (small, large))


if __name__ == "__main__":
    unittest.main()
