"""Small, process-local accounting for controller background-loop passes.

CPU seconds use the process clock, so concurrent tasks share it and each loop's value is an upper bound.
"""
import time
from contextlib import contextmanager


CLOCK = time.monotonic
CPU_CLOCK = time.process_time
LOG_INTERVAL = 60.0
LOOPS = ("controller", "pipeline", "batch", "retention", "leader", "poll", "resume", "disk_guard", "evaluations", "live")
_stats = {name: {"passes": 0, "seconds": 0.0, "cpu_seconds": 0.0} for name in LOOPS}
_last_summary = 0.0
_last_slow: dict[str, float] = {}


def reset() -> None:
    """Clear process-local values; test support only."""
    global _last_summary
    for values in _stats.values():
        values.update(passes=0, seconds=0.0, cpu_seconds=0.0)
    _last_summary = 0.0
    _last_slow.clear()


def snapshot() -> dict[str, dict[str, float | int]]:
    """Return a stable copy suitable for the read-only status endpoint."""
    return {name: {"passes": values["passes"], "seconds": values["seconds"],
                   "cpu_seconds": values["cpu_seconds"]} for name, values in _stats.items()}


def _log_summary(now: float) -> None:
    global _last_summary
    if now - _last_summary < LOG_INTERVAL:
        return
    _last_summary = now
    parts = [f"{name} {values['passes']} passes {values['seconds']:.1f}s {values['cpu_seconds']:.1f}cpu-s"
             for name, values in _stats.items()]
    print("loops: " + ", ".join(parts), flush=True)


@contextmanager
def measure(name: str, interval: float):
    """Record one loop pass and report a pass that exceeds its own interval."""
    if name not in _stats:
        raise ValueError(f"unknown loop: {name}")
    started = CLOCK()
    cpu_started = CPU_CLOCK()
    try:
        yield
    finally:
        finished = CLOCK()
        elapsed = finished - started
        cpu_elapsed = CPU_CLOCK() - cpu_started
        values = _stats[name]
        values["passes"] += 1
        values["seconds"] += elapsed
        values["cpu_seconds"] += cpu_elapsed
        if elapsed > interval and finished - _last_slow.get(name, float("-inf")) >= LOG_INTERVAL:
            _last_slow[name] = finished
            print(f"slow loop: {name} took {elapsed:.1f}s", flush=True)
        _log_summary(finished)
