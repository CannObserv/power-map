"""The partial expression index behind the Person email lookup (#875).

``POST /people/lookup-by-email`` matches ``lower(value)`` among Person ``email``
contact methods; the index carries that expression and that predicate. It is
non-unique: one address can sit on two Persons until a merge resolves them.
"""

import pytest

from src.api.public.people import _EMAIL_HOLDERS_SQL
from src.api.public.schemas import EMAIL_LOOKUP_MAX_HOLDERS

pytestmark = [pytest.mark.integration]

INDEX = "idx_contact_methods_person_email_lower"


async def test_index_is_partial_on_lower_value_and_not_unique(db_pool):
    async with db_pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT pg_get_indexdef(i.indexrelid) AS def, i.indisunique
               FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
               WHERE c.relname = $1""",
            INDEX,
        )
    assert row is not None, f"{INDEX} missing"
    assert not row["indisunique"]
    d = row["def"]
    assert "lower(value)" in d
    assert "entity_type = 'person'" in d
    assert "contact_type = 'email'" in d


async def test_the_lookup_query_uses_the_index(db_pool):
    """The route's SQL repeats the partial predicate, so the planner picks the
    index once Person emails are many: 2,000 seeded in a rolled-back transaction,
    then ANALYZE. Its row estimate (``pg_class.reltuples``) is written in place
    and survives the rollback, so a second ANALYZE afterwards puts it back."""
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            await conn.execute(
                """INSERT INTO people (id)
                   SELECT 'IDX875' || lpad(g::text, 20, '0') FROM generate_series(1, 2000) g"""
            )
            await conn.execute(
                """INSERT INTO contact_methods (id, entity_type, entity_id, contact_type, value)
                   SELECT 'CM875' || lpad(g::text, 21, '0'), 'person',
                          'IDX875' || lpad(g::text, 20, '0'), 'email', 'p' || g || '@example.org'
                   FROM generate_series(1, 2000) g"""
            )
            await conn.execute("ANALYZE contact_methods")
            plan = await conn.fetch(
                "EXPLAIN " + _EMAIL_HOLDERS_SQL, "p1234@example.org", EMAIL_LOOKUP_MAX_HOLDERS + 1
            )
        finally:
            await tr.rollback()
            await conn.execute("ANALYZE contact_methods")
        reltuples, rows = await conn.fetchrow(
            "SELECT (SELECT reltuples FROM pg_class WHERE relname = 'contact_methods'),"
            " (SELECT count(*) FROM contact_methods)"
        )
    text = "\n".join(r[0] for r in plan)
    assert INDEX in text, text
    assert reltuples == rows, "the seeded rows' row estimate outlived the rollback"
