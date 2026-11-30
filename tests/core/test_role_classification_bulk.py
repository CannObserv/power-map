"""Role-type bulk accept and review queue (#303 step 3, PR 3).

D4 per slug: a rules type is accepted only when it cleared the gold set's bar
for the rules version that wrote it, and a Jev type only at or above the
threshold on a type trusted for its model (operator, 2026-11-29, #303 comment
7251064239). A disagreement, a low or untrusted answer, a ``none``, no answer
yet, or a D3 title fix that would collide with another title on the org all go
to the review queue. Only askable roles are in scope (eligible, untyped, on an
org whose kind is settled), and a role with any manual row is a person's.
"""

import pytest
import pytest_asyncio

from src.core import classification as cls
from src.core import role_classification as rc
from src.core.classification_store import JevView
from src.core.db import generate_id

T = 0.7
TRUSTED = "jev-1.14.0"


def _jev(value, confidence=0.9, model=TRUSTED):
    return JevView(value=value, confidence=confidence, model=model)


# --- the trust sets ---------------------------------------------------------


def test_the_trust_sets_are_the_approved_ones():
    assert rc.TRUSTED_RULES_ROLE_TYPES == {
        "role-rules-3": frozenset(
            {"org_owner", "org_founder", "org_officer", "org_board_member", "org_lobbyist"}
        )
    }
    assert rc.TRUSTED_JEV_ROLE_TYPES == {
        "jev-1.14.0": frozenset(
            {
                "org_owner",
                "org_founder",
                "org_officer",
                "org_board_member",
                "org_lobbyist",
                "org_staff",
            }
        )
    }


def test_the_rules_trust_set_is_for_the_rules_that_run():
    """A new RULES_VERSION trusts nothing until its rules are scored again."""
    assert rc.RULES_VERSION in rc.TRUSTED_RULES_ROLE_TYPES
    assert rc.trusted_rules_types("role-rules-9") == frozenset()


def test_queue_reasons_are_every_reason_the_plan_can_give():
    assert rc.QUEUE_REASONS == (
        "double",
        "disagree",
        "title_collision",
        "low",
        "untrusted",
        "none",
        "unanswered",
    )


# --- bulk_outcome: pure ------------------------------------------------------


@pytest.mark.parametrize(
    ("rules", "jev", "expected"),
    [
        # a trusted rules type, unless Jev says otherwise
        ("org_owner", None, ("rules", "org_owner")),
        ("org_owner", _jev("org_owner"), ("rules", "org_owner")),
        ("org_owner", _jev("org_founder", 0.2), ("disagree", None)),
        ("org_owner", _jev("none"), ("disagree", None)),
        # an untrusted rules type waits for Jev, which must agree
        ("org_staff", None, ("unanswered", None)),
        ("org_staff", _jev("org_staff", 0.9), ("jev", "org_staff")),
        ("org_staff", _jev("org_officer", 0.9), ("disagree", None)),
        # no rule: Jev, if trusted and sure enough
        (None, _jev("org_staff", 0.7), ("jev", "org_staff")),
        ("none", _jev("org_officer"), ("jev", "org_officer")),
        (None, _jev("org_officer", 0.69), ("low", None)),
        (None, _jev("org_member", 0.99), ("untrusted", None)),
        (None, _jev("org_owner", 0.99, model="jev-9.9.9"), ("untrusted", None)),
        (None, _jev("none", 0.99), ("none", None)),
        (None, None, ("unanswered", None)),
    ],
)
def test_bulk_outcome(rules, jev, expected):
    assert rc.bulk_outcome(rules, jev, threshold=T, title="Analyst") == expected


@pytest.mark.parametrize(
    ("rules", "jev"),
    [(None, _jev("org_founder", 0.99)), ("org_owner", None), (None, None)],
)
def test_a_double_role_is_never_accepted(rules, jev):
    """#876 D6: a title naming two roles waits for a split, whatever the answers."""
    assert rc.bulk_outcome(rules, jev, threshold=T, title="Founder & CEO") == ("double", None)


# --- D3 title fixes: pure ----------------------------------------------------


@pytest.mark.parametrize(
    ("title", "fixed"),
    [
        ("Board Memeber", "Board Member"),
        ("board  memeber", "Board Member"),
        ("Principle Officer", "Principal Officer"),
        ("owner", "Owner"),
        ("lobbyist", "Lobbyist"),
        ("Co-owner", "Co-Owner"),
        ("Owner", None),
        ("Chairman", None),  # the org's own label (rule 3)
        ("Co-Founder", None),
    ],
)
def test_title_fix(title, fixed):
    assert rc.title_fix(title) == fixed


