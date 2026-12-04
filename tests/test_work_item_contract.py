"""Work-item contract and decision log (docs/SPEC-controller-intelligence.md C3 column, C4, C5 block, C7, AC 7-9, 11,
17, 22, 23). Run this file in its own process (scripts/gate.sh convention):
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_work_item_contract.py
"""
import unittest

from tests.test_limit_handoff import HandoffBase

import briefs
import leader
from store import db

OP = {"X-Fleet": "1", "X-Fleet-Scope": "operate"}
VIEW = {"X-Fleet": "1", "X-Fleet-Scope": "view"}
CONTRACT = {"goal": "Ship the thing", "repos": [{"repo": "/abs/repo", "target_branch": "main"}],
            "sources_of_truth": ["docs/SPEC-x.md"], "excluded": ["master/controller/budget.py"],
            "open_questions": ["which node?"]}


class ContractBase(HandoffBase):
    def setUp(self):
        super().setUp()
        self.clean()

    def tearDown(self):
        self.clean()
        super().tearDown()

    def clean(self):
        with db() as c:
            c.execute("DELETE FROM plan_decisions")
            c.execute("DELETE FROM plan_items")

    def put(self, **item):
        body = {"items": [{"work_item": "w-1", "next_steps": ["a"], "status": "open"} | item]}
        return self.c.put("/api/plan", json=body, headers=OP)

    def revision(self):
        return next(i for i in self.c.get("/api/plan", headers=OP).json()["items"] if i["work_item"] == "w-1")["revision"]

    def decide(self, text="d", work_item="w-1", **extra):
        return self.c.post(f"/api/plan/{work_item}/decisions", json={"text": text} | extra, headers=OP)


class Schema(ContractBase):
    def test_tasks_table_has_work_item_column(self):
        with db() as c:
            cols = {r[1] for r in c.execute("PRAGMA table_info(tasks)")}
        self.assertIn("work_item", cols)


class ContractTests(ContractBase):
    def test_put_plan_stores_contract(self):
        self.assertEqual(self.put(contract=CONTRACT).status_code, 200)
        view = self.c.get("/api/plan/w-1", headers=OP).json()
        self.assertEqual(view["contract"]["goal"], "Ship the thing")

    def test_put_plan_without_contract_keeps_it(self):
        self.put(contract=CONTRACT)
        self.assertEqual(self.put(revision=self.revision(), next_steps=["b"]).status_code, 200)
        self.assertEqual(self.c.get("/api/plan/w-1", headers=OP).json()["contract"]["goal"], "Ship the thing")

    def test_put_plan_with_contract_replaces_whole(self):
        self.put(contract=CONTRACT)
        self.put(revision=self.revision(), contract={"goal": "new"})
        self.assertEqual(self.c.get("/api/plan/w-1", headers=OP).json()["contract"], {"goal": "new"})

    def test_update_plan_item_keeps_contract_and_can_replace_it(self):
        self.put(contract=CONTRACT)
        r = self.c.put("/api/plan/w-1", headers=OP,
                       json={"next_steps": [], "status": "open", "revision": self.revision()})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.c.get("/api/plan/w-1", headers=OP).json()["contract"]["goal"], "Ship the thing")
        r = self.c.put("/api/plan/w-1", headers=OP, json={"next_steps": [], "status": "open",
                                                           "revision": self.revision(), "contract": {"goal": "g2"}})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.c.get("/api/plan/w-1", headers=OP).json()["contract"], {"goal": "g2"})

    def test_stale_revision_is_409(self):
        self.put()
        self.assertEqual(self.put(revision=99, contract={"goal": "x"}).status_code, 409)

    def test_plan_listing_carries_each_contract(self):
        self.put(contract=CONTRACT)
        item = self.c.get("/api/plan", headers=OP).json()["items"][0]
        self.assertEqual(item["contract"]["goal"], "Ship the thing")

    def test_invalid_contracts_are_400(self):
        long = "x" * 301
        bad = [{"nope": 1}, {"goal": long}, {"goal": 5}, {"repos": [{"repo": "/a"}] * 2},
               {"repos": [{"repo": "/r%d" % i} for i in range(11)]}, {"sources_of_truth": ["s"] * 21},
               {"excluded": ["s"] * 21}, {"open_questions": ["s"] * 21}, {"excluded": [long]},
               {"repos": [{"repo": "/a", "target_branch": ""}]}, {"repos": [{"repo": "/a", "target_branch": "b" * 201}]},
               {"repos": "x"}]
        for contract in bad:
            with self.subTest(contract=contract):
                self.assertEqual(self.put(contract=contract).status_code, 400)

    def test_repo_entry_rules_are_400(self):
        for repos in ([{"repo": "/a", "other": 1}], [{"repo": "rel/path"}], [{"target_branch": "main"}],
                      [{"repo": "/a"}, {"repo": "/a/"}]):
            with self.subTest(repos=repos):
                self.assertEqual(self.put(contract={"repos": repos}).status_code, 400)

    def test_repo_trailing_slash_is_stored_without_it(self):
        self.put(contract={"repos": [{"repo": "/abs/repo/"}]})
        self.assertEqual(self.c.get("/api/plan/w-1", headers=OP).json()["contract"]["repos"], [{"repo": "/abs/repo"}])

    def test_root_repo_path_keeps_its_separator(self):
        for root in ("/", "C:\\"):
            with self.subTest(root=root):
                self.clean()
                self.put(contract={"repos": [{"repo": root}]})
                self.assertEqual(self.c.get("/api/plan/w-1", headers=OP).json()["contract"]["repos"], [{"repo": root}])


