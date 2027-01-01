"""Tests for tools_catalog.toml, scripts/build_tool_directory.py, and tools.html."""

import subprocess
from pathlib import Path

from scripts import build_tool_directory

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = str(REPO_ROOT / "scripts" / "build_tool_directory.py")


def test_cli_help_and_version_outside_repo(tmp_path):
    """ADR 0040: --version and --help run directly from outside the repo."""
    ver = subprocess.run([SCRIPT, "--version"], cwd=tmp_path,
                         capture_output=True, text=True, check=False)
    assert ver.returncode == 0
    assert "build_tool_directory.py" in ver.stdout

    hlp = subprocess.run([SCRIPT, "--help"], cwd=tmp_path,
                         capture_output=True, text=True, check=False)
    assert hlp.returncode == 0
    assert "--check" in hlp.stdout


def test_catalog_valid_and_complete():
    catalog = build_tool_directory.load_catalog(REPO_ROOT / "tools_catalog.toml")
    assert build_tool_directory.validate_catalog(REPO_ROOT, catalog) == []


def test_tools_html_matches_catalog():
    rc = build_tool_directory.main(["--check"])
    assert rc == 0


def test_find_uncatalogued_scripts_flags_missing(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "new_tool.py").write_text("#!/usr/bin/env python3\n",
                                                      encoding="utf-8")
    catalog = {"topic": [{"id": "wifi", "name": "Wi-Fi"}], "tool": []}
    missing = build_tool_directory.find_uncatalogued_scripts(tmp_path, catalog)
    assert missing == ["scripts/new_tool.py"]


def test_root_indexes_another_repo_and_its_listed_folders(tmp_path):
    (tmp_path / "extra").mkdir()
    (tmp_path / "extra" / "a.py").write_text("", encoding="utf-8")
    catalog = tmp_path / "tools_catalog.toml"
    catalog.write_text('[meta]\nfolders = ["extra"]\n', encoding="utf-8")
    assert build_tool_directory.main(["--root", str(tmp_path)]) == 1
    catalog.write_text(
        '[meta]\nfolders = ["extra"]\nrebuild = "made-up --root ."\n'
        '[[topic]]\nid = "t"\nname = "T"\n'
        '[[tool]]\nid = "a"\ntopic = "t"\nname = "A"\npath = "extra/a.py"\n',
        encoding="utf-8")
    assert build_tool_directory.main(["--root", str(tmp_path)]) == 0
    assert "made-up --root ." in (tmp_path / "tools.html").read_text(
        encoding="utf-8")
