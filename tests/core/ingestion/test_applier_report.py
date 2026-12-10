"""Thresholds, verdicts, the artifact, the ledger and the execute gate (#499 step 5).

A dry run always completes and records a verdict — `clean`, `blocked` (a
threshold exceeded) or `stale` (the desired state must be rebuilt). The diff's
digest covers the actionable entries only, in a fixed order, so two runs that
would do the same thing agree whatever order the engine emitted them in.
`--execute` is offered only after `streak` consecutive clean dry runs carrying
one digest, which the current run must reproduce.
"""

import json
from datetime import UTC, date, datetime

import pytest

pytest.importorskip("duckdb")

from src.core.ingestion.applier import Diff, Entry  # noqa: E402
from src.core.ingestion.applier_report import (  # noqa: E402
    LEDGER,
    SUMMARY_MD,
    append_ledger,
    diff_digest,
    ledger_line,
    may_execute,
    pending_since,
    read_ledger,
    run_id_for,
    verdict_for,
    write_report,
)
from src.core.ingestion.mapping.manifest import Thresholds  # noqa: E402

NOW = datetime(2026, 9, 11, 9, 30, 5, tzinfo=UTC)


def E(kind, key="01P1", table="desired_people", **kw) -> Entry:
    pm_id = kw.pop("pm_id", None)
    return Entry(
        entry_id=f"{table}:{key}", table=table, kind=kind, producer_id=key, pm_id=pm_id, **kw
    )


# --- verdicts -------------------------------------------------------------------


def test_a_diff_within_thresholds_is_clean():
    diff = Diff([E("noop"), E("update", "01P2", changes={"name": ("a", "b")})])

    verdict = verdict_for(diff, Thresholds())

    assert verdict.verdict == "clean" and verdict.exceeded == {}


def test_a_create_exceeds_the_default_threshold():
    verdict = verdict_for(Diff([E("create")]), Thresholds())

    assert verdict.verdict == "blocked"
    assert verdict.exceeded == {"creates": (1, 0)}


def test_stale_outranks_blocked():
    verdict = verdict_for(Diff([E("stale"), E("create", "01P2")]), Thresholds())

    assert verdict.verdict == "stale"
    assert "stale" in verdict.exceeded and "creates" in verdict.exceeded


def test_updates_threshold_counts_updates_and_inserts():
    diff = Diff([E("update", changes={"a": (1, 2)}), E("insert", "01P2", changes={"a": (None, 1)})])

    assert verdict_for(diff, Thresholds(updates=1)).exceeded == {"updates": (2, 1)}
    assert verdict_for(diff, Thresholds(updates=2)).verdict == "clean"


def test_unlimited_updates_never_block():
    diff = Diff([E("update", f"01P{n}", changes={"a": (1, 2)}) for n in range(500)])

    assert verdict_for(diff, Thresholds()).verdict == "clean"


def test_merges_and_conflicts_have_their_own_thresholds():
    diff = Diff([E("merge", table="desired_person_merges"), E("conflict", "01P2")])

    assert verdict_for(diff, Thresholds()).exceeded == {"merges": (1, 0), "conflicts": (1, 0)}


# --- the merge phase (#514) -------------------------------------------------------
#
# A diff holding an actionable merge writes merges and nothing else, so only the
# thresholds that bear on a merge decide its verdict; the rest are deferred to the
# next night's diff, which is computed against the merged state.

PREVIEW = {
    "names": [{"id": "01NM", "action": "move", "into": None}],
    "assignments": [{"id": "01RA", "action": "drop", "into": "01RB"}],
    "identifiers": ["01ID"],
    "embeddings": {"moved": 2, "dropped": 1, "live_lost": 0},
}


def _merge(effects=None):
    return E(
        "merge",
        "01ML",
        table="desired_person_merges",
        pm_id="01ML",
        changes={"survivor_pm_id": (None, "01MS")},
        effects={"primitive": "person", "preview": PREVIEW} if effects is None else effects,
    )


