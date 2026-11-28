"""Admin role page › Type suggestions, and the structural edit's record (#303 step 3).

The panel shows each source's latest answer and the decision; Accept, Set,
Dismiss and Clear go through ``record_role_decision``. A role a producer or the
structural edit typed is read-only here. The structural edit records a type it
changes as a ``manual`` row, so bulk accept treats that role as decided.
"""

import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from src.api.admin.deps import get_db
from src.api.main import app
from src.core import role_classification as rc
from src.core.db import generate_id

pytestmark = [pytest.mark.integration]

AUTH = {"X-ExeDev-UserID": "usr_roletype_test", "X-ExeDev-Email": "roletype@test.com"}
HTMX = {**AUTH, "HX-Request": "true"}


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


async def _role(db, title="Owner", type_slug=None) -> str:
    org, role = generate_id(), generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", org)
    await db.execute(
        "INSERT INTO roles (id, organization_id, title, role_type_id)"
        " VALUES ($1, $2, $3, (SELECT id FROM role_types WHERE slug = $4))",
        role,
        org,
        title,
        type_slug,
    )
    return role


async def _suggest(db, role_id, source, value, confidence=None):
    await db.execute(
        "INSERT INTO classification_suggestions"
        " (id, entity_type, entity_id, field, source, value, model, confidence)"
        " VALUES ($1, 'role', $2, 'role_type', $3, $4, $5, $6)",
        generate_id(),
        role_id,
        source,
        value,
        rc.RULES_VERSION if source == "rules" else "jev-1.14.0",
        confidence,
    )


async def _type(db, role_id):
    return await db.fetchval(
        "SELECT t.slug FROM roles r LEFT JOIN role_types t ON t.id = r.role_type_id"
        " WHERE r.id = $1",
        role_id,
    )


def _flash(resp) -> dict:
    return json.loads(resp.headers["HX-Trigger"])["showFlash"]


async def test_the_role_page_hosts_the_panel(client, db):
    role = await _role(db)
    r = await client.get(f"/admin/roles/{role}/", headers=AUTH)
    assert r.status_code == 200
    assert f'hx-get="/admin/roles/{role}/type/"' in r.text


async def test_panel_lists_suggestions_with_accept_buttons(client, db):
    role = await _role(db)
    await _suggest(db, role, "rules", "org_owner")
    await _suggest(db, role, "jev", "org_founder", 0.83)
    r = await client.get(f"/admin/roles/{role}/type/", headers=HTMX)
    assert r.status_code == 200
    assert "Undecided" in r.text
    assert "Accept Organization Owner" in r.text
    assert "Accept Organization Founder" in r.text
    assert "83%" in r.text
    assert f'id="type-select-{role}"' in r.text


async def test_accept_set_dismiss_clear_through_the_panel(client, db):
    role = await _role(db)
    await _suggest(db, role, "rules", "org_owner")
    url = f"/admin/roles/{role}/type/"

    r = await client.post(
        url, data={"action": "accept", "role_type": "org_owner", "source": "rules"}, headers=HTMX
    )
    assert _flash(r)["level"] == "success"
    assert "accepted from Rules" in r.text
    assert await _type(db, role) == "org_owner"

    r = await client.post(url, data={"action": "set", "role_type": "org_founder"}, headers=HTMX)
    assert await _type(db, role) == "org_founder"
    r = await client.post(url, data={"action": "dismiss"}, headers=HTMX)
    assert "Dismissed" in r.text and await _type(db, role) is None
    r = await client.post(url, data={"action": "clear"}, headers=HTMX)
    assert "Undecided" in r.text and not await rc.is_decided(db, role)


async def test_a_refusal_re_renders_the_panel_with_a_warning(client, db):
    role = await _role(db)
    r = await client.post(
        f"/admin/roles/{role}/type/",
        data={"action": "set", "role_type": "committee_member"},
        headers=HTMX,
    )
    assert r.status_code == 200
    assert _flash(r)["level"] == "warning"
    assert 'id="type-panel"' in r.text
    assert await _type(db, role) is None


async def test_a_producers_type_is_read_only_here(client, db):
    role = await _role(db, "Member", type_slug="party_member")
    r = await client.get(f"/admin/roles/{role}/type/", headers=HTMX)
    assert "suggestions don't change it" in r.text
    assert f'id="type-select-{role}"' not in r.text


async def test_unknown_role_is_404_and_non_htmx_falls_back(client, db):
    assert (
        await client.post(
            f"/admin/roles/{generate_id()}/type/", data={"action": "dismiss"}, headers=HTMX
        )
    ).status_code == 404
    role = await _role(db)
    r = await client.post(f"/admin/roles/{role}/type/", data={"action": "dismiss"}, headers=AUTH)
    assert (r.status_code, r.headers["location"]) == (303, f"/admin/roles/{role}/?flash=saved")
    r = await client.post(f"/admin/roles/{role}/type/", data={"action": "bogus"}, headers=AUTH)
    assert (r.status_code, r.headers["location"]) == (303, f"/admin/roles/{role}/?flash=invalid")


# --- the structural edit records what it changes ----------------------------


async def _manual(db, role_id):
    return [
        (r["manual_action"], r["value"], r["note"])
        for r in await db.fetch(
            "SELECT manual_action, value, note FROM classification_suggestions"
            " WHERE entity_type = 'role' AND entity_id = $1 AND source = 'manual'"
            " ORDER BY created_at, id",
            role_id,
        )
    ]


async def test_the_structural_edit_records_a_type_it_changes(client, db):
    role = await _role(db)
    owner = await db.fetchval("SELECT id FROM role_types WHERE slug = 'org_owner'")
    url = f"/admin/roles/{role}/inline/structural/"

    await client.post(url, data={"role_type_id": owner}, headers=HTMX)
    await client.post(url, data={"role_type_id": owner}, headers=HTMX)  # unchanged: no row
    await client.post(url, data={"role_type_id": ""}, headers=HTMX)

    assert await _manual(db, role) == [
        ("set", "org_owner", "role page"),
        ("clear", None, "role page"),
    ]


# --- the dashboard -----------------------------------------------------------


async def test_dashboard_shows_role_type_health(client, db):
    health = await rc.health(db)
    r = await client.get("/admin/", headers=AUTH)
    assert r.status_code == 200
    assert "Role types: AI" in r.text
    assert f'data-role-backlog="{health.backlog}"' in r.text


# --- CR 1: the two type surfaces on the role page refresh each other ---------


def _events(resp) -> dict:
    return json.loads(resp.headers["HX-Trigger"])


async def test_a_panel_decision_tells_the_structural_block_to_refresh(client, db):
    role = await _role(db)
    r = await client.post(
        f"/admin/roles/{role}/type/", data={"action": "set", "role_type": "org_owner"}, headers=HTMX
    )
    assert _events(r).get("roleTypeDecided") is True
    page = await client.get(f"/admin/roles/{role}/", headers=AUTH)
    assert 'hx-trigger="roleTypeDecided from:body"' in page.text
    assert f'hx-get="/admin/roles/{role}/inline/structural/"' in page.text


async def test_a_structural_save_tells_the_panel_to_refresh(client, db):
    role = await _role(db)
    owner = await db.fetchval("SELECT id FROM role_types WHERE slug = 'org_owner'")
    r = await client.post(
        f"/admin/roles/{role}/inline/structural/", data={"role_type_id": owner}, headers=HTMX
    )
    assert _events(r).get("roleTypeEdited") is True
    page = await client.get(f"/admin/roles/{role}/", headers=AUTH)
    assert 'hx-trigger="load, roleTypeEdited from:body"' in page.text
