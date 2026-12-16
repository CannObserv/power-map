"""`.skills/pr_merge` is `on-green`: a `shipping-work` ship merges its own PR on green CI.

The operator's decision, 2026-12-16 (#1023, gregoryfoster/skills#760). With the
knob, `shipping-work`'s `pr-merge.sh merge` waits until every check on the PR's
head is green twice running, then merges with `--match-head-commit`. The pull
into the main checkout (production's `WorkingDirectory=`) still waits on
`pr-merge.sh wait-main`, which needs a push-triggered check on the merge commit;
`gate.yml` has none, so that step asks first (exit 3) until #1025 adds one.

Like `.skills/merge_mode`, the skill reads the knob from the **primary**
checkout, so from a worktree `pr-merge.sh mode` answers about `main`. The seam
test runs the vendored reader against a throwaway repo carrying this branch's
knob, so a grammar change upstream reds here rather than at the next ship.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests import vendor_skills

# Reads the vendored tree: runs on a skills-vendor/ bump's commit too (#751).
pytestmark = pytest.mark.vendored

REPO_ROOT = Path(__file__).resolve().parent.parent
KNOB = REPO_ROOT / ".skills" / "pr_merge"
READER = REPO_ROOT / "skills" / "shipping-work" / "scripts" / "pr-merge.sh"

vendor_only = pytest.mark.skipif(
    not vendor_skills.vendor_skills_present(),
    reason=vendor_skills.SKIP_REASON,
)


def _git_env() -> dict[str, str]:
    """The environment with `GIT_*` scrubbed: pre-commit's `GIT_DIR` beats `-C`."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def test_the_knob_is_on_green() -> None:
    """One word, `on-green`; blank lines and whole-line `#` comments are its only extras."""
    assert KNOB.is_file(), f"missing {KNOB.relative_to(REPO_ROOT)}"
    words = [
        word
        for line in KNOB.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
        for word in line.split()
    ]
    assert words == ["on-green"], f".skills/pr_merge should read exactly 'on-green', got {words!r}"


@vendor_only
def test_the_vendored_reader_answers_on_green(tmp_path: Path) -> None:
    """`pr-merge.sh mode` parses this branch's knob and prints `on-green`.

    A throwaway primary checkout, because the reader resolves the first
    `git worktree list` entry, and from a worktree that is `main`.
    """
    (tmp_path / ".skills").mkdir()
    shutil.copy2(KNOB, tmp_path / ".skills" / "pr_merge")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, env=_git_env())

    proc = subprocess.run(
        ["bash", str(READER), "mode"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env=_git_env(),
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, f"exit {proc.returncode}\n{proc.stdout}{proc.stderr}"
    assert proc.stdout.strip() == "on-green", proc.stdout
