"""Test skill_guard against synthetic skill shelves."""

import importlib.util
import json
import os
from pathlib import Path
import sys

import pytest


SCRIPT_PATH = Path(__file__).resolve().parent.parent / "scripts" / "skill_guard.py"
SPEC = importlib.util.spec_from_file_location("skill_guard", SCRIPT_PATH)
skill_guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(skill_guard)

DESCRIPTION = "Use this skill to check a synthetic example."
STUB_DESCRIPTION = "This skill moved to new. Use that skill instead."


@pytest.fixture(autouse=True)
def isolate_environment(tmp_path, monkeypatch):
    """Keep cache path resolution local and parser selection predictable."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.delenv("SKILL_GUARD_NO_YAML", raising=False)


@pytest.fixture(params=["fallback", "pyyaml"])
def yaml_mode(request, monkeypatch):
    """Select and verify the parser for each frontmatter case."""
    if request.param == "fallback":
        monkeypatch.setitem(sys.modules, "yaml", None)
        assert skill_guard.load_yaml_module() is None
    else:
        yaml = pytest.importorskip("yaml")
        assert skill_guard.load_yaml_module() is yaml
    return request.param


@pytest.fixture
def root(tmp_path):
    """Create an empty synthetic skill shelf."""
    shelf = tmp_path / "skills"
    shelf.mkdir()
    return shelf


@pytest.fixture
def cache_path(tmp_path):
    """Place the hook cache in a temporary directory."""
    return tmp_path / "hook-cache" / "frontmatter.json"


def write_skill(root, name="example", *, header=None, description=DESCRIPTION, body=""):
    """Write a synthetic skill and return the path to its Markdown file."""
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    skill_md = folder / "SKILL.md"
    if header is None:
        header = f"name: {name}\ndescription: {description}\n"
    skill_md.write_text(f"---\n{header}---\n{body}", encoding="utf-8")
    return skill_md


def rule_lines(findings):
    """Check that findings use registered rules and return their locations."""
    locations = []
    for finding in findings:
        assert finding["rule"] in skill_guard.RULES
        locations.append((finding["rule"], finding["line"]))
    return locations


def lint(*roots, **options):
    """Lint explicit synthetic roots and validate all emitted rule IDs."""
    report = skill_guard.run_checks(roots, **options)
    rule_lines(report["findings"])
    return report


def cli_report(capsys, root, *options):
    """Run the JSON CLI and check that its status agrees with the report."""
    status = skill_guard.main(["--json", *options, str(root)])
    captured = capsys.readouterr()
    assert captured.err == ""
    report = json.loads(captured.out)
    rule_lines(report["findings"])
    assert status == (0 if report["ok"] else 1)
    return report


def write_renames(root):
    """Register the synthetic move from old to new."""
    (root / "_renames.json").write_text(
        json.dumps({"renames": {"old": "new"}}), encoding="utf-8"
    )


def cache_entries(cache_path):
    """Read the persisted map of clean headers."""
    return json.loads(cache_path.read_text(encoding="utf-8"))["clean"]


def run_hook(root, cache_path, *options):
    """Run the hook with explicit root and cache paths."""
    return skill_guard.main(
        ["--hook", "--cache", str(cache_path), *options, str(root)]
    )


def write_secret_file(root, text):
    """Write a candidate on line two of a synthetic skill's notes."""
    notes = write_skill(root).with_name("notes.txt")
    notes.write_text(f"Notes\n{text}\n", encoding="utf-8")
    return notes


def github_value():
    """Assemble a synthetic token only at runtime."""
    return "gh" + "p_" + "A" * 30


