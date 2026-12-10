"""The operator entry point for the applier (#499 step 7).

Dry run by default under the house rules (#402/#399): the target is echoed,
`--execute` is a flag, and a dry run writes the artifact and a ledger line
and exits 0 for clean *and* blocked (seventeen pending creates must not fail
the timer every night), 3 for stale. `--execute` refuses (exit 1) without a
clean streak carrying this run's digest, applies in one verified transaction
when it has one, and records a rolled-back execute so the streak restarts.
"""

import itertools
import json
from datetime import UTC, datetime, timedelta

import asyncpg
import pytest

pytest.importorskip("duckdb")

from scripts import apply_desired_state as cli  # noqa: E402
from src.core.ingestion.applier import ApplierError  # noqa: E402
from src.core.ingestion.applier_report import LEDGER, append_ledger, read_ledger  # noqa: E402
from src.core.ingestion.crosswalk import PRODUCER_SOURCE  # noqa: E402
from src.core.ingestion.mapping import load_manifest  # noqa: E402
from tests.core.ingestion.applier_fakes import FakeConn, FakeLiveStore, write_desired  # noqa: E402

P1, P3 = "01P1", "01P3"
PM1 = "01M1"
MANIFEST = load_manifest()


def xw(producer_id, pm_id, resolution="live"):
    return {
        "source": PRODUCER_SOURCE,
        "kind": "person",
        "producer_id": producer_id,
        "pm_id": pm_id,
        "resolution": resolution,
    }


def _clock():
    start = datetime(2026, 9, 11, 9, 30, tzinfo=UTC)
    ticks = itertools.count()
    return lambda: start + timedelta(minutes=next(ticks))


@pytest.fixture
def world(tmp_path):
    desired = tmp_path / "desired"
    desired.mkdir()
    (desired / "BUILD.json").write_text(json.dumps({"datasets": {"persons": "v1"}}))
    return {"desired": desired, "out": tmp_path / "applier", "now": _clock()}


def _store(*, crosswalk=(), people=()):
    store = FakeLiveStore(crosswalk=crosswalk, tables={"people": list(people), "person_names": []})
    return lambda conn: store


async def _run(world, store, *, execute=False, conn=None, **kw):
    return await cli.run(
        conn or FakeConn(),
        desired=world["desired"],
        out=world["out"],
        execute=execute,
        store_factory=store,
        now=world["now"],
        **kw,
    )


def _summaries(world):
    return sorted(p for p in world["out"].glob("*/summary.json"))


# --- dry runs -------------------------------------------------------------------


async def test_a_clean_dry_run_writes_the_artifact_and_a_ledger_line_and_exits_zero(world):
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])

    code = await _run(world, store)

    assert code == 0
    summary = json.loads(_summaries(world)[0].read_text())
    assert summary["verdict"] == "clean" and summary["mode"] == "dry"
    assert summary["run_id"] == "2026-09-11T093000Z"
    assert summary["build_info"] == {"datasets": {"persons": "v1"}}
    ledger = read_ledger(world["out"] / LEDGER)
    assert [ln["mode"] for ln in ledger] == ["dry"] and ledger[0]["verdict"] == "clean"


async def test_a_blocked_dry_run_still_exits_zero(world):
    write_desired(world["desired"], desired_people=[{"pm_id": None, "producer_id": P3}])

    code = await _run(world, _store())

    assert code == 0
    assert json.loads(_summaries(world)[0].read_text())["verdict"] == "blocked"


async def test_a_stale_dry_run_exits_three(world):
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, "01M9", "merged")])

    code = await _run(world, store)

    assert code == 3
    assert json.loads(_summaries(world)[0].read_text())["verdict"] == "stale"


async def test_overrides_reach_the_thresholds(world):
    write_desired(world["desired"], desired_people=[{"pm_id": None, "producer_id": P3}])

    code = await _run(world, _store(), thresholds=cli.thresholds_with(allow_creates=1))

    assert code == 0
    assert json.loads(_summaries(world)[0].read_text())["verdict"] == "clean"


# --- execute ---------------------------------------------------------------------


async def test_execute_refuses_without_a_streak_and_opens_no_transaction(world):
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])
    conn = FakeConn()

    code = await _run(world, store, execute=True, conn=conn)

    assert code == 1
    assert conn.events == []
    assert [ln["mode"] for ln in read_ledger(world["out"] / LEDGER)] == ["refused"]


