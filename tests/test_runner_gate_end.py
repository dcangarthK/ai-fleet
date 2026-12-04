"""Runner gate always ends (docs/SPEC-controller-intelligence.md C10c, AC 27, AC 28).
Run: python3 -m unittest tests.test_runner_gate_end
"""
import importlib.util
import os
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("fleet_runner_gate_end", ROOT / "nodes" / "runner.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def wait_until(check, seconds=15):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


def make_job(argv, **gate_extra):
    gate = {"state": "pending", "argv": argv, "exit_code": None, "output_tail": ""}
    gate.update(gate_extra)
    return {"id": "t-gate0001", "state": "exited", "exit_code": 0, "cwd": None, "gate": gate}


class GateEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        with mock.patch.object(runner, "git_version_check", lambda: None):
            self.manager = runner.JobManager(self.tmp.name, "http://127.0.0.1:1")
        self.manager.gate_timeout = 1

    def register(self, job):
        job["cwd"] = self.tmp.name
        (Path(self.tmp.name) / "jobs" / job["id"]).mkdir(parents=True, exist_ok=True)
        self.manager.jobs[job["id"]] = job

    def run_gate(self, job):
        self.register(job)
        self.manager._start_gate(job)
        self.assertTrue(wait_until(lambda: job["gate"]["state"] not in ("pending", "running")
                                   and job["id"] not in self.manager.gate_threads))
        return job["gate"]

    def test_gate_timeout_with_bytes_output_ends_timed_out_exit_124(self):
        pidfile = Path(self.tmp.name) / "child.pid"
        code = ("import subprocess,sys,time;"
                "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
                "open(%r,'w').write(str(p.pid));"
                "print('partial out',flush=True);time.sleep(60)" % str(pidfile))
        job = make_job([sys.executable, "-c", code])

        gate = self.run_gate(job)

        self.assertEqual(("timed_out", 124), (gate["state"], gate["exit_code"]))
        self.assertTrue(gate["output_tail"].endswith("Gate timed out after 1 seconds"))
        self.assertIn("partial out", gate["output_tail"])

    def test_gate_timeout_kills_child_process_group(self):
        pidfile = Path(self.tmp.name) / "child.pid"
        code = ("import subprocess,sys,time;"
                "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
                "open(%r,'w').write(str(p.pid));time.sleep(60)" % str(pidfile))
        job = make_job([sys.executable, "-c", code])

        self.run_gate(job)

        child = int(pidfile.read_text())
        self.assertTrue(wait_until(lambda: not self._alive(child), 5))

    def test_gate_timeout_empties_gate_thread_set(self):
        job = make_job([sys.executable, "-c", "import time;time.sleep(60)"])

        self.run_gate(job)

        self.assertEqual(set(), self.manager.gate_threads)

    def test_worker_exception_ends_error_with_text(self):
        job = make_job([sys.executable, "-c", "pass"])
        with mock.patch.object(runner.subprocess, "Popen", side_effect=RuntimeError("boom-xyz")):
            gate = self.run_gate(job)

        self.assertEqual("error", gate["state"])
        self.assertIsNone(gate["exit_code"])
        self.assertIn("boom-xyz", gate["output_tail"])
        self.assertEqual(set(), self.manager.gate_threads)

    def test_passing_gate_still_passes(self):
        job = make_job([sys.executable, "-c", "print('ok')"])
        self.manager.gate_timeout = 30

        gate = self.run_gate(job)

        self.assertEqual(("passed", 0), (gate["state"], gate["exit_code"]))

    def test_lost_running_gate_is_started_again_once(self):
        job = make_job([sys.executable, "-c", "print('again')"], state="running")
        self.register(job)
        self.manager.gate_timeout = 30

        self.manager.recover_gates()

        self.assertTrue(wait_until(lambda: job["gate"]["state"] == "passed"))
        self.assertEqual(1, job["gate"]["restarts"])

    def test_second_lost_gate_records_error(self):
        job = make_job([sys.executable, "-c", "pass"], state="running", restarts=1)
        self.register(job)

        self.manager.recover_gates()

        self.assertEqual("error", job["gate"]["state"])
        self.assertIn("lost", job["gate"]["output_tail"])

    def test_live_gate_thread_is_left_alone(self):
        job = make_job([sys.executable, "-c", "pass"], state="running")
        self.register(job)
        self.manager.gate_threads.add(job["id"])

        self.manager.recover_gates()

        self.assertEqual(("running", None), (job["gate"]["state"], job["gate"].get("restarts")))

    def test_timeout_env_default_when_unset_or_bad(self):
        for value in (None, "abc", "", "nan"):
            with self.subTest(value=value):
                self.assertEqual(1800, runner.gate_timeout_seconds({} if value is None else {"FLEET_GATE_TIMEOUT": value}))

    def test_timeout_env_clamped(self):
        cases = {"10": 300, "300": 300, "600": 600, "99999": 7200}
        for value, expected in cases.items():
            with self.subTest(value=value):
                self.assertEqual(expected, runner.gate_timeout_seconds({"FLEET_GATE_TIMEOUT": value}))

    @staticmethod
    def _alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        try:  # a zombie still answers signal 0
            import subprocess
            state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
            return bool(state.strip()) and not state.strip().startswith("Z")
        except OSError:
            return True


if __name__ == "__main__":
    unittest.main()