def test_clean_frontmatter(root, yaml_mode):
    """Accept an ordinary header in the selected parser mode."""
    write_skill(root)
    report = lint(root)
    assert report["yaml"] == yaml_mode
    assert report["skills"] == 1
    assert report["ok"] is True
    assert report["findings"] == []


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        pytest.param("name: example\n---\n", "frontmatter.missing-open", id="opening"),
        pytest.param("---\nname: example\n", "frontmatter.missing-close", id="closing"),
        pytest.param("", "frontmatter.missing-open", id="empty-file"),
    ],
)
def test_missing_frontmatter_delimiters(root, yaml_mode, text, rule):
    """Report delimiter failures at the start of the file."""
    write_skill(root).write_text(text, encoding="utf-8")
    assert rule_lines(lint(root)["findings"]) == [(rule, 1)]


@pytest.mark.parametrize("first_key", ["name", '"name"'], ids=["plain", "quoted"])
def test_top_level_duplicate(root, yaml_mode, first_key):
    """Report a repeated key once at its second occurrence with both lines."""
    write_skill(
        root,
        header=f"{first_key}: example\ndescription: {DESCRIPTION}\nname: example\n",
    )
    findings = lint(root)["findings"]
    assert rule_lines(findings) == [("frontmatter.duplicate-key", 4)]
    assert "lines 2 and 4" in findings[0]["message"]


def test_nested_duplicate(root, yaml_mode):
    """Report a repeated nested key at its second occurrence."""
    header = (
        f"name: example\ndescription: {DESCRIPTION}\n"
        "metadata:\n  label: first\n  label: second\n"
    )
    write_skill(root, header=header)
    assert rule_lines(lint(root)["findings"]) == [("frontmatter.duplicate-key", 6)]


def test_unquoted_colon_in_description(root, yaml_mode):
    """Report an unquoted colon followed by a space on the description line."""
    write_skill(root, description="Use this skill for labels: example labels.")
    assert rule_lines(lint(root)["findings"]) == [("frontmatter.invalid-yaml", 3)]


@pytest.mark.parametrize(
    "description",
    [
        pytest.param("Visit https://example.test:8443/path for details.", id="url-port"),
        pytest.param("Run this example at 12:30:00 each day.", id="time"),
        pytest.param(f"{DESCRIPTION} # label: example", id="comment"),
    ],
)
def test_valid_plain_description(root, yaml_mode, description):
    """Accept colons in plain descriptions where YAML permits them."""
    write_skill(root, description=description)
    assert lint(root)["findings"] == []


@pytest.mark.parametrize(
    "value",
    [
        pytest.param('"A: B"', id="double-quoted"),
        pytest.param("[a, b]", id="flow-list"),
        pytest.param('&d "A: B"', id="anchor"),
    ],
)
def test_valid_metadata_values(root, yaml_mode, value):
    """Accept quoted, flow, and anchored values in extra header fields."""
    write_skill(
        root, header=f"name: example\ndescription: {DESCRIPTION}\nmetadata: {value}\n"
    )
    assert lint(root)["findings"] == []


@pytest.mark.parametrize("indicator", [">", "|"], ids=["folded", "literal"])
def test_block_scalar_description(root, yaml_mode, indicator):
    """Count both lines of a block description and accept its embedded colon."""
    write_skill(
        root,
        header=f"name: example\ndescription: {indicator}\n  foo: bar\n  Use this example.\n",
    )
    assert lint(root)["findings"] == []


def test_tab_indentation(root, yaml_mode):
    """Report a tab at the start of a header line."""
    write_skill(
        root, header=f"name: example\ndescription: {DESCRIPTION}\n\tlabel: sample\n"
    )
    assert rule_lines(lint(root)["findings"]) == [("frontmatter.invalid-yaml", 4)]


def test_empty_header(root, yaml_mode):
    """Reject an empty mapping between valid delimiters."""
    write_skill(root, header="")
    assert rule_lines(lint(root)["findings"]) == [("frontmatter.invalid-yaml", 2)]


