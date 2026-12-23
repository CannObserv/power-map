"""This repo's deploy hooks, run through its installed core (deploying-releases, #640).

Written once by deploying-releases' ``install.sh --harness``; the repo owns it
after. ``deploy_harness.py`` beside it is the installed harness, never edited
here: it builds a throwaway origin, checkout, deploy root and host from this
repo's own tree, with stubs for systemd, sudo, uv and GitHub, and runs
``scripts/deploy.sh`` there with these hooks.

The hooks under test are ``scripts/deploy_hooks.sh``'s (#1028). The release's
``scripts/pre-restart-check.sh`` and ``scripts/apply-schema.sh`` run for real,
down to the interpreter: ``FAKE_PYTHON`` stands in for the release's
``.venv/bin/python``, logs each probe and apply, and plays an outage
(``FAKE_DB_DOWN``), a failed migration (``FAKE_SCHEMA_FAIL_ON``) or a module
that does not import (``FAKE_NO_MODULE``).

**No case may reach a real database.** Those two scripts read
``/etc/power-map/.env`` by default, which is production, so :func:`deploy`
always passes a throwaway env file and state directory; ``FAKE_PYTHON`` never
connects anyway. Linux only, as the core is: elsewhere these skip, loudly, and
``GNUBIN_REQUIRED=1`` makes that a failure (``gate.yml`` sets it).
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
HARNESS = HERE / "deploy_harness.py"
MARK_SHA = "# deploying-releases-harness-sha256: "


def _load():
    """By path, so no package layout under tests/ is assumed."""
    spec = importlib.util.spec_from_file_location("deploy_harness", HARNESS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


deploy_harness = _load()


FAKE_PYTHON = r"""#!/usr/bin/env bash
echo "python $PWD $*" >> "$FAKE_LOG"
while [[ "$1" == -I || "$1" == -B ]]; do shift; done
case "$1" in
  -c)
    [[ -n "${FAKE_NO_MODULE:-}" && " $* " == *" $FAKE_NO_MODULE "* ]] && exit 1
    cat REVISION 2>/dev/null || echo dev ;;
  -)
    if [[ -n "${POWER_MAP_PROBE_TIMEOUT:-}" ]]; then
      echo "probe $(cat REVISION) $POWER_MAP_TARGET_DSN" >> "$FAKE_LOG"
      [[ -z "${FAKE_DB_DOWN:-}" ]] || exit 3
    else
      echo "apply $(cat REVISION) $POWER_MAP_TARGET_DSN" >> "$FAKE_LOG"
      [[ "$(cat REVISION)" != "${FAKE_SCHEMA_FAIL_ON:-none}" ]] || exit 1
    fi ;;
esac
exit 0
"""

# Port 1 refuses; the names say which variable each came from.
APP_DSN = "postgresql://app:x@127.0.0.1:1/from_file"
MIGRATIONS_DSN = "postgresql://migrations:x@127.0.0.1:1/from_file"
STRAY_DSN = "postgresql://stray:x@127.0.0.1:1/from_the_shell"


@pytest.fixture
def harness(tmp_path):
    h = deploy_harness.Harness(REPO, tmp_path)
    h.stub("fake-python", FAKE_PYTHON)
    h.health("http://127.0.0.1:8000/health", "power-map.service")
    h.health("http://127.0.0.1:8000/ready", "power-map.service")
    (tmp_path / "env").write_text(
        f"DATABASE_URL={APP_DSN}\nMIGRATIONS_DATABASE_URL={MIGRATIONS_DSN}\n"
    )
    (tmp_path / "lib").mkdir()
    yield h
    h.cleanup()


def deploy(h, *args: str, **fake: str):
    """A deploy that can read only this test's env file and state directory."""
    return h.deploy(
        *args,
        **{
            "POWER_MAP_ENV_FILE": str(h.tmp / "env"),
            "POWER_MAP_STATE_DIR": str(h.tmp / "lib"),
            # What an operator's shell may export; the host's file must win.
            "DATABASE_URL": STRAY_DSN,
            "MIGRATIONS_DATABASE_URL": STRAY_DSN,
            **fake,
        },
    )


def said(result) -> str:
    return result.stdout + result.stderr


