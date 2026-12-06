"""apply_schema restores inline CHECKs on pre-existing DBs (#307 CR, #312, #315).

``CREATE TABLE IF NOT EXISTS`` no-ops on an existing table, so constraints
added inline to the CREATE never reach a DB whose table predates them — prod
was missing ``entity_events_event_year_check`` (and ``chk_at_requires_year``)
entirely while fresh DBs had both. The #312 sweep found five more in the same
state (``field_confidence``/``import_provenance`` entity_type checks +
``import_batches`` count checks): their only reconciliation was a
replace-if-stale ``IF EXISTS (... NOT LIKE ...)`` guard (or none at all), which
no-ops when the constraint is *entirely absent*. The companion DO blocks must
ADD each constraint when absent, not only replace an old clause.

The same no-op also masks *modifiers* added inline after the fact — an FK's
``ON DELETE`` action, not just its presence. #315: prod's
``entity_events_event_place_address_id_fkey`` was plain NO ACTION while the
inline ``REFERENCES … ON DELETE SET NULL`` never applied, so hard-deleting an
address referenced by an event errored in prod but nulled the ref on fresh DBs.
``test_apply_schema_repairs_fk_on_delete_action`` reproduces that drift shape
(constraint present, wrong ``confdeltype``) — distinct from the absence shape
above — and asserts apply_schema repairs the action.

Non-transactional on purpose: apply_schema's phase 2 runs CREATE INDEX
CONCURRENTLY, which cannot execute inside a transaction. Dropping a constraint
and re-running apply_schema restores the exact prior state, so the test is
self-cleaning.
"""

import pytest

from src.core.db import apply_schema, generate_id

pytestmark = [
    pytest.mark.integration,
]

_CONSTRAINT_DEF_SQL = """
SELECT pg_get_constraintdef(oid)
FROM pg_constraint
WHERE conrelid = $1::regclass AND conname = $2
"""

_CONSTRAINT_COUNT_SQL = """
SELECT count(*)
FROM pg_constraint
WHERE conrelid = $1::regclass AND conname = $2
"""


@pytest.mark.parametrize(
    ("table", "conname", "expected_fragments"),
    [
        # #307 CR — entity_events.
        ("entity_events", "entity_events_event_year_check", ("event_year <> 0",)),
        ("entity_events", "chk_at_requires_year", ("event_at IS NULL",)),
        # #312 — entity_type + count checks missing in prod. Pin the full
        # entity_type value set, not just 'jurisdiction' (a re-add that dropped
        # 'role_assignment' would otherwise pass).
        (
            "field_confidence",
            "field_confidence_entity_type_check",
            ("organization", "person", "role_assignment", "jurisdiction"),
        ),
        (
            "import_provenance",
            "import_provenance_entity_type_check",
            ("organization", "person", "role_assignment", "jurisdiction"),
        ),
        ("import_batches", "import_batches_row_count_check", ("row_count >= 0",)),
        ("import_batches", "import_batches_loaded_count_check", ("loaded_count >= 0",)),
        ("import_batches", "import_batches_error_count_check", ("error_count >= 0",)),
        # #671 — the closed membership vocabulary on an existing table.
        (
            "role_assignments",
            "chk_ra_membership_type",
            ("principal", "substitute", "ex_officio", "acting"),
        ),
        # #857 — the misspelling name type, and its never-canonical backstop.
        ("person_names", "person_names_name_type_check", ("'variant'", "'misspelling'")),
        (
            "person_names",
            "chk_person_canonical_name_type",
            ("is_canonical", "'deadname'", "'misspelling'"),
        ),
        # #972 — the embedding provenance sub-key's shape.
        (
            "person_embeddings_pyannote_community_1_embed",
            "pep_community1_embed_source_ref_check",
            ("source_ref", "{0,63}"),
        ),
        # #595 — address standardization provenance, the full value set.
        (
            "addresses",
            "addresses_standardization_status_check",
            (
                "'standardized'",
                "'declined'",
                "'unavailable'",
                "'rejected'",
                "'unsupported'",
                "'no_result'",
                "'local'",
            ),
        ),
    ],
)
async def test_apply_schema_adds_missing_check(db_pool, table, conname, expected_fragments):
    async with db_pool.acquire() as conn:
        await conn.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {conname}")
        assert await conn.fetchval(_CONSTRAINT_DEF_SQL, table, conname) is None

        await apply_schema(conn)
        constraint_def = await conn.fetchval(_CONSTRAINT_DEF_SQL, table, conname)
        assert constraint_def is not None
        for fragment in expected_fragments:
            assert fragment in constraint_def

        # Idempotent: a second apply must not re-add (guards are ADD-when-absent,
        # not unconditional DROP+ADD) — exactly one constraint of this name, same
        # definition. Regression on the #168/#312 mutual-exclusivity contract.
        await apply_schema(conn)
        assert await conn.fetchval(_CONSTRAINT_COUNT_SQL, table, conname) == 1
        assert await conn.fetchval(_CONSTRAINT_DEF_SQL, table, conname) == constraint_def


