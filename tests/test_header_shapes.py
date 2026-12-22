"""Test frontmatter shapes and conflict copies without a YAML dependency."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "skill_guard.py"
DESCRIPTION = "Use this skill when checking a sufficiently detailed example skill."


def run_guard(root):
    """Run the guard with its standard-library YAML parser."""
    env = os.environ.copy()
    env["SKILL_GUARD_NO_YAML"] = "1"
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(root)],
        capture_output=True,
        text=True,
        env=env,
    )


def make_skill(root, header):
    """Create a skill whose directory and frontmatter names match."""
    folder = root / "example"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: example\n" + header + "\n---\n\n# Example\n",
        encoding="utf-8",
    )
    return folder


def test_indented_description_is_accepted(tmp_path):
    """Accept a description written on the following indented line."""
    make_skill(tmp_path, "description:\n  " + DESCRIPTION)
    result = run_guard(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "hint,expected_code,invalid",
    [
        ("[file] [mode]", 1, True),
        ("[file, mode] # note", 0, False),
    ],
)
def test_argument_hint_shapes(tmp_path, hint, expected_code, invalid):
    """Reject trailing tokens after a flow list and accept a trailing comment."""
    make_skill(tmp_path, "description: " + DESCRIPTION + "\nargument-hint: " + hint)
    result = run_guard(tmp_path)
    output = result.stdout + result.stderr
    assert result.returncode == expected_code, output
    assert ("frontmatter.invalid-yaml" in output) == invalid


def test_conflicted_copy_is_reported(tmp_path):
    """Report a conflicted copy next to the canonical skill file."""
    folder = make_skill(tmp_path, "description: " + DESCRIPTION)
    (folder / "SKILL (Anna's conflicted copy 2026-01-01).md").write_text(
        "Conflicted copy\n", encoding="utf-8"
    )
    result = run_guard(tmp_path)
    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert "conflict.copy" in output


def test_indented_mapping_is_not_a_description(tmp_path):
    """A colon in the indented text makes it a mapping in YAML, so the description is still missing."""
    skill = tmp_path / "mapped"
    skill.mkdir()
    (skill / "SKILL.md").write_text(
        "---\nname: mapped\ndescription:\n  Use this skill when: the user asks for a report on the shelf\n---\nBody\n",
        encoding="utf-8",
    )
    script = Path(__file__).resolve().parents[1] / "scripts" / "skill_guard.py"
    result = subprocess.run([sys.executable, str(script), str(tmp_path)], capture_output=True, text=True,
                            env={**os.environ, "SKILL_GUARD_NO_YAML": "1"})
    assert result.returncode == 1, result.stdout + result.stderr
    assert "missing-description" in result.stdout
