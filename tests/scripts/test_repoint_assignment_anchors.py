"""Tests for scripts/repoint_assignment_anchors.py (#993)."""

import pytest
import pytest_asyncio

from scripts import repoint_assignment_anchors as rp
from src.core.db import generate_id
from src.core.ingestion.crosswalk import PRODUCER_SOURCE

MEMBER = "01KXNRSH4W5XPJ9EVKM3WEP5WX"
SEAT = "seat:house:ld-19:position-2|chamber-house|ld-19-position-2"


def _key(biennium: str, member: str = MEMBER, seat: str = SEAT) -> str:
    return f"{member}|{seat}|{biennium}"


def _row(old: str, new: str) -> dict[str, str]:
    return {"old_span_key": old, "new_span_key": new}


# --- Parsing -----------------------------------------------------------------


def test_a_good_file_parses_to_pairs_in_order():
    rows = [
        _row(_key("2001-02"), _key("1997-98")),
        _row(_key("2003-04", seat="s|c|x"), _key("2005-06", seat="s|c|x")),
    ]
    pairs, errors = rp.parse_pairs(rows)
    assert errors == []
    assert pairs == [
        rp.Pair(line=2, old=_key("2001-02"), new=_key("1997-98")),
        rp.Pair(line=3, old=_key("2003-04", seat="s|c|x"), new=_key("2005-06", seat="s|c|x")),
    ]


def test_the_993_file_parses_clean():
    """The committed key file is the one the operator runs: 68 pairs, no errors."""
    pairs, errors = rp.parse_pairs(
        rp.read_rows(rp.REPO_ROOT / "docs/research/span-key-repoint/993-house-seats.csv")
    )
    assert errors == []
    assert len(pairs) == 68


@pytest.mark.parametrize(
    ("rows", "needle"),
    [
        ([_row(_key("2001-02"), "")], "empty"),
        ([_row(_key("2001-02"), _key("2001-02"))], "same key"),
        ([_row("a|b|c", "a|b|d")], "5 segments"),
        ([_row(_key("2001-02"), _key("1997-98", member="01OTHERMEMBER"))], "only the biennium"),
        ([_row(_key("2001-02"), _key("1997-98", seat="s|c|x"))], "only the biennium"),
        (
            [_row(_key("2001-02"), _key("1997-98")), _row(_key("2001-02"), _key("1995-96"))],
            "old key repeats",
        ),
        (
            [_row(_key("2001-02"), _key("1997-98")), _row(_key("2003-04"), _key("1997-98"))],
            "new key repeats",
        ),
        ([_row(_key("2001-02"), _key("1997-98")), _row(_key("1997-98"), _key("1995-96"))], "chain"),
    ],
)
def test_a_bad_pair_is_an_error_naming_its_line(rows, needle):
    _, errors = rp.parse_pairs(rows)
    assert errors, "expected a refusal"
    line, message = errors[-1]
    assert line == len(rows) + 1
    assert needle in message


def test_a_file_without_the_two_columns_is_refused():
    _, errors = rp.parse_pairs([{"old": "x", "new": "y"}])
    assert errors and "old_span_key" in errors[0][1]


def test_an_empty_file_is_refused():
    _, errors = rp.parse_pairs([])
    assert errors and "no pairs" in errors[0][1]


# --- DB-backed -----------------------------------------------------------------


@pytest_asyncio.fixture(loop_scope="session")
async def db(db_pool):
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


async def _assignment(db, *, archived: bool = False) -> str:
    person, org, role, ra = (generate_id() for _ in range(4))
    await db.execute("INSERT INTO people (id) VALUES ($1)", person)
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", org)
    await db.execute(
        "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, $3)",
        role,
        org,
        f"Seat {role}",
    )
    await db.execute(
        "INSERT INTO role_assignments (id, person_id, role_id, archived_at)"
        " VALUES ($1, $2, $3, CASE WHEN $4 THEN NOW() END)",
        ra,
        person,
        role,
        archived,
    )
    return ra


