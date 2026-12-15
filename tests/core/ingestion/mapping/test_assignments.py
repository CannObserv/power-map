"""The assignment models (#527 step 8).

`desired_role_assignments` is one row per published span, keyed by its
`span_key`, carrying the person's and the role's producer ids for the applier
to resolve — never PM ids, which a create does not have. A span whose anchor
left scope is neither diffed nor created. `desired_role_assignment_dates`
derives the three owned columns from `valid_to` — the dataset's own rule, since
`is_active` is exactly "no end" — and lets each pinned slot win by presence
(#498), keeping the pair legal against `chk_current_no_end_date`.
"""

from datetime import date

import pytest

pytest.importorskip("dbt.adapters.duckdb")

from tests.core.ingestion.mapping.conftest import (  # noqa: E402
    CHAIR_ELECT_ROLE_LINE,
    DEFAULT_CROSSWALK,
    DEFAULT_OVERLAY,
    P1,
    P3,
    R1,
    R2,
    R5,
    R8,
    RA1,
    RA2,
    SPAN_CHAIR_ELECT,
    SPAN_CHAIR_ELECT_LINE,
    SPAN_CLOSED,
    SPAN_ELECT,
    SPAN_ELECT_LINE,
    SPAN_NEW,
    SPAN_OPEN,
    SPAN_OUT,
    crosswalk_row,
    fixture_csv,
    overlay_row,
    seat_elect_role,
)

SPANS, DATES = "desired_role_assignments", "desired_role_assignment_dates"

# Every test here builds the dbt project (#890: the commit hook routes by it).
pytestmark = pytest.mark.dbt


def _by_span(built, model):
    return {r[1]: r for r in built.rows(model)}


def _pinned(*pins):
    return [*DEFAULT_OVERLAY, *(overlay_row("assignment", *p) for p in pins)]


def test_each_published_span_is_one_row_keyed_by_its_span_key(build):
    rows = _by_span(build(), SPANS)

    assert rows == {
        SPAN_OPEN: (RA1, SPAN_OPEN, P1, R1, date(2021, 1, 11)),
        SPAN_CLOSED: (RA2, SPAN_CLOSED, P1, R2, date(2017, 1, 9)),
        SPAN_NEW: (None, SPAN_NEW, P3, R1, date(2023, 1, 9)),
    }


def test_a_span_whose_anchor_left_scope_is_neither_diffed_nor_created(build):
    """Its anchor was archived: the applier must not touch it, nor mint its twin."""
    built = build()

    assert SPAN_OUT not in _by_span(built, SPANS)
    assert SPAN_OUT not in _by_span(built, DATES)


def test_a_span_whose_row_a_curator_hard_deleted_is_not_created_again(build):
    """#910: a hard delete resolves its anchor `deleted_no_successor` (pm_id NULL). The
    producer still naming the span must not bring it back: the delete sticks."""
    crosswalk = [r for r in DEFAULT_CROSSWALK if r[3] != SPAN_OUT]
    crosswalk.append(crosswalk_row(SPAN_OUT, None, "deleted_no_successor", kind="assignment"))

    built = build(crosswalk=tuple(crosswalk))

    assert SPAN_OUT not in _by_span(built, SPANS)
    assert SPAN_OUT not in _by_span(built, DATES)


def test_the_dates_follow_valid_to(build):
    assert _by_span(build(), DATES) == {
        SPAN_OPEN: (RA1, SPAN_OPEN, date(2021, 1, 11), None, True),
        SPAN_CLOSED: (RA2, SPAN_CLOSED, date(2017, 1, 9), date(2020, 12, 31), False),
        SPAN_NEW: (None, SPAN_NEW, date(2023, 1, 9), date(2024, 12, 31), False),
    }


def test_a_pinned_start_date_wins(build):
    rows = _by_span(build(overlay=_pinned((RA1, "start_date", "2021-02-01"))), DATES)

    assert rows[SPAN_OPEN][2:] == (date(2021, 2, 1), None, True)


def test_a_pinned_end_date_closes_an_open_span(build):
    rows = _by_span(build(overlay=_pinned((RA1, "end_date", "2024-06-30"))), DATES)

    assert rows[SPAN_OPEN][2:] == (date(2021, 1, 11), date(2024, 6, 30), False)


def test_a_pinned_current_reopens_a_closed_span(build):
    """`str(True)` is what a pin stores for a boolean slot."""
    rows = _by_span(build(overlay=_pinned((RA2, "is_current", "True"))), DATES)

    assert rows[SPAN_CLOSED][2:] == (date(2017, 1, 9), None, True)


def test_a_null_end_pin_keeps_the_producers_currency(build):
    """PM holds the span closed with no known end: allowed, and not a reopening."""
    rows = _by_span(build(overlay=_pinned((RA2, "end_date", None))), DATES)

    assert rows[SPAN_CLOSED][2:] == (date(2017, 1, 9), None, False)


def test_pins_that_contradict_the_check_fail_the_build(build):
    """The admin never pins such a pair; if one lands, the UPDATE must not be planned."""
    built = build(
        overlay=_pinned((RA1, "is_current", "True"), (RA1, "end_date", "2024-06-30")),
        must_succeed=False,
    )

    assert "desired_role_assignment_dates_current_has_no_end" in built.failures


def test_a_malformed_pin_is_named_and_applied_nowhere(build):
    built = build(overlay=_pinned((RA1, "start_date", "soon")))

    assert "overlay_value_malformed" in built.warnings
    assert _by_span(built, DATES)[SPAN_OPEN][2] == date(2021, 1, 11)


