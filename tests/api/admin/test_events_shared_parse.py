"""#952: the event form's date parts and router build, checked without a database.

The route tests in ``test_events_shared.py`` are integration-only, and CI runs
none of them. The parse rule is what keeps a dropped year from saving a
yearless event, so it is pinned here too, in the tier CI runs.
"""

import pytest

from src.api.admin._events_shared import _parse_date_parts, make_events_router

LABELS = ("Year", "Month", "Day", "Hour", "Minute", "Second")
BLANK = ("",) * 6


def _with(index: int, text: str) -> tuple[str, ...]:
    raw = list(BLANK)
    raw[index] = text
    return tuple(raw)


def test_blank_and_whitespace_parts_are_none():
    assert _parse_date_parts("", " ", "\t", "", "", "") == ((None,) * 6, None)


def test_whole_numbers_parse():
    assert _parse_date_parts("-500", "3", " 14 ", "0", "05", "59") == (
        (-500, 3, 14, 0, 5, 59),
        None,
    )


@pytest.mark.parametrize("index", range(6))
def test_unparseable_part_is_an_error_naming_it(index):
    parts, error = _parse_date_parts(*_with(index, " 1e3 "))

    assert error == f"{LABELS[index]} must be a whole number written in digits."
    expected: list[str | None] = [None] * 6
    expected[index] = "1e3"
    assert parts == tuple(expected)


def test_first_unparseable_part_names_the_error_and_all_text_is_kept():
    parts, error = _parse_date_parts("1e3", "3", "x", "", "", "")

    assert error == "Year must be a whole number written in digits."
    assert parts == ("1e3", 3, "x", None, None, None)


@pytest.mark.parametrize(
    "text",
    ["1_000", "+5", "١٩٥١", "１９", "1.0", "0x10"],
    ids=["underscore", "plus", "arabic-indic", "fullwidth", "decimal", "hex"],
)
def test_only_ascii_digits_with_an_optional_minus_parse(text):
    """CR 2: the rule is digits, not whatever int() accepts — ``1_000`` was 1000."""
    parts, error = _parse_date_parts(*_with(0, text))

    assert error == "Year must be a whole number written in digits."
    assert parts[0] == text


def test_a_digit_string_too_long_for_int_is_an_error_not_a_crash():
    parts, error = _parse_date_parts(*_with(0, "9" * 5000))

    assert error == "Year must be a whole number written in digits."


def test_a_router_for_an_entity_type_without_a_noun_fails_at_build():
    """CR 4: the applies_to error names the entity type, so a router for a type
    it can't name fails when built, not with a 500 on its first mismatched POST."""
    with pytest.raises(KeyError, match="jurisdiction"):
        make_events_router(
            entity_type="jurisdiction",
            entity_id_key="jurisdiction_id",
            prefix="/jurisdictions/{entity_id}/events",
            tags=["test"],
            entity_table="jurisdictions",
            entity_not_found_msg="Jurisdiction not found",
            tmpl_form_row="x.html",
            tmpl_read_row="x.html",
            tmpl_rows="x.html",
            row_prefix="jurisdiction-event-row",
            detail_url=lambda eid: f"/admin/jurisdictions/{eid}/",
        )
