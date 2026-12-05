#!/usr/bin/env python3
"""PreToolUse hook for Bash (Part H req 5). Standard library only.

Hook mode (no args): reads the hook JSON on stdin. For test commands it answers with
hookSpecificOutput.updatedInput.command rewritten to call this script in wrap mode; any other command
produces no output (exit 0, unchanged).

Also: bare `git log` gets `-n 30`; `git diff` with flags only is run in head mode (first 300 lines, then a
"truncated, full: LOGFILE" line).

Wrap mode: quiet_bash.py --wrap LOGFILE -- COMMAND (or --head LOGFILE -- COMMAND for head mode). Runs COMMAND with bash, saves the full output to
LOGFILE, prints a short summary and exits with the command's exit code (a failure is never hidden).
"""
import json
import os
import re
import shlex
import string
import subprocess
import sys
import tempfile
import time

MAX_LINES = 100
MAX_LINE_CHARS = 500
HEAD_LINES = 300
MAX_TEST_RUNS = 2  # the third run of the same test command is refused
# A test runner at the start of a segment (optionally after VAR=x assignments).
TEST_RE = re.compile(r"^\s*(?:\w+=\S*\s+)*(python3?\s+-m\s+unittest|(?:\./)?scripts/gate\.sh|(?:npx\s+)?vitest)(?=\s|$)")
_private_dir = None


def split_segments(cmd):
    """Split on && || ; | and a lone & (background) outside quotes; `2>&1`, `>&2` and `&>f` stay whole."""
    segs, cur, quote, i = [], [], None, 0
    while i < len(cmd):
        c = cmd[i]
        if quote:
            cur.append(c)
            if c == "\\" and quote == '"' and i + 1 < len(cmd):
                i += 1
                cur.append(cmd[i])
            elif c == quote:
                quote = None
        elif c in "'\"":
            quote = c
            cur.append(c)
        elif c == "\\" and i + 1 < len(cmd):
            cur.append(c)
            i += 1
            cur.append(cmd[i])
        elif c in ";|&":
            nxt = cmd[i + 1] if i + 1 < len(cmd) else ""
            redirect = c == "&" and (nxt == ">" or (i > 0 and cmd[i - 1] in "<>"))  # 2>&1, >&2, &>f
            if not redirect:
                segs.append("".join(cur))
                cur = []
                if i + 1 < len(cmd) and cmd[i + 1] == c:
                    i += 1
            else:
                cur.append(c)
        else:
            cur.append(c)
        i += 1
    segs.append("".join(cur))
    return segs


_WORD_CHARS = frozenset(string.ascii_letters + string.digits + "_./=:,@%+-")


def strict_ok(cmd):
    """Allowlist (G2 round 5). True only when the WHOLE command is: words of [A-Za-z0-9_./=:,@%+-], blanks, the
    separators `&&` `;` `|`, the token `2>&1`, and plain single/double quoted strings with no `$`, backslash,
    backtick or newline inside. Everything else (`$ \\ ` < > ( ) { } * ? ~ ! #`, a lone `&`, `||`, newline,
    non-ASCII) fails, so no parser has to guess what the shell would do with it."""
    if not cmd or not cmd.strip():
        return False
    i, n = 0, len(cmd)
    while i < n:
        c = cmd[i]
        if cmd.startswith("2>&1", i) and (i == 0 or cmd[i - 1] in " \t") and (i + 4 == n or cmd[i + 4] in " \t;|&"):
            i += 4
        elif c in _WORD_CHARS or c in " \t":
            i += 1
        elif c in "'\"":
            j = cmd.find(c, i + 1)
            if j < 0 or any(x in cmd[i + 1:j] for x in "$\\`\n\r"):
                return False
            i = j + 1
        elif cmd.startswith("&&", i):
            i += 2
        elif cmd.startswith("||", i):
            return False
        elif c in ";|":
            i += 1
        else:
            return False
    return True


def is_test_command(cmd):
    return any(TEST_RE.match(seg) for seg in split_segments(cmd or ""))


