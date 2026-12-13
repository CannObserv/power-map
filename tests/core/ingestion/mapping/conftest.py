"""Build the mapping project against a fixture store (#497).

The fixture store under ``fixtures/store/`` mirrors the puller's layout —
``<dataset>/<version>/data.csv`` — and is copied per test so a test can add or
remove a version. PM's two tables are written as Parquet from tuples, because
that is the shape the export step produces and the models read.
"""

import shutil
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest

pytest.importorskip("dbt.adapters.duckdb")

import duckdb  # noqa: E402

from scripts.export_pm_tables import TABLES  # noqa: E402
from src.core.ingestion.crosswalk import PRODUCER_SOURCE  # noqa: E402
from src.core.ingestion.mapping import run_dbt  # noqa: E402
from src.core.ingestion.mapping.parquet import PM_EXPORT_DIR, write_parquet  # noqa: E402

FIXTURE_STORE = Path(__file__).parent / "fixtures" / "store"
FIXTURE_VERSION = "v1"
NOW = datetime(2026, 9, 10, tzinfo=UTC)


# The dbt warnings the fixture is built to raise: P7 is published with a blank
# name, as five real legislators are, and R4 is a per-position seat published
# without its position, which PM would refuse to create (#273/#529).
EXPECTED_WARNINGS = ["not_null_stg_usa_wa__persons_name_full", "role_create_pm_would_refuse"]


# Short, readable ids for fixture rows. Real ids are ULIDs; nothing here checks
# the format, only the joins.
def _ids(prefix: str, ns) -> list[str]:
    return [f"01{prefix}{n}000000000000000000000A" for n in ns]


P1, P2, P3, P4, P5, P6, P7 = _ids("P", range(1, 8))
PM1, PM2, PM4, PM5, PM6, PM7 = _ids("M", (1, 2, 4, 5, 6, 7))
O1, O2, O3, O4, O5, O6, O7, O8, O9 = _ids("O", range(1, 10))
MO1, MO2, MO3, MO4, MO5, MO6, MO7, MO8, MO9 = _ids("N", range(1, 10))
# O10 / MO10: a committee whose last biennium is 1999-00 — the century wrap.
O10, MO10 = "01O10000000000000000000000A", "01N10000000000000000000000A"
ORG_ANCHORS = [*zip(_ids("O", range(1, 10)), _ids("N", range(1, 10)), strict=True), (O10, MO10)]


def crosswalk_row(producer_id: str, pm_id: str | None, resolution: str, *, kind: str = "person"):
    """One producer_crosswalk tuple in export column order."""
    return (
        f"xw-{producer_id}",
        PRODUCER_SOURCE,
        kind,
        producer_id,
        pm_id or producer_id,
        pm_id,
        resolution,
        NOW,
        None,
        NOW,
        NOW,
    )


def overlay_row(
    entity_type: str, entity_id: str, field: str, value: str | None, *, archived_at=None
):
    """A `curation_overlay` export row; `archived_at` set is an unpinned pin (#498)."""
    row_id = f"ov-{entity_id}-{field}"
    return (row_id, entity_type, entity_id, field, value, None, None, NOW, NOW, archived_at)


def fixture_csv(
    dataset: str,
    *,
    drop: str | None = None,
    replace: Mapping[str, str] | None = None,
    add: Sequence[str] = (),
) -> str:
    """The fixture's CSV for ``dataset``, edited: lines containing ``drop`` removed,
    each ``replace`` key substituted, ``add`` lines appended. For ``build(datasets=…)``."""
    text = (FIXTURE_STORE / dataset / FIXTURE_VERSION / "data.csv").read_text()
    lines = [ln for ln in text.splitlines() if drop is None or drop not in ln]
    text = "\n".join([*lines, *add]) + "\n"
    for needle, replacement in (replace or {}).items():
        assert needle in text, f"{needle!r} is not in the {dataset} fixture"
        text = text.replace(needle, replacement)
    return text


# #527: two roles and four spans. R1/R2 are anchored; the open committee span and
# the closed party span are anchored live, P3's span is a create (P3 is one too),
# and the 2023-24 party span's anchor was archived — out of scope.
# R3 is a districted create; R4 is one PM would refuse — a per-position seat with
# no position (#273), which desired_roles drops and a warn test names (#529).
R1, R2, R3, R4 = _ids("R", (1, 2, 3, 4))
MR1, MR2 = _ids("S", (1, 2))
RA1, RA2, RA3 = _ids("A", (1, 2, 3))
SPAN_OPEN = f"{P1}|committee-member-role:31640|committee|31640|2021-22"
SPAN_CLOSED = f"{P1}|party-role:republican|party|republican|2017-18"
SPAN_NEW = f"{P3}|committee-member-role:31640|committee|31640|2023-24"
SPAN_OUT = f"{P1}|party-role:republican|party|republican|2023-24"

