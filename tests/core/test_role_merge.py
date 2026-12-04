"""The role merge primitive (#919): one fold for every path that merges roles.

The admin role merge, the org merge's role pairs and the role data-quality sweep
all fold one role into another. They were three copies, and the copies drifted:
the sweep's skipped tombstones, overlay and relationship edges, and the org
merge's skipped the role-type carry. These pin what the one fold owes every
caller, anchors included: a producer anchor on a row the merge deletes follows
it to the survivor (the applier reads the live crosswalk, not tombstones).
"""

from datetime import date

import pytest
import pytest_asyncio

from src.core.db import generate_id
from src.core.ingestion.crosswalk import PRODUCER_SOURCE, repoint_anchors
from src.core.role_merge import merge_role_into

pytestmark = [pytest.mark.integration]


@pytest_asyncio.fixture(loop_scope="session")
async def db(db_pool):
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


async def _org(db):
    oid = generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
    return oid


async def _role(db, org, title):
    rid = generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, $3)", rid, org, title
    )
    return rid


async def _person(db):
    pid = generate_id()
    await db.execute("INSERT INTO people (id) VALUES ($1)", pid)
    return pid


async def _assign(db, person, role, start):
    aid = generate_id()
    await db.execute(
        "INSERT INTO role_assignments (id, person_id, role_id, start_date) VALUES ($1, $2, $3, $4)",
        aid,
        person,
        role,
        date.fromisoformat(start),
    )
    return aid


async def _anchor(db, kind, pm_id):
    producer_id = generate_id()
    await db.execute(
        "INSERT INTO producer_crosswalk"
        " (id, source, kind, producer_id, exported_pm_id, pm_id, resolution)"
        " VALUES ($1, $2, $3, $4, $5, $5, 'live')",
        generate_id(),
        PRODUCER_SOURCE,
        kind,
        producer_id,
        pm_id,
    )
    return producer_id


async def _anchor_state(db, producer_id):
    return tuple(
        await db.fetchrow(
            "SELECT pm_id, resolution FROM producer_crosswalk WHERE producer_id=$1", producer_id
        )
    )


async def test_returns_the_dropped_pairs_and_keeps_the_rest_by_id(db):
    org = await _org(db)
    winner, loser = await _role(db, org, "Chair"), await _role(db, org, "Chairman")
    person = await _person(db)
    survivor = await _assign(db, person, winner, "2020-01-01")
    dropped = await _assign(db, person, loser, "2020-01-01")
    kept = await _assign(db, await _person(db), loser, "2018-01-01")

    pairs = await merge_role_into(db, winner_id=winner, loser_id=loser)

    assert pairs == [(dropped, survivor)]
    assert await db.fetchval("SELECT role_id FROM role_assignments WHERE id=$1", kept) == winner
    assert await db.fetchval("SELECT 1 FROM roles WHERE id=$1", loser) is None


async def test_an_anchored_loser_and_dropped_duplicate_follow_the_survivor(db):
    org = await _org(db)
    winner, loser = await _role(db, org, "Chair"), await _role(db, org, "Chairman")
    person = await _person(db)
    survivor = await _assign(db, person, winner, "2020-01-01")
    dropped = await _assign(db, person, loser, "2020-01-01")
    role_anchor, ra_anchor = (
        await _anchor(db, "role", loser),
        await _anchor(db, "assignment", dropped),
    )

    pairs = await merge_role_into(db, winner_id=winner, loser_id=loser)

    assert await _anchor_state(db, role_anchor) == (winner, "merged")
    assert await _anchor_state(db, ra_anchor) == (survivor, "merged")
    # Nothing is left for a caller holding its own anchors (the applier) to move.
    assert await repoint_anchors(db, "role", [(loser, winner)]) == 0
    assert await repoint_anchors(db, "assignment", pairs) == 0


async def test_a_dropped_duplicates_relationship_edge_moves_to_its_survivor(db):
    """#301: RA→RA edges are ON DELETE CASCADE; the fold re-homes them first."""
    org = await _org(db)
    winner, loser = await _role(db, org, "Chair"), await _role(db, org, "Chairman")
    person = await _person(db)
    survivor = await _assign(db, person, winner, "2020-01-01")
    dropped = await _assign(db, person, loser, "2020-01-01")
    other = await _assign(db, await _person(db), await _role(db, org, "Deputy"), "2020-01-01")
    edge = generate_id()
    await db.execute(
        "INSERT INTO role_assignment_relationships"
        " (id, from_assignment_id, to_assignment_id, rel_type_id)"
        " SELECT $1, $2, $3, id FROM role_assignment_relationship_types LIMIT 1",
        edge,
        other,
        dropped,
    )

    await merge_role_into(db, winner_id=winner, loser_id=loser)

    assert (
        await db.fetchval(
            "SELECT to_assignment_id FROM role_assignment_relationships WHERE id=$1", edge
        )
        == survivor
    )


async def test_a_role_merged_into_itself_is_refused_before_any_write(db):
    """CR 1: winner == loser pairs every assignment with itself as a "conflict";
    the fold would delete them all, then the role."""
    org = await _org(db)
    role = await _role(db, org, "Chair")
    kept = await _assign(db, await _person(db), role, "2020-01-01")

    with pytest.raises(ValueError, match="itself"):
        await merge_role_into(db, winner_id=role, loser_id=role)

    assert await db.fetchval("SELECT role_id FROM role_assignments WHERE id=$1", kept) == role
