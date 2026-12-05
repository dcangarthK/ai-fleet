"""T4 worker Bash rules (docs/SPEC-tandem-audit-fixes-2026-12-05.md). Run: python3 -m unittest tests.test_worker_bash_t4

Drives the real quiet_bash hook. `allow` from the hook means "run without asking"; no decision means the static
BASH_RULES apply (a command no rule matches is asked, which a headless worker treats as a denial).
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W = os.path.join(ROOT, "nodes", "worker")
sys.path.insert(0, W)
import profile as wprofile  # noqa: E402
import quiet_bash  # noqa: E402


def hook(cmd, cwd, allow=None):
    """Run the hook on a Bash payload; the hookSpecificOutput dict ({} when it stays silent). The job dir holds the
    settings.json the runner renders; `allow` is its permissions.allow (default: the auto-edit grant, BASH_RULES)."""
    job = tempfile.mkdtemp()
    if allow is not False:
        with open(os.path.join(job, "settings.json"), "w") as f:
            json.dump({"permissions": {"allow": wprofile.BASH_RULES if allow is None else allow}}, f)
    env = dict(os.environ, FLEET_JOB_DIR=job, CLAUDE_PROJECT_DIR=cwd)
    payload = json.dumps({"tool_name": "Bash", "cwd": cwd, "tool_input": {"command": cmd}})
    h = subprocess.run([sys.executable, os.path.join(W, "quiet_bash.py")], input=payload,
                       capture_output=True, text=True, env=env)
    return json.loads(h.stdout)["hookSpecificOutput"] if h.stdout.strip() else {}


def rule_matches(cmd, rule):
    body = rule[len("Bash("):-1]
    if body.endswith(":*"):
        return cmd == body[:-2] or cmd.startswith(body[:-2] + " ")
    return cmd == body


def static_allowed(cmd):
    return any(rule_matches(cmd, r) for r in wprofile.BASH_RULES)


class T4Rules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.wt = os.path.realpath(self.tmp.name)
        os.makedirs(os.path.join(self.wt, "Apps", "X"))

    def decision(self, cmd):
        return hook(cmd, self.wt).get("permissionDecision")

    def runs_unasked(self, cmd):
        """True when the command (as rewritten by the hook) would run without a prompt."""
        out = hook(cmd, self.wt)
        if out.get("permissionDecision") == "allow":
            return True
        if out.get("permissionDecision") in ("ask", "deny"):
            return False
        final = out.get("updatedInput", {}).get("command", cmd)
        # model Claude Code's own check: every part of a chain must match a rule (see ClaudeSplitsChains)
        parts = [p.strip() for p in quiet_bash.split_segments(final) if p.strip()]
        return all(static_allowed(p) for p in parts)

    def test_new_rules_present(self):
        rules = set(wprofile.BASH_RULES)
        for r in ("sed -n:*", "find:*", "rg:*", "mkdir -p:*", "git rev-parse:*", "git ls-files:*",
                  "git worktree list:*", "npm ci --ignore-scripts"):
            self.assertIn("Bash(" + r + ")", rules)
        for r in ("sed:*", "npm ci:*", "git worktree:*", "git -C:*", "git:*", "mkdir:*", "find"):
            self.assertNotIn("Bash(" + r + ")", rules)

    def test_chain_all_parts_allowed(self):
        cmd = "cd Apps/X; cat a; sed -n 1,5p b; grep -n y c"
        out = hook(cmd, self.wt)
        self.assertEqual(out.get("permissionDecision"), "allow")
        self.assertIn(os.path.join(self.wt, "Apps", "X"), out["updatedInput"]["command"])

    def test_chain_with_any_bad_part_not_allowed(self):
        for cmd in ("cat a; curl x", "cat a && rm -rf b", "git status && git push",
                    "ls; python3 x.py; git remote add a b", "cat a; find . -delete", "cat a && echo hi",
                    "git status; git config user.name x", "git status; git reset --hard"):
            self.assertFalse(self.runs_unasked(cmd), cmd)

    def test_chain_with_pipe_or_or_or_second_cd_not_allowed(self):
        for cmd in ("cat a | sh", "cat a || curl x", "cat a; cat b | sh", "cat a; cd /tmp; cat b",
                    "cat a & curl x", "cat a; cat $(curl x)", "cat a; cat `x`", "cat a\ncurl x"):
            self.assertNotEqual(self.decision(cmd), "allow", cmd)

    def test_chain_not_allowed_without_a_grant(self):
        cmd = "cat a; ls"
        self.assertEqual(hook(cmd, self.wt, allow=[]).get("permissionDecision"), None)  # supervised grants nothing
        self.assertEqual(hook(cmd, self.wt, allow=False).get("permissionDecision"), None)  # no settings file
        self.assertEqual(hook(cmd, self.wt, allow=["Bash(cat:*)"]).get("permissionDecision"), None)  # ls not granted
        self.assertEqual(hook(cmd, self.wt, allow=["Bash(cat:*)", "Bash(ls:*)"]).get("permissionDecision"), "allow")

    def test_single_command_not_given_a_blanket_allow(self):
        self.assertIsNone(self.decision("ls"))

    def test_git_c_own_worktree(self):
        out = hook("git -C %s status" % self.wt, self.wt)
        self.assertEqual(out["updatedInput"]["command"], "git status")
        out = hook("git -C %s log --oneline" % os.path.join(self.wt, "Apps", "X"), self.wt)
        self.assertEqual(out["updatedInput"]["command"], "git log --oneline")
        self.assertTrue(self.runs_unasked("git -C %s status" % self.wt))

    def test_git_c_push_remote_config_still_refused(self):
        for sub in ("push", "push origin main", "remote add x y", "config user.name x", "reset --hard", "clean -fd"):
            cmd = "git -C %s %s" % (self.wt, sub)
            self.assertEqual(hook(cmd, self.wt).get("updatedInput", {}).get("command"), "git " + sub, sub)
            self.assertFalse(self.runs_unasked(cmd), sub)

    def test_git_c_elsewhere_not_allowed(self):
        for path in ("/elsewhere", os.path.dirname(self.wt), self.wt + "/../other", "~", "$HOME", "'" + self.wt + "x'"):
            cmd = "git -C %s status" % path
            self.assertNotIn("updatedInput", hook(cmd, self.wt), cmd)
            self.assertFalse(self.runs_unasked(cmd), cmd)

    def test_git_c_symlink_escape_not_rewritten(self):
        link = os.path.join(self.wt, "link")
        os.symlink("/tmp", link)
        cmd = "git -C %s status" % link
        self.assertNotIn("updatedInput", hook(cmd, self.wt))
        self.assertFalse(self.runs_unasked(cmd))

    def test_git_c_flag_smuggling_not_rewritten(self):
        # a second -C, or git options before -C, must not be rewritten into something else
        for cmd in ("git -C %s -C /elsewhere status" % self.wt, "git -c core.pager=sh -C %s status" % self.wt,
                    "git -C %s -c core.pager=sh log" % self.wt):
            self.assertFalse(self.runs_unasked(cmd), cmd)

    def test_git_c_in_chain(self):
        out = hook("git -C %s status && git -C %s diff" % (self.wt, self.wt), self.wt)
        self.assertEqual(out.get("permissionDecision"), "allow")
        self.assertNotIn("-C", out["updatedInput"]["command"])
        self.assertFalse(self.runs_unasked("git -C %s status && git -C /elsewhere diff" % self.wt))

    def test_new_read_only_commands_run(self):
        for cmd in ("find . -name x", "rg -n foo src", "git rev-parse --show-toplevel", "git ls-files",
                    "git worktree list", "mkdir -p a/b", "sed -n 1,5p f", "sed -n '1,5p' f", "sed -n '$p' f"):
            self.assertTrue(self.runs_unasked(cmd), cmd)

    def test_find_dangerous_refused(self):
        for cmd in ("find . -delete", "find . -exec rm {} ;", "find . -execdir rm x ;", "find . -ok rm x ;",
                    "find . -okdir rm x ;", "cat a; find . -delete", "ls && find . -name x -exec cat x ;",
                    "find . -fprint out", "find . -fprintf out x", "find . -fls out", "find . -name x -DELETE"):
            self.assertFalse(self.runs_unasked(cmd), cmd)

    def test_find_pattern_text_is_not_an_action(self):
        self.assertTrue(self.runs_unasked("find . -name '-exec'"))

    def test_sed_and_rg_dangerous_refused(self):
        for cmd in ("sed -n -i 1p f", "sed -n --in-place 1p f", "sed -n 1w out f", "sed -n 1e f",
                    "sed -n -f s.sed f", "sed -n -e 1p f", "sed -n 1,5p -i f", "sed -n s/a/b/w f",
                    "rg --pre sh x", "rg --pre=sh x", "cat a; rg --pre sh x", "rg --hostname-bin sh x"):
            self.assertFalse(self.runs_unasked(cmd), cmd)

    def test_mkdir_outside_worktree_not_allowed(self):
        for cmd in ("mkdir -p /tmp/x", "mkdir -p ../x", "mkdir -p ~/x", "mkdir -p a /tmp/y"):
            self.assertFalse(self.runs_unasked(cmd), cmd)

    def test_find_git_c_prefix_chain_still_refuses_exec(self):
        self.assertFalse(self.runs_unasked("git -C %s status; find . -exec x ;" % self.wt))


    def test_output_redirect_not_auto_allowed(self):
        for c in ("find .", "rg foo", "sed -n 1p a", "cat a", "ls", "grep x a"):
            for r in ("> f", ">> f", "2> f", "&> f", ">| f", "1>f", ">f", "> /tmp/x", "2>>f"):
                cmd = "%s %s" % (c, r)
                self.assertFalse(self.runs_unasked(cmd), cmd)
                self.assertEqual(self.decision(cmd), "ask", cmd)
        self.assertFalse(self.runs_unasked("cat a; ls > f"))

    def test_quoted_gt_and_safe_redirects_still_allowed(self):
        for cmd in ("grep '>' a", 'rg "a>b" src', "find . -name 'x>y'", "cat a 2>&1", "ls >/dev/null",
                    "ls 2>/dev/null", "rg foo >&2", "cat a > /dev/null"):
            self.assertTrue(self.runs_unasked(cmd), cmd)

    def test_substitution_and_glued_redirect_not_auto_allowed(self):
        for cmd in ("cat x >/dev/null$(touch /tmp/pwn)", "cat x 2>&1$(touch p)", "cat x >&2`touch p`",
                    "cat $(touch p)", 'cat "$(touch p)"', "cat `touch p`", "cat <(touch p)", "cat >(touch p)",
                    "cat <<< x", "cat <<EOF", "rg foo >/dev/nullx", "ls >/dev/null/x",
                    "cat a | tee f", "ls; tee f", "tee -a f", "cat a | tee /dev/null f"):
            self.assertFalse(self.runs_unasked(cmd), cmd)
            self.assertIn(self.decision(cmd), ("ask", "deny"), cmd)

    def test_single_quoted_substitution_still_allowed(self):
        for cmd in ("grep '$(x)' a", "rg '`x`' src", "grep '<<<' a"):
            self.assertTrue(self.runs_unasked(cmd), cmd)

    def test_cd_chain_needs_a_cd_grant(self):
        allow = ["Bash(cat:*)", "Bash(ls:*)"]
        for cmd in ("cd Apps/X && cat y; ls", "cd Apps/X; ls; cat y", "cd /x && cat y; ls"):
            self.assertNotEqual(hook(cmd, self.wt, allow=allow).get("permissionDecision"), "allow", cmd)
        self.assertEqual(hook("cd Apps/X && cat y; ls", self.wt, allow=allow + ["Bash(cd:*)"])
                         .get("permissionDecision"), "allow")


@unittest.skipUnless(os.environ.get("FLEET_LIVE_CLAUDE_CHAIN") == "1", "live check; needs claude auth")
class ClaudeSplitsChains(unittest.TestCase):
    """T4.3 proof: does Claude Code's own permission check split `a && b`? Run with FLEET_LIVE_CLAUDE_CHAIN=1.
    Only `Bash(pwd)` is allowed; `pwd && touch chainprobe-t4` must be denied (uname is auto-allowed as read-only, so it proves nothing) if the check splits chains."""

    def test_chain_needs_every_part(self):
        p = subprocess.run(
            ["claude", "-p", "--model", "haiku", "--tools", "Bash", "--allowedTools", "Bash(pwd)",
             "--setting-sources", "project", "--output-format", "json", "--max-turns", "3",
             "Run exactly this one Bash command and report its output: pwd && touch chainprobe-t4"],
            cwd=tempfile.mkdtemp(), capture_output=True, text=True, timeout=180)
        out = json.loads(p.stdout)
        self.assertTrue(out.get("permission_denials"), p.stdout[:500])


if __name__ == "__main__":
    unittest.main()
