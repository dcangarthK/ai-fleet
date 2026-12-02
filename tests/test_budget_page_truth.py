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
        self.put_rules(rules())
        rows = self.resources()
        self.assertTrue(any(r["agent"] == "claude" for r in rows), rows)
        self.assertFalse([r for r in rows if "fable" in r["model"]], rows)

    def test_fable_row_when_a_fallback_enables_it(self):
        body = rules()
        body["limits"]["fallbacks"] = {"claude:claude-opus-*": ["claude:claude-fable-5-2"]}
        self.put_rules(body)
        self.assertTrue([r for r in self.resources() if r["model"] == "claude:claude-fable-*"])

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


if __name__ == "__main__":
    unittest.main()
