"""The a11y contract in ``docs/ACCESSIBILITY.md`` says what the tests do (#1058).

The ``ensuring-accessibility`` skill's ``audit`` runs the contract's ``guard:``
rows and trusts the rest. These hold the block to the repo: it parses, every row
names a tracked test file, every ``ship`` row is something ``scripts/pre-ship.sh``
runs, axe runs the tags of the stated target, and every shell script is either
in the CLI tier or named in the doc as left out.
"""

import importlib.util
import re
import shlex
import subprocess
from pathlib import Path

import pytest

from tests import vendor_skills
from tests.a11y.conftest import SCRIPTS
from tests.api.admin import axe

# Reads the vendored tree: runs on a skills-vendor/ bump's commit too (#751).
pytestmark = [
    pytest.mark.vendored,
    pytest.mark.skipif(not vendor_skills.vendor_skills_present(), reason=vendor_skills.SKIP_REASON),
]

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "ensuring-accessibility"
DOC = ROOT / "docs" / "ACCESSIBILITY.md"
WRAPPER = ROOT / "scripts" / "pre-ship.sh"


def _entries(key: str) -> list[list[str]]:
    """The contract's ``key`` lines as the skill's own reader prints them."""
    result = subprocess.run(
        ["bash", str(SKILL / "scripts" / "read-contract.sh")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    rows = [line.split("\t") for line in result.stdout.splitlines()]
    return [row[1:] for row in rows if row[0] == key]


def _tracked(*paths: str) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "--", *paths], cwd=ROOT, capture_output=True, text=True, check=True
    )
    return out.stdout.splitlines()


def _test_paths(command: str) -> list[str]:
    return [word for word in shlex.split(command) if word.startswith("tests/")]


def test_axe_runs_the_tags_of_the_stated_target():
    [[target]] = _entries("target")
    spec = importlib.util.spec_from_file_location(
        "a11y_axe_check", SKILL / "assets" / "guard" / "axe_check.py"
    )
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    assert axe.AXE_TAGS == helper.tags_for(target)


def test_every_guard_names_tracked_tests():
    guards = _entries("guard")
    assert {tier for tier, _, _ in guards} == {
        "lint",
        "contrast",
        "render",
        "browser",
        "interaction",
        "other",
    }
    for tier, _, command in guards:
        paths = _test_paths(command)
        assert paths, f"the {tier} guard names no test: {command}"
        for path in paths:
            assert _tracked(path) or (ROOT / path).is_file(), f"{tier}: {path} is gone"


def test_every_ship_guard_runs_in_the_ship_gate():
    """The wrapper's two ``run_tier`` lines reach each ship row's files."""
    runs = re.findall(r"^run_tier \w+ (\S+) -m (\w+)$", WRAPPER.read_text(), re.MULTILINE)
    assert runs, "re-anchor: scripts/pre-ship.sh has no run_tier line"
    for tier, runs_at, command in _entries("guard"):
        if runs_at != "ship":
            continue
        marker = shlex.split(command)[-1]
        for path in _test_paths(command):
            assert any(path.startswith(root) and marker == m for root, m in runs), (
                f"the {tier} guard's {path} (-m {marker}) is in no run_tier line"
            )


def test_every_shell_script_is_in_the_cli_tier_or_named_as_left_out():
    section = DOC.read_text().split("## Command-line output", 1)[1].split("\n## ", 1)[0]
    scripts = _tracked("scripts/*.sh", ".skills/*.sh")
    assert scripts
    missing = [s for s in scripts if s not in SCRIPTS and f"`{s}`" not in section]
    assert missing == [], f"add to tests/a11y/conftest.py SCRIPTS, or name in the doc: {missing}"
