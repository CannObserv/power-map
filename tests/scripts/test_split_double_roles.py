"""Tests for scripts/split_double_roles.py (#876 design D7).

``--worksheet`` writes every eligible, untyped, undecided role whose title the
detector matches, with its proposed parts and types. The operator edits it:
fixes parts and types, sets ``decision`` to ``split`` or ``skip`` (not now; it
writes nothing), adds rows for roles the detector missed. ``--decisions``
validates and prints the plan; ``--execute`` applies it, one role per
transaction, past each refusal. The DB-backed tests need TEST_DATABASE_URL.
"""

import pytest
import pytest_asyncio

from scripts import split_double_roles as sdr
from src.core import classification as cls
from src.core import role_classification as rc
from src.core import role_split as rs
from src.core.db import generate_id

# --- decisions file: pure ---------------------------------------------------


def _row(**kw):
    return {
        "role_id": "R1",
        "org_id": "",
        "org": "",
        "title": "",
        "parts": "Founder|CEO",
        "types": "org_founder|org_officer",
        "decision": "split",
    } | kw


def test_a_split_row_becomes_a_decision():
    decisions, skipped, errors = sdr.parse_decisions([_row()])
    assert decisions == [
        sdr.Decision(
            2, "R1", [rs.Part("Founder", "org_founder"), rs.Part("CEO", "org_officer")], ""
        )
    ]
    assert (skipped, errors) == (0, [])


def test_a_blank_type_leaves_the_part_for_jev():
    [d], _, _ = sdr.parse_decisions([_row(types="org_founder|")])
    assert d.parts[1] == rs.Part("CEO", None)


@pytest.mark.parametrize("decision", ["skip", "", "  SKIP "])
def test_skip_or_blank_is_not_now(decision):
    assert sdr.parse_decisions([_row(decision=decision)]) == ([], 1, [])


@pytest.mark.parametrize(
    ("row", "needle"),
    [
        (_row(types="org_founder"), "2 parts but 1 types"),
        (_row(decision="maybe"), "decision must be split or skip"),
        (_row(role_id=" "), "no role_id"),
        (_row(), "R1 is on line 2 too"),  # CR 4: one decision per role
    ],
)
def test_a_bad_row_is_an_error_naming_its_line(row, needle):
    decisions, _, errors = sdr.parse_decisions([_row(), row])
    assert len(decisions) == 1
    [(line, message)] = errors
    assert line == 3 and needle in message


def test_the_worksheet_row_proposes_parts_and_types():
    row = sdr.worksheet_row(
        {"role_id": "R1", "org_id": "O1", "org_name": "Acme", "title": "President & CEO"}
    )
    assert row == {
        "role_id": "R1",
        "org_id": "O1",
        "org": "Acme",
        "title": "President & CEO",
        "parts": "President|CEO",
        "types": "org_board_member|org_officer",
        "decision": "",
    }


def test_the_csv_round_trips(tmp_path):
    path = tmp_path / "w.csv"
    rows = [_row(title="Founder & CEO", org="A, Inc.")]
    sdr.write_csv(path, rows)
    assert sdr.read_csv(path) == rows


def test_the_worksheet_never_overwrites_and_makes_its_folder(tmp_path):
    """CR 5: a reviewed worksheet is the operator's work; the first run has no folder."""
    fresh = tmp_path / "split-876" / "worksheet.csv"
    assert sdr.worksheet_path_problem(fresh) is None
    assert fresh.parent.is_dir()
    fresh.write_text("reviewed")
    assert "already exists" in sdr.worksheet_path_problem(fresh)
    assert fresh.read_text() == "reviewed"


# --- DB-backed -----------------------------------------------------------


@pytest_asyncio.fixture(loop_scope="session")
async def db(db_pool):
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


async def _org(db) -> str:
    oid = generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
    await cls.record_decision(db, org_id=oid, action="set", kind="business")
    return oid


async def _role(db, org_id, title) -> str:
    rid = generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, $3)", rid, org_id, title
    )
    return rid


async def _user(db) -> str:
    uid = generate_id()
    await db.execute("INSERT INTO app_users (id, email) VALUES ($1,$2)", uid, f"{uid}@test.com")
    return uid


@pytest.mark.integration
async def test_the_worksheet_lists_undecided_untyped_doubles_only(db):
    org = await _org(db)
    double = await _role(db, org, "Founder & CEO")
    single = await _role(db, org, "Owner")
    decided = await _role(db, org, "Owner/CEO")
    await rc.record_role_decision(db, role_id=decided, action="dismiss")
    ids = {r["role_id"] for r in await sdr.worksheet(db)}
    assert double in ids and single not in ids and decided not in ids


@pytest.mark.integration
async def test_a_dry_run_writes_nothing_and_execute_splits_past_a_refusal(db):
    org = await _org(db)
    good = await _role(db, org, "Founder & CEO")
    missed = await _role(db, org, "Deputy Director and Associate Lobbyist")
    bad = await _role(db, org, "Owner/President")
    rows = [
        _row(role_id=good),
        # a row the operator added for a role the detector missed
        _row(
            role_id=missed,
            parts="Deputy Director|Associate Lobbyist",
            types="org_officer|org_lobbyist",
        ),
        _row(role_id=bad, parts="Owner", types="org_owner"),
    ]
    decisions, _, errors = sdr.parse_decisions(rows)
    assert errors == []

    dry = await sdr.run_decisions(db, decisions, execute=False, user_id=None)
    assert [p.role_id for p in dry.planned] == [good, missed]
    assert [rid for rid, _ in dry.refused] == [bad]
    assert await db.fetchval("SELECT title FROM roles WHERE id=$1", good) == "Founder & CEO"

    done = await sdr.run_decisions(db, decisions, execute=True, user_id=await _user(db))
    assert len(done.results) == 2 and [rid for rid, _ in done.refused] == [bad]
    assert await db.fetchval("SELECT title FROM roles WHERE id=$1", good) == "Founder"
    assert await db.fetchval("SELECT title FROM roles WHERE id=$1", missed) == "Deputy Director"
    lines = "\n".join(sdr.report_lines(done, execute=True))
    assert "split: 2" in lines and "refused: 1" in lines and "new roles: 2" in lines


@pytest.mark.integration
async def test_a_second_run_refuses_a_role_already_split(db):
    """CR 4: the worksheet's title guards the role; a retried run changes nothing."""
    org = await _org(db)
    role = await _role(db, org, "Founder & CEO")
    decisions, _, _ = sdr.parse_decisions([_row(role_id=role, title="Founder & CEO")])
    user = await _user(db)
    first = await sdr.run_decisions(db, decisions, execute=True, user_id=user)
    assert len(first.results) == 1
    notes = await db.fetchval("SELECT notes FROM roles WHERE id=$1", role)
    again = await sdr.run_decisions(db, decisions, execute=True, user_id=user)
    assert again.results == []
    [(rid, why)] = again.refused
    assert rid == role and "title changed since the worksheet" in why[0]
    assert await db.fetchval("SELECT notes FROM roles WHERE id=$1", role) == notes
