"""Static render tests: role detail Assignments sort + archived toggle (#935).

The person page's sortable headings (#895) and archived toggle (#897), rolled
out to ``/admin/roles/<id>/``. Same scripts, same macro, same contract
(docs/UI_TABLES.md § Sortable Table Headings); this table sorts by person, and its
default is Status ↑, Person ↑ (operator decision on #935): current members
first, alphabetical within each status.
"""

import datetime
import re
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader

_ENV = Environment(loader=FileSystemLoader("src/templates"), autoescape=True)
_SECTION = "admin/roles/partials/_assignments_section.html"
_ROWS = "admin/roles/partials/_assignment_rows.html"
_ROW = "admin/roles/partials/_assignment_row.html"
_EDIT_ROW = "admin/roles/partials/_assignment_edit_row.html"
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
        "person_id": "p1",
        "person_name": "Jane Doe",
    }
    return {**base, **kw}


def _role(archived=False) -> dict:
    return {
        "id": "r1",
        "archived_at": _ARCHIVED_AT if archived else None,
        "established_on": None,
        "abolished_on": None,
    }


def _section(assignments, archived=False) -> str:
    return _ENV.get_template(_SECTION).render(
        role=_role(archived), role_id="r1", assignments=assignments
    )


def _rows(assignments) -> str:
    return _ENV.get_template(_ROWS).render(assignments=assignments, role_id="r1")


def _tag(html: str, pattern: str) -> str:
    m = re.search(pattern, html, re.S)
    assert m, f"no match for {pattern!r}"
    return m.group(0)


def _th(html: str, key: str) -> str:
    return _tag(html, rf'<th\b[^>]*data-sort-key="{key}"[^>]*>.*?</th>')


# ---------------------------------------------------------------------------
# Wiring
# ---------------------------------------------------------------------------


def test_detail_page_includes_the_section_partial():
    detail = Path("src/templates/admin/roles/detail.html").read_text()
    assert '{% include "admin/roles/partials/_assignments_section.html" %}' in detail
    assert 'id="assignments-table"' not in detail


def test_sort_keys_macro_is_shared_with_the_person_page():
    """One home for the start/end/status rules both tables sort by."""
    for path in (
        "src/templates/admin/people/partials/_assignment_row.html",
        "src/templates/admin/people/partials/_assignment_edit_row.html",
        "src/templates/admin/roles/partials/_assignment_row.html",
        "src/templates/admin/roles/partials/_assignment_edit_row.html",
    ):
        src = Path(path).read_text()
        assert (
            '{% from "admin/macros/assignment_sort_attrs.html" import assignment_sort_attrs %}'
            in src
        ), path
    assert not Path("src/templates/admin/people/partials/_assignment_sort_attrs.html").exists()


# ---------------------------------------------------------------------------
# Sortable headings
# ---------------------------------------------------------------------------


def test_table_is_sortable_with_default_state():
    table = _tag(_section([_ra()]), r'<table id="assignments-table"[^>]*>')
    assert "data-sortable" in table
    assert 'data-sort-default="status:asc,person:asc"' in table
    assert 'data-sort-status="assignments-sort-status"' in table


@pytest.mark.parametrize(
    ("key", "label", "sort_type"),
    [
        ("person", "Person", "text"),
        ("start", "Start", "date"),
        ("end", "End", "date"),
        ("status", "Status", "rank"),
    ],
)
def test_each_data_heading_is_a_sort_button(key, label, sort_type):
    th = _th(_section([_ra()]), key)
    assert f'data-sort-type="{sort_type}"' in th
    assert 'scope="col"' in th
    assert '<button type="button" class="th-sort">' in th
    assert f'<span class="th-sort__label">{label}</span>' in th


def test_columns_keep_their_order_and_current_is_relabelled_status():
    html = _section([_ra()])
    keys = re.findall(r'data-sort-key="(\w+)"', html)
    assert keys == ["person", "start", "end", "status"]
    assert ">Current</th>" not in html
    assert '<th scope="col" style="width:6rem"><span class="sr-only">Actions</span></th>' in html


def test_default_sort_renders_on_first_paint():
    """Status ▲1 (aria-sort), Person ▲2; Start/End unsorted ⇅."""
    html = _section([_ra()])
    assert 'aria-sort="ascending"' in _th(html, "status")
    for key in ("person", "start", "end"):
        assert "aria-sort" not in _th(html, key)
    assert '<span class="th-sort__state sr-only">, sorted ascending, priority 1</span>' in _th(
        html, "status"
    )
    assert '<span class="th-sort__state sr-only">, sorted ascending, priority 2</span>' in _th(
        html, "person"
    )
    for key in ("start", "end"):
        assert '<span class="th-sort__icon" aria-hidden="true">⇅</span>' in _th(html, key)
        assert '<span class="th-sort__state sr-only"></span>' in _th(html, key)


def test_status_line_states_default_sort_and_hint():
    p = _tag(_section([_ra()]), r'<p id="assignments-sort-status"[^>]*>.*?</p>')
    assert 'role="status"' in p
    assert (
        ">Sorted by Status (ascending), then Person (ascending)."
        " Shift-click a heading to add it to the sort.</p>"
    ) in p


