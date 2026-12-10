"""The diff, a moved key under `rekey` (#998).

usa-wa's `span_key` ends in its tenure's start biennium, so a tenure that starts
earlier, or a succession re-keyed to a neighbouring biennium, publishes under a
new key. An absent key and an unanchored published one carrying the same
supersession tuple (person, role) with overlapping dates, paired 1:1 both ways,
are one row: the anchor's `producer_id` moves (`rekey`) and the row's dates
update in place. Anything else is the archive + create it always was, and the
archive says why it was not re-keyed. The fixture is #993's shape: 61 deepened,
5 later key, 2 earlier key.
"""

from datetime import UTC, date, datetime

import pytest

pytest.importorskip("duckdb")

from src.core.ingestion.applier import (  # noqa: E402
    DesiredState,
    Diff,
    Entry,
    diff_desired,
    rekeyed_anchors,
)
from src.core.ingestion.crosswalk import PRODUCER_SOURCE  # noqa: E402
from tests.core.ingestion.applier_fakes import (  # noqa: E402
    FakeLiveStore,
    manifest_with_assignments,
)

MANIFEST = manifest_with_assignments()
SPANS = "desired_role_assignments"
DATES = "desired_role_assignment_dates"
ASSIGNMENT_TABLES = {SPANS, DATES, "desired_role_assignment_membership"}
RETRACTED = datetime(2026, 9, 15, tzinfo=UTC)


def xw(kind, producer_id, pm_id, *, resolution="live", retracted_at=None):
    return {
        "source": PRODUCER_SOURCE,
        "kind": kind,
        "producer_id": producer_id,
        "pm_id": pm_id,
        "resolution": resolution,
        "retracted_at": retracted_at,
    }


class World:
    """Anchored people, seats and spans; the snapshot that drops and publishes keys."""

    def __init__(self):
        self.crosswalk: list[dict] = []
        self.rows: list[dict] = []
        self.spans: list[dict] = []
        self.dates: list[dict] = []
        self._seated: set[int] = set()

    def member(self, n: int) -> tuple[str, str]:
        """Member n in seat n: (person producer id, role producer id), anchored once."""
        person, role = f"01QP{n:03d}", f"seat:house:ld-{n}:position-1"
        if n not in self._seated:
            self._seated.add(n)
            self.crosswalk += [
                xw("person", person, f"01MP{n:03d}"),
                xw("role", role, f"01MR{n:03d}"),
            ]
        return person, role

    def key(self, n: int, biennium: str) -> str:
        person, role = self.member(n)
        return f"{person}|{role}|chamber-house|ld-{n}-position-1|{biennium}"

    def live(self, n, key, pm_id, start, end, **anchor):
        """An anchored span with its live row in PM."""
        self.member(n)
        archived_at = anchor.pop("archived_at", None)
        self.crosswalk.append(xw("assignment", key, pm_id, **anchor))
        self.rows.append(
            {
                "id": pm_id,
                "archived_at": archived_at,
                "person_id": f"01MP{n:03d}",
                "role_id": f"01MR{n:03d}",
                "start_date": start,
                "end_date": end,
                "is_current": end is None,
            }
        )

    def publish(self, n, key, start, end, *, pm_id=None, dates=True):
        """A span in the snapshot: anchored when ``pm_id`` is given, else a would-be create."""
        person, role = self.member(n)
        self.spans.append(
            {
                "pm_id": pm_id,
                "producer_id": key,
                "person_producer_id": person,
                "role_producer_id": role,
                "start_date": start,
            }
        )
        if dates:
            self.dates.append(
                {
                    "pm_id": pm_id,
                    "producer_id": key,
                    "start_date": start,
                    "end_date": end,
                    "is_current": end is None,
                }
            )

    def store(self) -> FakeLiveStore:
        return FakeLiveStore(crosswalk=self.crosswalk, tables={"role_assignments": self.rows})

    def state(self, pm_ids: dict[str, str] | None = None) -> DesiredState:
        """The snapshot; ``pm_ids`` (key → pm_id) is what the next export would carry."""
        pm_ids = pm_ids or {}

        def carry(rows):
            return [{**r, "pm_id": r["pm_id"] or pm_ids.get(r["producer_id"])} for r in rows]

        tables = {name: [] for name in MANIFEST.tables}
        tables[SPANS], tables[DATES] = carry(self.spans), carry(self.dates)
        return DesiredState(tables=tables, build_info=None)


async def _diff(world: World, store=None, **kw):
    return await diff_desired(world.state(), MANIFEST, store or world.store(), **kw)


def _of(diff, table=SPANS):
    return {e.producer_id: e for e in diff.entries if e.table == table}


