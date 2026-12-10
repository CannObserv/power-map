"""A moved key re-keys its row, against a real database (#998).

The pairing is proven on the fake (test_applier_rekey.py). What only Postgres
can answer is proven here: the guarded crosswalk UPDATE moves exactly the anchor
the diff saw, the plan commits and re-diffs clean in one transaction, the row
keeps its id and its #301 link, and the next build — the export carrying the
moved anchors — is all noop. The fixture is #993's shape in small: a deepened
tenure, a later key, an earlier key, and a many-to-one that falls back.
"""

from datetime import date

import pytest
import pytest_asyncio

pytest.importorskip("duckdb")

from src.core.db import generate_id  # noqa: E402
from src.core.ingestion.applier import DesiredState, diff_desired  # noqa: E402
from src.core.ingestion.applier_pg import PostgresLiveStore  # noqa: E402
from src.core.ingestion.applier_write import VerificationFailed, apply_diff  # noqa: E402
from tests.core.ingestion.applier_fakes import manifest_with_assignments  # noqa: E402

pytestmark = [pytest.mark.integration]

SOURCE = "test-998"
MANIFEST = manifest_with_assignments()
SPANS, DATES = "desired_role_assignments", "desired_role_assignment_dates"
ASSIGNMENT_TABLES = {SPANS, DATES, "desired_role_assignment_membership"}
Q = "01Q998"


@pytest_asyncio.fixture(loop_scope="session")
async def db(db_pool):
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


async def _anchor(db, kind, producer_id, pm_id, *, resolution="live", retracted=False):
    await db.execute(
        "INSERT INTO producer_crosswalk"
        " (id, source, kind, producer_id, exported_producer_id, exported_pm_id, pm_id,"
        "  resolution, retracted_at)"
        f" VALUES ($1, $2, $3, $4, $4, $5, $5, $6, {'now()' if retracted else 'NULL'})",
        generate_id(),
        SOURCE,
        kind,
        producer_id,
        pm_id,
        resolution,
    )


@pytest_asyncio.fixture(loop_scope="session")
async def member(db):
    """One anchored member; each seat is a role of its own."""
    person, org = generate_id(), generate_id()
    await db.execute("INSERT INTO people (id) VALUES ($1)", person)
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", org)
    await _anchor(db, "person", Q, person)
    return {"person": person, "org": org}


async def _seat(db, member, n) -> str:
    """Seat n: a role, anchored as `seat:n`."""
    role = generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, $3)",
        role,
        member["org"],
        f"Seat {n}",
    )
    await _anchor(db, "role", f"seat:{n}", role)
    return role


async def _tenure(db, member, role, key, start, end, **anchor) -> str:
    """A live assignment anchored under ``key``."""
    ra = generate_id()
    await db.execute(
        "INSERT INTO role_assignments (id, person_id, role_id, start_date, end_date, is_current)"
        " VALUES ($1, $2, $3, $4, $5, false)",
        ra,
        member["person"],
        role,
        start,
        end,
    )
    await _anchor(db, "assignment", key, ra, **anchor)
    return ra


def _key(n, biennium):
    return f"{Q}|seat:{n}|chamber-house|seat-{n}|{biennium}"


def _published(n, key, start, end):
    """The snapshot's rows for one span: its identity and its dates."""
    span = {
        "pm_id": None,
        "producer_id": key,
        "person_producer_id": Q,
        "role_producer_id": f"seat:{n}",
        "start_date": start,
    }
    dates = {
        "pm_id": None,
        "producer_id": key,
        "start_date": start,
        "end_date": end,
        "is_current": False,
    }
    return span, dates


def _state(published, pm_ids=None) -> DesiredState:
    pm_ids = pm_ids or {}
    tables = {name: [] for name in MANIFEST.tables}
    for span, dates in published:
        pm_id = pm_ids.get(span["producer_id"])
        tables[SPANS].append({**span, "pm_id": pm_id})
        tables[DATES].append({**dates, "pm_id": pm_id})
    return DesiredState(tables=tables, build_info=None)


async def _apply(db, state):
    store = PostgresLiveStore(db)
    diff = await diff_desired(state, MANIFEST, store, source=SOURCE)

    async def rediff(minted):
        return await diff_desired(state, MANIFEST, store, source=SOURCE, minted=minted)

    return diff, await apply_diff(diff, MANIFEST, db, source=SOURCE, rediff=rediff)


def _kinds(diff) -> dict[str, int]:
    out: dict[str, int] = {}
    for e in diff.entries:
        if e.table in ASSIGNMENT_TABLES:
            out[e.kind] = out.get(e.kind, 0) + 1
    return out


async def _live(db, ids) -> int:
    """How many of ``ids`` are live (unarchived) assignments."""
    return await db.fetchval(
        "SELECT count(*) FROM role_assignments WHERE id = ANY($1::text[]) AND archived_at IS NULL",
        list(ids),
    )


async def _anchors(db, keys) -> dict[str, tuple]:
    rows = await db.fetch(
        "SELECT producer_id, pm_id, exported_producer_id FROM producer_crosswalk"
        " WHERE source = $1 AND kind = 'assignment' AND producer_id = ANY($2::text[])",
        SOURCE,
        list(keys),
    )
    return {r["producer_id"]: (r["pm_id"], r["exported_producer_id"]) for r in rows}