LEGACY = object()  # an anchor seeded from an export: its own legacy ULID, as on prod


async def _anchor(
    db, producer_id, pm_id, *, resolution="live", retracted=False, exported=LEGACY
) -> str:
    """A usa-wa assignment anchor; ``exported=None`` is one the applier minted."""
    cid = generate_id()
    await db.execute(
        "INSERT INTO producer_crosswalk"
        " (id, source, kind, producer_id, exported_producer_id, exported_pm_id, pm_id,"
        "  resolution, retracted_at)"
        " VALUES ($1, $2, 'assignment', $3, $7::text, $4, $4, $5, CASE WHEN $6 THEN NOW() END)",
        cid,
        PRODUCER_SOURCE,
        producer_id,
        pm_id,
        resolution,
        retracted,
        generate_id() if exported is LEGACY else exported,
    )
    return cid


def _member() -> str:
    return "TEST" + generate_id()


async def _anchors(db, member):
    return await db.fetch(
        "SELECT producer_id, exported_producer_id, pm_id FROM producer_crosswalk"
        " WHERE source = $1 AND kind = 'assignment' AND producer_id LIKE $2 || '%'"
        " ORDER BY producer_id",
        PRODUCER_SOURCE,
        member,
    )


@pytest.mark.integration
async def test_a_dry_run_writes_nothing_and_execute_re_points_in_place(db):
    member = _member()
    ra1, ra2 = await _assignment(db), await _assignment(db)
    legacy = generate_id()
    await _anchor(db, _key("2003-04", member), ra1, exported=legacy)
    await _anchor(db, _key("2003-04", member, seat="s|c|x"), ra2, exported=None)
    pairs = [
        rp.Pair(2, _key("2003-04", member), _key("1997-98", member)),
        rp.Pair(3, _key("2003-04", member, seat="s|c|x"), _key("2005-06", member, seat="s|c|x")),
    ]
    before = await _anchors(db, member)

    dry = await rp.repoint(db, pairs, execute=False)
    assert dry.refusals == [] and len(dry.planned) == 2
    assert await _anchors(db, member) == before

    done = await rp.repoint(db, pairs, execute=True)
    assert done.refusals == [] and done.updated == 2
    after = {
        r["producer_id"]: (r["exported_producer_id"], r["pm_id"])
        for r in await _anchors(db, member)
    }
    # The key moves; pm_id and the export's own id (a legacy ULID, or NULL on an
    # anchor the applier minted) stay where they were.
    assert after == {
        _key("1997-98", member): (legacy, ra1),
        _key("2005-06", member, seat="s|c|x"): (None, ra2),
    }


@pytest.mark.integration
@pytest.mark.parametrize(
    ("setup", "needle"),
    [
        ("missing", "not anchored"),
        ("retracted", "retracted"),
        ("not_live", "resolution archived"),
        ("archived_row", "archived"),
        ("new_taken", "already anchored"),
    ],
)
async def test_one_bad_pair_refuses_the_whole_file(db, setup, needle):
    member = _member()
    good_ra = await _assignment(db)
    await _anchor(db, _key("2003-04", member, seat="s|c|x"), good_ra)
    ra = await _assignment(db, archived=setup == "archived_row")
    if setup != "missing":
        await _anchor(
            db,
            _key("2003-04", member),
            ra,
            resolution="archived" if setup == "not_live" else "live",
            retracted=setup == "retracted",
        )
    if setup == "new_taken":
        await _anchor(db, _key("1997-98", member), await _assignment(db))
    pairs = [
        rp.Pair(2, _key("2003-04", member, seat="s|c|x"), _key("2005-06", member, seat="s|c|x")),
        rp.Pair(3, _key("2003-04", member), _key("1997-98", member)),
    ]
    before = await _anchors(db, member)

    report = await rp.repoint(db, pairs, execute=True)
    assert report.updated == 0
    assert len(report.refusals) == 1
    assert report.refusals[0][0] == 3 and needle in report.refusals[0][1]
    assert await _anchors(db, member) == before
