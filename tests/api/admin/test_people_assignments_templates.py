"""Static render tests: person Role Assignments sort + archived toggle (#895/#897).

Design: docs/plans/2026-12-01-person-assignments-sort-filter-design.md.
The server renders the default sort's header state, the status line, the
archived toggle and the hide-archived class; sortable-table.js and
archived-toggle.js take over from there (Vitest pins their rendering of the
same strings). Every data row carries the ``data-sort-*`` keys the script
sorts by.
"""

import datetime
import re
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

_ENV = Environment(loader=FileSystemLoader("src/templates"), autoescape=True)
_SECTION = "admin/people/partials/_assignments_section.html"
_ROWS = "admin/people/partials/_assignment_rows.html"
_ROW = "admin/people/partials/_assignment_row.html"
_EDIT_ROW = "admin/people/partials/_assignment_edit_row.html"
_ARCHIVED_AT = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


def _ra(**kw) -> dict:
    """A fake assignment row with every column the partials read."""
    base = {
        "id": "ra1",
        "is_current": False,
        "start_date": datetime.date(2020, 1, 1),
        "end_date": datetime.date(2021, 1, 1),
        "archived_at": None,
        "notes": None,
        "membership_type": "principal",
        "citation_count": 0,
        "role_id": "r1",
        "role_title": "Clerk",
        "org_id": "o1",
        "org_name": "Acme",
    }
    return {**base, **kw}


def _section(assignments, archived=False) -> str:
    person = {"id": "p1", "archived_at": _ARCHIVED_AT if archived else None}
    return _ENV.get_template(_SECTION).render(
        person=person, person_id="p1", role_assignments=assignments
    )


def _rows(assignments) -> str:
    return _ENV.get_template(_ROWS).render(assignments=assignments, person_id="p1")


def _tag(html: str, pattern: str) -> str:
    m = re.search(pattern, html, re.S)
    assert m, f"no match for {pattern!r}"
    return m.group(0)


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------


def test_detail_page_includes_the_section_partial():
    detail = Path("src/templates/admin/people/detail.html").read_text()
    assert '{% include "admin/people/partials/_assignments_section.html" %}' in detail
    assert "<h2>Role Assignments</h2>" not in detail


@pytest.mark.parametrize("script", ["sortable-table.js", "archived-toggle.js"])
def test_scripts_load_site_wide_from_base(script):
    """#237: boosted navigation strips <head>, so detail scripts load from base."""
    base = Path("src/templates/admin/base.html").read_text()
    assert f'src="/static/admin/{script}?v={{{{ asset_version }}}}" defer' in base


# ---------------------------------------------------------------------------
# Sortable headings (#895)
# ---------------------------------------------------------------------------


def test_table_is_sortable_with_default_state():
    table = _tag(_section([_ra()]), r'<table id="person-assignments-table"[^>]*>')
    assert "data-sortable" in table
    assert 'data-sort-default="status:asc,start:asc,end:asc"' in table
    assert 'data-sort-status="person-assignments-sort-status"' in table


@pytest.mark.parametrize(
    ("key", "label", "sort_type"),
    [
        ("org", "Organization", "text"),
        ("role", "Role", "text"),
        ("start", "Start", "date"),
        ("end", "End", "date"),
        ("status", "Status", "rank"),
    ],
)
def test_each_data_heading_is_a_sort_button(key, label, sort_type):
    th = _tag(_section([_ra()]), rf'<th\b[^>]*data-sort-key="{key}"[^>]*>.*?</th>')
    assert f'data-sort-type="{sort_type}"' in th
    assert 'scope="col"' in th
    assert '<button type="button" class="th-sort">' in th
    assert f'<span class="th-sort__label">{label}</span>' in th


def test_actions_heading_is_not_sortable():
    html = _section([_ra()])
    assert html.count("data-sort-key=") == 5
    assert '<th scope="col"><span class="sr-only">Actions</span></th>' in html


