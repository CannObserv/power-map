"""The role half of the drain: role rules, then Jev on the role backlog (#303 step 3).

``classification.drain`` runs org kinds, then ``role_classification.drain_roles``
under the same lock, and reports it as ``result.roles``. Jev is asked about
roles only with both flags on, and only about untyped eligible roles on an org
whose kind is settled. Jev is a fake ``ask_role``; nothing here calls the API.
"""

import pytest
import pytest_asyncio

from src.core import classification as cls
from src.core import classification_store as cs
from src.core import jev_client as jc
from src.core import role_classification as rc
from src.core.db import generate_id

pytestmark = [pytest.mark.integration]

MODEL = "jev-1.14.0"


@pytest.fixture(autouse=True)
def _jev_env(monkeypatch):
    monkeypatch.setenv("JEV_SUGGESTIONS_ENABLED", "1")
    monkeypatch.setenv("JEV_ROLE_SUGGESTIONS_ENABLED", "1")
    monkeypatch.setenv("TYPESAFE_API_KEY", "sk-test")
    monkeypatch.delenv("JEV_MODEL", raising=False)
    monkeypatch.delenv("JEV_MAX_PER_RUN", raising=False)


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


async def _role(db, org_id, title, type_slug=None) -> str:
    rid = generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title, role_type_id)"
        " VALUES ($1, $2, $3, (SELECT id FROM role_types WHERE slug = $4))",
        rid,
        org_id,
        title,
        type_slug,
    )
    return rid


def _fake_ask(asked, value="org_officer"):
    async def ask(state, crit, **kw):
        asked.append(state)
        assert set(crit) >= {"org_owner", "none"}
        return jc.JevAnswer(value, 0.9, {value: 0.9}, kw["model"], 400)

    return ask


async def _org_ask(state, crit, **kw):
    raise AssertionError("no org should be asked in these tests")


async def _jev_rows(db, role_id):
    return await db.fetch(
        "SELECT value, model FROM classification_suggestions"
        " WHERE entity_type = 'role' AND entity_id = $1 AND source = 'jev'",
        role_id,
    )


async def _drain(db, asked, **kw):
    # The org half asks about every org in the backlog first: a fake answers "none".
    async def org_ask(state, crit, **kw2):
        return jc.JevAnswer("none", 0.9, {"none": 0.9}, kw2["model"], 100)

    return await cls.drain(db, origin="cli", ask=org_ask, ask_role=_fake_ask(asked), **kw)


async def test_jev_asks_untyped_eligible_roles_on_settled_orgs_only(db):
    kinded, dismissed, unsettled = await _org(db, "business"), await _org(db), await _org(db)
    await cls.record_decision(db, org_id=dismissed, action="dismiss")
    on_kinded = await _role(db, kinded, "Chief of Staff")
    on_dismissed = await _role(db, dismissed, "Principal")
    on_unsettled = await _role(db, unsettled, "Owner")
    typed = await _role(db, kinded, "Member", type_slug="party_member")
    legislature = await _org(db, "legislature")
    guarded = await _role(db, legislature, "Lobbyist")

    asked: list = []
    result = await _drain(db, asked)

    assert result.roles is not None
    assert result.roles.status == "ok"
    assert len(await _jev_rows(db, on_kinded)) == 1
    assert len(await _jev_rows(db, on_dismissed)) == 1
    for role in (on_unsettled, typed, guarded):
        assert await _jev_rows(db, role) == [], role
    # The role's rules answer was written by the same drain.
    assert (await rc.latest_answers(db, on_unsettled))["rules"]["value"] == "org_owner"
    run = await db.fetchrow(
        "SELECT field, answered FROM classification_runs ORDER BY finished_at DESC LIMIT 1"
    )
    assert run["field"] == "role_type"


async def test_each_role_is_asked_once_per_model(db):
    role = await _role(db, await _org(db, "association"), "Asked Once Test Title")
    asked: list = []
    await _drain(db, asked)
    again: list = []
    await _drain(db, again)
    assert len(await _jev_rows(db, role)) == 1
    assert "Asked Once Test Title" in {s.title for s in asked}
    assert "Asked Once Test Title" not in {s.title for s in again}


async def test_without_the_role_flag_only_role_rules_run(db, monkeypatch):
    monkeypatch.delenv("JEV_ROLE_SUGGESTIONS_ENABLED")
    role = await _role(db, await _org(db, "business"), "Owner")
    asked: list = []
    result = await _drain(db, asked)
    assert result.roles.status == "disabled"
    assert result.roles.rules_written >= 1
    assert asked == []
    assert await _jev_rows(db, role) == []


async def test_the_master_flag_stops_role_calls_too(db, monkeypatch):
    monkeypatch.setenv("JEV_SUGGESTIONS_ENABLED", "0")
    await _role(db, await _org(db, "business"), "Chief of Staff")
    asked: list = []
    result = await cls.drain(db, origin="cli", ask=_org_ask, ask_role=_fake_ask(asked))
    assert (result.status, result.roles.status) == ("disabled", "disabled")
    assert asked == []


async def test_a_busy_drain_runs_no_roles(db, db_pool):
    async with db_pool.acquire() as other:
        assert await other.fetchval("SELECT pg_try_advisory_lock($1)", cls.DRAIN_LOCK_KEY)
        try:
            result = await cls.drain(db, origin="cli", ask=_org_ask, ask_role=_org_ask)
        finally:
            await other.execute("SELECT pg_advisory_unlock($1)", cls.DRAIN_LOCK_KEY)
    assert (result.status, result.roles) == ("busy", None)


async def test_role_health_counts_the_backlog_and_reads_the_role_runs(db):
    before = await rc.health(db)
    await _role(db, await _org(db, "business"), "Chief of Staff")
    after = await rc.health(db)
    assert after.enabled is True
    assert after.backlog == before.backlog + 1
    await _drain(db, [])
    drained = await rc.health(db)
    assert drained.backlog == 0
    assert drained.last_success is not None
    assert drained.tokens_all >= after.tokens_all + 400


async def test_a_role_gone_before_its_state_loads_is_skipped_not_fatal(db):
    """CR 2: a role merged or deleted between the backlog query and the load has no
    state; the run asks about the rest instead of failing on it."""
    kept = await _role(db, await _org(db, "business"), "Chief of Staff")
    gone = generate_id()

    async def load(conn, ids):
        states, crit = await rc._load_role_question(conn, ids)
        assert gone not in states
        return states, crit

    asked: list = []
    result = await cs.ask_and_record(
        db,
        cs.ROLE_TYPE,
        [gone, kept],
        load=load,
        origin="cli",
        ask=_fake_ask(asked),
        client=None,
        replace=False,
    )
    assert (result.status, result.asked, result.answered) == ("ok", 1, 1)
    assert len(await _jev_rows(db, kept)) == 1