# --- DB-backed -------------------------------------------------------------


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


async def _suggest(db, role_id, source, value, confidence=None, model=None):
    await db.execute(
        "INSERT INTO classification_suggestions"
        " (id, entity_type, entity_id, field, source, value, model, confidence)"
        " VALUES ($1,'role',$2,'role_type',$3,$4,$5,$6)",
        generate_id(),
        role_id,
        source,
        value,
        model or (rc.RULES_VERSION if source == "rules" else TRUSTED),
        confidence,
    )


async def _type_and_title(db, role_id):
    return tuple(
        await db.fetchrow(
            "SELECT t.slug, r.title FROM roles r LEFT JOIN role_types t ON t.id = r.role_type_id"
            " WHERE r.id = $1",
            role_id,
        )
    )


async def _plan(db, *role_ids):
    return {
        i.role_id: i for i in await rc.plan_bulk_accept(db, threshold=T) if i.role_id in role_ids
    }


@pytest.mark.integration
async def test_the_plan_accepts_trusted_slices_and_queues_the_rest(db):
    org = await _org(db)
    owner = await _role(db, org, "Owner")
    await _suggest(db, owner, "rules", "org_owner")
    staff = await _role(db, org, "Employee")
    await _suggest(db, staff, "rules", "org_staff")
    await _suggest(db, staff, "jev", "org_staff", 0.9)
    split = await _role(db, org, "Founder")
    await _suggest(db, split, "rules", "org_founder")
    await _suggest(db, split, "jev", "org_owner", 0.95)
    waiting = await _role(db, org, "Analyst")

    plan = await _plan(db, owner, staff, split, waiting)
    assert (plan[owner].source, plan[owner].role_type) == ("rules", "org_owner")
    assert plan[owner].model == rc.RULES_VERSION
    assert (plan[staff].source, plan[staff].role_type, plan[staff].model) == (
        "jev",
        "org_staff",
        TRUSTED,
    )
    assert plan[split].reason == "disagree"
    assert plan[waiting].reason == "unanswered"


@pytest.mark.integration
async def test_only_askable_untouched_roles_are_planned(db):
    unsettled = await _role(db, await _org(db, kind=None), "Owner")
    org = await _org(db)
    typed = await _role(db, org, "Co-Owner")
    await db.execute(
        "UPDATE roles SET role_type_id = (SELECT id FROM role_types WHERE slug='org_owner')"
        " WHERE id=$1",
        typed,
    )
    cleared = await _role(db, org, "Founder")
    await rc.record_role_decision(db, role_id=cleared, action="clear")
    for rid in (unsettled, typed, cleared):
        await _suggest(db, rid, "rules", "org_owner")
    assert await _plan(db, unsettled, typed, cleared) == {}


@pytest.mark.integration
async def test_a_title_fix_rides_on_the_acceptance_and_a_collision_queues_the_row(db):
    org = await _org(db)
    typo = await _role(db, org, "Board Memeber")
    await _suggest(db, typo, "rules", "org_board_member")
    lower = await _role(db, org, "owner")
    await _suggest(db, lower, "rules", "org_owner")
    other = await _org(db)
    await _role(db, other, "Board Member")
    clash = await _role(db, other, "Board Memeber")
    await _suggest(db, clash, "rules", "org_board_member")

    plan = await _plan(db, typo, lower, clash)
    assert plan[typo].new_title == "Board Member"
    assert plan[lower].new_title == "Owner"
    assert (plan[clash].reason, plan[clash].source) == ("title_collision", None)

    user = await _user(db)
    result = await rc.apply_bulk_accept(db, list(plan.values()), user_id=user)
    assert result.accepted == {("rules", "org_board_member"): 1, ("rules", "org_owner"): 1}
    assert result.retitled == 2
    assert await _type_and_title(db, typo) == ("org_board_member", "Board Member")
    assert await _type_and_title(db, lower) == ("org_owner", "Owner")
    assert await _type_and_title(db, clash) == (None, "Board Memeber")