def test_read_row_carries_sort_keys():
    tr = _tag(_rows([_ra()]), r'<tr id="assignment-row-ra1"[^>]*>')
    assert 'data-sort-id="ra1"' in tr
    assert 'data-sort-person="Jane Doe"' in tr
    assert 'data-sort-start="2020-01-01"' in tr
    assert 'data-sort-end="2021-01-01"' in tr
    assert 'data-sort-status="1"' in tr
    assert "data-sort-org" not in tr
    assert "data-archived" not in tr


def test_current_row_end_sorts_as_present():
    tr = _tag(_rows([_ra(is_current=True, end_date=None)]), r"<tr id=[^>]*>")
    assert 'data-sort-end="present"' in tr
    assert 'data-sort-status="0"' in tr


def test_missing_values_render_empty_sort_keys():
    tr = _tag(_rows([_ra(start_date=None, end_date=None, person_name=None)]), r"<tr id=[^>]*>")
    for key in ("person", "start", "end"):
        assert f'data-sort-{key}=""' in tr


def test_archived_row_is_marked_and_ranked_last():
    tr = _tag(_rows([_ra(archived_at=_ARCHIVED_AT)]), r"<tr id=[^>]*>")
    assert "data-archived" in tr
    assert 'data-sort-status="2"' in tr


def test_edit_row_carries_the_same_sort_keys():
    """A heading click while a row is in edit mode moves it with its data."""
    html = _ENV.get_template(_EDIT_ROW).render(
        ra=_ra(),
        role_id="r1",
        role=_role(),
        start_date_input="2020-01-01",
        end_date_input="2021-01-01",
        is_current_input=False,
    )
    tr = _tag(html, r'<tr id="assignment-row-ra1"[^>]*>')
    assert tr == _tag(_rows([_ra()]), r"<tr id=[^>]*>")


def test_single_read_row_partial_matches_rows_partial():
    """read-row (Cancel) returns the same tr as the tbody render."""
    single = _ENV.get_template(_ROW).render(ra=_ra(), role_id="r1")
    assert _tag(single, r"<tr id=[^>]*>") == _tag(_rows([_ra()]), r"<tr id=[^>]*>")


def test_new_row_form_has_no_sort_id():
    """sortable-table.js pins rows without data-sort-id at the top."""
    html = _ENV.get_template("admin/roles/partials/_assignment_form_row.html").render(
        role_id="r1", role=_role()
    )
    assert "data-sort-id" not in _tag(html, r"<tr id=[^>]*>")


# ---------------------------------------------------------------------------
# Archived toggle
# ---------------------------------------------------------------------------


def _toggle(html: str) -> str:
    return _tag(html, r"<button\b[^>]*data-archived-toggle=[^>]*>[^<]*</button>")


def test_archived_hidden_by_default():
    table = _tag(
        _section([_ra(), _ra(id="ra2", archived_at=_ARCHIVED_AT)]),
        r'<table id="assignments-table"[^>]*>',
    )
    assert re.search(r'class="[^"]*\btable--hide-archived\b', table)
    assert "hx-vals" not in table  # #895 CR 1: it rode boosted links into the URL


def test_toggle_shows_archived_count():
    html = _section(
        [_ra(), _ra(id="ra2", archived_at=_ARCHIVED_AT), _ra(id="ra3", archived_at=_ARCHIVED_AT)]
    )
    btn = _toggle(html)
    assert 'data-archived-toggle="assignments-table"' in btn
    assert 'data-archived-noun="assignment"' in btn
    assert 'class="btn btn--sm btn--secondary"' in btn
    assert 'aria-controls="assignments-table"' in btn
    assert 'aria-label="Show 2 archived assignment(s)"' in btn
    assert btn.endswith(">Show archived (2)</button>")
    assert " hidden" not in btn


def test_toggle_rendered_hidden_when_nothing_archived():
    btn = _toggle(_section([_ra()]))
    assert re.search(r"\shidden[\s>]", btn)
    assert btn.endswith(">Show archived (0)</button>")


def test_toggle_sits_left_of_add_button():
    html = _section([_ra(id="ra2", archived_at=_ARCHIVED_AT)])
    assert html.index("data-archived-toggle=") < html.index("+ Add assignment")


def test_toggle_present_on_archived_role_without_add():
    html = _section([_ra(archived_at=_ARCHIVED_AT)], archived=True)
    assert "data-archived-toggle=" in html
    assert "+ Add assignment" not in html


def test_all_archived_placeholder_row():
    rows = _rows([_ra(archived_at=_ARCHIVED_AT), _ra(id="ra2", archived_at=_ARCHIVED_AT)])
    tr = _tag(rows, r"<tr data-archived-placeholder>.*?</tr>")
    assert "No active assignments — 2 archived hidden." in tr
    assert 'colspan="5"' in tr


def test_no_placeholder_when_an_active_row_exists():
    rows = _rows([_ra(), _ra(id="ra2", archived_at=_ARCHIVED_AT)])
    assert "data-archived-placeholder" not in rows


def test_empty_state_row_unchanged():
    rows = _rows([])
    assert "data-empty-row" in rows
    assert "No assignments" in rows
    assert "data-archived-placeholder" not in rows