def test_default_sort_renders_on_first_paint():
    """Status ▲1 (aria-sort), Start ▲2, End ▲3; Organization/Role unsorted ⇅ (#994)."""
    html = _section([_ra()])

    def th(key):
        return _tag(html, rf'<th\b[^>]*data-sort-key="{key}"[^>]*>.*?</th>')

    assert 'aria-sort="ascending"' in th("status")
    for key in ("start", "end", "org", "role"):
        assert "aria-sort" not in th(key)
    assert '<span class="th-sort__state sr-only">, sorted ascending, priority 1</span>' in th(
        "status"
    )
    assert '<span class="th-sort__state sr-only">, sorted ascending, priority 3</span>' in th("end")
    assert '<span class="th-sort__icon" aria-hidden="true">▲</span>' in th("start")
    assert '<span class="th-sort__priority" aria-hidden="true">2</span>' in th("start")
    for key in ("org", "role"):
        assert '<span class="th-sort__icon" aria-hidden="true">⇅</span>' in th(key)
        assert '<span class="th-sort__priority" aria-hidden="true"></span>' in th(key)
        assert '<span class="th-sort__state sr-only"></span>' in th(key)


def test_status_line_states_default_sort_and_hint():
    p = _tag(_section([_ra()]), r'<p id="person-assignments-sort-status"[^>]*>.*?</p>')
    assert 'role="status"' in p
    assert (
        ">Sorted by Status (ascending), then Start (ascending), then End (ascending)."
        " Shift-click a heading to add it to the sort.</p>"
    ) in p


def test_read_row_carries_sort_keys():
    row = _rows([_ra()])
    tr = _tag(row, r'<tr id="person-assignment-row-ra1"[^>]*>')
    assert 'data-sort-id="ra1"' in tr
    assert 'data-sort-org="Acme"' in tr
    assert 'data-sort-role="Clerk"' in tr
    assert 'data-sort-start="2020-01-01"' in tr
    assert 'data-sort-end="2021-01-01"' in tr
    assert 'data-sort-status="1"' in tr
    assert "data-archived" not in tr


def test_current_row_end_sorts_as_present():
    tr = _tag(_rows([_ra(is_current=True, end_date=None)]), r"<tr id=[^>]*>")
    assert 'data-sort-end="present"' in tr
    assert 'data-sort-status="0"' in tr


def test_missing_values_render_empty_sort_keys():
    tr = _tag(
        _rows([_ra(start_date=None, end_date=None, org_name=None, role_title=None)]),
        r"<tr id=[^>]*>",
    )
    for key in ("org", "role", "start", "end"):
        assert f'data-sort-{key}=""' in tr


def test_archived_row_is_marked_and_ranked_last():
    tr = _tag(_rows([_ra(archived_at=_ARCHIVED_AT)]), r"<tr id=[^>]*>")
    assert "data-archived" in tr
    assert 'data-sort-status="2"' in tr


def test_edit_row_carries_the_same_sort_keys():
    """A heading click while a row is in edit mode moves it with its data."""
    html = _ENV.get_template(_EDIT_ROW).render(
        ra=_ra(),
        person_id="p1",
        start_date_input="2020-01-01",
        end_date_input="2021-01-01",
        is_current_input=False,
    )
    tr = _tag(html, r'<tr id="person-assignment-row-ra1"[^>]*>')
    assert 'data-sort-id="ra1"' in tr
    assert 'data-sort-start="2020-01-01"' in tr
    assert 'data-sort-org="Acme"' in tr


def test_single_read_row_partial_matches_rows_partial():
    """read-row (Cancel) returns the same tr as the tbody render."""
    single = _ENV.get_template(_ROW).render(ra=_ra(), person_id="p1")
    assert _tag(single, r"<tr id=[^>]*>") == _tag(_rows([_ra()]), r"<tr id=[^>]*>")


# ---------------------------------------------------------------------------
# Archived toggle (#897)
# ---------------------------------------------------------------------------


