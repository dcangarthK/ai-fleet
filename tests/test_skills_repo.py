"""Every skills/*/SKILL.md in the repo is well formed and within budget. Run:
python3 -m unittest tests/test_skills_repo.py
No network. Imports the controller's skills module only (its sqlite store is never opened here).
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("FLEET_DB", str(Path(tempfile.mkdtemp(prefix="fleet-skills-")) / "fleet.db"))
sys.path.insert(0, str(ROOT / "master" / "controller"))

import skills  # noqa: E402

FILES = sorted((ROOT / "skills").glob("*/SKILL.md"))


class SkillsRepo(unittest.TestCase):
    def test_skills_exist(self):
        self.assertTrue(FILES)

    def test_each_skill(self):
        fleet_total = 0
        for path in FILES:
            with self.subTest(skill=path.parent.name):
                meta, body = skills._frontmatter(path.read_text(encoding="utf-8"))
                self.assertEqual(meta.get("id"), path.parent.name)
                skills.validate(meta["id"], meta.get("description"), meta.get("agents"), meta.get("risk"), body)
                if "name" in meta:
                    self.assertEqual(meta["name"], meta["id"])
                description = meta["description"]
                self.assertTrue(description[:1].isupper(), description)
                self.assertLessEqual(len(description), 200)
                size = len(body.encode("utf-8"))
                if ("fleet", "*") in skills._bindings(meta.get("bind")):
                    fleet_total += size
                else:
                    self.assertLessEqual(size, 12 * 1024)
        self.assertLessEqual(fleet_total, 10 * 1024)

    def test_agent_dirs_resolve_to_same_skill(self):
        for path in FILES:
            for base in (".claude/skills", ".agents/skills"):
                link = ROOT / base / path.parent.name
                if link.exists() or link.is_symlink():
                    with self.subTest(link=str(link)):
                        self.assertEqual((link / "SKILL.md").resolve(), path.resolve())


if __name__ == "__main__":
    unittest.main()
