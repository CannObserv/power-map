"""The person merge primitive's contract with callers outside the admin (#514).

The admin suites (`tests/api/admin/test_people_merge_canonical.py`,
`test_merge_identity_signals.py`) pin what a merge does to the data. These pin
what it hands back: the applier re-points the producer crosswalk after a merge,
and an assignment the merge dropped as a duplicate has an anchor of its own.
"""

from datetime import date

import pytest
import pytest_asyncio

from src.core.db import generate_id
from src.core.ingestion.crosswalk import PRODUCER_SOURCE, repoint_anchors
from src.core.person_merge import PersonNotFoundError, merge_person_into, preview_person_merge

pytestmark = [pytest.mark.integration]

ACTOR = "test-#514"


@pytest_asyncio.fixture(loop_scope="session")
async def db(db_pool):
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


async def _person(db, name):
    pid = generate_id()
    await db.execute("INSERT INTO people (id) VALUES ($1)", pid)
    await db.execute(
        "INSERT INTO person_names (id, person_id, name, is_canonical) VALUES ($1, $2, $3, TRUE)",
        generate_id(),
        pid,
        name,
    )
    return pid


async def _role(db):
    oid, rid = generate_id(), generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
    await db.execute(
        "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, 'Member')", rid, oid
    )
    return rid


async def _assign(db, person_id, role_id, start):
    aid = generate_id()
    await db.execute(
        "INSERT INTO role_assignments (id, person_id, role_id, start_date) VALUES ($1, $2, $3, $4)",
        aid,
        person_id,
        role_id,
        date.fromisoformat(start),
    )
    return aid


async def test_returns_the_assignments_dropped_as_duplicates(db):
    role = await _role(db)
    winner, loser = await _person(db, "Merge Return A"), await _person(db, "Merge Return B")
    survivor = await _assign(db, winner, role, "2020-01-01")
    dropped = await _assign(db, loser, role, "2020-01-01")
    moved = await _assign(db, loser, role, "2016-01-01")

    pairs = await merge_person_into(db, winner_id=winner, loser_id=loser, actor_email=ACTOR)

    assert pairs == [(dropped, survivor)]
    assert await db.fetchval("SELECT person_id FROM role_assignments WHERE id=$1", moved) == winner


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


async def test_an_anchored_loser_and_dropped_duplicate_follow_the_survivor(db):
    """#919: the merge re-points the anchors of every row it deletes, for every
    caller; the applier's own re-point after it then finds nothing to move."""
    role = await _role(db)
    winner, loser = await _person(db, "Anchor Merge A"), await _person(db, "Anchor Merge B")
    survivor = await _assign(db, winner, role, "2020-01-01")
    dropped = await _assign(db, loser, role, "2020-01-01")
    person_anchor = await _anchor(db, "person", loser)
    ra_anchor = await _anchor(db, "assignment", dropped)

    pairs = await merge_person_into(db, winner_id=winner, loser_id=loser, actor_email=ACTOR)

    state = "SELECT pm_id, resolution FROM producer_crosswalk WHERE producer_id=$1"
    assert tuple(await db.fetchrow(state, person_anchor)) == (winner, "merged")
    assert tuple(await db.fetchrow(state, ra_anchor)) == (survivor, "merged")
    assert await repoint_anchors(db, "person", [(loser, winner)]) == 0
    assert await repoint_anchors(db, "assignment", pairs) == 0


async def test_returns_no_pairs_when_nothing_collides(db):
    winner, loser = await _person(db, "Merge Return C"), await _person(db, "Merge Return D")
    await _assign(db, loser, await _role(db), "2019-01-01")

    assert await merge_person_into(db, winner_id=winner, loser_id=loser, actor_email=ACTOR) == []


async def _pronouns(db, person_id, value):
    await db.execute("UPDATE people SET personal_pronouns=$1 WHERE id=$2", value, person_id)


async def test_the_losers_pronouns_carry_to_a_winner_without_any(db):
    """#880: pronouns are read-visible, so a merge must not silently drop them."""
    winner, loser = await _person(db, "Merge Pronoun A"), await _person(db, "Merge Pronoun B")
    await _pronouns(db, loser, "she/her")

    await merge_person_into(db, winner_id=winner, loser_id=loser, actor_email=ACTOR)

    assert (
        await db.fetchval("SELECT personal_pronouns FROM people WHERE id=$1", winner) == "she/her"
    )


