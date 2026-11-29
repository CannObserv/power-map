"""Role-type suggestions: the rules source, who is classified, and decisions (#303 step 3).

The rules source suggests an ``org_*`` type from an exact title (design D1),
never for a domain-ambiguous one (D2). Only an eligible role is classified: an
active, non-jurisdictional role whose org isn't a legislature or party (by kind
or identifier) and that no producer owns. ``record_role_decision`` is the one
path from a suggestion to ``roles.role_type_id``, and it never overwrites a
type it didn't set.
"""

import pytest
import pytest_asyncio

from src.core import classification as cls
from src.core import role_classification as rc
from src.core.db import generate_id

# --- the rules source (unit) ------------------------------------------------


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Owner", "org_owner"),
        ("  co-OWNER ", "org_owner"),
        ("Managing Member", "org_owner"),
        ("Co-Founder", "org_founder"),
        ("CEO", "org_officer"),  # role-rules-3: the chief executive is an officer
        ("Interim Executive Director", "org_officer"),
        ("CFO", "org_officer"),
        ("Chief Science Officer", "org_officer"),
        ("Chief Executive Officer", "org_officer"),
        ("General Counsel", "org_officer"),
        ("Board Memeber", "org_board_member"),
        ("Board of Directors", "org_board_member"),
        ("Contract Lobbyist", "org_lobbyist"),
        ("Employee", "org_staff"),  # role-rules-3
        ("  staff ", "org_staff"),
    ],
)
def test_an_exact_title_suggests_its_type(title, expected):
    assert rc.rules_type(title) == expected


@pytest.mark.parametrize(
    "title",
    [
        "Member",
        "Chair",
        "Director",
        "President",
        "Principal Officer",
        "Advisory Board Member",
        "CEO & Founder",  # two roles: #876 splits it, never typed by precedence
        "President & CEO",  # two roles too (operator, 2026-11-29)
        "President and CEO",
        "Founder and President",
        "Staff Attorney",  # the staff long tail is Jev's, not a rule
        "Chief of Staff",
        "Vice President of Intellectual Property and Regulatory Affairs",
        "",
    ],
)
def test_an_ambiguous_compound_or_unknown_title_gets_no_rule(title):
    assert rc.rules_type(title) is None


def test_no_rules_title_is_an_ambiguous_one():
    assert not set(rc.RULES_TITLES) & rc.AMBIGUOUS_TITLES


def test_no_rule_suggests_the_review_only_member_type():
    assert "org_member" not in rc.RULES_TITLES.values()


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


async def _org(db, kind=None) -> str:
    oid = generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
    if kind:
        await cls.record_decision(db, org_id=oid, action="set", kind=kind)
    return oid


async def _role(db, org_id, title, *, type_slug=None, jurisdiction=False, archived=False) -> str:
    rid = generate_id()
    jid = None
    if jurisdiction:
        jid = generate_id()
        await db.execute(
            "INSERT INTO jurisdictions (id, slug, name, type_id)"
            " VALUES ($1, $2, 'Role Test Jurisdiction',"
            "         (SELECT id FROM jurisdiction_types LIMIT 1))",
            jid,
            f"role-test-{jid.lower()}",
        )
    await db.execute(
        "INSERT INTO roles (id, organization_id, title, role_type_id, jurisdiction_id, archived_at)"
        " VALUES ($1, $2, $3, (SELECT id FROM role_types WHERE slug = $4), $5,"
        "         CASE WHEN $6 THEN NOW() END)",
        rid,
        org_id,
        title,
        type_slug,
        jid,
        archived,
    )
    return rid


async def _rules_rows(db, role_id):
    return [
        (r["value"], r["note"])
        for r in await db.fetch(
            "SELECT value, note FROM classification_suggestions"
            " WHERE entity_type = 'role' AND entity_id = $1 AND source = 'rules'"
            " ORDER BY created_at, id",
            role_id,
        )
    ]


async def _type(db, role_id):
    return await db.fetchval(
        "SELECT t.slug FROM roles r LEFT JOIN role_types t ON t.id = r.role_type_id"
        " WHERE r.id = $1",
        role_id,
    )


async def _apply(db):
    await rc.apply_rules(db, await rc.plan_rules(db))


