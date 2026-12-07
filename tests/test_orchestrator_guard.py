"""T6 orchestrator session hook. Run: python3 tests/test_orchestrator_guard.py."""
import json
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / ".claude" / "hooks" / "orchestrator_guard.py"


class OrchestratorGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.now = 1_000_000.0

    def tearDown(self):
        self.tmp.cleanup()

    def hook(self, payload, task=None, error=None, liveness=None):
        spec = importlib.util.spec_from_file_location("orchestrator_guard", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}, clear=False), \
             mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), \
             mock.patch("sys.stdout", stdout), mock.patch("sys.stderr", stderr), \
             mock.patch.object(module, "clock", return_value=self.now), \
             mock.patch.object(module, "read_task", side_effect=error or (lambda _task_id: task)), \
             mock.patch.object(module, "read_item_liveness", side_effect=liveness or (lambda _item: None)):
            code = module.main([])
        self.stderr = stderr.getvalue()
        return code, stdout.getvalue() + self.stderr

    def spawn(self, session, item, repo="/repo", liveness=None):
        return self.hook({"session_id": session, "tool_name": "mcp__local-llm__spawn_task",
                          "tool_input": {"work_item": item, "repo": repo}}, liveness=liveness)

    def test_warns_once_when_a_session_names_a_second_work_item(self):
        self.assertEqual(self.spawn("s-1", "one")[0], 0)
        code, output = self.spawn("s-1", "two")
        self.assertEqual(code, 0)
        self.assertIn("one more compaction ends spawning; put_plan at the next batch boundary", output)
        code, output = self.spawn("s-1", "two")
        self.assertEqual((code, output), (0, ""))

    def test_stash_refuses_state_moving_forms_outside_builder_worktrees(self):
        for command in ("git stash", "git stash push", "git stash save", "git stash -u", "git stash -m wip",
                        "git stash --include-untracked", "git stash -k", "git stash drop", "git stash clear"):
            code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                      "tool_input": {"command": command}, "cwd": "/owner/repo"})
            self.assertEqual(code, 2, command)
            self.assertIn("commit to a branch or use a worktree; the owner's edits are not moved", output)

    def test_stash_allows_inspection_and_builder_worktrees(self):
        builder_repo = self.home / ".ai-fleet" / "worktrees" / "t-1"
        for command, cwd in (("git stash list", "/owner/repo"), ("git stash show", "/owner/repo"),
                             ("git stash pop", "/owner/repo"), ("git stash apply", "/owner/repo"),
                             ("git stash branch topic", "/owner/repo"), ("git stash pop", str(builder_repo))):
            code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                      "tool_input": {"command": command}, "cwd": cwd})
            self.assertEqual((code, output), (0, ""), command)

    def test_refuses_owner_edits_for_live_builder_worktrees(self):
        builder_file = self.home / ".ai-fleet" / "worktrees" / "t-1" / "file.py"
        for state in ("working", "queued", "starting"):
            task = {"state": state}
            for payload in (
                {"tool_name": "Write", "tool_input": {"file_path": str(builder_file)}},
                {"tool_name": "Edit", "tool_input": {"file_path": str(builder_file)}},
                {"tool_name": "Bash", "tool_input": {"command": "git -C " + str(builder_file) + " add file.py"}},
                {"tool_name": "Bash", "tool_input": {"command": "git -C " + str(builder_file) + " commit -m x"}},
                {"tool_name": "Bash", "tool_input": {"command": "git -C " + str(builder_file) + " merge topic"}},
                {"tool_name": "Bash", "tool_input": {"command": "git -C " + str(builder_file) + " rebase main"}},
                {"tool_name": "Bash", "tool_input": {"command": "git -C " + str(builder_file) + " reset --hard"}},
                {"tool_name": "Bash", "tool_input": {"command": "git -C " + str(builder_file) + " checkout -- file.py"}},
            ):
                code, output = self.hook({"session_id": "s-1", **payload}, task=task)
                self.assertEqual(code, 2, payload)
                self.assertIn(f"builder worktree t-1 is {state}; do not edit it", output)

    def test_allows_builder_session_to_edit_its_own_live_worktree(self):
        builder_file = self.home / ".ai-fleet" / "worktrees" / "t-1" / "file.py"
        for payload in (
            {"tool_name": "Write", "tool_input": {"file_path": str(builder_file)}, "cwd": str(builder_file)},
            {"tool_name": "Bash", "tool_input": {"command": "git add file.py"}, "cwd": str(builder_file)},
            {"tool_name": "Bash", "tool_input": {"command": "git stash"}, "cwd": str(builder_file)},
        ):
            self.assertEqual(self.hook({"session_id": "s-1", **payload}, task={"state": "working"}), (0, ""))

    def test_refuses_bypasses_and_other_state_moving_git_operations(self):
        builder = self.home / ".ai-fleet" / "worktrees" / "t-1"
        builder_text = str(builder)
        cases = (
            "git -C $HOME/.ai-fleet/worktrees/t-1 add file.py",
            "git -C ~/.ai-fleet/worktrees/t-1 add file.py",
            f"cd {builder_text} && git add file.py",
            f"sh -c 'git -C {builder_text} add file.py'",
            f"eval 'git -C {builder_text} clean -fd'",
            f"echo ok & git -C {builder_text} restore file.py",
            f"git log && git -C {builder_text} switch topic",
            f"git --work-tree {builder_text} --git-dir /tmp/other add file.py",
            f"git --git-dir {builder_text}/.git add file.py",
            f"git -C {builder_text} cherry-pick deadbeef",
            f"git -C {builder_text} am patch.mbox",
        )
        for command in cases:
            code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                      "tool_input": {"command": command}, "cwd": "/owner/repo"},
                                     task={"state": "working"})
            self.assertEqual(code, 2, command)
            self.assertIn("builder worktree t-1 is working; do not edit it", output)

    def test_refuses_live_worktree_stash_and_shell_state_operations(self):
        builder = self.home / ".ai-fleet" / "worktrees" / "t-1"
        cases = (
            "git -C ~/.ai-fleet/worktrees/t-1 stash",
            "git -C ~/.ai-fleet/worktrees/t-1 stash pop",
            f"cd {builder} && rm file.py",
            f"git -C {builder} apply patch.diff",
            f"git -C {builder} pull",
        )
        for command in cases:
            code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                      "tool_input": {"command": command}, "cwd": "/owner/repo"},
                                     task={"state": "working"})
            self.assertEqual(code, 2, command)
            self.assertIn("builder worktree t-1 is working; do not edit it", output)

    def test_refuses_parser_evasion_of_live_worktree_protection(self):
        builder = self.home / ".ai-fleet" / "worktrees" / "t-1"
        cases = (
            f"(cd {builder} && git commit -am x)",
            f"bash -lc 'git -C {builder} commit -am x'",
            f"zsh -c 'git -C {builder} commit -am x'",
            f"pushd {builder} && git commit -am x",
            f"GIT_WORK_TREE={builder} git checkout -- .",
            f"GIT_DIR={builder}/.git git commit -am x",
            f"cd {builder} && git commit -am x #'",
        )
        for command in cases:
            code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                      "tool_input": {"command": command}, "cwd": "/owner/repo"},
                                     task={"state": "working"})
            self.assertEqual(code, 2, command)
            self.assertIn("builder worktree t-1 is working; do not edit it", output)

    def test_refuses_case_variant_of_a_builder_worktree_path(self):
        builder_file = self.home / ".ai-fleet" / "worktrees" / "t-1" / "file.py"
        code, output = self.hook({"session_id": "s-1", "tool_name": "Write", "tool_input": {
            "file_path": str(builder_file).upper()}}, task={"state": "working"})
        self.assertEqual(code, 2)
        self.assertIn("builder worktree t-1 is working; do not edit it", output)

    def test_allows_edits_outside_live_builder_worktrees_and_after_settlement(self):
        builder_file = self.home / ".ai-fleet" / "worktrees" / "t-1" / "file.py"
        cases = (
            ({"tool_name": "Write", "tool_input": {"file_path": str(builder_file)}}, {"state": "done"}),
            ({"tool_name": "Edit", "tool_input": {"file_path": "/owner/repo/file.py"}}, {"state": "working"}),
            ({"tool_name": "Bash", "tool_input": {"command": "git add file.py"},
              "cwd": str(builder_file)}, {"state": "blocked"}),
        )
        for payload, task in cases:
            self.assertEqual(self.hook({"session_id": "s-1", **payload}, task=task), (0, ""))

    def test_allowed_write_does_not_persist_session_state(self):
        code, output = self.hook({"session_id": "s-1", "tool_name": "Write",
                                  "tool_input": {"file_path": "/owner/repo/file.py"}})
        self.assertEqual((code, output), (0, ""))
        self.assertFalse((self.home / ".ai-fleet" / "orchestrator-sessions.json").exists())

    def test_refuses_builder_worktree_edits_when_controller_is_unavailable(self):
        builder_file = self.home / ".ai-fleet" / "worktrees" / "t-1" / "file.py"
        code, output = self.hook({"session_id": "s-1", "tool_name": "Write",
                                  "tool_input": {"file_path": str(builder_file)}}, error=OSError("down"))
        self.assertEqual(code, 2)
        self.assertIn("cannot verify builder worktree t-1", output)

    def test_allows_non_task_path_under_worktrees_when_controller_is_unavailable(self):
        scratch_file = self.home / ".ai-fleet" / "worktrees" / "scratch" / "file.py"
        self.assertEqual(self.hook({"session_id": "s-1", "tool_name": "Write",
                                    "tool_input": {"file_path": str(scratch_file)}}, error=OSError("down")),
                         (0, ""))

    def test_first_compaction_warns_without_refusing(self):
        code, output = self.hook({"session_id": "s-1", "source": "compact"})
        self.assertEqual(code, 0)
        self.assertIn("one more compaction ends spawning; put_plan at the next batch boundary", output)

    def test_second_work_item_notice_records_the_claim_and_respects_compaction_stop(self):
        self.assertEqual(self.spawn("s-1", "one")[0], 0)
        code, output = self.spawn("s-1", "two")
        self.assertEqual(code, 0)
        self.assertIn("one more compaction ends spawning", output)
        state = json.loads((self.home / ".ai-fleet" / "orchestrator-sessions.json").read_text())
        self.assertEqual(state["sessions"]["s-1"]["work_item"], "two")
        self.assertEqual(state["items"]["/repo\ntwo"]["session"], "s-1")
        for _ in range(2):
            self.hook({"session_id": "s-1", "source": "compact"})
        code, _ = self.spawn("s-1", "three")
        self.assertEqual(code, 2)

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

    def test_acceptance_1_claims_are_scoped_to_repo_and_work_item(self):
        self.assertEqual(self.spawn("s-1", "one", "/claimed")[0], 0)
        code, output = self.spawn("s-2", "two", "/claimed")
        self.assertEqual((0, ""), (code, output))
        code, output = self.spawn("s-3", "one", "/claimed")
        self.assertEqual(code, 2)
        self.assertIn("work item one in /claimed is driven by session s-1", output)

    def test_acceptance_2_compacted_session_does_not_hold_item_claim(self):
        self.assertEqual(self.spawn("s-1", "X")[0], 0)
        for _ in range(2):
            self.hook({"session_id": "s-1", "source": "compact"})
        self.assertEqual(self.spawn("s-2", "X")[0], 0)
        state = json.loads((self.home / ".ai-fleet" / "orchestrator-sessions.json").read_text())
        self.assertGreater(state["items"]["/repo\nX"]["token"], 1)

    def test_acceptance_3_merge_must_belong_to_item_holder(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        self.assertEqual(self.spawn("s-b", "Y")[0], 0)
        task_x = {"work_item": "X", "gate_result": {"state": "passed", "commit": "x"},
                  "review": {"verdict": "APPROVE", "by": "t-review", "commit": "x"}}
        code, output = self.hook({"session_id": "s-b", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-x"}, "cwd": "/repo"}, task=task_x)
        self.assertEqual(code, 2)
        self.assertIn("work item X in /repo is driven by session s-a", output)
        task_y = {"work_item": "Y", "gate_result": {"state": "passed", "commit": "y"},
                  "review": {"verdict": "APPROVE", "by": "t-review", "commit": "y"}}
        self.assertEqual(self.hook({"session_id": "s-b", "tool_name": "Bash",
                                    "tool_input": {"command": "FLEET_REVIEW_WAIVER=fixture git merge fleet/t-y"},
                                    "cwd": "/repo"}, task=task_y)[0], 0)

    def test_acceptance_4_repo_merge_lease_expires_after_five_minutes(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        self.assertEqual(self.spawn("s-b", "Y")[0], 0)
        task_x = {"work_item": "X", "gate_result": {"state": "passed", "commit": "x"},
                  "review": {"verdict": "APPROVE", "by": "t-review", "commit": "x"}}
        task_y = {"work_item": "Y", "gate_result": {"state": "passed", "commit": "y"},
                  "review": {"verdict": "APPROVE", "by": "t-review", "commit": "y"}}
        self.assertEqual(self.hook({"session_id": "s-a", "tool_name": "Bash",
                                    "tool_input": {"command": "FLEET_REVIEW_WAIVER=fixture git merge fleet/t-x"},
                                    "cwd": "/repo"}, task=task_x)[0], 0)
        self.now += 120
        code, output = self.hook({"session_id": "s-b", "tool_name": "Bash",
                                  "tool_input": {"command": "FLEET_REVIEW_WAIVER=fixture git merge fleet/t-y"},
                                  "cwd": "/repo"}, task=task_y)
        self.assertEqual(code, 2)
        self.assertIn("repo /repo is being merged by session s-a; retry after", output)
        self.now += 240
        self.assertEqual(self.hook({"session_id": "s-b", "tool_name": "Bash",
                                    "tool_input": {"command": "FLEET_REVIEW_WAIVER=fixture git merge fleet/t-y"},
                                    "cwd": "/repo"}, task=task_y)[0], 0)

    def test_acceptance_5_blocked_item_claim_survives_idle_expiry(self):
        blocked = lambda _item: {"active": False, "blocked": True}
        self.assertEqual(self.spawn("s-a", "X", liveness=blocked)[0], 0)
        self.now += 40 * 60
        code, _ = self.spawn("s-b", "X", liveness=blocked)
        self.assertEqual(code, 2)
        self.assertEqual(self.spawn("s-b", "Y", liveness=blocked)[0], 0)

    def test_acceptance_6_takeover_fences_old_holder_even_with_waiver(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        self.now += 40 * 60
        self.assertEqual(self.spawn("s-b", "X")[0], 0)
        task = {"work_item": "X", "gate_result": {"state": "passed", "commit": "x"},
                "review": {"verdict": "APPROVE", "by": "t-review", "commit": "x"}}
        code, output = self.hook({"session_id": "s-a", "tool_name": "Bash", "tool_input": {
            "command": 'FLEET_GATE_WAIVER="reason" git merge fleet/t-x'}, "cwd": "/repo"}, task=task)
        self.assertEqual(code, 2)
        self.assertIn("work item X was taken over by session s-b", output)
        self.assertEqual(self.hook({"session_id": "s-b", "tool_name": "Bash",
                                    "tool_input": {"command": "FLEET_REVIEW_WAIVER=fixture git merge fleet/t-x"},
                                    "cwd": "/repo"}, task=task)[0], 0)

    def test_acceptance_7_explicit_release_allows_handover_only_for_own_item(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        self.assertEqual(self.hook({"session_id": "s-a", "tool_name": "Bash",
                                    "tool_input": {"command": "FLEET_CLAIM_RELEASE=Y true"}})[0], 0)
        self.assertEqual(self.spawn("s-b", "X")[0], 2)
        self.assertEqual(self.hook({"session_id": "s-a", "tool_name": "Bash",
                                    "tool_input": {"command": "FLEET_CLAIM_RELEASE=X true"}})[0], 0)
        self.assertEqual(self.spawn("s-b", "X")[0], 0)

    def test_release_marker_does_not_bypass_a_failed_gate(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        code, output = self.hook({"session_id": "s-a", "tool_name": "Bash", "tool_input": {
            "command": "FLEET_CLAIM_RELEASE=X git merge fleet/t-x"}, "cwd": "/repo"},
                                 task={"work_item": "X", "gate_result": {"state": "failed"}})
        self.assertEqual(code, 2)
        self.assertIn("gate did not pass for t-x", output)

    def test_release_handover_fences_the_old_holder_merge(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        self.assertEqual(self.hook({"session_id": "s-a", "tool_name": "Bash",
                                    "tool_input": {"command": "FLEET_CLAIM_RELEASE=X true"}})[0], 0)
        self.assertEqual(self.spawn("s-b", "X")[0], 0)
        code, output = self.hook({"session_id": "s-a", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-x"}, "cwd": "/repo"},
                                 task={"work_item": "X", "gate_result": {"state": "passed", "commit": "x"}})
        self.assertEqual(code, 2)
        self.assertIn("work item X was taken over by session s-b", output)

    def test_released_claim_still_fences_a_superseded_holder(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        self.now += 40 * 60
        self.assertEqual(self.spawn("s-b", "X")[0], 0)
        self.assertEqual(self.hook({"session_id": "s-b", "tool_name": "Bash",
                                    "tool_input": {"command": "FLEET_CLAIM_RELEASE=X true"}})[0], 0)
        code, output = self.hook({"session_id": "s-a", "tool_name": "Bash", "tool_input": {
            "command": 'FLEET_GATE_WAIVER="reason" git merge fleet/t-x'}, "cwd": "/repo"},
                                 task={"work_item": "X", "gate_result": {"state": "failed"}})
        self.assertEqual(code, 2)
        self.assertIn("work item X was claimed again after this session's claim and released at", output)
        self.assertIn("re-read main and the plan before merging", output)

    def test_superseded_holder_cannot_merge_another_item_to_bypass_the_fence(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        self.now += 40 * 60
        self.assertEqual(self.spawn("s-b", "X")[0], 0)
        self.assertEqual(self.hook({"session_id": "s-b", "tool_name": "Bash",
                                    "tool_input": {"command": "FLEET_CLAIM_RELEASE=X true"}})[0], 0)
        self.assertEqual(self.spawn("s-a", "Y")[0], 0)
        code, output = self.hook({"session_id": "s-a", "tool_name": "Bash", "tool_input": {
            "command": 'FLEET_GATE_WAIVER="reason" FLEET_REVIEW_WAIVER="fixture" git merge fleet/t-x'},
            "cwd": "/repo"}, task={"work_item": "X", "gate_result": {"state": "failed"}})
        self.assertEqual(code, 2)
        self.assertIn("work item X was claimed again after this session's claim and released at", output)

    def test_session_that_reclaims_after_release_is_not_fenced(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        self.now += 40 * 60
        self.assertEqual(self.spawn("s-b", "X")[0], 0)
        self.assertEqual(self.hook({"session_id": "s-b", "tool_name": "Bash",
                                    "tool_input": {"command": "FLEET_CLAIM_RELEASE=X true"}})[0], 0)
        self.assertEqual(self.spawn("s-a", "Y")[0], 0)
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        code, output = self.hook({"session_id": "s-a", "tool_name": "Bash", "tool_input": {
            "command": 'FLEET_GATE_WAIVER="reason" FLEET_REVIEW_WAIVER="fixture" git merge fleet/t-x'},
            "cwd": "/repo"}, task={"work_item": "X", "gate_result": {"state": "failed"}})
        self.assertEqual(code, 0)
        self.assertEqual(output.strip(), "gate and review waivers recorded")

    def test_non_integer_item_token_does_not_fence_or_raise(self):
        state = self.home / ".ai-fleet" / "orchestrator-sessions.json"
        state.parent.mkdir()
        state.write_text(json.dumps({"sessions": {"s-a": {"repo": "/repo", "work_item": "X", "token": 1,
                                                         "last_seen": self.now}},
                                     "items": {"/repo\nX": {"session": None, "token": "2", "since": self.now}},
                                     "repos": {}}))
        code, output = self.hook({"session_id": "s-a", "tool_name": "Bash", "tool_input": {
            "command": 'FLEET_GATE_WAIVER="reason" FLEET_REVIEW_WAIVER="fixture" git merge fleet/t-x'},
            "cwd": "/repo"}, task={"work_item": "X", "gate_result": {"state": "failed"}})
        self.assertEqual(code, 0)
        self.assertEqual(output.strip(), "gate and review waivers recorded")

    def test_state_without_items_entry_allows_own_item_as_before(self):
        state = self.home / ".ai-fleet" / "orchestrator-sessions.json"
        state.parent.mkdir()
        state.write_text(json.dumps({"sessions": {"s-a": {"repo": "/repo", "work_item": "X", "token": 1,
                                                         "last_seen": self.now}}}))
        code, output = self.hook({"session_id": "s-a", "tool_name": "Bash", "tool_input": {
            "command": 'FLEET_GATE_WAIVER="reason" FLEET_REVIEW_WAIVER="fixture" git merge fleet/t-x'},
            "cwd": "/repo"}, task={"work_item": "X", "gate_result": {"state": "failed"}})
        self.assertEqual(code, 0)
        self.assertEqual(output.strip(), "gate and review waivers recorded")

    def test_session_that_released_its_own_claim_with_equal_token_is_not_fenced(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        self.assertEqual(self.hook({"session_id": "s-a", "tool_name": "Bash",
                                    "tool_input": {"command": "FLEET_CLAIM_RELEASE=X true"}})[0], 0)
        code, output = self.hook({"session_id": "s-a", "tool_name": "Bash", "tool_input": {
            "command": 'FLEET_GATE_WAIVER="reason" FLEET_REVIEW_WAIVER="fixture" git merge fleet/t-x'},
            "cwd": "/repo"}, task={"work_item": "X", "gate_result": {"state": "failed"}})
        self.assertEqual(code, 0)
        self.assertEqual(output.strip(), "gate and review waivers recorded")

    def test_acceptance_8_refused_attempts_do_not_renew_claims(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        for minutes in (5, 10, 20):
            self.now = 1_000_000 + minutes * 60
            self.assertEqual(self.spawn("s-b", "X")[0], 2)
        self.now = 1_000_000 + 40 * 60
        self.assertEqual(self.spawn("s-b", "X")[0], 0)

    def test_refused_merge_does_not_renew_its_item_claim(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        state_path = self.home / ".ai-fleet" / "orchestrator-sessions.json"
        before = json.loads(state_path.read_text())["sessions"]["s-a"]["last_seen"]
        self.now += 60
        self.assertEqual(self.hook({"session_id": "s-a", "tool_name": "Bash",
                                    "tool_input": {"command": "git merge fleet/t-x"}, "cwd": "/repo"},
                                   task={"work_item": "X", "gate_result": {"state": "failed"}})[0], 2)
        after = json.loads(state_path.read_text())["sessions"]["s-a"]["last_seen"]
        self.assertEqual(before, after)

    def test_second_item_notice_renews_and_records_its_claim(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        state_path = self.home / ".ai-fleet" / "orchestrator-sessions.json"
        before = json.loads(state_path.read_text())["sessions"]["s-a"]["last_seen"]
        self.now += 60
        self.assertEqual(self.spawn("s-a", "Y")[0], 0)
        after = json.loads(state_path.read_text())["sessions"]["s-a"]["last_seen"]
        self.assertEqual(after, self.now)
        self.assertGreater(after, before)

    def test_acceptance_9_controller_failure_fails_open_for_item_check_and_is_logged(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        code, output = self.hook({"session_id": "s-b", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-x"}, "cwd": "/repo"},
                                 error=OSError("down"))
        self.assertEqual(code, 0)
        self.assertIn("controller unavailable", output)

    def test_controller_failure_during_spawn_liveness_fails_open_and_logs(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        self.now += 40 * 60
        self.assertEqual(self.spawn("s-b", "X", liveness=OSError("down"))[0], 0)
        self.assertIn("controller unavailable while checking X",
                      (self.home / ".ai-fleet" / "orchestrator-guard.log").read_text())

    def test_item_liveness_keeps_active_tasks_when_plan_is_missing(self):
        spec = importlib.util.spec_from_file_location("orchestrator_guard_liveness", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        tasks_response = mock.MagicMock()
        tasks_response.__enter__.return_value.read.return_value = b'[{"state":"working"}]'
        missing_plan = HTTPError("http://controller/api/plan/X", 404, "missing", None, None)
        with mock.patch.object(module, "urlopen", side_effect=[tasks_response, missing_plan]):
            self.assertEqual(module.read_item_liveness("X"), {"active": True, "blocked": False})

    def test_controller_down_merge_still_obeys_repo_lease(self):
        self.assertEqual(self.hook({"session_id": "s-a", "tool_name": "Bash",
                                    "tool_input": {"command": "git merge fleet/t-x"}, "cwd": "/repo"},
                                   error=OSError("down"))[0], 0)
        code, output = self.hook({"session_id": "s-b", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-y"}, "cwd": "/repo"},
                                 error=OSError("down"))
        self.assertEqual(code, 2)
        self.assertIn("repo /repo is being merged by session s-a", output)

    def test_acceptance_10_current_state_format_loads_and_scopes_item_claim(self):
        state = self.home / ".ai-fleet" / "orchestrator-sessions.json"
        state.parent.mkdir()
        state.write_text(json.dumps({"sessions": {"s-a": {"repo": "/repo", "work_item": "X",
                                                     "last_seen": self.now}},
                                    "items": {"/repo\nX": {"session": "s-a", "token": 1, "since": self.now}},
                                    "repos": {}}))
        self.assertEqual(self.spawn("s-b", "Y")[0], 0)
        self.assertEqual(self.spawn("s-b", "X")[0], 2)

    def test_old_state_format_loads_and_scopes_its_own_item_only(self):
        state = self.home / ".ai-fleet" / "orchestrator-sessions.json"
        state.parent.mkdir()
        state.write_text(json.dumps({"sessions": {"s-a": {"repo": "/repo", "work_item": "X",
                                                     "compactions": 0, "last_seen": self.now}}}))
        self.assertEqual(self.spawn("s-b", "Y")[0], 0)
        self.assertEqual(self.spawn("s-c", "X")[0], 2)

    def test_local_token_fences_old_holder_when_controller_is_down(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        self.now += 40 * 60
        self.assertEqual(self.spawn("s-b", "X")[0], 0)
        code, output = self.hook({"session_id": "s-a", "tool_name": "Bash", "tool_input": {
            "command": 'FLEET_GATE_WAIVER="reason" git merge fleet/t-x'}, "cwd": "/repo"}, error=OSError("down"))
        self.assertEqual(code, 2)
        self.assertIn("work item X was taken over by session s-b", output)

    def test_acceptance_11_existing_compaction_rule_remains_enforced(self):
        self.assertEqual(self.spawn("s-a", "X")[0], 0)
        for _ in range(2):
            self.hook({"session_id": "s-a", "source": "compact"})
        self.assertEqual(self.spawn("s-a", "X")[0], 2)

    def test_refuses_merge_with_failed_gate(self):
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-1"}, "cwd": str(ROOT)},
                                 task={"gate_result": {"state": "failed"}, "branch": "fleet/t-1",
                                       "review": {"verdict": "APPROVE", "by": "t-review", "commit": "x"}})
        self.assertEqual(code, 2)
        self.assertIn("gate did not pass", output)

    def test_allows_waived_merge_and_logs_it(self):
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash", "tool_input": {
            "command": 'FLEET_GATE_WAIVER="approved recovery" FLEET_REVIEW_WAIVER=fixture git merge fleet/t-1'},
            "cwd": str(ROOT)},
                                 task={"gate_result": {"state": "failed"}, "branch": "fleet/t-1",
                                       "review": {"verdict": "APPROVE", "by": "t-review", "commit": "x"}})
        self.assertEqual(code, 0)
        self.assertIn("gate and review waivers recorded", output)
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
        head = subprocess.run(["git", "rev-parse", "fleet/t-1"], cwd=repo, capture_output=True, text=True,
                              check=True).stdout.strip()
        (repo / "file").write_text("two")
        subprocess.run(["git", "commit", "-am", "main ahead", "-q"], cwd=repo, check=True)
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-1"}, "cwd": str(repo)},
                                 task={"gate_result": {"state": "passed", "commit": head}, "branch": "fleet/t-1",
                                       "review": {"verdict": "APPROVE", "by": "t-review", "commit": head}})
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

    def task_repo(self):
        repo = Path(self.tmp.name) / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "--allow-empty", "-qm", "initial"], cwd=repo, check=True)
        subprocess.run(["git", "checkout", "-qb", "fleet/t-1"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "--allow-empty", "-qm", "task"], cwd=repo, check=True)
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True,
                              check=True).stdout.strip()
        return repo, head

    def test_allows_gate_run_on_the_branch_head(self):
        repo, head = self.task_repo()
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-1"}, "cwd": str(repo)},
                                 task={"gate_result": {"state": "passed", "commit": head}, "branch": "fleet/t-1",
                                       "review": {"verdict": "APPROVE", "by": "t-review", "commit": head}})
        self.assertEqual((0, ""), (code, output))

    def test_refuses_merge_after_changes_review(self):
        repo, head = self.task_repo()

        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-1"}, "cwd": str(repo)},
                                 task={"gate_result": {"state": "passed", "commit": head}, "branch": "fleet/t-1",
                                       "review": {"verdict": "CHANGES", "by": "t-review", "commit": head}})

        self.assertEqual(code, 2)
        self.assertIn("review verdict is CHANGES", output)

    def test_refuses_merge_without_a_review_record(self):
        repo, head = self.task_repo()

        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-1"}, "cwd": str(repo)},
                                 task={"gate_result": {"state": "passed", "commit": head}, "branch": "fleet/t-1"})

        self.assertEqual(code, 2)
        self.assertIn("no review recorded", output)

    def test_refuses_merge_after_approval_on_an_older_commit(self):
        repo, head = self.task_repo()

        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-1"}, "cwd": str(repo)},
                                 task={"gate_result": {"state": "passed", "commit": head}, "branch": "fleet/t-1",
                                       "review": {"verdict": "APPROVE", "by": "t-review", "commit": "0" * 40}})

        self.assertEqual(code, 2)
        self.assertIn("reviewed commit is not the head", output)

    def test_review_waiver_allows_merge_and_is_recorded(self):
        repo, head = self.task_repo()

        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash", "tool_input": {
            "command": 'FLEET_REVIEW_WAIVER="review ran in session" git merge fleet/t-1'}, "cwd": str(repo)},
                                 task={"gate_result": {"state": "passed", "commit": head}, "branch": "fleet/t-1",
                                       "review": {"verdict": "none", "by": "t-review", "commit": head}})

        self.assertEqual(code, 0)
        self.assertIn("review waiver recorded", output)
        self.assertIn("review ran in session", (self.home / ".ai-fleet" / "merge-waivers.log").read_text())

    def test_empty_or_blank_review_waiver_is_refused(self):
        repo, head = self.task_repo()
        task = {"gate_result": {"state": "passed", "commit": head}, "branch": "fleet/t-1",
                "review": {"verdict": "none", "by": "t-review", "commit": head}}

        for waiver in ('FLEET_REVIEW_WAIVER= git merge fleet/t-1', 'FLEET_REVIEW_WAIVER=" " git merge fleet/t-1'):
            code, output = self.hook({"session_id": "s-1", "tool_name": "Bash", "tool_input": {"command": waiver},
                                      "cwd": str(repo)}, task=task)

            self.assertEqual(code, 2)
            self.assertIn("review verdict is none", output)

    def test_review_waiver_inside_a_commit_message_is_refused(self):
        repo, head = self.task_repo()
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash", "tool_input": {
            "command": 'git merge -m "FLEET_REVIEW_WAIVER=not-a-waiver" fleet/t-1'}, "cwd": str(repo)},
                                 task={"gate_result": {"state": "passed", "commit": head}, "branch": "fleet/t-1",
                                       "review": {"verdict": "none", "by": "t-review", "commit": head}})

        self.assertEqual(code, 2)
        self.assertIn("review verdict is none", output)

    def test_review_waiver_does_not_waive_a_failed_gate(self):
        repo, _head = self.task_repo()
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash", "tool_input": {
            "command": 'FLEET_REVIEW_WAIVER="review ran" git merge fleet/t-1'}, "cwd": str(repo)},
                                 task={"gate_result": {"state": "failed"}, "branch": "fleet/t-1"})

        self.assertEqual(code, 2)
        self.assertIn("gate did not pass", output)

    def test_both_waivers_are_recorded(self):
        repo, _head = self.task_repo()
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash", "tool_input": {
            "command": 'FLEET_GATE_WAIVER="gate reason" FLEET_REVIEW_WAIVER="review reason" git merge fleet/t-1'},
                                 "cwd": str(repo)}, task={"gate_result": {"state": "failed"}, "branch": "fleet/t-1"})

        self.assertEqual(code, 0)
        self.assertIn("gate and review waivers recorded", output)
        records = (self.home / ".ai-fleet" / "merge-waivers.log").read_text()
        self.assertIn("gate reason", records)
        self.assertIn("review reason", records)

    def test_refuses_unknown_gate_commit(self):
        repo, _head = self.task_repo()
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-1"}, "cwd": str(repo)},
                                 task={"gate_result": {"state": "passed"}, "branch": "fleet/t-1"})
        self.assertEqual(code, 2)
        self.assertIn('gate commit unknown for t-1 (gate ran before the runner recorded commits): '
                      're-run the gate, or set FLEET_GATE_WAIVER="<reason>"', self.stderr)

    def test_lock_not_held_during_controller_call_on_merge(self):
        import fcntl
        repo, head = self.task_repo()
        lock_path = self.home / ".ai-fleet" / "orchestrator-sessions.lock"
        seen = []

        def read_task(_task_id):
            with open(lock_path, "a+") as handle:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if the hook holds it
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            seen.append(True)
            return {"gate_result": {"state": "passed", "commit": head}, "branch": "fleet/t-1",
                    "review": {"verdict": "APPROVE", "by": "t-review", "commit": head}}

        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge fleet/t-1"}, "cwd": str(repo)},
                                 error=read_task)
        self.assertEqual([True], seen)
        self.assertEqual((0, ""), (code, output))

    def run_hook_process(self, payload):
        env = dict(os.environ, HOME=str(self.home))
        return subprocess.Popen([sys.executable, str(HOOK)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env), json.dumps(payload)

    def test_concurrent_claims_of_one_repo_allow_distinct_items(self):
        spec = importlib.util.spec_from_file_location("orchestrator_guard_lock", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}, clear=False):
            held = module.acquire_lock()
        procs = []
        try:
            for session in ("s-1", "s-2"):
                procs.append(self.run_hook_process({"session_id": session, "tool_name": "mcp__local-llm__spawn_task",
                                                    "tool_input": {"work_item": "item-" + session,
                                                                   "repo": "/repo"}}))
            for (proc, data) in procs:
                proc.stdin.write(data)
                proc.stdin.close()
            import time
            time.sleep(0.4)  # both hooks are now waiting on the held lock
        finally:
            held.close()
        codes = sorted(proc.wait(timeout=10) for proc, _ in procs)
        for proc, _ in procs:
            proc.stdout.close()
            proc.stderr.close()
        self.assertEqual([0, 0], codes)

    def test_lock_timeout_fails_open(self):
        spec = importlib.util.spec_from_file_location("orchestrator_guard_lock2", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.spawn("s-1", "item-1")
        with mock.patch.dict(os.environ, {"HOME": str(self.home)}, clear=False):
            held = module.acquire_lock()
        try:
            proc, data = self.run_hook_process({"session_id": "s-2", "tool_name": "mcp__local-llm__spawn_task",
                                                "tool_input": {"work_item": "item-2", "repo": "/repo"}})
            out, _err = proc.communicate(data, timeout=10)
        finally:
            held.close()
        self.assertEqual(0, proc.returncode)
        self.assertIn("lock unavailable", (self.home / ".ai-fleet" / "orchestrator-guard.log").read_text())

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

    def test_ignores_read_only_git_merge_base(self):
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash", "tool_input": {
            "command": "git merge-base --is-ancestor deadbeef fleet/t-1"}, "cwd": str(ROOT)},
                                 task={"gate_result": {"state": "failed"}})
        self.assertEqual((code, output), (0, ""))

    def test_catches_unparsable_merge_but_not_merge_base(self):
        merge = "git -C ~/repo merge --no-ff fleet/t-1 #'"
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": merge}, "cwd": str(ROOT)},
                                 task={"gate_result": {"state": "failed"}, "branch": "fleet/t-1"})
        self.assertEqual(code, 2)
        self.assertIn("gate did not pass for t-1", output)
        merge_base = "git merge-base --is-ancestor deadbeef fleet/t-1 #'"
        self.assertEqual(self.hook({"session_id": "s-1", "tool_name": "Bash",
                                    "tool_input": {"command": merge_base}, "cwd": str(ROOT)},
                                   task={"gate_result": {"state": "failed"}}), (0, ""))

    def test_refuses_indirect_fleet_merge_without_a_parsed_target(self):
        for command, ref in (("g=git; $g merge fleet/t-abc", "fleet/t-abc"),
                             ("git_cmd=git; ${git_cmd} merge --no-ff fleet/t-xyz", "fleet/t-xyz")):
            code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                      "tool_input": {"command": command}, "cwd": str(ROOT)},
                                     task={"gate_result": {"state": "passed"}, "branch": ref})
            self.assertEqual(code, 2, command)
            self.assertIn(f"git merge --no-ff {ref}", output)

    def test_treats_quoted_shell_evaluators_as_merges(self):
        for command in ('eval "git merge fleet/t-x"',
                        "bash -c 'git merge fleet/t-x'",
                        "sh -c 'git merge fleet/t-x'",
                        "zsh -c 'git merge fleet/t-x'",
                        "bash -c 'sh -c \"git merge fleet/t-x\"'"):
            code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                      "tool_input": {"command": command}, "cwd": str(ROOT)},
                                     task={"gate_result": {"state": "failed"}, "branch": "fleet/t-x"})
            self.assertEqual(code, 2, command)
            self.assertIn("gate did not pass for t-x", output)

    def test_allows_read_only_merge_mentions(self):
        for command in ("echo merge fleet/t-x", "grep merge fleet/t-x",
                        "gh pr view --json mergeable fleet/t-x", "git log --merges fleet/t-x"):
            code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                      "tool_input": {"command": command}, "cwd": str(ROOT)},
                                     task={"gate_result": {"state": "failed"}})
            self.assertEqual((code, output), (0, ""), command)

    def test_read_only_skip_is_per_shell_segment(self):
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": "echo hi; $g merge fleet/t-x"}, "cwd": str(ROOT)},
                                 task={"gate_result": {"state": "failed"}, "branch": "fleet/t-x"})
        self.assertEqual(code, 2)
        self.assertIn("git merge --no-ff fleet/t-x", output)

    def test_allows_parsed_merge_and_merge_listings(self):
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": "git merge --no-ff fleet/t-1"}, "cwd": str(ROOT)},
                                 task={"gate_result": {"state": "failed"}, "branch": "fleet/t-1"})
        self.assertEqual(code, 2)
        self.assertIn("gate did not pass for t-1", output)
        listing = self.hook({"session_id": "s-1", "tool_name": "Bash",
                             "tool_input": {"command": "git log --merges fleet/t-x"}, "cwd": str(ROOT)},
                            task={"gate_result": {"state": "failed"}})
        self.assertEqual(listing, (0, ""))

    def test_allows_quoted_commit_message_that_mentions_a_merge(self):
        code, output = self.hook({"session_id": "s-1", "tool_name": "Bash",
                                  "tool_input": {"command": 'git commit -m "merge fleet/t-x"'},
                                  "cwd": str(ROOT)},
                                 task={"gate_result": {"state": "failed"}})
        self.assertEqual((code, output), (0, ""))

    def test_project_settings_register_all_guard_hooks(self):
        settings = json.loads((ROOT / ".claude" / "settings.json").read_text())
        self.assertEqual(set(settings), {"hooks"})
        self.assertEqual(len(settings["hooks"]["PreToolUse"]), 4)
        self.assertEqual({entry["matcher"] for entry in settings["hooks"]["PreToolUse"]},
                         {"mcp__local-llm__spawn_task", "Bash", "Write", "Edit"})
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
