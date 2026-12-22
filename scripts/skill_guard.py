#!/usr/bin/env python3
"""skill_guard.py - deterministic, zero-LLM linter for a folder of agent skills.

What it does: scans one or more skill roots (a root is a folder whose sub-folders each hold a
`SKILL.md`, for example `~/.claude/skills`, `~/.agents/skills`, `.claude/skills` or a plugin's
`skills/` directory) and reports the defects that make an agent silently ignore or mis-load a skill:

  frontmatter.*  broken YAML header of SKILL.md (missing `---`, duplicate keys, invalid YAML,
                 missing or mismatching `name`, missing / too short / too long `description`)
  name.invalid   folder name that is not a lowercase slug
  collision.*    two skills that resolve to one name, or `local-x` shadowing `x`
  conflict.copy  file-sync conflict copies inside the shelf
  secret.literal API keys, tokens and private key blocks (cheap regex prefilter)
  rename.*       `_renames.json` registry: an old name kept as a stub must stay a stub

Why: these defects do not raise an error anywhere. The agent just loads the wrong text or no skill.

Inputs: root paths on the command line (default: the common agent skill folders that exist).
Outputs: a text or JSON report on stdout. Exit 0 = clean, 1 = findings, 2 = usage error.
`--hook` is the fast mode for a session-start hook: it caches clean headers by mtime, skips the
secret scan, prints findings to stdout and always exits 0.

Does NOT: call a model, touch the network, modify or delete any skill file, or replace a real
secret scanner. It works without PyYAML (a small standard-library parser handles simple headers)
and uses PyYAML for a stricter check when it is importable.
"""
import argparse
import fnmatch
import json
import os
import re
import sys
from pathlib import Path

VERSION = "0.1.1"

# Defaults for the description length gate. 1024 is the upper bound of the open Agent Skills
# format; 20 is our own floor: a shorter description cannot tell an agent when to use the skill.
DEFAULT_MIN_DESCRIPTION = 20
DEFAULT_MAX_DESCRIPTION = 1024
# Folder names: lowercase letters, digits and hyphens, at most 64 characters.
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
MAX_NAME_LENGTH = 64
# A skill named `<prefix>x` shadows the skill `x` (machine-local override next to a shared one).
DEFAULT_SHADOW_PREFIX = "local-"
# A rename stub is tiny: at most this many non-whitespace characters after the header.
STUB_MAX_BODY_CHARS = 400
RENAMES_FILE = "_renames.json"
# File names that file-sync tools and merge tools leave behind (matched case-insensitively).
CONFLICT_PATTERNS = ("*.sync-conflict-*", "*(*conflicted copy*", "*.orig")
# Folders never descended into by the conflict and secret scans.
PRUNE_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv"}
# Secret scan skips files larger than this (bytes): they are assets, not instructions.
SECRET_MAX_FILE_BYTES = 1024 * 1024
# A line carrying this marker is skipped by the secret scan (documented false-positive escape).
SECRET_ALLOW_MARKER = "skill-guard: allow-secret"
# Cheap prefilter, not a replacement for a real secret scanner. Each entry: (regex, label).
SECRET_PATTERNS = [
    (re.compile(r"(?i)(api[_-]?key|secret|token|password|passwd)\s*[:=]\s*['\"]?[A-Za-z0-9/\+_\-]{16,}"),
     "key/secret literal"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AWS access key"),
    (re.compile(r"sk-[A-Za-z0-9]{20,}"), "sk- style API key"),
    (re.compile(r"xox[baprs]-[0-9A-Za-z-]{10,}"), "Slack token"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), "GitHub token"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "private key block"),
]

# Every rule id the tool can emit, with a one-line meaning (printed by --list-rules).
RULES = {
    "frontmatter.unreadable": "SKILL.md cannot be read as UTF-8",
    "frontmatter.missing-open": "SKILL.md does not start with a `---` line",
    "frontmatter.missing-close": "the header has no closing `---` line",
    "frontmatter.duplicate-key": "a key appears twice in one mapping of the header",
    "frontmatter.invalid-yaml": "the header is not a valid, non-empty YAML mapping",
    "frontmatter.missing-name": "the header has no string `name`",
    "frontmatter.name-mismatch": "`name` differs from the folder name",
    "frontmatter.missing-description": "the header has no string `description`",
    "frontmatter.description-short": "`description` is shorter than --min-description",
    "frontmatter.description-long": "`description` is longer than --max-description",
    "name.invalid": "folder name is not a lowercase slug of at most 64 characters",
    "collision.duplicate": "two different skill folders resolve to the same skill name",
    "collision.shadow": "`<prefix>x` and `x` both exist, one hides the other",
    "root.unreadable": "a skill folder cannot be listed, so its skills were not checked",
    "conflict.copy": "a file-sync conflict copy or `.orig` file sits in the shelf",
    "secret.literal": "a line looks like an API key, token or private key",
    "rename.registry-invalid": "`_renames.json` is not a JSON object with a `renames` mapping",
    "rename.missing-target": "a registered new name has no SKILL.md",
    "rename.stub-refilled": "a registered old name is a full skill again instead of a stub",
}