@pytest.mark.integration
async def test_rules_suggest_for_eligible_roles_only(db):
    business = await _org(db, "business")
    legislature = await _org(db, "legislature")
    party = await _org(db)
    party_type = await db.fetchval(
        "SELECT id FROM entity_identifier_types WHERE slug='org_wa_party'"
    )
    await db.execute(
        "INSERT INTO identifiers (id, entity_id, entity_identifier_type_id, value)"
        " VALUES ($1, $2, $3, 'p')",
        generate_id(),
        party,
        party_type,
    )
    eligible = await _role(db, business, "Owner")
    on_legislature = await _role(db, legislature, "Lobbyist")
    on_party = await _role(db, party, "Lobbyist")
    # A seat (jurisdictional) is always typed: chk_role_jurisdiction_needs_role_type.
    seated = await _role(db, business, "CEO", type_slug="chamber_officer", jurisdiction=True)
    archived = await _role(db, business, "Founder", archived=True)
    produced = await _role(db, business, "Co-Owner")
    await db.execute(
        "INSERT INTO producer_crosswalk"
        " (id, source, kind, producer_id, exported_pm_id, pm_id, resolution)"
        " VALUES ($1, 'usa_wa', 'role', $2, $3, $3, 'live')",
        generate_id(),
        generate_id(),
        produced,
    )

    await _apply(db)

    assert await _rules_rows(db, eligible) == [("org_owner", None)]
    for role in (on_legislature, on_party, seated, archived, produced):
        assert await _rules_rows(db, role) == [], role


@pytest.mark.integration
async def test_a_rules_run_writes_only_changes_and_answers_none_when_a_rule_goes(db):
    org = await _org(db)
    role = await _role(db, org, "Owner")
    await _apply(db)
    await _apply(db)
    assert await _rules_rows(db, role) == [("org_owner", None)]

    await cls.record_decision(db, org_id=org, action="set", kind="legislature")
    await _apply(db)
    assert await _rules_rows(db, role) == [("org_owner", None), ("none", "no rule applies")]
    assert all(c.role_id != role for c in await rc.plan_rules(db))


@pytest.mark.integration
async def test_accept_set_dismiss_and_clear(db):
    org = await _org(db)
    role = await _role(db, org, "Owner")
    await _apply(db)

    await rc.record_role_decision(
        db, role_id=role, action="accept", role_type="org_owner", source="rules"
    )
    assert (await _type(db, role), await rc.is_decided(db, role)) == ("org_owner", True)
    manual = (await rc.latest_answers(db, role))["manual"]
    assert (manual["manual_action"], manual["accepted_source"]) == ("accept", "rules")

    await rc.record_role_decision(db, role_id=role, action="set", role_type="org_founder")
    assert await _type(db, role) == "org_founder"
    await rc.record_role_decision(db, role_id=role, action="dismiss")
    assert (await _type(db, role), await rc.is_decided(db, role)) == (None, True)
    await rc.record_role_decision(db, role_id=role, action="clear")
    assert (await _type(db, role), await rc.is_decided(db, role)) == (None, False)


@pytest.mark.integration
async def test_a_decision_never_overwrites_a_type_it_did_not_set(db):
    org = await _org(db)
    produced = await _role(db, org, "Member", type_slug="party_member")
    for action, slug in (("set", "org_member"), ("dismiss", None), ("clear", None)):
        with pytest.raises(cls.DecisionError, match="change it there"):
            await rc.record_role_decision(db, role_id=produced, action=action, role_type=slug)
    assert await _type(db, produced) == "party_member"
    assert "manual" not in await rc.latest_answers(db, produced)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"action": "set", "role_type": "committee_member"}, "not an organization role type"),
        ({"action": "set", "role_type": "org_nonsense"}, "unknown type"),
        ({"action": "set"}, "set needs a type"),
        ({"action": "accept", "role_type": "org_owner", "source": "jev"}, "no longer suggests"),
    ],
)
async def test_refused_decisions_change_nothing(db, kwargs, message):
    role = await _role(db, await _org(db), "Owner")
    with pytest.raises(cls.DecisionError, match=message):
        await rc.record_role_decision(db, role_id=role, **kwargs)
    assert await _type(db, role) is None
    assert "manual" not in await rc.latest_answers(db, role)


@pytest.mark.integration
async def test_a_jurisdictional_role_takes_no_org_type(db):
    role = await _role(db, await _org(db), "Owner", type_slug="chamber_officer", jurisdiction=True)
    for action, slug in (("set", "org_owner"), ("dismiss", None)):
        with pytest.raises(cls.DecisionError, match="jurisdiction"):
            await rc.record_role_decision(db, role_id=role, action=action, role_type=slug)
    assert await _type(db, role) == "chamber_officer"


@pytest.mark.integration
async def test_undecided_only_and_untouched_only_guards(db):
    role = await _role(db, await _org(db), "Owner")
    await rc.record_role_decision(db, role_id=role, action="dismiss")
    with pytest.raises(cls.DecisionError, match="already decided"):
        await rc.record_role_decision(
            db, role_id=role, action="set", role_type="org_owner", undecided_only=True
        )
    await rc.record_role_decision(db, role_id=role, action="clear")
    with pytest.raises(cls.DecisionError, match="acted on"):
        await rc.record_role_decision(
            db, role_id=role, action="set", role_type="org_owner", untouched_only=True
        )
    assert await _type(db, role) is None
