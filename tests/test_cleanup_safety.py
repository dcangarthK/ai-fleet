"""Cleanup must not destroy unsaved or unmerged work.
Run: uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_cleanup_safety.py
"""
import asyncio
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "master" / "controller"))
from tests.test_controller import TMP  # noqa: E402,F401  (sets up the controller test environment)
from tests.test_runner_budget import Base  # noqa: E402

import tasks  # noqa: E402
import task_nodes  # noqa: E402
import task_state  # noqa: E402

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], env=ENV, capture_output=True, text=True)


def make_repo(path):
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "commit", "--allow-empty", "-q", "-m", "base")


class RunnerCleanup(Base):
    def test_dirty_worktree_commit_kept_on_branch(self):
        repo = self.code / "repo"
        make_repo(repo)
        wt = self.code / "wt"
        git(repo, "worktree", "add", "-q", "-b", "fleet/t-1", str(wt))
        (wt / "f.txt").write_text("work")
        job = {"id": "t-1", "state": "done", "worktree": True, "cwd": str(wt), "repo": str(repo)}
        self.m.refresh = lambda j: None
        self.m.public = lambda j: {"id": j["id"]}
        saved = {k: os.environ.get(k) for k in ENV if k.startswith("GIT_")}
        os.environ.update({k: v for k, v in ENV.items() if k.startswith("GIT_")})
        try:
            self.m.cleanup(job)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        self.assertFalse(wt.exists())
        self.assertEqual(git(repo, "show", "fleet/t-1:f.txt").stdout, "work")