@pytest.mark.integration
async def test_apply_records_the_operator_accept_and_skips_a_role_touched_since(db):
    org = await _org(db)
    role = await _role(db, org, "CEO")
    await _suggest(db, role, "rules", "org_officer")
    late = await _role(db, org, "Owner")
    await _suggest(db, late, "rules", "org_owner")
    plan = await _plan(db, role, late)
    await rc.record_role_decision(db, role_id=late, action="dismiss")

    user = await _user(db)
    result = await rc.apply_bulk_accept(db, list(plan.values()), user_id=user)
    assert result.accepted == {("rules", "org_officer"): 1}
    assert [rid for rid, _ in result.skipped] == [late]
    row = await db.fetchrow(
        "SELECT manual_action, accepted_source, value, note, created_by"
        " FROM classification_suggestions"
        " WHERE entity_id=$1 AND source='manual' ORDER BY created_at DESC LIMIT 1",
        role,
    )
    assert dict(row) == {
        "manual_action": "accept",
        "accepted_source": "rules",
        "value": "org_officer",
        "note": f"bulk accept {rc.RULES_VERSION}",
        "created_by": user,
    }
    assert await _type_and_title(db, late) == (None, "Owner")


@pytest.mark.integration
async def test_a_double_role_is_planned_as_double_and_queued_first(db):
    """#876 D6: listed even on an org whose kind isn't settled; never bulk accepted."""
    org = await _org(db)
    double = await _role(db, org, "Founder & CEO")
    await _suggest(db, double, "jev", "org_founder", 0.99)
    low = await _role(db, org, "Analyst")
    await _suggest(db, low, "jev", "org_staff", 0.4)
    unsettled = await _org(db, kind=None)
    waiting = await _role(db, unsettled, "President and CEO")
    single = await _role(db, unsettled, "Owner")
    await _suggest(db, single, "rules", "org_owner")

    plan = await _plan(db, double, low, waiting, single)
    assert set(plan) == {double, low}
    assert (plan[double].reason, plan[double].source) == ("double", None)

    queue = await rc.review_queue(db, threshold=T)
    mine = [i for i in queue.items if i.role_id in (double, low, waiting, single)]
    assert [i.reason for i in mine] == ["double", "double", "low"]
    assert {i.role_id for i in mine[:2]} == {double, waiting}


@pytest.mark.integration
async def test_the_queue_reads_no_answers_for_a_role_it_will_not_list(db, monkeypatch):
    """CR 7: a single-office role on an unsettled org is dropped before any outcome query."""
    single = await _role(db, await _org(db, kind=None), "Owner")
    await _suggest(db, single, "rules", "org_owner")
    seen = []
    real = rc._row_outcome

    async def _spy(conn, r, *, threshold):
        seen.append(r["role_id"])
        return await real(conn, r, threshold=threshold)

    monkeypatch.setattr(rc, "_row_outcome", _spy)
    await rc.review_queue(db, threshold=T)
    assert single not in seen


@pytest.mark.integration
async def test_run_bulk_accept_yields_to_a_running_drain(db, db_pool):
    async with db_pool.acquire() as other:
        await other.execute("SELECT pg_advisory_lock($1)", rc.DRAIN_LOCK_KEY)
        try:
            assert await rc.run_bulk_accept(db, threshold=T, user_id=await _user(db)) is None
        finally:
            await other.execute("SELECT pg_advisory_unlock($1)", rc.DRAIN_LOCK_KEY)


@pytest.mark.integration
async def test_the_review_queue_lists_what_bulk_accept_leaves_disputes_first(db):
    org = await _org(db)
    ready = await _role(db, org, "Owner")
    await _suggest(db, ready, "rules", "org_owner")
    low = await _role(db, org, "Analyst")
    await _suggest(db, low, "jev", "org_staff", 0.4)
    split = await _role(db, org, "Founder")
    await _suggest(db, split, "rules", "org_founder")
    await _suggest(db, split, "jev", "org_owner", 0.95)
    cleared = await _role(db, org, "Co-Founder")
    await _suggest(db, cleared, "rules", "org_founder")
    await rc.record_role_decision(db, role_id=cleared, action="clear")
    dismissed = await _role(db, org, "Volunteer")
    await rc.record_role_decision(db, role_id=dismissed, action="dismiss")

    queue = await rc.review_queue(db, threshold=T)
    mine = [i for i in queue.items if i.role_id in (ready, low, split, cleared, dismissed)]
    assert [(i.role_id, i.reason) for i in mine] == [
        (split, "disagree"),
        (low, "low"),
        (cleared, "cleared"),
    ]
    assert mine[0].title == "Founder" and mine[0].org_id == org
    assert mine[2].cleared
    assert queue.ready >= 1
