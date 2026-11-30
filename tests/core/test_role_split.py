"""Splitting a double role into single-office roles (#876 design D1–D4).

The original role is renamed to the first part whose title is free on the org
and keeps its id, assignments and everything attached. Every other part is a
new role or an existing one on the org, and each gets a copy of the original's
assignments. When every part's title is taken (a source re-sent a title already
split), the original folds: its assignments are re-pointed onto the first part's
role, copied to the rest, and the emptied role is archived. Each part's type is
a person's ``set`` decision.
"""

import datetime

import pytest
import pytest_asyncio

from src.core import classification as cls
from src.core import role_classification as rc
from src.core import role_split as rs
from src.core.db import generate_id

pytestmark = [pytest.mark.integration]

P = rs.Part


@pytest_asyncio.fixture(loop_scope="session")
async def db(db_pool):
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


async def _org(db, kind="business") -> str:
    oid = generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
    if kind:
        await cls.record_decision(db, org_id=oid, action="set", kind=kind)
    return oid


async def _role(db, org_id, title, notes=None) -> str:
    rid = generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title, notes) VALUES ($1, $2, $3, $4)",
        rid,
        org_id,
        title,
        notes,
    )
    return rid


async def _assign(db, role_id, *, person=None, start="2019-01-01", current=True) -> str:
    if person is None:
        person = generate_id()
        await db.execute("INSERT INTO people (id) VALUES ($1)", person)
    aid = generate_id()
    await db.execute(
        "INSERT INTO role_assignments (id, person_id, role_id, is_current, start_date,"
        " membership_type, notes) VALUES ($1, $2, $3, $4, $5, 'principal', 'met at expo')",
        aid,
        person,
        role_id,
        current,
        datetime.date.fromisoformat(start),
    )
    return aid


async def _user(db) -> str:
    uid = generate_id()
    await db.execute("INSERT INTO app_users (id, email) VALUES ($1,$2)", uid, f"{uid}@test.com")
    return uid


async def _role_row(db, role_id):
    return await db.fetchrow(
        "SELECT r.title, r.archived_at, r.notes, t.slug FROM roles r"
        " LEFT JOIN role_types t ON t.id = r.role_type_id WHERE r.id = $1",
        role_id,
    )


async def _holders(db, role_id):
    return await db.fetch(
        "SELECT id, person_id, start_date, is_current, end_date, membership_type, notes"
        " FROM role_assignments WHERE role_id = $1 AND archived_at IS NULL ORDER BY id",
        role_id,
    )


async def _role_by_title(db, org_id, title):
    return await db.fetchval(
        "SELECT id FROM roles WHERE organization_id=$1 AND lower(title)=lower($2)"
        " AND archived_at IS NULL",
        org_id,
        title,
    )