def test_utf8_bom(root, yaml_mode):
    """Allow a UTF-8 byte order mark before the opening delimiter."""
    skill_md = write_skill(root)
    skill_md.write_bytes(b"\xef\xbb\xbf" + skill_md.read_bytes())
    assert lint(root)["findings"] == []


def test_invalid_utf8(root, yaml_mode):
    """Turn a decoding failure into an unreadable finding."""
    write_skill(root).write_bytes(b"---\nname: example\ndescription: \xff\n---\n")
    assert rule_lines(lint(root)["findings"]) == [("frontmatter.unreadable", None)]


@pytest.mark.parametrize(
    ("header", "rule"),
    [
        (f"description: {DESCRIPTION}\n", "frontmatter.missing-name"),
        (f"name: other\ndescription: {DESCRIPTION}\n", "frontmatter.name-mismatch"),
        ("name: example\n", "frontmatter.missing-description"),
        (f"name: [example]\ndescription: {DESCRIPTION}\n", "frontmatter.missing-name"),
        ('name: example\ndescription: "   "\n', "frontmatter.missing-description"),
    ],
)
def test_required_header_fields(root, yaml_mode, header, rule):
    """Check missing, mismatched, non-string, and blank required fields."""
    write_skill(root, header=header)
    assert rule_lines(lint(root)["findings"]) == [(rule, None)]


@pytest.mark.parametrize(
    ("length", "expected"),
    [
        (19, [("frontmatter.description-short", None)]),
        (20, []),
        (1024, []),
        (1025, [("frontmatter.description-long", None)]),
    ],
)
def test_default_description_limits(root, yaml_mode, length, expected):
    """Enforce the default description limits inclusively."""
    write_skill(root, description="a" * length)
    assert rule_lines(lint(root)["findings"]) == expected


@pytest.mark.parametrize(
    ("length", "expected"),
    [
        (4, [("frontmatter.description-short", None)]),
        (5, []),
        (8, []),
        (9, [("frontmatter.description-long", None)]),
    ],
)
def test_custom_description_limits(root, yaml_mode, capsys, length, expected):
    """Apply both CLI description limits in the selected parser mode."""
    write_skill(root, description="a" * length)
    report = cli_report(capsys, root, "--min-description", "5", "--max-description", "8")
    assert rule_lines(report["findings"]) == expected


@pytest.mark.parametrize("name", ["Uppercase", "with_underscore", "a" * 65])
def test_invalid_folder_name(root, name):
    """Reject uppercase, underscores, and slugs over 64 characters."""
    write_skill(root, name)
    assert rule_lines(lint(root)["findings"]) == [("name.invalid", None)]


def test_maximum_folder_name_length(root):
    """Accept a valid lowercase slug exactly 64 characters long."""
    write_skill(root, "a" + "-" + "b" * 62)
    assert lint(root)["findings"] == []


def test_default_shadow_prefix(root):
    """Report a local skill that shadows an existing base skill."""
    write_skill(root, "x")
    shadow = write_skill(root, "local-x")
    findings = lint(root)["findings"]
    assert rule_lines(findings) == [("collision.shadow", None)]
    assert findings[0]["path"] == str(shadow.parent)


def test_custom_shadow_prefix(root, capsys):
    """Use the requested shadow prefix instead of the default."""
    for name in ("x", "local-x", "override-x"):
        write_skill(root, name)
    findings = cli_report(capsys, root, "--shadow-prefix", "override-")["findings"]
    assert rule_lines(findings) == [("collision.shadow", None)]
    assert findings[0]["skill"] == "override-x"


def test_empty_shadow_prefix_disables_rule(root, capsys):
    """Disable shadow detection when the CLI receives an empty prefix."""
    write_skill(root, "x")
    write_skill(root, "local-x")
    assert cli_report(capsys, root, "--shadow-prefix", "")["findings"] == []


