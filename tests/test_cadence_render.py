"""The installed context-cadence workflow is what its renderer writes (#1037).

`curating-context`'s `install-cadence.sh` renders
`.github/workflows/context-cadence.yml` once; the repo commits the result. A
skills-vendor/ bump that changes the template leaves the committed file behind
until someone re-runs the renderer. The refresh hook does run `--check` after a
merged bump (gregoryfoster/skills#647), but it reports only to session-start
stderr, `.git/skills-update.log` and the body of a PR it opens itself. Between
12-04 and 12-18 that report fired four times and nobody acted: the workflow
fell 119 lines behind, its standing PR still claiming a GITHUB_TOKEN PR starts
no runs after gregoryfoster/skills#751 corrected it.

So this reds instead. The `gate` job checks out the submodule recursively, so a
refresh PR is tested against the template it bumps to: a bump that changes the
render fails here until the re-render rides in the same PR. In `pr` merge mode
the hook builds the bump with `git commit-tree` and never checks it out, so no
pre-commit stage on the host runs the new renderer; the red lands on the PR,
not on the host's refresh. Measured over 11-23..12-17: 2 of 14 bumps changed
the render (#960, #1014).

**What is read: the `re-render:` line, and only its first word.**
- `none` passes. `behind`, `unknown` (the renderer's own `--print` failed) and
  a missing line (`workflow: MISSING`) fail.
- The exit code is not the signal. `--check` exits 3 in a fresh clone because
  the `ours` / `context-counts` merge drivers are per-clone `git config`, which
  CI's checkout lacks; it exits 0 in the main checkout while `behind`. Both are
  read for the line, as the refresh hook reads them. Any other exit fails.
- The other lines are not read: they judge per-clone state, not the render.

**Submodule absent:** skipped locally (conftest's red banner says the vendored
guards did not run), but failed under `GITHUB_ACTIONS`, where `gate`'s checkout
must have it — a skip there would hide exactly what this guards.

Fix when red: on the branch, `bash
skills-vendor/gregoryfoster-skills/skills/curating-context/scripts/install-cadence.sh`,
review the diff, commit it with the bump. docs/SKILLS.md § Auto-refresh hook.
"""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests import vendor_skills

# Reads the vendored tree: runs on a skills-vendor/ bump's commit too (#751).
pytestmark = pytest.mark.vendored

REPO_ROOT = Path(__file__).resolve().parent.parent
RENDERER = (
    vendor_skills.VENDOR_ROOT / "skills" / "curating-context" / "scripts" / "install-cadence.sh"
)
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "context-cadence.yml"
MERGE_MODE = REPO_ROOT / ".skills" / "merge_mode"

#: The value is the first word after the label; the line wraps onto
#: continuation lines that this never reads.
_RE_RENDER = re.compile(r"^re-render:\s+(\S+)", re.M)

#: 0, or 3 for a clone missing its per-clone merge drivers (or the workflow).
READABLE_EXITS = frozenset({0, 3})

CANNED_NONE = (
    "checkout pin:       yes (the template's SHA pin, v7.0.1 (3d3c42e5aac5))\n"
    "re-render:          none (a re-render writes the installed file back)\n"
    "merge mode:         pr (one standing PR from context/weekly-measurement)\n"
)
CANNED_BEHIND = (
    "re-render:          behind — a re-render rewrites 119 line(s) of the\n"
    "                    installed workflow. Run install-cadence.sh\n"
    "                    and review the diff before committing it.\n"
    "ours merge driver:  MISSING — `ours` is not a driver git defines\n"
)
CANNED_UNKNOWN = (
    "re-render:          unknown — install-cadence.sh --print exited 2,\n"
    "                    so what a re-render writes can't be compared.\n"
)
CANNED_MISSING = "workflow:           MISSING (.github/workflows/context-cadence.yml)\n"


def re_render_state(check_output: str) -> str | None:
    """The first word of `--check`'s `re-render:` line, or None when it has none."""
    match = _RE_RENDER.search(check_output)
    return match.group(1) if match else None


def require_renderer(renderer: Path = RENDERER) -> None:
    """Skip when the renderer is absent locally; fail when it is absent in CI."""
    if renderer.is_file():
        return
    if os.environ.get("GITHUB_ACTIONS") == "true":
        pytest.fail(f"{renderer} is missing in CI — gate's checkout must init the submodule")
    pytest.skip(vendor_skills.SKIP_REASON)


