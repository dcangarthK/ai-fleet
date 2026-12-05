"""Plan 2.4: merged review tasks close themselves; unmerged and missing branches are untouched.
Run: uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_merge_close.py
"""
import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "master" / "controller"))
from tests.test_controller import TMP  # noqa: E402,F401
from tests.test_cleanup_safety import git, make_repo  # noqa: E402

import handoff  # noqa: E402
import lineage  # noqa: E402
import merge_close  # noqa: E402
import tasks  # noqa: E402
import task_nodes  # noqa: E402
import task_state  # noqa: E402
from store import db, init_db  # noqa: E402

init_db()


class MergeClose(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(os.path.realpath(self.tmp.name)) / "repo"
        make_repo(self.repo)
        self.saved = (tasks.get_task, tasks.node_of, tasks.runner_call, tasks.emit, tasks.transition,
                      merge_close.emit, handoff.pipeline_owned)
        self.task = {"state": "review", "title": "t", "repo": str(self.repo), "branch": "fleet/t-3"}
        self.events, self.calls = [], []
        tasks.get_task = task_state.get_task = lambda _id: self.task  # merge_close reads the facade, cleanup the definer

        def transition(task, allowed, new, **k):
            if task["state"] not in allowed:
                return False
            task["state"] = new
            return True

        async def fake_call(node, method, path, *a, **k):
            self.calls.append(path)
            return {"id": "t-3"}
        tasks.transition = task_state.transition = transition
        task_nodes.node_of = lambda t: {}
        task_nodes.runner_call = fake_call
        tasks.emit = lambda *a, **k: None
        merge_close.emit = lambda tid, kind, data: self.events.append((tid, kind, data))
        handoff.pipeline_owned = lambda _id: False
        tasks._locks.clear()

    def tearDown(self):
        (tasks.get_task, tasks.node_of, tasks.runner_call, tasks.emit, tasks.transition,
         merge_close.emit, handoff.pipeline_owned) = self.saved
        task_state.get_task, task_state.transition = tasks.get_task, tasks.transition
        self.tmp.cleanup()

    def exists(self):
        return git(self.repo, "rev-parse", "--verify", "-q", "fleet/t-3").returncode == 0

    def merged_with_work(self):
        git(self.repo, "checkout", "-q", "-b", "fleet/t-3")
        git(self.repo, "commit", "--allow-empty", "-q", "-m", "work")
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "merge", "-q", "--ff-only", "fleet/t-3")

    def test_no_repo_review_task_is_skipped_without_event(self):
        for repo in (None, "/nonexistent/dir"):
            self.task["repo"] = repo
            self.assertFalse(asyncio.run(merge_close.close_if_merged("t-3")))
            self.assertEqual(self.task["state"], "review")
        self.assertEqual(self.events, [])

    def test_repeated_failure_emits_one_event(self):
        merge_close._failed_seen.discard("t-3")
        for _ in range(3):
            merge_close._failed("t-3", self.task, "check", RuntimeError("x"))
        self.assertEqual([e[1] for e in self.events], ["task.auto_close_failed"])

    def test_merged_closed_and_cleaned(self):
        self.merged_with_work()
        self.assertTrue(asyncio.run(merge_close.close_if_merged("t-3")))
        self.assertEqual(self.task["state"], "done")
        self.assertIn("/jobs/t-3/cleanup", self.calls)
        self.assertFalse(self.exists())
        self.assertEqual([e[1] for e in self.events], ["task.auto_closed"])

    def test_unmerged_untouched(self):
        git(self.repo, "checkout", "-q", "-b", "fleet/t-3")
        git(self.repo, "commit", "--allow-empty", "-q", "-m", "work")
        git(self.repo, "checkout", "-q", "main")
        self.assertFalse(asyncio.run(merge_close.close_if_merged("t-3")))
        self.assertEqual(self.task["state"], "review")
        self.assertEqual(self.calls, [])
        self.assertTrue(self.exists())
        self.assertEqual(self.events, [])

    def test_missing_branch_untouched(self):
        self.assertFalse(asyncio.run(merge_close.close_if_merged("t-3")))
        self.assertEqual(self.task["state"], "review")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.events, [])

    def test_branch_without_own_commits_not_closed(self):
        git(self.repo, "branch", "fleet/t-3")  # tip == fork point: trivially an ancestor of main
        self.assertFalse(asyncio.run(merge_close.close_if_merged("t-3")))
        self.assertEqual(self.task["state"], "review")
        self.assertEqual(self.calls, [])
        self.assertTrue(self.exists())

    def test_read_only_kinds_not_closed(self):
        self.merged_with_work()
        for kind in ("review", "re_review", "final_review", "security_review", "check"):
            self.task["kind"] = kind
            self.assertFalse(asyncio.run(merge_close.close_if_merged("t-3")), kind)
        self.task.update(kind="build", review_of="t-1")
        self.assertFalse(asyncio.run(merge_close.close_if_merged("t-3")))
        self.assertEqual(self.task["state"], "review")
        self.assertEqual(self.calls, [])

    def test_state_rechecked_under_lock(self):
        self.merged_with_work()
        real = tasks._branch_merged

        def moved(repo, branch):  # the task leaves review while git is running
            self.task["state"] = "working"
            return real(repo, branch)
        tasks._branch_merged = moved
        try:
            self.assertFalse(asyncio.run(merge_close.close_if_merged("t-3")))
        finally:
            tasks._branch_merged = real
        self.assertEqual(self.task["state"], "working")
        self.assertEqual(self.calls, [])

    def test_pipeline_owner_rechecked_under_lock(self):
        self.merged_with_work()
        answers = iter([False, True])
        handoff.pipeline_owned = lambda _id: next(answers)
        self.assertFalse(asyncio.run(merge_close.close_if_merged("t-3")))
        self.assertEqual(self.task["state"], "review")

    def test_cleanup_failure_emits_event(self):
        self.merged_with_work()

        async def boom(*a, **k):
            raise RuntimeError("runner down")
        task_nodes.runner_call = boom
        self.assertTrue(asyncio.run(merge_close.close_if_merged("t-3")))
        self.assertEqual(self.task["state"], "done")
        self.assertEqual([e[1] for e in self.events], ["task.auto_close_failed"])
        self.assertEqual(self.events[0][2]["stage"], "cleanup")

    def test_cleanup_never_deletes_main(self):
        self.task.update(state="done", branch="main")
        out = asyncio.run(tasks.cleanup("t-3"))
        self.assertTrue(out["branch_kept"])
        self.assertEqual(git(self.repo, "rev-parse", "--verify", "-q", "main").returncode, 0)

    def test_non_review_and_protected_skipped(self):
        self.merged_with_work()
        self.task["state"] = "failed"
        self.assertFalse(asyncio.run(merge_close.close_if_merged("t-3")))
        self.task.update(state="review", branch="main")
        self.assertFalse(asyncio.run(merge_close.close_if_merged("t-3")))
        self.assertEqual(self.calls, [])