class DecisionTests(ContractBase):
    def setUp(self):
        super().setUp()
        self.put(contract=CONTRACT)
        self.put_other()

    def put_other(self):
        self.c.put("/api/plan", json={"items": [{"work_item": "w-2", "next_steps": ["a"], "status": "open"}]}, headers=OP)

    def tearDown(self):
        with db() as c:
            c.execute("DELETE FROM plan_items")
        super().tearDown()

    def test_append_returns_item_view_and_bumps_revision(self):
        before = self.c.get("/api/plan", headers=OP).json()["revision"]
        r = self.decide("use sqlite")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["decisions"][0]["text"], "use sqlite")
        self.assertEqual(self.c.get("/api/plan", headers=OP).json()["revision"], before + 1)

    def test_unknown_work_item_decision_is_404(self):
        self.assertEqual(self.decide(work_item="nope").status_code, 404)

    def test_text_limits_are_400(self):
        for text in ("", "x" * 501):
            with self.subTest(len=len(text)):
                self.assertEqual(self.decide(text).status_code, 400)

    def test_supersede_bad_ids_are_400(self):
        other = self.decide("other", work_item="w-2").json()["decisions"][0]["id"]
        for sup in (0, 9999, other, -1):
            with self.subTest(supersedes=sup):
                self.assertEqual(self.decide("x", supersedes=sup).status_code, 400)

    def test_supersede_already_superseded_is_400(self):
        first = self.decide("one").json()["decisions"][0]["id"]
        self.assertEqual(self.decide("two", supersedes=first).status_code, 200)
        self.assertEqual(self.decide("three", supersedes=first).status_code, 400)

    def test_superseded_not_in_force_but_kept_in_table(self):
        first = self.decide("one").json()["decisions"][0]["id"]
        self.decide("two", supersedes=first)
        view = self.c.get("/api/plan/w-1", headers=OP).json()
        self.assertEqual([d["text"] for d in view["decisions"]], ["two"])
        self.assertEqual(view["decisions_total"], 2)
        with db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM plan_decisions").fetchone()[0], 2)

    def test_in_force_oldest_first(self):
        for text in ("a", "b", "c"):
            self.decide(text)
        view = self.c.get("/api/plan/w-1", headers=OP).json()
        self.assertEqual([d["text"] for d in view["decisions"]], ["a", "b", "c"])

    def test_no_route_edits_or_deletes_a_decision(self):
        did = self.decide("one").json()["decisions"][0]["id"]
        for method in ("delete", "put", "patch"):
            for path in (f"/api/plan/w-1/decisions/{did}", "/api/plan/w-1/decisions"):
                with self.subTest(method=method, path=path):
                    r = getattr(self.c, method)(path, headers=OP, **({} if method == "delete" else {"json": {"text": "x"}}))
                    self.assertIn(r.status_code, (404, 405))
        self.assertEqual(self.c.get("/api/plan/w-1", headers=OP).json()["decisions_total"], 1)

    def test_by_is_recorded(self):
        self.decide("one", by="orch")
        with db() as c:
            self.assertEqual(c.execute("SELECT by FROM plan_decisions").fetchone()[0], "orch")