async def test_the_winners_own_pronouns_stand(db):
    """The survivor's value wins, as the observation write's fill-if-empty rule does."""
    winner, loser = await _person(db, "Merge Pronoun C"), await _person(db, "Merge Pronoun D")
    await _pronouns(db, winner, "they/them")
    await _pronouns(db, loser, "he/him")

    await merge_person_into(db, winner_id=winner, loser_id=loser, actor_email=ACTOR)

    assert (
        await db.fetchval("SELECT personal_pronouns FROM people WHERE id=$1", winner) == "they/them"
    )


async def test_a_missing_loser_raises_before_writing(db):
    winner = await _person(db, "Merge Return E")
    with pytest.raises(PersonNotFoundError):
        await merge_person_into(db, winner_id=winner, loser_id=generate_id(), actor_email=ACTOR)


async def test_events_naming_the_loser_follow_it_to_the_winner(db):
    """#611: the loser's own events and other people's links to it both re-point."""
    winner, loser = await _person(db, "Merge Events A"), await _person(db, "Merge Events B")
    spouse = await _person(db, "Merge Events C")
    owned, inbound = generate_id(), generate_id()
    await db.execute(
        "INSERT INTO entity_events (id, entity_type, entity_id, event_type_id, event_year)"
        " SELECT $1, 'person', $2, t.id, 1970 FROM entity_event_types t WHERE t.slug='birth'",
        owned,
        loser,
    )
    await db.execute(
        "INSERT INTO entity_events"
        " (id, entity_type, entity_id, event_type_id, linked_entity_type, linked_entity_id)"
        " SELECT $1, 'person', $2, t.id, 'person', $3"
        " FROM entity_event_types t WHERE t.slug='marriage'",
        inbound,
        spouse,
        loser,
    )

    await merge_person_into(db, winner_id=winner, loser_id=loser, actor_email=ACTOR)

    assert await db.fetchval("SELECT entity_id FROM entity_events WHERE id=$1", owned) == winner
    assert (
        await db.fetchval("SELECT linked_entity_id FROM entity_events WHERE id=$1", inbound)
        == winner
    )


# --- preview_person_merge: what the merge will do, stated before it does it ------

_IDTYPE_ROSTER = "person_wa_legislature_roster"


async def _name(db, person_id, name, name_type="legal", canonical=False):
    nid = generate_id()
    await db.execute(
        "INSERT INTO person_names (id, person_id, name, name_type, is_canonical)"
        " VALUES ($1, $2, $3, $4, $5)",
        nid,
        person_id,
        name,
        name_type,
        canonical,
    )
    return nid


async def _identifier(db, person_id, value):
    iid = generate_id()
    await db.execute(
        "INSERT INTO identifiers (id, entity_id, entity_identifier_type_id, value)"
        " SELECT $1, $2, id, $3 FROM entity_identifier_types WHERE slug = $4",
        iid,
        person_id,
        value,
        _IDTYPE_ROSTER,
    )
    return iid


async def _override(db, entity_type, entity_id, field, value, *, archived=False):
    await db.execute(
        "INSERT INTO curation_overlay (id, entity_type, entity_id, field, value, archived_at)"
        " VALUES ($1, $2, $3, $4, $5, CASE WHEN $6 THEN NOW() END)",
        generate_id(),
        entity_type,
        entity_id,
        field,
        value,
        archived,
    )


