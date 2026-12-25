"""This repo's half of the CLI a11y tier (#1058).

``test_a11y_cli.py`` beside it is the ensuring-accessibility skill's, copied
unedited: re-copy it, never patch it. The fixtures here are ours. The other a11y
tiers live in ``tests/api/admin/``; ``docs/ACCESSIBILITY.md`` lists them all.
"""

import pytest

# Every shell script that answers --help. The four that don't are listed in
# docs/ACCESSIBILITY.md § Command-line output.
SCRIPTS = [
    ".skills/doctor.sh",
    "scripts/apply-schema.sh",
    "scripts/claude-system.sh",
    "scripts/deploy.sh",
    "scripts/pre-restart-check.sh",
    "scripts/pre-ship.sh",
    "scripts/worktree-setup.sh",
]


@pytest.fixture
def a11y_cli_commands():
    """``{name: argv}``; the test appends ``--help``, which none of them acts on."""
    return {script: ["bash", script] for script in SCRIPTS}


@pytest.fixture
def a11y_cli_skip():
    """``[project.scripts]`` entries that can't answer ``--help``: we have none."""
    return {}