_CONFDELTYPE_SQL = """
SELECT confdeltype::text
FROM pg_constraint
WHERE conrelid = $1::regclass AND conname = $2
"""


async def test_apply_schema_repairs_fk_on_delete_action(db_pool):
    """apply_schema fixes an FK whose ON DELETE action drifted (#315).

    The #307/#312-class no-op masks modifiers, not just presence: prod's
    ``entity_events_event_place_address_id_fkey`` was NO ACTION (``confdeltype
    = 'a'``) while the inline ``ON DELETE SET NULL`` never applied to the
    pre-existing table. Reproduce that exact drift shape — constraint present,
    wrong action — then assert apply_schema repairs it to SET NULL
    (``confdeltype = 'n'``). Absence-only reconciliation (the CHECK harness
    above) would no-op here, so this needs its own confdeltype-keyed DO block.
    """
    table = "entity_events"
    conname = "entity_events_event_place_address_id_fkey"
    async with db_pool.acquire() as conn:
        # Simulate prod: drop the SET NULL variant, re-add as plain NO ACTION.
        await conn.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {conname}")
        await conn.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {conname} "
            "FOREIGN KEY (event_place_address_id) REFERENCES addresses(id)"
        )
        assert await conn.fetchval(_CONFDELTYPE_SQL, table, conname) == "a"

        await apply_schema(conn)
        assert await conn.fetchval(_CONFDELTYPE_SQL, table, conname) == "n"
        repaired_def = await conn.fetchval(_CONSTRAINT_DEF_SQL, table, conname)
        assert "ON DELETE SET NULL" in repaired_def

        # Idempotent: a second apply must not churn the already-correct FK.
        await apply_schema(conn)
        assert await conn.fetchval(_CONSTRAINT_COUNT_SQL, table, conname) == 1
        assert await conn.fetchval(_CONSTRAINT_DEF_SQL, table, conname) == repaired_def


async def test_apply_schema_relaxes_voice_embedding_key_provenance(db_pool):
    """#543: an embedding table that predates the fix loses NOT NULL and gains SET NULL.

    Reproduce prod's shape — ``created_by_key_id`` NOT NULL, FK at plain NO ACTION
    (``confdeltype = 'a'``) — then assert apply_schema repairs both halves. The
    inline change alone no-ops on an existing table (the #315 modifier-drift class).
    """
    table = "person_embeddings_pyannote_community_1_embed"
    conname = "person_embeddings_pyannote_community_1_e_created_by_key_id_fkey"
    nullable_sql = (
        "SELECT is_nullable FROM information_schema.columns"
        " WHERE table_name = $1 AND column_name = 'created_by_key_id'"
    )
    oid_sql = "SELECT oid FROM pg_constraint WHERE conrelid = $1::regclass AND conname = $2"
    async with db_pool.acquire() as conn:
        await conn.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {conname}")
        await conn.execute(f"ALTER TABLE {table} ALTER COLUMN created_by_key_id SET NOT NULL")
        await conn.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {conname} "
            "FOREIGN KEY (created_by_key_id) REFERENCES api_keys(id)"
        )
        assert await conn.fetchval(_CONFDELTYPE_SQL, table, conname) == "a"
        assert await conn.fetchval(nullable_sql, table) == "NO"

        await apply_schema(conn)
        assert await conn.fetchval(_CONFDELTYPE_SQL, table, conname) == "n"
        assert await conn.fetchval(nullable_sql, table) == "YES"
        repaired_oid = await conn.fetchval(oid_sql, table, conname)

        # Idempotent: a second apply leaves the already-correct FK alone — the same
        # pg_constraint row, not a DROP + re-ADD that reproduces the definition while
        # re-locking and re-validating the table on every restart's apply.
        await apply_schema(conn)
        assert await conn.fetchval(_CONSTRAINT_COUNT_SQL, table, conname) == 1
        assert await conn.fetchval(oid_sql, table, conname) == repaired_oid


async def test_apply_schema_swaps_the_full_overlay_index_for_the_partial_one(db_pool):
    """#498: a database that predates unpin-as-archive carries the full unique index,
    and `CREATE UNIQUE INDEX IF NOT EXISTS` no-ops on it by name — without its own
    block, every existing database would refuse a re-pin after an unpin."""
    async with db_pool.acquire() as conn:
        await conn.execute("DROP INDEX IF EXISTS uq_curation_overlay_entity_field")
        await conn.execute(
            "CREATE UNIQUE INDEX uq_curation_overlay_entity_field"
            " ON curation_overlay (entity_type, entity_id, field)"
        )

        await apply_schema(conn)

        indexdef = await conn.fetchval(
            "SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_curation_overlay_entity_field'"
        )
    assert "WHERE (archived_at IS NULL)" in indexdef