async def test_a_split_keeps_the_original_as_the_first_part_and_mints_the_rest(db):
    org = await _org(db)
    role = await _role(db, org, "Founder & CEO", notes="from the 2026 import")
    aid = await _assign(db, role)
    await db.execute(
        "INSERT INTO contact_methods (id, entity_type, entity_id, contact_type, value)"
        " VALUES ($1, 'role_assignment', $2, 'email', 'x@example.com')",
        generate_id(),
        aid,
    )
    await db.execute(
        "INSERT INTO citations (id, entity_type, entity_id, url) VALUES ($1,'role',$2,$3)",
        generate_id(),
        role,
        "https://example.com/about",
    )

    plan = await rs.plan_split(db, role, [P("Founder", "org_founder"), P("CEO", "org_officer")])
    assert plan.refusals == []
    assert [(p.title, p.action) for p in plan.parts] == [("Founder", "keep"), ("CEO", "new")]
    assert not plan.fold

    result = await rs.apply_split(
        db, role, [P("Founder", "org_founder"), P("CEO", "org_officer")], user_id=await _user(db)
    )
    kept = await _role_row(db, role)
    assert (kept["title"], kept["slug"], kept["archived_at"]) == ("Founder", "org_founder", None)
    assert "Split from “Founder & CEO”" in kept["notes"] and "from the 2026 import" in kept["notes"]
    ceo = await _role_by_title(db, org, "CEO")
    assert result.new_role_ids == [ceo]
    assert (await _role_row(db, ceo))["slug"] == "org_officer"
    assert role in (await _role_row(db, ceo))["notes"]

    # The original assignment stays, with its email; the copy matches it field for field.
    [orig] = await _holders(db, role)
    [copy] = await _holders(db, ceo)
    assert orig["id"] == aid and copy["id"] != aid
    for f in ("person_id", "start_date", "is_current", "end_date", "membership_type", "notes"):
        assert copy[f] == orig[f]
    assert (
        await db.fetchval(
            "SELECT count(*) FROM contact_methods WHERE entity_type='role_assignment'"
            " AND entity_id = ANY($1::text[])",
            [aid, copy["id"]],
        )
        == 1
    )
    # Role-level citations are copied to the new role.
    assert (
        await db.fetchval(
            "SELECT count(*) FROM citations WHERE entity_type='role' AND entity_id=$1", ceo
        )
        == 1
    )
    assert result.copied == 1
    # Each part's type is a person's set decision.
    assert (
        await db.fetchval(
            "SELECT count(*) FROM classification_suggestions WHERE entity_id = ANY($1::text[])"
            " AND source='manual' AND manual_action='set' AND note='split #876'",
            [role, ceo],
        )
        == 2
    )


async def test_a_taken_part_attaches_to_the_existing_role(db):
    org = await _org(db)
    existing = await _role(db, org, "founder")
    role = await _role(db, org, "Founder and President")
    person = generate_id()
    await db.execute("INSERT INTO people (id) VALUES ($1)", person)
    await _assign(db, role, person=person)
    # The same person already holds the existing role from the same start: no copy.
    await _assign(db, existing, person=person)

    parts = [P("Founder", "org_founder"), P("President", "org_board_member")]
    plan = await rs.plan_split(db, role, parts)
    assert [(p.title, p.action) for p in plan.parts] == [
        ("Founder", "attach"),
        ("President", "keep"),
    ]
    assert plan.parts[0].role_id == existing

    result = await rs.apply_split(db, role, parts, user_id=await _user(db))
    assert (await _role_row(db, role))["title"] == "President"
    assert result.copied == 0 and result.skipped_copies == 1
    assert len(await _holders(db, existing)) == 1
    # The undecided existing role takes the part's type.
    assert (await _role_row(db, existing))["slug"] == "org_founder"


async def test_a_part_whose_role_a_producer_owns_is_refused(db):
    """CR 1: never copy an assignment under a role a producer owns."""
    org = await _org(db)
    owned = await _role(db, org, "CEO")
    await db.execute(
        "INSERT INTO producer_crosswalk"
        " (id, source, kind, producer_id, exported_pm_id, pm_id, resolution)"
        " VALUES ($1, 'usa_wa', 'role', $2, $3, $3, 'live')",
        generate_id(),
        generate_id(),
        owned,
    )
    role = await _role(db, org, "Founder & CEO")
    plan = await rs.plan_split(db, role, [P("Founder", "org_founder"), P("CEO", "org_officer")])
    assert any("“CEO” on this org belongs to a producer" in r for r in plan.refusals)


async def test_an_attached_role_a_person_decided_keeps_its_type(db):
    org = await _org(db)
    existing = await _role(db, org, "CEO")
    await rc.record_role_decision(db, role_id=existing, action="set", role_type="org_staff")
    role = await _role(db, org, "Owner/CEO")
    await _assign(db, role)
    result = await rs.apply_split(
        db, role, [P("Owner", "org_owner"), P("CEO", "org_officer")], user_id=await _user(db)
    )
    assert (await _role_row(db, existing))["slug"] == "org_staff"
    assert result.types_kept == [(existing, "org_staff")]
    assert len(await _holders(db, existing)) == 1


