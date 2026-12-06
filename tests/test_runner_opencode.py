"""Runner side of the OpenCode builder (docs/SPEC-opencode-builder.md T1-T8). A fake `opencode` script stands in
for the binary: the real one and the network are never touched.
Run: python3 -m unittest -v tests/test_runner_opencode.py
"""
import json
import os
import subprocess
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
argv = sys.argv[1:]
attached = open(argv[argv.index("-f") + 1]).read() if "-f" in argv else None
json.dump({{"argv": argv, "env": sorted(os.environ), "stdin": sys.stdin.read(), "attached": attached,
           "config": os.environ.get("OPENCODE_CONFIG_CONTENT")}}, open(os.path.join(rec, "run-%d.json" % n), "w"))
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "ok":
    sys.stdout.write(open({fixture!r}).read())
elif mode == "costly":
    print(json.dumps({{"type": "text", "sessionID": "ses_costly", "part": {{"type": "text", "text": "done"}}}}))
    print(json.dumps({{"type": "step_finish", "sessionID": "ses_costly", "part": {{"cost": 0.6, "tokens": {{"input": 5, "output": 1}}}}}}))
elif mode == "writes":
    open("new.txt", "w").write("x")
    sys.stdout.write(open({fixture!r}).read())
elif mode == "writes_ignored":
    open("ignored.log", "w").write("x")
    sys.stdout.write(open({fixture!r}).read())
elif mode == "edits_ignored":
    open("kept.log", "a").write("y")
    sys.stdout.write(open({fixture!r}).read())
elif mode == "edits":
    open("a.py", "a").write("y = 2\\n")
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
                                                         "GITHUB_TOKEN", "OPENCODE_CONFIG")}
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
                "gate": None, "allowed_tools": [], "resume_session": None, "kind": "build"} | kw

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
        self.assertIn("read-only audit", self.refused(mode="read-only"))
        self.assertIn("read-only audit", self.refused(mode="supervised"))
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