# #883 (usa-wa#600): a member-elect's seat-elect role, R5, and P1's span on it, as
# the snapshot publishes them. Off the default fixture: a test adds them. The
# unbound copy is the role's first night, before usa-wa's registrar gives it an id.
R5 = _ids("R", (5,))[0]
SEAT_ELECT = "seat-elect:house:ld-34:position-1"
SEAT_ELECT_TITLE = '"Washington State Representative-elect, LD-34, Position 1"'


def seat_elect_role(entity_id: str = R5) -> str:
    """The seat-elect role's `roles` line; ``entity_id=""`` is an unbound role."""
    return ",".join(
        [entity_id, SEAT_ELECT, "state_representative_elect", SEAT_ELECT_TITLE]
        + ["chamber-house-elect", "34", "usa_wa_house", O2, "34", "Position 1"]
    )


SPAN_ELECT = f"{P1}|{SEAT_ELECT}|chamber-house-elect|ld-34-position-1|2027-28"
SPAN_ELECT_LINE = ",".join(
    [P1, "1", "usa_wa_legislature", SEAT_ELECT, "chamber-house-elect", "ld-34-position-1"]
    + ["2027-28", "2027-28", "2026-11-03", "2027-01-10", "false", SPAN_ELECT]
    + ["dated", "dated", "2026-11-25", "2027-01-10", "principal"]
)
PERIOD_ELECT_LINE = f"{SEAT_ELECT},2026-11-03,,1,kind"

# #956 (usa-wa#650): a committee's qualified officer role, R6. It has no district,
# and its qualifier is part of its title, not a seat's position. Off the default
# fixture: a test adds the role, P1's span on it, or its open period.
R6 = _ids("R", (6,))[0]
OFFICER = "committee-vice-chair-role:31640:operating"
OFFICER_ROLE_LINE = ",".join(
    [R6, OFFICER, "committee_vice_chair", '"Vice Chair, Operating"', "committee-vice-chair"]
    + ["31640-operating", "31640", O1, "", "Operating"]
)
SPAN_OFFICER = f"{P1}|{OFFICER}|committee-vice-chair|31640-operating|2023-24"
SPAN_OFFICER_LINE = ",".join(
    [P1, "1", "usa_wa_legislature", OFFICER, "committee-vice-chair", "31640-operating"]
    + ["2023-24", "2023-24", "2023-01-09", "2024-12-31", "false", SPAN_OFFICER]
    + ["observed", "observed", "2023-02-01", "2024-03-01", "principal"]
)
PERIOD_OFFICER_LINE = f"{OFFICER},2003-01-13,,,kind"

# #974 (usa-wa#479): the President of the Senate's role, R7, on the Senate org. usa-wa
# types it `president_of_the_senate`; PM's vocabulary has no such slug (rule 2 wants a
# domain prefix) and files the Senate's presiding officer as `chamber_leader`, beside
# the Speaker. Off the default fixture: a test adds it.
R7 = _ids("R", (7,))[0]
PRESIDENT = "president-role:usa_wa_senate"
PRESIDENT_ROLE_LINE = ",".join(
    [R7, PRESIDENT, "president_of_the_senate", "President of the Senate", "president"]
    + ["usa_wa_senate", "usa_wa_senate", O2, "", ""]
)

# #1011 (usa-wa#676): a caucus's projected committee chair, R8, and P1's span on it.
# A projection, not a holding: dated from election day to the eve of day one, never
# active. Its own role, distinct from the officer role it projects. Off the default
# fixture: a test adds them.
R8 = _ids("R", (8,))[0]
CHAIR_ELECT = "committee-chair-elect-role:31640"
CHAIR_ELECT_ROLE_LINE = ",".join(
    [R8, CHAIR_ELECT, "committee_chair_elect", "Chair-elect", "committee-chair-elect", "31640"]
    + ["31640", O1, "", ""]
)
SPAN_CHAIR_ELECT = f"{P1}|{CHAIR_ELECT}|committee-chair-elect|31640|2027-28"
SPAN_CHAIR_ELECT_LINE = ",".join(
    [P1, "1", "usa_wa_legislature", CHAIR_ELECT, "committee-chair-elect", "31640"]
    + ["2027-28", "2027-28", "2026-11-03", "2027-01-10", "false", SPAN_CHAIR_ELECT]
    + ["dated", "dated", "2026-12-01", "2027-01-10", "principal"]
)