async def test_three_refused_attempts_do_not_build_the_streak_they_wait_on(world):
    """CR 3: a refusal was recorded as a clean dry run, so the operator's own attempts
    were the streak — three `--execute` invocations seconds apart wrote on the third.
    A refusal is its own mode now, and `may_execute` already refuses any line that is
    not a dry run, so only the nightly timer's dry runs build the gate."""
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])
    conns = [FakeConn() for _ in range(3)]

    codes = [await _run(world, store, execute=True, conn=c) for c in conns]

    assert codes == [1, 1, 1]
    assert all(c.events == [] for c in conns)
    assert [ln["mode"] for ln in read_ledger(world["out"] / LEDGER)] == ["refused"] * 3


async def test_execute_refuses_a_blocked_run_even_after_a_streak(world):
    write_desired(world["desired"], desired_people=[{"pm_id": None, "producer_id": P3}])
    store = _store()
    for _ in range(3):
        await _run(world, store, thresholds=cli.thresholds_with(allow_creates=1))
    conn = FakeConn()

    code = await _run(world, store, execute=True, conn=conn)

    assert code == 1 and conn.events == []


async def test_execute_applies_after_a_clean_streak_with_one_digest(world):
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])
    for _ in range(3):
        assert await _run(world, store) == 0
    conn = FakeConn()

    code = await _run(world, store, execute=True, conn=conn)

    assert code == 0
    assert conn.events == ["begin", "commit"]
    last = read_ledger(world["out"] / LEDGER)[-1]
    assert last["mode"] == "execute" and last["verdict"] == "clean"


async def test_a_shorter_streak_flag_is_honoured(world):
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])
    await _run(world, store)

    assert await _run(world, store, execute=True, streak=1) == 0


async def test_a_rolled_back_execute_is_recorded_and_breaks_the_streak(world):
    """The fake connection executes nothing, so a write that should have landed has not:
    the in-transaction re-diff still wants it, and the run rolls back."""
    write_desired(
        world["desired"],
        desired_people=[{"pm_id": PM1, "producer_id": P1}],
        desired_person_names=[
            {"pm_id": PM1, "producer_id": P1, "name": "New Name", "name_type": "legal"}
        ],
    )
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])
    for _ in range(3):
        assert await _run(world, store) == 0
    conn = FakeConn()

    code = await _run(world, store, execute=True, conn=conn)

    assert code == 1
    assert conn.events == ["begin", "rollback"]
    last = read_ledger(world["out"] / LEDGER)[-1]
    assert last["mode"] == "execute" and last["verdict"] == "rolled_back"
    ok, why = cli.may_execute(read_ledger(world["out"] / LEDGER), digest=last["digest"], streak=3)
    assert not ok and "execute" in why


async def test_a_database_error_during_execute_is_recorded_as_rolled_back(world, monkeypatch):
    """A trigger (the org-cycle guard) raises inside the transaction: nothing lands, the
    ledger says rolled_back, the exit code says refused — never a traceback."""
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])
    for _ in range(3):
        assert await _run(world, store) == 0

    async def boom(*a, **kw):
        raise asyncpg.PostgresError("org hierarchy cycle detected")

    monkeypatch.setattr(cli, "apply_diff", boom)

    code = await _run(world, store, execute=True)

    assert code == 1
    assert read_ledger(world["out"] / LEDGER)[-1]["verdict"] == "rolled_back"


# --- main ------------------------------------------------------------------------


def test_main_wires_the_flags_and_the_dsn(monkeypatch, tmp_path):
    seen = {}

    async def fake_run_against(dsn, **kw):
        seen.update(kw, dsn=dsn)
        return 0

    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@db.example/pm")
    monkeypatch.setattr(cli, "_run_against", fake_run_against)

    code = cli.main(
        [
            "--desired",
            str(tmp_path / "d"),
            "--out",
            str(tmp_path / "o"),
            "--allow-creates",
            "4",
            "--max-updates",
            "50",
            "--allow-merges",
            "1",
            "--streak",
            "2",
            "--execute",
        ]
    )

    assert code == 0
    assert seen["dsn"] == "postgres://u:p@db.example/pm"
    assert seen["execute"] is True and seen["streak"] == 2
    assert seen["thresholds"].creates == 4 and seen["thresholds"].updates == 50
    assert seen["thresholds"].merges == 1
    assert seen["desired"] == tmp_path / "d" and seen["out"] == tmp_path / "o"