async def test_every_part_taken_folds_the_returning_double(db):
    """Ruling A: a re-sent double title folds into the roles its split made."""
    org = await _org(db)
    founder = await _role(db, org, "Founder")
    ceo = await _role(db, org, "CEO")
    person = generate_id()
    await db.execute("INSERT INTO people (id) VALUES ($1)", person)
    await _assign(db, founder, person=person, start="2019-01-01")
    await _assign(db, ceo, person=person, start="2019-01-01")
    again = await _role(db, org, "Founder & CEO")
    returning = await _assign(db, again, person=person, start="2024-05-01")
    await db.execute(
        "INSERT INTO citations (id, entity_type, entity_id, title) VALUES ($1,'role',$2,'bio')",
        generate_id(),
        again,
    )

    parts = [P("Founder", "org_founder"), P("CEO", "org_officer")]
    plan = await rs.plan_split(db, again, parts)
    assert plan.fold and plan.refusals == []
    assert [p.action for p in plan.parts] == ["attach", "attach"]

    await rs.apply_split(db, again, parts, user_id=await _user(db))
    row = await _role_row(db, again)
    assert row["archived_at"] is not None and row["title"] == "Founder & CEO"
    assert await _holders(db, again) == []
    # Re-pointed, keeping its id, onto the first part; copied to the second.
    assert returning in [a["id"] for a in await _holders(db, founder)]
    assert len(await _holders(db, ceo)) == 2
    for rid in (founder, ceo):
        assert (
            await db.fetchval(
                "SELECT count(*) FROM citations WHERE entity_type='role' AND entity_id=$1", rid
            )
            == 1
        )


async def test_a_fold_that_would_duplicate_an_assignment_is_refused(db):
    org = await _org(db)
    founder = await _role(db, org, "Founder")
    await _role(db, org, "CEO")
    person = generate_id()
    await db.execute("INSERT INTO people (id) VALUES ($1)", person)
    await _assign(db, founder, person=person)
    again = await _role(db, org, "Founder & CEO")
    await _assign(db, again, person=person)
    plan = await rs.plan_split(db, again, [P("Founder", None), P("CEO", None)])
    assert plan.fold
    assert any("already holds" in r for r in plan.refusals)


async def test_a_part_left_untyped_stays_untyped(db):
    org = await _org(db)
    role = await _role(db, org, "Founder & Director")
    await _assign(db, role)
    await rs.apply_split(
        db, role, [P("Founder", "org_founder"), P("Director", None)], user_id=await _user(db)
    )
    director = await _role_by_title(db, org, "Director")
    assert (await _role_row(db, director))["slug"] is None


async def _refusals(db, role, parts):
    return (await rs.plan_split(db, role, parts)).refusals


@pytest.mark.parametrize(
    ("parts", "needle"),
    [
        ([P("Founder", "org_founder")], "at least two parts"),
        ([P("Founder", "org_founder"), P(" ", "org_officer")], "empty title"),
        ([P("CEO", "org_officer"), P("ceo", "org_officer")], "twice"),
        ([P("Founder", "org_founder"), P("CEO", "committee_member")], "organization role type"),
        ([P("Founder", "org_founder"), P("CEO", "org_nonsense")], "organization role type"),
    ],
)
async def test_bad_parts_are_refused(db, parts, needle):
    role = await _role(db, await _org(db), "Founder & CEO")
    assert any(needle in r for r in await _refusals(db, role, parts))


