"""Stale MCP tools are detected and reported (docs/SPEC-session-audit-2026-12-05-fixes.md U6).

fleet_status says whether master/mcp/server.py on disk is newer than the running process, so the orchestrator can
report a stale bridge instead of working around a missing parameter.
Run this file in its own process: python3 -m unittest tests/test_mcp_stale.py
"""
import json
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "master" / "mcp"))

try:
    import server  # noqa: E402  (needs the mcp package; the gate installs it)
except ModuleNotFoundError as exc:  # plain python3 lacks httpx/mcp; stub only what import needs (test_tokens.py)
    if not (exc.name or "").startswith(("httpx", "mcp")):
        raise

    class HTTPError(Exception):
        pass

    httpx = types.ModuleType("httpx")
    httpx.HTTPError = HTTPError
    httpx.request = httpx.get = httpx.post = lambda *a, **k: None
    sys.modules["httpx"] = httpx

    class FastMCP:
        def __init__(self, name):
            self.name = name

        def tool(self, *a, **k):
            return lambda function: function

    fastmcp = types.ModuleType("mcp.server.fastmcp")
    fastmcp.FastMCP = FastMCP
    mcp_server = types.ModuleType("mcp.server")
    mcp_server.fastmcp = fastmcp
    mcp = types.ModuleType("mcp")
    mcp.server = mcp_server
    sys.modules.update({"mcp": mcp, "mcp.server": mcp_server, "mcp.server.fastmcp": fastmcp})
    import server  # noqa: E402

FLEET = {"nodes": [], "assignments": [], "budget": {"models": []}, "detail": "kept in the full view"}


class _Stat:
    def __init__(self, mtime):
        self.st_mtime = mtime


class _Source:
    """Stands in for SERVER_FILE so the mtime can be stubbed."""

    def __init__(self, mtime=None, error=None):
        self.mtime, self.error = mtime, error

    def stat(self):
        if self.error:
            raise self.error
        return _Stat(self.mtime)


class McpStale(unittest.TestCase):
    def setUp(self):
        self.saved_file = server.SERVER_FILE
        self.addCleanup(setattr, server, "SERVER_FILE", self.saved_file)

    def test_mcp_info_with_newer_source_reports_stale(self):
        server.SERVER_FILE = _Source(server.STARTED_AT + 5)

        info = server._mcp_info()

        self.assertTrue(info["stale"])
        self.assertEqual(info["started_at"], server.STARTED_AT)
        self.assertEqual(info["source_changed_at"], server.STARTED_AT + 5)

    def test_mcp_info_with_older_source_reports_not_stale(self):
        server.SERVER_FILE = _Source(server.STARTED_AT - 5)

        info = server._mcp_info()

        self.assertFalse(info["stale"])
        self.assertEqual(info["source_changed_at"], server.STARTED_AT - 5)

    def test_mcp_info_with_unreadable_source_fails_closed_as_stale(self):
        server.SERVER_FILE = _Source(error=OSError("cannot read"))

        info = server._mcp_info()

        self.assertTrue(info["stale"])
        self.assertIsNone(info["source_changed_at"])

    def test_fleet_status_trimmed_view_carries_mcp(self):
        server.SERVER_FILE = _Source(server.STARTED_AT - 5)
        saved_controller = server._controller
        self.addCleanup(setattr, server, "_controller", saved_controller)
        server._controller = lambda *a, **k: json.dumps(FLEET)

        out = json.loads(server.fleet_status())

        self.assertEqual(out["mcp"], {"started_at": server.STARTED_AT,
                                      "source_changed_at": server.STARTED_AT - 5, "stale": False})

    def test_fleet_status_full_view_carries_mcp(self):
        server.SERVER_FILE = _Source(server.STARTED_AT + 5)
        saved_controller = server._controller
        self.addCleanup(setattr, server, "_controller", saved_controller)
        server._controller = lambda *a, **k: json.dumps(FLEET)

        out = json.loads(server.fleet_status(full=True))

        self.assertTrue(out["mcp"]["stale"])
        self.assertEqual(out["detail"], "kept in the full view")


if __name__ == "__main__":
    unittest.main()