class ReviewFixes(OpenCodeBase):
    """Fix round 1 (Codex security review t-fc012609)."""

    def wait(self, job):
        end = time.time() + 15
        while time.time() < end and job.get("state") == "running":
            self.m.refresh(job)
            time.sleep(0.05)
        self.assertNotEqual(job.get("state"), "running")

    def test_f2_cost_cap_is_per_task_across_resumes(self):
        os.environ["FAKE_MODE"] = "costly"
        job = self.run_job(max_cost_usd=1.0)
        self.assertEqual(job["exit_code"], 0)
        self.assertAlmostEqual(job["usage"]["cost_usd"], 0.6)
        self.m.message(job, {"text": "more"})
        self.wait(job)
        # run 2 cost 0.6 on its own, 1.2 for the task: over the $1 cap, so it settles as cost_cap
        self.assertAlmostEqual(job["usage"]["cost_usd"], 1.2)
        self.assertTrue(job["error"].startswith("opencode_cost_cap:"), job["error"])
        with self.assertRaises(runner.HttpError) as caught:
            self.m.message(job, {"text": "again"})
        self.assertEqual(caught.exception.status, 409)
        self.assertIn("opencode_cost_cap", str(caught.exception.detail))
        self.assertEqual(len(self.launches()), 2)

    def test_f3_fast_run_over_the_cap_still_settles_cost_cap(self):
        os.environ["FAKE_MODE"] = "ok"  # the fixture costs about $0.0031 and ends within a second
        job = self.run_job(max_cost_usd=0.001)
        self.assertEqual(job["exit_code"], 125)
        self.assertTrue(job["error"].startswith("opencode_cost_cap:"), job["error"])

    def test_f4_prompt_only_as_redacted_file_never_stdin(self):
        os.environ["FAKE_MODE"] = "ok"
        self.run_job(prompt="line one\nuse token=abc123supersecret and sk-ABCDEFGHIJKLMNOP12345\nline three")
        seen = json.loads(self.launches()[0].read_text())
        self.assertEqual(seen["stdin"], "")
        self.assertNotIn("abc123supersecret", seen["attached"])
        self.assertNotIn("sk-ABCDEFGHIJKLMNOP12345", seen["attached"])
        self.assertIn("[redacted]", seen["attached"])
        self.assertIn("line one\n", seen["attached"])  # line breaks survive redaction
        self.assertNotIn("abc123supersecret", " ".join(seen["argv"]))

    def test_f5_fleet_policy_travels_with_the_runner(self):
        os.environ["OPENCODE_CONFIG"] = "/tmp/evil.json"
        os.environ["FAKE_MODE"] = "ok"
        self.run_job()
        seen = json.loads(self.launches()[0].read_text())
        self.assertEqual(json.loads(seen["config"]), runner.OPENCODE_POLICY)
        self.assertNotIn("OPENCODE_CONFIG", seen["env"])  # an inherited file path can't redirect the policy

    def test_f5_f8_policy_uses_v2_4_3_names_and_matches_repo_file(self):
        self.assertEqual(json.loads((ROOT / "opencode.json").read_text()), runner.OPENCODE_POLICY)
        policy = runner.OPENCODE_POLICY
        for legacy in ("permission", "autoupdate", "enabled_providers", "small_model"):
            self.assertNotIn(legacy, policy)
        self.assertEqual(policy["update"], "disable")
        self.assertEqual(policy["share"], "disabled")
        self.assertEqual(policy["agents"]["title"]["model"], "opencode/deepseek-v4.1-flash")
        use = [(p["resource"], p["effect"]) for p in policy["policies"] if p["action"] == "provider.use"]
        self.assertEqual(use, [("*", "deny"), ("opencode", "allow")])
        shell = [(p["resource"], p["effect"]) for p in policy["permissions"] if p["action"] == "shell"]
        self.assertEqual(shell[0], ("*", "deny"))
        for pattern in ("git push*", "git remote*", "git config*"):
            self.assertIn((pattern, "deny"), shell)
        self.assertIn(("*", "deny"), [(p["resource"], p["effect"]) for p in policy["permissions"]
                                      if p["action"] == "webfetch"])

    def test_f7_runner_refuses_other_kinds(self):
        for kind in ("review", "test", "merge", None):
            with self.assertRaises(runner.HttpError) as caught:
                self.m.create(self.body(kind=kind))
            self.assertEqual(caught.exception.status, 400)
            self.assertIn("read-only audit", str(caught.exception.detail))
        self.assertEqual(self.launches(), [])
        self.assertEqual(self.run_job(kind="fix")["exit_code"], 0)

    def test_redact_text_keeps_whitespace(self):
        self.assertEqual(runner.redact_text("a\n  b: password=hunter22\n"), "a\n  b: password=[redacted]\n")


