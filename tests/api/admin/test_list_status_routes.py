"""List status lines through the real routes (#971, CR 2).

Design: docs/plans/2026-12-05-list-region-announcements-design.md.
test_list_status.py checks the macro and the templates' source; this renders
each list route, so a route that hands its region the count under another name
(the line would always say "No matches.") fails here. The full page carries the
role="status" span; the htmx answer carries its out-of-band rewrite; both agree
with the pagination's own "Showing X–Y of Z".
"""

import re

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from src.api.admin.deps import get_db
from src.api.main import app

pytestmark = pytest.mark.integration

AUTH_HEADERS = {"X-ExeDev-UserID": "usr_test", "X-ExeDev-Email": "admin@test.com"}

# list URL → status line id
LISTS = [
    ("/admin/people/", "people-list-status"),
    ("/admin/orgs/", "orgs-list-status"),
    ("/admin/roles/", "roles-list-status"),
    ("/admin/jurisdictions/", "jurisdictions-list-status"),
    ("/admin/pins/", "pins-list-status"),
    ("/admin/activity/names/", "key-names-list-status"),
    ("/admin/classification/review/?field=org_kind", "review-list-status"),
    ("/admin/classification/review/?field=role_type", "review-list-status"),
    ("/admin/role-assignments/", "ra-list-status"),
]

_SENTENCE = r"(?:<span class=\"sr-only\">)?(Showing \d+–\d+ of \d+\.|No matches\.)"
_PAGINATION = re.compile(r'<span class="pagination__info">(Showing \d+–\d+ of \d+)</span>')


@pytest_asyncio.fixture(loop_scope="session")
async def client(db_pool):
    """AsyncClient on a rolled-back connection (lifespan-less, #288)."""
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()

        async def _get_db_override():
            yield conn

        app.dependency_overrides[get_db] = _get_db_override
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test", follow_redirects=True
            ) as c:
                yield c
        finally:
            app.dependency_overrides.pop(get_db, None)
            await tr.rollback()


def _agrees_with_pagination(html: str, sentence: str) -> None:
    shown = _PAGINATION.search(html)
    assert sentence == (f"{shown.group(1)}." if shown else "No matches.")


@pytest.mark.parametrize(("url", "status_id"), LISTS)
async def test_full_page_renders_the_status_line(client, url, status_id):
    r = await client.get(url, headers=AUTH_HEADERS)
    assert r.status_code == 200
    m = re.search(rf'<span id="{status_id}"[^>]*role="status">{_SENTENCE}', r.text)
    assert m, f"no status line #{status_id}"
    assert "hx-swap-oob" not in r.text
    _agrees_with_pagination(r.text, m.group(1))


@pytest.mark.parametrize(("url", "status_id"), LISTS)
async def test_region_answer_rewrites_the_status_line(client, url, status_id):
    r = await client.get(url, headers={**AUTH_HEADERS, "HX-Request": "true"})
    assert r.status_code == 200
    assert "<html" not in r.text
    m = re.search(rf'<span hx-swap-oob="innerHTML:#{status_id}">{_SENTENCE}', r.text)
    assert m, f"no out-of-band rewrite of #{status_id}"
    _agrees_with_pagination(r.text, m.group(1))
