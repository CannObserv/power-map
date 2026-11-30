"""Admin review queue for role types (#303 step 3, PR 3).

``/admin/classification/review/?field=role_type`` lists what the role bulk
accept leaves for an operator (``role_classification.review_queue``), disputes
first. Each row offers Accept rules, Accept AI, Set (an ``org_*`` type) and
Dismiss: one POST (``field=role_type``) through
``record_role_decision(undecided_only=True)``. HTMX gets the current page's
region back with a flash; other clients a 303 to the role queue.
"""

import json

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from src.api.admin.deps import get_db
from src.api.main import app
from src.core import classification as cls
from src.core import role_classification as rc
from src.core.db import generate_id
from tests.api.admin.a11y import controls_missing_accessible_name, dangling_id_refs

pytestmark = [pytest.mark.integration]

AUTH = {"X-ExeDev-UserID": "usr_role_review_test", "X-ExeDev-Email": "role-review@test.com"}
HTMX = {**AUTH, "HX-Request": "true"}
URL = "/admin/classification/review/"
QUEUE = f"{URL}?field=role_type"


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


async def _role(db, title="Founder", org_name="Role Review Org") -> tuple[str, str]:
    org = generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", org)
    await db.execute(
        "INSERT INTO organization_names (id, organization_id, name, is_canonical)"
        " VALUES ($1, $2, $3, TRUE)",
        generate_id(),
        org,
        org_name,
    )
    await cls.record_decision(db, org_id=org, action="set", kind="business")
    rid = generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, $3)", rid, org, title
    )
    return rid, org


async def _suggest(db, role_id, source, value, confidence=None):
    await db.execute(
        "INSERT INTO classification_suggestions"
        " (id, entity_type, entity_id, field, source, value, model, confidence)"
        " VALUES ($1,'role',$2,'role_type',$3,$4,$5,$6)",
        generate_id(),
        role_id,
        source,
        value,
        rc.RULES_VERSION if source == "rules" else "jev-1.14.0",
        confidence,
    )


async def _disputed(db, title="Founder", org_name="Role Review Org") -> str:
    rid, _ = await _role(db, title, org_name)
    await _suggest(db, rid, "rules", "org_founder")
    await _suggest(db, rid, "jev", "org_owner", 0.93)
    return rid


async def _type(db, role_id):
    return await db.fetchval(
        "SELECT t.slug FROM roles r LEFT JOIN role_types t ON t.id = r.role_type_id"
        " WHERE r.id = $1",
        role_id,
    )


def _flash(resp) -> dict:
    return json.loads(resp.headers["HX-Trigger"])["showFlash"]


def _row(html: str, role_id: str) -> str:
    return html.split(f'data-role-id="{role_id}"')[1].split("</tr>")[0]


async def test_page_lists_a_queued_role_with_its_org_answers_and_actions(client, db):
    rid, org = await _role(db, "Founder", "Role Review Acme")
    await _suggest(db, rid, "rules", "org_founder")
    await _suggest(db, rid, "jev", "org_owner", 0.93)
    r = await client.get(URL, params={"field": "role_type", "page_size": 500}, headers=AUTH)
    assert r.status_code == 200
    assert "<h1>Type review</h1>" in r.text
    row = _row(r.text, rid)
    assert f'href="/admin/roles/{rid}/"' in row and f'href="/admin/orgs/{org}/"' in row
    assert "Role Review Acme" in row and "Rules and AI disagree" in row and "93%" in row
    at = "for Founder at Role Review Acme"
    assert f'aria-label="Accept rules type Organization Founder {at}"' in row
    assert f'aria-label="Accept AI type Organization Owner {at}"' in row
    assert f'aria-label="Set type {at}"' in row
    assert 'aria-label="Dismiss Founder at Role Review Acme"' in row
    # Set offers the org_* types only.
    assert 'value="org_staff"' in row and 'value="committee_member"' not in row
    assert 'aria-current="page">Type review' in r.text
    assert "merge the two on the role's page before you accept" in r.text


async def test_a_double_role_row_says_so(client, db):
    """#876 D6: labelled, with its type controls kept (typing it says "not a double")."""
    rid, _ = await _role(db, "Founder & CEO", "Role Review Double")
    r = await client.get(URL, params={"field": "role_type", "page_size": 500}, headers=AUTH)
    row = _row(r.text, rid)
    assert "Double role" in row
    assert 'aria-label="Set type for Founder &amp; CEO at Role Review Double"' in row


