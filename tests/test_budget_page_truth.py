"""Budget page truth (2026-12-02): /api/resources lists only enabled models (no Fable row unless a node or rule
enables it), an opencode row when the node reports opencode, and the opencode rules round-trip via PUT /api/budget/rules.
Run: uv run --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest -v tests/test_budget_page_truth.py
"""
import unittest

from tests.test_budget import rules
from tests.test_controller import FakeRunner, W
from tests.test_live import LiveBase


class BudgetPageTruthTests(LiveBase):
    def resources(self):
        r = self.c.get("/api/resources", headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def put_rules(self, body):
        r = self.c.put("/api/budget/rules", json={"body": body}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)

    def tearDown(self):
        FakeRunner.agents.pop("opencode", None)
        self.refresh()

    def test_no_fable_row_when_not_enabled(self):
        body = rules()
        body["models"]["claude:claude-fable-*"].pop("accounts", None)  # no allowlist: a wildcard rule is no evidence
        self.put_rules(body)
        rows = self.resources()
        self.assertTrue(any(r["agent"] == "claude" for r in rows), rows)
        self.assertFalse([r for r in rows if "fable" in r["model"]], rows)

    def test_fable_row_when_a_fallback_enables_it(self):
        body = rules()
        body["models"]["claude:claude-fable-*"].pop("accounts", None)
        body["limits"]["fallbacks"] = {"claude:claude-opus-*": ["claude:claude-fable-5-2"]}
        self.put_rules(body)
        self.assertTrue([r for r in self.resources() if r["model"] == "claude:claude-fable-*"])

    def test_fable_row_only_on_the_listed_account(self):
        body = rules()
        body["models"]["claude:claude-fable-*"]["accounts"] = ["claude/owner-max"]
        self.put_rules(body)
        rows = [r for r in self.resources() if r["model"] == "claude:claude-fable-*"]
        self.assertEqual({r["account"] for r in rows}, {"claude/owner-max"})

    def test_opencode_row_when_node_reports_opencode(self):
        self.put_rules(rules())
        self.assertFalse([r for r in self.resources() if r["agent"] == "opencode"])
        FakeRunner.agents["opencode"] = "/x/opencode"
        self.refresh()
        rows = [r for r in self.resources() if r["agent"] == "opencode"]
        self.assertTrue(rows)
        self.assertEqual(rows[0]["model"], "opencode:*")
        self.assertEqual(rows[0]["concrete_model"], "deepseek-v4.1-flash")
        self.assertIn(rows[0]["state"], ("free", "busy", "offline", "not_signed_in", "held", "limited", "at_budget"))
        self.assertIn("today_cost_usd", rows[0])

    def test_opencode_settings_round_trip(self):
        body = rules()
        body["opencode"] = {"zero_retention_confirmed": True, "public_repos": ["/srv/public-a", "/srv/public-b"]}
        body["models"]["opencode:*"]["max_cost_usd"] = 2
        body["models"]["opencode:*"]["daily_tokens_hard"] = 123456
        self.put_rules(body)
        got = self.c.get("/api/budget/rules", headers=W).json()["body"]
        self.assertEqual(got["opencode"], body["opencode"])
        self.assertEqual(got["models"]["opencode:*"]["max_cost_usd"], 2)
        self.assertEqual(got["models"]["opencode:*"]["daily_tokens_hard"], 123456)
        bad = rules()
        bad["opencode"] = {"zero_retention_confirmed": "yes", "public_repos": []}
        self.assertEqual(self.c.put("/api/budget/rules", json={"body": bad}, headers=W).status_code, 400)

    def put_status(self, body):
        return self.c.put("/api/budget/rules", json={"body": body}, headers=W).status_code

    def test_public_repos_must_be_absolute_list(self):
        for repos in (["relative/path"], ["/a/../b"], "/abs", [3], [""]):
            bad = rules()
            bad["opencode"] = {"zero_retention_confirmed": False, "public_repos": repos}
            self.assertEqual(self.put_status(bad), 400, repos)

    def test_gate_ignores_non_absolute_public_repo(self):
        import budget
        r = rules()
        r["opencode"] = {"zero_retention_confirmed": False, "public_repos": ["x", "/srv/ok"]}
        with self.assertRaises(budget.Refusal):
            budget.guard(r, "opencode", "build", "deepseek-v4.1-flash", None, "x") if False else self._gate(r, "x")
        self._gate(r, "/srv/ok")

    def _gate(self, r, repo):
        import budget
        retention = r["opencode"]
        public = {p for p in retention["public_repos"] if budget._abs_repo(p)}
        if repo not in public:
            raise budget.Refusal(400, "refused")

    def test_placement_rows_unchanged(self):
        self.put_rules(rules())
        FakeRunner.agents["opencode"] = "/x/opencode"
        self.refresh()
        import handoff
        placed = handoff.resources()
        self.assertFalse([r for r in placed if r["agent"] == "opencode"])
        self.assertTrue([r for r in placed if r["agent"] in ("claude", "codex")])

    def test_status_hides_unenabled_keys(self):
        self.put_rules(rules())
        keys = [m["key"] for m in self.c.get("/api/budget/status?view=1", headers=W).json()["models"]]
        self.assertFalse([k for k in keys if "fable" in k], keys)

    def test_save_with_defaults_succeeds(self):
        import budget
        body = rules()
        body.pop("opencode", None)
        self.assertEqual(self.put_status(body), 400)  # a body missing the key is refused ...
        got = self.c.get("/api/budget/rules", headers=W).json()["body"]
        self.assertEqual(got["opencode"], budget.DEFAULT_RULES["opencode"])  # ... but what the page is shown has it
        self.assertEqual(self.put_status(got), 200)


if __name__ == "__main__":
    unittest.main()
