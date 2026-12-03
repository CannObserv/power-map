"""#952: the event form's date parts, parsed without a database.

The route tests in ``test_events_shared.py`` are integration-only, and CI runs
none of them. The parse rule is what keeps a dropped year from saving a
yearless event, so it is pinned here too, in the tier CI runs.
"""

import pytest

from src.api.admin._events_shared import _parse_date_parts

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

    assert error == f"{LABELS[index]} must be a whole number."
    expected: list[str | None] = [None] * 6
    expected[index] = "1e3"
    assert parts == tuple(expected)


def test_first_unparseable_part_names_the_error_and_all_text_is_kept():
    parts, error = _parse_date_parts("1e3", "3", "x", "", "", "")

    assert error == "Year must be a whole number."
    assert parts == ("1e3", 3, "x", None, None, None)
