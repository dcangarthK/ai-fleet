"""S2 of docs/SPEC-session-audit-fixes-2026-12-06.md: MCP result size and waits. Stubbed controller replies,
one test class per numbered point. Run:
uv run --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest -v tests/test_mcp_trim.py
"""
import inspect
import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "master" / "mcp"))
sys.path.insert(0, str(ROOT / "master" / "controller"))

import server  # noqa: E402


class Reply:
    def __init__(self, status, body=None, text=None):
        self.status_code, self.is_error = status, status >= 400
        self._body = body
        self.text = text if text is not None else json.dumps(body)
        self.content = self.text.encode()

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


class Stub(unittest.TestCase):
    def setUp(self):
        self.saved = (server.httpx.request, server.httpx.get, server._event_cursor)
        self.env = os.environ.pop("FLEET_MCP_TRIM", None)
        self.sent = []

    def tearDown(self):
        server.httpx.request, server.httpx.get, server._event_cursor = self.saved
        if self.env is not None:
            os.environ["FLEET_MCP_TRIM"] = self.env

    def reply(self, reply):
        def request(method, url, **kw):
            self.sent.append((method, url, kw.get("json")))
            return reply
        server.httpx.request = request


PLAN = {"revision": 42, "warnings": ["w1 is open but a next step names the owner"],
        "items": [{"work_item": f"w{i}", "status": "open", "revision": i, "next_steps": ["x" * 500],
                   "contract": {"repos": [{"repo": "/r"}]}} for i in range(1, 30)]}


class PlanWrites(Stub):  # S2.1
    def test_put_plan_returns_only_written_items(self):
        self.reply(Reply(200, PLAN))
        out = json.loads(server.put_plan([{"work_item": "w1", "status": "open", "next_steps": ["a"]}]))
        self.assertEqual(out, {"revision": 42, "items": [{"work_item": "w1", "status": "open", "revision": 1}],
                               "warnings": PLAN["warnings"]})

    def test_update_plan_item_returns_only_that_item(self):
        self.reply(Reply(200, {k: v for k, v in PLAN.items() if k != "warnings"}))
        out = json.loads(server.update_plan_item("w3", ["a"], "open", 2))
        self.assertEqual(out, {"revision": 42, "items": [{"work_item": "w3", "status": "open", "revision": 3}]})

    def test_full_returns_whole_reply(self):
        self.reply(Reply(200, PLAN))
        self.assertEqual(json.loads(server.put_plan([{"work_item": "w1"}], full=True)), PLAN)
        self.assertEqual(json.loads(server.update_plan_item("w3", [], "open", 2, full=True)), PLAN)


class PlanLead(Stub):  # docs/SPEC-session-audit-2026-12-05-fixes.md U3: the lead flag reaches the controller
    def test_put_plan_passes_an_item_lead_through(self):
        self.reply(Reply(200, PLAN))
        server.put_plan([{"work_item": "w1", "lead": True}])
        self.assertIs(self.sent[-1][2]["items"][0]["lead"], True)

    def test_update_plan_item_sends_lead_only_when_given(self):
        self.reply(Reply(200, PLAN))
        server.update_plan_item("w3", ["a"], "open", 2)
        self.assertNotIn("lead", self.sent[-1][2])
        server.update_plan_item("w3", ["a"], "open", 2, lead=True)
        self.assertIs(self.sent[-1][2]["lead"], True)


class WaitClamp(Stub):  # S2.2
    def test_timeout_clamped_to_1500(self):
        urls = []

        def get(url, **kw):
            urls.append((url, kw.get("timeout")))
            return Reply(200, {"tasks": [{"id": "t1", "state": "done"}], "timed_out": False})
        server.httpx.get = get
        server._event_cursor = lambda: None
        server.wait_tasks(["t1"], timeout_seconds=99999)
        self.assertTrue(urls)
        for _, timeout in urls:
            self.assertLessEqual(timeout, 1500 + 30)
        self.assertIn("1500", server.wait_tasks.__doc__ or inspect.getdoc(server.wait_tasks))

    def test_clamp_bounds_the_deadline(self):
        self.assertEqual(server.WAIT_MAX_SECONDS, 1500)

    def test_timeout_seconds_above_the_max_stops_at_the_clamped_deadline(self):
        """99999 s must not hold the wait: with a fake clock the polls stop near WAIT_MAX_SECONDS, not 99999."""
        clock = {"now": 0}
        polls = []

        def monotonic():
            clock["now"] += 1000
            return clock["now"]

        def get(url, **kw):
            polls.append(url)
            return Reply(200, {"tasks": [{"id": "t1", "state": "working"}], "timed_out": False})
        saved = server.time.monotonic
        server.time.monotonic, server.httpx.get, server._event_cursor = monotonic, get, lambda: None
        try:
            out = json.loads(server.wait_tasks(["t1"], timeout_seconds=99999))
        finally:
            server.time.monotonic = saved
        self.assertEqual(server.WAIT_MAX_SECONDS, 1500)
        self.assertTrue(out["timed_out"])
        self.assertLessEqual(len(polls), 5, polls)