FM_KEY_RE = re.compile(r"""^["']?([A-Za-z0-9_.-]+)["']?[ \t]*:(?:[ \t]+(.*)|[ \t]*)$""")
FM_INLINE_COMMENT_RE = re.compile(r"(?:^|[ \t]+)#.*$")
FM_UNQUOTED_COLON_RE = re.compile(r":(?:[ \t]|$)")
FM_ANCHOR_PREFIX_RE = re.compile(r"^[&*][A-Za-z0-9_-]+[ \t]+")
FM_NON_STRING_RE = re.compile(r"^(?:[-+]?\d+(?:\.\d*)?|true|false|null|~|yes|no|on|off)$", re.IGNORECASE)
# Escapes that YAML allows after a backslash inside a double-quoted scalar.
FM_VALID_ESCAPES = set('0abtnvfre "/\\N_LPxuU\t')


class Skill(object):
    """One skill folder found in a root.

    Attributes: `root` (Path given by the user), `name` (folder name), `path` (the skill folder),
    `skill_md` (its SKILL.md), `real` (resolved path, used to tell a symlink from a real second copy).
    """

    def __init__(self, root, path):
        self.root = root
        self.path = path
        self.name = path.name
        self.skill_md = path / "SKILL.md"
        self.real = os.path.realpath(str(path))


def make_finding(rule, message, root, path=None, skill=None, line=None):
    """Build one finding record (a plain dict, so it can go straight into the JSON report).

    `rule` is an id from RULES; `code` is its family in upper case (FRONTMATTER, COLLISION, ...).
    `path` is the file or folder the finding is about, `line` a 1-based line number or None.
    """
    return {
        "rule": rule,
        "code": rule.split(".", 1)[0].upper(),
        "root": str(root),
        "skill": skill,
        "path": str(path) if path is not None else None,
        "line": line,
        "message": message,
    }


def default_roots(home=None, cwd=None):
    """Return the common agent skill folders that exist, user-level first, then project-level.

    `home` and `cwd` are injectable for tests. Nothing is created; missing folders are left out.
    """
    home = Path(home) if home is not None else Path(os.path.expanduser("~"))
    cwd = Path(cwd) if cwd is not None else Path.cwd()
    candidates = [
        home / ".claude" / "skills",
        home / ".agents" / "skills",
        home / ".codex" / "skills",
        cwd / ".claude" / "skills",
        cwd / ".agents" / "skills",
    ]
    return [p for p in candidates if p.is_dir()]


def dedupe_roots(roots):
    """Drop roots that resolve to an already listed folder (for example a symlinked shelf).

    Without this a shelf that is linked into two agent homes would report every skill as a
    collision with itself. Order of first appearance is kept.
    """
    seen = set()
    out = []
    for root in roots:
        real = os.path.realpath(str(root))
        if real not in seen:
            seen.add(real)
            out.append(Path(root))
    return out


def discover_skills(root):
    """List the skills of one root, sorted by folder name.

    A skill is a direct sub-folder that contains a `SKILL.md` file. If the root itself contains
    `SKILL.md`, the root is treated as one single skill (handy for linting one folder).
    Folders without `SKILL.md` are ignored: they are not skills for any agent either.
    """
    root = Path(root)
    if (root / "SKILL.md").is_file():
        return [Skill(root, root)]
    skills = []
    try:
        children = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        return []
    for child in children:
        if child.is_dir() and (child / "SKILL.md").is_file():
            skills.append(Skill(root, child))
    return skills


# --------------------------------------------------------------------------------------------
# Frontmatter
# --------------------------------------------------------------------------------------------

def load_yaml_module():
    """Return the PyYAML module, or None when it is absent or switched off.

    The import happens on every call on purpose: tests and users can hide PyYAML (set the
    environment variable SKILL_GUARD_NO_YAML=1, or block the import) and get the fallback parser.
    """
    if os.environ.get("SKILL_GUARD_NO_YAML"):
        return None
    try:
        import yaml  # type: ignore
    except ImportError:
        return None
    return yaml


def read_frontmatter_head(path):
    """Read SKILL.md only up to the closing `---` line and return that text.

    Reads line by line as UTF-8 (a leading BOM is dropped), so a long skill body costs nothing.
    Raises OSError or UnicodeDecodeError; the caller turns those into a finding.
    """
    lines = []
    with Path(path).open("r", encoding="utf-8-sig") as fh:
        first = fh.readline()
        if not first:
            return ""
        lines.append(first)
        if first.rstrip("\r\n \t") != "---":
            return first
        for line in fh:
            lines.append(line)
            if line.rstrip("\r\n \t") == "---":
                break
    return "".join(lines)


def extract_frontmatter(text):
    """Split the header lines out of SKILL.md text.

    Returns `(lines, None)` with the lines between the opening and the first closing `---`,
    or `(None, (rule, message))` when a delimiter is missing. Delimiters must start at column 0.
    """
    lines = text.splitlines()
    if not lines or lines[0].rstrip(" \t") != "---":
        return None, ("frontmatter.missing-open", "no opening `---` line: the header is not recognized")
    for idx in range(1, len(lines)):
        if lines[idx].rstrip(" \t") == "---":
            return lines[1:idx], None
    return None, ("frontmatter.missing-close", "no closing `---` line: the whole file reads as header")


