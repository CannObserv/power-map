"""List status lines: one short announcement per list swap (#971).

Design: docs/plans/2026-12-05-list-region-announcements-design.md. A list region
is not a live region — an htmx swap would hand a screen reader the whole table.
Each list page instead renders one ``role="status"`` line before its region
(``list_status``), and every region response updates it out of band
(``list_status_oob``, emitted only for an ``is_htmx`` request). The text comes
from the numbers the region's pagination already shows.
"""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from jinja2 import Environment, FileSystemLoader

from src.api.admin.assets import _walk_admin_jinja_templates
from src.api.admin.deps import is_htmx
from src.api.main import app  # noqa: F401 — import runs the template injectors

_TEMPLATES = Path("src/templates")
_ENV = Environment(loader=FileSystemLoader(str(_TEMPLATES)), autoescape=True)
_ENV.globals["is_htmx"] = is_htmx

_HTMX = {"HX-Request": "true"}


def _render(call: str, headers=None, **ctx) -> str:
    tpl = _ENV.from_string(
        '{% from "admin/macros/list_status.html" import list_status, list_status_oob'
        " with context %}" + call
    )
    base = {"total": 120, "showing_from": 26, "showing_to": 50, "hidden_matches": []}
    return tpl.render(request=SimpleNamespace(headers=headers or {}), **{**base, **ctx})


# ---------------------------------------------------------------------------
# The macro
# ---------------------------------------------------------------------------


def test_status_line_is_a_visually_hidden_status():
    assert _render('{{ list_status("x-list-status") }}') == (
        '<span id="x-list-status" class="sr-only" role="status">Showing 26–50 of 120.</span>'
    )


def test_status_line_says_no_matches_for_an_empty_list():
    html = _render('{{ list_status("x-list-status") }}', total=0, showing_from=0, showing_to=0)
    assert ">No matches.</span>" in html


@pytest.mark.parametrize(
    ("hidden", "clause"),
    [
        ([{"status": "archived", "count": 1}], " 1 more outside the current status filter."),
        (
            [{"status": "archived", "count": 2}, {"status": "inactive", "count": 1}],
            " 3 more outside the current status filter.",
        ),
    ],
)
def test_status_line_counts_hidden_matches(hidden, clause):
    html = _render('{{ list_status("x-list-status") }}', hidden_matches=hidden)
    assert f">Showing 26–50 of 120.{clause}</span>" in html


def test_status_line_with_visible_text_hides_only_the_count():
    html = _render('{{ list_status("x-list-status", "Sorted by Start (ascending).") }}')
    assert html == (
        '<span id="x-list-status" role="status"><span class="sr-only">Showing 26–50 of 120. </span>'
        "Sorted by Start (ascending).</span>"
    )


def test_oob_update_carries_the_same_text_for_an_htmx_request():
    html = _render('{{ list_status_oob("x-list-status", "Sorted.") }}', headers=_HTMX)
    assert html == (
        '<span hx-swap-oob="innerHTML:#x-list-status">'
        '<span class="sr-only">Showing 26–50 of 120. </span>Sorted.</span>'
    )


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"HX-Request": "true", "HX-Boosted": "true"},
        {"HX-Request": "true", "HX-History-Restore-Request": "true"},
    ],
)
def test_no_oob_update_on_a_full_page_render(headers):
    assert _render('{{ list_status_oob("x-list-status") }}', headers=headers).strip() == ""


def test_is_htmx_is_a_global_on_every_admin_template_env():
    envs = list(_walk_admin_jinja_templates())
    assert envs
    assert all(t.env.globals.get("is_htmx") is is_htmx for t in envs)


# ---------------------------------------------------------------------------
# Sweep: every list page has its status line; no region is live
# ---------------------------------------------------------------------------

# list page → (region id, status id, region templates)
LISTS = {
    "admin/people/list.html": (
        "people-list-region",
        "people-list-status",
        ["admin/people/_region.html"],
    ),
    "admin/orgs/list.html": ("orgs-list-region", "orgs-list-status", ["admin/orgs/_region.html"]),
    "admin/roles/list.html": (
        "roles-list-region",
        "roles-list-status",
        ["admin/roles/_region.html"],
    ),
    "admin/jurisdictions/list.html": (
        "jurisdictions-list-region",
        "jurisdictions-list-status",
        ["admin/jurisdictions/_region.html"],
    ),
    "admin/pins/list.html": ("pins-list-region", "pins-list-status", ["admin/pins/_region.html"]),
    "admin/activity/names/list.html": (
        "key-names-list-region",
        "key-names-list-status",
        ["admin/activity/names/_region.html"],
    ),
    "admin/classification/review/list.html": (
        "review-region",
        "review-list-status",
        [
            "admin/classification/review/_region.html",
            "admin/classification/review/_role_region.html",
        ],
    ),
    "admin/role_assignments/list.html": (
        "ra-list-region",
        "ra-list-status",
        ["admin/role_assignments/_region.html"],
    ),
}

# Live by design: small, and their whole content is the message.
_LIVE_REGIONS_OK = {"flash-region"}


def _src(name: str) -> str:
    return (_TEMPLATES / name).read_text()


@pytest.mark.parametrize("page", sorted(LISTS))
def test_list_page_renders_its_status_line_before_the_region(page):
    region, status, _ = LISTS[page]
    src = _src(page)
    status_at = src.index(f'list_status("{status}"')
    region_at = src.index(f'<div id="{region}"')
    assert status_at < region_at


@pytest.mark.parametrize("page", sorted(LISTS))
def test_each_region_template_updates_the_status_line(page):
    _, status, regions = LISTS[page]
    for region in regions:
        assert f'list_status_oob("{status}"' in _src(region), region


def test_no_region_is_a_live_region():
    offenders = []
    for path in sorted(_TEMPLATES.rglob("*.html")):
        for tag in re.findall(r"<[a-z]+\b[^>]*>", path.read_text()):
            m = re.search(r'\bid="([^"]*-region)"', tag)
            if m and "aria-live" in tag and m.group(1) not in _LIVE_REGIONS_OK:
                offenders.append(f"{path}: #{m.group(1)}")
    assert offenders == []


def test_every_paginated_list_page_is_in_the_sweep():
    """A new list page with a swapped region must join LISTS."""
    pages = {
        p.relative_to(_TEMPLATES).as_posix()
        for p in _TEMPLATES.rglob("list.html")
        if re.search(r'<div id="[^"]*-region"', p.read_text())
    }
    assert pages == set(LISTS)
