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

import httpx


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


def loop_snapshot(port: int, output_tail: str) -> dict:
    try:
        response = httpx.get(f"http://127.0.0.1:{port}/api/loops", timeout=5)
    except httpx.HTTPError as exc:
        raise AssertionError(f"GET /api/loops failed: {exc}: {output_tail}") from exc
    if response.status_code != 200:
        raise AssertionError(f"GET /api/loops returned {response.status_code}: {response.text[-500:]}")
    snapshot = response.json()
    for name in ("poll", "leader"):
        if snapshot.get(name, {}).get("passes", 0) <= 0:
            raise AssertionError(f"GET /api/loops has no {name} passes: {snapshot}")
    return snapshot


class LoopMeasurementTests(unittest.TestCase):
    def setUp(self):
        loopstats.reset()

    def test_snapshot_records_passes_and_total_seconds(self):
        clock = iter((0.0, 1.25))
        cpu_clock = iter((0.0, 0.5))
        with patch.object(loopstats, "CLOCK", lambda: next(clock)), \
                patch.object(loopstats, "CPU_CLOCK", lambda: next(cpu_clock)):
            with loopstats.measure("leader", 3):
                pass

        self.assertEqual(loopstats.snapshot()["leader"], {"passes": 1, "seconds": 1.25, "cpu_seconds": 0.5})

    def test_slow_loop_is_logged_once_per_minute(self):
        clock = iter((0.0, 4.0, 5.0, 9.0, 65.0, 69.0))
        with patch.object(loopstats, "CLOCK", lambda: next(clock)), \
                patch.object(loopstats, "CPU_CLOCK", return_value=0), patch("builtins.print") as printed:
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
        self.assertTrue(all(value["passes"] >= 1 and value["seconds"] >= 0 and value["cpu_seconds"] >= 0
                            for value in response.json().values()))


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
        output_path = TMP / "controller-output.log"
        output = output_path.open("w+")
        process = subprocess.Popen([sys.executable, str(CONTROLLER / "controller.py")], cwd=CONTROLLER,
                                   env=environment, stdout=output, stderr=subprocess.STDOUT, text=True)
        try:
            time.sleep(30)
            output.flush()
            warmup_tail = output_path.read_text()[-500:]
            self.assertIsNone(process.poll(), f"controller exited during warm-up: {warmup_tail}")
            loop_snapshot(local_port, warmup_tail)
            started = time.monotonic()
            time.sleep(60)
            elapsed = time.monotonic() - started
            output.flush()
            measurement_tail = output_path.read_text()[-500:]
            self.assertIsNone(process.poll(), f"controller exited during measurement: {measurement_tail}")
            snapshot = loop_snapshot(local_port, measurement_tail)
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
            output.close()
        tail = output_path.read_text()[-500:]
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu_seconds = (usage.ru_utime + usage.ru_stime) - (baseline.ru_utime + baseline.ru_stime)
        percent = cpu_seconds / elapsed * 100
        print(f"controller idle CPU: {percent:.2f}%")
        print(f"controller loops: {snapshot}")
        self.assertLess(percent, 10, f"idle CPU was {percent:.2f}%: {tail}")