def _toggle(html: str) -> str:
    return _tag(html, r"<button\b[^>]*data-archived-toggle=[^>]*>[^<]*</button>")


def test_archived_hidden_by_default():
    table = _tag(
        _section([_ra(), _ra(id="ra2", archived_at=_ARCHIVED_AT)]),
        r'<table id="person-assignments-table"[^>]*>',
    )
    assert re.search(r'class="[^"]*\btable--hide-archived\b', table)
    # CR 1: no hx-vals — inherited, it rode boosted links into the pushed URL.
    assert "hx-vals" not in table


def test_toggle_shows_archived_count():
    html = _section(
        [
            _ra(),
            _ra(id="ra2", archived_at=_ARCHIVED_AT),
            _ra(id="ra3", archived_at=_ARCHIVED_AT),
        ]
    )
    btn = _toggle(html)
    assert 'data-archived-toggle="person-assignments-table"' in btn
    assert 'data-archived-noun="assignment"' in btn
    assert 'class="btn btn--sm btn--secondary"' in btn
    assert 'aria-controls="person-assignments-table"' in btn
    assert 'aria-label="Show 2 archived assignment(s)"' in btn
    assert btn.endswith(">Show archived (2)</button>")
    assert " hidden" not in btn


def test_toggle_rendered_hidden_when_nothing_archived():
    """Absent at N=0 (Embeddings precedent) but in the DOM, so the script can
    reveal it the moment an archive makes N >= 1."""
    btn = _toggle(_section([_ra()]))
    assert re.search(r"\shidden[\s>]", btn)
    assert btn.endswith(">Show archived (0)</button>")


def test_toggle_sits_left_of_add_button():
    html = _section([_ra(id="ra2", archived_at=_ARCHIVED_AT)])
    assert html.index("data-archived-toggle=") < html.index("+ Add assignment")


def test_toggle_present_on_archived_person_without_add():
    html = _section([_ra(archived_at=_ARCHIVED_AT)], archived=True)
    assert "data-archived-toggle=" in html
    assert "+ Add assignment" not in html


def test_all_archived_placeholder_row():
    rows = _rows([_ra(archived_at=_ARCHIVED_AT), _ra(id="ra2", archived_at=_ARCHIVED_AT)])
    tr = _tag(rows, r"<tr data-archived-placeholder>.*?</tr>")
    assert "No active role assignments — 2 archived hidden." in tr
    assert 'colspan="6"' in tr


def test_no_placeholder_when_an_active_row_exists():
    rows = _rows([_ra(), _ra(id="ra2", archived_at=_ARCHIVED_AT)])
    assert "data-archived-placeholder" not in rows


def test_empty_state_row_unchanged():
    rows = _rows([])
    assert "data-empty-row" in rows
    assert "data-archived-placeholder" not in rows


def test_css_hides_archived_rows_and_hidden_buttons():
    css = Path("src/static/admin/admin.css").read_text()
    assert ".table--hide-archived tr[data-archived] { display: none; }" in css
    assert "tr[data-archived-placeholder] { display: none; }" in css
    assert ".table--hide-archived tr[data-archived-placeholder] { display: table-row; }" in css
    assert ".btn[hidden] { display: none; }" in css


def test_css_dims_only_unsorted_icons():
    """CR 2: a secondary key (no aria-sort) is active, so its ▲/▼ stays full
    strength; only an unsorted column's ⇅ (empty state span) is dimmed."""
    css = Path("src/static/admin/admin.css").read_text()
    assert ":not([aria-sort]) .th-sort__icon" not in css
    assert ".th-sort__state:empty + .th-sort__icon { opacity: 0.6; }" in css


def test_css_heading_buttons_do_not_select_text():
    """CR 4: Shift-click (multi-sort) would otherwise extend a text selection."""
    css = Path("src/static/admin/admin.css").read_text()
    rule = re.search(r"^\.th-sort \{[^}]*\}", css, re.M)
    assert rule and "user-select: none;" in rule.group(0)
