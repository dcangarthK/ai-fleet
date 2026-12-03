"""Model guard at admission (docs/SPEC-token-gaps-2026-11-17.md G1): Fable and Opus effort/kind.
Run: uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest -v tests/test_model_guard.py
"""
import copy
import unittest
from unittest import mock

from tests.test_controller import FakeRunner, W, fresh_loop_state, unmetered_claude_rules, wait_for  # noqa: F401

from fastapi.testclient import TestClient  # noqa: E402

import budget  # noqa: E402
import controller  # noqa: E402
import intel  # noqa: E402
import store  # noqa: E402

FABLE, OPUS = "claude-fable-5-2", "claude-opus-5-5"
KINDS = ["build", "fix", "test", "review", "re_review", "final_review", "security_review", "merge", "benchmark",
         "draft", "check", "lead"]


def admit(kind, model, effort=None, override=False, **kw):
    return budget.admit(agent="claude", model=model, kind=kind, effort=effort, override=override, **kw)


FLEET, SPARE = "claude@master/fleet", "claude/spare"
REVIEW_KINDS = ["review", "re_review", "final_review", "security_review"]


def fable_rules(accounts=(FLEET,)):
    """The default rules with the Fable rule's account allowlist set (None drops the field)."""
    rules = copy.deepcopy(budget.DEFAULT_RULES)
    if accounts is None:
        rules["models"]["claude:claude-fable-*"].pop("accounts", None)
    else:
        rules["models"]["claude:claude-fable-*"]["accounts"] = list(accounts)
    return rules


def refused(test, kind, model, effort=None, **kw):
    with test.assertRaises(budget.Refusal) as caught:
        admit(kind, model, effort, **kw)
    test.assertEqual(caught.exception.status, 400)
    test.assertEqual(caught.exception.refused_by, "model_guard")
    return caught.exception


class ModelGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        store.init_db()

    GUARD_TEXT = ("fable runs only on accounts listed in its rule's accounts (none listed): "
                  "refused (owner override only)")

    def test_fable_review_kinds_admit_without_override_on_the_fleet_account(self):  # criterion 1
        both = lambda _agent: [SPARE, FLEET]  # noqa: E731 - spare first: the allowlist, not the order, decides
        for kind in REVIEW_KINDS:
            with self.subTest(kind=kind), mock.patch.object(budget, "current_rules", return_value=fable_rules()):
                d = admit(kind, FABLE, accounts_for=both)
                self.assertEqual((d["model"], d["account"], d["wait"]), (FABLE, FLEET, None))

    def test_fable_without_or_with_empty_accounts_is_refused_and_override_admits(self):  # criterion 6
        for accounts in (None, []):
            with mock.patch.object(budget, "current_rules", return_value=fable_rules(accounts)):
                for kind in KINDS:
                    with self.subTest(accounts=accounts, kind=kind):
                        self.assertEqual(refused(self, kind, FABLE).message, self.GUARD_TEXT)
                        d = admit(kind, FABLE, override=True)
                        self.assertEqual(d["model"], FABLE)
                        self.assertEqual(d["routed_why"], f"owner override: {self.GUARD_TEXT}")

    def test_fable_build_fix_test_refused_by_rule0_with_or_without_accounts(self):  # criterion 7
        with mock.patch.object(budget, "current_rules", return_value=fable_rules()):
            for kind in ("build", "fix", "test"):
                with self.subTest(kind=kind), self.assertRaises(budget.Refusal) as caught:
                    admit(kind, FABLE)
                self.assertIn("never runs", caught.exception.message)

    def test_fable_waits_for_a_fleet_slot_and_never_lands_on_spare(self):  # criterion 2
        both = lambda _agent: [FLEET, SPARE]  # noqa: E731
        busy = lambda key, *a, account=None, **k: 2 if account == FLEET else 0  # noqa: E731
        with mock.patch.object(budget, "current_rules", return_value=fable_rules()), \
                mock.patch.object(budget, "running_count", side_effect=busy):
            d = admit("review", FABLE, accounts_for=both)
        self.assertEqual((d["account"], d["wait"]), (FLEET, "slot"))

    def test_fable_waits_when_the_fleet_account_is_limited_never_on_spare(self):  # criterion 3
        both = lambda _agent: [FLEET, SPARE]  # noqa: E731
        real = budget.blocked_by
        limited = lambda r, snap, agent, key, ident: (  # noqa: E731
            (9e12, "fleet limited") if snap.get("acct") == FLEET else real(r, snap, agent, key, ident))
        rules = fable_rules()
        with mock.patch.object(budget, "current_rules", return_value=rules), \
                mock.patch.object(budget, "limit_snapshot", side_effect=lambda r, now, account=None: {"acct": account}), \
                mock.patch.object(budget, "blocked_by", side_effect=limited):
            d = admit("review", FABLE, accounts_for=both)
            self.assertEqual((d["wait"], d["account"]), ("limit", FLEET))
            rules["limits"]["on_limit"] = "refuse"
            with self.assertRaises(budget.Refusal) as caught:
                admit("review", FABLE, accounts_for=both)
        self.assertEqual(caught.exception.status, 409)

    def test_fable_with_no_listed_account_available_is_refused_409(self):
        with mock.patch.object(budget, "current_rules", return_value=fable_rules()):
            with self.assertRaises(budget.Refusal) as caught:
                admit("review", FABLE, accounts_for=lambda _agent: [SPARE])
        self.assertEqual(caught.exception.status, 409)
        self.assertIn(f"runs only on {FLEET}; none is available", caught.exception.message)

    def test_accounts_allowlist_works_for_any_model_rule_and_absent_means_all(self):  # criterion 8
        rules = fable_rules()
        rules["models"]["claude:claude-sonnet-*"]["accounts"] = [SPARE]
        with mock.patch.object(budget, "current_rules", return_value=rules), \
                mock.patch.object(budget, "running_count", return_value=0):
            d = admit("build", "claude-sonnet-5-5", accounts_for=lambda _a: [FLEET, SPARE])
            self.assertEqual(d["account"], SPARE)
            d = admit("review", OPUS, accounts_for=lambda _a: [FLEET, SPARE])
            self.assertEqual(d["account"], FLEET)

    def test_malformed_accounts_are_rejected_on_save(self):  # criterion 9
        for bad in ("claude@master/fleet", ["claude@master/*"], ["gemini/spare"], [3], ["claude"], ["codex/x"]):
            with self.subTest(accounts=bad):
                rules = fable_rules()
                rules["models"]["claude:claude-fable-*"]["accounts"] = bad
                with self.assertRaises(ValueError) as caught:
                    budget.validate_rules(rules)
                self.assertIn("accounts", str(caught.exception))
        budget.validate_rules(fable_rules([FLEET, SPARE]))
        budget.validate_rules(fable_rules([]))

    def test_opus_final_review_without_effort_gets_medium(self):
        for kind in ("final_review", "security_review"):
            self.assertEqual(admit(kind, OPUS)["effort"], "medium")

    def test_opus_high_effort_refused_unless_override(self):
        for effort in ("high", "xhigh", "max"):
            refused(self, "final_review", OPUS, effort)
        d = admit("final_review", OPUS, "high", override=True)
        self.assertEqual(d["effort"], "high")
        self.assertTrue(d["routed_why"].startswith("owner override: "))

    def test_opus_build_refused_unless_override(self):
        refused(self, "build", OPUS, "medium")
        for kind in ("fix", "test", "merge", "benchmark"):
            refused(self, kind, OPUS, "low")
        d = admit("build", OPUS, "medium", override=True)
        self.assertEqual(d["model"], OPUS)
        self.assertIn("owner override", d["routed_why"])

    def test_opus_check_and_draft_refused_by_guard_and_override_admits(self):
        for kind in ("check", "draft"):
            refused(self, kind, OPUS, "low")
        d = admit("draft", OPUS, "low", override=True)
        self.assertEqual(d["model"], OPUS)
        self.assertIn("owner override", d["routed_why"])
        self.assertIsNone(d["routed_from"])

    def test_check_with_opus_or_fable_is_refused_by_guard_first(self):
        with mock.patch.object(budget, "current_rules", return_value=fable_rules(None)):
            for model in (OPUS, FABLE):
                refused(self, "check", model, "low")

    def test_opus_lead_and_reviews_default_to_low(self):
        for kind in ("lead", "review", "re_review"):
            self.assertEqual(admit(kind, OPUS)["effort"], "low")

    def test_refusal_detail_carries_refused_by(self):
        r = refused(self, "build", OPUS)
        self.assertEqual(r.detail["refused_by"], "model_guard")
        self.assertIn("error", r.detail)

    def test_sonnet_and_haiku_untouched(self):
        d = admit("build", "claude-sonnet-5-5")
        self.assertIsNone(d["routed_why"])

    def test_rank_ranks_fable_only_with_accounts_and_only_for_review_kinds(self):  # criterion 10
        rules = {"models": {"claude:claude-fable-*": {"tier": "premium", "kinds": ["*"]}},
                 "limits": {"near_limit_percent": 85}}
        with_accounts = {"models": {"claude:claude-fable-*": {"tier": "premium", "kinds": ["*"], "accounts": [FLEET]}},
                         "limits": {"near_limit_percent": 85}}

        def fable(kind, r, head=None):
            return [c for c in intel.rank(kind, rules=r, stats={}, headroom=head or {}, load={})
                    if "fable" in c["key"] and c["eligible"]]
        for kind in intel.KIND_PREFERENCE:
            self.assertFalse(fable(kind, rules), kind)
            if kind in intel.FABLE_NEVER:
                self.assertFalse(fable(kind, with_accounts), kind)
        self.assertTrue(fable("review", with_accounts))
        self.assertFalse(fable("review", with_accounts, {"claude:claude-fable-5-2": {"accounts_ok": False}}))
        for kind in ("review", "final_review", "security_review"):
            self.assertIn("claude:claude-fable-5-2", intel.KIND_PREFERENCE[kind])
        self.assertFalse(any("fable" in k for kind in intel.FABLE_NEVER for k in intel.KIND_PREFERENCE[kind]))
        self.assertEqual(intel.KIND_PREFERENCE["lead"], ["claude:claude-sonnet-5-5", "claude:claude-opus-5-5"])

    def test_rank_never_returns_a_guard_refused_identity(self):
        rules = {"models": {"*": {"tier": "standard", "kinds": ["*"]}, "claude:*": {"tier": "standard", "kinds": ["*"]}},
                 "limits": {"near_limit_percent": 85}}
        for kind in KINDS:
            for c in intel.rank(kind, rules=rules, stats={}, headroom={}, load={}):
                agent, model = intel.split_key(c["key"])
                if budget.model_guard(agent, model, kind, None) or budget.model_guard(agent, c["key"], kind, None):
                    self.assertFalse(c["eligible"], (kind, c["key"]))

    def test_auto_draft_with_permissive_rules_and_cheap_tiers_down_never_opus_or_fable(self):
        rules = {"models": {"*": {"tier": "standard", "kinds": ["*"]}}, "limits": {"near_limit_percent": 85}}
        head = {"claude:claude-haiku-5-5": {"used_percent": 99}, "claude:claude-sonnet-5-5": {"used_percent": 99}}
        cands = intel.rank("draft", rules=rules, stats={}, headroom=head, load={})
        for c in cands:
            if "opus" in c["key"] or "fable" in c["key"]:
                self.assertFalse(c["eligible"], c["key"])

    def test_default_codex_fallback_is_opus(self):
        self.assertEqual(budget.DEFAULT_RULES["limits"]["fallbacks"]["codex"], ["claude:claude-opus-5-5"])

    def _codex_limited(self, rules):
        real = budget.blocked_by
        return (mock.patch.object(budget, "current_rules", return_value=rules),
                mock.patch.object(budget, "blocked_by",
                                  side_effect=lambda r, s, agent, key, ident: (9e12, "codex limited")
                                  if agent == "codex" else real(r, s, agent, key, ident)))

    def test_codex_limit_falls_back_to_opus_at_medium(self):
        rules = copy.deepcopy(budget.DEFAULT_RULES)
        rules["limits"]["on_limit"] = "fallback"
        a, b = self._codex_limited(rules)
        with a, b:
            d = budget.admit(agent="codex", model=None, kind="security_review", effort="high", override=False)
        self.assertEqual((d["agent"], d["model"]), ("claude", OPUS))
        self.assertEqual(d["effort"], "medium")
        self.assertEqual(d["routed_from"], "codex")

    def test_fallback_onto_a_refused_identity_is_skipped(self):
        rules = copy.deepcopy(budget.DEFAULT_RULES)
        rules["limits"]["on_limit"] = "fallback"
        rules["limits"]["fallbacks"]["codex"] = ["claude:claude-fable-5-2", "claude:claude-opus-5-5"]
        rules["models"]["claude:claude-fable-*"].pop("accounts")  # Fable is refused without an allowlist
        a, b = self._codex_limited(rules)
        with a, b:
            d = budget.admit(agent="codex", model=None, kind="security_review", effort=None, override=False)
        self.assertEqual(d["model"], OPUS)
        # A build is not allowed on Opus, so Codex stays queued rather than rerouting.
        a, b = self._codex_limited(rules)
        with a, b:
            d = budget.admit(agent="codex", model=None, kind="build", effort=None, override=False)
        self.assertEqual(d["agent"], "codex")
        self.assertEqual(d["wait"], "limit")

    def test_guard_ignores_rules_that_list_fable_and_opus_kinds(self):
        rules = copy.deepcopy(budget.DEFAULT_RULES)
        rules["models"]["claude:claude-fable-*"]["kinds"] = ["*"]
        rules["models"]["claude:claude-fable-*"].pop("accounts")
        rules["models"]["claude:claude-opus-*"]["kinds"] = ["*"]
        with mock.patch.object(budget, "current_rules", return_value=rules):
            for kind in ("build", "review", "final_review"):
                refused(self, kind, FABLE)
            refused(self, "build", OPUS)
            refused(self, "final_review", OPUS, "high")