class NonJson(Stub):  # S2.3
    def test_controller_non_json_error(self):
        self.reply(Reply(502, text="<html>" + "b" * 1000))
        out = server.task_log("t1")
        self.assertTrue(out.startswith("controller error 502: <html>"), out)
        self.assertEqual(len(out), len("controller error 502: ") + 300)

    def test_controller_non_json_ok(self):
        self.reply(Reply(200, text="plain"))
        self.assertEqual(server.task_diff("t1"), "controller error 200: plain")

    def test_wait_tasks_non_json(self):
        server.httpx.get = lambda url, **kw: Reply(500, text="Internal Server Error")
        server._event_cursor = lambda: None
        self.assertEqual(server.wait_tasks(["t1"], 5), "controller error 500: Internal Server Error")

    def test_wait_tasks_json_error(self):
        server.httpx.get = lambda url, **kw: Reply(404, {"detail": "unknown task"})
        server._event_cursor = lambda: None
        self.assertEqual(server.wait_tasks(["t1"], 5), "error 404: unknown task")

    def test_wait_batch_non_json(self):
        server.httpx.get = lambda url, **kw: Reply(503, text="down")
        self.assertEqual(server.wait_batch("b1", 5), "controller error 503: down")


TASK = {"id": "t1", "state": "review", "verdict": "LGTM", "cap": {"hit": "turns"}, "result": "done text",
        "gate_output": "g" * 5000, "agent": "claude", "kind": "build", "model": "m", "work_item": "w",
        "branch": "fleet/t1", "created_at": 1.0, "prompt": "p" * 5000, "node_id": "n"}


class Views(Stub):  # S2.4
    def test_task_status_result_view(self):
        self.reply(Reply(200, TASK))
        out = json.loads(server.task_status("t1", view="result"))
        self.assertEqual(set(out), {"id", "state", "verdict", "cap", "result"})
        self.assertEqual(out["result"], "done text")

    def test_list_tasks_trimmed(self):
        self.reply(Reply(200, [TASK, TASK]))
        rows = json.loads(server.list_tasks())
        self.assertEqual(rows[0], {k: TASK[k] for k in
                                   ("id", "state", "kind", "agent", "model", "work_item", "branch", "created_at")})

    def test_list_tasks_full(self):
        self.reply(Reply(200, [TASK]))
        self.assertEqual(json.loads(server.list_tasks(full=True)), [TASK])

    def test_list_tasks_trim_off_env(self):
        os.environ["FLEET_MCP_TRIM"] = "0"
        try:
            self.reply(Reply(200, [TASK]))
            self.assertEqual(json.loads(server.list_tasks()), [TASK])
        finally:
            os.environ.pop("FLEET_MCP_TRIM")

    def test_results_are_compact(self):
        self.reply(Reply(200, TASK))
        self.assertNotIn("\n", server.task_status("t1", full=True))
        self.assertNotIn("\n", server.task_status("t1"))
        self.reply(Reply(200, [TASK]))
        self.assertNotIn("\n", server.list_tasks())


class LinkDoc(unittest.TestCase):  # S2.5
    def test_spawn_task_lists_links(self):
        from lineage import LINKS
        doc = server.spawn_task.__doc__ or ""
        for link in LINKS:
            self.assertIn(link, doc)
        self.assertIn("link: one of " + ", ".join(LINKS), " ".join(doc.split()))