def _kinds(diff) -> dict[str, int]:
    out: dict[str, int] = {}
    for e in diff.entries:
        if e.table in ASSIGNMENT_TABLES:
            out[e.kind] = out.get(e.kind, 0) + 1
    return out


# --- #993's shape ------------------------------------------------------------------

DEEPENED, LATER, EARLIER = range(0, 61), range(61, 66), range(66, 68)
SULLIVAN = 0  # deepened, and the end moves too: dated on the successor's seating


def house_993() -> tuple[World, dict[str, tuple[str, str]]]:
    """68 anchored tenures whose keys move, plus one that keeps its key.

    Returns the world and, per member, (old key, new key).
    """
    w = World()
    moves: dict[str, tuple[str, str]] = {}
    for n in DEEPENED:
        old, new = w.key(n, "2003-04"), w.key(n, "1997-98")
        end = date(2005, 1, 10)
        w.live(n, old, f"01RA{n:03d}", date(2003, 1, 13), end)
        published_end = date(2008, 1, 5) if n == SULLIVAN else end
        w.publish(n, new, date(1997, 1, 13), published_end)
        moves[f"01RA{n:03d}"] = (old, new)
    for n in LATER:  # a mid-biennium successor: the key moves past its start, dates kept
        old, new = w.key(n, "2007-08"), w.key(n, "2009-10")
        w.live(n, old, f"01RA{n:03d}", date(2008, 1, 14), date(2011, 1, 10))
        w.publish(n, new, date(2008, 1, 14), date(2011, 1, 10))
        moves[f"01RA{n:03d}"] = (old, new)
    for n in EARLIER:  # seated 2002-01-07: keyed a biennium earlier, dates kept
        old, new = w.key(n, "2003-04"), w.key(n, "2001-02")
        w.live(n, old, f"01RA{n:03d}", date(2002, 1, 7), date(2005, 1, 10))
        w.publish(n, new, date(2002, 1, 7), date(2005, 1, 10))
        moves[f"01RA{n:03d}"] = (old, new)
    kept = w.key(90, "2019-20")
    w.live(90, kept, "01RA090", date(2019, 1, 14), None)
    w.publish(90, kept, date(2019, 1, 14), None, pm_id="01RA090")
    return w, moves


async def test_each_of_993s_moved_keys_is_a_rekey_of_its_row():
    world, moves = house_993()

    diff = await _diff(world)

    spans = _of(diff)
    assert _kinds(diff).get("archive", 0) == 0
    assert _kinds(diff).get("create", 0) == 0
    for pm_id, (old, new) in moves.items():
        rekey = spans[old]
        assert (rekey.kind, rekey.pm_id) == ("rekey", pm_id)
        assert rekey.changes == {"producer_id": (old, new)}
        assert spans[new].kind == "noop" and spans[new].pm_id == pm_id
    assert sum(1 for e in diff.entries if e.kind == "rekey") == 68


async def test_a_deepened_tenure_updates_its_dates_in_place_and_a_kept_one_does_not():
    world, moves = house_993()

    dates = _of(await _diff(world), DATES)

    for n in DEEPENED:
        update = dates[moves[f"01RA{n:03d}"][1]]
        assert (update.kind, update.pm_id) == ("update", f"01RA{n:03d}")
        assert update.changes["start_date"] == (date(2003, 1, 13), date(1997, 1, 13))
    sullivan = dates[moves[f"01RA{SULLIVAN:03d}"][1]]
    assert sullivan.changes["end_date"] == (date(2005, 1, 10), date(2008, 1, 5))
    for n in (*LATER, *EARLIER):
        assert dates[moves[f"01RA{n:03d}"][1]].kind == "noop"


async def test_once_the_anchors_move_and_the_dates_land_the_re_diff_is_all_noop():
    """What the execute's in-transaction re-diff sees: the anchors moved, the rows
    updated, and the desired rows still carrying no pm_id for the new keys."""
    world, _ = house_993()
    diff = await _diff(world)
    store = _written(world, diff)

    after = await diff_desired(
        world.state(), MANIFEST, store, minted=rekeyed_anchors(diff, MANIFEST)
    )

    assert set(_kinds(after)) == {"noop"}


async def test_the_next_build_carrying_the_moved_anchors_is_all_noop():
    world, moves = house_993()
    diff = await _diff(world)
    store = _written(world, diff)
    exported = {new: pm_id for pm_id, (_, new) in moves.items()}

    after = await diff_desired(world.state(exported), MANIFEST, store)

    assert set(_kinds(after)) == {"noop"}