def test_an_actionable_merge_puts_the_run_in_the_merge_phase_and_defers_the_rest():
    diff = Diff([_merge(), E("create", "01P2"), E("update", "01P3", changes={"n": ("a", "b")})])

    verdict = verdict_for(diff, Thresholds(merges=1))

    assert verdict.phase == "merge"
    assert verdict.verdict == "clean" and verdict.exceeded == {}
    assert verdict.deferred == {"creates": 1, "updates": 1}


def test_the_merge_phase_still_blocks_on_merges_stale_and_conflicts():
    diff = Diff([_merge(), E("conflict", "01P2"), E("stale", "01P3")])

    verdict = verdict_for(diff, Thresholds())

    assert verdict.verdict == "stale"
    assert verdict.exceeded == {"merges": (1, 0), "conflicts": (1, 0), "stale": (1, 0)}


def test_a_report_only_merge_leaves_the_run_in_the_rows_phase():
    diff = Diff([_merge(effects={}), E("create", "01P2")])

    verdict = verdict_for(diff, Thresholds(merges=1))

    assert verdict.phase == "rows" and verdict.deferred == {}
    assert verdict.exceeded == {"creates": (1, 0)}


# --- digest ---------------------------------------------------------------------


def test_the_digest_ignores_entry_order_and_noops():
    a = Diff(
        [E("noop", "01P9"), E("update", "01P1", changes={"n": ("x", "y")}), E("create", "01P2")]
    )
    b = Diff(
        [E("create", "01P2"), E("update", "01P1", changes={"n": ("x", "y")}), E("noop", "01P8")]
    )

    assert diff_digest(a) == diff_digest(b)
    assert len(diff_digest(a)) == 64


def test_the_digest_changes_when_an_entry_changes():
    a = Diff([E("update", changes={"n": ("x", "y")})])
    b = Diff([E("update", changes={"n": ("x", "z")})])
    c = Diff([E("update", changes={"n": ("x", "y")}, reason="a different reason text")])

    assert diff_digest(a) != diff_digest(b)
    assert diff_digest(a) == diff_digest(c)  # prose is not the diff


# --- the artifact ---------------------------------------------------------------


def _report(tmp_path, diff, *, mode="dry", verdict=None, build_info=None):
    verdict = verdict or verdict_for(diff, Thresholds())
    return write_report(
        tmp_path / "run",
        run_id="2026-09-11T093005Z",
        mode=mode,
        diff=diff,
        verdict=verdict,
        thresholds=Thresholds(),
        build_info=build_info or {"datasets": {"persons": "v1"}},
        source="usa-wa",
        started_at=NOW,
        finished_at=NOW,
    )


def test_the_report_writes_actionable_entries_sorted_and_counts_noops(tmp_path):
    diff = Diff(
        [
            E("noop", "01P3"),
            E("update", "01P2", pm_id="01M2", changes={"name": ("old", "new")}, row_id="n2"),
            E("create", "01P1", hint=({"table": "person_names", "parent": "01MX"},)),
        ]
    )

    summary = _report(tmp_path, diff)

    lines = [json.loads(ln) for ln in (tmp_path / "run" / "diff.jsonl").read_text().splitlines()]
    assert [ln["entry_id"] for ln in lines] == ["desired_people:01P1", "desired_people:01P2"]
    assert lines[1] == {
        "entry_id": "desired_people:01P2",
        "table": "desired_people",
        "kind": "update",
        "producer_id": "01P2",
        "pm_id": "01M2",
        "row_id": "n2",
        "changes": {"name": ["old", "new"]},
        "reason": None,
        "hint": [],
    }
    assert lines[0]["hint"] == [{"table": "person_names", "parent": "01MX"}]
    assert summary["counts"]["noop"] == 1 and summary["counts"]["create"] == 1
    assert json.loads((tmp_path / "run" / "summary.json").read_text()) == summary


def test_the_summary_carries_verdict_digest_inputs_and_timestamps(tmp_path):
    diff = Diff([E("create")])

    summary = _report(tmp_path, diff)

    assert summary["run_id"] == "2026-09-11T093005Z" and summary["mode"] == "dry"
    assert summary["verdict"] == "blocked" and summary["exceeded"] == {"creates": [1, 0]}
    assert summary["digest"] == diff_digest(diff)
    assert summary["thresholds"] == {
        "creates": 0,
        "merges": 0,
        "conflicts": 0,
        "stale": 0,
        "archives": 0,
        "restores": 0,
        "rekeys": 0,
        "updates": None,
    }
    assert summary["build_info"] == {"datasets": {"persons": "v1"}}
    assert summary["started_at"] == "2026-09-11T09:30:05.000000Z"
    assert summary["source"] == "usa-wa"