async def test_apply_schema_adds_archived_by_to_an_overlay_that_predates_it(db_pool):
    """CR 6: `archived_by` arrived after `archived_at`; a table without it gains it —
    with its foreign key — from `ADD COLUMN IF NOT EXISTS` alone."""
    async with db_pool.acquire() as conn:
        await conn.execute("ALTER TABLE curation_overlay DROP COLUMN IF EXISTS archived_by")

        await apply_schema(conn)

        fk = await conn.fetchval(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE conrelid = 'curation_overlay'::regclass AND contype = 'f'"
            "   AND pg_get_constraintdef(oid) LIKE 'FOREIGN KEY (archived_by)%'"
        )
    assert fk == "FOREIGN KEY (archived_by) REFERENCES app_users(id) ON DELETE SET NULL"


async def test_apply_schema_adds_exported_producer_id_backfilled_from_the_export(db_pool):
    """#525: a crosswalk that predates `exported_producer_id` gains it, with every
    seeded row backfilled from `producer_id` (the anchor id it was keyed on) and
    the partial unique index the seed matches on. A row with no export — the
    applier's own create — stays NULL."""
    seeded, minted = generate_id(), generate_id()
    async with db_pool.acquire() as conn:
        await conn.execute(
            "ALTER TABLE producer_crosswalk DROP COLUMN IF EXISTS exported_producer_id"
        )
        try:
            for row_id, sha in ((seeded, "sha256:test-525"), (minted, None)):
                await conn.execute(
                    "INSERT INTO producer_crosswalk"
                    " (id, source, kind, producer_id, exported_pm_id, pm_id, resolution,"
                    "  export_sha256)"
                    " VALUES ($1, 'test-525', 'person', $1, $1, $1, 'live', $2)",
                    row_id,
                    sha,
                )

            await apply_schema(conn)

            exported = dict(
                await conn.fetch(
                    "SELECT id, exported_producer_id FROM producer_crosswalk WHERE id = ANY($1)",
                    [seeded, minted],
                )
            )
            indexdef = await conn.fetchval(
                "SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_producer_crosswalk_exported'"
            )
        finally:
            await conn.execute(
                "DELETE FROM producer_crosswalk WHERE id = ANY($1)", [seeded, minted]
            )
    assert exported == {seeded: seeded, minted: None}
    assert "(source, kind, exported_producer_id)" in indexdef
    assert "WHERE (exported_producer_id IS NOT NULL)" in indexdef


async def test_apply_schema_adds_retracted_at_to_a_crosswalk_that_predates_it(db_pool):
    """#527: `ADD COLUMN IF NOT EXISTS` is the whole reconciliation — a nullable
    timestamp, NULL on every existing row, since nothing has been retracted yet."""
    async with db_pool.acquire() as conn:
        await conn.execute("ALTER TABLE producer_crosswalk DROP COLUMN IF EXISTS retracted_at")

        await apply_schema(conn)

        col = await conn.fetchrow(
            "SELECT data_type, is_nullable FROM information_schema.columns"
            " WHERE table_name = 'producer_crosswalk' AND column_name = 'retracted_at'"
        )
    assert col is not None
    assert (col["data_type"], col["is_nullable"]) == ("timestamp with time zone", "YES")


_EIT_CHECK = "entity_identifier_types_entity_type_check"
#: The CHECK as every database held it before #808: no 'role'.
_PRE_808_EIT_CHECK = (
    "CHECK (entity_type IN ('organization', 'person', 'role_assignment', 'jurisdiction'))"
)


