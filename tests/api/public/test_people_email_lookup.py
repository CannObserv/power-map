"""Endpoint tests for ``POST /api/v1/people/lookup-by-email`` (#875).

Design: ``docs/plans/2026-12-02-person-email-lookup-design.md``. The address
travels in the body, the gate is ``email_lookup:read``, the answer is every
active holder's id and displayed name, and never the address itself.
"""

import hashlib
import os

import pytest
import pytest_asyncio

from src.api.public import ratelimit as rl
from src.core.db import generate_id
from src.core.person_merge import merge_person_into

pytestmark = [pytest.mark.integration]

LOOKUP = "/api/v1/people/lookup-by-email"
ADDR = "Jane.Doe@Example.org"


async def _key_with_scopes(db, scopes: list[str]) -> str:
    uid, kid = generate_id(), generate_id()
    raw = "pm_" + os.urandom(16).hex()
    await db.execute("INSERT INTO app_users (id, email) VALUES ($1,$2)", uid, f"{kid}@test.com")
    await db.execute(
        "INSERT INTO api_keys (id, user_id, label, key_prefix, key_hash) VALUES ($1,$2,$3,$4,$5)",
        kid,
        uid,
        "email lookup key",
        raw[:8],
        hashlib.sha256(raw.encode()).hexdigest(),
    )
    for s in scopes:
        await db.execute("INSERT INTO api_key_scopes (api_key_id, scope_id) VALUES ($1,$2)", kid, s)
    return raw


@pytest_asyncio.fixture(loop_scope="session")
async def lookup_key(db) -> str:
    return await _key_with_scopes(db, ["email_lookup:read"])


@pytest_asyncio.fixture(loop_scope="session")
async def other_key(db) -> str:
    """A valid key holding other scopes, not this one."""
    return await _key_with_scopes(db, ["citations:read", "observations:write"])


async def _person(db, name: str | None = "Jane Doe", *, archived: bool = False) -> str:
    pid = generate_id()
    await db.execute(
        "INSERT INTO people (id, archived_at) VALUES ($1, CASE WHEN $2 THEN NOW() END)",
        pid,
        archived,
    )
    if name is not None:
        await db.execute(
            "INSERT INTO person_names (id, person_id, name, name_type, is_canonical, visibility)"
            " VALUES ($1,$2,$3,'legal',TRUE,'public')",
            generate_id(),
            pid,
            name,
        )
    return pid


async def _email(db, entity_id: str, value: str, entity_type: str = "person") -> None:
    await db.execute(
        "INSERT INTO contact_methods (id, entity_type, entity_id, contact_type, value)"
        " VALUES ($1,$2,$3,'email',$4)",
        generate_id(),
        entity_type,
        entity_id,
        value,
    )


async def _lookup(client, key, email):
    return await client.post(LOOKUP, headers={"X-API-Key": key}, json={"email": email})


# ── § 1: the match and the answer ──


async def test_matches_case_insensitively_and_answers_id_and_display_name(client, db, lookup_key):
    pid = await _person(db)
    await _email(db, pid, "Jane.Doe@example.org")  # stored form keeps the local part's case
    r = await _lookup(client, lookup_key, "JANE.DOE@EXAMPLE.ORG")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "data": [{"id": pid, "display_name": "Jane Doe"}],
        "meta": {"count": 1, "has_more": False},
    }


async def test_the_answer_never_contains_the_address(client, db, lookup_key):
    pid = await _person(db)
    await _email(db, pid, "jane.doe@example.org")
    r = await _lookup(client, lookup_key, ADDR)
    assert r.json()["data"], r.text
    assert "example.org" not in r.text.lower()
    assert "jane.doe" not in r.text.lower()


async def test_a_person_holding_two_case_variants_answers_once(client, db, lookup_key):
    pid = await _person(db)
    await _email(db, pid, "Jane.Doe@example.org")
    await _email(db, pid, "jane.doe@example.org")
    r = await _lookup(client, lookup_key, ADDR)
    assert [h["id"] for h in r.json()["data"]] == [pid]


async def test_every_holder_answers_ordered_by_id(client, db, lookup_key):
    a, b = await _person(db, "Jane Doe"), await _person(db, "J. Doe")
    await _email(db, a, "jane.doe@example.org")
    await _email(db, b, "Jane.Doe@example.org")
    body = (await _lookup(client, lookup_key, ADDR)).json()
    assert [h["id"] for h in body["data"]] == sorted([a, b])
    assert body["meta"] == {"count": 2, "has_more": False}