def test_main_wires_the_archive_and_restore_allowances(monkeypatch):
    """#527: the first archiving run is #501's, sized from its dry run — not a raised default."""
    seen = {}

    async def fake_run_against(dsn, **kw):
        seen.update(kw)
        return 0

    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@db.example/pm")
    monkeypatch.setattr(cli, "_run_against", fake_run_against)

    assert cli.main(["--allow-archives", "384", "--allow-restores", "2"]) == 0
    assert (seen["thresholds"].archives, seen["thresholds"].restores) == (384, 2)
    assert seen["thresholds"].creates == MANIFEST.thresholds.creates


def test_main_wires_the_rekey_allowance(monkeypatch):
    """#998: a re-key rewrites identity, so a run allows it by count, like an archive."""
    seen = {}

    async def fake_run_against(dsn, **kw):
        seen.update(kw)
        return 0

    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@db.example/pm")
    monkeypatch.setattr(cli, "_run_against", fake_run_against)

    assert cli.main(["--allow-rekeys", "68"]) == 0
    assert seen["thresholds"].rekeys == 68
    assert seen["thresholds"].archives == MANIFEST.thresholds.archives


def test_main_defaults_to_a_dry_run_with_the_manifests_thresholds(monkeypatch):
    seen = {}

    async def fake_run_against(dsn, **kw):
        seen.update(kw)
        return 0

    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@db.example/pm")
    monkeypatch.setattr(cli, "_run_against", fake_run_against)

    assert cli.main([]) == 0
    assert seen["execute"] is False
    assert seen["thresholds"] == MANIFEST.thresholds and seen["streak"] == MANIFEST.streak


def test_main_reports_an_applier_error_as_a_sentence_and_exits_three(monkeypatch, capsys):
    async def failing(dsn, **kw):
        raise ApplierError("desired state has no desired_people.parquet under /x")

    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@db.example/pm")
    monkeypatch.setattr(cli, "_run_against", failing)

    code = cli.main(["--desired", "/x"])

    out = capsys.readouterr().out
    assert code == 3
    assert "desired_people" in out and "Traceback" not in out


def test_the_applier_scopes_by_the_crosswalk_source():
    """The first production dry run matched zero crosswalk rows: the seed wrote `usa_wa`,
    the applier asked for `usa-wa`. One constant now, and this pins it (the seed
    itself retired in #502; the rows it wrote carry the same value)."""
    assert cli.SOURCE == PRODUCER_SOURCE == "usa_wa"


@pytest.mark.parametrize(
    "flag",
    [
        ["--streak", "0"],
        ["--streak", "-1"],
        ["--allow-creates", "-1"],
        ["--max-updates", "-1"],
        ["--allow-merges", "-1"],
        ["--allow-archives", "-1"],
        ["--allow-restores", "-1"],
        ["--allow-rekeys", "-1"],
    ],
    ids=[
        "zero streak",
        "negative streak",
        "negative creates",
        "negative updates",
        "negative merges",
        "negative archives",
        "negative restores",
        "negative rekeys",
    ],
)
def test_a_count_flag_that_could_only_weaken_the_gate_is_a_usage_error(flag, monkeypatch):
    """CR 2: `--streak 0` opened the gate on an empty ledger — `[-0:]` is the whole
    ledger and `len(recent) < 0` is never true — and a negative threshold blocks a
    run with nothing to block. Neither is a thing an operator can mean."""

    async def never(dsn, **kw):
        raise AssertionError("connected despite a bad flag")

    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@db.example/pm")
    monkeypatch.setattr(cli, "_run_against", never)

    with pytest.raises(SystemExit) as exc:
        cli.main([*flag, "--execute"])

    assert exc.value.code == 2


def test_a_bad_count_flag_says_what_it_wanted(monkeypatch, capsys):
    """CR 16: argparse builds its message from `type.__name__`, and the closure was
    called `parse` — "invalid parse value: 'abc'" told the operator nothing."""
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@db.example/pm")

    with pytest.raises(SystemExit):
        cli.main(["--streak", "abc"])

    assert "invalid count value: 'abc'" in capsys.readouterr().err


# --- a chain built on a producer behind its clock (#551) -------------------------


