"""`.skills/deploy_command` names the release deploy for `shipping-work` Step 8 (#1028).

Production runs releases under `/srv/power-map`, so a pull deploys nothing and a
bare `systemctl restart` runs the old release again. The knob
(gregoryfoster/skills#345) has Step 8 offer `scripts/deploy.sh` instead of the
migrate and restart rows. It replaces `.skills/pre_restart` (#760): with a deploy
command the skill no longer runs that check, and the deploy runs it itself, as
its `pre_switch_check`.

The skill reads the knob from the **primary** checkout, so from a worktree
`run-deploy-command.sh --check` answers about `main`, not this branch. The seam
test runs the vendored reader against a throwaway repo carrying this branch's
knob instead, so a grammar change upstream reds here rather than at a ship.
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
KNOB = REPO_ROOT / ".skills" / "deploy_command"
RUNNER = REPO_ROOT / "skills" / "shipping-work" / "scripts" / "run-deploy-command.sh"
COMMAND = "setsid -w scripts/deploy.sh"

vendor_only = pytest.mark.skipif(
    not vendor_skills.vendor_skills_present(),
    reason=vendor_skills.SKIP_REASON,
)


def _git_env() -> dict[str, str]:
    """The environment with `GIT_*` scrubbed: pre-commit's `GIT_DIR` beats `-C`."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(*args: str, cwd: Path) -> str:
    who = ["-c", "user.email=t@example.com", "-c", "user.name=t"]
    return subprocess.run(
        ["git", *who, *args], cwd=cwd, capture_output=True, text=True, check=True, env=_git_env()
    ).stdout.strip()


def test_the_knob_is_the_deploy_in_its_own_session() -> None:
    """One command line. `setsid` without `-w` would report a deploy that only started."""
    lines = [
        ln for ln in KNOB.read_text().splitlines() if ln.strip() and not ln.lstrip().startswith("#")
    ]
    assert lines == [COMMAND]


def test_the_knob_it_replaces_is_gone() -> None:
    """`pre_restart` guards the restart rows this knob removes: left behind, it reads as live."""
    assert not (REPO_ROOT / ".skills" / "pre_restart").exists()


def test_the_deploy_script_is_tracked_executable() -> None:
    """The knob's grammar requires an executable, and git's mode is what ships."""
    staged = _git("ls-files", "-s", "--", "scripts/deploy.sh", cwd=REPO_ROOT).split()
    assert staged, "scripts/deploy.sh is not tracked"
    assert staged[0] == "100755", f"scripts/deploy.sh is tracked as {staged[0]}, not 100755"


@vendor_only
def test_the_vendored_reader_accepts_the_knob(tmp_path: Path) -> None:
    """`--check` prints the line it would run, the pushed SHA last, and runs nothing."""
    origin, primary = tmp_path / "origin.git", tmp_path / "primary"
    _git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    _git("init", "-q", "-b", "main", str(primary), cwd=tmp_path)
    (primary / ".skills").mkdir()
    (primary / "scripts").mkdir()
    for rel in (".skills/deploy_command", ".skills/merge_mode", "scripts/deploy.sh"):
        shutil.copy2(REPO_ROOT / rel, primary / rel)
    _git("add", "-A", cwd=primary)
    _git("commit", "-q", "-m", "x", cwd=primary)
    _git("remote", "add", "origin", str(origin), cwd=primary)
    _git("push", "-q", "-u", "origin", "main", cwd=primary)

    proc = subprocess.run(
        ["bash", str(RUNNER), "--check"],
        cwd=primary,
        capture_output=True,
        text=True,
        env=_git_env(),
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 0, f"exit {proc.returncode}\n{proc.stdout}{proc.stderr}"
    assert f"{COMMAND} {_git('rev-parse', 'HEAD', cwd=primary)}" in proc.stdout, proc.stdout
