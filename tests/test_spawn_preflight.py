"""Spawn preflight and work-item linkage at admission (docs/SPEC-controller-intelligence.md C3, C5, C6, AC 6 (field,
inheritance), 10, 12 to 16, 20 (spawn_task); docs/SPEC-dashboard-fixes.md D3c, D3d, AC 11, 12).
Run this file in its own process (scripts/gate.sh convention):
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_spawn_preflight.py
"""
import asyncio
import copy
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from tests.test_controller import FakeRunner, W, reset_limits, unmetered_claude_rules, wait_for
from tests.test_tasks_lineage import fresh_loop_state

import budget
import controller
import tasks
from store import db

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "master" / "mcp"))
import server  # noqa: E402  (needs the mcp package; the gate installs it)

REPO = "/abs/repo"
COUNTED = ("tasks", "events", "decisions", "intel_decisions", "agent_usage", "plan_decisions")


def counts() -> dict:
    out = {}
    with db() as c:
        for table in COUNTED:
            try:
                out[table] = c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.OperationalError:  # a table made lazily (intel_decisions) that doesn't exist yet
                out[table] = 0
    return out


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fresh_loop_state()
        cls.ctx = TestClient(controller.app, base_url="http://127.0.0.1")
        cls.c = cls.ctx.__enter__()
        unmetered_claude_rules()
        wait_for(lambda: any(n["id"] == "master" and n["runner_ok"] for n in cls.c.get("/api/fleet").json()["nodes"]))

    @classmethod
    def tearDownClass(cls):
        cls.ctx.__exit__(None, None, None)

    def setUp(self):
        reset_limits()
        self.settle_all()
        self.item = f"w-{time.time_ns()}"
        self.saved_health = dict(FakeRunner.health_extra)

    def tearDown(self):
        self.settle_all()
        if FakeRunner.health_extra != self.saved_health:
            FakeRunner.health_extra = self.saved_health
            self.refresh_health()

    # ---- helpers ----
    def settle_all(self):
        with db() as c:
            c.execute("UPDATE tasks SET state='done' WHERE state IN ('queued','starting','working','awaiting_approval')")
        for job in FakeRunner.jobs.values():
            if job["state"] == "running":
                job["state"] = "cancelled"

    def refresh_health(self):
        self.c.post("/api/refresh", headers=W)
        want = FakeRunner.health_extra.get("allowed_roots")
        wait_for(lambda: (next(n for n in tasks.node_rows() if n["id"] == "master")["runner"] or {})
                 .get("allowed_roots") == want)

    def plan(self, contract=None, work_item=None):
        item = {"work_item": work_item or self.item, "next_steps": ["a"], "status": "open"}
        if contract is not None:
            item["contract"] = contract
        r = self.c.put("/api/plan", json={"items": [item]}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)

    def decide(self, text, supersedes=None):
        body = {"text": text} | ({"supersedes": supersedes} if supersedes is not None else {})
        r = self.c.post(f"/api/plan/{self.item}/decisions", json=body, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()["decisions"][-1]["id"]

    def spawn(self, **body):
        base = {"agent": "claude", "prompt": "Build the greeting module", "repo": REPO, "kind": "build",
                "gate": "pytest"}
        return self.c.post("/api/tasks", json=base | body, headers=W)

    def created(self, **body) -> dict:
        r = self.spawn(**body)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def events(self, task_id, type_):
        with db() as c:
            return [json.loads(r["data"] or "{}") for r in
                    c.execute("SELECT data FROM events WHERE task_id=? AND type=?", (task_id, type_))]

    def put_task(self, **kw) -> str:
        """A fixture task row in a given state (not an engine run)."""
        now = time.time()
        row = {"id": f"t-pf{time.time_ns() % 10**9}", "title": "Fixture", "agent": "claude", "prompt": "p",
               "mode": "auto-edit", "node_id": "master", "state": "failed", "failure_reason": "error",
               "created_at": now, "updated_at": now, "ended_at": now, "exit_code": 1, "repo": REPO} | kw
        with db() as c:
            c.execute(f"INSERT INTO tasks ({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
        return row["id"]


class WorkItemLinkage(Base):
    """C3, AC 6 (field and inheritance)."""

    def test_spawn_with_unknown_work_item_is_400(self):
        r = self.spawn(work_item="no-such-item")
        self.assertEqual((r.status_code, r.json()["detail"]),
                         (400, "unknown work item no-such-item: put_plan it first"))

    def test_spawn_with_over_long_work_item_is_400(self):
        self.assertEqual(self.spawn(work_item="x" * 129).status_code, 400)

    def test_spawn_with_known_work_item_stores_it(self):
        self.plan()
        task = self.created(work_item=self.item)
        self.assertEqual(task["work_item"], self.item)

    def test_child_with_parent_and_no_work_item_inherits_it(self):
        self.plan()
        parent = self.created(work_item=self.item)
        child = self.created(parent_id=parent["id"], link="fix", kind="fix")
        self.assertEqual(child["work_item"], self.item)

    def test_spawn_without_work_item_stores_none(self):
        self.assertIsNone(self.created()["work_item"])


class ContractInjection(Base):
    """C5, AC 10."""

    def test_prompt_starts_with_contract_block(self):
        self.plan({"goal": "Ship greetings", "sources_of_truth": ["docs/SPEC-g.md"], "excluded": ["budget.py"]})
        first = self.decide("use A")
        second = self.decide("tests first")
        task = self.created(work_item=self.item)
        expected = (f"Work item: {self.item}\nGoal: Ship greetings\nDecisions in force:\n- use A (d{first})\n"
                    f"- tests first (d{second})\nRead first: docs/SPEC-g.md\nDo not touch: budget.py")
        self.assertTrue(task["prompt"].startswith(expected + "\n\n"), task["prompt"])
        self.assertTrue(task["prompt"].endswith("Build the greeting module"))

    def test_target_branch_for_the_spawned_repo(self):
        self.plan({"goal": "g", "repos": [{"repo": REPO, "target_branch": "release"}]})
        self.assertIn("Target branch: release\n", self.created(work_item=self.item)["prompt"])

    def test_prompt_unchanged_without_work_item(self):
        self.assertEqual(self.created()["prompt"], "Build the greeting module")

    def test_prompt_unchanged_for_empty_contract(self):
        self.plan()
        self.assertEqual(self.created(work_item=self.item)["prompt"], "Build the greeting module")

    def test_inherited_work_item_does_not_inject(self):
        self.plan({"goal": "g"})
        parent = self.created(work_item=self.item)
        child = self.created(parent_id=parent["id"], link="fix", kind="fix", prompt="Fix it")
        self.assertEqual(child["prompt"], "Fix it")

    def test_block_with_typed_brief_comes_first(self):
        self.plan({"goal": "g"})
        brief = {"goal": "Build it", "files_allowed": ["a.py"], "acceptance": ["works"]}
        task = self.created(work_item=self.item, prompt="", brief=brief)
        self.assertTrue(task["prompt"].startswith(f"Work item: {self.item}\nGoal: g\n\n# Build or fix"), task["prompt"])


class RepoCheck(Base):
    """C6.1, AC 12."""

    def test_repo_not_in_contract_is_400_naming_listed(self):
        self.plan({"repos": [{"repo": "/abs/other"}, {"repo": "/abs/third"}]})
        r = self.spawn(work_item=self.item)
        self.assertEqual((r.status_code, r.json()["detail"]),
                         (400, f"{REPO} is not a repo of work item {self.item} (/abs/other, /abs/third)"))

    def test_trailing_slash_is_normalised(self):
        self.plan({"repos": [{"repo": REPO}]})
        self.created(work_item=self.item, repo=REPO + "/")

    def test_contract_without_repos_accepts_any(self):
        self.plan({"goal": "g"})
        self.created(work_item=self.item, repo="/anything")


class DuplicateCheck(Base):
    """C6.2, AC 13 to 15."""

    def test_second_spawn_while_first_active_is_409(self):
        self.plan()
        first = self.created(work_item=self.item)
        r = self.spawn(work_item=self.item)
        self.assertEqual((r.status_code, r.json()["detail"]),
                         (409, f"duplicate of {first['id']} ({first['state']}): wait for it or message it; "
                               "allow_duplicate=true with a reason runs both"))

    def test_concurrent_identical_spawns_accept_exactly_one(self):
        self.plan()

        async def both():
            return await asyncio.gather(*[asyncio.to_thread(self.spawn, work_item=self.item) for _ in range(2)])

        rs = self.c.portal.call(both)

        self.assertEqual(sorted(r.status_code for r in rs), [200, 409], [r.text for r in rs])
        loser = next(r for r in rs if r.status_code == 409)
        self.assertIn("duplicate of", loser.json()["detail"])

    def test_after_first_settles_same_spawn_accepted(self):
        self.plan()
        first = self.created(work_item=self.item)
        with db() as c:
            c.execute("UPDATE tasks SET state='review' WHERE id=?", (first["id"],))
        self.created(work_item=self.item)

    def test_different_kind_accepted(self):
        self.plan()
        self.created(work_item=self.item)
        self.created(work_item=self.item, kind="fix")

    def test_different_role_accepted(self):
        self.plan()
        self.created(work_item=self.item)
        self.created(work_item=self.item, role="second")

    def test_reviews_with_different_parent_accepted(self):
        self.plan()
        a, b = self.put_task(state="review"), self.put_task(state="review")
        review = {"work_item": self.item, "kind": "review", "mode": "read-only", "gate": None,
                  "independence": "waived", "independence_reason": "test fixture"}
        self.created(parent_id=a, link="review", **review)
        self.created(parent_id=b, link="review", **review)

    def test_reviews_with_same_parent_are_409(self):
        self.plan()
        a = self.put_task(state="review")
        review = {"work_item": self.item, "kind": "review", "mode": "read-only", "gate": None, "parent_id": a,
                  "link": "review", "independence": "waived", "independence_reason": "test fixture"}
        self.created(**review)
        self.assertEqual(self.spawn(**review).status_code, 409)

    def test_allow_duplicate_without_reason_is_400(self):
        self.plan()
        self.created(work_item=self.item)
        self.assertEqual(self.spawn(work_item=self.item, allow_duplicate=True).status_code, 400)

    def test_allow_duplicate_with_reason_creates_and_records_event(self):
        self.plan()
        first = self.created(work_item=self.item)
        second = self.created(work_item=self.item, allow_duplicate=True, duplicate_reason="two approaches")
        self.assertEqual(self.events(second["id"], "task.duplicate_allowed"),
                         [{"of": first["id"], "reason": "two approaches"}])

    def test_replaces_is_not_refused_as_duplicate(self):
        self.plan()
        old = self.put_task(work_item=self.item, kind="build")
        self.created(work_item=self.item)  # an active task with the same key
        self.created(work_item=self.item, replaces=old)

    def test_no_work_item_never_refused_as_duplicate(self):
        self.created()
        self.created()

    def test_inherited_work_item_never_refused(self):
        self.plan()
        parent = self.created(work_item=self.item, kind="draft", gate=None)
        self.created(parent_id=parent["id"], link="fix", kind="fix")
        self.created(parent_id=parent["id"], link="fix", kind="fix")

    def test_in_process_review_of_is_never_refused(self):
        self.plan()
        parent = self.created(work_item=self.item)
        tasks_in = [tasks.TaskIn(agent="claude", prompt="Review it", kind="review", mode="read-only", worktree=False,
                                 review_of=parent["id"], parent_id=parent["id"], link="review") for _ in range(2)]
        for t in tasks_in:
            self.c.portal.call(lambda t=t: tasks.create_task(t, pipeline=True))


class DryRun(Base):
    """C6.3, AC 16."""

    def assert_untouched(self, before):
        self.assertEqual(counts(), before)

    def test_valid_dry_run_returns_ok_and_writes_nothing(self):
        self.plan({"goal": "g"})
        before = counts()
        r = self.spawn(work_item=self.item, dry_run=True)
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual({k: body[k] for k in ("dry_run", "ok", "checked", "not_checked", "contract_block")},
                         {"dry_run": True, "ok": True,
                          "checked": ["work_item", "repo", "duplicate", "allowed_roots", "supersedes",
                                      "kind", "mode", "budget", "placement"],
                          "not_checked": ["start"], "contract_block": True})
        self.assertGreater(body["prompt_bytes"], len("Build the greeting module"))
        self.assert_untouched(before)

    def test_dry_run_with_model_auto_writes_nothing(self):
        self.plan()
        before = counts()
        self.assertEqual(self.spawn(work_item=self.item, model="auto", dry_run=True).status_code, 200)
        self.assert_untouched(before)

    def test_dry_run_errors_match_real_spawn(self):
        self.plan({"repos": [{"repo": "/abs/other"}]}, work_item=self.item + "-r")
        self.plan()
        self.created(work_item=self.item)  # makes the next same spawn a duplicate
        cases = [{"work_item": self.item + "-r"}, {"work_item": self.item}, {"work_item": "no-such"}]
        for case in cases:
            before = counts()
            dry = self.spawn(dry_run=True, **case)
            self.assert_untouched(before)
            real = self.spawn(**case)
            self.assertEqual((dry.status_code, dry.json()), (real.status_code, real.json()), case)
            self.assertIn(dry.status_code, (400, 409))


class V5RefusalsAgree(Base):
    """V5 (docs/SPEC-audit-7e4448ff-fixes.md 3.1, 3.4): a refusal names valid values, and a dry run reaches the same
    admission and placement refusals as the real spawn without writing anything."""

    def test_stage_refusal_names_an_example(self):
        r = self.spawn(stage="Wave 1")
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn('e.g. "wave-1-build"', r.json()["detail"])

    def test_each_spawn_refusal_is_the_same_on_a_dry_run(self):
        cases = {
            "agent": {"agent": "bogus"},
            "agent-auto-model": {"agent": "auto", "model": "claude-sonnet-5-5"},
            "mode": {"mode": "bogus"},
            "kind": {"kind": "bogus"},
            "stage": {"stage": "Bad Stage"},
            "gate-mode": {"mode": "read-only"},
            "ollama-model": {"agent": "ollama"},
            "trusted-bypass": {"agent": "ollama", "model": "llama3", "trusted_bypass": True},
            "trusted-bypass-denied": {"trusted_bypass": True},
            "link": {"link": "bogus"},
            "link-reason": {"link_reason": "retry"},
            "continue-job": {"continue_job": "t-00000000"},
            "role": {"role": "Bad Role"},
            "profile": {"agent": "ollama", "model": "llama3", "profile": "fleet"},
            "independence": {"independence": "yes"},
            "independence-waived": {"independence": "waived"},
            "auto-approve": {"policy": {"auto_approve": {"agents": ["claude"], "full_mode": True}}},
            "effort": {"effort": "extreme"},
            "origin-kind": {"origin_kind": "review"},
            "lead": {"kind": "lead", "model": "claude-haiku-4-5"},
            "model-auto-no-kind": {"model": "auto", "kind": None, "gate": None},
            "audit-mode": {"kind": "audit", "mode": "auto-edit"},
            "map-mode": {"agent": "opencode", "kind": "map", "mode": "auto-edit", "gate": None, "paths": ["x"]},
            "map-paths": {"agent": "opencode", "kind": "map", "mode": "read-only", "gate": None},
            "opencode-free": {"agent": "opencode", "model": "deepseek-free", "no_gate_reason": "x"},
            "opencode-mode": {"agent": "opencode", "model": "deepseek-v4.1-flash", "mode": "read-only"},
            "map-budget": {"kind": "map", "gate": None, "mode": "read-only", "worktree": False, "paths": ["x"]},
            "check-budget": {"kind": "check"},
            "review-of-unknown": {"kind": "review", "mode": "read-only", "worktree": False, "gate": None,
                                  "review_of": "t-00000000"},
            "placement": {"node": "no-such-node"},
            "unknown-parent": {"parent_id": "t-00000000", "link": "review", "kind": "review", "mode": "read-only",
                               "worktree": False, "gate": None},
            "unknown-replaces": {"replaces": "t-00000000", "kind": "fix", "gate": "pytest"},
        }
        for name, body in cases.items():
            with self.subTest(name):
                before = counts()
                dry = self.spawn(dry_run=True, **body)
                self.assertEqual(counts(), before, name)  # a refused dry run writes nothing
                real = self.spawn(**body)
                self.assertGreaterEqual(dry.status_code, 400, name)
                self.assertEqual((dry.status_code, dry.json()), (real.status_code, real.json()), name)

    def test_dry_run_runs_the_placement_choice(self):
        before = counts()
        r = self.spawn(node="no-such-node", dry_run=True)
        self.assertEqual(r.status_code, 404, r.text)
        self.assertIn("unknown node", r.json()["detail"])
        self.assertEqual(counts(), before)

    def put_rules(self, body):
        r = self.c.put("/api/budget/rules", json={"body": body}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)

    def soft_events(self) -> int:
        with db() as c:
            return c.execute("SELECT COUNT(*) FROM events WHERE type='budget.soft'").fetchone()[0]

    def drop_soft_fixture(self):
        with db() as c:
            c.execute("DELETE FROM agent_usage WHERE task_id='t-v5-soft'")
            c.execute("DELETE FROM events WHERE type='budget.soft'")

    def test_dry_run_at_the_soft_budget_writes_nothing_and_the_real_spawn_still_warns(self):
        saved = copy.deepcopy(budget.current_rules())
        body = copy.deepcopy(saved)
        body["models"]["claude:claude-sonnet-*"]["daily_tokens_soft"] = 1
        self.put_rules(body)
        self.addCleanup(self.put_rules, saved)
        with db() as c:
            c.execute("INSERT INTO agent_usage (ts,task_id,run,agent,model,kind,input,output,cached,outcome) "
                      "VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (time.time(), "t-v5-soft", 1, "claude", "claude-sonnet-5-5", "build", 10, 0, 0, "ok"))
            c.execute("DELETE FROM events WHERE type='budget.soft'")
        self.addCleanup(self.drop_soft_fixture)
        before = counts()
        dry = self.spawn(dry_run=True)
        self.assertEqual(dry.status_code, 200, dry.text)
        self.assertEqual(counts(), before)  # no task row, no event, no counter change
        self.assertEqual(self.soft_events(), 0)
        real = self.spawn()
        self.assertEqual(real.status_code, 200, real.text)
        self.assertEqual(self.soft_events(), 1)  # the real spawn still warns as before


class AllowedRoots(Base):
    """Dashboard D3c, AC 11."""

    def roots(self, roots):
        FakeRunner.health_extra = {**FakeRunner.health_extra, "allowed_roots": roots}
        self.refresh_health()

    def test_repo_outside_every_node_root_is_400_and_writes_no_row(self):
        self.roots(["/code"])
        before = counts()["tasks"]
        r = self.spawn(repo="/elsewhere/repo")
        self.assertEqual(r.status_code, 400, r.text)
        self.assertTrue(r.json()["detail"].startswith("repo /elsewhere/repo is outside the allowed roots of "))
        self.assertEqual(counts()["tasks"], before)

    def test_repo_under_a_root_is_accepted(self):
        root = os.path.realpath(tempfile.mkdtemp(prefix="fleet-roots-"))
        self.roots([root])
        self.created(repo=os.path.join(root, "repo"))

    def test_node_without_roots_never_refuses(self):
        self.roots([])
        self.created(repo="/elsewhere/repo")

    def test_review_of_task_is_not_checked(self):
        self.roots(["/code"])
        build = self.put_task(state="review", repo="/elsewhere/repo")
        r = self.spawn(repo=None, gate=None, kind="review", mode="read-only", worktree=False, review_of=build,
                       parent_id=build, link="review", independence="waived", independence_reason="fixture")
        self.assertNotIn("allowed roots", r.text)


class Supersedes(Base):
    """Dashboard D3d, AC 12."""

    def test_supersedes_a_failed_task_resolves_it(self):
        old = self.put_task(state="failed", repo="/wrong/repo")
        new = self.created(supersedes=old)
        resolution = self.c.get(f"/api/tasks/{old}").json()["resolution"]
        self.assertEqual({k: resolution[k] for k in ("kind", "task_id", "title")},
                         {"kind": "resolved_by", "task_id": new["id"], "title": new["title"]})
        self.assertEqual(len(self.events(old, "task.resolved")), 1)

    def test_supersedes_unknown_task_is_400(self):
        self.assertEqual(self.spawn(supersedes="t-nosuch00").status_code, 400)

    def test_supersedes_wrong_state_is_400_and_creates_nothing(self):
        old = self.put_task(state="review", failure_reason=None, exit_code=0)
        before = counts()["tasks"]
        r = self.spawn(supersedes=old)
        self.assertEqual(r.status_code, 400)
        self.assertIn("review", r.json()["detail"])
        self.assertEqual(counts()["tasks"], before)

    def test_supersedes_resolved_task_is_400(self):
        old = self.put_task(state="capped", resolution=json.dumps({"kind": "resolved_by", "task_id": "t-x"}))
        self.assertEqual(self.spawn(supersedes=old).status_code, 400)

    def test_without_supersedes_nothing_is_resolved(self):
        old = self.put_task(state="failed")
        self.created()
        self.assertIsNone(self.c.get(f"/api/tasks/{old}").json()["resolution"])


class McpSpawnTask(unittest.TestCase):
    """AC 20, task A: spawn_task sends the new fields only when set."""

    class Response:
        status_code, is_error, content = 200, False, b"{}"

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

        def raise_for_status(self):
            return None

    def setUp(self):
        self.calls = []
        self.reply = {"id": "t-1"}
        self.saved = server.httpx.request
        server.httpx.request = lambda method, url, **kw: self.calls.append((method, url, kw)) or self.Response(self.reply)

    def tearDown(self):
        server.httpx.request = self.saved

    def body(self):
        return [kw["json"] for m, u, kw in self.calls if u.endswith("/api/tasks")][-1]

    def test_new_fields_absent_by_default(self):
        server.spawn_task("claude", "p")
        self.assertFalse({"work_item", "allow_duplicate", "duplicate_reason", "dry_run", "supersedes"} & set(self.body()))

    def test_new_fields_sent_when_set(self):
        server.spawn_task("claude", "p", work_item="w-1", allow_duplicate=True, duplicate_reason="why",
                          dry_run=True, supersedes="t-old")
        body = self.body()
        self.assertEqual({k: body[k] for k in ("work_item", "allow_duplicate", "duplicate_reason", "dry_run",
                                                "supersedes")},
                         {"work_item": "w-1", "allow_duplicate": True, "duplicate_reason": "why", "dry_run": True,
                          "supersedes": "t-old"})

    def test_dry_run_answer_is_not_trimmed(self):
        self.reply = {"dry_run": True, "ok": True, "checked": ["work_item"], "not_checked": ["budget"],
                      "contract_block": False, "prompt_bytes": 1}
        out = json.loads(server.spawn_task("claude", "p", dry_run=True))
        self.assertEqual(out, self.reply)


if __name__ == "__main__":
    unittest.main()