def test_the_markdown_summary_is_readable(tmp_path):
    diff = Diff([E("create"), E("update", "01P2", changes={"name": ("a", "b")})])

    _report(tmp_path, diff)

    md = (tmp_path / "run" / "summary.md").read_text()
    assert "blocked" in md and "creates" in md
    assert "desired_people" in md and "| create" in md or "create |" in md


def test_the_summary_names_the_phase_what_it_defers_and_each_merge(tmp_path):
    diff = Diff([_merge(), _merge_already(), E("create", "01P2")])

    summary = _report(tmp_path, diff)

    assert summary["phase"] == "merge" and summary["deferred"] == {"creates": 1}
    md = (tmp_path / "run" / "summary.md").read_text()
    assert "Merge phase" in md and "creates 1" in md
    assert "`01ML` → `01MS`" in md
    assert "names: 1 move, 0 dedup" in md and "assignments: 0 move, 1 drop" in md
    assert "identifiers: 1" in md
    assert "embeddings: 2 move, 1 drop" in md  # #979
    assert "`01MK` → `01MS`" in md and "already merged in PM" in md


def _merge_already():
    return E(
        "merge",
        "01MK",
        table="desired_person_merges",
        pm_id="01MK",
        changes={"survivor_pm_id": (None, "01MS")},
        effects={"primitive": "person", "already_merged": True},
    )


def test_the_ledger_line_records_the_phase(tmp_path):
    summary = _report(tmp_path, Diff([_merge()]))

    assert ledger_line(summary)["phase"] == "merge"


# --- the ledger and the gate -----------------------------------------------------


def _line(
    run_id, *, verdict="clean", digest="d1", mode="dry", producer_stale=None, inputs_behind=None
):
    line = {"run_id": run_id, "mode": mode, "verdict": verdict, "digest": digest}
    # Absent by default: that is every line already in the ledger (#551, #535).
    if producer_stale is not None:
        line["producer_stale"] = producer_stale
    if inputs_behind is not None:
        line["inputs_behind"] = inputs_behind
    return line


def test_the_ledger_appends_one_line_per_run(tmp_path):
    path = tmp_path / LEDGER

    append_ledger(path, _line("r1"))
    append_ledger(path, _line("r2", verdict="blocked"))

    assert [ln["run_id"] for ln in read_ledger(path)] == ["r1", "r2"]
    assert read_ledger(tmp_path / "absent.jsonl") == []


def test_execute_is_offered_after_a_clean_streak_with_one_digest():
    ledger = [_line("r1"), _line("r2"), _line("r3")]

    ok, reason = may_execute(ledger, digest="d1", streak=3)

    assert ok and "3" in reason


def test_a_short_streak_refuses():
    ok, reason = may_execute([_line("r1"), _line("r2")], digest="d1", streak=3)

    assert not ok and "2 of 3" in reason


def test_a_blocked_night_in_the_streak_refuses():
    ledger = [_line("r1"), _line("r2", verdict="blocked"), _line("r3")]

    ok, reason = may_execute(ledger, digest="d1", streak=3)

    assert not ok and "r2" in reason and "blocked" in reason


def test_a_changed_digest_refuses():
    ledger = [_line("r1", digest="d0"), _line("r2"), _line("r3")]

    ok, reason = may_execute(ledger, digest="d1", streak=3)

    assert not ok and "r1" in reason and "changed" in reason


def test_the_current_run_must_reproduce_the_streaks_digest():
    ledger = [_line("r1"), _line("r2"), _line("r3")]

    ok, reason = may_execute(ledger, digest="d9", streak=3)

    assert not ok and "changed" in reason


def test_an_execute_in_the_streak_refuses():
    ledger = [_line("r1"), _line("r2", mode="execute"), _line("r3")]

    ok, reason = may_execute(ledger, digest="d1", streak=3)

    assert not ok and "r2" in reason and "execute" in reason