async def test_ineligible_roles_are_refused(db):
    parts = [P("Founder", "org_founder"), P("CEO", "org_officer")]
    org = await _org(db)

    archived = await _role(db, org, "Founder & CEO")
    await db.execute("UPDATE roles SET archived_at = now() WHERE id = $1", archived)
    assert any("archived" in r for r in await _refusals(db, archived, parts))

    produced = await _role(db, org, "Owner & CEO")
    await db.execute(
        "INSERT INTO producer_crosswalk"
        " (id, source, kind, producer_id, exported_pm_id, pm_id, resolution)"
        " VALUES ($1, 'usa_wa', 'role', $2, $3, $3, 'live')",
        generate_id(),
        generate_id(),
        produced,
    )
    assert any("producer" in r for r in await _refusals(db, produced, parts))

    party = await _role(db, await _org(db, kind="political_party"), "Founder & CEO")
    assert any("legislature or party" in r for r in await _refusals(db, party, parts))

    typed = await _role(db, org, "President & CEO")
    await db.execute(
        "UPDATE roles SET role_type_id = (SELECT id FROM role_types WHERE slug='committee_member')"
        " WHERE id = $1",
        typed,
    )
    assert any("committee_member" in r for r in await _refusals(db, typed, parts))

    linked = await _role(db, org, "Founder/CEO")
    a = await _assign(db, linked)
    b = await _assign(db, await _role(db, org, "Board Member"))
    await db.execute(
        "INSERT INTO role_assignment_relationships (id, from_assignment_id, to_assignment_id,"
        " rel_type_id) VALUES ($1, $2, $3,"
        " (SELECT id FROM role_assignment_relationship_types ORDER BY id LIMIT 1))",
        generate_id(),
        a,
        b,
    )
    assert any("relationship" in r for r in await _refusals(db, linked, parts))

    assert any("no such role" in r for r in await _refusals(db, generate_id(), parts))


async def test_apply_refuses_what_the_plan_refuses_and_changes_nothing(db):
    org = await _org(db)
    role = await _role(db, org, "Founder & CEO")
    await _assign(db, role)
    with pytest.raises(rs.SplitRefused) as e:
        await rs.apply_split(db, role, [P("Founder", "org_founder")], user_id=await _user(db))
    assert e.value.plan.refusals
    assert (await _role_row(db, role))["title"] == "Founder & CEO"


async def test_a_typed_role_can_be_split_and_its_types_replace_the_old(db):
    org = await _org(db)
    role = await _role(db, org, "Founder & CEO")
    await rc.record_role_decision(db, role_id=role, action="set", role_type="org_founder")
    await _assign(db, role)
    await rs.apply_split(
        db, role, [P("CEO", "org_officer"), P("Founder", "org_founder")], user_id=await _user(db)
    )
    row = await _role_row(db, role)
    assert (row["title"], row["slug"]) == ("CEO", "org_officer")


async def test_an_untyped_kept_part_clears_the_original_type(db):
    """CR 2: the renamed role never keeps a type its new title contradicts."""
    org = await _org(db)
    role = await _role(db, org, "Founder & CEO")
    await rc.record_role_decision(db, role_id=role, action="set", role_type="org_founder")
    await _assign(db, role)
    await rs.apply_split(
        db, role, [P("CEO", None), P("Founder", "org_founder")], user_id=await _user(db)
    )
    row = await _role_row(db, role)
    assert (row["title"], row["slug"]) == ("CEO", None)
    assert (
        await db.fetchval(
            "SELECT manual_action FROM classification_suggestions WHERE entity_id=$1"
            " AND source='manual' ORDER BY created_at DESC LIMIT 1",
            role,
        )
        == "clear"
    )


async def test_a_title_taken_meanwhile_refuses_instead_of_raising(db, monkeypatch):
    """CR 3: a role made on the org between the plan and the write is a refusal."""
    org = await _org(db)
    role = await _role(db, org, "Founder & CEO")
    await _assign(db, role)
    parts = [P("Founder", "org_founder"), P("CEO", "org_officer")]
    stale = await rs.plan_split(db, role, parts)
    await _role(db, org, "CEO")  # arrives after the plan

    async def _stale_plan(*_args, **_kwargs):
        return stale

    monkeypatch.setattr(rs, "plan_split", _stale_plan)
    with pytest.raises(rs.SplitRefused, match="taken meanwhile"):
        await rs.apply_split(db, role, parts, user_id=await _user(db))
    assert (await _role_row(db, role))["title"] == "Founder & CEO"
