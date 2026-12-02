"""docs/SPEC-tasks-split.md T1-T6: tasks.py is the router plus a re-export facade over the task_* modules.
Run: uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_tasks_split.py
"""
import ast
import asyncio
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CTRL = ROOT / "master" / "controller"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(CTRL))
from tests.test_controller import TMP  # noqa: E402,F401  (sets up the controller test environment)

import tasks  # noqa: E402

MODULES = ["task_state", "task_nodes", "task_view", "task_git", "task_run", "task_admission"]


def defined_names(path: Path) -> set[str]:
    """Top-level names a module defines itself (def, class, assignment), not its imports."""
    out = set()
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                for n in ast.walk(target):
                    if isinstance(n, ast.Name):
                        out.add(n.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            out.add(node.target.id)
    return out


class TasksSplit(unittest.TestCase):
    def test_t1_facade_names_are_identical(self):
        mods = {m: __import__(m) for m in MODULES}
        owners = {m: defined_names(CTRL / f"{m}.py") for m in MODULES}
        self.assertTrue(tasks.__all__)
        for name in ("_locks", "_profile_is_pinned", "_branch_merged", "_branch_merged_ex"):
            self.assertIn(name, tasks.__all__)
        for name in tasks.__all__:
            definers = [m for m in MODULES if name in owners[m]]
            self.assertEqual(len(definers), 1, f"{name} defined in {definers}")
            self.assertIs(getattr(tasks, name), getattr(mods[definers[0]], name), name)

    def test_t2_one_lock_registry(self):
        import capacity
        import handoff
        import stall
        import task_state
        self.assertIs(tasks._locks, task_state._locks)
        for mod in (handoff, capacity, stall):
            self.assertIs(mod.tasks._locks, task_state._locks, mod.__name__)
        defining = [m for m in MODULES if "_locks" in defined_names(CTRL / f"{m}.py")]
        self.assertEqual(defining, ["task_state"])

    def test_t3_modules_import_alone_and_not_tasks(self):
        for m in MODULES:
            run = subprocess.run([sys.executable, "-c", f"import {m}"], cwd=CTRL, capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, f"{m}: {run.stderr[-400:]}")
            for node in ast.parse((CTRL / f"{m}.py").read_text()).body:  # module level only
                if isinstance(node, ast.Import):
                    self.assertNotIn("tasks", [a.name for a in node.names], m)
                elif isinstance(node, ast.ImportFrom):
                    self.assertNotEqual(node.module, "tasks", m)

    def test_t4_route_snapshot(self):
        want = json.loads((ROOT / "tests" / "fixtures" / "tasks_routes.json").read_text())
        have = sorted([sorted(r.methods or []), r.path, r.endpoint.__name__] for r in tasks.router.routes)
        self.assertEqual(have, want)

    def test_t5_patching_the_definer_reaches_moved_code(self):
        import task_nodes
        import task_run
        import task_state
        calls = []

        async def fake_call(node, method, path, body=None):
            calls.append((method, path))
            raise task_nodes.RunnerError(502, "down")

        task = {"id": "t-x", "agent": "claude", "prompt": "p", "mode": "read-only", "repo": "/r", "worktree": 0,
                "model": "m", "gate": None, "instructions": None, "policy": {}, "policy_hash": "h",
                "state": "starting", "runs": 0}
        with mock.patch.object(task_nodes, "runner_call", fake_call), \
                mock.patch.object(task_nodes, "node_of", return_value={}), \
                mock.patch.object(task_state, "update") as update:
            asyncio.run(task_run.start(task))
        self.assertEqual(calls, [("POST", "/jobs")])
        update.assert_called_once()

    def test_t6_line_counts(self):
        for m in MODULES:
            n = len((CTRL / f"{m}.py").read_text().splitlines())
            self.assertLessEqual(n, 800, f"{m}: {n} lines")
        n = len((CTRL / "tasks.py").read_text().splitlines())
        self.assertLess(n, 900, f"tasks.py: {n} lines")


if __name__ == "__main__":
    unittest.main()