def scan_top_level_duplicates(fm_lines):
    """Find keys that repeat at column 0 of the header. Works with and without PyYAML.

    Returns `(problems, dup_keys)`: problems are `(rule, message, line)` tuples naming both file
    lines (line 1 is the opening `---`), dup_keys is the set of repeated key names.
    Why a separate pass: a lenient YAML loader keeps the last value and says nothing, while a
    strict one refuses the whole file, so the same skill loads in one agent and vanishes in another.
    """
    problems = []
    seen = {}
    dup_keys = set()
    for lineno, line in enumerate(fm_lines, start=2):
        if not line.strip() or line[0] in " \t#":
            continue
        match = FM_KEY_RE.match(line)
        if not match:
            continue
        key = match.group(1)
        if key in seen:
            dup_keys.add(key)
            problems.append(("frontmatter.duplicate-key",
                             "duplicate key '%s' (lines %d and %d)" % (key, seen[key], lineno), lineno))
        else:
            seen[key] = lineno
    return problems, dup_keys


def make_unique_key_loader(yaml_mod):
    """Build a PyYAML safe loader that raises on a repeated mapping key at any nesting level.

    Stock `yaml.safe_load` silently overwrites duplicates; stricter parsers used by other agents
    reject them. The C loader is used when PyYAML was built with it.
    """
    base_loader = getattr(yaml_mod, "CSafeLoader", yaml_mod.SafeLoader)

    class UniqueKeyLoader(base_loader):
        """Safe loader whose mappings refuse duplicate keys."""

    def construct_mapping(loader, node, deep=False):
        """Build a dict from a mapping node; raise ConstructorError on the first repeated key."""
        mapping = {}
        for key_node, value_node in node.value:
            key = loader.construct_object(key_node, deep=deep)
            if key in mapping:
                raise yaml_mod.constructor.ConstructorError(
                    "while constructing a mapping", node.start_mark,
                    "found duplicate key (%r)" % (key,), key_node.start_mark)
            mapping[key] = loader.construct_object(value_node, deep=deep)
        return mapping

    UniqueKeyLoader.add_constructor(yaml_mod.resolver.BaseResolver.DEFAULT_MAPPING_TAG, construct_mapping)
    return UniqueKeyLoader


def _parse_double_quoted(body, lineno, problems):
    """Decode the inside of a double-quoted scalar; report an escape YAML does not know."""
    out = []
    idx = 0
    while idx < len(body):
        char = body[idx]
        if char == "\\" and idx + 1 < len(body):
            nxt = body[idx + 1]
            if nxt not in FM_VALID_ESCAPES:
                problems.append(("frontmatter.invalid-yaml",
                                 "unknown escape '\\%s' in a double-quoted value (line %d)" % (nxt, lineno), lineno))
            out.append({"n": "\n", "t": "\t", '"': '"', "\\": "\\", "/": "/"}.get(nxt, nxt))
            idx += 2
            continue
        out.append(char)
        idx += 1
    return "".join(out)


def _text_after_flow(text):
    """True when text follows the bracket that closes a flow value, as in `[file] [mode]`.

    Strict YAML rejects such a line. Quoted parts are dropped first, so brackets inside them do not
    count; a trailing ` # comment` is allowed. Input: the value with balanced brackets.
    updated: 2026-12-22
    """
    bare = re.sub(r"\"[^\"]*\"|'[^']*'", "", text)
    depth = 0
    for pos, char in enumerate(bare):
        depth += (char in "[{") - (char in "]}")
        if depth == 0:
            tail = bare[pos + 1:]
            return bool(tail.strip()) and not re.match(r"\s+#", tail)
    return False


def _find_closing_quote(text, quote):
    """Index of the closing quote in `text` (which starts right after the opening one), or -1.

    Double quotes honour backslash escapes; single quotes honour the doubled `''` escape.
    """
    idx = 0
    while idx < len(text):
        char = text[idx]
        if quote == '"' and char == "\\":
            idx += 2
            continue
        if char == quote:
            if quote == "'" and text[idx + 1:idx + 2] == "'":
                idx += 2
                continue
            return idx
        idx += 1
    return -1


