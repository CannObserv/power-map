"""Static template tests for the Role Assignments list's server-side sort (#936).

Design: docs/plans/2026-12-05-role-assignments-list-sort-design.md. Renders
_region.html / _rows.html with fake rows and the real sort context, no DB; the
SQL order and the route are covered by test_role_assignments_list_sort.py.
"""

import datetime
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import Environment, FileSystemLoader

from src.api.admin.deps import is_htmx
from src.api.admin.list_sort import parse_sort
from src.api.admin.role_assignments_queries import SORT_SPEC, list_sort_context

_ENV = Environment(loader=FileSystemLoader("src/templates"), autoescape=True)
_ENV.globals["is_htmx"] = is_htmx
_REGION = "admin/role_assignments/_region.html"
_KEYS = ["person", "role", "org", "status", "start", "end", "created"]


def _ra(**kw) -> dict:
    base = {
        "id": "ra1",
        "is_current": True,
        "start_date": datetime.date(2020, 1, 1),
        "end_date": None,
        "archived_at": None,
        "created_at": datetime.datetime(2026, 1, 2, tzinfo=datetime.UTC),
        "citation_count": 0,
        "person_id": "p1",
        "person_name": "Ada Lovelace",
        "role_id": "r1",
        "role_title": "Clerk",
        "org_id": "o1",
        "org_name": "Acme",
    }
    return {**base, **kw}


def _region(sort="", *, oob=False, hidden_matches=(), total_pages=3, q="a b") -> str:
    state = parse_sort(sort, SORT_SPEC)
    ctx = {
        "assignments": [_ra()],
        "q": q,
        "status": "active",
        "page_size": 50,
        "total": 120,
        "hidden_matches": list(hidden_matches),
        "page": 2,
        "total_pages": total_pages,
        "showing_from": 51,
        "showing_to": 100,
        "page_range": list(range(1, total_pages + 1)),
        "request": SimpleNamespace(headers={"HX-Request": "true"} if oob else {}),
        **list_sort_context(state, q=q, status="active", page_size=50),
    }
    return _ENV.get_template(_REGION).render(**ctx)


def _tag(html: str, pattern: str) -> str:
    m = re.search(pattern, html, re.S)
    assert m, f"no match for {pattern!r}"
    return m.group(0)


def _th(html: str, key: str) -> str:
    return _tag(html, rf'<th\b[^>]*data-sort-key="{key}"[^>]*>.*?</th>')


# ---------------------------------------------------------------------------
# Headings
# ---------------------------------------------------------------------------


def test_table_is_not_client_sortable():
    """sortable-table.js must never re-sort one page of a server-sorted list."""
    table = _tag(_region(), r'<table\b[^>]*id="ra-table"[^>]*>')
    assert "data-sortable" not in table


def test_headings_in_column_order_and_actions_unsortable():
    html = _region()
    assert re.findall(r'data-sort-key="(\w+)"', html) == _KEYS
    assert '<th scope="col"><span class="sr-only">Actions</span></th>' in html


@pytest.mark.parametrize(
    ("key", "label"),
    [
        ("person", "Person"),
        ("role", "Role"),
        ("org", "Organization"),
        ("status", "Status"),
        ("start", "Start"),
        ("end", "End"),
        ("created", "Created"),
    ],
)
def test_each_heading_is_a_server_sort_button(key, label):
    th = _th(_region(), key)
    assert f'<span class="th-sort__label">{label}</span>' in th
    assert f'id="ra-sort-{key}"' in th
    assert 'hx-get="/admin/role-assignments/?' in th
    assert 'data-sort-shift-url="/admin/role-assignments/?' in th
    assert 'hx-target="#ra-list-region"' in th
    assert 'hx-push-url="true"' in th


def test_default_sort_is_status_person_start_descending():
    html = _region()
    assert 'aria-sort="ascending"' in _th(html, "status")
    for key in ("person", "role", "org", "start", "end", "created"):
        assert "aria-sort" not in _th(html, key)
    assert ", sorted ascending, priority 1</span>" in _th(html, "status")
    assert ", sorted ascending, priority 2</span>" in _th(html, "person")
    assert ", sorted descending, priority 3</span>" in _th(html, "start")


def test_chosen_sort_moves_aria_sort():
    html = _region("org:desc,start:asc")
    assert 'aria-sort="descending"' in _th(html, "org")
    assert "aria-sort" not in _th(html, "status")
    assert ", sorted ascending, priority 2</span>" in _th(html, "start")


