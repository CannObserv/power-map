"""The docs-only gate (#893): four always_run test hooks skip a docs-only commit.

The gate runs as the hook does, a subprocess in this repo, with ``GIT_DIR`` and
``GIT_INDEX_FILE`` pointing at a throwaway repo: that is how ``git commit``
hands the index it is committing to a hook. The sweeps below are why skipping is
safe: no JS or bats test reads a doc, and every vendored pytest module that does
is one the routed ``pytest`` hook runs on a docs-only commit anyway.
"""

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts import commit_tests as ct

ROOT = Path(__file__).resolve().parents[2]
TESTS = ROOT / "tests"
RAN = "gate-test: the command ran"
COMMAND = [sys.executable, "-c", f"print({RAN!r})"]


def _clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return env | {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args], env=_clean_env(), check=True, capture_output=True
    )


def _write(repo: Path, rel: str, text: str = "x\n") -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A committed repo holding a doc, a JS file and a shell script."""
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    for rel in ("docs/TESTING.md", "README.md", "src/static/js/app.js", "scripts/x.sh"):
        _write(repo, rel)
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "init")
    return repo


def _gate(repo: Path, *command: str) -> subprocess.CompletedProcess[str]:
    """Run the gate from this repo's root, reading ``repo``'s index."""
    env = _clean_env() | {
        "GIT_DIR": str(repo / ".git"),
        "GIT_INDEX_FILE": str(repo / ".git" / "index"),
    }
    return subprocess.run(
        [sys.executable, "-m", "scripts.docs_only_gate", *(command or COMMAND)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
    )


# --- what a staged set does --------------------------------------------------


def test_a_docs_only_commit_skips_the_command(repo: Path):
    _write(repo, "docs/TESTING.md", "changed\n")
    _write(repo, "docs/new.md")
    _git(repo, "add", ".")
    result = _gate(repo)
    assert result.returncode == 0, result.stderr
    assert RAN not in result.stdout
    assert "docs-only" in result.stdout  # the skip is said, not silent


def test_a_doc_with_code_runs_the_command(repo: Path):
    _write(repo, "docs/TESTING.md", "changed\n")
    _write(repo, "src/static/js/app.js", "changed\n")
    _git(repo, "add", ".")
    result = _gate(repo)
    assert result.returncode == 0, result.stderr
    assert RAN in result.stdout


@pytest.mark.parametrize("deleted", ["src/static/js/app.js", "scripts/x.sh"])
def test_a_deletion_only_commit_runs_the_command(repo: Path, deleted: str):
    """pre-commit's own staged list drops deletions (#752); the gate's does not."""
    _git(repo, "rm", "-q", deleted)
    assert RAN in _gate(repo).stdout


def test_nothing_staged_runs_the_command(repo: Path):
    """A manual ``pre-commit run`` and CI's ``--all-files`` stage nothing."""
    assert RAN in _gate(repo).stdout


def test_a_rename_from_a_doc_to_code_runs_the_command(repo: Path):
    _git(repo, "mv", "README.md", "src/static/js/readme.js")
    assert RAN in _gate(repo).stdout


def test_the_commands_exit_code_is_the_hooks(repo: Path):
    _write(repo, "scripts/x.sh", "changed\n")
    _git(repo, "add", ".")
    result = _gate(repo, sys.executable, "-c", "raise SystemExit(3)")
    assert result.returncode == 3