async def test_993s_shape_re_keys_in_place_and_the_next_build_is_all_noop(db, member):
    seats = {n: await _seat(db, member, n) for n in (1, 2, 3, 4)}
    end = date(2005, 1, 10)
    # 1: deepened — starts six years earlier under a new key
    deep = await _tenure(db, member, seats[1], _key(1, "2003-04"), date(2003, 1, 13), end)
    # 2: later key, dates kept (a mid-biennium successor)
    later = await _tenure(
        db, member, seats[2], _key(2, "2007-08"), date(2008, 1, 14), date(2011, 1, 10)
    )
    # 3: earlier key, dates kept
    earlier = await _tenure(db, member, seats[3], _key(3, "2003-04"), date(2002, 1, 7), end)
    # 4: two spans one new key covers — many-to-one, archive + create
    split_a = await _tenure(
        db, member, seats[4], _key(4, "1995-96"), date(1995, 1, 9), date(1997, 1, 13)
    )
    split_b = await _tenure(
        db, member, seats[4], _key(4, "1997-98"), date(1997, 1, 13), date(1999, 1, 11)
    )
    rel_type = await db.fetchval(
        "SELECT id FROM role_assignment_relationship_types ORDER BY id LIMIT 1"
    )
    edge = generate_id()
    await db.execute(
        "INSERT INTO role_assignment_relationships"
        " (id, from_assignment_id, to_assignment_id, rel_type_id) VALUES ($1, $2, $3, $4)",
        edge,
        deep,
        later,
        rel_type,
    )
    published = [
        _published(1, _key(1, "1997-98"), date(1997, 1, 13), end),
        _published(2, _key(2, "2009-10"), date(2008, 1, 14), date(2011, 1, 10)),
        _published(3, _key(3, "2001-02"), date(2002, 1, 7), end),
        _published(4, _key(4, "1993-94"), date(1993, 1, 11), date(1999, 1, 11)),
    ]

    diff, result = await _apply(db, _state(published))

    assert _kinds(diff)["rekey"] == 3
    assert _kinds(diff)["archive"] == 2 and _kinds(diff)["create"] == 1
    refused = [e.effects.get("rekey_refused") for e in diff.entries if e.kind == "archive"]
    assert refused == ["many_to_one", "many_to_one"]
    # the rows keep their ids under the new keys; nothing else on the anchor moved
    moved = {
        _key(1, "1997-98"): (deep, _key(1, "2003-04")),
        _key(2, "2009-10"): (later, _key(2, "2007-08")),
        _key(3, "2001-02"): (earlier, _key(3, "2003-04")),
    }
    anchors = await _anchors(db, [*moved, *(old for _, old in moved.values())])
    assert anchors == {new: (pm_id, old) for new, (pm_id, old) in moved.items()}
    assert result.rekeyed == {("assignment", new): pm_id for new, (pm_id, _) in moved.items()}
    assert await db.fetchval(
        "SELECT start_date FROM role_assignments WHERE id = $1 AND archived_at IS NULL", deep
    ) == date(1997, 1, 13)
    assert await _live(db, [later, earlier]) == 2
    assert await db.fetchval(
        "SELECT archived_at IS NULL FROM role_assignment_relationships WHERE id = $1", edge
    )
    assert await _live(db, [split_a, split_b]) == 0

    # The next build: the export carries every anchor as it now stands.
    exported = {new: pm_id for new, (pm_id, _) in moved.items()}
    exported[_key(4, "1993-94")] = result.minted[("assignment", _key(4, "1993-94"))]
    after = await diff_desired(
        _state(published, exported), MANIFEST, PostgresLiveStore(db), source=SOURCE
    )

    assert set(_kinds(after)) == {"noop"}


async def test_an_anchor_retracted_after_the_diff_rolls_the_plan_back(db, member):
    """The guarded UPDATE is the script's checks at write time: a diff is a snapshot."""
    role = await _seat(db, member, 1)
    old, new = _key(1, "2003-04"), _key(1, "1997-98")
    ra = await _tenure(db, member, role, old, date(2003, 1, 13), date(2005, 1, 10))
    state = _state([_published(1, new, date(1997, 1, 13), date(2005, 1, 10))])
    store = PostgresLiveStore(db)
    diff = await diff_desired(state, MANIFEST, store, source=SOURCE)
    assert [e.kind for e in diff.entries if e.producer_id == old] == ["rekey"]
    await db.execute(
        "UPDATE producer_crosswalk SET retracted_at = now()"
        " WHERE source = $1 AND kind = 'assignment' AND producer_id = $2",
        SOURCE,
        old,
    )

    async def rediff(minted):
        return await diff_desired(state, MANIFEST, store, source=SOURCE, minted=minted)

    with pytest.raises(VerificationFailed, match=old):
        await apply_diff(diff, MANIFEST, db, source=SOURCE, rediff=rediff)

    assert await _anchors(db, [old, new]) == {old: (ra, old)}
