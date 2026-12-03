"""Tests for scripts/install-fleet-skills.sh. Run: python3 -m unittest tests.test_install_fleet_skills"""
import os
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts", "install-fleet-skills.sh")


class InstallTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(self.repo, "scripts"))
        shutil.copy(SCRIPT, os.path.join(self.repo, "scripts", "install-fleet-skills.sh"))
        for sid, body in (("alpha", "---\nname: alpha\n---\n"), ("beta", "---\nname: beta\n---\n"),
                          ("noname", "# no front matter\n")):
            d = os.path.join(self.repo, "skills", sid)
            os.makedirs(d)
            with open(os.path.join(d, "SKILL.md"), "w") as f:
                f.write(body)
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(self.home, ".claude"))

    def run_script(self, *args):
        return subprocess.run(
            ["bash", os.path.join(self.repo, "scripts", "install-fleet-skills.sh"), "--home", self.home, *args],
            capture_output=True, text=True)

    def link(self, *parts):
        return os.path.join(self.home, *parts)

    def test_install(self):
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        src = os.path.realpath(os.path.join(self.repo, "skills"))
        for base in (".claude/skills", ".agents/skills"):
            for sid in ("alpha", "beta"):
                p = self.link(base, sid)
                self.assertTrue(os.path.islink(p))
                self.assertEqual(os.readlink(p), os.path.join(src, sid))
            self.assertFalse(os.path.lexists(self.link(base, "noname")))
        self.assertFalse(os.path.exists(self.link(".claude-fleet")))
        self.assertFalse(os.path.exists(self.link(".claude-fleet-spare")))

    def test_idempotent(self):
        self.run_script()
        r = self.run_script()
        self.assertEqual(r.returncode, 0)
        self.assertIn("ok ", r.stdout)
        self.assertNotIn("skip", r.stdout)
        self.assertTrue(os.path.islink(self.link(".claude/skills/alpha")))

    def test_existing_dir_skipped(self):
        d = self.link(".claude/skills/alpha")
        os.makedirs(d)
        open(os.path.join(d, "keep"), "w").close()
        r = self.run_script()
        self.assertEqual(r.returncode, 0)
        self.assertIn("skip", r.stdout)
        self.assertFalse(os.path.islink(d))
        self.assertTrue(os.path.exists(os.path.join(d, "keep")))

    def test_dry_run(self):
        r = self.run_script("--dry-run")
        self.assertEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(self.link(".claude/skills")))
        self.assertFalse(os.path.exists(self.link(".agents")))

    def test_uninstall_only_ours(self):
        self.run_script()
        os.remove(self.link(".claude/skills/beta"))
        os.makedirs(self.link(".claude/skills/beta"))
        other = os.path.join(self.tmp, "other")
        os.makedirs(other)
        os.remove(self.link(".agents/skills/beta"))
        os.symlink(other, self.link(".agents/skills/beta"))
        r = self.run_script("--uninstall")
        self.assertEqual(r.returncode, 0)
        self.assertFalse(os.path.lexists(self.link(".claude/skills/alpha")))
        self.assertFalse(os.path.lexists(self.link(".agents/skills/alpha")))
        self.assertTrue(os.path.isdir(self.link(".claude/skills/beta")))
        self.assertTrue(os.path.islink(self.link(".agents/skills/beta")))


if __name__ == "__main__":
    unittest.main()
