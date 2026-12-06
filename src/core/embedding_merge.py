"""Voice embeddings follow a merged-away person to the survivor (#979).

Every ``person_embeddings_<model>`` table holds ``person_id REFERENCES people(id)
ON DELETE CASCADE``, so a merge that hard-deletes the loser without first moving
its rows deletes the surviving person's voice with the duplicate. The merge calls
:func:`rehome_person_embeddings` before that DELETE; its preview and the admin
merge modal call :func:`preview_person_embeddings`. Both share one collision
predicate, so the count the operator reads is the one the merge writes.

**Collision rule** (``docs/MERGE.md`` § Data Contract): the provenance key is
``(source_service, source_job_id, source_segment, person_id, source_ref)``,
``NULLS NOT DISTINCT`` (#972), and it spans archived rows. Where both people
hold a row on one key, the survivor's row stands and the loser's is deleted,
whatever either row's ``archived_at``. Every other loser row, live or archived,
moves with its id. Archiving the loser's twin instead is not possible: the key
would still collide.

Table names come only from ``embedding_model_registry``, read in the caller's
transaction (deprecated models included: a deprecated table still cascades),
never from input.
"""

from src.core.embedding_registry import EmbeddingRegistry

__all__ = ["preview_person_embeddings", "rehome_person_embeddings"]

# A row on the same full provenance key held by the other person. `w` is the
# survivor's row, `l` the loser's; the key's NULLS NOT DISTINCT is spelt
# IS NOT DISTINCT FROM on the one nullable column.
_TWIN_SQL = (
    "SELECT 1 FROM {table} w"
    " WHERE w.person_id = $2"
    "   AND w.source_service = l.source_service"
    "   AND w.source_job_id = l.source_job_id"
    "   AND w.source_segment = l.source_segment"
    "   AND w.source_ref IS NOT DISTINCT FROM l.source_ref"
)


async def _tables(db) -> list[str]:
    """Every registered embedding table, in a stable order."""
    registry = await EmbeddingRegistry.load(db)
    return sorted(meta.table_name for meta in registry.all())


async def rehome_person_embeddings(db, pairs: list[tuple[str, str]]) -> None:
    """Move each loser's embeddings to its survivor; drop the loser's key twins.

    ``pairs`` is ``[(loser_id, survivor_id), ...]``. Call it before the loser's
    DELETE, inside the merge's transaction.
    """
    for table in await _tables(db):
        twin = _TWIN_SQL.format(table=table)
        for loser_id, survivor_id in pairs:
            await db.execute(
                f"DELETE FROM {table} l WHERE l.person_id = $1 AND EXISTS ({twin})",  # noqa: S608
                loser_id,
                survivor_id,
            )
            await db.execute(
                f"UPDATE {table} SET person_id = $2 WHERE person_id = $1",  # noqa: S608
                loser_id,
                survivor_id,
            )


async def preview_person_embeddings(db, *, winner_id: str, loser_id: str) -> dict:
    """What :func:`rehome_person_embeddings` would do to ``loser_id``'s rows, read-only.

    ``moved``: loser rows that move, live or archived. ``dropped``: loser rows the
    survivor's twin replaces. ``live_lost``: of those, live rows whose surviving
    twin is archived — a voice that stops matching until that row is restored.
    """
    counts = {"moved": 0, "dropped": 0, "live_lost": 0}
    for table in await _tables(db):
        twin = _TWIN_SQL.format(table=table)
        row = await db.fetchrow(
            "SELECT count(*) FILTER (WHERE NOT t.twin) AS moved,"
            "       count(*) FILTER (WHERE t.twin) AS dropped,"
            "       count(*) FILTER (WHERE t.twin AND t.live AND NOT t.twin_live) AS live_lost"
            "  FROM ("
            "    SELECT l.archived_at IS NULL AS live,"
            f"          EXISTS ({twin}) AS twin,"
            f"          EXISTS ({twin} AND w.archived_at IS NULL) AS twin_live"
            f"     FROM {table} l WHERE l.person_id = $1"  # noqa: S608
            "  ) t",
            loser_id,
            winner_id,
        )
        for key in counts:
            counts[key] += row[key]
    return counts
