"""DB-level contract of the embedding provenance sub-key ``source_ref`` (#972).

The API validates the ref's shape too; these pin the database's own guards, so a
writer that bypasses the route (an admin script, a future model's path) meets
the same key and the same shape.
"""

import asyncpg
import pytest
import pytest_asyncio

from src.core.db import generate_id

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture(loop_scope="session")
async def db(db_pool):
    """A connection inside a transaction rolled back after the test."""
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


_TABLE = "person_embeddings_pyannote_community_1_embed"
_VEC = "[" + ",".join(["0.1"] * 256) + "]"


async def _insert(db, pid: str, ref: str | None) -> None:
    await db.execute(
        f"""
        INSERT INTO {_TABLE}
            (id, person_id, embedding, embedding_dim, activity_ms, audio_sample_rate_hz,
             source_service, source_job_id, source_segment, recorded_at, source_ref)
        VALUES ($1, $2, $3::vector, 256, 1, 16000, 'observo', 'job_db_ref', 5, now(), $4)
        """,
        generate_id(),
        pid,
        _VEC,
        ref,
    )


@pytest_asyncio.fixture(loop_scope="session")
async def pid(db):
    person_id = generate_id()
    await db.execute("INSERT INTO people (id) VALUES ($1)", person_id)
    return person_id


async def test_two_null_refs_on_one_key_collide(db, pid):
    """NULLS NOT DISTINCT: a missing ref is one slot, exactly as before #972."""
    await _insert(db, pid, None)
    with pytest.raises(asyncpg.UniqueViolationError):
        async with db.transaction():
            await _insert(db, pid, None)


async def test_distinct_refs_on_one_key_coexist(db, pid):
    for ref in (None, "span:3f9a1c0e7b2d4a61", "atom:SPEAKER_01"):
        await _insert(db, pid, ref)
    n = await db.fetchval(f"SELECT count(*) FROM {_TABLE} WHERE person_id = $1", pid)
    assert n == 3


@pytest.mark.parametrize("ref", ["", "x" * 65, "span a1", ":span"])
async def test_malformed_ref_violates_the_check(db, pid, ref):
    with pytest.raises(asyncpg.CheckViolationError):
        async with db.transaction():
            await _insert(db, pid, ref)
