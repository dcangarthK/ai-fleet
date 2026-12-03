"""Reviewer selection with Fable (owner 2026-12-03): Fable is proposed only on the account its rule lists.
Run: uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest -v tests/test_reviewer.py
"""
import copy
import time
import unittest
from unittest import mock

from tests.test_controller import W  # noqa: F401,E402 - puts master/controller on sys.path

import budget  # noqa: E402
import reviewer  # noqa: E402
import store  # noqa: E402

FLEET, SPARE = "claude@master/fleet", "claude/spare"
FABLE_KEY, SONNET_KEY, OPUS_KEY = "claude:claude-fable-*", "claude:claude-sonnet-*", "claude:claude-opus-*"


def rules_with(accounts=(FLEET,)):
    body = copy.deepcopy(budget.DEFAULT_RULES)
    if accounts is None:
        body["models"][FABLE_KEY].pop("accounts")
    else:
        body["models"][FABLE_KEY]["accounts"] = list(accounts)
    return body


def full_status(fable=None, sonnet_limited=True, opus_limited=True):
    fable = {FLEET: "ok"} if fable is None else fable
    return {"models": [
        {"key": SONNET_KEY, "state": "limited" if sonnet_limited else "ok", "accounts": []},
        {"key": OPUS_KEY, "state": "limited" if opus_limited else "ok", "accounts": []},
        {"key": "claude:claude-haiku-*", "state": "limited", "accounts": []},
        {"key": "codex", "state": "limited", "accounts": []},
        {"key": FABLE_KEY, "state": "ok", "accounts": [{"account": a, "state": s} for a, s in fable.items()]},
    ]}


class ReviewerFableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        store.init_db()

    def make(self, task_id, kind, model, parent=None):
        now = time.time()
        with store.db() as c:
            c.execute("INSERT INTO tasks (id,kind,agent,model,parent_id,state,created_at,updated_at) "
                      "VALUES (?,?,?,?,?,?,?,?)", (task_id, kind, "claude", model, parent, "done", now, now))
        self.addCleanup(self._drop, task_id)

    @staticmethod
    def _drop(task_id):
        with store.db() as c:
            c.execute("DELETE FROM tasks WHERE id=?", (task_id,))

    SLOTS = [{"account": FLEET, "profile": "fleet", "agent": "claude"},
             {"account": SPARE, "profile": "spare", "agent": "claude"}]

    def propose(self, task_id, rules, stat):
        with mock.patch.object(budget, "current_rules", return_value=rules), \
                mock.patch("task_nodes.placement", return_value=self.SLOTS), \
                mock.patch.object(reviewer.budget, "status", return_value=stat):
            return reviewer.propose(task_id)

    def test_fable_is_proposed_on_the_fleet_profile_for_a_review(self):  # criterion 11
        self.make("t-rv-a", "review", "claude-sonnet-5-5")
        choice = self.propose("t-rv-a", rules_with(), full_status())
        self.assertEqual((choice["agent"], choice["model"], choice["profile"]), ("claude", "claude-fable-5-2", "fleet"))

    def test_profile_comes_from_the_slot_not_the_account_label(self):  # Codex MED 1
        self.make("t-rv-g", "review", "claude-sonnet-5-5")
        slots = [{"account": "claude/owner-max", "profile": "main", "agent": "claude"},
                 {"account": SPARE, "profile": "spare", "agent": "claude"}]
        with mock.patch.object(self, "SLOTS", slots):
            choice = self.propose("t-rv-g", rules_with(["claude/owner-max"]),
                                  full_status(fable={"claude/owner-max": "ok", SPARE: "ok"}))
        self.assertEqual((choice["model"], choice["profile"]), ("claude-fable-5-2", "main"))

    def test_fable_is_skipped_when_only_spare_is_up(self):
        self.make("t-rv-b", "review", "claude-sonnet-5-5")
        with self.assertRaises(Exception) as caught:
            self.propose("t-rv-b", rules_with(), full_status(fable={SPARE: "ok", FLEET: "limited"}))
        self.assertIn("no independent", str(caught.exception.detail))

    def test_fable_is_never_proposed_when_fable_built_the_work(self):
        self.make("t-rv-c", "review", "claude-fable-5-2")
        choice = self.propose("t-rv-c", rules_with(), full_status(opus_limited=False))
        self.assertEqual(choice["model"], "claude-opus-5-5")

    def test_fable_is_never_proposed_without_accounts(self):
        self.make("t-rv-d", "review", "claude-sonnet-5-5")
        with self.assertRaises(Exception):
            self.propose("t-rv-d", rules_with(None), full_status())

    def test_fable_is_never_proposed_for_a_kind_its_rule_does_not_list(self):
        self.make("t-rv-e", "merge", "claude-sonnet-5-5")
        with self.assertRaises(Exception):
            self.propose("t-rv-e", rules_with(), full_status())

    def test_other_models_keep_the_fleet_profile(self):
        self.make("t-rv-f", "review", "claude-fable-5-2")
        choice = self.propose("t-rv-f", rules_with(), full_status(sonnet_limited=False))
        self.assertEqual((choice["model"], choice["profile"]), ("claude-sonnet-5-5", "fleet"))


if __name__ == "__main__":
    unittest.main()