def test_run_ids_are_utc_to_the_second():
    assert run_id_for(NOW) == "2026-09-11T093005Z"


def test_a_non_positive_streak_never_opens_the_gate():
    """CR 2: `list(ledger)[-0:]` is the whole ledger, not its last zero lines, and
    `len(recent) < 0` is never true — so a zero streak read an empty ledger as a
    satisfied one and answered yes. The gate refuses to be asked that way."""
    clean = [_line("r1"), _line("r2"), _line("r3")]
    for streak in (0, -1):
        for ledger in ([], clean):
            ok, reason = may_execute(ledger, digest="d1", streak=streak)

            assert not ok and "streak" in reason


def test_a_short_ledger_names_the_line_that_blocks_it_before_counting():
    """CR 12: the length was checked first and counted lines of any mode, so a ledger
    ending in a refused attempt read "only 2 of 3 dry runs recorded" — progress, to
    the operator whose attempt had just reset the streak. The lines present are
    checked first; the count is only reported once every one of them qualifies."""
    ok, reason = may_execute([_line("r1"), _line("r2", mode="refused")], digest="d1", streak=3)

    assert not ok and "r2" in reason and "recorded" not in reason


def test_a_line_that_is_not_a_dry_run_is_named_by_its_own_mode():
    """CR 13: every non-dry line was reported as "an execute", so a refused attempt —
    which wrote nothing — read to the operator as a write."""
    ledger = [_line("r1"), _line("r2", mode="refused"), _line("r3")]

    ok, reason = may_execute(ledger, digest="d1", streak=3)

    assert not ok and "r2 was refused" in reason and "an execute" not in reason


# --- #527: archives and restores ------------------------------------------------

SPANS = "desired_role_assignments"


def test_archives_and_restores_are_counted_against_their_own_thresholds():
    """Gated like creates (#490): 0 by default, raised for one run by a flag."""
    diff = Diff(
        [
            E("archive", "S1", table=SPANS),
            E("archive", "S2", table=SPANS),
            E("restore", "S3", table=SPANS),
        ]
    )

    blocked = verdict_for(diff, Thresholds())

    assert blocked.verdict == "blocked"
    assert blocked.exceeded == {"archives": (2, 0), "restores": (1, 0)}
    assert verdict_for(diff, Thresholds(archives=2, restores=1)).verdict == "clean"


def test_a_merge_phase_defers_archives_and_restores():
    """A merge phase writes merges only; an archive waits for the next diff."""
    diff = Diff([_merge(), E("archive", "S1", table=SPANS), E("restore", "S2", table=SPANS)])

    verdict = verdict_for(diff, Thresholds())

    assert verdict.phase == "merge"
    assert verdict.deferred == {"archives": 1, "restores": 1}


def test_a_supersession_pairing_enters_the_digest():
    """The pairing is what #501's triage decides on; if it changes, the streak restarts."""
    a = Diff([E("archive", "S1", table=SPANS, effects={"superseded_by": ["S0"]})])
    b = Diff([E("archive", "S1", table=SPANS, effects={"superseded_by": ["S9"]})])

    assert diff_digest(a) != diff_digest(b)


def test_the_markdown_summary_pairs_each_archive_with_the_spans_that_cover_it(tmp_path):
    diff = Diff(
        [
            E("archive", "S2", table=SPANS, pm_id="01RA2", effects={"superseded_by": ["S1"]}),
            E("archive", "S3", table=SPANS, pm_id="01RA3"),
        ]
    )

    _report(tmp_path, diff)

    md = (tmp_path / "run" / "summary.md").read_text()
    assert "Supersession" in md
    assert "`01RA2` (S2) → superseded by S1" in md
    assert "01RA3" not in md.split("Supersession", 1)[1].split("|", 1)[0]


# --- a run built while the producer was behind its clock (#551) -------------------


def _stale_build(stale: bool) -> dict:
    return {
        "datasets": {"persons": "v1"},
        "producer": {"checked_at": "2026-09-19T08:05:12.345678Z", "stale": stale},
    }