def schema_calls(h) -> list[str]:
    """Every probe and apply, as ``<kind> <build> <dsn>``."""
    return [c for c in h.calls() if c.startswith(("probe ", "apply "))]


def record(h) -> str:
    path = h.tmp / "lib" / "schema_revision"
    return path.read_text() if path.exists() else ""


def long_running(h) -> list[str]:
    """The enabled services the core restarts: not a template, not a oneshot."""
    return [
        name
        for name in h.enabled()
        if name.endswith(".service")
        and "@" not in name
        and "Type=oneshot" not in (h.installed(name) or "").splitlines()
    ]


def test_the_harness_is_unedited():
    text = HARNESS.read_text()
    match = re.search(rf"^{re.escape(MARK_SHA)}(\w+)$", text, flags=re.M)
    assert match, "deploy_harness.py has no marker: run install.sh --harness"
    zeroed = text.replace(match.group(0), MARK_SHA + "0" * 64, 1)
    assert hashlib.sha256(zeroed.encode()).hexdigest() == match.group(1), (
        "tests/deploy/deploy_harness.py was edited by hand: raise the change on "
        "gregoryfoster/skills, then install.sh --harness"
    )


def test_a_deploy_of_main_verifies(harness):
    result = deploy(harness)
    assert result.returncode == 0, said(result)
    build = harness.build(harness.main[-1])
    assert harness.target() == f"releases/{build}"
    assert harness.target("dev") is None
    # Probed as the app, then applied as the migrations user, from the release,
    # with the host's own settings.
    assert schema_calls(harness) == [f"probe {build} {APP_DSN}", f"apply {build} {MIGRATIONS_DSN}"]
    assert record(harness) == harness.main[-1] + "\n"


def test_the_build_adds_dbt_and_imports_every_units_module(harness):
    assert deploy(harness, "--build-only").returncode == 0
    release = harness.release(harness.main[-1])
    (sync,) = [c for c in harness.calls() if c.startswith("uv ") and "--group mapping" in c]
    for flag in ("--locked", "--no-dev", "--link-mode copy", "--compile-bytecode"):
        assert flag in sync
    (imports,) = [c for c in harness.calls() if "importlib" in c]
    assert imports.startswith(f"python {release} ")
    names = imports.split()
    assert {"src.api.main", "dbt.cli.main", "dbt.adapters.duckdb"} <= set(names)
    modules = {
        m
        for unit in (REPO / "infra").glob("*.service")
        for m in re.findall(r"^ExecStart=.* python -m (\S+)", unit.read_text(), re.M)
    }
    assert len(modules) > 10
    assert modules <= set(names)
    assert schema_calls(harness) == []


def test_a_unit_module_that_does_not_import_refuses_the_build(harness):
    result = deploy(harness, FAKE_NO_MODULE="scripts.export_pm_tables")
    assert result.returncode == 1, said(result)
    assert "post_build_check failed" in said(result)
    assert harness.target() is None
    assert schema_calls(harness) == []


def test_an_unreachable_database_refuses_before_the_schema_and_the_switch(harness):
    result = deploy(harness, FAKE_DB_DOWN="1")
    assert result.returncode == 1, said(result)
    assert "pre_switch_check refused" in said(result)
    assert not [c for c in schema_calls(harness) if c.startswith("apply")]
    assert harness.target() is None


def test_a_failed_migration_refuses_and_records_nothing(harness):
    assert deploy(harness).returncode == 0
    before = harness.target()
    applied = record(harness)
    sha = harness.push()
    result = deploy(harness, FAKE_SCHEMA_FAIL_ON=harness.build(sha))
    assert result.returncode == 1, said(result)
    assert "migrate failed" in said(result)
    assert harness.target() == before
    assert record(harness) == applied


def test_a_rollback_leaves_the_newer_schema_alone(harness):
    assert deploy(harness).returncode == 0
    newer = harness.push()
    assert deploy(harness).returncode == 0
    harness.reset_log()
    older = harness.build(harness.main[0])
    result = deploy(harness, older)
    assert result.returncode == 0, said(result)
    assert harness.target() == f"releases/{older}"
    assert schema_calls(harness) == [f"probe {older} {APP_DSN}"]
    assert record(harness) == newer + "\n"