async def test_the_role_page_is_accessible(client, db):
    """CR 5: the a11y render sweep keys one query per path, so it never renders this variant."""
    await _disputed(db)
    r = await client.get(URL, params={"field": "role_type", "page_size": 500}, headers=AUTH)
    assert controls_missing_accessible_name(r.text) == []
    assert dangling_id_refs(r.text) == []


async def test_the_org_queue_is_unchanged_by_default(client, db):
    rid = await _disputed(db)
    r = await client.get(URL, params={"page_size": 500}, headers=AUTH)
    assert "<h1>Kind review</h1>" in r.text
    assert f'data-role-id="{rid}"' not in r.text


async def test_htmx_paging_keeps_the_field(client, db):
    for n in range(12):
        await _disputed(db, f"Founder {n:02}")
    total = len((await rc.review_queue(db, threshold=0.7)).items)
    r = await client.get(
        URL, params={"field": "role_type", "page": 2, "page_size": 10}, headers=HTMX
    )
    assert r.status_code == 200 and "<h1>" not in r.text
    assert f"Showing 11–{min(20, total)} of {total}" in r.text
    assert "field=role_type" in r.text


async def test_accept_ai_sets_the_type_and_drops_the_row(client, db):
    rid = await _disputed(db)
    r = await client.post(
        f"{URL}{rid}/",
        data={
            "field": "role_type",
            "action": "accept",
            "role_type": "org_owner",
            "source": "jev",
            "page_size": "500",
        },
        headers=HTMX,
    )
    assert r.status_code == 200
    assert await _type(db, rid) == "org_owner"
    flash = _flash(r)
    assert flash["level"] == "success" and "Organization Owner" in flash["body"]
    assert f'data-role-id="{rid}"' not in r.text


async def test_set_and_dismiss(client, db):
    by_set, dismissed = await _disputed(db), await _disputed(db)
    for rid, data in (
        (by_set, {"action": "set", "role_type": "org_staff"}),
        (dismissed, {"action": "dismiss"}),
    ):
        r = await client.post(f"{URL}{rid}/", data={"field": "role_type", **data}, headers=HTMX)
        assert _flash(r)["level"] == "success", data
    assert await _type(db, by_set) == "org_staff"
    assert await rc.is_decided(db, dismissed) and await _type(db, dismissed) is None


@pytest.mark.parametrize(
    "data",
    [
        {"action": "clear"},
        {"action": "set", "role_type": "committee_member"},  # not an org_* type
        {"action": "accept", "role_type": "org_owner", "source": "rules"},  # rules: founder
    ],
)
async def test_a_refused_decision_changes_nothing(client, db, data):
    rid = await _disputed(db)
    r = await client.post(f"{URL}{rid}/", data={"field": "role_type", **data}, headers=HTMX)
    assert _flash(r)["level"] == "warning"
    assert await _type(db, rid) is None and not await rc.is_decided(db, rid)


async def test_a_role_decided_since_the_page_loaded_is_refused(client, db):
    rid = await _disputed(db)
    await rc.record_role_decision(db, role_id=rid, action="set", role_type="org_officer")
    r = await client.post(
        f"{URL}{rid}/", data={"field": "role_type", "action": "dismiss"}, headers=HTMX
    )
    assert "already decided" in _flash(r)["body"]
    assert await _type(db, rid) == "org_officer"


async def test_unknown_role_is_404(client):
    r = await client.post(
        f"{URL}{generate_id()}/", data={"field": "role_type", "action": "dismiss"}, headers=HTMX
    )
    assert r.status_code == 404


async def test_non_htmx_falls_back_to_a_303_to_the_role_queue(client, db):
    ok, refused = await _disputed(db), await _disputed(db)
    r = await client.post(
        f"{URL}{ok}/", data={"field": "role_type", "action": "dismiss"}, headers=AUTH
    )
    assert (r.status_code, r.headers["location"]) == (303, f"{QUEUE}&flash=saved")
    r = await client.post(
        f"{URL}{refused}/", data={"field": "role_type", "action": "clear"}, headers=AUTH
    )
    assert (r.status_code, r.headers["location"]) == (303, f"{QUEUE}&flash=invalid")


async def test_an_unknown_field_is_422(client):
    r = await client.get(URL, params={"field": "bogus"}, headers=AUTH)
    assert r.status_code == 422


async def test_dashboard_counts_the_role_queue_and_links_to_it(client, db):
    await _disputed(db)
    queue = await rc.review_queue(db, threshold=0.7)
    r = await client.get("/admin/", headers=AUTH)
    assert f'href="{QUEUE}"' in r.text
    assert f'data-role-review-count="{len(queue.items)}"' in r.text
    assert f'data-role-ready-count="{queue.ready}"' in r.text