def git_kind(cmd):
    """'log' for bare `git log`, 'diff' for `git diff` with flags only, else None (whole command only)."""
    try:
        toks = shlex.split(cmd or "")
    except ValueError:
        return None
    if toks == ["git", "log"]:
        return "log"
    if len(toks) >= 2 and toks[:2] == ["git", "diff"] and all(t.startswith("-") for t in toks[2:]) \
            and not any(c in (cmd or "") for c in ";|&<>$`("):
        return "diff"
    return None


_SEG = r"(?:^|[;&|(\n`]|\$\()\s*"
# what may stand before a command word: VAR=x, builtin/command, ! { and shell keywords
_PRE = (r"(?:(?:\w+=\S*|builtin|command|time|exec|nohup|env(?:\s+-\S+)*"
        r"|timeout(?:\s+-\S+(?:\s+[A-Za-z0-9]+)?)*\s+\d[\w.]*"
        r"|then|do|else|elif|if|while|until|!|\{)\s+)*")
_FILE = r"(?:'[^']*'|\"[^\"]*\"|[^\s<>]+)"
_DELIM = _FILE
HEREDOC_RES = (
    re.compile(_SEG + _PRE + r"cat[ \t]*>>?\|?[ \t]*" + _FILE + r"[ \t]*<<"),                  # cat > f <<EOF, cat >| f <<EOF
    re.compile(_SEG + _PRE + r"cat[ \t]*<<-?[ \t]*" + _DELIM + r"[ \t]*>>?\|?[ \t]*[^\s<]"),   # cat <<EOF > f, cat<<EOF>f
    re.compile(_SEG + _PRE + r"tee[ \t]+(?:-\w+[ \t]+)*" + _FILE + r"[ \t]*<<"),                # tee f <<EOF
    re.compile(_SEG + _PRE + r"tee[ \t]*<<-?[ \t]*" + _DELIM + r"[ \t]+(?:-\w+[ \t]+)*[^\s<>]"),  # tee <<EOF f
)
# cd/pushd at the start of a command, also behind the prefixes above
CD_WORD_RE = re.compile(_SEG + _PRE + r"(?:cd|pushd)(?=\s|$)")
# unquoted dir stops at whitespace and shell separators; a quoted dir is taken whole
CD_RE = re.compile(r"^\s*cd\s+('[^']*'|\"[^\"]*\"|[^\s;&|'\"]+)[ \t]*(&&|;)[ \t]*(.+)$", re.S)
CD_UNSAFE = set("~$`*?[\\\n\r{}!<>()")
CD_ASK = {"hookSpecificOutput": {
    "hookEventName": "PreToolUse", "permissionDecision": "ask",
    "permissionDecisionReason": "cd to a directory outside the task worktree (or one that can't be resolved safely)"}}
CD_REST_ASK = {"hookSpecificOutput": {
    "hookEventName": "PreToolUse", "permissionDecision": "ask",
    "permissionDecisionReason": "command after cd uses shell syntax the quiet_bash hook cannot check safely"}}
WRAPPER_ASK = {"hookSpecificOutput": {
    "hookEventName": "PreToolUse", "permissionDecision": "ask",
    "permissionDecisionReason": "quiet_bash.py wrapper call that is not exactly a wrapped test command"}}


def is_heredoc_write(cmd):
    return any(r.search(cmd or "") for r in HEREDOC_RES)


