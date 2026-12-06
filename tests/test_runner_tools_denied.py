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
          "content": "permission denied" if refused else "allowed"}}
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

    def test_first_five_refused_calls_fail_with_their_commands(self):
        self.fake(OUTCOMES)
        os.environ["DENIAL_OUTCOMES"] = json.dumps([True] * 5)

        job = self.start()
        self.wait(job)

        self.assertEqual(job["state"], "exited")
        self.assertEqual(job["error"], "tools_denied")
        self.assertEqual(job["denied_commands"], ["command-%d" % n for n in range(5)])

    def test_ten_consecutive_refusals_mid_run_fail_the_task(self):
        self.fake(OUTCOMES)
        os.environ["DENIAL_OUTCOMES"] = json.dumps([False] + [True] * 10)

        job = self.start(id="deny2")
        self.wait(job)

        self.assertEqual(job["error"], "tools_denied")

    def test_an_allowed_call_resets_the_consecutive_refusal_count(self):
        self.fake(OUTCOMES)
        os.environ["DENIAL_OUTCOMES"] = json.dumps([False] + [True] * 9 + [False])

        job = self.start(id="deny3")
        self.wait(job)

        self.assertNotEqual(job.get("error"), "tools_denied")

    def test_allowed_call_in_first_five_prevents_initial_refusal_failure(self):
        self.fake(OUTCOMES)
        os.environ["DENIAL_OUTCOMES"] = json.dumps([True] * 4 + [False])

        job = self.start(id="deny4")
        self.wait(job)

        self.assertNotEqual(job.get("error"), "tools_denied")

    def test_refused_commands_are_limited_and_truncated(self):
        self.fake(OUTCOMES)
        commands = ["x" * 100] + ["command-%d" % n for n in range(9)]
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
        self.m.jobs[source_id] = {"error": "tools_denied"}
        with self.assertRaises(runner.HttpError):
            self.m._handoff_source({"base_branch": "fleet/" + source_id, "source_job": source_id}, "")


if __name__ == "__main__":
    unittest.main()
