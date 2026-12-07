"""Controller shutdown integration tests. Run one file per process:
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest -v tests/test_controller_shutdown.py
"""
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import fcntl
import json
import threading
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
CONTROLLER = ROOT / "master" / "controller" / "controller.py"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class ControllerShutdownTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="fleet-shutdown-")
        self.db = Path(self.tmp.name) / "fleet.db"
        self.port, self.public_port = free_port(), free_port()
        self.proc = None
        self.outputs = {}
        self.output_locks = {}
        self.output_readers = {}

    def tearDown(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=5)
        if self.proc:
            self.close_output(self.proc)
        self.tmp.cleanup()

    def watch_output(self, process):
        lock = threading.Lock()
        self.output_locks[process.pid] = lock

        def drain():
            for line in process.stdout:
                with lock:
                    self.outputs[process.pid] = self.outputs.get(process.pid, "") + line

        reader = threading.Thread(target=drain, daemon=True)
        self.output_readers[process.pid] = reader
        reader.start()

    def close_output(self, process):
        reader = self.output_readers.get(process.pid)
        if reader:
            reader.join(timeout=1)
        if process.stdout:
            process.stdout.close()

    def start(self, stubborn=False, wait_task_id=None, **overrides):
        env = os.environ | {"FLEET_DB": str(self.db), "FLEET_PORT": str(self.port),
                            "FLEET_PUBLIC_PORT": str(self.public_port), "FLEET_TASK_POLL_SECONDS": "0",
                            "FLEET_PLUGINS": "off", "LITELLM_MASTER_KEY": "", "PYTHONUNBUFFERED": "1"} | overrides
        if stubborn or wait_task_id:
            setup = ""
            if wait_task_id:
                setup = f"""
from store import db, init_db
import time
init_db()
with db() as connection:
    connection.execute(\"INSERT INTO tasks (id, title, agent, prompt, mode, repo, state, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)\",
                       ({wait_task_id!r}, \"shutdown wait\", \"claude\", \"wait\", \"auto-edit\", \"/tmp\", \"queued\", time.time(), time.time()))
"""
            stubborn_worker = ""
            if stubborn:
                stubborn_worker = """
async def ignores_cancellation():
    while True:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            continue
controller.evaluations.worker = ignores_cancellation
"""
            command = [sys.executable, "-c", "import asyncio\nimport controller\n" + setup + stubborn_worker + "controller.serve()\n"]
        else:
            command = [sys.executable, str(CONTROLLER)]
        self.proc = subprocess.Popen(command, cwd=CONTROLLER.parent, env=env,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.watch_output(self.proc)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/events/list?limit=1", timeout=1):
                    return
            except OSError:
                time.sleep(0.05)
        self.fail("controller did not start")

    def wait_for_exit(self, seconds):
        try:
            return self.proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            self.fail(f"controller did not exit within {seconds} seconds")

    def wait_for_output(self, process, text, seconds=5):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            with self.output_locks[process.pid]:
                output = self.outputs.get(process.pid, "")
            if text in output:
                return output
            time.sleep(0.05)
        self.fail(f"did not see {text!r} in controller output: {self.captured_output(process)}")

    def captured_output(self, *processes):
        output = []
        for process in processes:
            reader = self.output_readers.get(process.pid)
            if reader and process.poll() is not None:
                reader.join(timeout=1)
            with self.output_locks[process.pid]:
                output.append(f"pid {process.pid}: {self.outputs.get(process.pid, '')}")
        return "\n".join(output)

    def assert_database_is_clean(self):
        with open(f"{self.db}.lock", "a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(lock, fcntl.LOCK_UN)
        with sqlite3.connect(self.db) as conn:
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_sigterm_with_event_stream_exits_cleanly(self):
        task_id = "shutdown-wait"
        self.start(wait_task_id=task_id)
        stream = urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/events", timeout=5)
        long_poll = {}
        poll_done = threading.Event()

        def wait_for_task():
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.port}/api/tasks/wait?ids={task_id}&timeout=60", timeout=65) as response:
                long_poll["status"] = response.status
                long_poll["body"] = json.load(response)
            poll_done.set()

        waiter = threading.Thread(target=wait_for_task)
        waiter.start()
        try:
            time.sleep(0.2)
            self.assertFalse(poll_done.is_set(), "long poll settled before shutdown")
            self.proc.send_signal(signal.SIGTERM)
            self.assertEqual(self.wait_for_exit(12), 0)
            stream.read()
            waiter.join(timeout=3)
            self.assertTrue(poll_done.is_set(), "long poll did not return during shutdown")
            self.assertEqual(long_poll["status"], 200)
            self.assertTrue(long_poll["body"]["timed_out"])
            self.assertEqual(long_poll["body"]["tasks"][0]["id"], task_id)
            self.assert_database_is_clean()
        finally:
            stream.close()

    def test_shutdown_deadline_forces_stuck_controller(self):
        self.start(stubborn=True, FLEET_SHUTDOWN_DEADLINE_SECONDS="1")
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.wait_for_exit(4), 1)
        output = self.captured_output(self.proc)
        self.assertIn("shutdown deadline passed; forcing exit", output)
        self.assertIn("evaluations.worker", output)
        self.assertIn("connections=", output)
        self.assert_database_is_clean()

    def test_lifespan_logs_stubborn_background_task(self):
        self.start(stubborn=True, FLEET_SHUTDOWN_DEADLINE_SECONDS="8")
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.wait_for_exit(11), 1)
        output = self.captured_output(self.proc)
        self.assertIn("background tasks did not stop: evaluations.worker", output)
        self.assert_database_is_clean()

    def test_second_signal_exits_at_once(self):
        self.start(stubborn=True, FLEET_SHUTDOWN_SECONDS="10", FLEET_SHUTDOWN_DEADLINE_SECONDS="10")
        self.proc.send_signal(signal.SIGINT)
        self.proc.send_signal(signal.SIGTERM)
        self.assertEqual(self.wait_for_exit(3), 1)
        self.assert_database_is_clean()

    def test_new_controller_waits_for_lock_then_serves(self):
        self.start()
        first = self.proc
        second_port = free_port()
        env = os.environ | {"FLEET_DB": str(self.db), "FLEET_PORT": str(second_port),
                            "FLEET_PUBLIC_PORT": str(free_port()), "FLEET_TASK_POLL_SECONDS": "0",
                            "FLEET_LOCK_WAIT_SECONDS": "15", "FLEET_PLUGINS": "off", "LITELLM_MASTER_KEY": "",
                            "PYTHONUNBUFFERED": "1"}
        second = subprocess.Popen([sys.executable, str(CONTROLLER)], cwd=CONTROLLER.parent, env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.watch_output(second)
        try:
            try:
                self.wait_for_output(second, "waiting for the previous controller to exit")
                first.send_signal(signal.SIGTERM)
                self.assertEqual(first.wait(timeout=12), 0, self.captured_output(first, second))
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{second_port}/api/events/list?limit=1", timeout=1):
                            break
                    except OSError:
                        time.sleep(.05)
                else:
                    self.fail(f"second controller did not serve\n{self.captured_output(first, second)}")
            except AssertionError as exc:
                self.fail(f"{exc}\n{self.captured_output(first, second)}")
        finally:
            if second.poll() is None:
                second.terminate()
                second.wait(timeout=5)
            self.close_output(second)
        self.proc = None
        self.close_output(first)
        self.assert_database_is_clean()

    def test_lock_wait_exits_three_when_holder_survives(self):
        self.start()
        holder = self.proc
        env = os.environ | {"FLEET_DB": str(self.db), "FLEET_PORT": str(free_port()),
                            "FLEET_PUBLIC_PORT": str(free_port()), "FLEET_TASK_POLL_SECONDS": "0",
                            "FLEET_LOCK_WAIT_SECONDS": "2", "FLEET_PLUGINS": "off", "LITELLM_MASTER_KEY": ""}
        started = time.monotonic()
        second = subprocess.run([sys.executable, str(CONTROLLER)], cwd=CONTROLLER.parent, env=env,
                                capture_output=True, text=True, timeout=5)
        elapsed = time.monotonic() - started
        self.assertEqual(second.returncode, 3)
        self.assertGreaterEqual(elapsed, 2)
        self.assertIn("waiting for the previous controller to exit", second.stdout + second.stderr)
        holder.send_signal(signal.SIGTERM)
        self.assertEqual(holder.wait(timeout=12), 0)
        self.proc = None
        self.close_output(holder)
        self.assert_database_is_clean()


if __name__ == "__main__":
    unittest.main()
