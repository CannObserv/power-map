"""Resolving the anchors of a hard-deleted row (#910).

A curator's hard delete removes a PM row outright. Before this, every crosswalk
anchor naming it went on saying `live`: the applier then found the anchor in
scope and its row missing, and reported it `stale`, which no `--allow-*` flag
lifts, so one delete blocked every `--execute`. `resolve_deleted_anchors` writes
the answer the merge-history walk gives a row deleted with no successor:
`deleted_no_successor`, `pm_id` NULL. That is out of the applier's row scope,
and the marts drop a published row whose anchor is out of scope, so the delete
sticks against the producer.
"""

import pytest
import pytest_asyncio

from src.core.ancillary_migrate import delete_entity_ancillary
from src.core.db import generate_id
from src.core.ingestion.crosswalk import PRODUCER_SOURCE, resolve_deleted_anchors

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


async def _anchor(db, kind, pm_id, *, source=PRODUCER_SOURCE, resolution="live", exported=None):
    producer_id = generate_id()
    await db.execute(
        "INSERT INTO producer_crosswalk"
        " (id, source, kind, producer_id, exported_pm_id, pm_id, resolution, retracted_at)"
        " VALUES ($1, $2, $3, $4, $5, $6, $7, '2026-09-18T20:35:19Z')",
        generate_id(),
        source,
        kind,
        producer_id,
        exported or pm_id,
        pm_id,
        resolution,
    )
    return producer_id


async def _state(db, producer_id):
    row = await db.fetchrow(
        "SELECT exported_pm_id, pm_id, resolution, retracted_at IS NOT NULL AS retracted"
        " FROM producer_crosswalk WHERE producer_id=$1",
        producer_id,
    )
    return tuple(row)


async def test_every_anchor_naming_the_row_resolves_deleted_no_successor(db):
    gone = generate_id()
    ours = await _anchor(db, "assignment", gone)
    theirs = await _anchor(db, "assignment", gone, source="another_producer")

    assert await resolve_deleted_anchors(db, "assignment", gone) == 2

    # exported_pm_id is the producer's word and stays; retracted_at is history and stays.
    assert await _state(db, ours) == (gone, None, "deleted_no_successor", True)
    assert await _state(db, theirs) == (gone, None, "deleted_no_successor", True)


async def test_an_anchor_merged_onto_the_row_resolves_too(db):
    older, gone = generate_id(), generate_id()
    chained = await _anchor(db, "person", gone, resolution="merged", exported=older)

    assert await resolve_deleted_anchors(db, "person", gone) == 1
    assert await _state(db, chained) == (older, None, "deleted_no_successor", True)


async def test_anchors_naming_another_row_or_kind_are_untouched(db):
    gone, other = generate_id(), generate_id()
    elsewhere = await _anchor(db, "assignment", other)
    other_kind = await _anchor(db, "role", gone)

    assert await resolve_deleted_anchors(db, "assignment", gone) == 0
    assert await _state(db, elsewhere) == (other, other, "live", True)
    assert await _state(db, other_kind) == (gone, gone, "live", True)


async def test_an_unknown_kind_is_refused(db):
    with pytest.raises(ValueError, match="not a crosswalk kind"):
        await resolve_deleted_anchors(db, "role_assignment", generate_id())


@pytest.mark.parametrize(
    ("entity_type", "kind"),
    [
        ("person", "person"),
        ("organization", "organization"),
        ("role", "role"),
        ("role_assignment", "assignment"),
    ],
)
async def test_the_hard_delete_path_resolves_its_entitys_anchors(db, entity_type, kind):
    """Every admin hard delete calls `delete_entity_ancillary` (sweep-enforced), so the
    anchors resolve on all five routes; a jurisdiction has no anchor kind."""
    gone = generate_id()
    anchor = await _anchor(db, kind, gone)

    await delete_entity_ancillary(db, entity_type, gone)

    assert await _state(db, anchor) == (gone, None, "deleted_no_successor", True)


async def test_a_jurisdiction_hard_delete_has_no_anchors_to_resolve(db):
    await delete_entity_ancillary(db, "jurisdiction", generate_id())