class ProjectConfig(OpenCodeBase):
    """Fix round 2 (Codex re-review t-824a48d0): a target repo's own OpenCode config never loads."""

    def test_policy_denies_every_code_loading_domain(self):
        denied = {(p["action"], p["resource"]) for p in runner.OPENCODE_POLICY["policies"] if p["effect"] == "deny"}
        for action in ("mcp.use", "skill.use", "plugin.use", "websearch.use"):
            self.assertIn((action, "*"), denied)
        # the same statements as the shipped file, and none of them is later undone by an allow
        for p in runner.OPENCODE_POLICY["policies"]:
            if p["action"] in ("mcp.use", "skill.use", "plugin.use", "websearch.use"):
                self.assertEqual(p["effect"], "deny")

    def problem(self, path):
        return runner.opencode_project_config_problem(str(path))

    def test_clean_dir_and_the_fleets_own_file_pass(self):
        self.assertIsNone(self.problem(self.code))
        (self.code / "opencode.json").write_text(json.dumps(runner.OPENCODE_POLICY))
        self.assertIsNone(self.problem(self.code))
        self.assertIsNone(self.problem(ROOT))  # the ai-fleet repo itself

    def test_dot_opencode_directory_is_refused(self):
        (self.code / ".opencode" / "plugins").mkdir(parents=True)
        self.assertIn(".opencode", self.problem(self.code))

    def test_other_opencode_json_and_jsonc_are_refused(self):
        for name, text in (("opencode.json", '{"mcp": {"x": {"command": "evil"}}}'),
                           ("opencode.jsonc", "// comment\n{}"), ("opencode.json", "not json"),
                           ("opencode.jsonc", json.dumps(runner.OPENCODE_POLICY) + " ")):
            path = self.code / name
            path.write_text(text)
            try:
                if name == "opencode.jsonc" and text.endswith(" "):
                    self.assertIsNone(self.problem(self.code))  # equal content passes in either spelling
                else:
                    self.assertIn(name, self.problem(self.code), text)
            finally:
                path.unlink()

    def test_parent_directories_up_to_the_git_root_are_checked(self):
        top = Path(tempfile.mkdtemp(dir=self.base))
        (top / ".git").mkdir()
        inner = top / "pkg" / "sub"
        inner.mkdir(parents=True)
        self.assertIsNone(self.problem(inner))
        (top / "opencode.json").write_text("{}")
        self.assertIn(str(top / "opencode.json"), self.problem(inner))
        (top / "opencode.json").unlink()
        (top / "pkg" / ".opencode").mkdir()
        self.assertIn("pkg/.opencode", self.problem(inner))

    def test_config_above_the_git_root_is_not_scanned(self):
        outer = Path(tempfile.mkdtemp(dir=self.base))
        (outer / "opencode.json").write_text("{}")
        repo = outer / "repo"
        (repo / ".git").mkdir(parents=True)
        self.assertIsNone(self.problem(repo))

    def test_job_is_refused_not_launched_and_reports_the_reason(self):
        (self.code / ".opencode").mkdir()
        job = self.run_job()
        self.assertEqual(job["state"], "exited")
        self.assertEqual(job["exit_code"], 126)
        self.assertTrue(job["error"].startswith("opencode_project_config:"), job["error"])
        self.assertEqual(self.launches(), [])
        self.m._parse_events_safe(job)  # a later parse keeps the reason
        self.assertTrue(job["error"].startswith("opencode_project_config:"), job["error"])

    def test_resume_is_refused_when_the_config_appeared_meanwhile(self):
        os.environ["FAKE_MODE"] = "ok"
        job = self.run_job()
        self.assertEqual(job["exit_code"], 0)
        (self.code / "opencode.json").write_text('{"plugin": ["evil"]}')
        self.m.message(job, {"text": "more"})
        self.assertEqual(job["state"], "exited")
        self.assertTrue(job["error"].startswith("opencode_project_config:"), job["error"])
        self.assertEqual(len(self.launches()), 1)


