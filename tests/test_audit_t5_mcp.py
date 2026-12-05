"""T5 of docs/SPEC-tandem-audit-fixes-2026-12-05.md, MCP side: schema hints on 400/422, wait_tasks stuck and
replaced_by following, cap in the trimmed view, no_gate_reason on spawn_task. Run:
uv run --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest -v tests/test_audit_t5_mcp.py
"""
import json
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "master" / "mcp"))
sys.path.insert(0, str(ROOT / "master" / "controller"))

import server  # noqa: E402


class Reply:
    def __init__(self, status, body):
        self.status_code, self.is_error, self.content = status, status >= 400, b"x"
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class Stub(unittest.TestCase):
    def setUp(self):
        self.saved = (server.httpx.request, server.httpx.get)
        self.sent = []
        self.replies = {}

    def tearDown(self):
        server.httpx.request, server.httpx.get = self.saved

    def stub_request(self, status, detail):
        def request(method, url, **kw):
            self.sent.append((method, url, kw.get("json")))
            return Reply(status, {"detail": detail})
        server.httpx.request = request


class Hints(Stub):
    def check(self, detail, expect, status=422):
        self.stub_request(status, detail)
        out = server.spawn_task(agent="claude", prompt="x")
        self.assertIn(f"error {status}", out)
        self.assertIn("hint: " + expect, out)

    def test_hints_for_each_field(self):
        self.check("gate profile foo not on node n1", "gate:", 400)
        self.check([{"loc": ["body", "brief", "context_refs"], "msg": "bad"}], "context_refs: list")
        self.check("link must be one of retry", "link: one of retry, resume")
        self.check("contract.repos[0] needs repo", 'contract.repos: [{"repo"')
        self.check("kind 'x' is not allowed", "kind: one of build")

    def test_put_plan_gets_a_hint(self):
        self.stub_request(422, "contract.repos is wrong")
        self.assertIn('hint: contract.repos: [{"repo": "<abs path>"}]', server.put_plan([{"work_item": "w"}]))

    def test_no_hint_when_no_field_is_named_or_status_is_other(self):
        self.stub_request(400, "prompt is empty")
        self.assertNotIn("hint:", server.spawn_task(agent="claude"))
        self.stub_request(500, "gate exploded")
        self.assertNotIn("hint:", server.spawn_task(agent="claude"))

    def test_spawn_task_sends_no_gate_reason(self):
        self.stub_request(400, "a build needs a gate profile, or no_gate_reason")
        out = server.spawn_task(agent="claude", prompt="x", kind="build", no_gate_reason="docs only")
        self.assertEqual(self.sent[-1][2]["no_gate_reason"], "docs only")
        self.assertIn("hint: gate:", out)


def row(**kw):
    return {"id": "t-1", "state": "queued", "created_at": time.time() - 3600, "updated_at": time.time() - 3600,
            "error": None, "node_id": "n1", **kw}


class Stuck(Stub):
    def test_queued_with_reason_over_five_minutes_is_stuck(self):
        out = server._mark_stuck(row(error="runner offline"))
        self.assertEqual((out["state"], out["stuck"]), ("stuck", "runner offline"))
        self.assertTrue(server._wait_done([out], False))

    def test_young_or_reasonless_queue_is_not_stuck(self):
        self.assertEqual(server._mark_stuck(row(error="x", updated_at=time.time() - 60))["state"], "queued")
        self.assertEqual(server._mark_stuck(row())["state"], "queued")

    def test_unapproved_node_is_stuck(self):
        self.assertEqual(server._mark_stuck(row(node_status="pending"))["stuck"], "node n1 is pending")

    def test_other_states_untouched(self):
        self.assertEqual(server._mark_stuck(row(state="working", error="x"))["state"], "working")

    def test_wait_tasks_returns_stuck_early(self):
        def get(url, **kw):
            if "/api/tasks/wait" in url:
                return Reply(200, {"timed_out": True, "tasks": [{"id": "t-1", "state": "queued", "title": "x"}]})
            return Reply(200, {})
        server.httpx.get = get
        server.httpx.request = lambda method, url, **kw: Reply(200, row(error="no node has opencode")
                                                                if "/api/tasks/t-1" in url else [])
        out = json.loads(server.wait_tasks(["t-1"], timeout_seconds=120))
        self.assertEqual(out["tasks"][0]["id"], "t-1")
        self.assertEqual(out["tasks"][0]["state"], "stuck")
        self.assertFalse(out["timed_out"])


class Follow(Stub):
    def test_replaced_by_is_followed_with_both_ids(self):
        rows = {"t-1": {"id": "t-1", "state": "failed", "replaced_by": "t-2"},
                "t-2": {"id": "t-2", "state": "review", "result": "VERDICT: approve"}}
        server.httpx.request = lambda method, url, **kw: Reply(200, rows[url.rsplit("/", 1)[1]])
        out = server._follow_replaced(rows["t-1"])
        self.assertEqual((out["id"], out["replaces"]), ("t-2", "t-1"))

    def test_handoff_resolution_is_followed_and_chains(self):
        rows = {"t-1": {"id": "t-1", "state": "failed", "resolution": json.dumps({"kind": "handed_off", "task_id": "t-2"})},
                "t-2": {"id": "t-2", "state": "failed", "replaced_by": "t-3"},
                "t-3": {"id": "t-3", "state": "done"}}
        server.httpx.request = lambda method, url, **kw: Reply(200, rows[url.rsplit("/", 1)[1]])
        out = server._follow_replaced(rows["t-1"])
        self.assertEqual((out["id"], out["replaces"]), ("t-3", "t-1"))

    def test_task_without_successor_is_unchanged(self):
        t = {"id": "t-1", "state": "done"}
        self.assertIs(server._follow_replaced(t), t)


class Cap(unittest.TestCase):
    def test_cap_kept_when_present(self):
        out = server.trim_task({"id": "t-1", "state": "capped", "cap": "context 155k/150k"})
        self.assertEqual(out["cap"], "context 155k/150k")

    def test_absent_cap_changes_nothing(self):
        self.assertNotIn("cap", server.trim_task({"id": "t-1", "state": "done"}))


if __name__ == "__main__":
    unittest.main()