async def test_an_execute_is_refused_after_a_streak_built_while_the_producer_was_stale(world):
    """#551's third acceptance, through the entry point: three clean dry runs with
    one digest, and the gate still says no because the inputs were of unknown
    currency. Nothing else in the run distinguishes them."""
    (world["desired"] / "BUILD.json").write_text(
        json.dumps({"datasets": {"persons": "v1"}, "producer": {"stale": True}})
    )
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])
    for _ in range(3):
        assert await _run(world, store) == 0
    conn = FakeConn()

    code = await _run(world, store, execute=True, conn=conn)

    assert code == 1
    assert conn.events == []


async def test_the_same_streak_on_a_fresh_producer_opens_the_gate(world):
    """The control: only the heartbeat differs between this and the run above."""
    (world["desired"] / "BUILD.json").write_text(
        json.dumps({"datasets": {"persons": "v1"}, "producer": {"stale": False}})
    )
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])
    for _ in range(3):
        assert await _run(world, store) == 0

    assert await _run(world, store, execute=True, conn=FakeConn()) == 0


async def test_a_run_on_a_stale_producer_says_so_in_the_journal(world, caplog):
    """The dry run itself is where an operator meets it, a night before the gate."""
    (world["desired"] / "BUILD.json").write_text(
        json.dumps({"datasets": {"persons": "v1"}, "producer": {"stale": True}})
    )
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])

    with caplog.at_level("WARNING", logger="scripts.apply_desired_state"):
        await _run(world, store)

    assert any("heartbeat" in r.getMessage() for r in caplog.records)


async def test_a_fresh_streak_does_not_open_an_execute_built_on_a_stale_producer(world):
    """CR 9: the ledger holds the runs *before* this one, so the gate never asked
    this of the run it was authorising. A frozen input leaves the digest
    unchanged — which is the evidence the streak is made of — so three fresh dry
    runs opened an execute against inputs nobody had been able to refresh, while
    that run logged that it did not count towards the streak."""
    build_info = {"datasets": {"persons": "v1"}, "producer": {"stale": False}}
    (world["desired"] / "BUILD.json").write_text(json.dumps(build_info))
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])
    for _ in range(3):
        assert await _run(world, store) == 0
    # The producer falls behind; the desired state is byte-for-byte the same.
    (world["desired"] / "BUILD.json").write_text(
        json.dumps({**build_info, "producer": {"stale": True}})
    )
    conn = FakeConn()

    code = await _run(world, store, execute=True, conn=conn)

    assert code == 1
    assert conn.events == []
    assert read_ledger(world["out"] / LEDGER)[-1]["mode"] == "refused"


# --- a chain built on inputs usa-wa had moved on from (#535) ------------------------

CURRENT = {"pulled_at": "2026-09-11T09:01:00.000000Z", "pull_overdue": False, "superseded": {}}
BEHIND = {**CURRENT, "superseded": {"persons": {"built": "v1", "offered": "v2"}}}


def _build(world, currency):
    (world["desired"] / "BUILD.json").write_text(
        json.dumps({"datasets": {"persons": "v1"}, "currency": currency})
    )


async def test_an_execute_is_refused_after_a_streak_built_on_inputs_behind_the_publisher(world):
    """#535's third acceptance, through the entry point: a fresh heartbeat, three
    clean dry runs with one digest, and a version the pin refused underneath them."""
    _build(world, BEHIND)
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])
    for _ in range(3):
        assert await _run(world, store) == 0
    conn = FakeConn()

    code = await _run(world, store, execute=True, conn=conn)

    assert code == 1
    assert conn.events == []


async def test_the_same_streak_on_current_inputs_opens_the_gate(world):
    """The control: only the currency differs between this and the run above."""
    _build(world, CURRENT)
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])
    for _ in range(3):
        assert await _run(world, store) == 0

    assert await _run(world, store, execute=True, conn=FakeConn()) == 0


async def test_a_run_on_inputs_behind_the_publisher_names_them_in_the_journal(world, caplog):
    _build(world, BEHIND)
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])

    with caplog.at_level("WARNING", logger="scripts.apply_desired_state"):
        await _run(world, store)

    assert any("persons built from v1, usa-wa offers v2" in r.getMessage() for r in caplog.records)