DEFAULT_CROSSWALK = [
    crosswalk_row(P1, PM1, "live"),
    crosswalk_row(P2, PM2, "merged"),  # PM merged it; pm_id already points at the survivor
    crosswalk_row(P4, PM4, "live"),  # a usa-wa tombstone whose PM row still exists
    crosswalk_row(P5, PM5, "archived"),  # in the table, not in scope
    crosswalk_row(P6, PM6, "live"),  # two hops from its survivor
    crosswalk_row(P7, PM7, "live"),  # published with a blank name (real: 5 such rows)
    # P3 has no row: an unanchored producer person → a create
    *(crosswalk_row(o, m, "live", kind="organization") for o, m in ORG_ANCHORS),
    crosswalk_row(R1, MR1, "live", kind="role"),
    crosswalk_row(R2, MR2, "live", kind="role"),
    crosswalk_row(SPAN_OPEN, RA1, "live", kind="assignment"),
    crosswalk_row(SPAN_CLOSED, RA2, "live", kind="assignment"),
    crosswalk_row(SPAN_OUT, RA3, "archived", kind="assignment"),
]
# PM's role-type vocabulary as the export carries it (#529): id, slug and the two
# qualifier policies its triggers enforce (#273/#302).
DEFAULT_ROLE_TYPES = [
    ("rt-chamber_leader", "chamber_leader", False, False),  # #974
    ("rt-committee_member", "committee_member", False, False),
    ("rt-committee_vice_chair", "committee_vice_chair", False, False),  # #956
    ("rt-party_member", "party_member", False, False),
    ("rt-state_senator", "state_senator", False, False),
    ("rt-state_representative", "state_representative", True, False),
    ("rt-state_representative_at_large", "state_representative_at_large", False, True),
    ("rt-state_senator_elect", "state_senator_elect", False, False),  # #883
    ("rt-state_representative_elect", "state_representative_elect", True, False),
    ("rt-committee_chair_elect", "committee_chair_elect", False, False),  # #1011
]


def pm_org_row(pm_id: str, active: bool, *, archived_at=None):
    """An `organizations` export row (#592): PM's own active flag."""
    return (pm_id, active, archived_at)


# PM's flags agree with the fixture's `active` column: the hint is silent by default.
DEFAULT_PM_ORGS = [pm_org_row(m, m not in (MO5, MO10)) for _, m in ORG_ANCHORS]
DEFAULT_OVERLAY = [
    overlay_row("person", PM1, "name", "Curated One"),
    # PM parents the Senate committee elsewhere; the overlay must win over the
    # mapped Senate chamber.
    overlay_row("organization", MO5, "parent_id", MO1),
]


class Built:
    """A built project: query any model by name."""

    def __init__(self, duckdb_path: Path, result):
        self.duckdb_path = duckdb_path
        self.result = result

    def rows(self, model: str, *, order_by: str = "1") -> list[tuple]:
        con = duckdb.connect(str(self.duckdb_path), read_only=True)
        try:
            con.execute("SET TimeZone = 'UTC'")
            return con.execute(f"SELECT * FROM {model} ORDER BY {order_by}").fetchall()
        finally:
            con.close()

    @property
    def statuses(self) -> set[str]:
        return {str(r.status) for r in self.result.result.results}

    @property
    def warnings(self) -> list[str]:
        """Names of dbt tests that warned — a warning is by design, but only the ones we name."""
        return sorted(r.node.name for r in self.result.result.results if str(r.status) == "warn")

    @property
    def failures(self) -> list[str]:
        """Names of nodes that failed or errored (a build asked to tolerate failure)."""
        return sorted(
            r.node.name for r in self.result.result.results if str(r.status) in ("fail", "error")
        )

    def columns(self, model: str) -> list[str]:
        con = duckdb.connect(str(self.duckdb_path), read_only=True)
        try:
            return [c[0] for c in con.execute(f"DESCRIBE {model}").fetchall()]
        finally:
            con.close()

    def types(self) -> dict[str, dict[str, str]]:
        """Every built model's column → duckdb type, keyed by model name (#569)."""
        con = duckdb.connect(str(self.duckdb_path), read_only=True)
        try:
            rows = con.execute(
                "SELECT table_name, column_name, data_type FROM information_schema.columns"
            ).fetchall()
        finally:
            con.close()
        types: dict[str, dict[str, str]] = {}
        for table, column, data_type in rows:
            types.setdefault(table, {})[column] = data_type
        return types


