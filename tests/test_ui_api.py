"""Console revamp routes: /api/work, /api/search, /api/ask (docs/SPEC-ui-revamp.md 5, 6a). Run in its own process:
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_ui_api.py
"""
import time
import unittest
from unittest import mock

from tests.test_controller import W
from tests.test_live import LiveBase

from fastapi.testclient import TestClient

import auth
import controller
import lineage
import tasks
import ui_api
from store import db

ROOT, CHILD = "t-aa11bb22", "t-cc33dd44"


def put_task(task_id, parent=None, title="t", state="done", created=None, **extra):
    cols = {"id": task_id, "parent_id": parent, "title": title, "agent": "claude", "model": "m", "prompt": "p",
            "state": state, "created_at": created or time.time(), "updated_at": time.time(), "node_id": "master",
            "branch": f"fleet/{task_id}", "result": "", "kind": "build", "stage": "build-1"} | extra
    names = ",".join(cols)
    marks = ",".join("?" * len(cols))
    with db() as c:
        c.execute(f"INSERT OR REPLACE INTO tasks ({names}) VALUES ({marks})", list(cols.values()))


class _Url:
    def __init__(self, path):
        self.path = path


class _Req:
    def __init__(self, method, path):
        self.method = method
        self.url = _Url(path)


async def no_log(task):
    return ""


