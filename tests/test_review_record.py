"""V1 review records on reviewed tasks. Run one file per process:
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_review_record.py
"""
import unittest
from unittest import mock

from tests.test_limit_handoff import HandoffBase, OPUS

import tasks
from tests.test_controller import FakeRunner, W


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

    def test_completing_an_old_review_does_not_replace_a_newer_verdict(self):
        source = self.build()
        old = self.review(source["id"], "VERDICT: APPROVE", "a" * 40)
        latest = self.review(source["id"], "VERDICT: CHANGES", "a" * 40)

        completed = self.c.post(f"/api/tasks/{old['id']}/complete", headers=W)
        response = self.c.get(f"/api/tasks/{source['id']}")

        self.assertEqual(completed.status_code, 200)
        self.assertEqual(response.json()["review"], {"verdict": "CHANGES", "by": latest["id"], "commit": "a" * 40})

    def test_first_non_empty_bare_approve_verdict_is_recorded(self):
        source = self.build()
        review = self.review(source["id"], "\nAPPROVE\nDetails follow.", "d" * 40)

        self.assertEqual(self.get(source["id"])["review"],
                         {"verdict": "APPROVE", "by": review["id"], "commit": "d" * 40})

    def test_bold_verdict_line_is_recorded(self):
        source = self.build()
        review = self.review(source["id"], "**Verdict:** APPROVE", "e" * 40)

        self.assertEqual(self.get(source["id"])["review"],
                         {"verdict": "APPROVE", "by": review["id"], "commit": "e" * 40})

    def test_supported_approve_forms_are_recorded(self):
        for index, result in enumerate(("APPROVE", "Verdict: APPROVE", "**Verdict:** APPROVE", "**APPROVE**")):
            with self.subTest(result=result):
                source = self.build()
                commit = f"{index}" * 40
                review = self.review(source["id"], result, commit)

                self.assertEqual(self.get(source["id"])["review"],
                                 {"verdict": "APPROVE", "by": review["id"], "commit": commit})

    def test_verdict_with_trailing_words_is_not_recorded(self):
        source = self.build()
        review = self.review(source["id"], "Verdict: approve after fixes", "f" * 40)

        self.assertEqual(self.get(source["id"])["review"],
                         {"verdict": "none", "by": review["id"], "commit": "f" * 40})

    def test_verdict_below_the_first_non_empty_line_is_not_recorded(self):
        source = self.build()
        review = self.review(source["id"], "Summary first\n> Verdict: APPROVE", "g" * 40)

        self.assertEqual(self.get(source["id"])["review"],
                         {"verdict": "none", "by": review["id"], "commit": "g" * 40})


if __name__ == "__main__":
    unittest.main()