def _git_env() -> dict[str, str]:
    """The environment with GIT_* scrubbed: under pre-commit GIT_DIR beats cwd."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def run_check(root: Path = REPO_ROOT, *, isolated: bool = False) -> tuple[int, str]:
    """Run the renderer's `--check` in `root`, which it reads as the repo.

    `isolated` hides the global and system git config. The renderer reads the
    merge drivers with `git config --get`, which sees `~/.gitconfig`: a host
    defining them there exits 0 where a fresh CI clone exits 3.
    """
    env = _git_env()
    if isolated:
        env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    proc = subprocess.run(
        ["bash", str(RENDERER), "--check"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return proc.returncode, proc.stdout + proc.stderr


def assert_current(rc: int, output: str) -> None:
    """The guard's verdict on one `--check` run."""
    assert rc in READABLE_EXITS, f"install-cadence.sh --check exited {rc}:\n{output}"
    state = re_render_state(output)
    assert state == "none", (
        f"re-render: {state or '(no line)'} — .github/workflows/context-cadence.yml "
        "is not what the vendored install-cadence.sh renders. On this branch run "
        "`bash skills-vendor/gregoryfoster-skills/skills/curating-context/scripts/"
        "install-cadence.sh`, review the diff and commit it (#1037).\n"
        f"--check exited {rc}:\n{output}"
    )


@pytest.mark.parametrize(
    ("output", "state"),
    [
        (CANNED_NONE, "none"),
        (CANNED_BEHIND, "behind"),
        (CANNED_UNKNOWN, "unknown"),
        (CANNED_MISSING, None),
    ],
)
def test_re_render_state_reads_the_first_word(output: str, state: str | None):
    """Each value `--check` can print, and the line's absence."""
    assert re_render_state(output) == state


@pytest.mark.parametrize("rc", [0, 3])
def test_assert_current_passes_none_at_either_readable_exit(rc: int):
    """Exit 3 in a fresh clone (merge drivers MISSING) is not the signal."""
    assert_current(rc, CANNED_NONE)


@pytest.mark.parametrize(
    ("rc", "output"),
    [
        (0, CANNED_BEHIND),  # the main checkout: behind at exit 0
        (3, CANNED_BEHIND),  # a fresh clone: behind at exit 3
        (0, CANNED_UNKNOWN),
        (3, CANNED_MISSING),
        (2, CANNED_NONE),  # a crash is not a pass, whatever it printed
    ],
)
def test_assert_current_fails_everything_but_none(rc: int, output: str):
    """Only `none` passes; reading the exit code alone would pass rows 1 and 2."""
    with pytest.raises(AssertionError):
        assert_current(rc, output)


def test_absent_renderer_skips_locally(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """An uninitialised submodule in a worktree is routine: skip, banner says so."""
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    with pytest.raises(pytest.skip.Exception):
        require_renderer(tmp_path / "install-cadence.sh")


def test_absent_renderer_fails_in_ci(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """gate checks out submodules recursively; a skip there would hide the guard."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(pytest.fail.Exception):
        require_renderer(tmp_path / "install-cadence.sh")


def test_installed_workflow_is_what_the_renderer_writes():
    """The guard: `re-render: none` against the vendored template."""
    require_renderer()
    assert_current(*run_check())


def test_the_guard_fires_on_a_template_change(tmp_path: Path):
    """Proof against the real renderer: one template line off reads `behind`.

    The renderer reads the repo from its cwd's git toplevel, so the copy lives
    in a throwaway repo: the installed workflow, `.skills/merge_mode` (the render
    reads it) and `.gitattributes`. Like CI's checkout it has no per-clone merge
    drivers, so `--check` exits 3 throughout. The copy reads `none` first (the
    control: it renders as this repo does), then `behind` once a line the
    template owns is changed, as an older template's render would differ.
    Global and system git config are hidden, so a host defining the drivers
    there still reads as CI does.
    """
    require_renderer()
    subprocess.run(["git", "init", "-q", str(tmp_path)], env=_git_env(), check=True)
    for path in (WORKFLOW, MERGE_MODE, REPO_ROOT / ".gitattributes"):
        dest = tmp_path / path.relative_to(REPO_ROOT)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
    copy = tmp_path / WORKFLOW.relative_to(REPO_ROOT)

    rc, output = run_check(tmp_path, isolated=True)
    assert rc == 3, f"a clone without the merge drivers exits 3:\n{output}"
    assert_current(rc, output)

    line = "\n  pull-requests: write\n"
    text = copy.read_text()
    assert text.count(line) == 1
    copy.write_text(text.replace(line, "\n  pull-requests: read\n"))
    rc, output = run_check(tmp_path, isolated=True)

    assert rc == 3, output
    assert re_render_state(output) == "behind", output
    with pytest.raises(AssertionError):
        assert_current(rc, output)
