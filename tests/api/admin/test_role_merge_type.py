"""A role merge carries the role-type decision and drops derived suggestions (#303 step 3).

Through the merge route itself, so the wiring is tested, not just the helper:
the survivor keeps its own decision; with none it takes the loser's manual rows
and its ``org_*`` type, but never over a producer's type; the loser's rules and
Jev rows go with the loser, leaving nothing for the ancillary-orphans audit.
"""

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from src.api.admin.deps import get_db
from src.api.main import app
from src.core import role_classification as rc
from src.core.db import generate_id

pytestmark = [pytest.mark.integration]

AUTH = {"X-ExeDev-UserID": "usr_test", "X-ExeDev-Email": "admin@test.com"}


@pytest_asyncio.fixture(loop_scope="session")
async def db(db_pool):
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


@pytest_asyncio.fixture(loop_scope="session")
async def client(db):
    async def _get_db_override():
        yield db

    app.dependency_overrides[get_db] = _get_db_override
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", follow_redirects=False
    ) as c:
        yield c
    app.dependency_overrides.pop(get_db, None)


async def _pair(db, winner_type=None) -> tuple[str, str, str]:
    org, winner, loser = generate_id(), generate_id(), generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", org)
    await db.execute(
        "INSERT INTO roles (id, organization_id, title, role_type_id)"
        " VALUES ($1, $3, 'Owner', (SELECT id FROM role_types WHERE slug = $4)),"
        "        ($2, $3, 'Co-Owner', NULL)",
        winner,
        loser,
        org,
        winner_type,
    )
    await rc.apply_rules(db, await rc.plan_rules(db))
    return org, winner, loser


async def _merge(client, org, winner, loser):
    r = await client.post(f"/admin/orgs/{org}/roles/{winner}/merge/{loser}/", headers=AUTH)
    assert r.status_code == 303, r.text


async def _type(db, role_id):
    return await db.fetchval(
        "SELECT t.slug FROM roles r LEFT JOIN role_types t ON t.id = r.role_type_id"
        " WHERE r.id = $1",
        role_id,
    )


async def _rows(db, role_id):
    return await db.fetch(
        "SELECT source, manual_action FROM classification_suggestions"
        " WHERE entity_type = 'role' AND entity_id = $1 ORDER BY created_at, id",
        role_id,
    )


async def test_an_undecided_survivor_takes_the_losers_decision(client, db):
    org, winner, loser = await _pair(db)
    await rc.record_role_decision(
        db, role_id=loser, action="accept", role_type="org_owner", source="rules"
    )

    await _merge(client, org, winner, loser)

    assert await _type(db, winner) == "org_owner"
    assert await rc.is_decided(db, winner)
    assert await _rows(db, loser) == []


async def test_a_decided_survivor_keeps_its_own(client, db):
    org, winner, loser = await _pair(db)
    await rc.record_role_decision(db, role_id=winner, action="set", role_type="org_founder")
    await rc.record_role_decision(db, role_id=loser, action="set", role_type="org_owner")

    await _merge(client, org, winner, loser)

    assert await _type(db, winner) == "org_founder"
    assert await _rows(db, loser) == []


async def test_a_producers_type_on_the_survivor_is_never_overwritten(client, db):
    org, winner, loser = await _pair(db, winner_type="party_member")
    await rc.record_role_decision(db, role_id=loser, action="set", role_type="org_owner")

    await _merge(client, org, winner, loser)

    assert await _type(db, winner) == "party_member"
    assert await _rows(db, loser) == []


async def _named_org(db, name) -> str:
    org = generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", org)
    await db.execute(
        "INSERT INTO organization_names (id, organization_id, name, is_canonical)"
        " VALUES ($1, $2, $3, TRUE)",
        generate_id(),
        org,
        name,
    )
    return org


async def test_an_org_merge_carries_an_absorbed_roles_decision(client, db):
    """#919: the org merge folds a role pair through the same role merge, type carry
    included; before, the loser role's suggestion rows stayed on a deleted id."""
    win_org, lose_org = await _named_org(db, "Type Carry Win"), await _named_org(db, "Type Lose")
    winner, loser = generate_id(), generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title)"
        " VALUES ($1, $2, 'Owner'), ($3, $4, 'Owner')",
        winner,
        win_org,
        loser,
        lose_org,
    )
    await rc.record_role_decision(db, role_id=loser, action="set", role_type="org_owner")

    r = await client.post(
        f"/admin/orgs/{win_org}/merge-with/{lose_org}/",
        data={"merge_role_pairs": f"{winner}:{loser}"},
        headers=AUTH,
    )

    assert r.status_code == 303, r.text
    assert await _type(db, winner) == "org_owner"
    assert await _rows(db, loser) == []