def fallback_parse(fm_lines):
    """Standard-library parser for simple skill headers, used when PyYAML is not importable.

    Returns `(data, problems)`. `data` maps each top-level key to a str (scalar), None (empty or
    a nested mapping) or a list (flow collection / non-string scalar, only its type matters).
    `problems` are `(rule, message, line)` tuples for: tab indentation, a top-level line that is
    not `key: value`, an unquoted `: ` inside a plain value, a bad escape or an unclosed quote or
    bracket, duplicate keys inside nested mappings (top-level duplicates are reported by
    scan_top_level_duplicates), and a header without any key.

    Does NOT implement YAML: anchors are only skipped, tags, multi-document streams and complex
    keys are not understood. It covers what skill headers use: scalars, quoted strings, block
    scalars (`|`, `>`), flow lists and maps by indentation.
    """
    problems = []
    data = {}
    # Stack of open mappings: (indent, {key: line}). Level 0 always stays at the bottom.
    stack = [(0, {})]
    idx = 0
    total = len(fm_lines)

    def take_deeper(start, indent):
        """Collect the lines after `start` that are blank or indented deeper than `indent`."""
        taken = []
        pos = start
        while pos < total:
            nxt = fm_lines[pos]
            if nxt.strip() and (len(nxt) - len(nxt.lstrip(" "))) <= indent:
                break
            taken.append((pos + 2, nxt))
            pos += 1
        return taken, pos

    while idx < total:
        raw = fm_lines[idx]
        lineno = idx + 2
        idx += 1
        if not raw.strip():
            continue
        stripped = raw.lstrip(" ")
        if stripped.startswith("\t"):
            problems.append(("frontmatter.invalid-yaml", "tab used for indentation (line %d)" % lineno, lineno))
            continue
        if stripped.startswith("#"):
            continue
        indent = len(raw) - len(stripped)
        in_item = False
        if stripped == "-" or stripped.startswith("- "):
            # Sequence item: its keys form a fresh mapping, so the previous item's keys are closed.
            while stack[-1][0] > indent:
                stack.pop()
            rest = stripped[1:].lstrip(" ")
            if not rest:
                continue
            indent += len(stripped) - len(rest)
            stripped = rest
            stack.append((indent, {}))
            in_item = True
        match = FM_KEY_RE.match(stripped)
        if not match:
            if indent == 0 and not in_item:
                problems.append(("frontmatter.invalid-yaml",
                                 "line %d is not a `key: value` pair" % lineno, lineno))
            continue
        key = match.group(1)
        value = FM_ANCHOR_PREFIX_RE.sub("", (match.group(2) or "").strip())
        while stack[-1][0] > indent:
            stack.pop()
        if stack[-1][0] < indent:
            stack.append((indent, {}))
        level_keys = stack[-1][1]
        if key in level_keys and indent > 0:
            problems.append(("frontmatter.duplicate-key",
                             "duplicate key '%s' in a nested mapping (lines %d and %d)"
                             % (key, level_keys[key], lineno), lineno))
        level_keys.setdefault(key, lineno)
        top_level = indent == 0 and not in_item
        parsed = None

        if value[:1] in ("|", ">"):
            # Block scalar: everything indented deeper belongs to the text, colons included.
            block, idx = take_deeper(idx, indent)
            joiner = "\n" if value[0] == "|" else " "
            parsed = joiner.join(text.strip() for _, text in block if text.strip())
        elif not value or value.startswith("#"):
            parsed = None  # empty value or a nested mapping that follows on deeper lines
            more, after = take_deeper(idx, indent)
            texts = [text.strip() for _, text in more if text.strip() and not text.strip().startswith("#")]
            # `Use this skill: ...` there is a nested mapping for YAML, so text with a colon stays unread.
            if texts and not any(FM_UNQUOTED_COLON_RE.search(t) for t in texts) and not re.match(r"-(\s|$)|[\[{|>&*!\"']", texts[0]):
                # Plain text that starts on the next line: `description:` and the sentence below it.
                parsed, idx = " ".join(texts), after
        elif value[0] in ('"', "'"):
            quote = value[0]
            text = value[1:]
            end = _find_closing_quote(text, quote)
            if end < 0:
                # The string continues on the next lines: glue them until the quote closes.
                more, new_idx = take_deeper(idx, indent)
                for _, extra in more:
                    text += " " + extra.strip()
                    end = _find_closing_quote(text, quote)
                    if end >= 0:
                        break
                idx = new_idx
            if end < 0:
                problems.append(("frontmatter.invalid-yaml",
                                 "unclosed %s quote in '%s' (line %d)" % (quote, key, lineno), lineno))
            else:
                tail = text[end + 1:].strip()
                if tail and not tail.startswith("#"):
                    problems.append(("frontmatter.invalid-yaml",
                                     "text after the closing quote in '%s' (line %d)" % (key, lineno), lineno))
                body = text[:end]
                parsed = _parse_double_quoted(body, lineno, problems) if quote == '"' else body.replace("''", "'")
        elif value[0] in ("[", "{"):
            more, idx = take_deeper(idx, indent)
            whole = value + "".join(text for _, text in more)
            if (whole.count("[") + whole.count("{")) != (whole.count("]") + whole.count("}")):
                problems.append(("frontmatter.invalid-yaml",
                                 "unclosed bracket in '%s' (line %d)" % (key, lineno), lineno))
            elif _text_after_flow(whole):
                problems.append(("frontmatter.invalid-yaml",
                                 "text after the closing bracket in '%s' (line %d): quote the value"
                                 % (key, lineno), lineno))
            parsed = []
        else:
            # Plain scalar, possibly continued on deeper-indented lines.
            parts = [(lineno, value)]
            more, idx = take_deeper(idx, indent)
            parts.extend((num, text.strip()) for num, text in more if text.strip())
            cleaned = []
            for num, part in parts:
                part = FM_INLINE_COMMENT_RE.sub("", part).strip()
                if FM_UNQUOTED_COLON_RE.search(part):
                    problems.append(("frontmatter.invalid-yaml",
                                     "unquoted colon in the value of '%s' (line %d): quote the value, "
                                     "a strict YAML parser rejects it" % (key, num), num))
                cleaned.append(part)
            joined = " ".join(p for p in cleaned if p)
            parsed = [] if FM_NON_STRING_RE.match(joined) else joined
        if top_level and key not in data:
            data[key] = parsed

    if not data and not problems:
        problems.append(("frontmatter.invalid-yaml", "the header is empty or is not a mapping", 2))
    return data, problems


