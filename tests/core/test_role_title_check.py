"""The role title check (#987): a double title's parts, and what a create would do.

``check_role_title`` answers, read-only, what a plain role create of a title at
an organization (``resolve_role``, the observation path) would do. Every case
here is pinned against the create itself: the check runs, then the create runs
in a savepoint that is rolled back, and the Type review queue is read while the
new role exists. The two must agree, so the check can't drift from the create
or from the queue's "Double role" listing.

``reject`` ⇔ the create refuses, with the same code. ``exists`` ⇔ it attaches
to that role. ``flag`` ⇔ it creates a role the queue lists as ``double``.
``accept`` ⇔ it creates one the queue doesn't list as ``double``.
"""

import pytest
import pytest_asyncio

from src.core import classification as cls
from src.core import role_classification as rc
from src.core.db import generate_id
from src.core.observation import Disposition, resolve_role
from src.core.refusals import ObservationReasonCode
from src.core.role_title_check import check_role_title

pytestmark = [pytest.mark.integration]

DOUBLE = "Founder & CEO"


@pytest_asyncio.fixture(loop_scope="session")
async def db(db_pool):
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


async def _org(db, kind=None, *, archived=False) -> str:
    oid = generate_id()
    await db.execute(
        "INSERT INTO organizations (id, archived_at) VALUES ($1, CASE WHEN $2 THEN NOW() END)",
        oid,
        archived,
    )
    if kind:
        await cls.record_decision(db, org_id=oid, action="set", kind=kind)
    return oid


async def _party_by_identifier(db) -> str:
    """An org with no kind whose identifier implies a party (``_ELIGIBLE``'s second guard)."""
    oid = await _org(db)
    await db.execute(
        "INSERT INTO identifiers (id, entity_id, entity_identifier_type_id, value)"
        " VALUES ($1, $2, (SELECT id FROM entity_identifier_types WHERE slug='org_wa_party'), 'p')",
        generate_id(),
        oid,
    )
    return oid


async def _role(db, org_id, title, *, type_slug=None, archived=False) -> str:
    rid = generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title, role_type_id, archived_at)"
        " VALUES ($1, $2, $3, (SELECT id FROM role_types WHERE slug = $4),"
        "         CASE WHEN $5 THEN NOW() END)",
        rid,
        org_id,
        title,
        type_slug,
        archived,
    )
    return rid


async def _what_the_create_does(db, org_id, title, role_type):
    """Run the real create in a rolled-back savepoint: (on_create, role_id, code)."""

    class _Rollback(Exception):
        pass

    seen: list = []
    try:
        async with db.transaction():
            role_id, disposition, refusal = await resolve_role(
                db, org_id, title, role_type=role_type
            )
            if disposition is Disposition.REJECTED:
                seen.append(("reject", None, refusal.code))
            elif disposition is Disposition.AUTO_ATTACHED:
                seen.append(("exists", role_id, None))
            else:
                queue = await rc.review_queue(db, threshold=0.9)
                double = any(i.role_id == role_id and i.reason == "double" for i in queue.items)
                seen.append(("flag" if double else "accept", None, None))
            raise _Rollback
    except _Rollback:
        pass
    return seen[0]


async def _assert_in_step(db, org_id, title, *, role_type=None, expect):
    """The check answers *expect*, and the create really does it."""
    roles_before = await db.fetchval("SELECT count(*) FROM roles")
    check = await check_role_title(db, org_id, title, role_type=role_type)
    assert await db.fetchval("SELECT count(*) FROM roles") == roles_before, "check wrote"

    on_create, role_id, code = await _what_the_create_does(db, org_id, title, role_type)
    assert (check.on_create, check.role_id, check.reason_code) == (on_create, role_id, code)
    assert check.on_create == expect
    return check


# --- reject: the create refuses, with its own code ---------------------------


