"""Task W wiring: `?work_item=` filter (controller spec AC 6), `iac_warnings` on the diff (AC 19), and cleanup of a
merged review task (dashboard spec D4b, AC 14), the last with real git in a temporary repository.
Run: uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_task_wiring.py
"""
import json
import os
import tempfile
import unittest
from pathlib import Path

from tests.test_cleanup_safety import git, make_repo
from tests.test_completion_rules import Base
from tests.test_controller import W

import iac_guard
import merge_close
import task_nodes
from store import db

TYPE_SWAP_DIFF = """diff --git a/main.tf b/main.tf
--- a/main.tf
+++ b/main.tf
@@ -1,3 +1,3 @@
-resource "google_bigquery_dataset_iam_member" "silver" {
+resource "google_bigquery_dataset_access" "silver" {
 }
"""
PLAIN_DIFF = """diff --git a/app.py b/app.py
--- a/app.py
+++ b/app.py
@@ -1 +1 @@
-x = 1
+x = 2
"""


class Wiring(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(os.path.realpath(self.tmp.name)) / "repo"
        make_repo(self.repo)
        self.saved = (task_nodes.node_of, task_nodes.runner_call)
        self.diff_text = PLAIN_DIFF
        self.runner_paths = []

        async def fake_call(node, method, path, *a, **k):
            self.runner_paths.append(path)
            if path.endswith("/diff"):
                return {"stat": "", "diff": self.diff_text}
            return {"ok": True}
        task_nodes.node_of = lambda t: {}
        task_nodes.runner_call = fake_call

    def tearDown(self):
        task_nodes.node_of, task_nodes.runner_call = self.saved
        self.tmp.cleanup()

    def build_in_review(self):
        return self.put(state="review", failure_reason=None, exit_code=0, kind="build", repo=str(self.repo))

    def merged_build(self):
        """A build in review whose branch has its own commit and a `Merge fleet/<id>` commit on main."""
        tid = self.build_in_review()
        git(self.repo, "checkout", "-q", "-b", f"fleet/{tid}")
        git(self.repo, "commit", "--allow-empty", "-q", "-m", "work")
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "merge", "-q", "--no-ff", "-m", f"Merge fleet/{tid}", f"fleet/{tid}")
        return tid

    def unmerged_build(self):
        tid = self.build_in_review()
        git(self.repo, "checkout", "-q", "-b", f"fleet/{tid}")
        git(self.repo, "commit", "--allow-empty", "-q", "-m", "work")
        git(self.repo, "checkout", "-q", "main")
        return tid

    def outcome(self, tid):
        with db() as c:
            raw = c.execute("SELECT outcome FROM tasks WHERE id=?", (tid,)).fetchone()[0]
        return json.loads(raw) if raw else None

    def cleanup(self, tid):
        return self.c.post(f"/api/tasks/{tid}/cleanup", headers=W)


class WorkItemFilter(Wiring):
    def test_list_with_work_item_returns_only_that_items_tasks(self):
        mine = self.put(work_item="wi-x")
        other = self.put(work_item="wi-y")
        bare = self.put()
        ids = {t["id"] for t in self.c.get("/api/tasks?work_item=wi-x").json()}
        self.assertEqual(ids & {mine, other, bare}, {mine})

    def test_list_without_work_item_is_unfiltered(self):
        mine = self.put(work_item="wi-x")
        bare = self.put()
        ids = {t["id"] for t in self.c.get("/api/tasks").json()}
        self.assertTrue({mine, bare} <= ids)


class IacWarnings(Wiring):
    def test_diff_with_type_swap_carries_warning_and_template(self):
        tid = self.put()
        self.diff_text = TYPE_SWAP_DIFF
        body = self.c.get(f"/api/tasks/{tid}/diff").json()
        self.assertEqual([w["kind"] for w in body["iac_warnings"]], ["type_swap"])
        self.assertIn("Possible state-migrating change", body["iac_review_template"])

    def test_plain_diff_has_empty_warnings_and_no_template(self):
        tid = self.put()
        body = self.c.get(f"/api/tasks/{tid}/diff").json()
        self.assertEqual((body["iac_warnings"], "iac_review_template" in body), ([], False))

    def test_classifier_failure_does_not_block_the_diff(self):
        tid = self.put()
        saved = iac_guard.classify
        iac_guard.classify = lambda diff: 1 / 0
        try:
            r = self.c.get(f"/api/tasks/{tid}/diff")
        finally:
            iac_guard.classify = saved
        self.assertEqual((r.status_code, r.json()["iac_warnings"]), (200, []))


class CleanupCompletesMerged(Wiring):
    def test_merged_review_task_is_completed(self):
        tid = self.merged_build()
        r = self.cleanup(tid)
        self.assertEqual((r.status_code, r.json()["state"]), (200, "done"))

    def test_merged_review_task_records_merged_outcome_with_branch_tip_sha(self):
        tid = self.merged_build()
        head = git(self.repo, "rev-parse", f"fleet/{tid}").stdout.strip()
        self.cleanup(tid)
        out = self.outcome(tid)
        self.assertEqual((out["kind"], head.startswith(out["commit"])), ("merged", True))

    def test_merged_cleanup_run_twice_emits_one_cleaned_up_event(self):
        tid = self.merged_build()
        self.cleanup(tid)
        self.cleanup(tid)
        self.assertEqual(len(self.events(tid, "task.cleaned_up")), 1)

    def test_complete_after_merged_cleanup_is_200(self):
        tid = self.merged_build()
        self.cleanup(tid)
        self.assertEqual(self.complete(tid).status_code, 200)

    def test_unmerged_review_task_stays_in_review(self):
        tid = self.unmerged_build()
        r = self.cleanup(tid)
        self.assertEqual((r.status_code, r.json()["state"]), (200, "review"))

    def test_unmerged_review_task_records_no_outcome(self):
        tid = self.unmerged_build()
        self.cleanup(tid)
        self.assertIsNone(self.outcome(tid))

    def test_proof_is_read_before_the_runner_cleanup_call(self):
        tid = self.merged_build()
        order = []
        real = merge_close.merged_proof
        merge_close.merged_proof = lambda task, *a, **k: (order.append("proof"), real(task, *a, **k))[1]
        inner = task_nodes.runner_call

        async def tracing(node, method, path, *a, **k):
            order.append(path.rsplit("/", 1)[-1])
            return await inner(node, method, path, *a, **k)
        task_nodes.runner_call = tracing
        try:
            self.cleanup(tid)
        finally:
            merge_close.merged_proof = real
        self.assertEqual(order[:2], ["proof", "cleanup"])


if __name__ == "__main__":
    unittest.main()