def worktree_root(payload):
    return os.path.realpath(os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd") or os.getcwd())


def cd_decision(cmd, payload):
    """G2: how to treat `cd`. Returns (action, target, sep, rest). (None,)*4 when the command has no cd;
    ("rewrite", abs_dir, sep, rest) for a single leading `cd <dir> &&|;` whose dir is an existing directory that
    resolves (symlinks included) inside the worktree; ("ask", ...) for any other cd (outside the tree, unresolvable,
    not a directory, several cds, not leading, keyword/env-prefixed), because Bash(cd:*) would otherwise auto-run it.
    The cd is always kept, as an absolute path: the shell's own cwd may differ from the payload's."""
    n = len(CD_WORD_RE.findall(cmd or ""))
    if n == 0:
        return None, None, None, None
    ask = ("ask", None, None, None)
    if n != 1:
        return ask
    m = CD_RE.match(cmd)
    if not m:
        return ask
    raw = m.group(1)
    if raw[0] in "'\"":
        raw = raw[1:-1]
    if not raw or raw.startswith("-") or any(c in CD_UNSAFE for c in raw):
        return ask
    cwd = os.path.realpath(payload.get("cwd") or os.getcwd())
    root = worktree_root(payload)
    target = os.path.realpath(os.path.join(cwd, raw))
    if target != root and not target.startswith(root + os.sep):
        return ask
    if not os.path.isdir(target):
        return ask
    return "rewrite", target, m.group(2), m.group(3).strip()


# T4 (docs/SPEC-tandem-audit-fixes-2026-12-05.md): the new read-only rules are broad prefixes, so this hook refuses
# the flags that would make them write or run something.
FIND_ACTIONS = frozenset(("-exec", "-execdir", "-ok", "-okdir", "-delete", "-fprint", "-fprint0", "-fprintf", "-fls"))
FIND_VALUE_FLAGS = frozenset(("-name", "-iname", "-path", "-ipath", "-wholename", "-iwholename", "-regex", "-iregex",
                              "-lname", "-ilname", "-newer", "-type", "-xtype", "-perm", "-user", "-group", "-size",
                              "-mtime", "-atime", "-ctime", "-mmin", "-amin", "-cmin", "-maxdepth", "-mindepth"))
SED_PRINT_RE = re.compile(r"^(\d+|\$)(,(\d+|\$))?p$")
RG_EXEC_FLAGS = ("--pre", "--hostname-bin", "-z", "--search-zip")
SEGMENT_SEPS = re.compile(r"[;&|]")


def deny(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def _segment_tokens(seg):
    """Command words of one segment: shlex words, with leading VAR=x and `env` dropped. None if it cannot be parsed."""
    try:
        toks = shlex.split(seg)
    except ValueError:
        return None
    while toks and re.match(r"^\w+=", toks[0]):
        toks.pop(0)
    return toks


def find_refusal(cmd):
    """A reason string when a `find`, `sed -n`, `rg` or `mkdir` segment of cmd has a flag that writes or runs
    something; else None. Looked at every segment of a chain, so `ls; find . -delete` is caught."""
    for seg in split_segments(cmd or ""):
        toks = _segment_tokens(seg)
        if toks is None:
            if re.match(r"^\s*(?:\w+=\S*\s+)*(find|sed|rg)(?=\s)", seg):
                return "%s command the quiet_bash hook cannot parse" % seg.split()[0]
            continue
        if not toks:
            continue
        head = toks[0]
        if head == "find":
            skip = False
            for t in toks[1:]:
                if skip:
                    skip = False
                elif t.lower() in FIND_ACTIONS:
                    return "find %s is not allowed (it writes or runs commands)" % t
                elif t.lower() in FIND_VALUE_FLAGS:
                    skip = True
        elif head == "sed" and len(toks) > 1 and toks[1] == "-n":
            if len(toks) < 3 or not SED_PRINT_RE.match(toks[2]) or any(t.startswith("-") for t in toks[3:]):
                return "only `sed -n <N>p` or `sed -n <N>,<M>p` is allowed (no -i, -e, -f, w or e commands)"
        elif head == "rg":
            if any(t == f or t.startswith(f + "=") for t in toks[1:] for f in RG_EXEC_FLAGS):
                return "rg --pre, --hostname-bin and -z/--search-zip run external programs"
    return None


_SAFE_REDIRECT_RE = re.compile(r"(?<![\w>&])(?:(?:[12&]?>>?|>\|)[ \t]*/dev/null|[12]?>&[12])(?=[ \t;|&]|$)")
REDIRECT_ASK = {"hookSpecificOutput": {
    "hookEventName": "PreToolUse", "permissionDecision": "ask",
    "permissionDecisionReason": "output redirection to a file, tee, or command/process substitution or here-string; only 2>&1, >&2 and >/dev/null run unasked"}}


def _unquoted(cmd):
    """cmd with the inside of quotes (and backslash-escaped chars) replaced by `_`, so `>` in quotes is not seen."""
    out, quote, i = [], None, 0
    while i < len(cmd):
        c = cmd[i]
        if quote:
            if c == "\\" and quote == '"' and i + 1 < len(cmd):
                out.append("__")
                i += 2
                continue
            out.append(c if c == quote else "_")
            if c == quote:
                quote = None
        elif c in "'\"":
            quote = c
            out.append(c)
        elif c == "\\" and i + 1 < len(cmd):
            out.append("__")
            i += 2
            continue
        else:
            out.append(c)
        i += 1
    return "".join(out)


def file_redirect(cmd):
    """True when cmd has an unquoted output redirect other than 2>&1, >&2, >/dev/null or 2>/dev/null (security fix
    for T4: the broad Bash(find:*)/Bash(rg:*)/... prefix rules would otherwise let `find . > ~/x` write anywhere)."""
    return ">" in _SAFE_REDIRECT_RE.sub(" ", _unquoted(cmd or ""))


def _outside_single_quotes(cmd):
    """cmd with single-quoted text blanked; double quotes are kept because the shell still expands $( and ` there."""
    out, quote = [], None
    for c in cmd:
        if quote:
            out.append(c if c == quote else "_")
            if c == quote:
                quote = None
        elif c == "'":
            quote = c
            out.append(c)
        else:
            out.append(c)
    return "".join(out)


SHELL_EXPANSIONS = ("$(", "`", "<(", ">(", "<<")


def shell_expansion(cmd):
    """True when cmd has, outside single quotes, command/process substitution or a here-string/here-doc (Codex
    re-review: `cat x >/dev/null$(touch p)` ran unasked under Bash(cat:*))."""
    s = _outside_single_quotes(cmd or "")
    return any(x in s for x in SHELL_EXPANSIONS)


def tee_writes(cmd):
    """True when a `tee` segment names any target other than /dev/null (tee is a writer)."""
    for seg in split_segments(cmd or ""):
        toks = _segment_tokens(seg)
        if toks is None:
            if re.search(r"(^|\s)tee(\s|$)", seg):
                return True
            continue
        if toks and toks[0] == "tee" and any(t != "/dev/null" for t in toks[1:] if not t.startswith("-")):
            return True
        if toks and toks[0] == "tee" and len(toks) == 1:
            continue
    return False


def mkdir_outside(cmd, base, root):
    """True when a `mkdir` segment names a directory that resolves outside the worktree root (or can't be judged)."""
    for seg in split_segments(cmd or ""):
        toks = _segment_tokens(seg)
        if not toks or toks[0] != "mkdir":
            continue
        for t in toks[1:]:
            if t.startswith("-"):
                continue
            if any(c in CD_UNSAFE for c in t):
                return True
            target = os.path.realpath(os.path.join(base, t))
            if target != root and not target.startswith(root + os.sep):
                return True
    return False


GIT_C_RE = re.compile(r"(^|[;&]\s*)git\s+-C\s+('[^']*'|\"[^\"]*\"|[^\s;&|'\"]+)\s+(?=[^\s-]|$)")


def rewrite_git_c(cmd, base, root):
    """`git -C <path> <rest>` becomes `git <rest>` when <path> resolves (symlinks included) to the worktree root or a
    folder inside it. Any other path, and any `-C` not directly after `git`, is left as it is. The static rules then
    judge `git <rest>`, so push, remote and config stay refused. Only for commands strict_ok accepts."""
    if "-C" not in (cmd or "") or not strict_ok(cmd):
        return cmd

    def sub(m):
        raw = m.group(2)
        if raw[0] in "'\"":
            raw = raw[1:-1]
        if not raw or raw.startswith("-") or any(c in CD_UNSAFE for c in raw):
            return m.group(0)
        target = os.path.realpath(os.path.join(base, raw))
        if target != root and not target.startswith(root + os.sep):
            return m.group(0)
        return m.group(1) + "git "
    return GIT_C_RE.sub(sub, cmd)


def granted_rules():
    """The Bash rules this job was actually granted: permissions.allow of the settings file the runner rendered into
    the job dir (so supervised mode, which grants nothing, and a policy that narrows the rules are both respected).
    Empty when the file is missing or unreadable: no chain is ever auto-allowed on a guess."""
    d = os.environ.get("FLEET_JOB_DIR")
    if not d:
        return []
    try:
        with open(os.path.join(d, "settings.json"), encoding="utf-8") as f:
            allow = json.load(f)["permissions"]["allow"]
        return [r for r in allow if isinstance(r, str) and r.startswith("Bash(") and r.endswith(")")]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def rule_allows(part, rules):
    for r in rules:
        body = r[5:-1]
        if body.endswith(":*"):
            prefix = body[:-2]
            if part == prefix or part.startswith(prefix + " "):
                return True
        elif part == body:
            return True
    return False


def chain_allowed(body, rules):
    """True for a chain of two or more parts joined only by `;` or `&&`, where every part matches a granted rule.
    Needs strict_ok (no pipes, `||`, `&`, substitution, redirects, newlines). One unmatched part leaves the whole
    chain to the normal permission check."""
    if not rules or not strict_ok(body) or "|" in body:
        return False
    parts = [p.strip() for p in split_segments(body)]
    parts = [p for p in parts if p]
    if len(parts) < 2:
        return False
    return all(rule_allows(re.sub(r"\s+2>&1$", "", p), rules) for p in parts)


def job_dir():
    global _private_dir
    d = os.environ.get("FLEET_JOB_DIR")
    if d:
        os.makedirs(d, exist_ok=True)
        return d
    if _private_dir is None:
        _private_dir = tempfile.mkdtemp(prefix="fleet-quiet-bash-")
    return _private_dir


def test_key(cmd):
    """What makes two test commands "the same" (Part H 3.6): the test-runner segments only, so a `cd x &&` prefix
    or other commands around them don't matter; `python` is `python3`; flags (-v, -q ...) are dropped; file
    arguments are sorted. Falls back to the whitespace-normalised command when no segment parses."""
    keys = []
    for seg in split_segments(cmd or ""):
        if not TEST_RE.match(seg):
            continue
        try:
            toks = shlex.split(seg)
        except ValueError:
            toks = seg.split()
        while toks and re.match(r"^\w+=", toks[0]):
            toks.pop(0)
        if toks and toks[0] == "npx":
            toks.pop(0)
        if toks and toks[0] == "python":
            toks[0] = "python3"
        if toks and toks[0].startswith("./"):
            toks[0] = toks[0][2:]
        head, args, i = toks[:1], [], 1
        while i < len(toks):
            tok = toks[i]
            if tok == "-m" and i + 1 < len(toks):
                head += [tok, toks[i + 1]]
                i += 1
            elif not tok.startswith("-"):
                args.append(tok)
            i += 1
        keys.append(" ".join(head + sorted(args)))
    return " && ".join(sorted(keys)) if keys else " ".join((cmd or "").split())


def repeat_count(cmd):
    """How many times this exact test command has been asked for in this job, this one included (Part H 3.6).
    Counted in test-runs.json in the job dir; whitespace differences don't make a new command. A counter that
    can't be read or written counts as a first run: it must never block work by mistake."""
    key = test_key(cmd)
    path = os.path.join(job_dir(), "test-runs.json")
    try:
        with open(path, encoding="utf-8") as f:
            counts = json.load(f)
        if not isinstance(counts, dict):
            counts = {}
    except (OSError, ValueError):
        counts = {}
    counts[key] = counts.get(key, 0) + 1
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(counts, f)
    except OSError:
        return 1
    return counts[key]


def new_log_path():
    return os.path.join(job_dir(), "test-%d-%d.log" % (int(time.time() * 1000), os.getpid()))


def rewrite_command(cmd, log, mode="--wrap"):
    return "python3 %s %s %s -- %s" % (
        shlex.quote(os.path.abspath(__file__)), mode, shlex.quote(log), shlex.quote(cmd))


def summarize(text, rc, log):
    """Short view of a test run's output. The exit code is always on the first line."""
    lines = text.splitlines()
    out = []
    ran = next((l.strip() for l in lines if re.match(r"Ran \d+ tests? in ", l)), "")
    verdict = next((l.strip() for l in reversed(lines) if re.match(r"(OK|FAILED)\b", l)), "")
    # unittest failure blocks: "FAIL: name" / "ERROR: name"; first error = last line of the block
    blocks, cur = [], None
    for l in lines:
        m = re.match(r"(FAIL|ERROR): (.+)", l)
        if m:
            cur = [m.group(1) + ": " + m.group(2), []]
            blocks.append(cur)
        elif re.match(r"(={20,}|Ran \d+ tests? in )", l):
            cur = None
        elif cur is not None and l.strip() and not l.startswith("-" * 20):
            cur[1].append(l.strip())
    if rc == 0:
        counts = ran or verdict or "no test summary parsed"
        return "exit=0 ok: %s; full output: %s" % (counts, log)
    head = "exit=%d FAILED" % rc
    if ran or verdict:
        head += ": %s %s" % (ran, verdict)
    out.append(head.strip())
    if blocks:
        for name, body in blocks:
            out.append(name)
            if body:
                out.append("  " + body[-1])
    else:
        # vitest, gate.sh or unparsed: lines that look like failures, else the tail
        pat = re.compile(r"(FAIL|Error|error|failed|Tests\s+\d)")
        hits = [l for l in lines if pat.search(l)]
        out.extend(hits if hits else lines[-30:])
    out = [l if len(l) <= MAX_LINE_CHARS else l[:MAX_LINE_CHARS] + "...[cut]" for l in out[:MAX_LINES - 1]]
    out.append("full output: %s" % log)
    return "\n".join(out)


def run_wrapped(log, cmd):
    p = subprocess.run(["bash", "-c", cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    text = p.stdout.decode("utf-8", "replace")
    try:
        with open(log, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        sys.stdout.write(text)  # cannot keep a log: show everything rather than hide it
        return p.returncode
    print(summarize(text, p.returncode, log))
    return p.returncode


def run_head(log, cmd):
    p = subprocess.run(["bash", "-c", cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    text = p.stdout.decode("utf-8", "replace")
    lines = text.splitlines()
    if len(lines) <= HEAD_LINES:
        sys.stdout.write(text)
        return p.returncode
    try:
        with open(log, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError:
        sys.stdout.write(text)
        return p.returncode
    print("\n".join(lines[:HEAD_LINES]))
    print("truncated, full: %s" % log)
    return p.returncode


def deny_repeat():
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": "the gate will run this (this exact test command already ran %d times; "
                                    "the runner runs the gate once after you finish)" % MAX_TEST_RUNS}}


def log_in_job_dir(log):
    """The wrapper writes LOGFILE, so it must be an absolute path that resolves under the job dir."""
    if not os.path.isabs(log):
        return False
    root = os.path.realpath(job_dir())
    return os.path.realpath(log).startswith(root + os.sep)


def wrapper_state(cmd):
    """None when cmd is not a call of a quiet_bash.py wrapper; ("ok", inner) when it is exactly what rewrite_command()
    produces (this script, one simple command, tokens quoted as shlex.quote would) AND the inner command is a pure
    test command (--wrap) or a flags-only `git diff` (--head); ("bad", None) for any other wrapper-shaped call, which
    must not be exempt from the checks (it would run anything under Bash(python3:*))."""
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return None
    if len(toks) < 3 or toks[0] != "python3" or os.path.basename(toks[1]) != "quiet_bash.py" \
            or toks[2] not in ("--wrap", "--head"):
        return None
    bad = ("bad", None)
    if len(toks) < 6 or toks[1] != os.path.abspath(__file__) or toks[4] != "--":
        return bad
    if not log_in_job_dir(toks[3]):
        return bad
    if " ".join(shlex.quote(t) for t in toks) != cmd.strip():
        return bad
    inner = " ".join(toks[5:])
    if toks[2] == "--wrap":
        good = is_test_command(inner) and can_wrap(inner)
    else:
        good = git_kind(inner) == "diff"
    return ("ok", inner) if good else bad


def can_wrap(cmd):
    """True when every segment of cmd is a test runner (and nothing can hide a command from the permission check),
    so running the whole thing under the wrapper cannot smuggle another command in under the python3 rule."""
    if not strict_ok(cmd):
        return False
    return all(TEST_RE.match(seg) for seg in split_segments(cmd))


def hook_output(payload):
    """The hook's JSON reply, or None to leave the command unchanged."""
    if payload.get("tool_name") != "Bash":
        return None
    ti = payload.get("tool_input") or {}
    cmd = ti.get("command") or ""
    wstate = wrapper_state(cmd)
    if wstate and wstate[0] == "ok":
        # The model called the wrapper itself. The hook doesn't rewrite it, but the test command inside still counts.
        if is_test_command(wstate[1]) and repeat_count(wstate[1]) > MAX_TEST_RUNS:
            return deny_repeat()
        return None
    if is_heredoc_write(cmd):
        # A denial message, not a stop: the model gets the reason and retries with Write in the same run.
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "use the Write/Edit tool, not a heredoc"}}
    refusal = find_refusal(cmd)
    if refusal:
        return deny(refusal)
    if file_redirect(cmd) or shell_expansion(cmd) or tee_writes(cmd):
        return REDIRECT_ASK
    action, target, sep, rest = cd_decision(cmd, payload)
    if action == "ask":
        return CD_ASK
    prefix, body = "", cmd
    root = worktree_root(payload)
    base = os.path.realpath(payload.get("cwd") or os.getcwd())
    if action == "rewrite":
        if not strict_ok(rest):
            return CD_REST_ASK
        if os.path.realpath(target) == worktree_root(payload):
            prefix, body = "", rest  # spec G2.1: cd to the root itself is a no-op
        else:
            prefix, body = "cd %s %s " % (shlex.quote(target), sep), rest
        base = target
        wstate = wrapper_state(body)
    if mkdir_outside(body, base, root):
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "ask",
            "permissionDecisionReason": "mkdir outside the task worktree (or a path the hook cannot judge)"}}
    body = rewrite_git_c(body, base, root)
    if wstate and wstate[0] == "bad":
        return WRAPPER_ASK
    new = dict(ti)
    gk = git_kind(body)
    if gk == "log":
        new["command"] = prefix + "git log -n 30"
    elif gk == "diff":
        new["command"] = prefix + rewrite_command(body, new_log_path(), "--head")
    elif wstate:  # a valid wrapper call behind an in-tree cd
        if is_test_command(wstate[1]) and repeat_count(wstate[1]) > MAX_TEST_RUNS:
            return deny_repeat()
        new["command"] = prefix + body
    elif is_test_command(body):
        if repeat_count(body) > MAX_TEST_RUNS:
            return deny_repeat()
        new["command"] = prefix + (rewrite_command(body, new_log_path()) if can_wrap(body) else body)
    else:
        new["command"] = prefix + body
    if new["command"] == cmd and action != "rewrite" and not chain_allowed(body, granted_rules()):
        return None
    out = {"hookEventName": "PreToolUse", "updatedInput": new}
    # T4.3: a `;`/`&&` chain whose every part matches a granted rule runs unasked. Otherwise no permissionDecision,
    # so the normal permission rules still apply (Claude Code checks each part of a chain itself).
    # The kept leading cd must itself be granted, or the hook would approve a cd the policy never allowed.
    if chain_allowed(body, granted_rules()) and (not prefix or rule_allows("cd " + shlex.quote(target),
                                                                           granted_rules())):
        out["permissionDecision"] = "allow"
        out["permissionDecisionReason"] = "every part of the chain matches a granted Bash rule"
    return {"hookSpecificOutput": out}


def main(argv):
    if len(argv) >= 4 and argv[1] == "--wrap" and argv[3] == "--":
        return run_wrapped(argv[2], " ".join(argv[4:]))
    if len(argv) >= 4 and argv[1] == "--head" and argv[3] == "--":
        return run_head(argv[2], " ".join(argv[4:]))
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0  # never block the tool on a bad hook input
    out = hook_output(payload)
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
