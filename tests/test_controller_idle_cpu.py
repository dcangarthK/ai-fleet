"""Controller idle-loop instrumentation (SPEC-controller-shutdown-cpu-2026-12-06 C1-C3).

Run this file in its own process:
uv run -q --with fastapi --with uvicorn --with httpx python -m unittest -v tests/test_controller_idle_cpu.py
"""
import os
import resource
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


TMP = Path(tempfile.mkdtemp(prefix="fleet-idle-cpu-"))
os.environ.update({"FLEET_DB": str(TMP / "fleet.db"), "FLEET_TASK_POLL_SECONDS": "0"})
CONTROLLER = Path(__file__).resolve().parents[1] / "master" / "controller"
sys.path.insert(0, str(CONTROLLER))

from fastapi.testclient import TestClient  # noqa: E402
import controller  # noqa: E402
import loopstats  # noqa: E402
import store  # noqa: E402


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def idle_fixture(path: Path) -> None:
    previous_path = store.DB_PATH
    try:
        store.DB_PATH = path
        store.init_db()
        with store.db() as connection:
            connection.executemany("INSERT INTO tasks (id, state) VALUES (?, ?)",
                                   [(f"finished-{number}", "done") for number in range(2_650)] +
                                   [(f"cancelled-{number}", "cancelled") for number in range(50)])
    finally:
        store.DB_PATH = previous_path


class LoopMeasurementTests(unittest.TestCase):
    def setUp(self):
        loopstats.reset()

    def test_snapshot_records_passes_and_total_seconds(self):
        clock = iter((0.0, 1.25))
        with patch.object(loopstats, "CLOCK", lambda: next(clock)):
            with loopstats.measure("leader", 3):
                pass

        self.assertEqual(loopstats.snapshot()["leader"], {"passes": 1, "seconds": 1.25})

    def test_slow_loop_is_logged_once_per_minute(self):
        clock = iter((0.0, 4.0, 5.0, 9.0, 65.0, 69.0))
        with patch.object(loopstats, "CLOCK", lambda: next(clock)), patch("builtins.print") as printed:
            for _ in range(3):
                with loopstats.measure("leader", 3):
                    pass

        slow = [str(call) for call in printed.call_args_list if "slow loop:" in str(call)]
        self.assertEqual(len(slow), 2)


class LoopsRouteTests(unittest.TestCase):
    def setUp(self):
        loopstats.reset()

    def test_get_loops_returns_passes_and_seconds_for_every_background_loop(self):
        for name in loopstats.LOOPS:
            with loopstats.measure(name, 1):
                pass
        with TestClient(controller.app, base_url="http://127.0.0.1") as client:
            response = client.get("/api/loops", headers={"X-Fleet": "1"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), set(loopstats.LOOPS))
        self.assertTrue(all(value["passes"] >= 1 and value["seconds"] >= 0 for value in response.json().values()))


class IdleCpuTests(unittest.TestCase):
    def test_controller_idle_cpu_stays_below_ten_percent_of_one_core(self):
        fixture = TMP / "idle-fixture.db"
        idle_fixture(fixture)
        try:
            local_port, public_port = free_port(), free_port()
        except PermissionError:
            self.skipTest("temporary listener unavailable in this sandbox")
        environment = os.environ | {"FLEET_DB": str(fixture), "FLEET_PORT": str(local_port),
                                    "FLEET_PUBLIC_PORT": str(public_port), "FLEET_TASK_POLL_SECONDS": "3",
                                    "FLEET_POLL_SECONDS": "30", "PYTHONDONTWRITEBYTECODE": "1"}
        baseline = resource.getrusage(resource.RUSAGE_CHILDREN)
        process = subprocess.Popen([sys.executable, str(CONTROLLER / "controller.py")], cwd=CONTROLLER,
                                   env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            time.sleep(30)
            started = time.monotonic()
            time.sleep(60)
            elapsed = time.monotonic() - started
        finally:
            process.terminate()
            _, stderr = process.communicate(timeout=15)
            process.stdout.close()
            process.stderr.close()
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu_seconds = (usage.ru_utime + usage.ru_stime) - (baseline.ru_utime + baseline.ru_stime)
        percent = cpu_seconds / elapsed * 100
        self.assertLess(percent, 10, f"idle CPU was {percent:.2f}%: {stderr[-500:]}")