async def test_preview_states_each_row_the_merge_then_moves_or_drops(db):
    role, other_role = await _role(db), await _role(db)
    winner, loser = await _person(db, "Preview Winner"), await _person(db, "Preview Loser")
    twin = await _name(db, winner, "Shared Form", "alias")
    deduped = await _name(db, loser, "Shared Form", "variant")  # both display types → dedup
    moved_name = await _name(db, loser, "Only On Loser", "alias")
    survivor_ra = await _assign(db, winner, role, "2020-01-01")
    dropped_ra = await _assign(db, loser, role, "2020-01-01")
    moved_ra = await _assign(db, loser, other_role, "2012-01-01")
    ident = await _identifier(db, loser, "previewloser:1977")
    await _override(db, "person", loser, "name", "Loser Pick")
    await _override(db, "person", loser, "pronouns", "they/them")
    await _override(db, "person", winner, "name", "Winner Pick")
    canonical_loser_name = await db.fetchval(
        "SELECT id FROM person_names WHERE person_id=$1 AND is_canonical", loser
    )

    preview = await preview_person_merge(db, winner_id=winner, loser_id=loser)

    assert preview["names"] == sorted(
        [
            {"id": canonical_loser_name, "action": "move", "into": None},
            {"id": deduped, "action": "dedup", "into": twin},
            {"id": moved_name, "action": "move", "into": None},
        ],
        key=lambda n: n["id"],
    )
    assert preview["assignments"] == sorted(
        [
            {"id": dropped_ra, "action": "drop", "into": survivor_ra},
            {"id": moved_ra, "action": "move", "into": None},
        ],
        key=lambda a: a["id"],
    )
    assert preview["identifiers"] == [ident]
    assert preview["overlay"] == {"moved": ["pronouns"], "archived": ["name"], "history": []}

    await merge_person_into(db, winner_id=winner, loser_id=loser, actor_email=ACTOR)

    # Every "move" landed on the winner; every "dedup"/"drop" is gone.
    for row in preview["names"]:
        owner = await db.fetchval("SELECT person_id FROM person_names WHERE id=$1", row["id"])
        assert owner == (winner if row["action"] == "move" else None), row
    for row in preview["assignments"]:
        owner = await db.fetchval("SELECT person_id FROM role_assignments WHERE id=$1", row["id"])
        assert owner == (winner if row["action"] == "move" else None), row
    assert await db.fetchval("SELECT entity_id FROM identifiers WHERE id=$1", ident) == winner


async def test_preview_states_the_overlay_as_the_merge_will_write_it(db):
    """#498: only an active pin holds a field. The preview is the applier's statement of
    the merge's writes, so it must clash, archive and carry history exactly as
    `rehome_curation_overlay` does — a survivor's unpinned pin defends nothing."""
    winner, loser = await _person(db, "Denny Heck"), await _person(db, "Dennis L. Heck")
    await _override(db, "person", winner, "name", "Unpinned Earlier", archived=True)
    await _override(db, "person", loser, "name", "Loser Pick")
    await _override(db, "person", loser, "pronouns", "he/him", archived=True)

    preview = await preview_person_merge(db, winner_id=winner, loser_id=loser)

    assert preview["overlay"] == {"moved": ["name"], "archived": [], "history": ["pronouns"]}


# Rows this transaction has inserted, updated or deleted, across every user table.
_TXN_WRITES_SQL = (
    "SELECT coalesce(sum(n_tup_ins + n_tup_upd + n_tup_del), 0) FROM pg_stat_xact_user_tables"
)


async def test_preview_writes_nothing(db):
    """No table at all takes a write — not just the rows the merge would touch."""
    winner, loser = await _person(db, "Preview Idle A"), await _person(db, "Preview Idle B")
    await _assign(db, loser, await _role(db), "2001-01-01")
    before = await db.fetchval(_TXN_WRITES_SQL)
    assert before > 0, "the counter must see this transaction's own setup writes"

    await preview_person_merge(db, winner_id=winner, loser_id=loser)

    assert await db.fetchval(_TXN_WRITES_SQL) == before
    assert await db.fetchval("SELECT count(*) FROM people WHERE id=$1", loser) == 1


async def test_preview_of_a_missing_person_raises(db):
    winner = await _person(db, "Preview Missing")
    with pytest.raises(PersonNotFoundError):
        await preview_person_merge(db, winner_id=winner, loser_id=generate_id())


async def test_a_winners_misspelling_does_not_absorb_the_losers_real_name(db):
    """#857: misspelling is merge-distinct. The dedup deletes the *loser's* row,
    so as a display-class type a winner's misspelling "X" would delete the
    loser's legal "X" — the real name lost and the error kept."""
    winner = await _person(db, "Kaitlyn Ryan")
    await _name(db, winner, "Caitlin Ryan", "misspelling")
    loser = await _person(db, "Caitlin Ryan")
    await merge_person_into(db, winner_id=winner, loser_id=loser, actor_email=ACTOR)
    held = {
        (r["name"], r["name_type"])
        for r in await db.fetch(
            "SELECT name, name_type FROM person_names WHERE person_id=$1", winner
        )
    }
    assert held == {
        ("Kaitlyn Ryan", "legal"),
        ("Caitlin Ryan", "misspelling"),
        ("Caitlin Ryan", "legal"),
    }