class ViewTests(ContractBase):
    def test_get_item_unknown_is_404(self):
        self.assertEqual(self.c.get("/api/plan/nope", headers=OP).status_code, 404)

    def test_get_item_returns_contract_decisions_total(self):
        self.put(contract=CONTRACT)
        self.decide("one")
        view = self.c.get("/api/plan/w-1", headers=OP).json()
        self.assertEqual((view["work_item"], view["contract"]["repos"][0]["repo"], view["decisions_total"]),
                         ("w-1", "/abs/repo", 1))

    def test_contract_view_is_none_for_unknown(self):
        self.assertIsNone(leader.contract_view("nope"))

    def test_contract_view_has_keys_decisions_and_total(self):
        self.put(contract=CONTRACT)
        did = self.decide("one").json()["decisions"][0]["id"]
        second = self.decide("two", supersedes=did).json()["decisions"][0]["id"]
        view = leader.contract_view("w-1")
        self.assertEqual((view["goal"], view["decisions"], view["decisions_total"]),
                         ("Ship the thing", [{"id": second, "text": "two"}], 2))

    def test_contract_view_without_contract_has_empty_parts(self):
        self.put()
        self.assertEqual(leader.contract_view("w-1")["decisions"], [])


class ScopeTests(ContractBase):
    def test_view_token_refused_on_new_routes(self):
        self.put()
        self.assertEqual(self.c.get("/api/plan/w-1", headers=VIEW).status_code, 403)
        self.assertEqual(self.c.post("/api/plan/w-1/decisions", json={"text": "x"}, headers=VIEW).status_code, 403)

    def test_operate_token_accepted_on_new_routes(self):
        self.put()
        self.assertEqual(self.c.get("/api/plan/w-1", headers=OP).status_code, 200)
        self.assertEqual(self.decide("x").status_code, 200)

    def test_get_plan_unchanged(self):
        self.assertEqual(self.c.get("/api/plan", headers=VIEW).status_code, 403)
        self.assertEqual(self.c.get("/api/plan", headers=OP).status_code, 200)