@pytest.mark.parametrize("starting_shape", ["pre_808", "absent"])
async def test_apply_schema_admits_role_in_the_identifier_type_check(db_pool, starting_shape):
    """#808: a database holding today's CHECK, or none, ends up admitting 'role'.

    The old reconcile matched ``NOT LIKE '%jurisdiction%'``, which today's clause
    passes, and ``'role'`` is a substring of ``'role_assignment'`` — so the marker
    must be the rendered literal ``'role'::text``. A second apply keeps the same
    pg_constraint row (no DROP + re-ADD on every restart).
    """
    oid_sql = "SELECT oid FROM pg_constraint WHERE conrelid = $1::regclass AND conname = $2"
    async with db_pool.acquire() as conn:
        await conn.execute(
            f"ALTER TABLE entity_identifier_types DROP CONSTRAINT IF EXISTS {_EIT_CHECK}"
        )
        if starting_shape == "pre_808":
            # NOT VALID: this database already holds the seeded role types, which a
            # real pre-#808 database never did; the reconcile must replace it anyway.
            await conn.execute(
                f"ALTER TABLE entity_identifier_types"
                f" ADD CONSTRAINT {_EIT_CHECK} {_PRE_808_EIT_CHECK} NOT VALID"
            )
            before = await conn.fetchval(_CONSTRAINT_DEF_SQL, "entity_identifier_types", _EIT_CHECK)
            assert "'role'::text" not in before

        await apply_schema(conn)
        repaired = await conn.fetchval(_CONSTRAINT_DEF_SQL, "entity_identifier_types", _EIT_CHECK)
        assert "NOT VALID" not in repaired
        for fragment in (
            "'organization'",
            "'person'",
            "'role'",
            "'role_assignment'",
            "'jurisdiction'",
        ):
            assert fragment in repaired
        repaired_oid = await conn.fetchval(oid_sql, "entity_identifier_types", _EIT_CHECK)

        await apply_schema(conn)
        assert (
            await conn.fetchval(_CONSTRAINT_COUNT_SQL, "entity_identifier_types", _EIT_CHECK) == 1
        )
        assert await conn.fetchval(oid_sql, "entity_identifier_types", _EIT_CHECK) == repaired_oid


_BIRTH_REQUIRES_YEAR_SQL = "SELECT requires_year FROM entity_event_types WHERE slug = 'birth'"


async def test_apply_schema_drops_retired_month_requires_year(db_pool):
    """#947: a DB that still has chk_month_requires_year (prod) loses it on apply.

    The inverse of the add-when-absent cases above. A fresh build has no inline
    CHECK, and the shared test DB loses it on the first apply, so only re-adding
    it first proves the reconciliation DROP. The seed flip is proved the same
    way: set ``birth.requires_year`` back, then apply. Self-cleaning: the apply
    leaves exactly the state the schema declares.
    """
    table, conname = "entity_events", "chk_month_requires_year"
    async with db_pool.acquire() as conn:
        await conn.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {conname}")
        await conn.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {conname}"
            " CHECK (event_month IS NULL OR event_year IS NOT NULL) NOT VALID"
        )
        await conn.execute(
            "UPDATE entity_event_types SET requires_year = TRUE WHERE slug = 'birth'"
        )

        await apply_schema(conn)
        assert await conn.fetchval(_CONSTRAINT_COUNT_SQL, table, conname) == 0
        assert await conn.fetchval(_BIRTH_REQUIRES_YEAR_SQL) is False

        # Idempotent: a second apply on the relaxed DB changes nothing.
        await apply_schema(conn)
        assert await conn.fetchval(_CONSTRAINT_COUNT_SQL, table, conname) == 0


_EMBED_KEY_DEF_NEW = (
    "UNIQUE NULLS NOT DISTINCT"
    " (source_service, source_job_id, source_segment, person_id, source_ref)"
)


async def test_apply_schema_swaps_the_embedding_key_for_the_source_ref_key(db_pool):
    """#972: an embedding table that predates ``source_ref`` gains the column, its
    CHECK, and the 5-column ``NULLS NOT DISTINCT`` key under the old key's name.

    Reproduce prod's shape — no ``source_ref`` column (dropping it drops the new
    key and CHECK with it), the 4-column key re-added under the same name — then
    assert apply_schema swaps it. The inline change alone no-ops on an existing
    table. Idempotent: a second apply keeps the same pg_constraint rows, not a
    DROP + re-ADD that rebuilds the unique index on every restart.
    """
    table = "person_embeddings_pyannote_community_1_embed"
    key = "person_embeddings_pyannote_community_1_embed_source_unique"
    check = "pep_community1_embed_source_ref_check"
    oid_sql = "SELECT oid FROM pg_constraint WHERE conrelid = $1::regclass AND conname = $2"
    column_sql = (
        "SELECT is_nullable FROM information_schema.columns"
        " WHERE table_name = $1 AND column_name = 'source_ref'"
    )
    async with db_pool.acquire() as conn:
        await conn.execute(f"ALTER TABLE {table} DROP COLUMN IF EXISTS source_ref")
        await conn.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {key}")
        await conn.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {key}"
            " UNIQUE (source_service, source_job_id, source_segment, person_id)"
        )
        assert await conn.fetchval(column_sql, table) is None

        await apply_schema(conn)
        assert await conn.fetchval(column_sql, table) == "YES"
        assert await conn.fetchval(_CONSTRAINT_DEF_SQL, table, key) == _EMBED_KEY_DEF_NEW
        assert await conn.fetchval(_CONSTRAINT_COUNT_SQL, table, check) == 1
        key_oid = await conn.fetchval(oid_sql, table, key)
        check_oid = await conn.fetchval(oid_sql, table, check)

        await apply_schema(conn)
        assert await conn.fetchval(oid_sql, table, key) == key_oid
        assert await conn.fetchval(oid_sql, table, check) == check_oid
