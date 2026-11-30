"""Admin Split screen for a double role (#876 design D8) and the save nudge (D9).

``/admin/roles/{id}/split/`` shows the role, its org and assignments, and up to
four part rows (title plus ``org_*`` type, pre-filled from the detector; a blank
row is ignored). ``…/split/preview/`` (a GET) renders ``role_split.plan_split``'s
plan; the POST applies ``apply_split``. HTMX gets an ``HX-Location`` to the role
page on success and the form back with the refusals otherwise; other clients a
303 either way. A double title saved in the admin (create, the org page's new
row, the inline title edit) still saves, with a flash that points at Split.
"""

import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from src.api.admin.deps import get_db
from src.api.main import app
from src.core import classification as cls
from src.core.db import generate_id
from tests.api.admin.a11y import controls_missing_accessible_name, dangling_id_refs

pytestmark = [pytest.mark.integration]

AUTH = {"X-ExeDev-UserID": "usr_role_split_test", "X-ExeDev-Email": "role-split@test.com"}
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


async def _org(db, name="Split Test Org") -> str:
    org = generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", org)
    await db.execute(
        "INSERT INTO organization_names (id, organization_id, name, is_canonical)"
        " VALUES ($1, $2, $3, TRUE)",
        generate_id(),
        org,
        name,
    )
    await cls.record_decision(db, org_id=org, action="set", kind="business")
    return org


async def _role(db, org, title="Founder & CEO") -> str:
    rid = generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, $3)", rid, org, title
    )
    person = generate_id()
    await db.execute("INSERT INTO people (id) VALUES ($1)", person)
    await db.execute(
        "INSERT INTO role_assignments (id, person_id, role_id, is_current) VALUES ($1,$2,$3,TRUE)",
        generate_id(),
        person,
        rid,
    )
    return rid


def _flash(resp) -> dict:
    return json.loads(resp.headers["HX-Trigger"])["showFlash"]


def _form(*parts):
    data = {"part_title": [], "part_type": []}
    for title, type_ in parts:
        data["part_title"].append(title)
        data["part_type"].append(type_)
    return data


# --- the screen ------------------------------------------------------------


async def test_the_split_page_proposes_the_parts_and_is_accessible(client, db):
    rid = await _role(db, await _org(db, "Split Acme"))
    r = await client.get(f"/admin/roles/{rid}/split/", headers=AUTH)
    assert r.status_code == 200
    assert "<h1>Split Founder &amp; CEO</h1>" in r.text and "Split Acme" in r.text
    assert 'name="part_title" value="Founder"' in r.text
    assert 'name="part_title" value="CEO"' in r.text
    assert '<option value="org_founder" selected>' in r.text
    assert '<option value="org_officer" selected>' in r.text
    assert r.text.count('name="part_title"') == 4  # two proposed, two spare
    assert controls_missing_accessible_name(r.text) == []
    assert dangling_id_refs(r.text) == []


async def test_a_role_that_cannot_be_split_says_why_and_offers_no_form(client, db):
    rid = await _role(db, await _org(db))
    await db.execute("UPDATE roles SET archived_at = now() WHERE id=$1", rid)
    r = await client.get(f"/admin/roles/{rid}/split/", headers=AUTH)
    assert r.status_code == 200
    assert "the role is archived" in r.text
    assert 'name="part_title"' not in r.text


async def test_unknown_role_is_404(client):
    r = await client.get(f"/admin/roles/{generate_id()}/split/", headers=AUTH)
    assert r.status_code == 404


async def test_the_preview_renders_the_plan(client, db):
    org = await _org(db)
    await _role(db, org, "CEO")
    rid = await _role(db, org)
    r = await client.get(
        f"/admin/roles/{rid}/split/preview/",
        params=_form(("Founder", "org_founder"), ("CEO", "org_officer"), ("", "")),
        headers=HTMX,
    )
    assert r.status_code == 200
    assert "Renamed to <strong>Founder</strong>" in r.text
    assert "Joins the existing role <strong>CEO</strong>" in r.text


async def test_the_preview_lists_refusals(client, db):
    rid = await _role(db, await _org(db))
    r = await client.get(
        f"/admin/roles/{rid}/split/preview/", params=_form(("Founder", "")), headers=HTMX
    )
    assert "a split needs at least two parts" in r.text


# --- the split ---------------------------------------------------------------


async def test_htmx_split_lands_on_the_role_page(client, db):
    org = await _org(db)
    rid = await _role(db, org)
    r = await client.post(
        f"/admin/roles/{rid}/split/",
        data=_form(("Founder", "org_founder"), ("CEO", "org_officer"), ("", ""), ("", "")),
        headers=HTMX,
    )
    assert r.status_code == 204
    assert r.headers["HX-Location"] == f"/admin/roles/{rid}/?flash=split"
    assert await db.fetchval("SELECT title FROM roles WHERE id=$1", rid) == "Founder"
    assert (
        await db.fetchval(
            "SELECT count(*) FROM roles WHERE organization_id=$1 AND title='CEO'", org
        )
        == 1
    )
    page = await client.get(f"/admin/roles/{rid}/?flash=split", headers=AUTH)
    assert "Role split" in page.text