class IntelContextTests(unittest.TestCase):  # Codex MED 2: /api/intel/* rank with the allowlist's state
    @classmethod
    def setUpClass(cls):
        store.init_db()

    def headroom(self, fable_accounts):
        import intel_routes
        status = {"models": [{"key": "claude:claude-fable-*", "accounts": fable_accounts}]}
        with mock.patch.object(budget, "current_rules", return_value=fable_rules()), \
                mock.patch.object(budget, "status", return_value=status), \
                mock.patch.object(intel_routes, "account_view", return_value={}), \
                store.db() as c:
            return intel_routes.context(c, "review")["headroom"]

    def test_fable_accounts_ok_false_when_every_allowed_account_is_limited_or_absent(self):
        for rows in ([], [{"account": FLEET, "state": "limited"}]):
            self.assertIs(self.headroom(rows)["claude:claude-fable-5-2"]["accounts_ok"], False)

    def test_fable_accounts_ok_true_when_the_allowed_account_is_up(self):
        self.assertIs(self.headroom([{"account": FLEET, "state": "ok"}])["claude:claude-fable-5-2"]["accounts_ok"], True)

    def test_models_without_an_allowlist_get_no_accounts_ok(self):
        self.assertNotIn("accounts_ok", self.headroom([])["claude:claude-sonnet-5-5"])

    def test_estimate_template_rank_skips_fable_when_its_account_is_limited(self):
        head = self.headroom([])
        cands = intel.rank("review", rules=fable_rules(), stats={}, headroom=head, load={})
        self.assertFalse([c for c in cands if "fable" in c["key"] and c["eligible"]])


class ModelGuardHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fresh_loop_state()
        cls.ctx = TestClient(controller.app, base_url="http://127.0.0.1")
        cls.c = cls.ctx.__enter__()
        cls.c.post("/api/refresh", headers=W)
        wait_for(lambda: any(n["id"] == "master" and n["runner_ok"] for n in cls.c.get("/api/fleet").json()["nodes"]))

    @classmethod
    def tearDownClass(cls):
        unmetered_claude_rules()
        cls.ctx.__exit__(None, None, None)

    def test_spawn_refusal_is_400_with_refused_by(self):
        r = self.c.post("/api/tasks", json={"prompt": "x", "agent": "claude", "model": OPUS, "kind": "build",
                                            "effort": "medium", "mode": "read-only", "worktree": False}, headers=W)
        self.assertEqual(r.status_code, 400, r.text)
        detail = r.json()["detail"]
        self.assertEqual(detail["refused_by"], "model_guard")
        self.assertIn("opus does not run build", detail["error"])

    def test_override_admission_persists_routed_why_event(self):
        import json
        import store
        r = self.c.post("/api/tasks", json={"prompt": "x", "agent": "claude", "model": OPUS, "kind": "build",
                                            "effort": "medium", "mode": "read-only", "worktree": False,
                                            "budget_override": "owner test"}, headers=W)
        self.assertEqual(r.status_code, 200, r.text)
        tid = r.json()["id"]
        with store.db() as c:
            rows = c.execute("SELECT data FROM events WHERE task_id=? AND type='budget.override'", (tid,)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertTrue(json.loads(rows[0][0])["routed_why"].startswith("owner override: "))


class ModelGuardHandoffTests(unittest.TestCase):
    def test_limit_handoff_skips_a_fallback_onto_a_guard_refused_identity(self):
        import handoff
        import tasks
        node = {"id": "master", "runner": {"agents": {"codex": True, "claude": True}}}
        task = {"id": "t-x", "agent": "codex", "model": None, "kind": "build", "budget_key": "codex"}
        rules = {"limits": {"allow_cross_vendor": True,
                            "fallbacks": {"codex": ["claude:claude-fable-5-2", "claude:claude-opus-5-5"]}}}
        slot = {"account": "a1", "profile": "p", "label": "l"}
        with mock.patch.object(tasks, "node_of", return_value=node), \
                mock.patch.object(tasks, "profile_support", return_value=True), \
                mock.patch.object(handoff, "_offline", return_value=False), \
                mock.patch.object(tasks, "signed_out", return_value=set()), \
                mock.patch.object(tasks, "node_slots", return_value=[slot]), \
                mock.patch.object(tasks, "usable", return_value=True), \
                mock.patch.object(budget, "held_accounts", return_value=set()), \
                mock.patch.object(budget, "task_account", return_value="src"), \
                mock.patch.object(budget, "limit_snapshot", return_value={}), \
                mock.patch.object(budget, "blocked_by", return_value=(0, None)), \
                mock.patch.object(budget, "running_count", return_value=0), \
                mock.patch.object(budget, "match_key", side_effect=lambda r, a, m: f"{a}:{m}"), \
                mock.patch.object(budget, "kind_allowed", return_value=True), \
                mock.patch.object(budget, "node_default_model", return_value="gpt-5.6-terra"), \
                mock.patch.object(budget, "rule0_blocks", return_value=None):
            out = handoff.candidate_slots(task, rules, now=0)
        # Only the source's own Codex target may remain; the Fable and Opus fallbacks are skipped.
        self.assertEqual([(c["agent"], c["model"]) for c in out], [("codex", None)])



if __name__ == "__main__":
    unittest.main()
