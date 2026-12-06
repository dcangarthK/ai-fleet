"""Runner enforcement for OpenCode audit tasks (SPEC-opencode-audit.md T5).
Run: python3 -m unittest -v tests/test_opencode_audit_runner.py
"""
import json
import os
import subprocess
import time
import unittest

from tests.test_runner_opencode import OpenCodeBase, runner


class OpenCodeAuditRunner(OpenCodeBase):
    def setUp(self):
        super().setUp()
        git = ["git", "-C", str(self.code)]
        subprocess.run([*git, "init", "-q"], check=True)
        (self.code / "a.py").write_text("x = 1\n")
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"], check=True)

    def audit_body(self, **changes):
        return self.body(kind="audit", mode="read-only", gate="ignored") | changes

    def run_audit(self, **changes):
        body = self.audit_body(**changes)
        self.m.create(body)
        job = self.m.jobs[body["id"]]
        end = time.time() + 15
        while time.time() < end and job.get("state") == "running":
            self.m.refresh(job)
            time.sleep(0.05)
        self.assertNotEqual(job.get("state"), "running")
        return job

    def test_t5_audit_uses_plan_agent_without_auto_or_gate(self):
        os.environ["FAKE_MODE"] = "ok"
        job = self.run_audit()
        seen = json.loads(self.launches()[0].read_text())
        self.assertEqual(seen["argv"][seen["argv"].index("--agent") + 1], "plan")
        self.assertNotIn("--auto", seen["argv"])
        self.assertIsNone(job["gate"])
        self.assertEqual(json.loads(seen["config"]), runner.OPENCODE_MAP_POLICY)

    def test_t5_audit_that_changes_a_file_fails_as_wrote_files(self):
        os.environ["FAKE_MODE"] = "writes"
        job = self.run_audit(gate=None)
        self.assertNotEqual(job["exit_code"], 0)
        self.assertTrue(job["error"].startswith("opencode_wrote_files:"), job["error"])
        self.assertIn("new.txt", job["error"])


if __name__ == "__main__":
    unittest.main()