async def test_a_fold_lands_on_the_first_part_not_the_archived_original(client, db):
    """Every part taken: the original is archived, so the split lands on part 1."""
    org = await _org(db)
    founder = await _role(db, org, "Founder")
    await _role(db, org, "CEO")
    rid = await _role(db, org)
    parts = _form(("Founder", "org_founder"), ("CEO", "org_officer"))
    r = await client.post(f"/admin/roles/{rid}/split/", data=parts, headers=HTMX)
    assert r.status_code == 204
    assert r.headers["HX-Location"] == f"/admin/roles/{founder}/?flash=split"
    assert await db.fetchval("SELECT archived_at IS NOT NULL FROM roles WHERE id=$1", rid)


async def test_non_htmx_split_303s_to_the_role_page(client, db):
    rid = await _role(db, await _org(db))
    r = await client.post(
        f"/admin/roles/{rid}/split/",
        data=_form(("Founder", "org_founder"), ("CEO", "")),
        headers=AUTH,
    )
    assert r.status_code == 303
    assert r.headers["location"] == f"/admin/roles/{rid}/?flash=split"


async def test_a_refused_split_changes_nothing(client, db):
    rid = await _role(db, await _org(db))
    r = await client.post(
        f"/admin/roles/{rid}/split/", data=_form(("Founder", "org_founder")), headers=HTMX
    )
    assert r.status_code == 200
    assert _flash(r)["level"] == "warning"
    assert "a split needs at least two parts" in r.text
    # The reasons sit in the form's alert once; the toast only points at them.
    assert "at least two parts" not in _flash(r)["body"]
    assert await db.fetchval("SELECT title FROM roles WHERE id=$1", rid) == "Founder & CEO"
    fallback = await client.post(
        f"/admin/roles/{rid}/split/", data=_form(("Founder", "org_founder")), headers=AUTH
    )
    assert fallback.status_code == 303
    assert fallback.headers["location"] == f"/admin/roles/{rid}/split/?flash=split_refused"


async def test_the_role_page_and_type_review_link_to_split(client, db):
    rid = await _role(db, await _org(db, "Split Linked Org"))
    page = await client.get(f"/admin/roles/{rid}/", headers=AUTH)
    assert f'href="/admin/roles/{rid}/split/"' in page.text
    review = await client.get(
        "/admin/classification/review/",
        params={"field": "role_type", "page_size": 500},
        headers=AUTH,
    )
    row = review.text.split(f'data-role-id="{rid}"')[1].split("</tr>")[0]
    assert f'href="/admin/roles/{rid}/split/"' in row
    assert 'aria-label="Split Founder &amp; CEO at Split Linked Org"' in row


# --- D9: the save nudge ------------------------------------------------------


async def test_the_inline_title_edit_nudges_a_double_title(client, db):
    rid = await _role(db, await _org(db), "Founder")
    r = await client.post(
        f"/admin/roles/{rid}/inline/title/", data={"title": "Owner/CEO"}, headers=HTMX
    )
    flash = _flash(r)
    assert flash["level"] == "success"
    assert "may name more than one role (Owner, CEO)" in flash["body"]
    assert f'href="/admin/roles/{rid}/split/"' in flash["body"]
    assert await db.fetchval("SELECT title FROM roles WHERE id=$1", rid) == "Owner/CEO"
    three = await client.post(
        f"/admin/roles/{rid}/inline/title/", data={"title": "Owner/Founder/CEO"}, headers=HTMX
    )
    assert "may name more than one role (Owner, Founder, CEO)" in _flash(three)["body"]
    fallback = await client.post(
        f"/admin/roles/{rid}/inline/title/", data={"title": "Owner & CEO"}, headers=AUTH
    )
    assert fallback.headers["location"] == f"/admin/roles/{rid}/?flash=saved_double"


async def test_a_single_office_title_saves_without_the_nudge(client, db):
    rid = await _role(db, await _org(db), "Founder")
    r = await client.post(
        f"/admin/roles/{rid}/inline/title/", data={"title": "Co-Founder"}, headers=HTMX
    )
    assert "more than one role" not in _flash(r)["body"]


async def test_the_org_page_new_role_nudges_a_double_title(client, db):
    org = await _org(db)
    r = await client.post(
        f"/admin/orgs/{org}/roles/", data={"title": "Founder & CEO"}, headers=HTMX
    )
    flash = _flash(r)
    assert flash["level"] == "success"
    assert "may name more than one role (Founder, CEO)" in flash["body"]
    rid = await db.fetchval(
        "SELECT id FROM roles WHERE organization_id=$1 AND title='Founder & CEO'", org
    )
    assert f'href="/admin/roles/{rid}/split/"' in flash["body"]
    fallback = await client.post(
        f"/admin/orgs/{org}/roles/", data={"title": "President and CEO"}, headers=AUTH
    )
    assert fallback.headers["location"] == f"/admin/orgs/{org}/?flash=saved_double"


async def test_role_create_nudges_a_double_title(client, db):
    org = await _org(db)
    r = await client.post(
        "/admin/roles/new/", data={"organization_id": org, "title": "Owner/Founder"}, headers=AUTH
    )
    assert r.status_code == 303
    assert r.headers["location"].endswith("/?flash=saved_double")
    page = await client.get(r.headers["location"], headers=AUTH)
    assert "may name more than one role" in page.text