async def test_holders_cap_at_fifty_with_has_more(client, db, lookup_key):
    for _ in range(51):
        await _email(db, await _person(db, None), "crowd@example.org")
    body = (await _lookup(client, lookup_key, "crowd@example.org")).json()
    assert body["meta"] == {"count": 50, "has_more": True}


async def test_no_holder_answers_empty(client, lookup_key):
    r = await _lookup(client, lookup_key, "nobody-875@example.org")
    assert r.status_code == 200
    assert r.json() == {"data": [], "meta": {"count": 0, "has_more": False}}


async def test_a_person_without_a_public_name_answers_null_display_name(client, db, lookup_key):
    pid = await _person(db, None)
    await _email(db, pid, "nameless-875@example.org")
    body = (await _lookup(client, lookup_key, "nameless-875@example.org")).json()
    assert body["data"] == [{"id": pid, "display_name": None}]


async def test_only_person_emails_match(client, db, lookup_key):
    """A role's or an org's address, and a phone, are not a Person's email."""
    pid = await _person(db)
    # Same entity_id as the Person, so only the entity_type predicate tells them apart.
    await _email(db, pid, "office-875@example.org", entity_type="role")
    await _email(db, pid, "office-875@example.org", entity_type="organization")
    await db.execute(
        "INSERT INTO contact_methods (id, entity_type, entity_id, contact_type, value)"
        " VALUES ($1,'person',$2,'phone','office-875@example.org')",
        generate_id(),
        pid,
    )
    body = (await _lookup(client, lookup_key, "office-875@example.org")).json()
    assert body["data"] == []


async def test_an_invalid_address_is_422(client, lookup_key):
    r = await _lookup(client, lookup_key, "not an address")
    assert r.status_code == 422


async def test_an_empty_address_is_422(client, lookup_key):
    r = await _lookup(client, lookup_key, "")
    assert r.status_code == 422


# ── § 2: the gate ──


async def test_a_key_without_the_scope_is_403(client, db, other_key):
    pid = await _person(db)
    await _email(db, pid, "jane.doe@example.org")
    r = await _lookup(client, other_key, ADDR)
    assert r.status_code == 403


async def test_no_key_is_403(client):
    r = await client.post(LOOKUP, json={"email": ADDR})
    assert r.status_code == 403


async def test_an_invalid_key_is_401(client):
    r = await _lookup(client, "pm_definitely_invalid", ADDR)
    assert r.status_code == 401


async def test_lookup_drains_the_read_bucket(client, lookup_key, monkeypatch):
    monkeypatch.setattr(rl, "_READ_REFILL_PER_S", 0.001)
    monkeypatch.setattr(rl, "_READ_BURST", 2)
    for _ in range(2):
        assert (await _lookup(client, lookup_key, ADDR)).status_code == 200
    assert (await _lookup(client, lookup_key, ADDR)).status_code == 429


# ── § 4: archived and merged ──


async def test_an_archived_holder_is_not_returned(client, db, lookup_key):
    live, gone = await _person(db), await _person(db, archived=True)
    await _email(db, live, "jane.doe@example.org")
    await _email(db, gone, "jane.doe@example.org")
    body = (await _lookup(client, lookup_key, ADDR)).json()
    assert [h["id"] for h in body["data"]] == [live]


async def test_an_address_held_only_by_an_archived_person_answers_empty(client, db, lookup_key):
    gone = await _person(db, archived=True)
    await _email(db, gone, "retired-875@example.org")
    body = (await _lookup(client, lookup_key, "retired-875@example.org")).json()
    assert body["data"] == []


async def test_after_a_merge_only_the_survivor_answers(client, db, lookup_key):
    winner, loser = await _person(db, "Jane Doe"), await _person(db, "Jane D.")
    await _email(db, winner, "jane.doe@example.org")
    await _email(db, loser, "Jane.Doe@example.org")  # a case variant survives the merge
    await merge_person_into(db, winner_id=winner, loser_id=loser, actor_email="t@test.com")
    body = (await _lookup(client, lookup_key, ADDR)).json()
    assert body["data"] == [{"id": winner, "display_name": "Jane Doe"}]
