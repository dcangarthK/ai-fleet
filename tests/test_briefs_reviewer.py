"""P2 typed briefs and controller-selected reviewer regressions."""
import json
import time
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from tests.test_controller import ControllerTests, W
from store import db
import briefs
import reviewer


class BriefUnitTests(unittest.TestCase):
    def test_build_brief_requires_goal_files_and_acceptance(self):
        for brief, text in [({}, "goal"), ({"goal": "x", "files_allowed": [] , "acceptance": ["x"]}, "files_allowed"),
                            ({"goal": "x", "files_allowed": ["x.py"], "acceptance": []}, "acceptance")]:
            with self.assertRaisesRegex(ValueError, text):
                briefs.validate(brief, "build")

    def test_build_and_review_rendering(self):
        brief = briefs.validate({"goal": "Ship it", "files_allowed": ["a.py"], "acceptance": ["tests pass"],
                                 "context_refs": ["a.py:12"], "done_when": "green", "gate": "pytest"}, "build")
        self.assertIn("# Build or fix", briefs.render(brief, "build"))
        self.assertIn("a.py:12", briefs.render(brief, "build"))
        self.assertIn("# Review", briefs.render(brief, "review"))

    def test_done_when_is_optional_and_stored_as_none(self):
        for value in ({"goal": "Ship", "files_allowed": ["a.py"], "acceptance": ["green"]},
                      {"goal": "Ship", "files_allowed": ["a.py"], "acceptance": ["green"], "done_when": None}):
            self.assertIsNone(briefs.validate(value, "build")["done_when"])

    def test_single_line_fields_reject_newlines(self):
        base = {"goal": "Ship", "files_allowed": ["a.py"], "acceptance": ["green"], "context_refs": ["a.py:1"],
                "done_when": "done", "gate": "pytest"}
        for key, value in (("goal", "one\ntwo"), ("files_allowed", ["a\nb.py"]), ("acceptance", ["green\rnow"]),
                           ("context_refs", ["a.py:\n1"]), ("done_when", "one\ntwo"), ("gate", "py\rtest")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "single line"):
                briefs.validate(base | {key: value}, "build")

    def test_files_allowed_rejects_escape_paths(self):
        base = {"goal": "Ship", "acceptance": ["green"]}
        for path in ("/tmp/a.py", "../a.py", "a/../b.py", ".git/config", "a/.git/HEAD"):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "files_allowed"):
                briefs.validate(base | {"files_allowed": [path]}, "build")


class ControllerCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ControllerTests.setUpClass()
        cls.c = ControllerTests.c

    @classmethod
    def tearDownClass(cls):
        ControllerTests.tearDownClass()

    def task(self, **kw):
        body = {"agent": "claude", "prompt": "add a hello function"} | kw
        r = self.c.post("/api/tasks", json=body, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        self.forget(r.json()["id"])
        return r.json()

    def forget(self, *task_ids):
        """Remove tasks (and their usage rows) at the end of the test: the controller database is shared with the
        ControllerTests imported into this module, whose pipeline tests count the queued tasks on the fake runner."""
        def drop():
            with db() as c:
                for task_id in task_ids:
                    c.execute("DELETE FROM agent_usage WHERE task_id=?", (task_id,))
                    c.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        self.addCleanup(drop)


class BriefRouteTests(ControllerCase):
    def setUp(self):
        super().setUp()
        # The controller's poll_loop snapshots the working task ids, then poll_task -> get_task -> task_view (no
        # preloaded context) can run inside test_preloaded_context_avoids_per_task_cost_query's spy window even after
        # the test marks its task done, adding the per-task cost query it counts. Nothing here needs the poll.
        import task_run

        async def idle(*_a, **_kw):
            return None
        self.addCleanup(setattr, task_run, "poll_task", task_run.poll_task)
        task_run.poll_task = idle

    def test_typed_brief_is_rendered_and_stored(self):
        body = {"agent": "claude", "kind": "build", "mode": "auto-edit", "prompt": "",
                "brief": {"goal": "Add endpoint", "files_allowed": ["master/controller/tasks.py"],
                          "acceptance": ["route responds"], "context_refs": ["master/controller/tasks.py:1472"],
                          "done_when": "test passes", "gate": "pytest"}}
        r = self.c.post("/api/tasks", json=body, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        self.forget(r.json()["id"])
        task = self.c.get(f"/api/tasks/{r.json()['id']}", headers=W).json()
        self.assertIn("# Build or fix", task["prompt"])
        self.assertEqual(task["placement"]["brief"]["files_allowed"], ["master/controller/tasks.py"])

    def test_task_row_has_brief_and_cost_source(self):
        body = {"agent": "claude", "kind": "build", "mode": "auto-edit", "prompt": "", "gate": "pytest",
                "brief": {"goal": "Add endpoint", "files_allowed": ["a.py"], "acceptance": ["ok"]}}
        with_brief = self.c.post("/api/tasks", json=body, headers=W).json()["id"]
        self.forget(with_brief)
        plain = self.task(kind="draft")["id"]
        with db() as c:
            c.execute("INSERT INTO agent_usage (ts,task_id,run,agent,cost_source) VALUES (?,?,?,?,?)",
                      (time.time(), with_brief, 1, "claude", "result"))
        row = self.c.get(f"/api/tasks/{with_brief}", headers=W).json()
        self.assertEqual(row["brief"]["files_allowed"], ["a.py"])
        self.assertEqual(row["cost_source"], "result")
        bare = self.c.get(f"/api/tasks/{plain}", headers=W).json()
        self.assertIsNone(bare["brief"])
        self.assertIsNone(bare["cost_source"])
        listed = {t["id"]: t for t in self.c.get("/api/tasks", headers=W).json()}
        self.assertEqual(listed[with_brief]["cost_source"], "result")
        self.assertIsNone(listed[plain]["brief"])

    def test_cost_source_fallback_order(self):
        tid = self.task(kind="draft")["id"]
        with db() as c:  # terminal state (not in tasks.ACTIVE): the controller must not rewrite usage mid-test
            c.execute("UPDATE tasks SET state='done' WHERE id=?", (tid,))

        def seen():
            single = self.c.get(f"/api/tasks/{tid}", headers=W).json()["cost_source"]
            listed = {t["id"]: t for t in self.c.get("/api/tasks", headers=W).json()}[tid]["cost_source"]
            self.assertEqual(single, listed)  # the one-row query and the preloaded context agree
            return single

        self.assertIsNone(seen())  # nothing recorded
        with db() as c:
            c.execute("UPDATE tasks SET usage=? WHERE id=?", (json.dumps({"cost_source": "transcript"}), tid))
        self.assertEqual(seen(), "transcript")  # the usage blob, no usage rows yet
        with db() as c:
            # Inserted out of order: the highest run wins, not the last row written.
            for run, source in ((2, "reported"), (1, "estimated"), (3, "result")):
                c.execute("INSERT INTO agent_usage (ts,task_id,run,agent,cost_source) VALUES (?,?,?,?,?)",
                          (time.time(), tid, run, "claude", source))
        self.assertEqual(seen(), "result")

    def test_preloaded_context_avoids_per_task_cost_query(self):
        import task_view
        import tasks
        import ui_api
        tid = self.task(kind="draft")["id"]
        with db() as c:
            # Race this guards against: the spy below replaces task_view.db for the whole process, and the controller's
            # task poll loop (task_run.poll_loop, every 0.2 s in tests) runs in the app's thread. For a working task it
            # calls task_state.get_task -> task_view with no preloaded context, which issues the very query counted
            # here. A terminal state (not in tasks.ACTIVE, not 'working') keeps the loop away from this task.
            c.execute("UPDATE tasks SET state='done' WHERE id=?", (tid,))
            c.execute("INSERT INTO agent_usage (ts,task_id,run,agent,cost_source) VALUES (?,?,?,?,?)",
                      (time.time(), tid, 1, "claude", "reported"))
            rows = c.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchall()
        real_db = tasks.db
        single = []

        class Spy:
            def __init__(self, conn):
                self.conn = conn

            def execute(self, sql, *params):
                # Count only this task's query: other tasks in the shared database are polled by the same loop.
                if "FROM agent_usage WHERE task_id=?" in sql and tid in (params[0] if params else ()):
                    single.append(sql)
                return self.conn.execute(sql, *params)

            def __getattr__(self, name):
                return getattr(self.conn, name)

        class SpyDb:
            def __enter__(self):
                self.cm = real_db()
                return Spy(self.cm.__enter__())

            def __exit__(self, *a):
                return self.cm.__exit__(*a)

        ctx = tasks.DisplayContext()
        ctx.load_cost_sources([tid])
        with patch.object(task_view, "db", SpyDb):
            view = tasks.task_view(rows[0], ctx)
        self.assertEqual(view["cost_source"], "reported")
        self.assertEqual(single, [])  # preloaded: no per-row query
        with patch.object(task_view, "db", SpyDb):
            tasks.task_view(rows[0])  # control: without a preload the spy sees the single-row query
        self.assertEqual(len(single), 1)
        # The work-item path preloads too (ui_api._work_members -> task_view with a loaded context).
        single.clear()
        with patch.object(task_view, "db", SpyDb):
            members = ui_api._work_members(tid)
        self.assertEqual(members[0]["cost_source"], "reported")
        self.assertEqual(single, [])

    def test_legacy_prompt_path_still_works(self):
        task = self.task(kind="draft", prompt="legacy prompt")
        self.assertEqual(task["prompt"], "legacy prompt")

    def test_route_rejects_invalid_brief(self):
        r = self.c.post("/api/tasks", json={"agent": "claude", "kind": "build", "prompt": "",
                                             "brief": {"goal": "x", "files_allowed": [], "acceptance": ["ok"]}}, headers=W)
        self.assertEqual(r.status_code, 400)
        self.assertIn("files_allowed", r.text)


class ReviewerTests(ControllerCase):
    def _insert(self, task_id, kind, agent, model, parent_id=None, review_of=None):
        with db() as c:
            c.execute("INSERT INTO tasks (id,kind,agent,model,parent_id,review_of,state,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                      (task_id, kind, agent, model, parent_id, review_of, "done", time.time(), time.time()))

    def _drop(self, *ids):
        with db() as c:
            c.executemany("DELETE FROM tasks WHERE id=?", [(task_id,) for task_id in ids])

    def test_final_review_prefers_codex_and_excludes_builder(self):
        self._insert("t-review-choice", "final_review", "claude", "claude-sonnet-5-5")
        self.addCleanup(self._drop, "t-review-choice")
        with patch("reviewer.budget.status", return_value={"models": [{"key": "codex", "state": "ok"}]}):
            choice = reviewer.propose("t-review-choice")
        self.assertEqual((choice["agent"], choice["model"]), ("codex", "gpt-5.6-terra"))

    def test_codex_limited_falls_back_to_independent_claude(self):
        self._insert("t-review-fallback", "final_review", "claude", "claude-sonnet-5-5")
        self.addCleanup(self._drop, "t-review-fallback")
        with patch("reviewer.budget.status", return_value={"models": [{"key": "codex", "state": "limited", "limited_until": 9e9},
                                                                         {"key": "claude:claude-opus-*", "state": "ok"}]}):
            choice = reviewer.propose("t-review-fallback")
        self.assertEqual((choice["agent"], choice["model"]), ("claude", "claude-opus-5-5"))
        self.assertNotIn("fable", choice["model"])

    def test_same_budget_key_excludes_builder_model_family(self):
        self._insert("t-review-key", "final_review", "claude", "claude-sonnet-5-9")
        self.addCleanup(self._drop, "t-review-key")
        with patch("reviewer.budget.status", return_value={"models": [{"key": "codex", "state": "limited"},
                                                                         {"key": "claude:claude-opus-*", "state": "ok"}]}):
            choice = reviewer.propose("t-review-key")
        self.assertEqual(choice["model"], "claude-opus-5-5")

    def test_unknown_builder_model_bars_that_agent(self):
        self._insert("t-review-unknown", "final_review", "claude", "claude-unlisted-5-5")
        self.addCleanup(self._drop, "t-review-unknown")
        with patch("reviewer.budget.status", return_value={"models": [{"key": "codex", "state": "limited"}]}):
            with self.assertRaises(HTTPException) as raised:
                reviewer.propose("t-review-unknown")
        self.assertIn("no independent", raised.exception.detail)

    def test_lineage_finds_original_builder_through_reviews(self):
        self._insert("t-original", "build", "codex", "gpt-5.6-terra")
        self._insert("t-round", "review", "claude", "claude-sonnet-5-5", parent_id="t-original", review_of="t-original")
        self._insert("t-final-lineage", "final_review", "claude", "claude-opus-5-5", parent_id="t-round")
        self.addCleanup(self._drop, "t-final-lineage", "t-round", "t-original")
        with patch("reviewer.budget.status", return_value={"models": [{"key": "claude:claude-sonnet-*", "state": "ok"}]}):
            choice = reviewer.propose("t-final-lineage")
        self.assertEqual((choice["agent"], choice["model"]), ("claude", "claude-sonnet-5-5"))

    def test_unmatched_budget_key_is_limited(self):
        with patch("reviewer.budget.match_key", return_value=None):
            self.assertTrue(reviewer._limited({"models": []}, {"models": {}}, "claude", "unknown"))


if __name__ == "__main__":
    unittest.main()
