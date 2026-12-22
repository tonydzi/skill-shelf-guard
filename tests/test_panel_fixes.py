"""Exercise shelf reports for empty roots with and without listing access."""

import errno
import importlib.util
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
_SPEC = importlib.util.spec_from_file_location("skill_guard_panel", REPO / "scripts" / "skill_guard.py")
sg = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sg)


@pytest.fixture
def empty_root(tmp_path, monkeypatch):
    """Create an empty synthetic shelf and select the stdlib-only header parser."""
    monkeypatch.setitem(sys.modules, "yaml", None)
    root = tmp_path / "shelf"
    root.mkdir()
    return root


def test_unreadable_root_is_reported(empty_root, monkeypatch):
    """Guard against reporting a shelf as clean when its directory cannot be listed."""
    original_listdir = os.listdir

    def listdir(path="."):
        """Deny listing the synthetic shelf and delegate all other calls."""
        if not isinstance(path, int) and os.fsdecode(path) == str(empty_root):
            raise PermissionError(errno.EACCES, "Permission denied", str(empty_root))
        return original_listdir(path)

    monkeypatch.setattr(os, "listdir", listdir)

    report = sg.run_checks([empty_root])

    assert report["ok"] is False
    assert report["skills"] == 0
    assert [(f["rule"], f["root"], f["path"]) for f in report["findings"]] == [
        ("root.unreadable", str(empty_root), str(empty_root)),
    ]


def test_readable_empty_root_is_clean(empty_root):
    """Guard a clean report for a readable shelf that genuinely has no skills."""
    report = sg.run_checks([empty_root])

    assert report["ok"] is True
    assert report["skills"] == 0
    assert report["findings"] == []
