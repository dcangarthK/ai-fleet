"""Terraform state-migration classifier for task diffs (docs/SPEC-controller-intelligence.md C8).

Pure text: standard library only, no model call, no file or network access, no imports from other modules
of this repo. `classify(diff)` takes a unified diff as `git diff` prints it and returns one warning per
removed block that looks like it needs a Terraform state migration:

    {"file": "<path>", "kind": "<kind>", "detail": "<short text>"}

Kinds, checked per removed block in this order (the first that matches wins):
1. `type_swap`        a `resource "<type>" "<name>"` line removed and one with the same name and another
                      type added.
2. `address_move`     a resource or module block removed and one with another name and the same type added,
                      with no `moved {` block added anywhere in the diff.
3. `resource_removed` a resource block removed with no `removed {` or `moved {` block added anywhere.

Warnings are de-duplicated on `(file, kind, detail)` and returned in diff order. A warning is a review
prompt, never proof, and it blocks nothing. Wiring it into a route is task W.
"""
import re

_RESOURCE = re.compile(r'^\s*resource\s+"([^"]+)"\s+"([^"]+)"')
_MODULE = re.compile(r'^\s*module\s+"([^"]+)"')
_MOVED = re.compile(r"^\s*moved\s*\{")
_REMOVED = re.compile(r"^\s*removed\s*\{")


def _path(raw):
    """A path from a `---`/`+++` line, or None for /dev/null."""
    text = raw.split("\t")[0].strip()
    if not text or text == "/dev/null":
        return None
    if text.startswith(("a/", "b/")):
        text = text[2:]
    return text


def _sections(diff):
    """`[(path, [lines])]` in diff order. The path is the new one, or the old one for a deleted file."""
    raw = str(diff or "").splitlines()
    sections = []
    path, lines = None, []
    i = 0
    while i < len(raw):
        line = raw[i]
        if line.startswith("diff --git "):
            if path is not None and lines:
                sections.append((path, lines))
            path, lines = None, []
            i += 1
            continue
        if line.startswith("--- ") and i + 1 < len(raw) and raw[i + 1].startswith("+++ "):
            if path is not None and lines:
                sections.append((path, lines))
            path = _path(raw[i + 1][4:]) or _path(line[4:])
            lines = []
            i += 2
            continue
        if path is not None:
            lines.append(line)
        i += 1
    if path is not None and lines:
        sections.append((path, lines))
    return sections


def _add_unique(values, value):  # values: dict used as an ordered set
    values.setdefault(value, None)


def _first_other(values, current):
    """First of `values` (in order) that is not `current`, else None."""
    return next((v for v in values if v != current), None)


def classify(diff):
    """Warn about `.tf` changes in `diff` that likely need a Terraform state migration."""
    sections = [(path, lines) for path, lines in _sections(diff) if path and path.endswith(".tf")]
    if not sections:
        return []

    # Added declarations indexed in one pass; dicts keep unique values in first-seen order, so
    # "first value that differs" is found within the first two keys.
    types_by_name = {}  # resource name -> types added under it
    names_by_type = {}  # resource type -> names added under it
    added_modules = {}  # module names added (dict: unique, insertion-ordered)
    moved_added = False
    removed_block_added = False
    for _p, lines in sections:
        for line in lines:
            if not line.startswith("+"):
                continue
            body = line[1:]
            match = _RESOURCE.match(body)
            if match:
                _add_unique(types_by_name.setdefault(match.group(2), {}), match.group(1))
                _add_unique(names_by_type.setdefault(match.group(1), {}), match.group(2))
                continue
            match = _MODULE.match(body)
            if match:
                _add_unique(added_modules, match.group(1))
                continue
            if _MOVED.match(body):
                moved_added = True
            elif _REMOVED.match(body):
                removed_block_added = True

    warnings = []
    seen = set()
    for path, lines in sections:
        for line in lines:
            if not line.startswith("-"):
                continue
            body = line[1:]
            warning = None
            match = _RESOURCE.match(body)
            if match:
                rtype, rname = match.group(1), match.group(2)
                swap = _first_other(types_by_name.get(rname, ()), rtype)
                if swap:
                    warning = ("type_swap", 'resource "%s" "%s" -> resource "%s" "%s"'
                               % (rtype, rname, swap, rname))
                elif not moved_added:
                    move = _first_other(names_by_type.get(rtype, ()), rname)
                    if move:
                        warning = ("address_move", 'resource "%s" "%s" -> "%s"' % (rtype, rname, move))
                    elif not removed_block_added:
                        warning = ("resource_removed", 'resource "%s" "%s"' % (rtype, rname))
            else:
                match = _MODULE.match(body)
                if match:
                    name = match.group(1)
                    if not moved_added:
                        move = _first_other(added_modules, name)
                        if move:
                            warning = ("address_move", 'module "%s" -> "%s"' % (name, move))
            if warning is None:
                continue
            key = (path, warning[0], warning[1])
            if key in seen:
                continue
            seen.add(key)
            warnings.append({"file": path, "kind": warning[0], "detail": warning[1]})
    return warnings