def test_heading_urls_keep_search_filter_and_page_size_but_not_page():
    get = re.search(r'hx-get="([^"]*)"', _th(_region(), "end")).group(1)
    assert (
        get == "/admin/role-assignments/?q=a+b&amp;status=active&amp;page_size=50&amp;sort=end:asc"
    )


# ---------------------------------------------------------------------------
# Carrying the sort: hidden input, pagination, show-all
# ---------------------------------------------------------------------------


def test_no_hidden_sort_input_for_the_default():
    assert 'name="sort"' not in _region()


def test_hidden_sort_input_holds_a_chosen_sort():
    assert '<input type="hidden" name="sort" value="end:desc,person:asc">' in _region(
        "end:desc,person:asc"
    )


def test_pagination_carries_a_chosen_sort():
    html = _region("end:desc")
    hrefs = re.findall(r'class="pagination".*', html, re.S)[0]
    assert "?page=3&q=a%20b&amp;status=active&amp;page_size=50&amp;sort=end:desc" in hrefs


def test_pagination_omits_the_default_sort():
    assert "sort=" not in re.findall(r'class="pagination".*', _region(), re.S)[0]


def test_show_all_link_carries_a_chosen_sort():
    html = _region("end:desc", hidden_matches=[{"status": "archived", "count": 2}])
    link = _tag(html, r'<a href="[^"]*">Show all</a>')
    assert "status=all" in link and "sort=end:desc" in link


# ---------------------------------------------------------------------------
# Status line (OOB on HTMX swaps)
# ---------------------------------------------------------------------------


def test_htmx_region_updates_the_status_line_out_of_band():
    """#971: the count (sr-only) and the sort, one status line, no Shift-click hint."""
    assert (
        '<span hx-swap-oob="innerHTML:#ra-list-status"><span class="sr-only">Showing 51–100 of'
        " 120. </span>Sorted by Organization (ascending).</span>"
    ) in _region("org:asc", oob=True)


def test_full_page_region_has_no_oob_status():
    assert "hx-swap-oob" not in _region("org:asc")


def test_list_page_status_line_sits_outside_the_region():
    """#971: the hint is a static note beside the status line, not announced."""
    src = Path("src/templates/admin/role_assignments/list.html").read_text()
    line = _tag(src, r'<p class="sort-status">.*?</p>')
    call = 'list_status("ra-list-status", sort_status_text(sort_state, sort_labels, hint=false))'
    assert call in line
    assert line.endswith(" Shift-click a heading to add it to the sort.</p>")
    assert src.index(line) < src.index('<div id="ra-list-region"')


@pytest.mark.parametrize("control", ["q", "status", "page_size"])
def test_list_controls_include_the_sort(control):
    src = Path("src/templates/admin/role_assignments/list.html").read_text()
    tag = _tag(src, rf'<(?:input|select)\b[^>]*name="{control}"[^>]*>')
    assert "[name='sort']" in tag


# ---------------------------------------------------------------------------
# Rows: split columns, Open replaces the removed Edit route
# ---------------------------------------------------------------------------


def test_row_links_each_entity_and_opens_the_assignment():
    html = _region()
    row = _tag(html, r'<tbody id="ra-table-body">.*?</tbody>')
    assert '<a href="/admin/people/p1/">Ada Lovelace</a>' in row
    assert '<a href="/admin/roles/r1/">Clerk</a>' in row
    assert '<a href="/admin/orgs/o1/">Acme</a>' in row
    assert (
        '<a href="/admin/role-assignments/ra1/" class="btn btn--ghost btn--sm"'
        ' aria-label="Open assignment: Ada Lovelace – Clerk @ Acme">Open</a>'
    ) in row
    assert "/edit/" not in row


def test_empty_state_spans_every_column():
    state = parse_sort("", SORT_SPEC)
    html = _ENV.get_template(_REGION).render(
        assignments=[],
        q="",
        status="active",
        page_size=50,
        total=0,
        hidden_matches=[],
        page=1,
        total_pages=0,
        showing_from=0,
        showing_to=0,
        page_range=[],
        request=SimpleNamespace(headers={}),
        **list_sort_context(state, q="", status="active", page_size=50),
    )
    assert '<td colspan="8"' in html


@pytest.mark.parametrize("key", ["start", "end", "created"])
def test_date_headings_keep_the_date_column_width(key):
    assert 'class="col--date"' in _th(_region(), key)


def test_pagination_spells_a_multi_key_sort_like_the_headings():
    """CR 3: one spelling of a sort in the address bar, whichever control pushed it."""
    html = _region("end:desc,person:asc")
    assert "sort=end:desc,person:asc" in re.findall(r'class="pagination".*', html, re.S)[0]