def test_the_ledger_line_records_whether_the_producer_was_stale(tmp_path):
    """The gate reads the ledger, not `BUILD.json`; the fact has to travel."""
    summary = _report(tmp_path, Diff([E("noop")]), build_info=_stale_build(True))

    assert ledger_line(summary)["producer_stale"] is True


def test_a_run_built_on_a_fresh_producer_says_so_rather_than_saying_nothing(tmp_path):
    summary = _report(tmp_path, Diff([E("noop")]), build_info=_stale_build(False))

    assert ledger_line(summary)["producer_stale"] is False


def test_a_run_with_no_producer_record_is_not_claimed_stale(tmp_path):
    """A hand-made store, or a build from before #551 — unknown, not late."""
    summary = _report(tmp_path, Diff([E("noop")]))

    assert ledger_line(summary)["producer_stale"] is False


def test_the_streak_refuses_a_run_built_while_the_producer_was_stale():
    """#551's third acceptance. A frozen input and a settled diff are
    indistinguishable from inside the run, and the digest is the gate's evidence."""
    ledger = [_line("r1"), _line("r2", producer_stale=True), _line("r3")]

    ok, reason = may_execute(ledger, digest="d1", streak=3)

    assert not ok
    assert "r2" in reason and "heartbeat deadline" in reason


def test_a_ledger_line_written_before_this_deploy_still_counts():
    """The key is absent on every line already in the ledger; a deploy must not
    restart a streak the nightly has been building."""
    ok, _ = may_execute([_line("r1"), _line("r2"), _line("r3")], digest="d1", streak=3)

    assert ok


def test_the_markdown_says_the_producer_was_behind_its_clock(tmp_path):
    """`summary.md` is what a person reads before approving an execute."""
    _report(tmp_path, Diff([E("create")]), build_info=_stale_build(True))

    body = (tmp_path / "run" / SUMMARY_MD).read_text()

    assert "behind" in body and "2026-09-19T08:05:12" in body


# --- a run built on inputs usa-wa had moved on from (#535) ---------------------------

OLD, NEW = "v20260910T080505Z-aaaaaa", "v20260917T214318Z-bbbbbb"


def _behind_build(*, superseded=None, overdue=False) -> dict:
    return {
        "datasets": {"persons": OLD},
        "currency": {
            "pulled_at": "2026-09-17T09:01:38.722414Z",
            "pull_overdue": overdue,
            "superseded": superseded if superseded is not None else {},
        },
    }


def test_the_ledger_line_names_each_dataset_the_publisher_has_moved_on_from(tmp_path):
    """The gate reads the ledger, not `BUILD.json`; the fact has to travel, and a
    refusal that names the dataset and both versions is one a person can act on."""
    build = _behind_build(superseded={"persons": {"built": OLD, "offered": NEW}})
    summary = _report(tmp_path, Diff([E("noop")]), build_info=build)

    (clause,) = ledger_line(summary)["inputs_behind"]

    assert "persons" in clause and OLD in clause and NEW in clause


def test_a_dataset_the_publisher_no_longer_offers_is_named_as_such(tmp_path):
    build = _behind_build(superseded={"persons": {"built": OLD, "offered": None}})
    summary = _report(tmp_path, Diff([E("noop")]), build_info=build)

    (clause,) = ledger_line(summary)["inputs_behind"]

    assert "persons" in clause and "no longer offers" in clause


def test_an_overdue_pull_is_named_with_the_moment_it_last_read_the_catalog(tmp_path):
    summary = _report(tmp_path, Diff([E("noop")]), build_info=_behind_build(overdue=True))

    (clause,) = ledger_line(summary)["inputs_behind"]

    assert "2026-09-17T09:01:38" in clause


def test_a_run_built_on_current_inputs_says_so_rather_than_saying_nothing(tmp_path):
    summary = _report(tmp_path, Diff([E("noop")]), build_info=_behind_build())

    assert ledger_line(summary)["inputs_behind"] == []


def test_a_run_with_no_currency_record_is_not_claimed_behind(tmp_path):
    """A hand-made store, or a build from before #535 — unknown, not behind."""
    summary = _report(tmp_path, Diff([E("noop")]))

    assert ledger_line(summary)["inputs_behind"] == []