def test_a_span_whose_role_is_unpublished_is_kept_and_named(build):
    """Dropping it would read as absence — the applier would archive a live tenure."""
    orphan = f"{P1}|caucus-role:9|caucus|9|2021-22"
    line = ",".join(
        [P1, "1", "usa_wa_legislature", "caucus-role:9", "caucus", "9"]
        + ["2021-22", "2021-22", "2021-01-11", "", "true", orphan]
        + ["observed", "open", "2021-01-11", "", "principal"]
    )

    built = build(datasets={"assignments": fixture_csv("assignments", add=[line])})

    assert _by_span(built, SPANS)[orphan][3] is None
    assert "unresolved_assignment_roles" in built.warnings


def test_assignment_pins_are_in_the_overlay_vocabulary(build):
    built = build(
        overlay=_pinned(
            (RA1, "start_date", "2021-02-01"),
            (RA2, "end_date", "2020-06-30"),
            (RA2, "is_current", "False"),
        )
    )

    assert "overlay_field_unmapped" not in built.warnings


def _elect(entity_id: str = R5) -> dict[str, str]:
    """#883: the seat-elect role (bound, or unbound with ``""``) and P1's span on it."""
    return {
        "roles": fixture_csv("roles", add=[seat_elect_role(entity_id)]),
        "assignments": fixture_csv("assignments", add=[SPAN_ELECT_LINE]),
    }


def test_a_member_elect_span_is_a_closed_tenure_on_its_seat_elect_role(build):
    """#883 (usa-wa#600): elected 2026-11-03, the day before the term opens its end;
    `is_active` false, so PM's row is not current. A member-elect starts on election
    day even though its `valid_from_latest` (2026-11-25) differs: usa-wa#727's
    one-date rule is the committee officers' alone (#1011)."""
    built = build(datasets=_elect())

    assert _by_span(built, SPANS)[SPAN_ELECT] == (None, SPAN_ELECT, P1, R5, date(2026, 11, 3))
    assert _by_span(built, DATES)[SPAN_ELECT] == (
        None,
        SPAN_ELECT,
        date(2026, 11, 3),
        date(2027, 1, 10),
        False,
    )


def test_an_unanchored_span_on_an_unbound_role_waits_with_it(build):
    """#883: its role has no id until the next night, so the applier could only call
    the create stale; never anchored, so leaving it out archives nothing."""
    built = build(datasets=_elect(""))

    assert SPAN_ELECT not in _by_span(built, SPANS)
    assert SPAN_ELECT not in _by_span(built, DATES)
    assert "unresolved_assignment_roles" not in built.warnings


def test_an_anchored_span_on_an_unbound_role_is_kept_and_named(build):
    """Dropping an anchored span reads as absence, which archives a live tenure."""
    anchored = "01ARE000000000000000000000A"
    crosswalk = [*DEFAULT_CROSSWALK, crosswalk_row(SPAN_ELECT, anchored, "live", kind="assignment")]

    built = build(crosswalk=tuple(crosswalk), datasets=_elect(""))

    assert _by_span(built, SPANS)[SPAN_ELECT][:4] == (anchored, SPAN_ELECT, P1, None)
    assert "unresolved_assignment_roles" in built.warnings


def test_a_projected_committee_officer_span_is_a_closed_tenure_never_current(build):
    """#1011 (usa-wa#676): a projection, not a holding. Closed on the eve of day
    one, `is_active` false, on the projected role, not the officer role. It starts
    at `valid_from_latest`, not election day: usa-wa#727 — a caucus decides its
    officers after the election, and a one-date consumer takes the window's end."""
    built = build(
        datasets={
            "roles": fixture_csv("roles", add=[CHAIR_ELECT_ROLE_LINE]),
            "assignments": fixture_csv("assignments", add=[SPAN_CHAIR_ELECT_LINE]),
        }
    )

    assert _by_span(built, SPANS)[SPAN_CHAIR_ELECT] == (
        None,
        SPAN_CHAIR_ELECT,
        P1,
        R8,
        date(2026, 12, 1),
    )
    assert _by_span(built, DATES)[SPAN_CHAIR_ELECT] == (
        None,
        SPAN_CHAIR_ELECT,
        date(2026, 12, 1),
        date(2027, 1, 10),
        False,
    )


@pytest.mark.parametrize(
    ("valid_from", "valid_from_latest", "start"),
    [
        ("2026-12-04", "2026-12-04", date(2026, 12, 4)),  # a dated decision (HDC)
        ("2026-11-03", "", date(2026, 11, 3)),  # no window end published
        ("2026-11-03", "2027-02-01", date(2026, 11, 3)),  # named after the span ends
    ],
)
def test_a_projected_officer_span_falls_back_to_valid_from(
    build, valid_from, valid_from_latest, start
):
    """#1011 (usa-wa#727): `valid_from_latest` moves the start only where it is
    published and differs, and never past `valid_to` — PM has no start <= end
    CHECK, so an inverted tenure would land silently (CR 1); otherwise the
    officer-elect span keeps `valid_from`."""
    # By column name, not text replacement: a fixture reshaped under it fails here (CR 2).
    header = fixture_csv("assignments").splitlines()[0].split(",")
    fields = dict(zip(header, SPAN_CHAIR_ELECT_LINE.split(","), strict=True))
    fields.update(valid_from=valid_from, valid_from_latest=valid_from_latest)
    line = ",".join(fields[column] for column in header)
    built = build(
        datasets={
            "roles": fixture_csv("roles", add=[CHAIR_ELECT_ROLE_LINE]),
            "assignments": fixture_csv("assignments", add=[line]),
        }
    )

    assert _by_span(built, SPANS)[SPAN_CHAIR_ELECT][4] == start
    assert _by_span(built, DATES)[SPAN_CHAIR_ELECT][2] == start