def test_rekeyed_anchors_names_each_new_key_with_the_row_it_keeps():
    diff = Diff(
        [
            Entry(
                f"{SPANS}:OLD",
                SPANS,
                "rekey",
                "OLD",
                "01RA1",
                changes={"producer_id": ("OLD", "NEW")},
            ),
            Entry(f"{SPANS}:X", SPANS, "archive", "X", "01RA2"),
        ]
    )

    assert rekeyed_anchors(diff, MANIFEST) == {("assignment", "NEW"): "01RA1"}


def _written(world: World, diff) -> FakeLiveStore:
    """The store after the plan's re-keys and column updates — all #993's shape writes."""
    rekeys = {e.producer_id: e.changes["producer_id"][1] for e in diff.entries if e.kind == "rekey"}
    crosswalk = [
        {**r, "producer_id": rekeys.get(r["producer_id"], r["producer_id"])}
        if r["kind"] == "assignment"
        else r
        for r in world.crosswalk
    ]
    rows = {r["id"]: dict(r) for r in world.rows}
    for e in diff.entries:
        if e.kind == "update" and e.table in ASSIGNMENT_TABLES:
            rows[e.pm_id].update({col: new for col, (_, new) in e.changes.items()})
    assert not [e for e in diff.entries if e.kind in ("create", "archive", "insert")]
    return FakeLiveStore(crosswalk=crosswalk, tables={"role_assignments": list(rows.values())})


# --- what falls back to archive + create -----------------------------------------


async def test_two_dropped_spans_one_new_key_covers_fall_back_and_say_why():
    """usa-wa#289's collapse: many-to-one is ambiguous, so neither row is chosen."""
    w = World()
    a, b, new = w.key(1, "1995-96"), w.key(1, "1997-98"), w.key(1, "1993-94")
    w.live(1, a, "01RAA", date(1995, 1, 9), date(1997, 1, 13))
    w.live(1, b, "01RAB", date(1997, 1, 13), date(1999, 1, 11))
    w.publish(1, new, date(1993, 1, 11), date(1999, 1, 11))

    spans = _of(await _diff(w))

    for old in (a, b):
        assert spans[old].kind == "archive"
        assert spans[old].effects["rekey_refused"] == "many_to_one"
        assert spans[old].effects["superseded_by"] == [new]
    assert spans[new].kind == "create"


async def test_one_dropped_span_two_new_keys_cover_falls_back():
    w = World()
    old, first, second = w.key(1, "1995-96"), w.key(1, "1993-94"), w.key(1, "1997-98")
    w.live(1, old, "01RAA", date(1995, 1, 9), date(1999, 1, 11))
    w.publish(1, first, date(1993, 1, 11), date(1997, 1, 13))
    w.publish(1, second, date(1997, 1, 13), date(1999, 1, 11))

    spans = _of(await _diff(w))

    assert spans[old].kind == "archive"
    assert spans[old].effects["rekey_refused"] == "one_to_many"
    assert (spans[first].kind, spans[second].kind) == ("create", "create")


async def test_a_new_key_of_another_tenure_is_no_rekey_and_the_archive_is_unchanged():
    """Same member, same seat, years apart: two tenures, not one."""
    w = World()
    old, new = w.key(1, "1995-96"), w.key(1, "2005-06")
    w.live(1, old, "01RAA", date(1995, 1, 9), date(1999, 1, 11))
    w.publish(1, new, date(2005, 1, 10), date(2007, 1, 8))

    spans = _of(await _diff(w))

    assert spans[old].kind == "archive"
    assert spans[old].effects == {"superseded_by": [new]}  # byte for byte, as before #998
    assert spans[new].kind == "create"


async def test_a_new_key_in_another_seat_is_no_rekey():
    w = World()
    old, new = w.key(1, "2003-04"), w.key(2, "1997-98")
    w.live(1, old, "01RAA", date(2003, 1, 13), date(2005, 1, 10))
    w.publish(2, new, date(1997, 1, 13), date(2005, 1, 10))

    spans = _of(await _diff(w))

    assert spans[old].kind == "archive" and "rekey_refused" not in spans[old].effects
    assert spans[new].kind == "create"


async def test_an_anchored_span_is_never_a_rekey_candidate():
    """A member who held the seat twice: the other tenure keeps its own row."""
    w = World()
    old, kept = w.key(1, "2003-04"), w.key(1, "1997-98")
    w.live(1, old, "01RAA", date(2003, 1, 13), date(2005, 1, 10))
    w.live(1, kept, "01RAK", date(1997, 1, 13), date(2001, 1, 8))
    w.publish(1, kept, date(1997, 1, 13), date(2005, 1, 10), pm_id="01RAK")

    spans = _of(await _diff(w))

    assert spans[old].kind == "archive" and "rekey_refused" not in spans[old].effects