def parse_frontmatter(fm_lines, yaml_mod):
    """Parse header lines into a dict and a list of `(rule, message, line)` problems.

    With PyYAML (`yaml_mod` not None) the strict unique-key loader decides validity and reports
    nested duplicates; without it `fallback_parse` does. Top-level duplicates are found the same
    way in both modes, so the message always names both lines. Returns `(data, problems)`;
    `data` is None when the header could not be parsed at all.
    """
    problems, dup_keys = scan_top_level_duplicates(fm_lines)
    if yaml_mod is None:
        data, more = fallback_parse(fm_lines)
        return data, problems + more
    try:
        data = yaml_mod.load("\n".join(fm_lines), Loader=make_unique_key_loader(yaml_mod))
    except Exception as exc:  # any failure of the strict loader is a defect of the header
        text = str(exc)
        if any("found duplicate key (%r)" % (key,) in text for key in dup_keys):
            return None, problems  # already reported with both line numbers
        problem = getattr(exc, "problem", None)
        mark = getattr(exc, "problem_mark", None)
        line = mark.line + 2 if mark is not None else None
        if problem and line is not None:
            detail = "%s (line %d)" % (problem, line)
        elif problem:
            detail = str(problem)
        else:
            detail = text.splitlines()[0] if text else type(exc).__name__
        rule = "frontmatter.duplicate-key" if "found duplicate key" in text else "frontmatter.invalid-yaml"
        problems.append((rule, detail if rule.endswith("duplicate-key") else "invalid YAML: " + detail, line))
        return None, problems
    if not isinstance(data, dict) or not data:
        problems.append(("frontmatter.invalid-yaml", "the header must be a non-empty YAML mapping", 2))
        return None, problems
    return data, problems


def inspect_skill_header(skill, yaml_mod, min_description, max_description):
    """Run every frontmatter rule on one skill.

    Returns `(problems, declared_name)`: problems are `(rule, message, line)` tuples and
    declared_name is the header's `name` when it is a string, else the folder name (used later
    by the collision check). Field rules (name, description) run only when the header parsed,
    so one broken file does not produce a cascade of follow-up findings.
    """
    try:
        text = read_frontmatter_head(skill.skill_md)
    except (OSError, UnicodeDecodeError) as exc:
        return [("frontmatter.unreadable", "cannot be read as UTF-8 (%s)" % exc, None)], skill.name
    fm_lines, missing = extract_frontmatter(text)
    if fm_lines is None:
        return [(missing[0], missing[1], 1)], skill.name
    # A header that failed to parse stops here: field rules on broken data would only add noise.
    data, problems = parse_frontmatter(fm_lines, yaml_mod)
    if data is None or problems:
        declared = data.get("name") if isinstance(data, dict) else None
        return problems, declared if isinstance(declared, str) and declared else skill.name

    declared = skill.name
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        problems.append(("frontmatter.missing-name", "no `name` (it must be a non-empty string)", None))
    else:
        declared = name.strip()
        if declared != skill.name:
            problems.append(("frontmatter.name-mismatch",
                             "`name: %s` differs from the folder name '%s'" % (declared, skill.name), None))
    description = data.get("description")
    if not isinstance(description, str) or not description.strip():
        problems.append(("frontmatter.missing-description",
                         "no `description` (it must be a non-empty string): the agent cannot decide "
                         "when to use the skill", None))
    else:
        length = len(description.strip())
        if length < min_description:
            problems.append(("frontmatter.description-short",
                             "`description` has %d characters, minimum is %d" % (length, min_description), None))
        elif length > max_description:
            problems.append(("frontmatter.description-long",
                             "`description` has %d characters, maximum is %d" % (length, max_description), None))
    return problems, declared


def default_cache_path():
    """Location of the --hook cache: `$XDG_CACHE_HOME` or `~/.cache`, sub-folder `skill-shelf-guard`."""
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "skill-shelf-guard" / "frontmatter_v1.json"