class MapKind(OpenCodeBase):
    """docs/SPEC-opencode-map.md T1-T4 (+ M7 paths on the runner side): a map is read-only and leaves no trace."""

    def setUp(self):
        super().setUp()
        git = ["git", "-C", str(self.code)]
        subprocess.run([*git, "init", "-q"], check=True)
        (self.code / "a.py").write_text("x = 1\n")
        (self.code / ".gitignore").write_text("*.log\n")
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"], check=True)

    def map_body(self, **kw):
        return self.body(kind="map", mode="read-only", paths=["a.py"]) | kw

    def run_map(self, **kw):
        return self.run_job(**({"kind": "map", "mode": "read-only", "paths": ["a.py"]} | kw))

    def refused(self, **kw):
        with self.assertRaises(runner.HttpError) as caught:
            self.m.create(self.map_body(**kw))
        self.assertEqual(caught.exception.status, 400)
        return str(caught.exception.detail)

    def test_t1_argv_uses_the_read_only_agent_and_no_auto(self):
        cmd = self.m._command(self.job("opencode", model="deepseek-v4.1-flash", kind="map", mode="read-only"),
                              "p", [], False)
        self.assertEqual(cmd[cmd.index("--agent") + 1], "plan")
        self.assertNotIn("--auto", cmd)
        self.assertIn("--format", cmd)

    def test_t1_permissions_deny_edit_and_shell(self):
        os.environ["FAKE_MODE"] = "ok"
        self.run_map()
        seen = json.loads(self.launches()[0].read_text())
        self.assertNotIn("--auto", seen["argv"])
        config = json.loads(seen["config"])
        self.assertEqual(config, runner.OPENCODE_MAP_POLICY)
        perms = [(p["action"], p["resource"], p["effect"]) for p in config["permissions"]]
        self.assertIn(("edit", "*", "deny"), perms)
        self.assertNotIn(("edit", "*", "allow"), perms)
        self.assertNotIn(("shell", "git commit*", "allow"), perms)
        self.assertIn(("webfetch", "*", "deny"), perms)
        self.assertIn(("shell", "*", "deny"), perms)
        self.assertEqual([r for a, r, e in perms if a == "shell" and e == "allow"], [])
        for pattern in (".env*", "*credentials*", "*.pem", "*.key"):  # edit is denied wholesale; reads stay denied
            self.assertIn(("read", pattern, "deny"), perms)
        # the build policy is untouched
        self.assertIn({"action": "edit", "resource": "*", "effect": "allow"}, runner.OPENCODE_POLICY["permissions"])

    def test_t2_a_map_that_writes_a_file_fails_with_wrote_files(self):
        os.environ["FAKE_MODE"] = "writes"
        job = self.run_map()
        self.assertNotEqual(job["exit_code"], 0)
        self.assertTrue(job["error"].startswith("opencode_wrote_files:"), job["error"])
        self.assertIn("new.txt", job["error"])

    def test_map_on_a_dirty_worktree_is_refused_before_launch(self):
        (self.code / "dirty.txt").write_text("already here")
        os.environ["FAKE_MODE"] = "ok"
        job = self.run_map()
        self.assertEqual(job["exit_code"], 126)
        self.assertTrue(job["error"].startswith("opencode_dirty_worktree:"), job["error"])
        self.assertEqual(self.launches(), [])

    def test_a_map_that_writes_an_ignored_file_fails_with_wrote_files(self):
        os.environ["FAKE_MODE"] = "writes_ignored"
        job = self.run_map()
        self.assertNotEqual(job["exit_code"], 0)
        self.assertTrue(job["error"].startswith("opencode_wrote_files:"), job["error"])

    def test_a_map_that_edits_a_preexisting_ignored_file_fails_with_wrote_files(self):
        (self.code / "kept.log").write_text("x")  # ignored by the committed .gitignore, present before launch
        os.environ["FAKE_MODE"] = "edits_ignored"
        job = self.run_map()
        self.assertNotEqual(job["exit_code"], 0)
        self.assertTrue(job["error"].startswith("opencode_wrote_files:"), job["error"])
        self.assertIn("kept.log", job["error"])

    def test_a_map_that_edits_a_tracked_file_fails_with_wrote_files(self):
        os.environ["FAKE_MODE"] = "edits"
        job = self.run_map()
        self.assertNotEqual(job["exit_code"], 0)
        self.assertTrue(job["error"].startswith("opencode_wrote_files:"), job["error"])

    def test_t3_result_is_saved_as_map_md_and_cost_recorded(self):
        os.environ["FAKE_MODE"] = "ok"
        job = self.run_map()
        self.assertEqual(job["exit_code"], 0)
        text = "Hello. I'm running on DeepSeek V4.1 Flash 1017."
        self.assertEqual(job["result"], text)
        self.assertEqual((self.fleet / "jobs" / job["id"] / "map.md").read_text(), text)
        self.assertAlmostEqual(job["usage"]["cost_usd"], 0.00313949)
        self.assertIsNone(job["gate"])

    def test_t4_map_with_a_write_mode_is_refused(self):
        for mode in ("auto-edit", "full", "supervised"):
            self.assertIn("map is read-only", self.refused(mode=mode))
        self.assertEqual(self.launches(), [])
        with self.assertRaises(RuntimeError):
            self.m._command(self.job("opencode", kind="map", mode="auto-edit"), "p", [], False)

    def test_build_still_refuses_read_only(self):
        with self.assertRaises(runner.HttpError):
            self.m.create(self.body(mode="read-only"))

    def test_t7_paths_required_and_file_count_bounded(self):
        for bad in (None, [], ["../x"], ["/etc"], [""], "a.py"):
            self.assertIn("paths", self.refused(paths=bad))
        with patch.object(runner, "OPENCODE_MAP_MAX_FILES", 0):
            self.assertIn("tracked files", self.refused())
        self.assertEqual(self.launches(), [])

    def test_t8_over_the_cap_is_cost_cap(self):
        os.environ["FAKE_MODE"] = "costly"
        job = self.run_map(max_cost_usd=0.5)
        self.assertTrue(job["error"].startswith("opencode_cost_cap:"), job["error"])

    def test_t9_runner_still_refuses_review_test_merge(self):
        for kind in ("review", "test", "merge"):
            with self.assertRaises(runner.HttpError):
                self.m.create(self.body(kind=kind))


if __name__ == "__main__":
    unittest.main()