def add_task(task_id, repo, state="review", parent_id=None, kind="build", **extra):
    row = {"id": task_id, "parent_id": parent_id, "title": task_id, "agent": "claude", "mode": "auto-edit",
           "repo": repo, "worktree": 1, "node_id": "master", "state": state, "kind": kind, "created_at": 1.0,
           "updated_at": 1.0, "runs": 1, "policy": "{}", "instructions": "", **extra}
    marks = ", ".join("?" * len(row))
    with db() as c:
        c.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        c.execute("INSERT INTO tasks (" + ", ".join(row) + ") VALUES (" + marks + ")", tuple(row.values()))


def merge_branch(repo, task_id, subject=None, delete=True):
    """Work on fleet/<id>, merge it into main with a merge commit, optionally delete the branch. Returns the merge sha."""
    git(repo, "checkout", "-q", "-b", "fleet/" + task_id)
    git(repo, "commit", "--allow-empty", "-q", "-m", "work " + task_id)
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "--no-ff", "-q", "-m", subject or "Merge fleet/" + task_id + ": work", "fleet/" + task_id)
    sha = git(repo, "rev-parse", "HEAD").stdout.strip()
    if delete:
        git(repo, "branch", "-q", "-D", "fleet/" + task_id)
    return sha


class GitBase(unittest.TestCase):
    """Real git repository and the real task table; only the runner and the pipeline lookup are stubbed."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(os.path.realpath(self.tmp.name)) / "repo"
        make_repo(self.repo)
        self.calls = []

        async def fake_call(node, method, path, *a, **k):
            self.calls.append(path)
            return {"id": "x"}
        patches = [mock.patch.object(task_nodes, "node_of", lambda t: {}),
                   mock.patch.object(task_nodes, "runner_call", fake_call),
                   mock.patch.object(handoff, "pipeline_owned", lambda _id: False),
                   mock.patch.object(merge_close, "emit", lambda *a, **k: None),
                   mock.patch.object(tasks, "emit", lambda *a, **k: None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        with db() as c:
            c.execute("DELETE FROM tasks")
        merge_close._failed_seen.clear()
        tasks._locks.clear()

    def state_of(self, task_id):
        return task_state.get_task(task_id)["state"]


class MergedProof(GitBase):
    def task(self, task_id="t-ab12cd34", **extra):
        return {"id": task_id, "state": "review", "kind": "build", "repo": str(self.repo),
                "branch": "fleet/" + task_id, **extra}

    def test_merged_branch_with_own_commits_proves_with_tip_sha(self):
        merge_branch(self.repo, "t-ab12cd34", delete=False)
        tip = git(self.repo, "rev-parse", "--short", "fleet/t-ab12cd34").stdout.strip()
        self.assertEqual(merge_close.merged_proof(self.task()), tip)

    def test_missing_branch_with_merge_commit_proves_with_merge_sha(self):
        merged = merge_branch(self.repo, "t-ab12cd34")
        proof = merge_close.merged_proof(self.task())
        self.assertTrue(merged.startswith(proof) and len(proof) >= 7)

    def test_merge_commit_subject_at_end_of_line_matches(self):
        merged = merge_branch(self.repo, "t-ab12cd34", subject="Merge fleet/t-ab12cd34")
        self.assertTrue(merged.startswith(merge_close.merged_proof(self.task())))

    def test_longer_id_merge_commit_does_not_prove_shorter_id(self):
        merge_branch(self.repo, "t-ab12cd34")
        self.assertIsNone(merge_close.merged_proof(self.task("t-ab12")))

    def test_missing_branch_without_merge_commit_is_not_proven(self):
        self.assertIsNone(merge_close.merged_proof(self.task()))

    def test_fresh_branch_at_main_tip_without_commits_is_not_proven(self):
        git(self.repo, "branch", "fleet/t-ab12cd34")
        self.assertIsNone(merge_close.merged_proof(self.task()))

    def test_unmerged_branch_is_not_proven(self):
        git(self.repo, "checkout", "-q", "-b", "fleet/t-ab12cd34")
        git(self.repo, "commit", "--allow-empty", "-q", "-m", "work")
        git(self.repo, "checkout", "-q", "main")
        self.assertIsNone(merge_close.merged_proof(self.task()))

    def test_existing_branch_ignores_merge_commit_path(self):
        merge_branch(self.repo, "t-ab12cd34")
        git(self.repo, "branch", "fleet/t-ab12cd34")  # recreated at main's tip, no commits of its own
        self.assertIsNone(merge_close.merged_proof(self.task()))

    def test_read_only_kind_review_of_and_protected_branch_never_proven(self):
        merge_branch(self.repo, "t-ab12cd34")
        for extra in ({"kind": "review"}, {"kind": "final_review"}, {"review_of": "t-1"}, {"branch": "main"}):
            with self.subTest(extra=extra):
                self.assertIsNone(merge_close.merged_proof(self.task(**extra)))

    def test_pipeline_owned_never_proven(self):
        merge_branch(self.repo, "t-ab12cd34")
        with mock.patch.object(handoff, "pipeline_owned", lambda _id: True):
            self.assertIsNone(merge_close.merged_proof(self.task()))

    def test_missing_repo_is_none(self):
        self.assertIsNone(merge_close.merged_proof(self.task(repo="/nonexistent/dir")))


class SweepClosesAndHints(GitBase):
    def sweep(self):
        return asyncio.run(merge_close.sweep())

    def test_review_task_with_gone_branch_and_merge_commit_closes_on_sweep(self):  # AC 13
        merge_branch(self.repo, "t-ab12cd34")
        add_task("t-ab12cd34", str(self.repo))
        self.assertEqual(self.sweep(), ["t-ab12cd34"])
        self.assertEqual(self.state_of("t-ab12cd34"), "done")

    def test_merge_commit_of_longer_id_does_not_close_shorter_task(self):  # AC 13
        merge_branch(self.repo, "t-ab12cd34")
        add_task("t-ab12", str(self.repo))
        self.assertEqual(self.sweep(), [])
        self.assertEqual(self.state_of("t-ab12"), "review")

    def test_fresh_branch_without_commits_stays_and_gets_merged_unproven(self):  # AC 13
        git(self.repo, "branch", "fleet/t-ab12cd34")
        add_task("t-ab12cd34", str(self.repo))
        self.sweep()
        self.assertEqual(self.state_of("t-ab12cd34"), "review")
        self.assertEqual(lineage.MERGE_HINTS.get("t-ab12cd34"), "merged_unproven")

    def test_gone_branch_without_merge_commit_stays_and_gets_no_branch(self):  # AC 13
        add_task("t-ab12cd34", str(self.repo))
        self.sweep()
        self.assertEqual(self.state_of("t-ab12cd34"), "review")
        self.assertEqual(lineage.MERGE_HINTS.get("t-ab12cd34"), "no_branch")

    def test_missing_repo_gets_no_branch(self):
        add_task("t-ab12cd34", "/nonexistent/dir")
        self.sweep()
        self.assertEqual(lineage.MERGE_HINTS.get("t-ab12cd34"), "no_branch")

    def test_review_task_with_no_repo_gets_no_hint(self):
        for repo in ("", None):
            with self.subTest(repo=repo):
                add_task("t-ab12cd34", repo)
                self.sweep()
                self.assertNotIn("t-ab12cd34", lineage.MERGE_HINTS)

    def test_unmerged_branch_gets_no_hint(self):
        git(self.repo, "checkout", "-q", "-b", "fleet/t-ab12cd34")
        git(self.repo, "commit", "--allow-empty", "-q", "-m", "work")
        git(self.repo, "checkout", "-q", "main")
        add_task("t-ab12cd34", str(self.repo))
        self.sweep()
        self.assertNotIn("t-ab12cd34", lineage.MERGE_HINTS)

    def test_read_only_review_gets_no_hint(self):
        add_task("t-ab12cd34", str(self.repo), kind="review")
        self.sweep()
        self.assertNotIn("t-ab12cd34", lineage.MERGE_HINTS)

    def test_gate_failed_task_with_merged_branch_gets_merged_hint_and_is_not_closed(self):  # AC 15
        merge_branch(self.repo, "t-ab12cd34")
        add_task("t-ab12cd34", str(self.repo), state="failed", failure_reason="gate_failed")
        self.sweep()
        self.assertEqual(lineage.MERGE_HINTS.get("t-ab12cd34"), "merged")
        self.assertEqual(self.state_of("t-ab12cd34"), "failed")

    def test_blocked_task_with_merged_branch_gets_merged_hint_and_is_not_closed(self):  # spec E3
        for state in ("blocked", "awaiting_approval"):
            merge_branch(self.repo, "t-ab12cd34", delete=False)
            add_task("t-ab12cd34", str(self.repo), state=state)
            self.assertEqual(self.sweep(), [])
            self.assertEqual(lineage.MERGE_HINTS.get("t-ab12cd34"), "merged")
            self.assertEqual(self.state_of("t-ab12cd34"), state)
            git(self.repo, "reset", "-q", "--hard", "HEAD~1")
            git(self.repo, "branch", "-q", "-D", "fleet/t-ab12cd34")

    def test_blocked_task_with_gone_branch_and_no_proof_gets_no_branch_and_stays_blocked(self):
        add_task("t-ab12cd34", str(self.repo), state="blocked", branch="fleet/t-ab12cd34", started_at=2.0)
        self.sweep()
        self.assertEqual(lineage.MERGE_HINTS.get("t-ab12cd34"), "no_branch")
        self.assertEqual(self.state_of("t-ab12cd34"), "blocked")

    def test_blocked_task_with_gone_branch_and_merge_commit_gets_merged(self):
        merge_branch(self.repo, "t-ab12cd34")
        add_task("t-ab12cd34", str(self.repo), state="blocked")
        self.assertEqual(self.sweep(), [])
        self.assertEqual(lineage.MERGE_HINTS.get("t-ab12cd34"), "merged")
        self.assertEqual(self.state_of("t-ab12cd34"), "blocked")

    def test_awaiting_approval_task_with_gone_branch_and_no_proof_gets_no_branch(self):
        add_task("t-ab12cd34", str(self.repo), state="awaiting_approval", branch="fleet/t-ab12cd34", started_at=2.0)
        self.sweep()
        self.assertEqual(lineage.MERGE_HINTS.get("t-ab12cd34"), "no_branch")
        self.assertEqual(self.state_of("t-ab12cd34"), "awaiting_approval")

    def test_never_started_awaiting_approval_task_gets_no_hint(self):  # no branch was ever made
        add_task("t-ab12cd34", str(self.repo), state="awaiting_approval")
        self.sweep()
        self.assertNotIn("t-ab12cd34", lineage.MERGE_HINTS)

    def test_blocked_task_without_a_worktree_gets_no_hint(self):
        add_task("t-ab12cd34", str(self.repo), state="blocked", worktree=0, started_at=2.0)
        self.sweep()
        self.assertNotIn("t-ab12cd34", lineage.MERGE_HINTS)

    def test_blocked_task_whose_repo_is_missing_gets_no_hint_but_a_review_does(self):
        add_task("t-ab12cd34", "/nonexistent/dir", state="blocked", branch="fleet/t-ab12cd34", started_at=2.0)
        add_task("t-ab12cd35", "/nonexistent/dir")
        self.sweep()
        self.assertNotIn("t-ab12cd34", lineage.MERGE_HINTS)
        self.assertEqual(lineage.MERGE_HINTS.get("t-ab12cd35"), "no_branch")

    def test_blocked_task_with_a_fresh_branch_gets_no_merged_unproven(self):
        git(self.repo, "branch", "fleet/t-ab12cd34")
        add_task("t-ab12cd34", str(self.repo), state="blocked")
        self.sweep()
        self.assertNotIn("t-ab12cd34", lineage.MERGE_HINTS)

    def test_gate_failed_task_with_gone_branch_still_gets_no_hint(self):
        add_task("t-ab12cd34", str(self.repo), state="failed", failure_reason="gate_failed")
        self.sweep()
        self.assertNotIn("t-ab12cd34", lineage.MERGE_HINTS)

    def test_a_merge_hint_does_not_change_a_blocked_label(self):
        for state in ("blocked", "awaiting_approval"):
            task = {"id": "t-x", "state": state, "kind": "build"}
            self.assertEqual(lineage.display_status(task, merge_hint="merged"), lineage.display_status(task))

    def test_blocked_hints_never_push_review_rows_out_of_the_limit(self):
        for n in range(3):
            add_task("t-blk%05d" % n, str(self.repo), state="blocked", updated_at=float(100 + n))
        for n in range(2):
            add_task("t-gone%04d" % n, str(self.repo), updated_at=float(n))
        with mock.patch.object(merge_close, "HINT_LIMIT", 2):
            self.sweep()
        self.assertEqual(sorted(lineage.MERGE_HINTS), ["t-gone0000", "t-gone0001"])

    def test_merged_blocked_hint_survives_more_review_rows_than_the_cap(self):
        """A blocked task whose branch is proven merged keeps its hint when newer review rows fill HINT_LIMIT."""
        merge_branch(self.repo, "t-blk00000", delete=False)
        add_task("t-blk00000", str(self.repo), state="blocked", updated_at=0.0)
        for n in range(4):
            add_task("t-gone%04d" % n, str(self.repo), updated_at=float(100 + n))
        with mock.patch.object(merge_close, "HINT_LIMIT", 2):
            self.sweep()
        self.assertEqual(lineage.MERGE_HINTS.get("t-blk00000"), "merged")
        self.assertEqual(self.state_of("t-blk00000"), "blocked")

    def test_waiting_hints_have_their_own_cap_and_do_not_push_review_rows_out(self):
        """The newest WAITING_HINT_LIMIT waiting rows are hinted, and newer waiting rows leave review rows alone."""
        for n in range(4):
            add_task("t-blk%05d" % n, str(self.repo), state="blocked", branch="fleet/t-blk%05d" % n,
                     started_at=2.0, updated_at=float(100 + n))
        for n in range(2):
            add_task("t-gone%04d" % n, str(self.repo), updated_at=float(n))
        with mock.patch.object(merge_close, "HINT_LIMIT", 2), \
                mock.patch.object(merge_close, "WAITING_HINT_LIMIT", 2):
            self.sweep()
        self.assertEqual(sorted(lineage.MERGE_HINTS),
                         ["t-blk00002", "t-blk00003", "t-gone0000", "t-gone0001"])

    def test_resolved_gate_failed_task_gets_no_hint(self):
        merge_branch(self.repo, "t-ab12cd34")
        add_task("t-ab12cd34", str(self.repo), state="failed", failure_reason="gate_failed",
                 resolution=json.dumps({"kind": "resolved_by", "task_id": "t-x", "title": "x", "at": 1.0}))
        self.sweep()
        self.assertNotIn("t-ab12cd34", lineage.MERGE_HINTS)

    def test_other_failure_reasons_get_no_hint(self):
        merge_branch(self.repo, "t-ab12cd34")
        add_task("t-ab12cd34", str(self.repo), state="failed", failure_reason="error")
        self.sweep()
        self.assertNotIn("t-ab12cd34", lineage.MERGE_HINTS)

    def test_sweep_replaces_hints_dict_instead_of_mutating_it(self):  # AC 15
        add_task("t-ab12cd34", str(self.repo))
        self.sweep()
        held = lineage.MERGE_HINTS
        before = dict(held)
        git(self.repo, "branch", "fleet/t-ab12cd34")
        self.sweep()
        self.assertIsNot(lineage.MERGE_HINTS, held)
        self.assertEqual(held, before)

    def test_stale_hint_is_dropped_on_next_sweep(self):
        add_task("t-ab12cd34", str(self.repo))
        self.sweep()
        task_state.update("t-ab12cd34", state="done")
        self.sweep()
        self.assertNotIn("t-ab12cd34", lineage.MERGE_HINTS)

    def test_sweep_reads_first_parent_history_once_for_50_tasks(self):  # AC 13
        for n in range(50):
            add_task("t-gone%04d" % n, str(self.repo))
        with mock.patch.object(merge_close, "_read_history", wraps=merge_close._read_history) as read:
            self.sweep()
        self.assertEqual(read.call_count, 1)

    def test_read_only_reviews_do_not_use_up_the_hint_limit(self):  # M5
        for n in range(3):
            add_task("t-gone%04d" % n, str(self.repo), updated_at=float(n))
        for n in range(5):
            add_task("t-rev%05d" % n, str(self.repo), kind="review", updated_at=float(10 + n))
        with mock.patch.object(merge_close, "HINT_LIMIT", 3):
            self.sweep()
        self.assertEqual(sorted(lineage.MERGE_HINTS), ["t-gone%04d" % n for n in range(3)])

    def test_task_checked_by_the_close_loop_is_proved_once_per_sweep(self):  # M5
        add_task("t-gone0001", str(self.repo))
        with mock.patch.object(merge_close, "_proof", wraps=merge_close._proof) as proof:
            self.sweep()
        self.assertEqual(proof.call_count, 1)

    def test_only_the_newest_tasks_up_to_the_limit_get_hints(self):
        for n in range(8):
            add_task("t-gone%04d" % n, str(self.repo), updated_at=float(n))
        with mock.patch.object(merge_close, "HINT_LIMIT", 5):
            self.sweep()
        self.assertEqual(sorted(lineage.MERGE_HINTS), ["t-gone%04d" % n for n in range(3, 8)])


class MergedOutcome(GitBase):
    def outcome(self, task_id):
        raw = task_state.get_task(task_id)["outcome"]
        return raw if raw is None or isinstance(raw, dict) else json.loads(raw)

    def record(self, task_id, sha="abc1234"):
        return merge_close.record_merged_outcome(task_state.get_task(task_id), sha)

    def test_root_closing_records_merged_outcome(self):  # AC 19
        add_task("t-root", str(self.repo), state="done")
        self.assertTrue(self.record("t-root"))
        out = self.outcome("t-root")
        self.assertEqual((out["kind"], out["commit"]), ("merged", "abc1234"))
        self.assertIsInstance(out["at"], float)

    def test_child_closing_with_nothing_else_open_records_on_root(self):  # AC 19
        add_task("t-root", str(self.repo), state="done")
        add_task("t-child", str(self.repo), state="done", parent_id="t-root")
        self.assertTrue(self.record("t-child"))
        self.assertEqual(self.outcome("t-root")["kind"], "merged")
        self.assertIsNone(self.outcome("t-child"))

    def test_child_with_sibling_in_review_records_nothing(self):  # AC 19
        add_task("t-root", str(self.repo), state="done")
        add_task("t-child", str(self.repo), state="done", parent_id="t-root")
        add_task("t-sib", str(self.repo), state="review", parent_id="t-root")
        self.assertFalse(self.record("t-child"))
        self.assertIsNone(self.outcome("t-root"))
        self.assertEqual(self.state_of("t-sib"), "review")

    def test_child_with_sibling_blocked_records_nothing(self):  # AC 19
        add_task("t-root", str(self.repo), state="done")
        add_task("t-child", str(self.repo), state="done", parent_id="t-root")
        add_task("t-sib", str(self.repo), state="blocked", parent_id="t-root")
        self.assertFalse(self.record("t-child"))

    def test_child_with_sibling_working_records_nothing(self):
        add_task("t-root", str(self.repo), state="done")
        add_task("t-child", str(self.repo), state="done", parent_id="t-root")
        add_task("t-sib", str(self.repo), state="working", parent_id="t-root")
        self.assertFalse(self.record("t-child"))

    def test_child_with_root_still_in_review_records_nothing(self):
        add_task("t-root", str(self.repo), state="review")
        add_task("t-child", str(self.repo), state="done", parent_id="t-root")
        self.assertFalse(self.record("t-child"))

    def test_root_closing_records_even_with_open_child(self):
        add_task("t-root", str(self.repo), state="done")
        add_task("t-child", str(self.repo), state="review", parent_id="t-root")
        self.assertTrue(self.record("t-root"))

    def test_sibling_in_failed_or_cancelled_does_not_block(self):
        add_task("t-root", str(self.repo), state="done")
        add_task("t-child", str(self.repo), state="done", parent_id="t-root")
        add_task("t-sib", str(self.repo), state="failed", parent_id="t-root")
        add_task("t-sib2", str(self.repo), state="cancelled", parent_id="t-root")
        self.assertTrue(self.record("t-child"))

    def test_existing_root_outcome_is_kept(self):  # AC 19
        old = json.dumps({"kind": "abandoned", "at": 5.0})
        add_task("t-root", str(self.repo), state="done", outcome=old)
        self.assertFalse(self.record("t-root"))
        self.assertEqual(self.outcome("t-root")["kind"], "abandoned")

    def test_sweep_close_of_root_records_outcome_with_merge_sha(self):  # AC 19
        merged = merge_branch(self.repo, "t-ab12cd34")
        add_task("t-ab12cd34", str(self.repo))
        asyncio.run(merge_close.sweep())
        self.assertTrue(merged.startswith(self.outcome("t-ab12cd34")["commit"]))

    def test_sweep_close_of_child_with_open_sibling_leaves_root_alone(self):  # AC 19
        merge_branch(self.repo, "t-ab12cd34")
        add_task("t-root", str(self.repo), state="done")
        add_task("t-ab12cd34", str(self.repo), parent_id="t-root")
        add_task("t-sib", str(self.repo), state="review", parent_id="t-root")
        asyncio.run(merge_close.sweep())
        self.assertEqual(self.state_of("t-ab12cd34"), "done")
        self.assertIsNone(self.outcome("t-root"))
        self.assertEqual(self.state_of("t-sib"), "review")


if __name__ == "__main__":
    unittest.main()
