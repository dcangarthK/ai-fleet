"""Runner side of the OpenCode builder (docs/SPEC-opencode-builder.md T1-T8). A fake `opencode` script stands in
for the binary: the real one and the network are never touched.
Run: python3 -m unittest -v tests/test_runner_opencode.py
"""
import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_runner_budget import Base, runner  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "opencode_run.jsonl"

# Records argv, a scrubbed view of the environment and a launch counter, then behaves per FAKE_MODE.
FAKE = r'''#!{python}
import json, os, sys
rec = os.environ["FAKE_REC"]
n = len([f for f in os.listdir(rec) if f.startswith("run-")])
json.dump({{"argv": sys.argv[1:], "env": sorted(os.environ)}}, open(os.path.join(rec, "run-%d.json" % n), "w"))
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "ok":
    sys.stdout.write(open({fixture!r}).read())
elif mode == "nousage":
    print(json.dumps({{"type": "text", "sessionID": "ses_x", "part": {{"type": "text", "text": "hi"}}}}))
elif mode == "credit":
    sys.stderr.write("Error: 402 Payment Required: insufficient credit\n")
    sys.exit(1)
elif mode == "auth":
    sys.stderr.write("Error: unauthorized, run opencode auth login\n")
    sys.exit(1)
elif mode == "boom":
    sys.stderr.write("Error: upstream exploded\n")
    sys.exit(2)
'''


class OpenCodeBase(Base):
    def setUp(self):
        super().setUp()
        self.rec = self.base / "rec"
        self.rec.mkdir()
        fake = self.bin / "opencode"
        fake.write_text(FAKE.format(python=sys.executable, fixture=str(FIXTURE)))
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        self.fake = str(fake)
        self.m.agents["opencode"] = self.fake
        self.oc_env = {k: os.environ.get(k) for k in ("FAKE_REC", "FAKE_MODE", "OPENROUTER_API_KEY", "FOO_API_KEY",
                                                         "GITHUB_TOKEN")}
        os.environ["FAKE_REC"] = str(self.rec)
        self.addCleanup(self.restore_env)

    def restore_env(self):
        for key, value in self.oc_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def body(self, **kw):
        return {"id": "oc-" + str(time.time_ns()), "agent": "opencode", "prompt": "build it", "mode": "auto-edit",
                "repo": None, "worktree": False, "cwd": str(self.code), "model": "deepseek-v4.1-flash",
                "gate": None, "allowed_tools": [], "resume_session": None} | kw

    def run_job(self, **kw):
        body = self.body(**kw)
        self.m.create(body)
        job = self.m.jobs[body["id"]]
        end = time.time() + 15
        while time.time() < end and job.get("state") == "running":
            self.m.refresh(job)
            time.sleep(0.05)
        self.assertNotEqual(job.get("state"), "running", "fake opencode run did not finish")
        return job

    def launches(self):
        return sorted(self.rec.glob("run-*.json"))


class DetectionAndCommand(OpenCodeBase):
    def test_t1_detection_present_and_absent(self):
        home = Path(tempfile.mkdtemp(dir=self.base))
        find = self.saved_find  # Base replaces runner.find_agents with a stub; this is the real function
        with patch.object(runner, "agent_search_path", lambda: ""), patch.object(Path, "home", lambda: home):
            self.assertIsNone(find("http://127.0.0.1:1", ollama_up=False)["opencode"])
            target = home / ".opencode" / "bin" / "opencode"  # the installer's own location, off the PATH
            target.parent.mkdir(parents=True)
            target.write_text("#!/bin/sh\n")
            target.chmod(0o755)
            self.assertEqual(find("http://127.0.0.1:1", ollama_up=False)["opencode"], str(target))
        self.assertIn(str(Path.home() / ".opencode/bin"), runner.agent_search_path().split(os.pathsep))

    def test_t2_argv_for_build(self):
        cmd = self.m._command(self.job("opencode", model="deepseek-v4.1-flash"), "p", [], False)
        self.assertEqual(cmd[:2], [self.fake, "run"])
        self.assertEqual(cmd[cmd.index("--format") + 1], "json")
        self.assertEqual(cmd[cmd.index("--model") + 1], "opencode/deepseek-v4.1-flash")
        for flag in ("--archived", "--standalone", "--auto"):
            self.assertIn(flag, cmd)
        self.assertNotIn("--session", cmd)
        self.assertNotIn("p", cmd)  # the brief travels as a file, never on argv
        self.assertEqual(cmd[cmd.index("-f") + 1].rsplit("/", 1)[-1], "prompt.1.txt")
        self.assertFalse(any(x in cmd for x in ("push", "remote", "config")))

    def test_t2_qualified_model_passes_through(self):
        cmd = self.m._command(self.job("opencode", model="opencode/other-model"), "p", [], False)
        self.assertEqual(cmd[cmd.index("--model") + 1], "opencode/other-model")

    def test_t3_resume_adds_session(self):
        cmd = self.m._command(self.job("opencode", model="deepseek-v4.1-flash", session_id="ses_abc"), "p", [], True)
        self.assertEqual(cmd[cmd.index("--session") + 1], "ses_abc")

    def test_full_mode_runs_and_read_only_is_never_launched(self):
        self.assertIn("--auto", self.m._command(self.job("opencode", mode="full"), "p", [], False))
        with self.assertRaises(RuntimeError):
            self.m._command(self.job("opencode", mode="read-only"), "p", [], False)