async def test_a_current_streak_does_not_open_an_execute_built_on_inputs_behind(world):
    """CR 9 of #551, for #535: the ledger holds only the runs before this one, so
    the execute's own inputs are asked of it directly."""
    _build(world, CURRENT)
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])
    for _ in range(3):
        assert await _run(world, store) == 0
    # The publisher mints; the pin refuses it; the desired state is byte-for-byte the same.
    _build(world, BEHIND)
    conn = FakeConn()

    code = await _run(world, store, execute=True, conn=conn)

    assert code == 1
    assert conn.events == []
    assert read_ledger(world["out"] / LEDGER)[-1]["mode"] == "refused"


async def test_a_refused_execute_names_every_reason_not_only_the_last(world, caplog):
    """CR 3: each check overwrote the last one's reason, so an operator fixed the
    one named, re-ran, and only then met the next — a round trip per hidden reason."""
    _build(world, BEHIND)
    write_desired(world["desired"], desired_people=[{"pm_id": None, "producer_id": P3}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])

    with caplog.at_level("ERROR", logger="scripts.apply_desired_state"):
        code = await _run(world, store, execute=True, conn=FakeConn())

    assert code == 1
    line = next(r.getMessage() for r in caplog.records if "execute refused" in r.getMessage())
    assert "dry runs recorded" in line
    assert "this run is blocked" in line
    assert "behind usa-wa" in line


# --- unapplied entries (#656) -------------------------------------------------


def _pending_from(world, moment):
    """A ledger whose entries have waited, unapplied, since ``moment``."""
    append_ledger(
        world["out"] / LEDGER,
        {
            "run_id": "earlier",
            "started_at": moment.strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "mode": "dry",
            "verdict": "clean",
            "phase": "rows",
            "digest": "d0",
            "counts": {"noop": 1, "update": 40},
        },
    )


async def test_a_dry_run_whose_entries_wait_past_the_grace_exits_four(world, caplog):
    """#656: 10-04's clean streak sat unexecuted, then blocked, for ten days, and
    every night exited 0 — a person heard of it only by reading the ledger."""
    _pending_from(world, datetime(2026, 9, 7, 9, 30, tzinfo=UTC))
    write_desired(world["desired"], desired_people=[{"pm_id": None, "producer_id": P3}])

    with caplog.at_level("WARNING", logger="scripts.apply_desired_state"):
        code = await _run(world, _store())

    assert code == cli.EXIT_UNAPPLIED == 4
    assert any("2026-09-07T09:30:00" in r.getMessage() for r in caplog.records)


async def test_a_clean_streak_nobody_executed_alerts_too(world):
    _pending_from(world, datetime(2026, 9, 7, 9, 30, tzinfo=UTC))
    write_desired(world["desired"], desired_people=[{"pm_id": None, "producer_id": P3}])

    code = await _run(world, _store(), thresholds=cli.thresholds_with(allow_creates=1))

    assert code == 4
    assert read_ledger(world["out"] / LEDGER)[-1]["verdict"] == "clean"


async def test_entries_inside_the_grace_still_exit_zero(world):
    _pending_from(world, datetime(2026, 9, 9, 9, 30, tzinfo=UTC))
    write_desired(world["desired"], desired_people=[{"pm_id": None, "producer_id": P3}])

    assert await _run(world, _store()) == 0


async def test_a_run_with_nothing_to_write_ends_the_wait(world):
    _pending_from(world, datetime(2026, 9, 1, 9, 30, tzinfo=UTC))
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])
    store = _store(crosswalk=[xw(P1, PM1)], people=[{"id": PM1, "archived_at": None}])

    assert await _run(world, store) == 0


async def test_stale_outranks_unapplied(world):
    _pending_from(world, datetime(2026, 9, 1, 9, 30, tzinfo=UTC))
    write_desired(world["desired"], desired_people=[{"pm_id": PM1, "producer_id": P1}])

    assert await _run(world, _store(crosswalk=[xw(P1, "01M9", "merged")])) == 3


async def test_an_execute_is_never_answered_with_the_unapplied_code(world):
    """The person running it is the alert's audience; a refusal says why itself."""
    _pending_from(world, datetime(2026, 9, 1, 9, 30, tzinfo=UTC))
    write_desired(world["desired"], desired_people=[{"pm_id": None, "producer_id": P3}])

    assert await _run(world, _store(), execute=True, conn=FakeConn()) == 1
