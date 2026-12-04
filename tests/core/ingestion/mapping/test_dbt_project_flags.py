"""The flags dbt resolves for the mapping project (#961).

Read the way dbt itself reads them — `dbt.cli.flags.Flags` over the same
`--project-dir` / `--profiles-dir` that `run_dbt` passes — not as a YAML key, so
a misspelt or relocated flag fails here even though the file still "has" it.
Resolving flags builds nothing, so this module carries no `dbt` marker.
"""

import pytest

pytest.importorskip("dbt.adapters.duckdb")

from dbt.cli.flags import Flags, args_to_context  # noqa: E402

from src.core.ingestion.mapping import PROJECT_DIR  # noqa: E402

# Either one beats the project's `flags:` block (dbt/cli/flags.py), so a run
# that happened to export one would pass whatever dbt_project.yml says.
TRACKING_ENV = ("DO_NOT_TRACK", "DBT_SEND_ANONYMOUS_USAGE_STATS")


def _resolved_flags(subcommand: str) -> Flags:
    """The flags dbt would build for `subcommand` as `run_dbt` invokes it."""
    return Flags(
        args_to_context(
            [subcommand, "--project-dir", str(PROJECT_DIR), "--profiles-dir", str(PROJECT_DIR)]
        )
    )


@pytest.mark.parametrize("subcommand", ["build", "parse", "test"])
def test_dbt_resolves_anonymous_usage_stats_off_for_the_project(monkeypatch, subcommand):
    """#961: dbt sends usage events to dbt Labs unless the project says not to.

    The default is on, and nothing in the env files or units turns it off, so
    the project's own `flags:` block is the only thing that does.
    """
    for var in TRACKING_ENV:
        monkeypatch.delenv(var, raising=False)

    assert _resolved_flags(subcommand).SEND_ANONYMOUS_USAGE_STATS is False