class ControllerCleanup(unittest.TestCase):
    def setUp(self):
        import store
        store.init_db()  # cleanup records cleaned_at on the task row
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(os.path.realpath(self.tmp.name)) / "repo"
        make_repo(self.repo)
        self.saved = (tasks.get_task, tasks.node_of, tasks.runner_call, tasks.emit)
        self.task = {"state": "done", "title": "t", "repo": str(self.repo), "branch": "fleet/t-2"}
        task_state.get_task = lambda _id: self.task

        async def fake_call(*a, **k):
            return {"id": "t-2"}
        task_nodes.node_of = lambda t: {}
        task_nodes.runner_call = fake_call
        tasks.emit = lambda *a, **k: None
        tasks._locks.clear()

    def tearDown(self):
        task_state.get_task, task_nodes.node_of, task_nodes.runner_call, tasks.emit = self.saved
        self.tmp.cleanup()

    def branch_exists(self):
        return git(self.repo, "rev-parse", "--verify", "-q", "fleet/t-2").returncode == 0

    def test_unmerged_branch_kept(self):
        git(self.repo, "checkout", "-q", "-b", "fleet/t-2")
        git(self.repo, "commit", "--allow-empty", "-q", "-m", "work")
        git(self.repo, "checkout", "-q", "main")
        out = asyncio.run(tasks.cleanup("t-2"))
        self.assertTrue(out["branch_kept"])
        self.assertTrue(self.branch_exists())

    def test_merged_branch_removed(self):
        git(self.repo, "branch", "fleet/t-2")
        out = asyncio.run(tasks.cleanup("t-2"))
        self.assertFalse(out["branch_kept"])
        self.assertFalse(self.branch_exists())

    def test_missing_branch_reports_already_deleted(self):
        self.assertFalse(self.branch_exists())
        out = asyncio.run(tasks.cleanup("t-2"))
        self.assertFalse(out["branch_kept"])
        self.assertEqual(out["reason"], "branch already deleted")
        self.assertFalse(tasks._branch_merged(str(self.repo), "fleet/t-2")[0])

    def test_uncheckable_keeps_branch(self):
        self.task["repo"] = "/nonexistent"
        out = asyncio.run(tasks.cleanup("t-2"))
        self.assertTrue(out["branch_kept"])

    def test_multi_commit_no_ff_merge_removed(self):
        git(self.repo, "checkout", "-q", "-b", "fleet/t-2")
        for n in ("a", "b", "c"):
            (self.repo / (n + ".txt")).write_text(n)
            git(self.repo, "add", "-A")
            git(self.repo, "commit", "-q", "-m", n)
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "merge", "--no-ff", "-q", "-m", "merge", "fleet/t-2")
        out = asyncio.run(tasks.cleanup("t-2"))
        self.assertFalse(out["branch_kept"])
        self.assertFalse(self.branch_exists())

    def _merge_then_autosave(self, path):
        git(self.repo, "checkout", "-q", "-b", "fleet/t-2")
        git(self.repo, "commit", "--allow-empty", "-q", "-m", "work")
        git(self.repo, "checkout", "-q", "main")
        git(self.repo, "merge", "--no-ff", "-q", "-m", "merge", "fleet/t-2")
        git(self.repo, "checkout", "-q", "fleet/t-2")
        (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / path).write_text("x")
        git(self.repo, "add", "-A", "-f")  # -f: the path may be gitignored; force it in
        git(self.repo, "commit", "-q", "-m", "fleet: work from task t-2")
        git(self.repo, "checkout", "-q", "main")

    def test_autosave_of_cache_file_after_merge_removed(self):
        self._merge_then_autosave(".vite/vitest/results.json")
        out = asyncio.run(tasks.cleanup("t-2"))
        self.assertFalse(out["branch_kept"])
        self.assertFalse(self.branch_exists())

    def test_autosave_of_real_file_after_merge_kept(self):
        self._merge_then_autosave("src/new.py")
        out = asyncio.run(tasks.cleanup("t-2"))
        self.assertTrue(out["branch_kept"])
        self.assertTrue(self.branch_exists())

    def test_autosave_after_main_moved_on_removed(self):
        self._merge_then_autosave("ui/.vite/vitest/results.json")
        (self.repo / "later.txt").write_text("l")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "main moves on")
        out = asyncio.run(tasks.cleanup("t-2"))
        self.assertFalse(out["branch_kept"])
        self.assertFalse(self.branch_exists())

    def test_autosave_plus_unmerged_commit_kept(self):
        self._merge_then_autosave(".vite/r.json")
        git(self.repo, "checkout", "-q", "fleet/t-2")
        (self.repo / "real.py").write_text("x")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "real work")
        git(self.repo, "checkout", "-q", "main")
        out = asyncio.run(tasks.cleanup("t-2"))
        self.assertTrue(out["branch_kept"])
        self.assertTrue(self.branch_exists())

    def test_autosave_of_node_modules_kept(self):
        (self.repo / ".gitignore").write_text("node_modules/\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "ignore node_modules")
        self._merge_then_autosave("node_modules/x.js")
        out = asyncio.run(tasks.cleanup("t-2"))
        self.assertTrue(out["branch_kept"])
        self.assertTrue(self.branch_exists())

    def test_single_autosave_with_cache_and_real_file_kept(self):
        self._merge_then_autosave(".vite/r.json")
        git(self.repo, "checkout", "-q", "fleet/t-2")
        (self.repo / "real.py").write_text("x")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "--amend", "-q", "--no-edit")
        git(self.repo, "checkout", "-q", "main")
        out = asyncio.run(tasks.cleanup("t-2"))
        self.assertTrue(out["branch_kept"])
        self.assertTrue(self.branch_exists())

    def test_cleanup_returns_the_task_view_with_job_and_top_level_branch_keys(self):
        git(self.repo, "branch", "fleet/t-2")
        out = asyncio.run(tasks.cleanup("t-2"))
        self.assertEqual(out["job"], {"id": "t-2"})
        self.assertEqual(out["state"], "done")  # the task view, not the runner's answer
        self.assertIs(out["branch_kept"], False)

    def test_cleanup_reason_is_at_top_level_and_not_inside_job(self):
        out = asyncio.run(tasks.cleanup("t-2"))
        self.assertEqual(out["reason"], "branch already deleted")
        self.assertNotIn("reason", out["job"])

    def test_cleanup_sets_cleaned_at_and_emits_one_event_when_run_twice(self):
        from store import db
        events = []
        tasks.emit = lambda *a, **k: events.append(a[1])
        with db() as c:
            c.execute("DELETE FROM tasks WHERE id='t-clean'")
            c.execute("INSERT INTO tasks (id,title,agent,prompt,mode,state,created_at,updated_at) "
                      "VALUES ('t-clean','t','claude','p','auto-edit','done',1,1)")

        def stored_cleaned_at():
            with db() as c:
                return c.execute("SELECT cleaned_at FROM tasks WHERE id='t-clean'").fetchone()[0]

        task_state.get_task = lambda _id: {"id": "t-clean", "state": "done", "title": "t", "repo": str(self.repo),
                                           "branch": "fleet/t-clean", "cleaned_at": stored_cleaned_at()}
        asyncio.run(tasks.cleanup("t-clean"))
        self.assertIsNotNone(stored_cleaned_at())
        asyncio.run(tasks.cleanup("t-clean"))
        self.assertEqual(events.count("task.cleaned_up"), 1)

    def test_cleanup_reports_cleaned_at_recorded_true_when_the_row_is_written(self):
        git(self.repo, "branch", "fleet/t-2")
        with mock.patch.object(tasks, "db", mock.MagicMock()):
            out = asyncio.run(tasks.cleanup("t-2"))
        self.assertIs(out["cleaned_at_recorded"], True)

    def test_cleanup_logs_and_reports_when_cleaned_at_cannot_be_recorded(self):
        import sqlite3
        git(self.repo, "branch", "fleet/t-2")
        events = []
        tasks.emit = lambda *a, **k: events.append(a[1])
        with mock.patch.object(tasks, "db", side_effect=sqlite3.OperationalError("database is locked")), \
                self.assertLogs(tasks.log, level="ERROR") as logged:
            out = asyncio.run(tasks.cleanup("t-2"))
        self.assertIs(out["cleaned_at_recorded"], False)
        self.assertNotIn("task.cleaned_up", events)
        self.assertIn("t-2", logged.output[0])

    def test_force_keeps_old_behaviour(self):
        git(self.repo, "branch", "fleet/t-2")
        out = asyncio.run(tasks.cleanup("t-2", force=True))
        self.assertNotIn("branch_kept", out)
        self.assertTrue(self.branch_exists())


if __name__ == "__main__":
    unittest.main()
