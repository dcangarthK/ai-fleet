"""T6 orchestrator session hook. Run: python3 tests/test_orchestrator_guard.py."""
import json
import importlib.util
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / ".claude" / "hooks" / "orchestrator_guard.py"


class OrchestratorGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def hook(self, payload, task=None, error=None):
        spec = importlib.util.spec_from_file_location("orchestrator_guard", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}, clear=False), \
             mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), \
             mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr), \
             mock.patch.object(module, "read_task", side_effect=error or (lambda _task_id: task)):
            code = module.main([])
        self.stderr = stderr.getvalue()
        return code, stdout.getvalue() + self.stderr

    def spawn(self, session, item, repo="/repo"):
        return self.hook({"session_id": session, "tool_name": "mcp__local-llm__spawn_task",
                          "tool_input": {"work_item": item, "repo": repo}})

    def test_refuses_second_work_item(self):
        self.assertEqual(self.spawn("s-1", "one")[0], 0)
        code, output = self.spawn("s-1", "two")
        self.assertEqual(code, 2)
        self.assertIn("this session already drives one; put_plan, then start a fresh session for two", output)

    def test_refuses_spawn_without_work_item(self):
        code, output = self.hook({"session_id": "s-1", "tool_name": "mcp__local-llm__spawn_task",
                                  "tool_input": {"repo": "/repo"}})
        self.assertEqual(code, 2)
        self.assertIn("name work_item", output)

    def test_refuses_spawn_after_second_compaction(self):
        self.assertEqual(self.spawn("s-1", "one")[0], 0)
        for _ in range(2):
            code, output = self.hook({"session_id": "s-1", "source": "compact"})
            self.assertEqual(code, 0)
        self.assertIn("put_plan and hand off to a fresh session", output)
        code, output = self.spawn("s-1", "one")
        self.assertEqual(code, 2)
        self.assertIn("put_plan, then start a fresh session", output)
        code, output = self.hook({"session_id": "s-1", "source": "compact"})
        self.assertEqual(code, 2)
        self.assertIn("has compacted twice", output)

    def test_refuses_other_live_repo_claim_and_allows_expired_claim(self):
        self.assertEqual(self.spawn("s-1", "one", "/claimed")[0], 0)
        code, output = self.spawn("s-2", "two", "/claimed")
        self.assertEqual(code, 2)
        self.assertIn("repo /claimed is claimed by session s-1", output)
        state = self.home / ".ai-fleet" / "orchestrator-sessions.json"
        contents = json.loads(state.read_text())
        contents["sessions"]["s-1"]["last_seen"] = 0
        state.write_text(json.dumps(contents))
        self.assertEqual(self.spawn("s-2", "two", "/claimed")[0], 0)

    def test_refuses_merge_with_failed_gate(self):
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-1"}, "cwd": str(ROOT)},
                                 task={"gate_result": {"state": "failed"}, "branch": "fleet/t-1"})
        self.assertEqual(code, 2)
        self.assertIn("gate did not pass", output)

    def test_allows_waived_merge_and_logs_it(self):
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash", "tool_input": {
            "command": 'FLEET_GATE_WAIVER="approved recovery" git merge fleet/t-1'}, "cwd": str(ROOT)},
                                 task={"gate_result": {"state": "failed"}, "branch": "fleet/t-1"})
        self.assertEqual(code, 0)
        self.assertIn("gate waiver recorded", output)
        self.assertIn("approved recovery", (self.home / ".ai-fleet" / "merge-waivers.log").read_text())

    def test_allows_branch_behind_main_with_warning(self):
        repo = Path(self.tmp.name) / "repo"
        repo.mkdir()
        for args in (("init", "-q", "-b", "main"), ("config", "user.email", "test@example.com"),
                     ("config", "user.name", "Test")):
            subprocess.run(["git", *args], cwd=repo, check=True)
        (repo / "file").write_text("one")
        subprocess.run(["git", "add", "file"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "initial"], cwd=repo, check=True)
        subprocess.run(["git", "branch", "fleet/t-1"], cwd=repo, check=True)
        (repo / "file").write_text("two")
        subprocess.run(["git", "commit", "-am", "main ahead", "-q"], cwd=repo, check=True)
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-1"}, "cwd": str(repo)},
                                 task={"gate_result": {"state": "passed"}, "branch": "fleet/t-1"})
        self.assertEqual(code, 0)
        self.assertIn("branch is behind main: run the gate on the merged tree before the next merge", output)

    def test_refuses_gate_run_on_a_different_branch_head(self):
        repo = Path(self.tmp.name) / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "--allow-empty", "-qm", "initial"], cwd=repo, check=True)
        subprocess.run(["git", "checkout", "-qb", "fleet/t-1"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "--allow-empty", "-qm", "task"], cwd=repo, check=True)
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-1"}, "cwd": str(repo)},
                                 task={"gate_result": {"state": "passed", "commit": "0" * 40},
                                       "branch": "fleet/t-1"})
        self.assertEqual(code, 2)
        self.assertIn("gate ran on a commit other", output)

    def test_refusals_go_to_stderr(self):
        code, _ = self.spawn("s-1", "")
        self.assertEqual(code, 2)
        self.assertIn("name work_item", self.stderr)

    def test_catches_merge_bypass_forms(self):
        for command in ('git merge --no-ff -m "merge t-1" fleet/t-1', "git merge -m msg fleet/t-1",
                        "git -C /repo merge fleet/t-1", "cd /x && git -c a=b merge --no-edit fleet/t-1",
                        "git merge -m 'unterminated fleet/t-1"):
            code, _ = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                 "tool_input": {"command": command}, "cwd": str(ROOT)},
                                task={"gate_result": {"state": "failed"}, "branch": "fleet/t-1"})
            self.assertEqual(code, 2, command)
            self.assertIn("gate did not pass for t-1", self.stderr)

    def test_ignores_non_merge_mentions(self):
        code, _ = self.hook({"session_id": "s-1", "tool_name": "Bash",
                             "tool_input": {"command": "git log fleet/t-1"}, "cwd": str(ROOT)},
                            task={"gate_result": {"state": "failed"}})
        self.assertEqual(code, 0)

    def test_project_settings_register_all_guard_hooks(self):
        settings = json.loads((ROOT / ".claude" / "settings.json").read_text())
        self.assertEqual(set(settings), {"hooks"})
        self.assertEqual(len(settings["hooks"]["PreToolUse"]), 2)
        self.assertIn("SessionStart", settings["hooks"])
        self.assertIn('"$CLAUDE_PROJECT_DIR/.claude/hooks/orchestrator_guard.py"', json.dumps(settings).replace('\\"', '"'))

    def test_allows_when_controller_is_down(self):
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-1"}, "cwd": str(ROOT)},
                                 error=OSError("down"))
        self.assertEqual(code, 0)
        self.assertIn("controller unavailable", output)


if __name__ == "__main__":
    unittest.main()