class CleanupReport(Stub):  # S4: the trimmed cleanup result keeps which ids were requested and acted on
    def test_trimmed_cleanup_keeps_cleanup_of(self):
        of = {"requested": "t-root", "acted_on": "t-tip"}
        self.reply(Reply(200, {"id": "t-tip", "state": "failed", "prompt": "x" * 500, "branch_kept": True,
                               "reason": "not merged", "cleanup_of": of}))
        out = json.loads(server.cleanup_task("t-root"))
        self.assertEqual(out["cleanup_of"], of)
        self.assertNotIn("prompt", out)

class WaitAnswers(Stub):  # V3.1: one entry for every id asked for
    def serve(self, rows, wait_body):
        """The wait route answers wait_body; a settled row is read in full from /api/tasks/<id>."""
        def request(method, url, **kw):
            self.sent.append((method, url, kw.get("json")))
            task_id = url.rsplit("/", 1)[-1]
            return Reply(200, rows[task_id]) if task_id in rows else Reply(404, {"detail": "unknown task"})
        server.httpx.request = request
        server.httpx.get = lambda url, **kw: Reply(200, wait_body)
        server._event_cursor = lambda: None

    def test_a_missing_id_is_unknown_and_states_are_not_empty(self):
        self.serve({"t1": {"id": "t1", "state": "done", "kind": "build", "result": "ok"}},
                   {"tasks": [{"id": "t1", "state": "done"}], "timed_out": False})
        out = json.loads(server.wait_tasks(["t1", "t2"]))
        by_id = {t["id"]: t for t in out["tasks"]}
        self.assertEqual(set(by_id), {"t1", "t2"})
        self.assertEqual(by_id["t2"], {"id": "t2", "state": "unknown",
                                       "reason": "not returned by the controller"})
        self.assertTrue([t["state"] for t in out["tasks"]])

    def test_an_empty_controller_answer_still_answers_every_id(self):
        self.serve({}, {"tasks": [], "timed_out": False})
        out = json.loads(server.wait_tasks(["t1", "t2"]))
        self.assertEqual([(t["id"], t["state"]) for t in out["tasks"]],
                         [("t1", "unknown"), ("t2", "unknown")])

    def test_a_replaced_successor_asked_for_keeps_its_own_entry(self):
        rows = {"t1": {"id": "t1", "state": "failed", "replaced_by": "t2"},
                "t2": {"id": "t2", "state": "done", "kind": "build", "result": "ok"}}
        self.serve(rows, {"tasks": [{"id": "t1", "state": "failed"}, {"id": "t2", "state": "done"}],
                          "timed_out": False})
        out = json.loads(server.wait_tasks(["t1", "t2"]))
        self.assertEqual([t["id"] for t in out["tasks"]], ["t1", "t2"])


class ReviewVerdict(Stub):  # V3.2: a settled review always shows a verdict
    def test_settled_review_with_no_verdict_line_is_none(self):
        for kind in ("review", "re_review", "final_review", "security_review"):
            for state in ("review", "done", "failed", "capped"):
                out = server.trim_task({"id": "t-1", "state": state, "kind": kind,
                                        "result": "a summary with no verdict line"})
                self.assertEqual(out["verdict"], "none", (kind, state))
                self.assertNotIsInstance(out["verdict"], list)

    def test_active_review_with_no_verdict_line_is_not_none_yet(self):
        out = server.trim_task({"id": "t-1", "state": "working", "kind": "review", "result": "still going"})
        self.assertEqual(out["verdict"], "")

    def test_a_non_review_task_without_a_verdict_stays_empty(self):
        out = server.trim_task({"id": "t-1", "state": "done", "kind": "build", "result": "built"})
        self.assertEqual(out["verdict"], "")


class LeftoverWorktrees(Stub):  # V8: the trimmed fleet status keeps leftover_worktrees
    def test_trimmed_and_full_fleet_status_keep_leftover_worktrees(self):
        leftovers = {"count": 3, "ids": ["t-00000001", "t-00000002", "t-00000004"]}
        self.reply(Reply(200, {"nodes": [], "assignments": [], "budget": {}, "leftover_worktrees": leftovers}))
        self.assertEqual(json.loads(server.fleet_status())["leftover_worktrees"], leftovers)
        self.assertEqual(json.loads(server.fleet_status(full=True))["leftover_worktrees"], leftovers)


if __name__ == "__main__":
    unittest.main()