def test_the_streak_refuses_a_run_built_on_inputs_behind_the_publisher():
    """#535's third acceptance. The heartbeat was fresh on 2026-09-18; only the
    comparison with the publisher's offer tells this run from a settled one."""
    behind = ["persons built from v1, usa-wa offers v2"]
    ledger = [_line("r1"), _line("r2", inputs_behind=behind), _line("r3")]

    ok, reason = may_execute(ledger, digest="d1", streak=3)

    assert not ok
    assert "r2" in reason and "persons" in reason


def test_a_ledger_line_that_found_its_inputs_current_still_counts():
    ok, _ = may_execute(
        [_line("r1", inputs_behind=[]), _line("r2"), _line("r3", inputs_behind=[])],
        digest="d1",
        streak=3,
    )

    assert ok


def test_the_markdown_says_the_inputs_were_behind_the_publisher(tmp_path):
    """`summary.md` is what a person reads before approving an execute."""
    build = _behind_build(superseded={"persons": {"built": OLD, "offered": NEW}})
    _report(tmp_path, Diff([E("create")]), build_info=build)

    body = (tmp_path / "run" / SUMMARY_MD).read_text()

    assert "behind usa-wa" in body and NEW in body and "streak" in body


# --- unapplied entries (#656) -------------------------------------------------


def _at(run_id, day, *, actionable=1, mode="dry", verdict="blocked", phase="rows"):
    """A ledger line started on 2026-10-``day`` with ``actionable`` pending entries."""
    line = _line(run_id, mode=mode, verdict=verdict)
    line["started_at"] = f"2026-10-{day:02d}T09:30:00.000000Z"
    line["phase"] = phase
    line["counts"] = {"noop": 25000, "create": 0, "update": actionable}
    return line


def test_a_ledger_whose_last_run_has_nothing_to_write_has_nothing_pending():
    assert pending_since([_at("r1", 1), _at("r2", 2, actionable=0, verdict="clean")]) is None
    assert pending_since([]) is None


def test_entries_are_pending_from_the_first_run_after_the_last_catch_up():
    """#656: 10-04 → 10-08 was a clean streak no one executed; the alert has to
    measure from when the entries appeared, not from when a run was last blocked."""
    ledger = [
        _at("r1", 1, actionable=0, verdict="clean"),
        _at("r2", 4, verdict="clean"),
        _at("r3", 9),
        _at("r4", 13),
    ]

    assert pending_since(ledger) == "2026-10-04T09:30:00.000000Z"


def test_a_clean_rows_execute_is_a_catch_up():
    """It re-diffed to nothing in its own transaction before it committed."""
    ledger = [
        _at("r1", 1),
        _at("r2", 2, mode="execute", verdict="clean"),
        _at("r3", 3),
    ]

    assert pending_since(ledger) == "2026-10-03T09:30:00.000000Z"


def test_an_execute_that_wrote_nothing_it_was_waiting_on_is_not_a_catch_up():
    """A rolled-back or refused execute landed nothing; a merge phase folds the
    merges and leaves every row entry for the next diff."""
    ledger = [
        _at("r1", 1),
        _at("r2", 2, mode="execute", verdict="rolled_back"),
        _at("r3", 3, mode="refused"),
        _at("r4", 4, mode="execute", verdict="clean", phase="merge"),
        _at("r5", 5),
    ]

    assert pending_since(ledger) == "2026-10-01T09:30:00.000000Z"


def test_a_ledger_that_never_caught_up_is_pending_from_its_first_line():
    assert pending_since([_at("r1", 1), _at("r2", 2)]) == "2026-10-01T09:30:00.000000Z"


def test_a_line_from_before_the_phase_key_executed_rows():
    """Pre-#514 lines carry `phase: null`; every execute then was a rows execute."""
    ledger = [_at("r1", 1), _at("r2", 2, mode="execute", verdict="clean", phase=None), _at("r3", 3)]

    assert pending_since(ledger) == "2026-10-03T09:30:00.000000Z"


# --- #998: re-keys ----------------------------------------------------------------

SPANS = "desired_role_assignments"