class Submit(OpenCodeBase):
    def refused(self, **kw):
        with self.assertRaises(runner.HttpError) as caught:
            self.m.create(self.body(**kw))
        self.assertEqual(caught.exception.status, 400)
        return str(caught.exception.detail)

    def test_t4_read_only_supervised_and_free_models_refused(self):
        self.assertIn("build/fix only", self.refused(mode="read-only"))
        self.assertIn("build/fix only", self.refused(mode="supervised"))
        self.assertIn("free", self.refused(model="big-pickle-free"))
        self.assertEqual(self.launches(), [])

    def test_bad_cost_cap_refused(self):
        self.assertIn("max_cost_usd", self.refused(max_cost_usd=-1))


class Results(OpenCodeBase):
    def test_t5_stream_gives_result_session_tokens_cost(self):
        os.environ["FAKE_MODE"] = "ok"
        job = self.run_job()
        self.assertEqual(job["exit_code"], 0)
        self.assertEqual(job["result"], "Hello. I'm running on DeepSeek V4.1 Flash 1017.")
        self.assertEqual(job["session_id"], "ses_dc7e9eb9affeBSZm42QQxTpL9W")
        usage = job["usage"]
        self.assertEqual((usage["input"], usage["output"], usage["cached"]), (26044, 20, 1920))
        self.assertAlmostEqual(usage["cost_usd"], 0.00313949)
        self.assertIsNone(job["error"])

    def test_t5_costs_and_tokens_are_summed_over_steps(self):
        job = self.job("opencode")
        line = {"type": "step_finish", "sessionID": "s", "part": {"cost": 0.5, "tokens": {
            "input": 10, "output": 2, "reasoning": 1, "cache": {"read": 4, "write": 0}}}}
        self.write_events(job, [line, line])
        self.m._parse_events(job)
        self.assertEqual((job["usage"]["input"], job["usage"]["output"], job["usage"]["cached"]), (20, 6, 8))
        self.assertAlmostEqual(job["usage"]["cost_usd"], 1.0)

    def test_t5_stream_without_usage_is_null_not_a_crash(self):
        os.environ["FAKE_MODE"] = "nousage"
        job = self.run_job()
        self.assertEqual(job["result"], "hi")
        self.assertEqual(job["usage"], {"input": None, "output": None, "cached": None, "cost_usd": None, "model": None})

    def test_t6_credit_error_is_classified_and_not_relaunched(self):
        os.environ["FAKE_MODE"] = "credit"
        job = self.run_job()
        self.assertNotEqual(job["exit_code"], 0)
        self.assertTrue(job["error"].startswith("opencode_credit:"), job["error"])
        self.assertIn("insufficient credit", job["error"])
        self.assertEqual(len(self.launches()), 1)

    def test_t6_auth_error_is_classified(self):
        os.environ["FAKE_MODE"] = "auth"
        job = self.run_job()
        self.assertTrue(job["error"].startswith("opencode_auth:"), job["error"])
        self.assertEqual(len(self.launches()), 1)

    def test_other_failures_are_provider_errors(self):
        os.environ["FAKE_MODE"] = "boom"
        job = self.run_job()
        self.assertTrue(job["error"].startswith("opencode_provider_error:"), job["error"])
        self.assertEqual(len(self.launches()), 1)

    def test_cost_cap_stops_the_run(self):
        job = self.job("opencode")
        job.update(max_cost_usd=0.001, pid=None, state="running", cwd=str(self.code))
        self.write_events(job, [{"type": "step_finish", "sessionID": "s", "part": {"cost": 0.01, "tokens": {}}}])
        self.m.jobs[job["id"]] = job
        self.assertGreater(self.m._opencode_cost(job), 0.001)
        with patch.object(self.m, "_group_ok", lambda j: False), patch.object(self.m, "_save", lambda j: None):
            self.m._cost_cap_stop(job)
        self.assertEqual(job["state"], "exited")
        self.assertTrue(job["error"].startswith("opencode_cost_cap:"), job["error"])

    def test_timeout_default_is_twenty_minutes(self):
        self.assertEqual(runner.OPENCODE_MINUTES, 20)
        job = self.run_job()
        self.assertLessEqual(job["timeout_minutes"] if "timeout_minutes" in job else 20, 20)


class Environment(OpenCodeBase):
    def test_t7_no_api_keys_reach_the_child(self):
        os.environ.update(OPENROUTER_API_KEY="sk-secret", FOO_API_KEY="x", GITHUB_TOKEN="t", FAKE_MODE="ok")
        self.run_job()
        seen = json.loads(self.launches()[0].read_text())["env"]
        self.assertFalse([k for k in seen if k.endswith(("_API_KEY", "_TOKEN"))], seen)
        self.assertIn("PATH", seen)

    def test_t8_onboard_embeds_the_current_runner(self):
        self.assertIn("opencode_model", (ROOT / "nodes" / "onboard.sh").read_text())
        self.assertIn("opencode_model", (ROOT / "nodes" / "onboard.ps1").read_text())


if __name__ == "__main__":
    unittest.main()
