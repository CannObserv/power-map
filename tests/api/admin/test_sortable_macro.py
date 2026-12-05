"""admin/macros/sortable.html — `sort_th`'s server mode (#936).

A server-sorted list (design: docs/plans/2026-12-05-role-assignments-list-sort-design.md
Q4) renders the same heading button as the client-sorted tables (#895), plus an
`id` that keeps focus across the region swap, the plain-click URL as `hx-get`,
and the Shift-click URL that server-sort.js swaps in. Without `server` the output
is unchanged — test_people_assignments_templates.py and the Vitest fixture pin it.
"""

from pathlib import Path

from jinja2 import Environment, FileSystemLoader

_ENV = Environment(loader=FileSystemLoader("src/templates"), autoescape=True)

_SERVER = {
    "id": "ra-sort-start",
    "get": "/admin/role-assignments/?sort=start:asc&q=a b",
    "shift": "/admin/role-assignments/?sort=status:asc,start:asc&q=a b",
    "target": "#ra-list-region",
}


def _th(state, server=None) -> str:
    tpl = _ENV.from_string(
        '{% from "admin/macros/sortable.html" import sort_th %}'
        '{{ sort_th("start", "Start", "date", state, server=server) }}'
    )
    return tpl.render(state=state, server=server)


def test_without_server_matches_the_positional_call():
    plain = _ENV.from_string(
        '{% from "admin/macros/sortable.html" import sort_th %}'
        '{{ sort_th("start", "Start", "date", state) }}'
    ).render(state=[("start", "asc")])
    assert _th([("start", "asc")]) == plain
    assert "hx-get" not in plain and " id=" not in plain


def test_server_button_carries_id_urls_and_target():
    th = _th([("status", "asc"), ("start", "desc")], _SERVER)
    assert (
        '<button type="button" class="th-sort" id="ra-sort-start"'
        ' hx-get="/admin/role-assignments/?sort=start:asc&amp;q=a b"'
        ' data-sort-shift-url="/admin/role-assignments/?sort=status:asc,start:asc&amp;q=a b"'
        ' hx-target="#ra-list-region" hx-push-url="true">'
    ) in th


def test_server_heading_keeps_the_client_aria():
    th = _th([("status", "asc"), ("start", "desc")], _SERVER)
    assert "aria-sort" not in th
    assert '<span class="th-sort__state sr-only">, sorted descending, priority 2</span>' in th
    assert '<span class="th-sort__label">Start</span>' in th
    primary = _th([("start", "desc")], _SERVER)
    assert 'aria-sort="descending"' in primary


def test_server_sort_script_loads_site_wide_from_base():
    """#237: boosted navigation strips <head>, so list scripts load from base."""
    base = Path("src/templates/admin/base.html").read_text()
    assert 'src="/static/admin/server-sort.js?v={{ asset_version }}" defer' in base


def test_th_class_sets_the_heading_class_and_defaults_to_none():
    tpl = _ENV.from_string(
        '{% from "admin/macros/sortable.html" import sort_th %}'
        '{{ sort_th("start", "Start", "date", state, server=server, th_class=cls) }}'
    )
    th = tpl.render(state=[("start", "asc")], server=_SERVER, cls="col--date")
    assert th.startswith('<th scope="col" class="col--date" data-sort-key="start"')
    assert " class=" not in _th([("start", "asc")], _SERVER).split("><button")[0]


def test_sort_status_text_can_leave_out_the_shift_click_hint():
    """#971: the Role Assignments list announces its sort with each swap, so the
    hint is a static note there, not part of the status line."""
    tpl = _ENV.from_string(
        '{% from "admin/macros/sortable.html" import sort_status_text %}'
        "{{ sort_status_text(state, labels) }}|{{ sort_status_text(state, labels, hint=false) }}"
    )
    full, bare = tpl.render(state=[("start", "asc")], labels={"start": "Start"}).split("|")
    assert full == "Sorted by Start (ascending). Shift-click a heading to add it to the sort."
    assert bare == "Sorted by Start (ascending)."
