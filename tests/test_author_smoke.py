"""Author smoke tests: the repository lints itself and the two parsers agree on a mixed shelf.

These are the author's own extra checks. The main suite in test_skill_guard.py was written by a
different model vendor. Everything runs on synthetic folders in tmp_path or on this repository's
own `skills/` folder; the real home directory is never read.
"""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("skill_guard_smoke", REPO / "scripts" / "skill_guard.py")
sg = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sg)


def write_skill(root, folder, header, body="# Body\n"):
    """Create <root>/<folder>/SKILL.md from header lines (without the --- delimiters) and a body."""
    path = root / folder / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n" + header + "\n---\n" + body, encoding="utf-8")
    return path


@pytest.fixture(params=["fallback", "pyyaml"])
def yaml_mode(request, monkeypatch):
    """Run a test once with PyYAML blocked and once with it (skipped when PyYAML is absent)."""
    if request.param == "fallback":
        monkeypatch.setitem(sys.modules, "yaml", None)
    else:
        pytest.importorskip("yaml")
    return request.param


def test_repository_own_skill_is_clean(yaml_mode):
    """Guards that the skill shipped in this repository passes its own linter in both parser modes."""
    report = sg.run_checks([REPO / "skills"])
    assert report["skills"] == 1
    assert report["findings"] == []
    assert report["yaml"] == yaml_mode


def test_manifests_agree_on_name_and_version():
    """Guards that every plugin manifest names this repository and the same version as the script."""
    for rel in (".claude-plugin/plugin.json", ".codex-plugin/plugin.json", "gemini-extension.json"):
        data = json.loads((REPO / rel).read_text(encoding="utf-8"))
        assert data["name"] == "skill-shelf-guard"
        assert data["version"] == sg.VERSION


def test_both_parsers_report_the_same_rules_on_a_mixed_shelf(tmp_path, monkeypatch):
    """Guards that the fallback parser and PyYAML flag the same (skill, rule) pairs on common defects."""
    pytest.importorskip("yaml")
    good = "description: A perfectly ordinary description of a skill."
    write_skill(tmp_path, "clean", "name: clean\n" + good)
    write_skill(tmp_path, "dup", "name: dup\n" + good + "\nname: dup")
    write_skill(tmp_path, "nested", "name: nested\n" + good + "\nmetadata:\n  a: 1\n  a: 2")
    write_skill(tmp_path, "colon", "name: colon\ndescription: Use for: things that break strict parsers")
    write_skill(tmp_path, "tabbed", "name: tabbed\n" + good + "\nmetadata:\n\ta: 1")
    write_skill(tmp_path, "mismatch", "name: other-name\n" + good)
    write_skill(tmp_path, "block", "name: block\ndescription: >\n  Folded text with key: value inside\n  and more.")

    def rules():
        """Set of (skill, rule) pairs of a fresh run."""
        return {(f["skill"], f["rule"]) for f in sg.run_checks([tmp_path])["findings"]}

    with_yaml = rules()
    monkeypatch.setitem(sys.modules, "yaml", None)
    without_yaml = rules()
    assert with_yaml == without_yaml
    assert ("clean", "frontmatter.duplicate-key") not in with_yaml
    assert {s for s, _ in with_yaml} == {"dup", "nested", "colon", "tabbed", "mismatch"}


def test_env_switch_forces_fallback(tmp_path, monkeypatch):
    """Guards that SKILL_GUARD_NO_YAML=1 selects the standard-library parser."""
    monkeypatch.setenv("SKILL_GUARD_NO_YAML", "1")
    write_skill(tmp_path, "clean", "name: clean\ndescription: A perfectly ordinary description of a skill.")
    assert sg.run_checks([tmp_path])["yaml"] == "fallback"
