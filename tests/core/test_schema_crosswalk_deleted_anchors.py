"""The schema's one-time repair of anchors a hard delete left `live` (#910).

Before #910 a hard delete never touched `producer_crosswalk`, so an anchor on a
deleted row kept `resolution = 'live'` and read `stale` in every dry run. The
route now resolves it (`resolve_deleted_anchors`); the schema repairs what came
before: an anchor whose row is gone and whose tombstone names no successor,
whatever its resolution, as the route does (CR 1). A merged tombstone is the
re-point's business, and a missing row with no tombstone is no evidence of a
delete, so both are left alone.
"""

import pytest

from src.core.db import apply_schema, generate_id

pytestmark = [pytest.mark.integration]


async def _anchor(conn, kind, pm_id, resolution="live"):
    xid = generate_id()
    await conn.execute(
        "INSERT INTO producer_crosswalk"
        " (id, source, kind, producer_id, exported_pm_id, pm_id, resolution)"
        " VALUES ($1, 'usa_wa', $2, $3, $4, $4, $5)",
        xid,
        kind,
        generate_id(),
        pm_id,
        resolution,
    )
    return xid


async def test_apply_schema_resolves_anchors_a_hard_delete_left_live(db_pool):
    deleted, merged, survivor, unexplained, present, archived = (generate_id() for _ in range(6))
    async with db_pool.acquire() as conn:
        anchors: dict[str, str] = {}
        try:
            await conn.execute("INSERT INTO people (id) VALUES ($1)", present)
            await conn.execute(
                "INSERT INTO deleted_entities (entity_type, entity_id, merged_into) VALUES"
                " ('role_assignment', $1, NULL), ('person', $2, $3), ('role_assignment', $4, NULL)",
                deleted,
                merged,
                survivor,
                archived,
            )
            anchors = {
                "deleted": await _anchor(conn, "assignment", deleted),
                "deleted_merged_chain": await _anchor(conn, "assignment", deleted, "merged"),
                "merged": await _anchor(conn, "person", merged),
                "unexplained": await _anchor(conn, "person", unexplained),
                "present": await _anchor(conn, "person", present),
                "archived": await _anchor(conn, "assignment", archived, "archived"),
            }

            await apply_schema(conn)

            state = {
                key: tuple(
                    await conn.fetchrow(
                        "SELECT pm_id, resolution FROM producer_crosswalk WHERE id = $1", xid
                    )
                )
                for key, xid in anchors.items()
            }
        finally:
            await conn.execute(
                "DELETE FROM producer_crosswalk WHERE id = ANY($1)", list(anchors.values())
            )
            await conn.execute(
                "DELETE FROM deleted_entities WHERE entity_id = ANY($1)",
                [deleted, merged, archived],
            )
            await conn.execute("DELETE FROM people WHERE id = $1", present)

    assert state == {
        "deleted": (None, "deleted_no_successor"),
        "deleted_merged_chain": (None, "deleted_no_successor"),
        "merged": (merged, "live"),
        "unexplained": (unexplained, "live"),
        "present": (present, "live"),
        "archived": (None, "deleted_no_successor"),
    }