def _rekey(old="S1", new="S9", pm_id="01RA1"):
    return E("rekey", old, table=SPANS, pm_id=pm_id, changes={"producer_id": (old, new)})


def test_a_rekey_is_gated_like_an_archive():
    """It rewrites identity, the key the next build joins on: nothing re-keys by default."""
    verdict = verdict_for(Diff([_rekey()]), Thresholds())

    assert verdict.verdict == "blocked"
    assert verdict.exceeded == {"rekeys": (1, 0)}
    assert verdict_for(Diff([_rekey()]), Thresholds(rekeys=1)).verdict == "clean"


def test_a_merge_phase_defers_its_rekeys():
    """#514: merges are written alone; the next diff, against the merged state, decides
    the re-keys again — a merge can change the person a span's tuple names."""
    merge = E("merge", "01P9", effects={"primitive": "person", "preview": {}})

    verdict = verdict_for(Diff([merge, _rekey()]), Thresholds(merges=1))

    assert (verdict.phase, verdict.verdict) == ("merge", "clean")
    assert verdict.deferred == {"rekeys": 1}


# Pinned before #998 landed: a diff with no archive has no re-key, so its digest —
# what the streak compares — is what it was. The empty diff's is the 12-09 confirming
# dry run's (`2026-12-09T142445Z`, all noop).
NOOP_DIGEST = "4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945"
UPDATES_DIGEST = "2435600b760709c14d5e8b8e3e39f8fac204487372d8eb7e37148a7de2723784"


def test_a_diff_with_no_rekey_hashes_as_it_did_before_rekeys_existed():
    dates = "desired_role_assignment_dates"
    diff = Diff(
        [
            Entry(
                f"{dates}:S1",
                dates,
                "update",
                "S1",
                "01RA1",
                changes={"end_date": (date(2025, 1, 13), None)},
            ),
            Entry(f"{SPANS}:S1", SPANS, "noop", "S1", "01RA1"),
            Entry(
                f"{SPANS}:S2",
                SPANS,
                "create",
                "S2",
                None,
                changes={"person_id": (None, "01MQ"), "start_date": (None, date(2027, 1, 11))},
            ),
        ]
    )

    assert diff_digest(Diff([E("noop")])) == NOOP_DIGEST
    assert diff_digest(diff) == UPDATES_DIGEST


def test_a_rekeys_target_enters_the_digest():
    assert diff_digest(Diff([_rekey(new="S9")])) != diff_digest(Diff([_rekey(new="S8")]))


def test_the_summary_lists_each_rekey_and_each_archive_that_was_not_one(tmp_path):
    diff = Diff(
        [
            _rekey("S1", "S9", "01RA1"),
            E(
                "archive",
                "S2",
                table=SPANS,
                pm_id="01RA2",
                effects={"superseded_by": ["S7"], "rekey_refused": "many_to_one"},
            ),
        ]
    )

    summary = _report(tmp_path, diff, verdict=verdict_for(diff, Thresholds(rekeys=1, archives=1)))

    assert summary["rekeys"] == [
        {"entry_id": f"{SPANS}:S1", "pm_id": "01RA1", "old": "S1", "new": "S9"}
    ]
    assert summary["rekey_refused"] == [
        {"entry_id": f"{SPANS}:S2", "pm_id": "01RA2", "producer_id": "S2", "why": "many_to_one"}
    ]
    md = (tmp_path / "run" / SUMMARY_MD).read_text()
    assert "**Re-keys:**" in md
    assert "- `01RA1`: S1 → S9" in md
    assert "**Not re-keyed:**" in md
    assert "- `01RA2` (S2): many_to_one" in md
    assert "| restore | rekey |" in md  # the per-table column


def test_a_dry_runs_ledger_line_counts_rekeys():
    diff = Diff([_rekey()])
    verdict = verdict_for(diff, Thresholds())
    line = ledger_line(
        {
            "run_id": "r",
            "started_at": "t",
            "mode": "dry",
            "verdict": verdict.verdict,
            "phase": verdict.phase,
            "digest": diff_digest(diff),
            "counts": diff.counts,
            "exceeded": {},
            "build_info": None,
        }
    )

    assert line["counts"]["rekey"] == 1
    assert pending_since([line]) == "t"