class UiApiTests(LiveBase):
    def setUp(self):
        super().setUp()
        with db() as c:
            c.execute("DELETE FROM tasks WHERE id IN (?,?,?)", (ROOT, CHILD, "t-dd55ee66"))
            c.execute("DELETE FROM roles WHERE name='zzrole'")
        put_task(ROOT, title="Greeting revamp", created=time.time() - 10, result="root result")
        put_task(CHILD, parent=ROOT, title="Fix attempt", state="failed", kind="fix", stage="fix-1",
                 gate_result='{"passed": false, "output": "boom password=hunter2"}')
        self.saved = (ui_api.fetch_log, ui_api.chat)

    def tearDown(self):
        ui_api.fetch_log, ui_api.chat = self.saved
        super().tearDown()

    def test_work_shape_and_order(self):
        r = self.c.get(f"/api/work/{ROOT}")
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["root_id"], ROOT)
        self.assertEqual([a["id"] for a in body["attempts"]], [ROOT, CHILD])
        fix = body["attempts"][1]
        for key in ("state", "kind", "stage", "agent", "model", "account", "node", "gate", "tokens"):
            self.assertIn(key, fix)
        self.assertEqual((fix["state"], fix["kind"], fix["stage"], fix["node"]), ("failed", "fix", "fix-1", "master"))
        self.assertFalse(fix["gate"]["passed"])
        self.assertNotIn("hunter2", r.text)
        self.assertIn("chain", body)
        self.assertIn("tokens", body)

    def test_lineage_shape_edges_lanes_events(self):
        now = time.time()
        put_task(ROOT, title="Greeting revamp", created=now - 100, started_at=now - 90, ended_at=now - 50)
        put_task(CHILD, parent=ROOT, title="Fix attempt", state="failed", kind="fix", stage="fix-1", link="fix",
                 created=now - 49, started_at=now - 40, ended_at=now - 5,
                 gate_result='{"passed": false, "output": "boom password=hunter2"}')
        r = self.c.get("/api/lineage", params={"since": now - 500, "until": now + 1})
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        by_id = {n["id"]: n for n in body["nodes"]}
        for key in ("root_id", "parent_id", "link", "kind", "stage", "agent", "model", "account", "node", "state",
                    "created_at", "started_at", "ended_at", "tokens", "lane"):
            self.assertIn(key, by_id[CHILD])
        self.assertEqual(by_id[CHILD]["root_id"], ROOT)
        self.assertTrue(by_id[CHILD]["gate_failed"])
        self.assertEqual([(e["from"], e["to"], e["link"]) for e in body["edges"] if e["to"] == CHILD],
                         [(ROOT, CHILD, "fix")])
        self.assertIn(by_id[CHILD]["lane"], [lane["id"] for lane in body["lanes"]])
        marks = [e for e in body["events"] if e["task_id"] == CHILD and e.get("mark") == "gate"]
        self.assertEqual(len(marks), 1)
        stamps = [e["ts"] for e in body["events"]]
        self.assertEqual(stamps, sorted(stamps))
        self.assertNotIn("hunter2", r.text)

    def test_lineage_window_and_root(self):
        now = time.time()
        put_task(ROOT, created=now - 5000, ended_at=now - 4000)
        put_task(CHILD, parent=ROOT, created=now - 10, link="fix")
        recent = {n["id"] for n in self.c.get("/api/lineage", params={"since": now - 60}).json()["nodes"]}
        self.assertIn(CHILD, recent)
        self.assertNotIn(ROOT, recent)
        whole = self.c.get("/api/lineage", params={"root": ROOT, "since": now - 60}).json()
        self.assertEqual({n["id"] for n in whole["nodes"]}, {ROOT, CHILD})
        self.assertEqual(self.c.get("/api/lineage", params={"root": "t-00000000"}).status_code, 404)

    def test_lineage_handoff_link_and_state_events(self):
        now = time.time()
        put_task(ROOT, state="failed", created=now - 100, started_at=now - 90, ended_at=now - 60, error="limit")
        put_task(CHILD, parent=ROOT, link="retry", created=now - 59)
        with db() as c:
            c.execute("INSERT INTO events (ts,task_id,type,data) VALUES (?,?,?,?)",
                      (now - 80, ROOT, "task.working", '{"from": "starting"}'))
            c.execute("INSERT INTO events (ts,task_id,type,data) VALUES (?,?,?,?)",
                      (now - 70, ROOT, "budget.limit", '{"account": "a"}'))
            c.execute("INSERT INTO events (ts,task_id,type,data) VALUES (?,?,?,?)",
                      (now - 69, ROOT, "task.title_changed", '{"title": "x"}'))
        body = self.c.get("/api/lineage", params={"root": ROOT}).json()
        rooted = [e for e in body["events"] if e["task_id"] == ROOT]
        self.assertIn(("starting", "working"), [(e.get("from"), e.get("to")) for e in rooted])
        self.assertIn("limit", [e.get("mark") for e in rooted])
        self.assertNotIn("task.title_changed", [e["type"] for e in rooted])

    def test_work_404(self):
        self.assertEqual(self.c.get("/api/work/t-00000000").status_code, 404)
        self.assertEqual(self.c.get(f"/api/work/{CHILD}").status_code, 404)  # a child is not a work item root

    def test_work_detail_attempts_carry_resolution_and_superseded_by(self):
        ids = ("t-ee11ee11", "t-ee22ee22", "t-ee33ee33", "t-ee44ee44")
        with db() as c:
            c.execute("DELETE FROM tasks WHERE id IN (?,?,?,?)", ids)
        root, superseded, resolved, success = ids
        put_task(root, title="Capped work", state="done", created=time.time() - 30, link="build")
        put_task(superseded, parent=root, state="capped", created=time.time() - 20, link="fix")
        put_task(resolved, parent=root, state="capped", created=time.time() - 19, link="other",
                 resolution='{"kind": "dismissed", "at": 1}')
        put_task(success, parent=root, state="done", created=time.time() - 10, link="fix")
        by_id = {a["id"]: a for a in self.c.get(f"/api/work/{root}").json()["attempts"]}
        self.assertEqual(by_id[superseded]["superseded_by"], success)
        self.assertIsNone(by_id[superseded]["resolution"])
        self.assertEqual(by_id[resolved]["resolution"]["kind"], "dismissed")
        self.assertIsNone(by_id[resolved]["superseded_by"])
        self.assertIsNone(by_id[success]["superseded_by"])
        with db() as c:
            c.execute("DELETE FROM tasks WHERE id IN (?,?,?,?)", ids)

    def test_work_list_entries_carry_state_resolution_and_superseded_by(self):
        ids = ("t-ff11ff11", "t-ff22ff22", "t-ff33ff33", "t-ff44ff44", "t-ff55ff55")
        with db() as c:
            c.execute("DELETE FROM tasks WHERE id IN (?,?,?,?,?)", ids)
        root, superseded, resolved, plain, success = ids
        put_task(root, title="Listed work", state="done", created=time.time() - 40, link="build")
        put_task(superseded, parent=root, state="capped", created=time.time() - 30, link="fix")
        put_task(resolved, parent=root, state="capped", created=time.time() - 29, link="other",
                 resolution='{"kind": "dismissed", "at": 1}')
        put_task(plain, parent=root, state="capped", created=time.time() - 28, link="third")
        put_task(success, parent=root, state="done", created=time.time() - 10, link="fix")
        items = self.c.get("/api/work", params={"limit": 500}).json()
        entries = {a["id"]: a for i in items if i["root_id"] == root for a in i["attempts"]}
        self.assertEqual(entries[superseded]["state"], "capped")
        self.assertEqual(entries[superseded]["superseded_by"], success)
        self.assertIsNone(entries[superseded]["resolution"])
        self.assertEqual(entries[resolved]["resolution"]["kind"], "dismissed")
        self.assertIsNone(entries[resolved]["superseded_by"])
        self.assertEqual(entries[plain]["state"], "capped")
        self.assertIsNone(entries[plain]["resolution"])
        self.assertIsNone(entries[plain]["superseded_by"])
        with db() as c:
            c.execute("DELETE FROM tasks WHERE id IN (?,?,?,?,?)", ids)

    def test_work_404_for_a_child_names_its_root(self):
        r = self.c.get(f"/api/work/{CHILD}")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["root_id"], ROOT)
        self.assertIn("detail", r.json())

    def test_work_404_for_an_unknown_id_has_no_root_id(self):
        r = self.c.get("/api/work/t-00000000")
        self.assertEqual(r.status_code, 404)
        self.assertNotIn("root_id", r.json())

    def test_search_matches_each_type(self):
        with db() as c:
            c.execute("INSERT OR REPLACE INTO roles (name,fallback,description) VALUES ('zzrole',NULL,'')")
        by_title = self.c.get("/api/search", params={"q": "GREETING"}).json()
        hit = [x for x in by_title if x["id"] == ROOT][0]
        self.assertEqual((hit["type"], hit["href"]), ("task", f"/work/{ROOT}"))
        found = self.c.get("/api/search", params={"q": f"fleet/{CHILD}"}).json()
        child = [x for x in found if x["id"] == CHILD][0]
        self.assertEqual(child["href"], f"/work/{ROOT}")  # links to the root work item
        nodes = self.c.get("/api/search", params={"q": "master"}).json()
        self.assertTrue(any(x["type"] == "node" and x["href"] == "/nodes/master" for x in nodes))
        roles = self.c.get("/api/search", params={"q": "zzrole"}).json()
        self.assertEqual(roles, [{"type": "role", "id": "zzrole", "label": "zzrole", "href": "/roles"}])
        with db() as c:
            ref = c.execute("SELECT id FROM model_catalog LIMIT 1").fetchone()
        if ref:
            models = self.c.get("/api/search", params={"q": ref["id"]}).json()
            self.assertTrue(any(x["type"] == "model" and x["href"] == "/models" for x in models))

    def test_search_empty_and_limits(self):
        self.assertEqual(self.c.get("/api/search").json(), [])
        self.assertEqual(self.c.get("/api/search", params={"q": "  "}).json(), [])
        for i in range(60):
            put_task(f"t-ee{i:06x}", title="bulk-search-item")
        try:
            def count(**params):
                return len(self.c.get("/api/search", params={"q": "bulk-search-item"} | params).json())
            self.assertEqual(count(), 20)
            self.assertEqual(count(limit=5), 5)
            self.assertEqual(count(limit=50), 50)
            self.assertEqual(self.c.get("/api/search", params={"q": "bulk", "limit": 51}).status_code, 422)
        finally:
            with db() as c:
                c.execute("DELETE FROM tasks WHERE title='bulk-search-item'")

    def test_ask_uses_fast_only_redacts_and_parses_citations(self):
        seen = {}
        log = "\n".join(f"line {i}" for i in range(1, 501)) + "\napi_key=sk-abcdefghijklmnop12345"

        async def fake_log(task):
            seen["log_task"] = task["id"]
            return log

        async def fake_chat(role, system, user):
            seen.update(role=role, user=user)
            return "It failed at [L450] and again [L450], see [L12].", "ollama/qwen-fast"

        ui_api.fetch_log, ui_api.chat = fake_log, fake_chat
        r = self.c.post("/api/ask", json={"root_id": ROOT, "question": "why did it fail?"}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json(), {"answer": "It failed at [L450] and again [L450], see [L12].",
                                    "citations": [12, 450], "model": "ollama/qwen-fast", "local": True})
        self.assertEqual((seen["role"], seen["log_task"]), ("fast", CHILD))  # latest attempt
        self.assertIn("[L501]", seen["user"])
        self.assertIn("[L102]", seen["user"])
        self.assertNotIn("[L101]", seen["user"])  # only the last 400 lines
        self.assertNotIn("sk-abcdefghijklmnop12345", seen["user"])

    def test_work_repo_is_basename_only(self):
        put_task(ROOT, title="r", repo="/Users/someone/secret/proj", created=time.time() - 10)
        body = self.c.get(f"/api/work/{ROOT}").json()
        self.assertEqual(body["repo"], "proj")
        self.assertNotIn("/Users/someone", self.c.get(f"/api/work/{ROOT}").text)

    def test_ask_uses_strict_redaction(self):
        seen = {}

        async def fake_chat(role, system, user):
            seen["user"] = user
            return "ok", "m"

        with mock.patch.object(ui_api, "redact", wraps=ui_api.redact) as spy:
            ui_api.fetch_log, ui_api.chat = no_log, fake_chat
            r = self.c.post("/api/ask", json={"root_id": ROOT, "question": "why?"}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(spy.call_args_list)
        self.assertTrue(all(c.kwargs.get("strict") is True for c in spy.call_args_list))

    def test_search_query_length_capped(self):
        self.assertEqual(self.c.get("/api/search", params={"q": "a" * 200}).status_code, 200)
        self.assertEqual(self.c.get("/api/search", params={"q": "a" * 201}).status_code, 400)

    def test_lineage_range_validation(self):
        now = time.time()
        self.assertEqual(self.c.get("/api/lineage", params={"since": now, "until": now - 5}).status_code, 400)
        self.assertEqual(self.c.get("/api/lineage", params={"since": now - 15 * 86400, "until": now}).status_code, 400)
        self.assertEqual(self.c.get("/api/lineage", params={"since": now - 13 * 86400, "until": now}).status_code, 200)

    def test_lineage_root_members_capped(self):
        with mock.patch.object(ui_api, "LINEAGE_MAX_TASKS", 1):
            body = self.c.get("/api/lineage", params={"root": ROOT}).json()
        self.assertEqual(len(body["nodes"]), 1)
        self.assertTrue(body["truncated"])

    def test_work_attempts_capped_with_truncated_flag(self):
        self.assertFalse(self.c.get(f"/api/work/{ROOT}").json()["truncated"])
        with mock.patch.object(ui_api, "WORK_MAX_ATTEMPTS", 1):
            body = self.c.get(f"/api/work/{ROOT}").json()
        self.assertEqual([a["id"] for a in body["attempts"]], [ROOT])
        self.assertTrue(body["truncated"])

    def test_gate_summary_is_none_for_no_gate_and_skipped(self):
        for state in ("no_gate", "skipped"):
            with self.subTest(state=state):
                self.assertIsNone(ui_api._gate_summary({"state": state, "output_tail": ""}))

    def test_gate_summary_not_run_is_a_failed_state(self):
        got = ui_api._gate_summary({"state": "not_run", "output_tail": "no report"})
        self.assertEqual((got["passed"], got["state"]), (False, "not_run"))
        self.assertIn("no report", got["tail"])

    def test_gate_summary_keeps_passed_and_failed_shapes(self):
        self.assertTrue(ui_api._gate_summary({"state": "passed", "output_tail": ""})["passed"])
        self.assertIs(ui_api._gate_summary({"passed": False, "output": "x"})["passed"], False)

    def test_work_gateless_review_after_gated_build_has_no_gate(self):
        put_task("t-dd55ee66", parent=ROOT, state="review", kind="review", stage="review-1", link="review",
                 gate_result='{"state": "no_gate", "output_tail": ""}')
        attempts = {a["id"]: a for a in self.c.get(f"/api/work/{ROOT}").json()["attempts"]}
        self.assertIsNone(attempts["t-dd55ee66"]["gate"])

    def test_work_skipped_gate_has_no_gate(self):
        put_task(ROOT, title="Greeting revamp", gate_result='{"state": "skipped", "output_tail": ""}')
        attempts = {a["id"]: a for a in self.c.get(f"/api/work/{ROOT}").json()["attempts"]}
        self.assertIsNone(attempts[ROOT]["gate"])

    def test_work_not_run_gate_reports_state(self):
        put_task(ROOT, title="Greeting revamp", gate_result='{"state": "not_run", "output_tail": ""}')
        attempts = {a["id"]: a for a in self.c.get(f"/api/work/{ROOT}").json()["attempts"]}
        self.assertEqual(attempts[ROOT]["gate"]["state"], "not_run")

    def test_ask_503_when_fast_unavailable(self):
        async def down(role, system, user):
            raise ConnectionError("no gateway")

        ui_api.fetch_log, ui_api.chat = no_log, down
        r = self.c.post("/api/ask", json={"root_id": ROOT, "question": "q"}, headers=W)
        self.assertEqual(r.status_code, 503)
        self.assertIn("fast", r.json()["detail"])

    def test_ask_404_and_bad_question(self):
        r = self.c.post("/api/ask", json={"root_id": "t-00000000", "question": "q"}, headers=W)
        self.assertEqual(r.status_code, 404)
        r = self.c.post("/api/ask", json={"root_id": ROOT, "question": "  "}, headers=W)
        self.assertEqual(r.status_code, 400)

    def test_scope_enforcement(self):
        self.assertEqual(auth.required_scope(_Req("GET", "/api/work/t-1")), "view")
        self.assertEqual(auth.required_scope(_Req("GET", "/api/search")), "view")
        self.assertEqual(auth.required_scope(_Req("POST", "/api/ask")), "operate")
        remote = TestClient(controller.app, base_url="https://master.tail.ts.net:8701")
        view, operate = auth.create_token("view", "ui-v"), auth.create_token("operate", "ui-o")
        hv, ho = W | {"Authorization": f"Bearer {view}"}, W | {"Authorization": f"Bearer {operate}"}
        self.assertEqual(remote.get(f"/api/work/{ROOT}", headers=hv).status_code, 200)
        self.assertEqual(remote.get("/api/search?q=a", headers=hv).status_code, 200)
        self.assertEqual(remote.get("/api/lineage", headers=hv).status_code, 200)
        body = {"root_id": ROOT, "question": "q"}
        self.assertEqual(remote.post("/api/ask", json=body, headers=hv).status_code, 403)

        async def ok(role, system, user):
            return "fine", "m"

        ui_api.fetch_log, ui_api.chat = no_log, ok
        self.assertEqual(remote.post("/api/ask", json=body, headers=ho).status_code, 200)


class CountsTests(LiveBase):
    """Dashboard D6, AC 17: counts come from the whole table, not from the newest rows."""

    def setUp(self):
        super().setUp()
        with db() as c:
            c.execute("DELETE FROM tasks")
        now = time.time()
        self.needy = ["t-need0001", "t-need0002", "t-need0003"]
        states = ["awaiting_approval", "blocked", "capped"]
        for i, (tid, state) in enumerate(zip(self.needy, states)):
            put_task(tid, state=state, created=now - 10_000 + i)  # the oldest three
        for i in range(397):
            put_task(f"t-fill{i:04d}", state="done", created=now - 5000 + i)

    def test_needs_you_counts_beyond_the_newest_300(self):
        body = self.c.get("/api/needs-you").json()
        self.assertEqual(body["count"], 3)

    def test_needs_you_rows_carry_id_title_state_and_display(self):
        rows = {t["id"]: t for t in self.c.get("/api/needs-you").json()["tasks"]}
        self.assertEqual(set(rows), set(self.needy))
        self.assertEqual(set(rows["t-need0003"]), {"id", "title", "state", "display"})
        self.assertEqual(rows["t-need0003"]["display"]["label"], "Capped, needs a decision")

    def test_needs_you_leaves_out_a_resolved_capped_task(self):
        put_task("t-need0003", state="capped", resolution='{"kind": "dismissed"}', created=time.time() - 10_000)
        self.assertEqual(self.c.get("/api/needs-you").json()["count"], 2)

    def test_counts_by_state_sums_to_total(self):
        body = self.c.get("/api/counts").json()
        self.assertEqual((body["total"], sum(body["by_state"].values())), (400, 400))

    def test_counts_by_state_names_each_state(self):
        by_state = self.c.get("/api/counts").json()["by_state"]
        self.assertEqual((by_state["done"], by_state["capped"], by_state["blocked"]), (397, 1, 1))

    def test_counts_needs_you_matches_the_needs_you_route(self):
        self.assertEqual(self.c.get("/api/counts").json()["needs_you"], 3)

    def test_counts_split_review_tasks_by_what_they_are(self):
        put_task("t-rev00001", state="review", kind="review")  # a finished read-only review
        put_task("t-rev00002", state="review", kind="build")  # ready for review
        put_task("t-rev00003", state="review", kind="build")
        with mock.patch.dict(lineage.MERGE_HINTS, {"t-rev00003": "merged_unproven"}):
            review = self.c.get("/api/counts").json()["review"]
        self.assertEqual(review, {"finished": 1, "ready": 1, "merged_check": 1})

    def test_counts_visible_leaves_out_hidden_tasks(self):
        put_task("t-hid00001", state="done", hidden=1)
        put_task("t-hid00002", state="review", kind="build", hidden=1)
        body = self.c.get("/api/counts").json()
        self.assertEqual((body["total"], body["visible"]["total"]), (402, 400))
        self.assertEqual((body["by_state"]["done"], body["visible"]["by_state"]["done"]), (398, 397))
        self.assertEqual((body["review"]["ready"], body["visible"]["review"]["ready"]), (1, 0))

    def test_a_malformed_row_does_not_fail_counts(self):
        put_task("t-rev00009", state="review", kind="build")
        put_task("t-need0009", state="capped")
        real = tasks.task_view

        def flaky(row, ctx):
            if row["id"] in ("t-rev00009", "t-need0009"):
                raise ValueError("bad row")
            return real(row, ctx)
        with mock.patch.object(tasks, "task_view", flaky):
            r = self.c.get("/api/counts")
            n = self.c.get("/api/needs-you")
        self.assertEqual((r.status_code, n.status_code), (200, 200))
        self.assertEqual((r.json()["total"], r.json()["needs_you"]), (402, 3))

    def test_counts_routes_are_view_scope(self):
        self.assertEqual(auth.required_scope(_Req("GET", "/api/counts")), "view")
        self.assertEqual(auth.required_scope(_Req("GET", "/api/needs-you")), "view")


if __name__ == "__main__":
    unittest.main()