def load_cache(cache_path):
    """Read the map of clean headers; a missing or damaged cache file is an empty cache."""
    try:
        data = json.loads(Path(cache_path).read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("v") == 1 and isinstance(data.get("clean"), dict):
            return dict(data["clean"])
    except (OSError, ValueError):
        pass
    return {}


def save_cache(cache_path, clean_map):
    """Write the cache atomically (temp file + rename). A write error never fails the run."""
    cache_path = Path(cache_path)
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_name(cache_path.name + ".tmp")
        tmp.write_text(json.dumps({"v": 1, "clean": clean_map}), encoding="utf-8")
        os.replace(str(tmp), str(cache_path))
    except OSError:
        pass


def check_frontmatter(skills, min_description=DEFAULT_MIN_DESCRIPTION, max_description=DEFAULT_MAX_DESCRIPTION,
                      use_cache=False, cache_path=None):
    """Frontmatter rules for a list of skills.

    Returns `(findings, declared)`: findings are finding dicts, `declared` maps each skill's
    resolved folder path to the name its header declares.
    With `use_cache=True` (hook mode) a SKILL.md whose header was clean last time is skipped
    while its `(mtime_ns, size)` and the settings (PyYAML present, length limits) are unchanged.
    Only clean files are cached, so a broken skill is reported on every run until it is fixed.
    """
    yaml_mod = load_yaml_module()
    cpath = Path(cache_path) if cache_path is not None else default_cache_path()
    cached = load_cache(cpath) if use_cache else {}
    fresh = {}
    findings = []
    declared = {}
    for skill in skills:
        key = os.path.abspath(str(skill.skill_md))
        signature = None
        if use_cache:
            try:
                stat = skill.skill_md.stat()
                signature = [stat.st_mtime_ns, stat.st_size, yaml_mod is not None,
                             min_description, max_description]
            except OSError:
                signature = None
            if signature is not None and cached.get(key) == signature:
                # A clean header always has name == folder name, so the folder name is the truth.
                fresh[key] = signature
                declared[skill.real] = skill.name
                continue
        problems, name = inspect_skill_header(skill, yaml_mod, min_description, max_description)
        declared[skill.real] = name
        if not problems and signature is not None:
            fresh[key] = signature
        for rule, message, line in problems:
            findings.append(make_finding(rule, message, skill.root, skill.skill_md, skill.name, line))
    if use_cache:
        # Keep entries of shelves that were not part of this run, drop files that are gone.
        scanned = set(os.path.abspath(str(s.skill_md)) for s in skills)
        merged = dict((k, v) for k, v in cached.items() if k not in scanned and os.path.exists(k))
        merged.update(fresh)
        if merged != cached:
            save_cache(cpath, merged)
    return findings, declared


# --------------------------------------------------------------------------------------------
# Names, collisions, renames
# --------------------------------------------------------------------------------------------

def check_names(skills):
    """Folder name rule: lowercase letters, digits and hyphens, at most 64 characters."""
    findings = []
    for skill in skills:
        if not NAME_RE.match(skill.name) or len(skill.name) > MAX_NAME_LENGTH:
            findings.append(make_finding(
                "name.invalid",
                "folder name '%s' is not a lowercase slug ([a-z0-9-], at most %d characters)"
                % (skill.name, MAX_NAME_LENGTH), skill.root, skill.path, skill.name))
    return findings


def load_renames(root):
    """Read `<root>/_renames.json`.

    Returns `(renames, error)`: `renames` is a dict old-name -> new-name (empty when the file is
    absent), `error` is a message when the file exists but is not `{"renames": {"old": "new"}}`.
    """
    registry = Path(root) / RENAMES_FILE
    if not registry.is_file():
        return {}, None
    try:
        data = json.loads(registry.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return {}, "cannot be read as JSON (%s)" % exc
    renames = data.get("renames") if isinstance(data, dict) else None
    if not isinstance(renames, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in renames.items()):
        return {}, 'must be a JSON object {"renames": {"old-name": "new-name"}}'
    return dict(renames), None


def is_rename_stub(skill_dir, new_name, yaml_mod=None):
    """True when `<skill_dir>/SKILL.md` is a rename stub that points to `new_name`.

    A stub is a SKILL.md whose `description` mentions the new name and whose body after the
    header holds at most STUB_MAX_BODY_CHARS non-whitespace characters. Anything bigger is a
    full skill again: two copies of one skill with two versions of the instructions.
    """
    try:
        text = (Path(skill_dir) / "SKILL.md").read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return False
    fm_lines, missing = extract_frontmatter(text)
    if fm_lines is None:
        return False
    data, _problems = parse_frontmatter(fm_lines, yaml_mod)
    description = data.get("description") if isinstance(data, dict) else None
    if not isinstance(description, str) or new_name not in description:
        return False
    body = "\n".join(text.splitlines()[len(fm_lines) + 2:])
    return len("".join(body.split())) <= STUB_MAX_BODY_CHARS


def check_renames(roots):
    """Rename registry rule for every root that has a `_renames.json`.

    For each pair old -> new: the new skill must exist, and if the old folder still exists it
    must be a stub (see is_rename_stub). A root without the registry produces nothing.
    Returns `(findings, registries)`; `registries` maps each root to its renames dict and is
    reused by the collision check.
    """
    yaml_mod = load_yaml_module()
    findings = []
    registries = {}
    for root in roots:
        root = Path(root)
        renames, error = load_renames(root)
        registries[str(root)] = renames
        if error:
            findings.append(make_finding("rename.registry-invalid", RENAMES_FILE + " " + error,
                                         root, root / RENAMES_FILE))
            continue
        for old, new in sorted(renames.items()):
            # Missing target wins over the stub rule: with no new skill there is nothing to point at.
            if not (root / new / "SKILL.md").is_file():
                findings.append(make_finding(
                    "rename.missing-target",
                    "new skill '%s' is missing: the old name '%s' points to nothing" % (new, old),
                    root, root / new, new))
            elif (root / old / "SKILL.md").is_file() and not is_rename_stub(root / old, new, yaml_mod):
                findings.append(make_finding(
                    "rename.stub-refilled",
                    "'%s' is a full skill again but the skill lives in '%s': two copies. Merge any new "
                    "edits into '%s' and turn '%s' back into a stub whose description mentions '%s'"
                    % (old, new, new, old, new), root, root / old / "SKILL.md", old))
    return findings, registries


def check_collisions(skills, declared=None, registries=None, shadow_prefix=DEFAULT_SHADOW_PREFIX):
    """Name collisions across all scanned roots.

    collision.duplicate: two different folders (after resolving symlinks) whose resolved skill
    name is the same. The resolved name is the header's `name` (`declared`, keyed by resolved
    folder path) or the folder name.
    collision.shadow: `<shadow_prefix>x` and `x` both exist. Skipped when `x` is a registered
    rename stub (`registries`: root -> renames dict), because a stub is only a pointer.
    An empty `shadow_prefix` switches the shadow rule off.
    """
    declared = declared or {}
    registries = registries or {}
    yaml_mod = load_yaml_module()
    findings = []

    # Group by resolved name, keyed by real path, so a symlink to the same folder is not a duplicate.
    by_name = {}
    for skill in skills:
        entry = by_name.setdefault(declared.get(skill.real, skill.name), {})
        entry.setdefault(skill.real, skill)
    for name in sorted(by_name):
        group = list(by_name[name].values())
        if len(group) > 1:
            first = group[0]
            for other in group[1:]:
                findings.append(make_finding(
                    "collision.duplicate",
                    "skill name '%s' is used by two folders: %s and %s (the agent loads only one)"
                    % (name, first.path, other.path), other.root, other.path, other.name))

    if shadow_prefix:
        by_folder = {}
        for skill in skills:
            by_folder.setdefault(skill.name, {}).setdefault(skill.real, skill)
        for skill in skills:
            if not skill.name.startswith(shadow_prefix):
                continue
            base = skill.name[len(shadow_prefix):]
            for other in by_folder.get(base, {}).values():
                if other.real == skill.real:
                    continue
                target = registries.get(str(other.root), {}).get(base)
                if target and is_rename_stub(other.path, target, yaml_mod):
                    continue
                findings.append(make_finding(
                    "collision.shadow",
                    "'%s' and '%s' both exist (%s and %s): one hides the other"
                    % (skill.name, base, skill.path, other.path), skill.root, skill.path, skill.name))
    return findings


# --------------------------------------------------------------------------------------------
# Conflict copies and secrets
# --------------------------------------------------------------------------------------------

def _walk(top):
    """os.walk without the folders in PRUNE_DIRS; yields `(dirpath, dirnames, filenames)`."""
    for dirpath, dirnames, filenames in os.walk(str(top)):
        dirnames[:] = sorted(d for d in dirnames if d not in PRUNE_DIRS)
        yield dirpath, dirnames, sorted(filenames)


def is_conflict_name(filename):
    """True when a file or folder name looks like a sync conflict copy or a merge leftover."""
    lowered = filename.lower()
    return any(fnmatch.fnmatchcase(lowered, pattern) for pattern in CONFLICT_PATTERNS)


def check_conflicts(roots):
    """Find conflict copies anywhere under each root (files and folders, any depth).

    Why it matters: an agent or a packaging step may read the copy instead of the real file, or
    both, and act on two glued versions of the instructions. Nothing is deleted: the finding
    tells a human to merge the content and remove the copy.
    """
    findings = []
    for root in roots:
        root = Path(root)
        for dirpath, dirnames, filenames in _walk(root):
            for name in list(dirnames) + filenames:
                if not is_conflict_name(name):
                    continue
                full = Path(dirpath) / name
                rel = full.relative_to(root)
                skill = rel.parts[0] if len(rel.parts) > 1 else (root.name if (root / "SKILL.md").is_file() else None)
                findings.append(make_finding(
                    "conflict.copy",
                    "conflict copy '%s': merge its content into the real file, then remove it" % rel,
                    root, full, skill))
    return findings


def check_secrets(skills):
    """Cheap regex scan for secret literals in every text file of every skill.

    Reports the file, the line number and the kind of secret, never the value itself.
    Skips files over SECRET_MAX_FILE_BYTES, binary files (a NUL byte in the first 4 KiB) and
    lines that carry SECRET_ALLOW_MARKER. This is a prefilter: it has false positives and it
    misses anything that does not match the patterns in SECRET_PATTERNS.
    """
    findings = []
    for skill in skills:
        for dirpath, _dirnames, filenames in _walk(skill.path):
            for filename in filenames:
                full = Path(dirpath) / filename
                try:
                    if full.stat().st_size > SECRET_MAX_FILE_BYTES:
                        continue
                    raw = full.read_bytes()
                except OSError:
                    continue
                if b"\x00" in raw[:4096]:
                    continue
                for lineno, line in enumerate(raw.decode("utf-8", errors="ignore").splitlines(), start=1):
                    if SECRET_ALLOW_MARKER in line:
                        continue
                    for pattern, label in SECRET_PATTERNS:
                        if pattern.search(line):
                            findings.append(make_finding(
                                "secret.literal", "possible secret (%s)" % label,
                                skill.root, full, skill.name, lineno))
                            break  # one finding per line is enough
    return findings


# --------------------------------------------------------------------------------------------
# Orchestration and CLI
# --------------------------------------------------------------------------------------------

def is_ignored(rule, ignore):
    """True when `rule` equals an ignored id or belongs to an ignored family (`secret`, `name`)."""
    return any(rule == item or rule.startswith(item + ".") for item in ignore)


def run_checks(roots, min_description=DEFAULT_MIN_DESCRIPTION, max_description=DEFAULT_MAX_DESCRIPTION,
               shadow_prefix=DEFAULT_SHADOW_PREFIX, ignore=(), hook=False, cache_path=None):
    """Run all rules over `roots` and return the report dict.

    Report keys: `version`, `ok`, `roots`, `skills` (count), `yaml` ("pyyaml" or "fallback"),
    `findings` (list of finding dicts, sorted by root, path, line, rule).
    `ignore` is a list of rule ids or families to drop. `hook=True` turns on the header cache
    and skips the secret scan (the slow part), so the run fits into a session-start hook.
    """
    roots = dedupe_roots(roots)
    skills = []
    unreadable = []
    for root in roots:
        # A root that cannot be listed must not look like a clean empty shelf. updated: 2026-12-22
        try:
            os.listdir(str(root))
        except OSError as exc:
            unreadable.append(make_finding(
                "root.unreadable",
                "cannot list the folder (%s): its skills were NOT checked" % (exc.strerror or exc),
                root, root))
        skills.extend(discover_skills(root))

    findings, declared = check_frontmatter(skills, min_description, max_description,
                                           use_cache=hook, cache_path=cache_path)
    findings += unreadable
    findings += check_names(skills)
    rename_findings, registries = check_renames(roots)
    findings += rename_findings
    findings += check_collisions(skills, declared, registries, shadow_prefix)
    findings += check_conflicts(roots)
    # The secret scan reads every file of every skill, so hook mode and an explicit ignore skip it.
    if not hook and not is_ignored("secret.literal", ignore):
        findings += check_secrets(skills)

    findings = [f for f in findings if not is_ignored(f["rule"], ignore)]
    findings.sort(key=lambda f: (f["root"], f["path"] or "", f["line"] or 0, f["rule"]))
    return {
        "version": VERSION,
        "ok": not findings,
        "roots": [str(r) for r in roots],
        "skills": len(skills),
        "yaml": "pyyaml" if load_yaml_module() is not None else "fallback",
        "findings": findings,
    }


def format_text(report):
    """Render the report as plain text lines (one finding per line, grouped by root)."""
    findings = report["findings"]
    if not findings:
        return ["skill-shelf-guard: clean (%d skill(s) in %d root(s), yaml=%s)"
                % (report["skills"], len(report["roots"]), report["yaml"])]
    lines = ["skill-shelf-guard: %d problem(s) in %d skill(s), %d root(s), yaml=%s"
             % (len(findings), report["skills"], len(report["roots"]), report["yaml"])]
    current_root = None
    for finding in findings:
        if finding["root"] != current_root:
            current_root = finding["root"]
            lines.append("root %s" % current_root)
        where = finding["path"] or current_root
        # relpath raises ValueError across Windows drives; the absolute path is kept in that case.
        try:
            where = os.path.relpath(where, current_root)
        except ValueError:
            pass
        if finding["line"]:
            where = "%s:%d" % (where, finding["line"])
        lines.append("  [%s] %s - %s" % (finding["rule"], where, finding["message"]))
    return lines


def build_parser():
    """Command-line interface definition (argparse exits with code 2 on a usage error)."""
    parser = argparse.ArgumentParser(
        prog="skill_guard.py",
        description="Deterministic linter for folders of agent skills (SKILL.md). "
                    "Exit 0 = clean, 1 = findings, 2 = usage error.")
    parser.add_argument("roots", nargs="*", metavar="ROOT",
                        help="skill root (folder of skill folders) or one skill folder; "
                             "default: the common agent skill folders that exist")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--quiet", action="store_true", help="print nothing, only set the exit code")
    parser.add_argument("--hook", action="store_true",
                        help="session-start hook mode: cache clean headers, skip the secret scan, "
                             "print findings to stdout, always exit 0")
    parser.add_argument("--cache", metavar="FILE", help="cache file for --hook (default: user cache folder)")
    parser.add_argument("--min-description", type=int, default=DEFAULT_MIN_DESCRIPTION, metavar="N",
                        help="shortest allowed description, characters (default %d)" % DEFAULT_MIN_DESCRIPTION)
    parser.add_argument("--max-description", type=int, default=DEFAULT_MAX_DESCRIPTION, metavar="N",
                        help="longest allowed description, characters (default %d)" % DEFAULT_MAX_DESCRIPTION)
    parser.add_argument("--shadow-prefix", default=DEFAULT_SHADOW_PREFIX, metavar="PREFIX",
                        help="'<PREFIX>x' next to 'x' is a shadowing collision (default '%s'; "
                             "empty string disables the rule)" % DEFAULT_SHADOW_PREFIX)
    parser.add_argument("--ignore", default="", metavar="RULES",
                        help="comma-separated rule ids or families to skip, e.g. 'secret,name.invalid'")
    parser.add_argument("--list-rules", action="store_true", help="print every rule id and exit")
    parser.add_argument("--version", action="version", version="skill-shelf-guard " + VERSION)
    return parser


def main(argv=None):
    """CLI entry point. Returns the process exit code: 0 clean, 1 findings, 2 usage error.

    In --hook mode the code is always 0: a session-start hook that exits non-zero has its
    stdout dropped, so the report would never reach the agent's context.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.list_rules:
        for rule in sorted(RULES):
            print("%-34s %s" % (rule, RULES[rule]))
        return 0

    ignore = [item.strip() for item in args.ignore.split(",") if item.strip()]
    known = set(RULES) | set(rule.split(".", 1)[0] for rule in RULES)
    unknown = [item for item in ignore if item not in known]
    if unknown:
        print("skill_guard: unknown rule in --ignore: %s (see --list-rules)" % ", ".join(unknown), file=sys.stderr)
        return 0 if args.hook else 2
    if args.min_description < 0 or args.max_description < args.min_description:
        print("skill_guard: need 0 <= --min-description <= --max-description", file=sys.stderr)
        return 0 if args.hook else 2

    roots = [Path(os.path.expanduser(r)) for r in args.roots] if args.roots else default_roots()
    missing = [str(r) for r in roots if not r.is_dir()]
    if missing:
        print("skill_guard: not a folder: %s" % ", ".join(missing), file=sys.stderr)
        return 0 if args.hook else 2
    if not roots:
        print("skill_guard: no skill folder found, pass one as an argument", file=sys.stderr)
        return 0 if args.hook else 2

    report = run_checks(roots, args.min_description, args.max_description, args.shadow_prefix,
                        ignore, hook=args.hook, cache_path=args.cache)
    if not args.quiet:
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        elif report["findings"] or not args.hook:
            # A clean hook run prints nothing: no noise in the agent's context.
            print("\n".join(format_text(report)))
    if args.hook:
        return 0
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
