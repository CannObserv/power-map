"""The dbt-duckdb mapping project's scaffold (#497).

Guarded like the browser and seed tiers: `dbt` is an opt-in group, and
`tests/optional_groups.py` announces its absence rather than letting the skip
pass as coverage.
"""

import pytest

pytest.importorskip("dbt.adapters.duckdb")

import duckdb  # noqa: E402
from dbt import tracking  # noqa: E402

from src.core.ingestion.datasets import load_subscription  # noqa: E402
from src.core.ingestion.mapping import (  # noqa: E402
    PM_SOURCES,
    PROJECT_DIR,
    USA_WA_SOURCES,
    run_dbt,
)

# Every test here builds the dbt project (#890: the commit hook routes by it).
pytestmark = pytest.mark.dbt


def test_the_project_parses_with_no_snapshot_present(tmp_path):
    """`dbt parse` needs the project and profile, not the data."""
    result = run_dbt(["parse"], snapshot_root=tmp_path, duckdb_path=":memory:")

    assert result.success, result.exception
    assert (PROJECT_DIR / "dbt_project.yml").exists()


def test_the_project_parses_without_a_single_warning(tmp_path):
    """#569: a deprecation is a warning today and a parse error on the next dbt major.

    `--warn-error` turns every parse-time warning into the failure it will become,
    so a schema.yml written the old way fails here, not at the next upgrade.
    """
    result = run_dbt(["parse", "--warn-error"], snapshot_root=tmp_path, duckdb_path=":memory:")

    assert result.success, result.exception


def test_a_run_dbt_invocation_leaves_dbt_tracking_off(tmp_path, monkeypatch):
    """#961: through the real door, dbt's tracker ends up as "do not track".

    `initialize_from_flags` builds a cookie-less `User(None)` only when the
    resolved flag is off. Any other user writes `.user.yml` into the profiles dir
    and sends events to dbt Labs.
    """
    for var in ("DO_NOT_TRACK", "DBT_SEND_ANONYMOUS_USAGE_STATS"):
        monkeypatch.delenv(var, raising=False)

    result = run_dbt(["parse"], snapshot_root=tmp_path, duckdb_path=":memory:")

    assert result.success, result.exception
    assert tracking.active_user.do_not_track
    assert tracking.active_user.cookie_dir is None


def test_every_registered_source_is_declared_and_vice_versa(tmp_path):
    """`USA_WA_SOURCES` / `PM_SOURCES` and models/sources.yml must name the same tables.

    A source declared in YAML but absent from the registry never gets its env
    var set, so it renders as '' and every model reading it fails at run time.
    """
    result = run_dbt(["parse"], snapshot_root=tmp_path, duckdb_path=":memory:")
    assert result.success, result.exception

    manifest = result.result
    declared = {(s.source_name, s.name) for s in manifest.sources.values()}
    registered = {("usa_wa", n) for n in USA_WA_SOURCES} | {("pm", n) for n in PM_SOURCES}

    assert declared == registered


def test_the_puller_subscribes_to_exactly_the_datasets_the_models_read():
    """The pins in sources.yml are the nightly's whole subscription (#536).

    A source the models read but the puller does not fetch builds, night after
    night, from whatever the store last held; a pin nothing reads is pulled for
    nothing, and fails the nightly whenever that dataset's contract moves.
    """
    assert set(load_subscription().pins) == set(USA_WA_SOURCES)


def test_a_built_file_is_openable_read_only_the_moment_run_dbt_returns(tmp_path):
    """dbt's adapter holds the file open in-process; run_dbt must let go.

    duckdb refuses a second connection to the same file with a different
    configuration, so without this the export step and every assertion
    against a built model failed with "Can't open a connection to same
    database file".
    """
    db = tmp_path / "m.duckdb"
    result = run_dbt(["parse"], snapshot_root=tmp_path, duckdb_path=str(db))
    assert result.success

    duckdb.connect(str(db)).close()  # create it, as a build would
    result = run_dbt(["parse"], snapshot_root=tmp_path, duckdb_path=str(db))
    assert result.success

    con = duckdb.connect(str(db), read_only=True)
    con.close()


def test_dbt_scratch_lives_beside_the_duckdb_file_not_in_the_store(tmp_path):
    """CR 4: the store is a verbatim mirror of upstream; dbt's target/logs are not part of it."""
    store = tmp_path / "store"
    store.mkdir()
    db = tmp_path / "work" / "mapping.duckdb"

    result = run_dbt(["parse"], snapshot_root=store, duckdb_path=str(db))

    assert result.success
    assert (db.parent / ".dbt-target").is_dir()
    assert not (store / ".dbt-target").exists()