def test_the_recorded_commit_is_applied_again(harness):
    """The schema is idempotent: a second deploy of a build repairs a half-applied one."""
    assert deploy(harness).returncode == 0
    harness.reset_log()
    assert deploy(harness).returncode == 0
    assert [c.split()[0] for c in schema_calls(harness)] == ["probe", "apply"]


def test_a_record_that_names_no_commit_refuses_and_names_the_file(harness):
    path = harness.tmp / "lib" / "schema_revision"
    # One world, as each build takes seconds: empty, a ref, a commit nobody has.
    for content in ("", "main\n", "f" * 40 + "\n"):
        path.write_text(content)
        result = deploy(harness)
        assert result.returncode == 1, said(result)
        assert str(path) in said(result)
        assert not [c for c in schema_calls(harness) if c.startswith("apply")]
        assert harness.target() is None
        assert record(harness) == content


def test_a_commit_beside_the_applied_one_refuses(harness):
    """Neither older nor newer: its schema.sql may lack what the applied one added."""
    git = deploy_harness.git
    who = ["-c", "user.email=h@example.com", "-c", "user.name=h"]
    args = ["commit-tree", "-p", harness.main[0], "-m", "side", f"{harness.main[0]}^{{tree}}"]
    side = git(harness.checkout, *who, *args)
    (harness.tmp / "lib" / "schema_revision").write_text(side + "\n")
    harness.push()
    result = deploy(harness)
    assert result.returncode == 1, said(result)
    assert f"does not contain {side[:12]}" in said(result)
    assert not [c for c in schema_calls(harness) if c.startswith("apply")]
    assert record(harness) == side + "\n"


def test_a_missing_state_directory_refuses_before_the_schema(harness):
    missing = harness.tmp / "nowhere"
    result = deploy(harness, POWER_MAP_STATE_DIR=str(missing))
    assert result.returncode == 1, said(result)
    assert str(missing) in said(result)
    assert not [c for c in schema_calls(harness) if c.startswith("apply")]
    assert harness.target() is None


def test_a_service_that_dies_on_the_new_build_switches_back(harness):
    assert "power-map.service" in long_running(harness)
    assert deploy(harness).returncode == 0
    before = harness.target()
    sha = harness.push()
    result = deploy(harness, FAKE_DIES_ON=harness.build(sha))
    assert result.returncode == 1, said(result)
    assert harness.target() == before


def test_a_first_deploy_that_fails_puts_the_checkouts_unit_back(harness):
    """The cutover's way back (docs/plans/2026-12-22-releases.md § Cutover, 4).

    Only for the plain form: after ``--no-restart`` the link already names the build,
    so a failed ``--verify`` has nothing to put back and exits 4.
    """
    unit = harness.unit_dir / "power-map.service"
    old = unit.read_text().replace(f"{harness.root}/live", str(harness.checkout))
    unit.write_text(old)
    result = deploy(harness, FAKE_DIES_ON=harness.build(harness.main[-1]))
    assert result.returncode == 1, said(result)
    assert harness.installed("power-map.service") == old
    assert harness.target() is None
    assert harness.active("power-map.service")


def test_an_api_that_is_up_but_not_ready_does_not_verify(harness, tmp_path):
    """/health answers from the process alone; /ready is the database's half.

    The fake is down for both builds, as an outage after the switch is, so the
    old one doesn't verify either: exit 4, with the link put back.
    """
    assert deploy(harness).returncode == 0
    before = harness.target()
    harness.push()
    health = tmp_path / "fake" / "health.tsv"
    health.write_text("".join(ln for ln in health.open() if "/ready" not in ln))
    result = deploy(harness)
    assert result.returncode == 4, said(result)
    assert "/ready did not answer" in said(result)
    assert harness.target() == before


def test_the_new_drift_timer_is_installed_but_not_enabled(harness):
    """ENABLE_NEW is empty: a new timer is enabled by hand, on the operator's word (#1028)."""
    harness.uninstall("power-map-drift.timer")
    harness.uninstall("power-map-drift.service")
    result = deploy(harness)
    assert result.returncode == 0, said(result)
    assert harness.installed("power-map-drift.timer")
    assert "power-map-drift.timer" not in harness.enabled()