@pytest.fixture(scope="session")
def _build_cache(tmp_path_factory):
    """One build per distinct (crosswalk, overlay, role_types, select) for the whole session.

    A full `dbt build` is ~2.5s and most tests build the identical default
    project; unshared, the tier took the unit gate from 12s to 93s (CR 6).
    Sharing is safe because tests only ever open the built file read-only.

    Every build runs at one duckdb path and one target, then the built file is
    copied out under its key (#890). dbt then partial-parses after the first
    build (~1 s, not ~4–6 s): a fresh duckdb path changed the profile and a
    fresh target held no saved manifest, so each build parsed in full. The
    store stays per key: the staging views read its paths, so a shared store
    would let a later build change an earlier one's rows.
    """
    cache: dict[tuple, Built] = {}
    work = tmp_path_factory.mktemp("mapping-work")
    work_db = work / "mapping.duckdb"
    target = work / ".dbt-target"

    def _build(
        *,
        crosswalk: Sequence[tuple] = DEFAULT_CROSSWALK,
        overlay: Sequence[tuple] = DEFAULT_OVERLAY,
        role_types: Sequence[tuple] = DEFAULT_ROLE_TYPES,
        pm_orgs: Sequence[tuple] = DEFAULT_PM_ORGS,
        datasets: Mapping[str, str] | None = None,
        select: str | None = None,
        must_succeed: bool = True,
    ) -> Built:
        """``datasets`` replaces a usa-wa dataset's CSV (see `fixture_csv`); ``must_succeed=False``
        returns a failed build for a test that asserts *what* failed."""
        edits = tuple(sorted((datasets or {}).items()))
        key = (
            tuple(crosswalk),
            tuple(overlay),
            tuple(role_types),
            tuple(pm_orgs),
            edits,
            select,
            must_succeed,
        )
        if key in cache:
            return cache[key]
        root = tmp_path_factory.mktemp("mapping") / "store"
        shutil.copytree(FIXTURE_STORE, root)
        for dataset, text in edits:
            (root / dataset / FIXTURE_VERSION / "data.csv").write_text(text)
        pm = root / PM_EXPORT_DIR
        write_parquet(crosswalk, TABLES["producer_crosswalk"], pm / "producer_crosswalk.parquet")
        write_parquet(overlay, TABLES["curation_overlay"], pm / "curation_overlay.parquet")
        write_parquet(role_types, TABLES["role_types"], pm / "role_types.parquet")
        write_parquet(pm_orgs, TABLES["organizations"], pm / "organizations.parquet")
        for stale in (work_db, work_db.with_name(work_db.name + ".wal")):
            stale.unlink(missing_ok=True)  # the last build's, failed or not
        # `--indirect-selection cautious`: a partial build runs a singular test only
        # when every model it reads was selected, so a test of another family does
        # not run against tables this build never made (#529).
        args = ["build"] + (
            ["--select", select, "--indirect-selection", "cautious"] if select else []
        )
        result = run_dbt(args, snapshot_root=root, duckdb_path=str(work_db), target_path=target)
        if must_succeed:
            assert result.success, getattr(result, "exception", None) or _failures(result)
        else:
            assert result.result is not None, getattr(result, "exception", None)
        # A selector naming no model is a successful no-op to dbt; here it is
        # a test that would go on to assert against nothing.
        assert result.result.results, f"nothing built — does {select!r} name a model?"
        db = root.parent / "mapping.duckdb"
        shutil.copyfile(work_db, db)  # run_dbt released it: no WAL left behind
        cache[key] = Built(db, result)
        return cache[key]

    _build.target = target
    return _build


@pytest.fixture
def build(_build_cache):
    """Build (or reuse) the fixture project; see `_build_cache`."""
    return _build_cache


def _failures(result) -> str:
    try:
        return "; ".join(
            f"{r.node.name}: {r.status} {r.message}"
            for r in result.result.results
            if str(r.status) not in ("success", "pass")
        )
    except AttributeError:
        return repr(result)
