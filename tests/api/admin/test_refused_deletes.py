"""#1076: a refused admin delete says why, and what to do next.

Every delete button is ``hx-confirm`` + ``hx-delete``: ``admin-modal.js`` closes
its dialog before the request goes out, and htmx swaps no 4xx. A 409 therefore
reached the curator as "That didn't save. Try again." (#1074), its reason lost.
A refusal answers ``refused_delete``: a 204 with a warning flash for htmx, a 303
with a ``?flash=`` key for any other client.

Here: the entity pages' Danger Zone, and a sweep over every delete route. Events
are in ``test_people_events.py`` / ``test_orgs_events.py``, embeddings in
``test_people_embeddings.py``, inbound event links (#608) in
``test_hard_delete_inbound_links.py``. The real button is driven in
``test_browser_smoke.py``.
"""

import ast
import json
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from src.api.admin.deps import get_db
from src.api.main import app
from src.core.db import generate_id
from tests.api.admin.conftest import AUTH_HEADERS

ADMIN_DIR = Path(__file__).resolve().parents[3] / "src" / "api" / "admin"
HTMX_HEADERS = {**AUTH_HEADERS, "HX-Request": "true"}

#: admin URL segment → table
TABLES = {
    "orgs": "organizations",
    "people": "people",
    "jurisdictions": "jurisdictions",
    "roles": "roles",
    "role-assignments": "role_assignments",
}

# --- Sweep: no delete route sends an htmx client a bare 409 -------------------


def _raises_409(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and ast.unparse(node.func).endswith("HTTPException")
        and any(kw.arg == "status_code" and ast.unparse(kw.value) == "409" for kw in node.keywords)
    )


def _calls_htmx_reaches(fn: ast.AST) -> list[ast.Call]:
    """The calls in ``fn``, less those inside ``if not is_htmx(request):``."""
    exempt = {
        id(sub)
        for guard in ast.walk(fn)
        if isinstance(guard, ast.If) and ast.unparse(guard.test) == "not is_htmx(request)"
        for stmt in guard.body
        for sub in ast.walk(stmt)
    }
    return [n for n in ast.walk(fn) if isinstance(n, ast.Call) and id(n) not in exempt]


def _bare_409s(source: str, label: str) -> list[str]:
    """``<label>::<handler>::L<line>`` for each 409 a delete handler can send htmx.

    One inside ``if not is_htmx(request):`` never reaches a button. The handler's
    calls to functions in the same file are followed, however deep.
    """
    tree = ast.parse(source)
    defs: dict[str, list[ast.AST]] = {}
    for fn in ast.walk(tree):
        if isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            defs.setdefault(fn.name, []).append(fn)

    offenders = []
    for handler in (fn for fns in defs.values() for fn in fns):
        if not any(ast.unparse(d).startswith("router.delete(") for d in handler.decorator_list):
            continue
        queue, seen = [handler], {id(handler)}
        while queue:
            for call in _calls_htmx_reaches(queue.pop()):
                if _raises_409(call):
                    offenders.append(f"{label}::{handler.name}::L{call.lineno}")
                elif isinstance(call.func, ast.Name):
                    called = [d for d in defs.get(call.func.id, []) if id(d) not in seen]
                    seen |= {id(d) for d in called}
                    queue += called
    return offenders


def test_no_delete_route_sends_htmx_a_409():
    offenders = []
    for path in sorted(ADMIN_DIR.glob("*.py")):
        offenders += _bare_409s(path.read_text(), path.name)
    assert not offenders, (
        "htmx swaps no 4xx, so a 409 from a delete button loses its reason (#1076). "
        f"Return refused_delete(request, url, key, reason): {offenders}"
    )


@pytest.mark.parametrize(
    ("body", "count"),
    [
        ("raise HTTPException(status_code=409, detail='x')", 1),
        ("if not is_htmx(request):\n        raise HTTPException(status_code=409)", 0),
        ("if is_htmx(request):\n        raise HTTPException(status_code=409)", 1),
        ("raise HTTPException(status_code=404)", 0),
    ],
)
def test_sweep_sees_a_409_htmx_can_get(body, count):
    source = f"@router.delete('/x/')\nasync def h(request):\n    {body}\n"
    assert len(_bare_409s(source, "s")) == count