async def test_touching_windows_overlap_a_day_and_re_key():
    """Inclusive: a tenure re-keyed to start the day its old row ended is still it."""
    w = World()
    old, new = w.key(1, "2003-04"), w.key(1, "2005-06")
    w.live(1, old, "01RAA", date(2003, 1, 13), date(2005, 1, 10))
    w.publish(1, new, date(2005, 1, 10), date(2007, 1, 8))

    assert _of(await _diff(w))[old].kind == "rekey"


async def test_an_open_tenure_overlaps_everything_after_its_start():
    w = World()
    old, new = w.key(1, "2023-24"), w.key(1, "2021-22")
    w.live(1, old, "01RAA", date(2023, 1, 9), None)
    w.publish(1, new, date(2021, 1, 11), None)

    assert _of(await _diff(w))[old].kind == "rekey"


async def test_a_new_key_with_no_date_row_is_matched_on_its_identity_start():
    """The date binding owns the window; absent there, the create's own start stands in,
    and an end nobody published is open."""
    w = World()
    old, new = w.key(1, "2003-04"), w.key(1, "1997-98")
    w.live(1, old, "01RAA", date(2003, 1, 13), date(2005, 1, 10))
    w.publish(1, new, date(1997, 1, 13), None, dates=False)

    assert _of(await _diff(w))[old].kind == "rekey"


# --- retracted and merged anchors (brief question 5) ------------------------------


async def test_a_retracted_anchor_pm_restored_is_reported_and_never_re_keys():
    w = World()
    old, new = w.key(1, "2003-04"), w.key(1, "1997-98")
    w.live(1, old, "01RAA", date(2003, 1, 13), date(2005, 1, 10), retracted_at=RETRACTED)
    w.publish(1, new, date(1997, 1, 13), date(2005, 1, 10))

    spans = _of(await _diff(w))

    assert spans[old].kind == "retract"
    assert spans[new].kind == "create"


async def test_a_retracted_anchor_whose_row_stays_archived_never_re_keys():
    w = World()
    old, new = w.key(1, "2003-04"), w.key(1, "1997-98")
    w.live(
        1,
        old,
        "01RAA",
        date(2003, 1, 13),
        date(2005, 1, 10),
        retracted_at=RETRACTED,
        archived_at=RETRACTED,
    )
    w.publish(1, new, date(1997, 1, 13), date(2005, 1, 10))

    spans = _of(await _diff(w))

    assert spans[old].kind == "noop"
    assert spans[new].kind == "create"


async def test_a_merged_anchor_falls_back_and_says_why():
    """The script refuses a non-live anchor; so does the applier."""
    w = World()
    old, new = w.key(1, "2003-04"), w.key(1, "1997-98")
    w.live(1, old, "01RAA", date(2003, 1, 13), date(2005, 1, 10), resolution="merged")
    w.publish(1, new, date(1997, 1, 13), date(2005, 1, 10))

    spans = _of(await _diff(w))

    assert spans[old].kind == "archive"
    assert spans[old].effects["rekey_refused"] == "anchor_merged"
    assert spans[new].kind == "create"


async def test_a_merged_anchor_still_counts_against_a_live_ones_pairing():
    """Both overlap the one new key: ambiguous, so neither re-keys."""
    w = World()
    a, b, new = w.key(1, "2003-04"), w.key(1, "2005-06"), w.key(1, "1997-98")
    w.live(1, a, "01RAA", date(2003, 1, 13), date(2005, 1, 10), resolution="merged")
    w.live(1, b, "01RAB", date(2005, 1, 10), date(2007, 1, 8))
    w.publish(1, new, date(1997, 1, 13), date(2007, 1, 8))

    spans = _of(await _diff(w))

    assert spans[b].kind == "archive"
    assert spans[b].effects["rekey_refused"] == "many_to_one"


# --- the move it carries is checked like any move (brief question 3) --------------


async def test_a_re_keyed_rows_start_moving_onto_a_same_plan_creates_slot_conflicts():
    w = World()
    old, new, other = w.key(1, "2003-04"), w.key(1, "1997-98"), w.key(1, "1993-94")
    w.live(1, old, "01RAA", date(2003, 1, 13), date(2005, 1, 10))
    w.publish(1, new, date(1997, 1, 13), date(2005, 1, 10))
    # another, earlier tenure published from the same day: it never overlaps the old row
    w.publish(1, other, date(1997, 1, 13), date(1999, 1, 11))

    diff = await _diff(w)

    assert _of(diff)[old].kind == "rekey"
    assert _of(diff)[other].kind == "create"
    move = _of(diff, DATES)[new]
    assert move.kind == "conflict"
    assert f"the create of {other}" in move.reason