class ContractBlockTests(unittest.TestCase):
    VIEW = {"goal": "Ship it", "repos": [{"repo": "/r", "target_branch": "main"}], "sources_of_truth": ["a.md", "b.md"],
            "excluded": ["x.py"], "decisions": [{"id": 1, "text": "use A"}, {"id": 2, "text": "use B"}], "decisions_total": 2}

    def test_block_has_expected_lines(self):
        block = briefs.contract_block(self.VIEW | {"work_item": "w-1"})
        self.assertEqual(block.splitlines(), ["Work item: w-1", "Goal: Ship it", "Target branch: main",
                                              "Decisions in force:", "- use A (d1)", "- use B (d2)",
                                              "Read first: a.md, b.md", "Do not touch: x.py"])

    def test_target_branch_line_for_the_named_repo(self):
        view = self.VIEW | {"work_item": "w-1", "repos": [{"repo": "/r", "target_branch": "main"},
                                                          {"repo": "/s", "target_branch": "dev"}]}
        self.assertIn("Target branch: dev", briefs.contract_block(view, repo="/s/").splitlines())

    def test_no_target_branch_line_when_repo_ambiguous(self):
        view = self.VIEW | {"work_item": "w-1", "repos": [{"repo": "/r", "target_branch": "main"},
                                                          {"repo": "/s", "target_branch": "dev"}]}
        self.assertNotIn("Target branch", briefs.contract_block(view))

    def test_empty_parts_are_left_out(self):
        block = briefs.contract_block({"work_item": "w-1", "goal": "g", "decisions": [], "decisions_total": 0})
        self.assertEqual(block.splitlines(), ["Work item: w-1", "Goal: g"])

    def test_empty_view_gives_empty_string(self):
        self.assertEqual(briefs.contract_block({"work_item": "w-1", "decisions": [], "decisions_total": 0}), "")

    def test_forty_long_decisions_fit_1024_bytes_and_note_older(self):
        decisions = [{"id": i, "text": "d%d " % i + "é" * 200} for i in range(1, 41)]
        block = briefs.contract_block(self.VIEW | {"work_item": "w-1", "decisions": decisions, "decisions_total": 40})
        self.assertLessEqual(len(block.encode()), 1024)
        self.assertRegex(block.splitlines()[-1], r'^\(\+\d+ older decisions: get_plan\("w-1"\)\)$')

    def test_newest_decisions_survive_trimming(self):
        decisions = [{"id": i, "text": "t%d " % i + "x" * 200} for i in range(1, 41)]
        block = briefs.contract_block(self.VIEW | {"work_item": "w-1", "decisions": decisions, "decisions_total": 40})
        self.assertIn("(d40)", block)
        self.assertNotIn("(d1)", block)

    def test_multibyte_fields_and_decisions_fit_cap_decode_and_keep_trailer(self):
        wide = "😀"  # 4 bytes per character
        view = {"work_item": "w-1", "goal": wide * 300, "repos": [{"repo": "/r", "target_branch": wide * 200}],
                "sources_of_truth": [wide * 100] * 20, "excluded": [wide * 100] * 20,
                "decisions": [{"id": i, "text": wide * 150} for i in range(1, 6)], "decisions_total": 5}
        raw = briefs.contract_block(view).encode()
        self.assertLessEqual(len(raw), 1024)
        text = raw.decode("utf-8")  # raises if a character was cut in half
        self.assertRegex(text.splitlines()[-1], r'^\(\+\d+ older decisions: get_plan\("w-1"\)\)$')

    def test_long_multibyte_work_item_with_trailer_fits_cap_and_keeps_trailer(self):
        item = "😀" * 128  # 512 bytes, the longest valid work item
        view = {"work_item": item, "goal": "g", "decisions": [{"id": i, "text": "x" * 200} for i in range(1, 11)],
                "decisions_total": 10}
        raw = briefs.contract_block(view).encode("utf-8")
        self.assertLessEqual(len(raw), 1024)
        self.assertRegex(raw.decode("utf-8").splitlines()[-1], r'^\(\+\d+ older decisions: get_plan\("😀{128}"\)\)$')

    def test_huge_goal_still_within_cap(self):
        block = briefs.contract_block({"work_item": "w", "goal": "g" * 5000, "decisions": [], "decisions_total": 0})
        self.assertLessEqual(len(block.encode()), 1024)


class ActivityLabelTests(HandoffBase):
    def post(self, label):
        return self.c.post("/api/activity", headers=OP, json={"title": "t", "kind": "subagent", "account_label": label,
                                                              "model": "claude-opus-5-5", "status": "running"})

    def test_known_account_key_is_accepted_and_stored_as_given(self):
        r = self.post("claude/spare")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["account_label"], "claude/spare")

    def test_known_label_still_accepted(self):
        self.assertEqual(self.post("spare").status_code, 200)

    def test_unknown_key_is_400(self):
        self.assertEqual(self.post("claude@nowhere/fleet").status_code, 400)


if __name__ == "__main__":
    unittest.main()
