"""Each script a unit runs writes under the unit's StateDirectory= (#1028).

``src/core/state.py`` has its own tests; this one crosses the seam to the scripts.
"""

import pytest

pytest.importorskip("duckdb")

from scripts import (  # noqa: E402
    apply_desired_state,
    audit_schema_constraint_parity,
    build_desired_state,
    export_pm_tables,
    pull_datasets,
)


@pytest.mark.parametrize(
    ("module", "written"),
    [
        (pull_datasets, ["usa_wa_snapshots"]),
        (export_pm_tables, ["usa_wa_snapshots"]),
        (build_desired_state, ["usa_wa_snapshots", "desired_state", "mapping.duckdb"]),
        (apply_desired_state, ["desired_state", "applier"]),
        (audit_schema_constraint_parity, ["schema_parity/reference_ahead.json"]),
    ],
    ids=lambda v: getattr(v, "__name__", ""),
)
def test_every_unit_that_writes_defaults_to_the_state_directory(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], module, written
):
    """A default left on ``data/`` fails on a read-only release, on the host only."""
    monkeypatch.setenv("STATE_DIRECTORY", "/var/lib/power-map")
    monkeypatch.setenv("COLUMNS", "400")
    monkeypatch.setattr("sys.argv", [module.__name__, "--help"])
    with pytest.raises(SystemExit) as stop:
        module.main()
    assert stop.value.code == 0
    out = capsys.readouterr().out
    for name in written:
        assert f"default /var/lib/power-map/{name}" in out, name