async def test_unknown_org_is_rejected_org_not_found(db):
    check = await _assert_in_step(db, generate_id(), DOUBLE, expect="reject")
    assert check.reason_code is ObservationReasonCode.ORG_NOT_FOUND
    assert check.parts == ["Founder", "CEO"]  # parts are the title's, whatever the outcome


async def test_archived_org_is_rejected_org_not_found(db):
    org = await _org(db, archived=True)
    check = await _assert_in_step(db, org, "Owner", expect="reject")
    assert check.reason_code is ObservationReasonCode.ORG_NOT_FOUND


async def test_empty_title_is_rejected_title_required(db):
    org = await _org(db, "business")
    check = await _assert_in_step(db, org, "", expect="reject")
    assert (check.reason_code, check.parts) == (ObservationReasonCode.TITLE_REQUIRED, None)


async def test_unknown_role_type_is_rejected_role_type_not_found(db):
    org = await _org(db, "business")
    check = await _assert_in_step(db, org, DOUBLE, role_type="no_such_type", expect="reject")
    assert check.reason_code is ObservationReasonCode.ROLE_TYPE_NOT_FOUND


# --- exists: the create attaches, nothing is created --------------------------


async def test_an_active_role_with_the_title_in_any_case_exists(db):
    org = await _org(db, "business")
    held = await _role(db, org, "founder & ceo")
    check = await _assert_in_step(db, org, DOUBLE, expect="exists")
    assert (check.role_id, check.parts) == (held, ["Founder", "CEO"])


async def test_a_typed_check_on_an_untyped_role_exists_and_upgrades_nothing(db):
    """A create fills the type in place (#266); the check says ``exists`` and writes nothing."""
    org = await _org(db, "business")
    held = await _role(db, org, "Owner")
    check = await check_role_title(db, org, "Owner", role_type="org_owner")
    assert (check.on_create, check.role_id) == ("exists", held)
    assert await db.fetchval("SELECT role_type_id FROM roles WHERE id=$1", held) is None
    await _assert_in_step(db, org, "Owner", role_type="org_owner", expect="exists")


async def test_an_archived_role_with_the_title_does_not_count(db):
    org = await _org(db, "business")
    await _role(db, org, DOUBLE, archived=True)
    await _assert_in_step(db, org, DOUBLE, expect="flag")


# --- flag: a new role Type review lists as a Double role ----------------------


async def test_a_double_title_on_an_eligible_org_is_flagged(db):
    org = await _org(db, "business")
    check = await _assert_in_step(db, org, DOUBLE, expect="flag")
    assert (check.parts, check.role_id, check.reason_code) == (["Founder", "CEO"], None, None)


async def test_a_double_title_on_an_org_whose_kind_is_unsettled_is_flagged(db):
    """The queue lists a double role even while the org's kind is unsettled (#876 D6)."""
    org = await _org(db)
    await _assert_in_step(db, org, "President and Treasurer", expect="flag")


# --- accept: created, not listed as a Double role -----------------------------


async def test_a_plain_title_is_accepted_with_no_parts(db):
    org = await _org(db, "business")
    check = await _assert_in_step(db, org, "Manager, Operations", expect="accept")
    assert check.parts is None


async def test_a_double_title_on_a_legislature_is_accepted_with_its_parts(db):
    org = await _org(db, "legislature")
    check = await _assert_in_step(db, org, DOUBLE, expect="accept")
    assert check.parts == ["Founder", "CEO"]


async def test_a_double_title_on_an_org_an_identifier_makes_a_party_is_accepted(db):
    org = await _party_by_identifier(db)
    await _assert_in_step(db, org, DOUBLE, expect="accept")


async def test_a_typed_double_title_is_accepted(db):
    """The queue reads only untyped roles, so a typed create is never flagged."""
    org = await _org(db, "business")
    check = await _assert_in_step(db, org, DOUBLE, role_type="org_officer", expect="accept")
    assert check.parts == ["Founder", "CEO"]
