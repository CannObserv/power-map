"""Unit tests for src/api/admin/list_sort.py — server-side list sort (#936).

Design: docs/plans/2026-12-05-role-assignments-list-sort-design.md (Q1, Q2, Q5, Q6, Q8).
The click/Shift-click cycle is checked against tests/fixtures/sort_cycle_cases.json,
the same cases tests/js/sortable-table.test.js runs through the JS nextState, so
the server and client cycles cannot drift.
"""

import json
from pathlib import Path

import pytest

from src.api.admin.list_sort import (
    SortSpec,
    heading_links,
    next_state,
    order_by,
    parse_sort,
    serialize_sort,
    sort_param,
)

_CASES = json.loads((Path(__file__).parents[2] / "fixtures" / "sort_cycle_cases.json").read_text())[
    "cases"
]

SPEC = SortSpec(
    terms={
        "person": 'pn.sort_key COLLATE "und-x-icu"',
        "status": "rank_expr",
        "start": "ra.start_date",
        "end": "end_expr",
    },
    labels={"person": "Person", "status": "Status", "start": "Start", "end": "End"},
    default=(("status", "asc"), ("person", "asc"), ("start", "desc")),
    unique="ra.id",
)


def _state(text: str) -> tuple[tuple[str, str], ...]:
    return tuple(tuple(pair.split(":")) for pair in text.split(",")) if text else ()


# ---------------------------------------------------------------------------
# next_state — parity with sortable-table.js
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("case", _CASES, ids=[c["name"] for c in _CASES])
def test_next_state_matches_shared_cycle(case):
    got = next_state(_state(case["state"]), case["key"], case["shift"], _state(case["default"]))
    assert got == _state(case["next"])


# ---------------------------------------------------------------------------
# parse_sort
# ---------------------------------------------------------------------------


def test_parse_empty_is_default():
    assert parse_sort("", SPEC) == SPEC.default


def test_parse_keeps_pairs_in_order():
    assert parse_sort("start:desc,person:asc", SPEC) == (("start", "desc"), ("person", "asc"))


def test_parse_drops_unknown_keys():
    assert parse_sort("bogus:asc,end:desc", SPEC) == (("end", "desc"),)


def test_parse_only_unknown_keys_is_default():
    assert parse_sort("bogus:asc,nope", SPEC) == SPEC.default


def test_parse_missing_or_bad_direction_reads_ascending():
    assert parse_sort("start,end:sideways", SPEC) == (("start", "asc"), ("end", "asc"))


def test_parse_repeated_key_keeps_first():
    assert parse_sort("start:desc,end:asc,start:asc", SPEC) == (
        ("start", "desc"),
        ("end", "asc"),
    )


def test_parse_is_case_sensitive():
    assert parse_sort("Start:desc", SPEC) == SPEC.default
    assert parse_sort("start:DESC", SPEC) == (("start", "asc"),)


# ---------------------------------------------------------------------------
# serialize_sort / sort_param
# ---------------------------------------------------------------------------


def test_serialize_round_trips():
    state = (("start", "desc"), ("person", "asc"))
    assert serialize_sort(state) == "start:desc,person:asc"
    assert parse_sort(serialize_sort(state), SPEC) == state


def test_sort_param_is_empty_for_the_default():
    assert sort_param(SPEC.default, SPEC) == ""


def test_sort_param_serializes_any_other_state():
    assert sort_param((("end", "asc"),), SPEC) == "end:asc"


# ---------------------------------------------------------------------------
# order_by
# ---------------------------------------------------------------------------


def test_order_by_default():
    assert order_by(SPEC.default, SPEC) == (
        "ORDER BY rank_expr ASC NULLS LAST, "
        'pn.sort_key COLLATE "und-x-icu" ASC NULLS LAST, '
        "ra.start_date DESC NULLS LAST, ra.id"
    )


def test_order_by_falls_through_unused_default_keys_then_unique():
    assert order_by((("end", "desc"), ("person", "desc")), SPEC) == (
        "ORDER BY end_expr DESC NULLS LAST, "
        'pn.sort_key COLLATE "und-x-icu" DESC NULLS LAST, '
        "rank_expr ASC NULLS LAST, ra.start_date DESC NULLS LAST, ra.id"
    )


@pytest.mark.parametrize("key", sorted(SPEC.terms))
@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_every_order_ends_unique_and_puts_nulls_last(key, direction):
    sql = order_by(parse_sort(f"{key}:{direction}", SPEC), SPEC)
    assert sql.endswith(", ra.id")
    terms = sql.removeprefix("ORDER BY ").split(", ")[:-1]
    assert terms and all(t.endswith(" NULLS LAST") for t in terms)


def test_order_by_never_carries_request_text():
    hostile = "start:desc;DROP TABLE people,person:asc) --"
    sql = order_by(parse_sort(hostile, SPEC), SPEC)
    assert "DROP" not in sql and "--" not in sql and ";" not in sql


# ---------------------------------------------------------------------------
# heading_links
# ---------------------------------------------------------------------------


def _links(state):
    return heading_links(
        state,
        SPEC,
        base_url="/admin/role-assignments/",
        query={"q": "a b", "status": "all", "page_size": "50"},
        id_prefix="ra-sort-",
        target="#ra-list-region",
    )


def test_heading_links_cover_every_key_with_id_and_target():
    links = _links(SPEC.default)
    assert set(links) == set(SPEC.terms)
    assert links["end"]["id"] == "ra-sort-end"
    assert links["end"]["target"] == "#ra-list-region"


def test_heading_link_urls_carry_the_query_and_the_next_state():
    links = _links(SPEC.default)
    assert links["end"]["get"] == (
        "/admin/role-assignments/?q=a+b&status=all&page_size=50&sort=end:asc"
    )
    assert links["end"]["shift"] == (
        "/admin/role-assignments/?q=a+b&status=all&page_size=50"
        "&sort=status:asc,person:asc,start:desc,end:asc"
    )


def test_heading_link_back_to_the_default_omits_sort():
    links = _links((("start", "desc"),))
    assert links["start"]["get"] == "/admin/role-assignments/?q=a+b&status=all&page_size=50"


def test_heading_links_never_carry_a_page():
    links = _links((("end", "asc"),))
    assert all("page=" not in v["get"].replace("page_size", "") for v in links.values())
