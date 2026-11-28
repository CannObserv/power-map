"""The Jev role-type question (#303 step 3): options, state, and what is never sent."""

import pytest
import pytest_asyncio

from src.core import role_type_question as rq
from src.core.db import generate_id

ORG_TYPES = (
    "org_owner",
    "org_founder",
    "org_executive",
    "org_officer",
    "org_board_member",
    "org_lobbyist",
    "org_member",
)


def test_options_are_the_seven_org_types_then_none():
    assert tuple(rq.CRITERIA) == (*ORG_TYPES, "none")
    assert all(text.strip() for text in rq.CRITERIA.values())


def test_one_choice_question_named_role_type():
    (name, question), *rest = rq.build_questions(rq.CRITERIA).items()
    assert rest == []
    assert name == rq.QUESTION_NAME == "role_type"
    assert question["type"] == "choice"
    assert question["criteria"] == rq.CRITERIA


def test_state_is_the_role_and_its_org_and_nothing_about_a_person():
    state = rq.build_state(
        rq.RoleState(
            title="  Executive   Director ",
            org_name="Acme Co",
            org_kind="Business",
            org_listed_in=("WA Secretary of State",),
        )
    )
    assert state["context"] == rq.CONTEXT
    assert state["role"] == {
        "title": "Executive Director",
        "org_name": "Acme Co",
        "org_kind": "Business",
        "org_listed_in": ["WA Secretary of State"],
    }


@pytest_asyncio.fixture(loop_scope="session")
async def db(db_pool):
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


@pytest.mark.integration
async def test_the_options_are_exactly_the_seeded_org_role_types(db):
    seeded = [
        r["slug"]
        for r in await db.fetch("SELECT slug FROM role_types WHERE slug LIKE 'org\\_%' ORDER BY id")
    ]
    assert seeded == list(ORG_TYPES)


@pytest.mark.integration
async def test_load_states_reads_title_org_name_kind_and_registries(db):
    org, other = generate_id(), generate_id()
    for oid in (org, other):
        await db.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
    await db.execute(
        "INSERT INTO organization_names (id, organization_id, name, is_canonical)"
        " VALUES ($1, $2, 'Question Test Org', TRUE)",
        generate_id(),
        org,
    )
    await db.execute(
        "UPDATE organizations SET org_kind_id = (SELECT id FROM org_kinds WHERE slug='business')"
        " WHERE id = $1",
        org,
    )
    wslcb = await db.fetchval(
        "SELECT id FROM entity_identifier_types WHERE slug = 'org_wslcb' AND NOT is_internal"
    )
    await db.execute(
        "INSERT INTO identifiers (id, entity_id, entity_identifier_type_id, value)"
        " VALUES ($1, $2, $3, '123')",
        generate_id(),
        org,
        wslcb,
    )
    role, bare = generate_id(), generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, 'Owner'), ($3, $4, 'CEO')",
        role,
        org,
        bare,
        other,
    )

    states = await rq.load_states(db, [role, bare])

    full_name = await db.fetchval(
        "SELECT full_name FROM entity_identifier_types WHERE id=$1", wslcb
    )
    assert states[role] == rq.RoleState("Owner", "Question Test Org", "Business", (full_name,))
    assert states[bare] == rq.RoleState("CEO", "", None, ())
