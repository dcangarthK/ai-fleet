"""Runner gate always ends (docs/SPEC-controller-intelligence.md C10c, AC 27, AC 28).
Run: python3 -m unittest tests.test_runner_gate_end
"""
import importlib.util
import os
import signal
import sys
import tempfile
import threading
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
        self.manager.gate_timeout = 3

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
        self.assertTrue(gate["output_tail"].endswith("Gate timed out after 3 seconds"))
        self.assertIn("partial out", gate["output_tail"])

    def test_gate_timeout_kills_child_process_group(self):
        pidfile = Path(self.tmp.name) / "child.pid"
        code = ("import subprocess,sys,time;"
                "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
                "open(%r,'w').write(str(p.pid));time.sleep(60)" % str(pidfile))
        job = make_job([sys.executable, "-c", code])

        self.run_gate(job)

        child = int(pidfile.read_text())
        self.assertTrue(wait_until(lambda: not self._alive(child), 10))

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

    def test_gate_records_worktree_head_commit(self):
        import subprocess
        subprocess.run(["git", "init", "-q", self.tmp.name], check=True)
        subprocess.run(["git", "-C", self.tmp.name, "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        head = subprocess.run(["git", "-C", self.tmp.name, "rev-parse", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
        job = make_job([sys.executable, "-c", "pass"], commit="stale")
        self.manager.gate_timeout = 30

        gate = self.run_gate(job)

        self.assertEqual(("passed", head), (gate["state"], gate["commit"]))

    def test_gate_commit_is_none_outside_a_repo(self):
        job = make_job([sys.executable, "-c", "pass"], commit="stale")
        self.manager.gate_timeout = 30
        with mock.patch.object(runner.subprocess, "run", side_effect=OSError("no git")):
            commit = self.manager._gate_commit({"cwd": self.tmp.name})
        self.assertIsNone(commit)
        gate = self.run_gate(job)
        self.assertEqual("passed", gate["state"])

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

    def test_exit_code_nonzero_settles_skipped(self):
        job = make_job([sys.executable, "-c", "pass"], state="running")
        job["exit_code"] = 1
        self.register(job)
        self.manager.recover_gates()
        self.assertEqual("skipped", job["gate"]["state"])

    def test_cancelled_and_lost_jobs_settle_skipped(self):
        for state in ("cancelled", "lost"):
            with self.subTest(state=state):
                job = make_job([sys.executable, "-c", "pass"])
                job["state"] = state
                self.register(job)
                self.manager.recover_gates()
                self.assertEqual("skipped", job["gate"]["state"])

    def test_recover_gates_writes_audit_events(self):
        job = make_job([sys.executable, "-c", "pass"], state="running", restarts=1)
        self.register(job)
        with mock.patch.object(self.manager, "audit") as audit:
            self.manager.recover_gates()
        self.assertIn("gate_lost_twice", [c.args[0] for c in audit.call_args_list])

    def test_restarts_survive_reload(self):
        job = make_job([sys.executable, "-c", "pass"], state="running", restarts=1)
        self.register(job)
        self.manager._save(job)
        self.manager.jobs.clear()
        self.manager._load_jobs()
        self.assertEqual(1, self.manager.jobs[job["id"]]["gate"]["restarts"])

    def test_startup_load_recovers_pending_gate(self):
        job = make_job([sys.executable, "-c", "print('boot')"], state="running")
        self.register(job)
        self.manager._save(job)
        self.manager.jobs.clear()
        self.manager.gate_timeout = 30
        self.manager._load_jobs()
        loaded = self.manager.jobs[job["id"]]
        self.assertTrue(wait_until(lambda: loaded["gate"]["state"] == "passed"))
        self.assertEqual(1, loaded["gate"]["restarts"])

    def test_start_gate_recovery_thread_restarts_gate(self):
        job = make_job([sys.executable, "-c", "print('t')"], state="running")
        self.register(job)
        self.manager.gate_timeout = 30
        stop = threading.Event()
        thread = runner.start_gate_recovery(self.manager, interval=0.05, stop=stop)
        self.addCleanup(thread.join, 5)
        self.addCleanup(stop.set)
        self.assertTrue(wait_until(lambda: job["gate"]["state"] == "passed"))

    def test_save_failure_in_worker_still_ends_gate(self):
        job = make_job([sys.executable, "-c", "print('s')"])
        self.manager.gate_timeout = 30
        self.register(job)
        self.manager.gate_threads.add(job["id"])
        with mock.patch.object(self.manager, "_save", side_effect=OSError("disk full")), \
                mock.patch.object(self.manager, "audit", side_effect=OSError("audit down")):
            self.manager._gate_worker(job)
        self.assertNotIn(job["id"], self.manager.gate_threads)
        self.assertIn(job["gate"]["state"], ("passed", "failed", "error", "timed_out"))

    def test_stale_gate_with_pre_boot_start_is_not_killed(self):
        job = make_job([sys.executable, "-c", "pass"], state="running", pgid=99999, pgid_start="x",
                       started_at="1970-01-01T00:00:00+00:00")
        with mock.patch.object(runner, "proc_start", return_value=""), \
                mock.patch.object(self.manager, "_kill_group") as kill, \
                mock.patch.object(self.manager, "audit") as audit:
            self.manager._kill_stale_gate(job)
        kill.assert_not_called()
        self.assertIn("kill_skipped", [c.args[0] for c in audit.call_args_list])

    def test_start_failure_records_error_and_frees_thread_id(self):
        job = make_job([sys.executable, "-c", "pass"])
        self.register(job)
        with mock.patch.object(runner.threading, "Thread", side_effect=RuntimeError("no threads")):
            self.manager._start_gate(job)
        self.assertEqual("error", job["gate"]["state"])
        self.assertIn("no threads", job["gate"]["output_tail"])
        self.assertEqual(set(), self.manager.gate_threads)

    def test_gate_records_pgid_while_running_and_clears_after(self):
        job = make_job([sys.executable, "-c", "import time;time.sleep(60)"])
        self.register(job)
        self.manager._start_gate(job)
        self.assertTrue(wait_until(lambda: job["gate"].get("pgid")))
        self.assertTrue(job["gate"].get("pgid_start"))
        self.assertTrue(wait_until(lambda: job["id"] not in self.manager.gate_threads, 15))
        self.assertNotIn("pgid", job["gate"])

    def test_restart_kills_orphan_gate_group(self):
        import subprocess
        orphan = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"], start_new_session=True)
        self.addCleanup(lambda: (orphan.poll() is None and orphan.kill(), orphan.wait()))
        job = make_job([sys.executable, "-c", "pass"], state="running",
                       pgid=orphan.pid, pgid_start=runner.proc_start(orphan.pid))
        self.register(job)
        self.manager.gate_timeout = 30
        self.manager.recover_gates()
        self.assertTrue(wait_until(lambda: orphan.poll() is not None, 10))

    def test_orphan_with_other_identity_is_not_killed(self):
        import subprocess
        other = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(60)"], start_new_session=True)
        self.addCleanup(lambda: (other.kill(), other.wait()))
        job = make_job([sys.executable, "-c", "pass"], state="running", pgid=other.pid, pgid_start="not-it")
        self.register(job)
        self.manager._kill_stale_gate(job)
        self.assertIsNone(other.poll())

    def test_resume_resets_restarts(self):
        job = make_job([sys.executable, "-c", "pass"], restarts=1)
        job.update({"agent": "claude", "session_id": "s", "mode": "auto-edit", "runs": 1, "profile_id": None})
        self.register(job)
        with mock.patch.object(self.manager, "_launch"), mock.patch.object(self.manager, "_settle_group"), \
                mock.patch.object(self.manager, "refresh"), mock.patch.object(self.manager, "_refuse_if_group_alive"), \
                mock.patch.object(self.manager, "public", return_value={}):
            self.manager.message(job, {"text": "go"})
        self.assertEqual(0, job["gate"]["restarts"])

    def test_real_second_loss_ends_error(self):
        job = make_job([sys.executable, "-c", "pass"], state="running")
        self.register(job)
        done = threading.Event()

        def vanishing_worker(j):  # the thread ends and leaves the gate "running": a loss
            self.manager.gate_threads.discard(j["id"])
            done.set()
        with mock.patch.object(self.manager, "_gate_worker", vanishing_worker):
            self.manager.recover_gates()  # restart 1
        self.assertTrue(done.wait(10))
        self.assertEqual(1, job["gate"]["restarts"])
        job["gate"]["state"] = "running"
        self.manager.recover_gates()
        self.assertEqual("error", job["gate"]["state"])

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
