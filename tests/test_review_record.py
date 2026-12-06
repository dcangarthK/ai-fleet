"""V1 review records on reviewed tasks. Run one file per process:
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_review_record.py
"""
import unittest
from unittest import mock

from tests.test_limit_handoff import HandoffBase, OPUS

import tasks
from tests.test_controller import FakeRunner


class ReviewRecordTests(HandoffBase):
    def review(self, source_id: str, result: str, commit: str):
        with mock.patch("task_admission.reviewed_branch_head", return_value=commit):
            review = self.ok(agent="claude", model=OPUS, kind="review", mode="read-only", worktree=False,
                             review_of=source_id)
        FakeRunner.jobs[review["id"]].update(state="exited", exit_code=0, result=result)
        self.c.portal.call(tasks.poll_task, review["id"])
        return review

    def test_latest_review_is_returned_for_the_reviewed_task(self):
        source = self.build()
        self.review(source["id"], "VERDICT: CHANGES", "a" * 40)

        latest = self.review(source["id"], "VERDICT: APPROVE", "b" * 40)
        response = self.c.get(f"/api/tasks/{source['id']}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["review"], {"verdict": "APPROVE", "by": latest["id"], "commit": "b" * 40})

    def test_review_without_a_verdict_line_records_none(self):
        source = self.build()
        review = self.review(source["id"], "Reviewed the change; no formal verdict was supplied.", "c" * 40)

        response = self.c.get(f"/api/tasks/{source['id']}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["review"], {"verdict": "none", "by": review["id"], "commit": "c" * 40})


if __name__ == "__main__":
    unittest.main()