@pytest.mark.parametrize(
    ("call", "count"),
    [
        ("await outer(request)", 1),  # two helpers deep
        ("if not is_htmx(request):\n        await outer(request)", 0),
        ("await other(request)", 0),
    ],
)
def test_sweep_follows_same_file_helpers(call, count):
    """CR 2: the embedding routes' lost-race 409 was raised by a helper."""
    source = (
        "def inner():\n    raise HTTPException(status_code=409)\n"
        "async def outer(request):\n    inner()\n    await outer(request)\n"
        "async def other(request):\n    pass\n"
        f"@router.delete('/x/')\nasync def h(request):\n    {call}\n"
    )
    assert len(_bare_409s(source, "s")) == count


# --- Behaviour ----------------------------------------------------------------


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
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.pop(get_db, None)


@pytest_asyncio.fixture(loop_scope="session")
async def linked(db) -> dict[str, str]:
    """One record of each kind, joined so that all but the assignment are in use.

    URL segment → id. The role is on the organization and the jurisdiction, and
    the assignment joins the person to the role.
    """
    ids = {segment: generate_id() for segment in TABLES}
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", ids["orgs"])
    await db.execute("INSERT INTO people (id) VALUES ($1)", ids["people"])
    await db.execute(
        "INSERT INTO jurisdictions (id, slug, name, type_id)"
        " SELECT $1, $2, 'Refused', id FROM jurisdiction_types WHERE slug = 'county'",
        ids["jurisdictions"],
        f"refused-{ids['jurisdictions'][-8:].lower()}",
    )
    await db.execute(
        "INSERT INTO roles (id, organization_id, title, role_type_id, jurisdiction_id)"
        " SELECT $1, $2, 'Refused Role', id, $3 FROM role_types WHERE slug = 'committee_member'",
        ids["roles"],
        ids["orgs"],
        ids["jurisdictions"],
    )
    await db.execute(
        "INSERT INTO role_assignments (id, person_id, role_id) VALUES ($1, $2, $3)",
        ids["role-assignments"],
        ids["people"],
        ids["roles"],
    )
    return ids


def _warning(response) -> str:
    """The body of the one warning flash an htmx refusal carries."""
    assert response.status_code == 204, response.text
    assert "HX-Redirect" not in response.headers
    flash = json.loads(response.headers["HX-Trigger"])["showFlash"]
    assert flash["level"] == "warning"
    return flash["body"]


async def _exists(db, segment: str, rid: str) -> bool:
    return await db.fetchval(f"SELECT 1 FROM {TABLES[segment]} WHERE id = $1", rid) == 1


async def _refused_elsewhere(client, url: str, key: str) -> str:
    """A non-htmx refusal: 303 to the record, whose page shows the warning."""
    r = await client.delete(url, headers=AUTH_HEADERS, follow_redirects=False)
    assert r.status_code == 303, r.text
    assert r.headers["location"] == f"{url}?flash={key}"
    page = await client.get(r.headers["location"], headers=AUTH_HEADERS)
    assert page.status_code == 200
    assert "flash--warning" in page.text
    return page.text


@pytest.mark.integration
@pytest.mark.parametrize("segment", sorted(TABLES))
async def test_delete_of_an_active_record_says_to_archive_it(client, db, linked, segment):
    url = f"/admin/{segment}/{linked[segment]}/"
    body = _warning(await client.delete(url, headers=HTMX_HEADERS))
    assert body.startswith("Cannot delete:")
    # The button is only on an archived record's page, so this page is stale.
    assert "Reload the page and archive it first" in body
    assert "Archive it first." in await _refused_elsewhere(client, url, "not_archived")
    assert await _exists(db, segment, linked[segment])


@pytest.mark.integration
@pytest.mark.parametrize(
    ("segment", "named"),
    [
        ("orgs", ["roles", "child organizations", "jurisdiction affiliations"]),
        ("people", ["role assignments"]),
        ("jurisdictions", ["role", "relationship", "affiliation"]),
        ("roles", ["assignments"]),
    ],
)
async def test_delete_of_a_record_in_use_names_what_holds_it(client, db, linked, segment, named):
    rid = linked[segment]
    await db.execute(f"UPDATE {TABLES[segment]} SET archived_at = now() WHERE id = $1", rid)
    url = f"/admin/{segment}/{rid}/"
    body = _warning(await client.delete(url, headers=HTMX_HEADERS))
    assert body.startswith("Cannot delete:")
    assert [n for n in named if n not in body] == []
    # Archived rows still hold the reference, and the page may be hiding them.
    assert "first, archived ones included." in body
    assert "Remove those first." in await _refused_elsewhere(client, url, "in_use")
    assert await _exists(db, segment, rid)