def test_no_command_is_a_usage_error(repo: Path):
    result = subprocess.run(
        [sys.executable, "-m", "scripts.docs_only_gate"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "usage" in result.stderr.lower()


# --- why a docs-only commit can skip them ------------------------------------

# Comments name docs (the Vitest conventions, design docs); reading one is code.
# Strings match first and are kept, so a `/*` or `//` inside one opens no comment.
JS_STRING_OR_COMMENT = re.compile(
    r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|/\*.*?\*/|//[^\n]*""",
    re.S,
)
SH_COMMENT = re.compile(r"^\s*#.*$", re.M)
# A line naming a doc inside a temp fixture (a README.md the fixture writes);
# helpers.bash's `src` is a temp submodule, and only its own SKILL.md.
SH_FIXTURE = re.compile(r"\$\{?(FAKE_\w+|BATS_TEST_TMPDIR)\b|\$\{?src\b.*\bSKILL\.md\b")
SH_REPO = re.compile(r"repo_root|\$\{?(ROOT|REPO_ROOT|PROJECT_ROOT)\b")


def _js_doc_reads(text: str) -> list[str]:
    code = JS_STRING_OR_COMMENT.sub(lambda m: m.group(1) or "", text)
    return [line for line in code.splitlines() if ct.DOC_READ.search(line)]


def _sh_doc_reads(text: str) -> list[str]:
    code = SH_COMMENT.sub("", text)
    return [
        line
        for line in code.splitlines()
        if ct.DOC_READ.search(line) and (SH_REPO.search(line) or not SH_FIXTURE.search(line))
    ]


@pytest.mark.parametrize(
    "text",
    [
        'const md = fs.readFileSync("docs/UI.md", "utf8");',
        "const p = path.join(root, 'docs', 'UI.md');",
        "load(`${ROOT}/AGENTS.md`); // a trailing comment",
        # A /* inside a string opens no comment (eslint-config.test.js names `vitest/*`).
        "it('enables every vitest/* rule', () => {\n  read('docs/UI.md');\n});\n/* later */",
        "const url = 'http://example.invalid'; read('docs/UI.md');",
    ],
)
def test_the_js_sweep_sees_a_doc_read(text: str):
    assert _js_doc_reads(text)


def test_the_js_sweep_ignores_comments():
    text = "/**\n * Contract: docs/UI_TABLES.md\n */\n// see docs/TESTING.md\n  // docs/X.md\n"
    assert not _js_doc_reads(text)


@pytest.mark.parametrize(
    "text",
    [
        'run cat "$(repo_root)/docs/TESTING.md"',
        'grep -q x "$ROOT/AGENTS.md"',
        'cp "$(repo_root)/README.md" "$FAKE_MAIN/"',  # a repo doc, copied into a fixture
        "grep -c x docs/SKILLS.md",
        'cat "$src/AGENTS.md"',  # `src` exempts only the fixture's own SKILL.md
    ],
)
def test_the_sh_sweep_sees_a_doc_read(text: str):
    assert _sh_doc_reads(text)


def test_the_sh_sweep_ignores_comments_and_fixture_docs():
    text = '# see docs/TESTING.md\n: > "$FAKE_MAIN/README.md"\ngit -C "$src" add SKILL.md\n'
    assert not _sh_doc_reads(text)


def _offenders(paths: list[Path], reads) -> dict[str, list[str]]:
    found = {str(p.relative_to(ROOT)): reads(p.read_text()) for p in paths}
    return {k: v for k, v in found.items() if v}


def test_no_js_test_reads_a_doc():
    """Why vitest skips a docs-only commit. A test that starts reading a doc
    needs vitest off the gate, or the gate taught that doc."""
    files = sorted((TESTS / "js").rglob("*.js"))
    assert files, "the sweep matched nothing"
    assert not _offenders(files, _js_doc_reads)


def test_no_bats_test_reads_a_doc():
    """Why bats and bats-vendored skip a docs-only commit. A text match over the
    suite, helpers and stubs: it does not follow a script a test runs (#893
    traced each one; none reads a doc)."""
    files = sorted(p for p in (TESTS / "sh").rglob("*") if p.is_file())
    assert files, "the sweep matched nothing"
    assert not _offenders(files, _sh_doc_reads)


def _hook_argv(hook_id: str) -> list[str]:
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    (hook,) = [h for r in config["repos"] for h in r["hooks"] if h["id"] == hook_id]
    return shlex.split(hook["entry"])


def test_every_vendored_doc_reader_runs_in_the_routed_pytest_on_a_docs_only_commit():
    """pytest-vendored skips a docs-only commit; its modules that read docs still
    run there, through the router's doc readers (#890)."""
    listed = {w for w in _hook_argv("pytest-vendored") if w.endswith(".py")}
    reading = {m for m in listed if ct.DOC_READ.search((ROOT / m).read_text())}
    assert reading, "the sweep matched nothing"
    plan = ct.plan(["docs/TESTING.md"], ROOT)
    assert plan is not None
    assert not reading - set(plan[2:])