async def test_two_identical_misspellings_collapse(db):
    winner = await _person(db, "Kaitlyn Ryan")
    await _name(db, winner, "Caitlin Ryan", "misspelling")
    loser = await _person(db, "Kaitlyn Ryan")
    await _name(db, loser, "Caitlin Ryan", "misspelling")
    await merge_person_into(db, winner_id=winner, loser_id=loser, actor_email=ACTOR)
    count = await db.fetchval(
        "SELECT count(*) FROM person_names WHERE person_id=$1 AND name_type='misspelling'", winner
    )
    assert count == 1


# --- #979: voice embeddings follow the loser to the survivor ---------------------

_EMB_TABLE = "person_embeddings_pyannote_community_1_embed"
_EMB_VEC = "[" + ",".join(["0.125"] * 256) + "]"


async def _embedding(db, person_id, job, *, ref=None, archived=False):
    """One embedding row on the (observo, job, 3, person, ref) key."""
    eid = generate_id()
    await db.execute(
        f"INSERT INTO {_EMB_TABLE}"  # noqa: S608
        " (id, person_id, embedding, embedding_dim, activity_ms, audio_sample_rate_hz,"
        "  source_service, source_job_id, source_segment, recorded_at, archived_at, source_ref)"
        " VALUES ($1, $2, $3::vector, 256, 1000, 16000, 'observo', $4, 3, now(),"
        "         CASE WHEN $5 THEN now() END, $6)",
        eid,
        person_id,
        _EMB_VEC,
        job,
        archived,
        ref,
    )
    return eid


async def _embedding_rows(db, ids):
    """id → (person_id, archived) for the ids still in the table."""
    rows = await db.fetch(
        f"SELECT id, person_id, archived_at IS NOT NULL AS archived FROM {_EMB_TABLE}"  # noqa: S608
        " WHERE id = ANY($1::text[])",
        ids,
    )
    return {r["id"]: (r["person_id"], r["archived"]) for r in rows}


async def test_the_losers_embeddings_live_and_archived_move_to_the_winner(db):
    """#979: the loser's rows used to cascade with its DELETE; now they move, ids kept."""
    winner, loser = await _person(db, "Voice Winner"), await _person(db, "Voice Loser")
    live = await _embedding(db, loser, "job_979_live")
    archived = await _embedding(db, loser, "job_979_archived", archived=True)

    await merge_person_into(db, winner_id=winner, loser_id=loser, actor_email=ACTOR)

    assert await _embedding_rows(db, [live, archived]) == {
        live: (winner, False),
        archived: (winner, True),
    }


async def test_an_embedding_key_collision_keeps_the_survivors_row(db):
    """#979: on one full key the survivor's row stands, whatever either row's state;
    a ref that differs is a different key, so that row moves."""
    winner, loser = await _person(db, "Twin Winner"), await _person(db, "Twin Loser")
    w_live = await _embedding(db, winner, "job_979_a")
    l_live_twin = await _embedding(db, loser, "job_979_a")
    w_archived = await _embedding(db, winner, "job_979_b", archived=True)
    l_live_over_archived = await _embedding(db, loser, "job_979_b")
    l_other_ref = await _embedding(db, loser, "job_979_a", ref="atom-1")
    every = [w_live, l_live_twin, w_archived, l_live_over_archived, l_other_ref]

    await merge_person_into(db, winner_id=winner, loser_id=loser, actor_email=ACTOR)

    assert await _embedding_rows(db, every) == {
        w_live: (winner, False),
        w_archived: (winner, True),
        l_other_ref: (winner, False),
    }


async def test_preview_counts_the_embeddings_the_merge_moves_and_drops(db):
    winner, loser = await _person(db, "Preview Voice W"), await _person(db, "Preview Voice L")
    await _embedding(db, winner, "job_979_p1")
    await _embedding(db, winner, "job_979_p2", archived=True)
    await _embedding(db, loser, "job_979_p1")  # dropped: the winner's live twin stands
    await _embedding(db, loser, "job_979_p2")  # dropped: a live vector lost to an archived twin
    await _embedding(db, loser, "job_979_p3", archived=True)  # moves
    await _embedding(db, loser, "job_979_p4")  # moves

    preview = await preview_person_merge(db, winner_id=winner, loser_id=loser)

    assert preview["embeddings"] == {"moved": 2, "dropped": 2, "live_lost": 1}

    await merge_person_into(db, winner_id=winner, loser_id=loser, actor_email=ACTOR)

    held = await db.fetchval(
        f"SELECT count(*) FROM {_EMB_TABLE} WHERE person_id=$1",  # noqa: S608
        winner,
    )
    assert held == 2 + preview["embeddings"]["moved"]
