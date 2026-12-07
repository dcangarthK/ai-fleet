"""Part V7: a run without usable tools stops, without a continuation.
Run: python3 -m unittest -v tests/test_runner_tools_denied.py
"""
import json
import os
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_runner_budget import Base, runner  # noqa: E402


OUTCOMES = r'''#!{python}
import json, os, sys, time
sys.stdin.read()
print(json.dumps({{"type": "system", "session_id": "denied-session"}}), flush=True)
for n, refused in enumerate(json.loads(os.environ["DENIAL_OUTCOMES"])):
    tool_id = "tool-%d" % n
    print(json.dumps({{"type": "assistant", "message": {{"id": "message-%d" % n, "content": [
        {{"type": "tool_use", "id": tool_id, "name": "Bash", "input": {{"command": "command-%d" % n}}}}
    ]}}}}), flush=True)
    print(json.dumps({{"type": "user", "message": {{"content": [
        {{"type": "tool_result", "tool_use_id": tool_id, "is_error": refused,
          "content": "Permission to use Bash has been denied." if refused else "allowed"}}
    ]}}}}), flush=True)
print(json.dumps({{"type": "result", "session_id": "denied-session", "result": "done"}}), flush=True)
time.sleep(3)
'''


class ToolsDenied(Base):
    def setUp(self):
        super().setUp()
        self.no_push_env = runner.no_push_env
        runner.no_push_env = lambda env: env
        self.outcomes = os.environ.get("DENIAL_OUTCOMES")
        self.commands = os.environ.get("DENIAL_COMMANDS")

    def tearDown(self):
        runner.no_push_env = self.no_push_env
        if self.outcomes is None:
            os.environ.pop("DENIAL_OUTCOMES", None)
        else:
            os.environ["DENIAL_OUTCOMES"] = self.outcomes
        if self.commands is None:
            os.environ.pop("DENIAL_COMMANDS", None)
        else:
            os.environ["DENIAL_COMMANDS"] = self.commands
        super().tearDown()

    def fake(self, template):
        path = self.bin / "claude"
        path.write_text(template.format(python=sys.executable))
        path.chmod(0o755)

    def start(self, **extra):
        body = {"id": "deny1", "agent": "claude", "prompt": "x", "mode": "auto-edit",
                "cwd": str(self.code), "kind": "build"} | extra
        self.m.create(body)
        return self.m.jobs[body["id"]]

    def wait(self, job, seconds=5):
        deadline = time.time() + seconds
        while time.time() < deadline and job["state"] == "running":
            self.m.refresh(job)
            time.sleep(0.05)

    def watch(self, events, agent="claude"):
        job = self.job(agent=agent, cwd=str(self.code))
        self.write_events(job, events)
        state = {"pos": 0, "buf": b"", "ids": set(), "cap": None, "dirty": False, "pending": set(),
                 "stamp_from": 0, "caps": {}}
        return job, self.m._watch_stream(job, state)

    def test_first_five_refused_calls_fail_with_their_commands(self):
        self.fake(OUTCOMES)
        os.environ["DENIAL_OUTCOMES"] = json.dumps([True] * 5)

        job = self.start()
        self.wait(job)

        self.assertEqual(job["state"], "exited")
        self.assertTrue(job["error"].startswith("tools_denied: command-"))
        self.assertEqual(job["denied_commands"], ["command-%d" % n for n in range(5)])

    def test_ten_consecutive_refusals_mid_run_fail_the_task(self):
        self.fake(OUTCOMES)
        os.environ["DENIAL_OUTCOMES"] = json.dumps([False] + [True] * 10)

        job = self.start(id="deny2")
        self.wait(job)

        self.assertTrue(job["error"].startswith("tools_denied:"))

    def test_an_allowed_call_resets_the_consecutive_refusal_count(self):
        self.fake(OUTCOMES)
        os.environ["DENIAL_OUTCOMES"] = json.dumps([False] + [True] * 9 + [False])

        job = self.start(id="deny3")
        self.wait(job)

        self.assertFalse((job.get("error") or "").startswith("tools_denied:"))

    def test_allowed_call_in_first_five_prevents_initial_refusal_failure(self):
        self.fake(OUTCOMES)
        os.environ["DENIAL_OUTCOMES"] = json.dumps([True] * 4 + [False])

        job = self.start(id="deny4")
        self.wait(job)

        self.assertFalse((job.get("error") or "").startswith("tools_denied:"))

    def test_refused_commands_are_limited_and_truncated(self):
        self.fake(OUTCOMES)
        commands = ["echo " + "x " * 60] + ["command-%d" % n for n in range(9)]
        os.environ["DENIAL_OUTCOMES"] = json.dumps([True] * 10)
        self.fake(OUTCOMES.replace('"command-%d" % n', 'json.loads(os.environ["DENIAL_COMMANDS"])[n]'))
        os.environ["DENIAL_COMMANDS"] = json.dumps(commands)

        job = self.start(id="deny5")
        self.wait(job)

        self.assertEqual(job["denied_commands"], [command[:80] for command in commands[:5]])

    def test_tools_denied_job_cannot_resume_or_handoff(self):
        self.fake(OUTCOMES)
        os.environ["DENIAL_OUTCOMES"] = json.dumps([True] * 5)
        job = self.start(id="deny6")
        self.wait(job)

        with self.assertRaises(runner.HttpError):
            self.m.message(job, {"text": "try again"})
        source_id = "t-12345678"
        self.m.jobs[source_id] = {"error": "tools_denied: command"}
        with self.assertRaises(runner.HttpError):
            self.m._handoff_source({"base_branch": "fleet/" + source_id, "source_job": source_id}, "")

    def test_codex_success_output_with_permission_denied_is_not_a_refusal(self):
        job, cap = self.watch([{"type": "item.completed", "item": {
            "type": "command_execution", "command": "cat note.txt", "aggregated_output": "permission denied",
            "exit_code": 0, "status": "completed"}}], agent="codex")

        self.assertIsNone(cap)
        self.assertEqual(job.get("denied_commands") or [], [])

    def test_claude_command_failure_with_permission_denied_is_not_a_refusal(self):
        events = [
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "one", "name": "Bash",
                                                                 "input": {"command": "cat protected"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "one",
                                                             "is_error": True, "content": "cat: Permission denied"}]}},
        ]
        job, cap = self.watch(events)

        self.assertIsNone(cap)
        self.assertEqual(job.get("denied_commands"), [])

    def test_final_permission_denials_do_not_recount_tool_results(self):
        events, denials = [], []
        for index in range(20):
            tool_id = "tool-%d" % index
            denied = index % 2 == 1
            command = "command-%d" % index
            events.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tool_id,
                                                                               "name": "Bash", "input": {"command": command}}]}})
            events.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tool_id,
                                                                           "is_error": denied,
                                                                           "content": "Permission to use Bash has been denied." if denied else "ok"}]}})
            if denied:
                denials.append({"tool_name": "Bash", "tool_input": {"command": command}})
        events.append({"type": "result", "permission_denials": denials})
        job, cap = self.watch(events)

        self.assertIsNone(cap)
        self.assertEqual(job["denied_commands"], ["command-%d" % index for index in range(1, 10, 2)])

    def test_codex_declined_command_is_a_refusal(self):
        events = [{"type": "item.completed", "item": {"type": "command_execution", "command": "blocked-%d" % index,
                                                           "aggregated_output": "", "exit_code": -1, "status": "declined"}}
                  for index in range(5)]
        _job, cap = self.watch(events, agent="codex")

        self.assertEqual(cap, {"reason": "tools_denied"})

    def test_codex_completed_command_resets_declined_streak(self):
        statuses = ["declined"] * 4 + ["completed"] + ["declined"] * 5
        events = [{"type": "item.completed", "item": {"type": "command_execution", "command": "command-%d" % index,
                                                           "aggregated_output": "", "exit_code": 0, "status": status}}
                  for index, status in enumerate(statuses)]
        _job, cap = self.watch(events, agent="codex")

        self.assertIsNone(cap)

    def test_refused_commands_are_redacted_before_storage(self):
        command = "curl -H 'Authorization: Bearer sk-ABCDEFGHIJKLMNOP'"

        self.assertNotIn("sk-ABCDEFGHIJKLMNOP", runner.JobManager._denied_command("Bash", {"command": command}))


if __name__ == "__main__":
    unittest.main()