def test_duplicate_across_roots(root, tmp_path):
    """Report two different folders with the same skill name."""
    other_root = tmp_path / "other"
    write_skill(root)
    second = write_skill(other_root)
    findings = lint(root, other_root)["findings"]
    assert rule_lines(findings) == [("collision.duplicate", None)]
    assert findings[0]["path"] == str(second.parent)


def test_repeated_root_does_not_collide(root):
    """Scan a repeated root only once."""
    write_skill(root)
    report = lint(root, root)
    assert report["roots"] == [str(root)]
    assert report["skills"] == 1
    assert report["findings"] == []


def test_symlinked_root_does_not_collide(root, tmp_path):
    """Recognize a symlinked root as the same shelf."""
    write_skill(root)
    alias = tmp_path / "alias"
    try:
        os.symlink(root, alias, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Directory symlinks are unavailable")
    report = lint(root, alias)
    assert report["roots"] == [str(root)]
    assert report["skills"] == 1
    assert report["findings"] == []


def test_duplicate_declared_name_in_one_root(root):
    """Use declared names for collisions and still report the mismatch."""
    write_skill(root, "alpha")
    beta = write_skill(root, "beta", header=f"name: alpha\ndescription: {DESCRIPTION}\n")
    findings = lint(root)["findings"]
    assert rule_lines(findings) == [
        ("collision.duplicate", None),
        ("frontmatter.name-mismatch", None),
    ]
    assert all(finding["skill"] == beta.parent.name for finding in findings)


@pytest.mark.parametrize(
    "filename",
    [
        "SKILL.sync-conflict-20260101-000000-ABCDEFG.md",
        "notes (conflicted copy 2026-01-01).md",
        "run.py.orig",
    ],
)
def test_conflict_copy(root, filename):
    """Report each conflict filename pattern inside a skill."""
    conflict = write_skill(root).with_name(filename)
    conflict.write_text("Synthetic copy.\n", encoding="utf-8")
    findings = lint(root)["findings"]
    assert rule_lines(findings) == [("conflict.copy", None)]
    assert findings[0]["path"] == str(conflict)


def test_normal_file_is_not_a_conflict(root):
    """Leave an ordinary notes file unflagged."""
    write_skill(root).with_name("notes.md").write_text("Notes.\n", encoding="utf-8")
    assert lint(root)["findings"] == []


def test_conflict_in_git_is_ignored(root):
    """Prune the Git directory when searching for conflict copies."""
    git_dir = write_skill(root).parent / ".git"
    git_dir.mkdir()
    (git_dir / "run.py.orig").write_text("Synthetic copy.\n", encoding="utf-8")
    assert lint(root)["findings"] == []


@pytest.mark.parametrize("family", ["generic", "aws", "sk", "slack", "github", "private"])
def test_secret_patterns(root, family):
    """Locate each synthetic secret on its line without exposing the value."""
    values = {
        "generic": "A" * 16,
        "aws": "AK" + "IA" + "B" * 16,
        "sk": "s" + "k-" + "C" * 20,
        "slack": "xo" + "xb-" + "D" * 12,
        "github": github_value(),
        "private": "-----BEGIN " + "RSA PRIVATE KEY-----",
    }
    value = values[family]
    line = f'api_key = "{value}"' if family == "generic" else value
    notes = write_secret_file(root, line)
    findings = lint(root)["findings"]
    assert rule_lines(findings) == [("secret.literal", 2)]
    assert findings[0]["path"] == str(notes)
    assert value not in findings[0]["message"]


def test_secret_allow_marker(root):
    """Skip only the line carrying the allow-secret marker."""
    value = github_value()
    write_secret_file(root, f"{value} # skill-guard: allow-secret\n{value}")
    assert rule_lines(lint(root)["findings"]) == [("secret.literal", 3)]


def test_secret_scan_skips_binary_file(root):
    """Skip a file containing an early NUL even when a token is present."""
    binary = write_skill(root).with_name("data.bin")
    binary.write_bytes(b"\x00\n" + github_value().encode("ascii") + b"\n")
    assert lint(root)["findings"] == []


def test_cli_ignore_secret_family(root, capsys):
    """Suppress secret findings when the CLI ignores that family."""
    write_secret_file(root, github_value())
    assert cli_report(capsys, root, "--ignore", "secret")["findings"] == []


def test_hook_skips_secret_scan(root, cache_path, capsys, monkeypatch):
    """Skip calling the secret scanner entirely in hook mode."""
    write_secret_file(root, github_value())

    def unexpected_scan(*args, **kwargs):
        """Fail if the hook attempts a secret scan."""
        pytest.fail("The hook called the secret scanner")

    monkeypatch.setattr(skill_guard, "check_secrets", unexpected_scan)
    assert run_hook(root, cache_path) == 0
    assert capsys.readouterr().out == ""


def test_valid_rename_registry(root):
    """Accept an existing rename target and a short stub pointing to it."""
    write_renames(root)
    write_skill(root, "old", description=STUB_DESCRIPTION, body="See new.\n")
    write_skill(root, "new")
    assert lint(root)["findings"] == []


def test_rename_missing_target(root):
    """Report a registry entry whose target has no skill file."""
    write_renames(root)
    write_skill(root, "old", description=STUB_DESCRIPTION)
    (root / "new").mkdir()
    findings = lint(root)["findings"]
    assert rule_lines(findings) == [("rename.missing-target", None)]
    assert findings[0]["path"] == str(root / "new")


@pytest.mark.parametrize(
    ("description", "body"),
    [(DESCRIPTION, ""), (STUB_DESCRIPTION, "a" * 401)],
    ids=["no-target-in-description", "body-too-long"],
)
def test_rename_stub_refilled(root, description, body):
    """Report a registered stub that drops its pointer or grows too large."""
    write_renames(root)
    old = write_skill(root, "old", description=description, body=body)
    write_skill(root, "new")
    findings = lint(root)["findings"]
    assert rule_lines(findings) == [("rename.stub-refilled", None)]
    assert findings[0]["path"] == str(old)


@pytest.mark.parametrize(
    "content",
    [
        pytest.param("{", id="invalid-json"),
        pytest.param("[]", id="wrong-top-level-type"),
        pytest.param('{"renames": []}', id="wrong-mapping-type"),
        pytest.param('{"renames": {"old": 42}}', id="wrong-target-type"),
    ],
)
def test_invalid_rename_registry(root, content):
    """Report malformed JSON and invalid registry shapes."""
    registry = root / "_renames.json"
    registry.write_text(content, encoding="utf-8")
    findings = lint(root)["findings"]
    assert rule_lines(findings) == [("rename.registry-invalid", None)]
    assert findings[0]["path"] == str(registry)


def test_absent_rename_registry(root):
    """Treat a shelf without a registry as having no registered renames."""
    write_skill(root, "old", body="a" * 401)
    findings, registries = skill_guard.check_renames([root])
    assert findings == []
    assert registries == {str(root): {}}


def test_registered_stub_shadows_only_after_refill(root):
    """Exempt a registered stub from shadow checks until it is refilled."""
    (root / "_renames.json").write_text(
        json.dumps({"renames": {"x": "new"}}), encoding="utf-8"
    )
    write_skill(root, "local-x")
    write_skill(root, "new")
    write_skill(root, "x", description=STUB_DESCRIPTION)
    assert lint(root)["findings"] == []

    write_skill(root, "x", description=STUB_DESCRIPTION, body="a" * 401)
    assert rule_lines(lint(root)["findings"]) == [
        ("collision.shadow", None),
        ("rename.stub-refilled", None),
    ]


def test_cli_clean_exit(root, capsys):
    """Return zero and print a clean summary for a clean shelf."""
    write_skill(root)
    assert skill_guard.main([str(root)]) == 0
    captured = capsys.readouterr()
    assert "clean (1 skill(s)" in captured.out
    assert captured.err == ""


def test_cli_findings_exit(root, capsys):
    """Return one and print findings for a broken skill."""
    write_skill(root).write_text("Body only.\n", encoding="utf-8")
    assert skill_guard.main([str(root)]) == 1
    assert "[frontmatter.missing-open]" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("options", "error"),
    [
        ([], "not a folder"),
        (["--ignore", "unknown.rule"], "unknown rule"),
        (["--min-description", "30", "--max-description", "20"], "min-description"),
    ],
    ids=["missing-root", "unknown-ignore", "reversed-limits"],
)
def test_cli_usage_errors(root, capsys, options, error):
    """Return two and report invalid inputs on stderr."""
    target = root if options else root / "missing"
    assert skill_guard.main([*options, str(target)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert error in captured.err


def test_cli_unknown_flag(root, capsys):
    """Raise argparse's exit code two for an unrecognized flag."""
    with pytest.raises(SystemExit) as exc:
        skill_guard.main([str(root), "--unknown-flag"])
    assert exc.value.code == 2
    assert "--unknown-flag" in capsys.readouterr().err


def test_cli_json_schema(root, capsys):
    """Expose the report and finding fields with matching rule families."""
    skill_md = write_skill(root, "bad_name")
    skill_md.write_text("Body only.\n", encoding="utf-8")
    report = cli_report(capsys, root)
    assert set(report) == {"version", "ok", "roots", "skills", "yaml", "findings"}
    assert report["version"] == skill_guard.VERSION
    assert report["ok"] is False
    assert report["roots"] == [str(root)]
    assert report["skills"] == 1
    assert report["yaml"] in {"fallback", "pyyaml"}
    assert rule_lines(report["findings"]) == [
        ("name.invalid", None),
        ("frontmatter.missing-open", 1),
    ]
    for finding in report["findings"]:
        assert set(finding) == {"rule", "code", "root", "skill", "path", "line", "message"}
        assert finding["code"] == finding["rule"].split(".", 1)[0].upper()
        assert finding["root"] == str(root)
        assert finding["skill"] == "bad_name"
        assert isinstance(finding["message"], str)


@pytest.mark.parametrize("broken", [False, True], ids=["clean", "findings"])
def test_cli_quiet_preserves_exit_code(root, capsys, broken):
    """Suppress all output while preserving a clean or findings status."""
    write_skill(root, "bad_name" if broken else "example")
    assert skill_guard.main(["--quiet", str(root)]) == int(broken)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_cli_list_rules(root, capsys):
    """List each registered rule exactly once."""
    assert skill_guard.main(["--list-rules", str(root)]) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    listed = [line.split()[0] for line in captured.out.splitlines()]
    assert listed == sorted(skill_guard.RULES)


def test_cli_ignore_exact_rule(root, capsys):
    """Suppress name.invalid while leaving a frontmatter finding visible."""
    write_skill(root, "bad_name").write_text("Body only.\n", encoding="utf-8")
    findings = cli_report(capsys, root, "--ignore", "name.invalid")["findings"]
    assert rule_lines(findings) == [("frontmatter.missing-open", 1)]


def test_cli_ignore_frontmatter_family(root, capsys):
    """Suppress multiple frontmatter rules while keeping folder-name findings."""
    write_skill(root, "bad_name", header="metadata: example\n")
    findings = cli_report(capsys, root, "--ignore", "frontmatter")["findings"]
    assert rule_lines(findings) == [("name.invalid", None)]


def test_cli_single_skill_root(root, capsys):
    """Lint the root itself as one skill even if it contains another skill."""
    skill_md = write_skill(root)
    write_skill(skill_md.parent, "bad_name")
    report = cli_report(capsys, skill_md.parent)
    assert report["roots"] == [str(skill_md.parent)]
    assert report["skills"] == 1
    assert report["findings"] == []


def test_hook_reports_findings_without_failing(root, cache_path, capsys):
    """Print a broken header on stdout while returning zero."""
    write_skill(root).write_text("Body only.\n", encoding="utf-8")
    assert run_hook(root, cache_path) == 0
    captured = capsys.readouterr()
    assert "[frontmatter.missing-open]" in captured.out
    assert captured.err == ""


def test_hook_clean_is_silent(root, cache_path, capsys):
    """Return zero with no output for a clean shelf."""
    write_skill(root)
    assert run_hook(root, cache_path) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_hook_missing_root_returns_zero(root, cache_path, capsys):
    """Return zero for a missing root while reporting it on stderr."""
    assert run_hook(root / "missing", cache_path) == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "not a folder" in captured.err


def test_hook_cache_contains_only_clean_headers(root, cache_path):
    """Persist clean headers and report uncached broken headers on every run."""
    clean = write_skill(root, "clean")
    broken = write_skill(root, "broken")
    broken.write_text("Body only.\n", encoding="utf-8")

    for _ in range(2):
        report = lint(root, hook=True, cache_path=cache_path)
        assert rule_lines(report["findings"]) == [("frontmatter.missing-open", 1)]
        assert set(cache_entries(cache_path)) == {os.path.abspath(clean)}


def test_hook_cache_hit_avoids_reread(root, cache_path, capsys, monkeypatch):
    """Reuse an unchanged clean header without opening it again."""
    clean = write_skill(root)
    assert run_hook(root, cache_path) == 0
    assert os.path.abspath(clean) in cache_entries(cache_path)
    assert capsys.readouterr().out == ""

    def unexpected_read(*args, **kwargs):
        """Fail if a cached header is read again."""
        raise AssertionError("The cached header was read again")

    monkeypatch.setattr(skill_guard, "read_frontmatter_head", unexpected_read)
    assert run_hook(root, cache_path) == 0
    assert capsys.readouterr().out == ""


def test_hook_cache_invalidates_modified_header(root, cache_path, capsys):
    """Recheck a modified clean file and remove it from the cache if broken."""
    skill_md = write_skill(root)
    original_stat = skill_md.stat()
    assert run_hook(root, cache_path) == 0
    assert os.path.abspath(skill_md) in cache_entries(cache_path)
    assert capsys.readouterr().out == ""

    skill_md.write_text("Body only.\n", encoding="utf-8")
    new_mtime = max(skill_md.stat().st_mtime_ns, original_stat.st_mtime_ns)
    os.utime(skill_md, ns=(original_stat.st_atime_ns, new_mtime + 2_000_000_000))
    assert skill_md.stat().st_mtime_ns > original_stat.st_mtime_ns

    assert run_hook(root, cache_path) == 0
    assert "[frontmatter.missing-open]" in capsys.readouterr().out
    assert cache_entries(cache_path) == {}


def test_hook_recovers_corrupt_cache(root, cache_path):
    """Treat malformed cache JSON as empty and rebuild it from clean headers."""
    skill_md = write_skill(root)
    cache_path.parent.mkdir()
    cache_path.write_text("{", encoding="utf-8")
    assert lint(root, hook=True, cache_path=cache_path)["findings"] == []
    assert set(cache_entries(cache_path)) == {os.path.abspath(skill_md)}


def test_hook_cache_invalidates_changed_minimum(root, cache_path, capsys):
    """Recheck unchanged bytes when the CLI description minimum increases."""
    skill_md = write_skill(root, description="a" * 20)
    assert run_hook(root, cache_path, "--min-description", "20") == 0
    assert os.path.abspath(skill_md) in cache_entries(cache_path)
    assert capsys.readouterr().out == ""

    assert run_hook(root, cache_path, "--min-description", "21") == 0
    assert "[frontmatter.description-short]" in capsys.readouterr().out
    assert cache_entries(cache_path) == {}


def test_default_roots(root, tmp_path):
    """Return existing supported skill directories in user-first order."""
    home = tmp_path / "home"
    cwd = tmp_path / "project"
    candidates = [
        home / ".claude" / "skills",
        home / ".agents" / "skills",
        home / ".codex" / "skills",
        cwd / ".claude" / "skills",
        cwd / ".agents" / "skills",
    ]
    for candidate in reversed(candidates):
        candidate.mkdir(parents=True)
    (cwd / ".codex" / "skills").mkdir(parents=True)
    assert skill_guard.default_roots(home=home, cwd=cwd) == candidates

    candidates[1].rmdir()
    candidates[1].write_text("A file is not a skill shelf.\n", encoding="utf-8")
    candidates[3].rmdir()
    assert skill_guard.default_roots(home=home, cwd=cwd) == [
        candidates[0],
        candidates[2],
        candidates[4],
    ]


def test_dedupe_roots_preserves_first_occurrence(root, tmp_path):
    """Return Paths in input order after removing equivalent roots."""
    other = tmp_path / "other"
    other.mkdir()
    equivalent = root / ".." / root.name
    assert skill_guard.dedupe_roots([str(other), root, equivalent, other]) == [other, root]


def test_discover_skills_filters_and_sorts(root):
    """Discover only direct skill folders and return them in name order."""
    zulu = write_skill(root, "zulu")
    alpha = write_skill(root, "alpha")
    write_skill(root / "container", "nested")
    (root / "empty").mkdir()
    (root / "loose.md").write_text("Notes.\n", encoding="utf-8")

    skills = skill_guard.discover_skills(root)
    assert [skill.name for skill in skills] == ["alpha", "zulu"]
    assert [skill.skill_md for skill in skills] == [alpha, zulu]
    assert all(skill.root == root for skill in skills)


@pytest.mark.parametrize(
    ("text", "expected_lines", "expected_rule"),
    [
        ("---\r\nname: example\r\n--- \t\r\nbody\r\n", ["name: example"], None),
        (" ---\nname: example\n---\n", None, "frontmatter.missing-open"),
        ("---\nname: example\n  ---\n", None, "frontmatter.missing-close"),
    ],
)
def test_extract_frontmatter_return_shape(text, expected_lines, expected_rule):
    """Return header lines or a structured error and require column-zero delimiters."""
    lines, error = skill_guard.extract_frontmatter(text)
    assert lines == expected_lines
    if expected_rule is None:
        assert error is None
    else:
        assert isinstance(error, tuple)
        assert len(error) == 2
        rule, message = error
        assert rule == expected_rule
        assert rule in skill_guard.RULES
        assert isinstance(message, str)


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("draft.SYNC-CONFLICT-20260101.md", True),
        ("draft (Conflicted Copy 2026-01-01).md", True),
        ("script.py.ORIG", True),
        ("script.py.original", False),
        ("notes.md", False),
    ],
)
def test_is_conflict_name(filename, expected):
    """Match the conflict patterns case-insensitively without matching lookalikes."""
    assert skill_guard.is_conflict_name(filename) is expected


@pytest.mark.parametrize(("length", "expected"), [(400, True), (401, False)])
def test_is_rename_stub_counts_non_whitespace(root, length, expected):
    """Count only non-whitespace body characters against the stub limit."""
    body = ("a \t\n" * length) + "\n"
    skill_md = write_skill(root, "old", description=STUB_DESCRIPTION, body=body)
    assert skill_guard.is_rename_stub(skill_md.parent, "new") is expected


def test_is_rename_stub_requires_a_readable_header(root):
    """Return false for a missing skill file or a file without a header."""
    folder = root / "old"
    folder.mkdir()
    assert skill_guard.is_rename_stub(folder, "new") is False
    (folder / "SKILL.md").write_text("See new.\n", encoding="utf-8")
    assert skill_guard.is_rename_stub(folder, "new") is False
