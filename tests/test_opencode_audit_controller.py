"""Controller admission and rules seeding for OpenCode audit tasks (SPEC-opencode-audit.md T1-T4, R5).
Run: uv run --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest -v tests/test_opencode_audit_controller.py
"""
import asyncio
import copy
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from tests.test_budget import FakeRunner, W, budget, controller, db, wait_for
import handoff
import store
import tasks


def rules(**changes):
    body = copy.deepcopy(budget.DEFAULT_RULES)
    for path, value in changes.items():
        target = body
        keys = path.split("__")
        for key in keys[:-1]:
            target = target[key]
        target[keys[-1]] = value
    return body


def fresh_loop_state():
    """Use a new event-loop lock for this TestClient, as controller test bases do."""
    controller._tick_lock = asyncio.Lock()
    controller._pipeline_locks.clear()
    tasks._locks.clear()
    handoff._item_locks.clear()


class OpenCodeAuditAdmission(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fresh_loop_state()
        cls.original_opencode = FakeRunner.agents.get("opencode")
        cls.context = TestClient(controller.app, base_url="http://127.0.0.1")
        cls.client = cls.context.__enter__()
        FakeRunner.agents["opencode"] = "/x/opencode"
        cls.client.post("/api/refresh", headers=W)
        wait_for(lambda: any(node["id"] == "master" and node.get("runner_ok")
                             and node["runner"].get("agents", {}).get("opencode")
                             for node in cls.client.get("/api/fleet").json()["nodes"]))

    @classmethod
    def tearDownClass(cls):
        with db() as connection:
            connection.execute("UPDATE tasks SET state='done', failure_reason=NULL WHERE state IN "
                               "('queued','starting','working','awaiting_approval')")
        for job in FakeRunner.jobs.values():
            if job.get("state") == "running":
                job["state"] = "cancelled"
        FakeRunner.agents["opencode"] = cls.original_opencode
        cls.context.__exit__(None, None, None)

    def setUp(self):
        self.put_rules(rules(opencode__zero_retention_confirmed=True))
        self.settle_all()

    def tearDown(self):
        self.settle_all()
        self.put_rules(rules())

    def put_rules(self, body):
        response = self.client.put("/api/budget/rules", json={"body": body}, headers=W)
        self.assertEqual(response.status_code, 200, response.text)

    def settle_all(self):
        with db() as connection:
            ids = [row[0] for row in connection.execute("SELECT id FROM tasks WHERE state IN "
                                                        "('queued','starting','working','awaiting_approval')")]
            if ids:
                connection.execute("UPDATE tasks SET state='done', failure_reason=NULL WHERE id IN (%s)" %
                                   ",".join("?" * len(ids)), ids)

    def post(self, **body):
        return self.client.post("/api/tasks", json={
            "prompt": "audit this transcript", "agent": "opencode", "model": "deepseek-v4.1-flash",
            "kind": "audit", "mode": "read-only", "worktree": False, "no_gate_reason": "read-only audit",
            "dry_run": False,
        } | body, headers=W)

    def test_t1_read_only_audit_is_admitted_by_dry_run(self):
        response = self.post()
        self.assertEqual(response.status_code, 200, response.text)
        task = response.json()
        sent = [body for path, body in FakeRunner.calls if path == "/jobs" and body["id"] == task["id"]]
        self.assertEqual(sent[0].get("max_cost_usd"), 0.5)
        self.assertIsNone(sent[0].get("gate"))
        self.assertNotIn("paths", sent[0])
        self.settle_all()
        dry_run = self.post(dry_run=True)
        self.assertEqual(dry_run.status_code, 200, dry_run.text)
        self.assertTrue(dry_run.json()["ok"])

    def test_t2_writable_audit_modes_are_refused(self):
        for mode in ("auto-edit", "full", "supervised"):
            response = self.post(mode=mode)
            self.assertEqual(response.status_code, 400, response.text)
            self.assertIn("audit is read-only", str(response.json()))

    def test_v5_mode_refusal_names_each_kind_and_its_mode(self):
        real = self.post(kind="build", mode="read-only")
        self.assertEqual(real.status_code, 400, real.text)
        # Exact mapping: the old "use auto-edit or full mode" text offered the writable modes for map too.
        self.assertEqual(real.json()["detail"],
                         "opencode runs build and fix in auto-edit or full mode, and map and audit in read-only mode")
        dry = self.post(kind="build", mode="read-only", dry_run=True)
        self.assertEqual((dry.status_code, dry.json()), (real.status_code, real.json()))

    def test_t3_refused_kinds_stay_refused_with_or_without_override(self):
        for kind in ("review", "re_review", "final_review", "security_review", "test", "merge"):
            for extra in ({}, {"budget_override": "owner approval"}):
                response = self.post(kind=kind, mode="auto-edit", **extra)
                self.assertEqual(response.status_code, 400, (kind, response.text))
                self.assertIn("never run on it", str(response.json()))

    def test_t4_audit_of_opencode_build_is_refused(self):
        build = self.client.post("/api/tasks", json={
            "prompt": "build", "agent": "opencode", "model": "deepseek-v4.1-flash", "kind": "build",
            "mode": "auto-edit", "worktree": False, "no_gate_reason": "test",
        }, headers=W)
        self.assertEqual(build.status_code, 200, build.text)
        build_id = build.json()["id"]
        self.settle_all()
        for relation in ({"parent_id": build_id, "link": "review"}, {"review_of": build_id}):
            response = self.post(dry_run=False, **relation)
            self.assertEqual(response.status_code, 400, response.text)
            self.assertIn("Codex", str(response.json()))
            self.assertIn("Claude", str(response.json()))
        with db() as connection:
            connection.execute("INSERT INTO tasks (id, agent, model, kind, state, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                               ("codex-build", "codex", "gpt-5.6-terra", "build", "done", time.time(), time.time()))
            connection.execute("INSERT INTO tasks (id, agent, model, kind, state, review_of, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                               ("codex-review", "claude", "claude-sonnet-5-5", "review", "done", "codex-build",
                                time.time(), time.time()))
        response = self.post(parent_id="codex-build", link="review")
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("diff reviews do not run on opencode", str(response.json()))
        self.assertIn("Codex or Claude", str(response.json()))
        response = self.post(review_of="codex-review")
        self.assertEqual(response.status_code, 400, response.text)
        self.assertIn("diff reviews do not run on opencode", str(response.json()))
        self.assertIn("Codex or Claude", str(response.json()))

    def test_r5_seed_adds_audits_once_and_keeps_hold(self):
        original_path = store.DB_PATH
        temporary_path = Path(tempfile.mkdtemp()) / "rules.db"
        try:
            store.DB_PATH = temporary_path
            store.init_db()
            body = rules()
            body["models"]["opencode:*"]["kinds"] = ["build", "fix", "map"]
            body["models"]["opencode:*"]["max_cost_usd_by_kind"] = {"map": 0.5}
            with store.db() as connection:
                budget.ensure_hold_column(connection)
                connection.execute("INSERT INTO budget_rules (version, body, author, created_at, hold) VALUES (?,?,?,?,?)",
                                   (6, json.dumps(body), "migration:limit_scope", time.time(), json.dumps(["claude/spare"])))
                connection.execute("INSERT INTO budget_rules (version, body, author, created_at, hold) VALUES (?,?,?,?,?)",
                                   (7, json.dumps(body), "owner", time.time(), json.dumps(["claude/spare"])))
            budget.seed_rules()
            with store.db() as connection:
                rows = connection.execute("SELECT version, body, author, hold FROM budget_rules ORDER BY version").fetchall()
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[-1]["version"], 8)
            self.assertEqual(rows[-1]["author"], "migration:opencode_audit")
            self.assertEqual(rows[-1]["hold"], json.dumps(["claude/spare"]))
            seeded = json.loads(rows[-1]["body"])
            self.assertEqual(seeded["models"]["opencode:*"]["kinds"], ["build", "fix", "map", "audit"])
            self.assertEqual(seeded["models"]["opencode:*"]["max_cost_usd_by_kind"]["audit"], 0.5)
            budget.seed_rules()
            with store.db() as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM budget_rules").fetchone()[0], 3)
        finally:
            store.DB_PATH = original_path

    def test_r5_seed_leaves_an_invalid_stored_body_untouched(self):
        original_path = store.DB_PATH
        temporary_path = Path(tempfile.mkdtemp()) / "invalid-rules.db"
        try:
            store.DB_PATH = temporary_path
            store.init_db()
            invalid = {"models": {"opencode:*": {"kinds": ["build", "fix", "map"]}}}
            with store.db() as connection:
                budget.ensure_hold_column(connection)
                connection.execute("INSERT INTO budget_rules (version, body, author, created_at, hold) VALUES (?,?,?,?,?)",
                                   (2, json.dumps(invalid), "migration:limit_scope", time.time(), json.dumps(["claude/spare"])))
                connection.execute("INSERT INTO budget_rules (version, body, author, created_at, hold) VALUES (?,?,?,?,?)",
                                   (3, json.dumps(invalid), "owner", time.time(), json.dumps(["claude/spare"])))
            budget.seed_rules()
            with store.db() as connection:
                rows = connection.execute("SELECT version, body, hold FROM budget_rules").fetchall()
            self.assertEqual(len(rows), 2)
            self.assertEqual(json.loads(rows[-1]["body"]), invalid)
            self.assertEqual(rows[-1]["hold"], json.dumps(["claude/spare"]))
        finally:
            store.DB_PATH = original_path

    def test_r5_seed_adds_hold_column_before_reading_it(self):
        original_path = store.DB_PATH
        temporary_path = Path(tempfile.mkdtemp()) / "no-hold.db"
        try:
            store.DB_PATH = temporary_path
            store.init_db()
            budget.seed_rules()
            with store.db() as connection:
                columns = {row[1] for row in connection.execute("PRAGMA table_info(budget_rules)")}
            self.assertIn("hold", columns)
        finally:
            store.DB_PATH = original_path

    def test_r5_seed_does_not_restore_audit_after_owner_removes_it(self):
        original_path = store.DB_PATH
        temporary_path = Path(tempfile.mkdtemp()) / "rollback.db"
        try:
            store.DB_PATH = temporary_path
            store.init_db()
            budget.seed_rules()
            without_audit = rules()
            without_audit["models"]["opencode:*"]["kinds"] = ["build", "fix", "map"]
            without_audit["models"]["opencode:*"]["max_cost_usd_by_kind"] = {"map": 0.5}
            budget.save_rules(without_audit, "owner")
            with store.db() as connection:
                before = connection.execute("SELECT COUNT(*) FROM budget_rules").fetchone()[0]
            budget.seed_rules()
            with store.db() as connection:
                after = connection.execute("SELECT COUNT(*) FROM budget_rules").fetchone()[0]
                latest = json.loads(connection.execute("SELECT body FROM budget_rules ORDER BY version DESC LIMIT 1").fetchone()[0])
            self.assertEqual(after, before)
            self.assertNotIn("audit", latest["models"]["opencode:*"]["kinds"])
        finally:
            store.DB_PATH = original_path

    def test_r5_seed_skips_a_rule_without_kinds(self):
        original_path = store.DB_PATH
        temporary_path = Path(tempfile.mkdtemp()) / "missing-kinds.db"
        try:
            store.DB_PATH = temporary_path
            store.init_db()
            body = rules()
            del body["models"]["opencode:*"]["kinds"]
            with store.db() as connection:
                budget.ensure_hold_column(connection)
                connection.execute("INSERT INTO budget_rules (version, body, author, created_at) VALUES (?,?,?,?)",
                                   (1, json.dumps(body), "migration:limit_scope", time.time()))
            budget.seed_rules()
            with store.db() as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM budget_rules").fetchone()[0], 1)
        finally:
            store.DB_PATH = original_path

    def test_r5_seed_logs_an_invalid_rule_without_its_body(self):
        original_path = store.DB_PATH
        temporary_path = Path(tempfile.mkdtemp()) / "invalid-log.db"
        try:
            store.DB_PATH = temporary_path
            store.init_db()
            invalid = {"models": {"opencode:*": {"kinds": ["build"]}}}
            with store.db() as connection:
                budget.ensure_hold_column(connection)
                connection.execute("INSERT INTO budget_rules (version, body, author, created_at) VALUES (?,?,?,?)",
                                   (1, json.dumps(invalid), "migration:limit_scope", time.time()))
            with mock.patch("builtins.print") as printed:
                budget.seed_rules()
            printed.assert_called_once()
            self.assertIn("audit seed skipped", printed.call_args.args[0])
            self.assertNotIn(json.dumps(invalid), printed.call_args.args[0])
        finally:
            store.DB_PATH = original_path


if __name__ == "__main__":
    unittest.main()
