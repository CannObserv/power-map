"""Role Assignments list: server-side sort, SQL and route (#936).

Design: docs/plans/2026-12-05-role-assignments-list-sort-design.md (Q1, Q5, Q7, Q9).
Six assignments under one search token, so the list holds only them:

    id  person   role       org     status            start       end
    A   alpha    Clerk      Main    current           2020-01-01  (present)
    B   Bravo    Auditor    Main    former            2019-01-01  2021-01-01
    C   Charlie  Clerk      Main    former            —           — (unknown)
    D   Bravo    Clerk      Main    archived+current  2022-01-01  (present)
    E   alpha    Auditor    Main    former            2018-01-01  2019-06-01
    F   Charlie  Registrar  Annex   former            2017-01-01  — (unknown)

Ties fall through the default chain (Status ↑, Person ↑, Start ↓), then ra.id.
"""

import datetime
import re

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from src.api.admin.deps import get_db
from src.api.admin.list_sort import parse_sort
from src.api.admin.role_assignments_queries import SORT_SPEC, query_role_assignments_rows
from src.api.main import app
from src.core.db import generate_id

pytestmark = pytest.mark.integration

AUTH_HEADERS = {"X-ExeDev-UserID": "usr_test", "X-ExeDev-Email": "admin@test.com"}
TOKEN = "Qzxsortbed"


@pytest_asyncio.fixture(loop_scope="session")
async def db(db_pool):
    """Pool-acquired connection wrapped in a rolled-back transaction."""
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


@pytest_asyncio.fixture(loop_scope="session")
async def client(db):
    """AsyncClient with app, overriding get_db to use the test connection."""

    async def _get_db_override():
        yield db

    app.dependency_overrides[get_db] = _get_db_override
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", follow_redirects=True
    ) as c:
        yield c
    app.dependency_overrides.pop(get_db, None)


async def _org(db, name):
    oid = generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
    await db.execute(
        "INSERT INTO organization_names (id, organization_id, name, is_canonical)"
        " VALUES ($1, $2, $3, TRUE)",
        generate_id(),
        oid,
        name,
    )
    return oid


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


async def _role(db, org_id, title):
    rid = generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, $3)", rid, org_id, title
    )
    return rid


@pytest_asyncio.fixture(loop_scope="session")
async def seeded(db):
    """The six assignments in the module docstring, by letter → id."""
    main = await _org(db, f"Main {TOKEN}")
    annex = await _org(db, f"Annex {TOKEN}")
    alpha = await _person(db, "alpha Person")
    bravo = await _person(db, "Bravo Person")
    charlie = await _person(db, "Charlie Person")
    clerk = await _role(db, main, "Clerk")
    auditor = await _role(db, main, "Auditor")
    registrar = await _role(db, annex, "Registrar")
    rows = {
        "A": (alpha, clerk, True, "2020-01-01", None, False),
        "B": (bravo, auditor, False, "2019-01-01", "2021-01-01", False),
        "C": (charlie, clerk, False, None, None, False),
        "D": (bravo, clerk, True, "2022-01-01", None, True),
        "E": (alpha, auditor, False, "2018-01-01", "2019-06-01", False),
        "F": (charlie, registrar, False, "2017-01-01", None, False),
    }
    ids = {}
    for letter, (pid, rid, current, start, end, archived) in rows.items():
        ids[letter] = generate_id()
        await db.execute(
            "INSERT INTO role_assignments"
            " (id, person_id, role_id, is_current, start_date, end_date, archived_at)"
            " VALUES ($1, $2, $3, $4, $5, $6, CASE WHEN $7 THEN NOW() END)",
            ids[letter],
            pid,
            rid,
            current,
            start and datetime.date.fromisoformat(start),
            end and datetime.date.fromisoformat(end),
            archived,
        )
    return ids


def _letters(ids, got):
    by_id = {v: k for k, v in ids.items()}
    return "".join(by_id[i] for i in got)


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        ("", "AEBFCD"),
        ("start:asc", "FEBADC"),
        ("start:desc", "DABEFC"),
        ("end:asc", "EBADFC"),
        ("end:desc", "ADBEFC"),
        ("person:asc", "AEBDFC"),
        ("person:desc", "FCBDAE"),
        ("org:asc", "FAEBCD"),
        ("role:asc,start:desc", "BEDACF"),
        ("status:desc", "DEBFCA"),
        ("bogus:asc", "AEBFCD"),
    ],
)
async def test_query_orders_by_the_sort(db, seeded, sort, expected):
    rows, count, _, _ = await query_role_assignments_rows(
        db, q=TOKEN, status="all", page=1, page_size=50, sort=parse_sort(sort, SORT_SPEC)
    )
    assert count == 6
    assert _letters(seeded, [r["id"] for r in rows]) == expected


async def test_query_defaults_to_the_default_sort(db, seeded):
    rows, *_ = await query_role_assignments_rows(db, q=TOKEN, status="all", page=1, page_size=50)
    assert _letters(seeded, [r["id"] for r in rows]) == "AEBFCD"


_OPEN = re.compile(r'href="/admin/role-assignments/([0-9A-HJKMNP-TV-Z]{26})/" class="btn')


async def test_route_sorts_the_list(client, seeded):
    r = await client.get(
        "/admin/role-assignments/",
        params={"q": TOKEN, "status": "all", "sort": "start:asc"},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 200
    assert _letters(seeded, _OPEN.findall(r.text)) == "FEBADC"
    assert (
        '<span id="ra-list-status" role="status"><span class="sr-only">Showing 1–6 of 6. </span>'
        "Sorted by Start (ascending).</span> Shift-click a heading to add it to the sort.</p>"
    ) in r.text
    assert '<input type="hidden" name="sort" value="start:asc">' in r.text


async def test_route_ignores_an_unknown_sort(client, seeded):
    r = await client.get(
        "/admin/role-assignments/",
        params={"q": TOKEN, "status": "all", "sort": "nope:sideways;--"},
        headers=AUTH_HEADERS,
    )
    assert r.status_code == 200
    assert _letters(seeded, _OPEN.findall(r.text)) == "AEBFCD"
    assert (
        ">Sorted by Status (ascending), then Person (ascending), then Start (descending)." in r.text
    )
    assert 'name="sort"' not in r.text


async def test_htmx_region_carries_the_status_line_out_of_band(client, seeded):
    r = await client.get(
        "/admin/role-assignments/",
        params={"q": TOKEN, "status": "all", "sort": "org:asc"},
        headers={**AUTH_HEADERS, "HX-Request": "true"},
    )
    assert r.status_code == 200
    assert "<html" not in r.text
    assert (
        '<span hx-swap-oob="innerHTML:#ra-list-status"><span class="sr-only">Showing 1–6 of 6.'
        " </span>Sorted by Organization (ascending).</span>" in r.text
    )
    assert _letters(seeded, _OPEN.findall(r.text)) == "FAEBCD"


async def test_full_page_has_no_oob_status(client, seeded):
    r = await client.get(
        "/admin/role-assignments/", params={"q": TOKEN, "sort": "org:asc"}, headers=AUTH_HEADERS
    )
    assert "hx-swap-oob" not in r.text
    # status=active by default: D is archived, so it is counted as hidden (#971).
    assert (
        '<span id="ra-list-status" role="status"><span class="sr-only">Showing 1–5 of 5. 1 more'
        " outside the current status filter. </span>Sorted by Organization (ascending).</span>"
    ) in r.text
