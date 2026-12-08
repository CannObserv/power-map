"""Endpoint tests for ``POST /api/v1/roles/title-check`` (#987).

A read-bucket batch check for CannObserv/cli#1517: per item ``{organization_id,
title, role_type?}``, the offices a double title names (``parts``) and what a
plain role create would do (``on_create``). What each value means, and that it
matches the create, is pinned in ``tests/core/test_role_title_check.py``; this
file pins the wire: shape, order, bounds, auth, and that nothing is written.
"""

import hashlib
import os

import pytest

from src.api.public import roles as roles_api
from src.core import classification as cls
from src.core.db import generate_id
from src.core.role_title_check import check_role_title

pytestmark = [pytest.mark.integration]

CHECK = "/api/v1/roles/title-check"


async def _key(db, scopes=()) -> str:
    uid, kid = generate_id(), generate_id()
    raw = "pm_" + os.urandom(16).hex()
    await db.execute("INSERT INTO app_users (id, email) VALUES ($1,$2)", uid, f"{kid}@test.com")
    await db.execute(
        "INSERT INTO api_keys (id, user_id, label, key_prefix, key_hash) VALUES ($1,$2,$3,$4,$5)",
        kid,
        uid,
        "title check key",
        raw[:8],
        hashlib.sha256(raw.encode()).hexdigest(),
    )
    for s in scopes:
        await db.execute("INSERT INTO api_key_scopes (api_key_id, scope_id) VALUES ($1,$2)", kid, s)
    return raw


async def _org(db, kind="business") -> str:
    oid = generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
    await cls.record_decision(db, org_id=oid, action="set", kind=kind)
    return oid


async def _role(db, org_id, title) -> str:
    rid = generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, $3)", rid, org_id, title
    )
    return rid


async def _check(client, key, items):
    return await client.post(CHECK, headers={"X-API-Key": key}, json={"items": items})


async def test_every_outcome_in_request_order_with_its_detail(client, db):
    """One batch: reject, exists, flag, accept — results line up with items."""
    key = await _key(db)
    org = await _org(db)
    held = await _role(db, org, "Owner")
    missing = generate_id()
    items = [
        {"organization_id": missing, "title": "Founder & CEO"},
        {"organization_id": org, "title": "owner"},
        {"organization_id": org, "title": "Founder & CEO"},
        {"organization_id": org, "title": "Manager, Operations"},
    ]

    resp = await _check(client, key, items)

    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "results": [
            {
                "organization_id": missing,
                "title": "Founder & CEO",
                "role_type": None,
                "parts": ["Founder", "CEO"],
                "on_create": "reject",
                "role_id": None,
                "reason_code": "org_not_found",
            },
            {
                "organization_id": org,
                "title": "owner",
                "role_type": None,
                "parts": None,
                "on_create": "exists",
                "role_id": held,
                "reason_code": None,
            },
            {
                "organization_id": org,
                "title": "Founder & CEO",
                "role_type": None,
                "parts": ["Founder", "CEO"],
                "on_create": "flag",
                "role_id": None,
                "reason_code": None,
            },
            {
                "organization_id": org,
                "title": "Manager, Operations",
                "role_type": None,
                "parts": None,
                "on_create": "accept",
                "role_id": None,
                "reason_code": None,
            },
        ]
    }


async def test_role_type_is_echoed_and_changes_the_answer(client, db):
    """A typed create is never listed in Type review, so the same title answers ``accept``."""
    key = await _key(db)
    org = await _org(db)
    items = [
        {"organization_id": org, "title": "Founder & CEO"},
        {"organization_id": org, "title": "Founder & CEO", "role_type": "org_officer"},
        {"organization_id": org, "title": "Founder & CEO", "role_type": "nope"},
    ]

    results = (await _check(client, key, items)).json()["results"]

    assert [(r["role_type"], r["on_create"], r["reason_code"]) for r in results] == [
        (None, "flag", None),
        ("org_officer", "accept", None),
        ("nope", "reject", "role_type_not_found"),
    ]


async def test_duplicates_are_answered_each_time(client, db):
    key = await _key(db)
    org = await _org(db)
    item = {"organization_id": org, "title": "President and Treasurer"}

    results = (await _check(client, key, [item, item])).json()["results"]

    assert len(results) == 2 and results[0] == results[1]
    assert results[0]["on_create"] == "flag"


async def test_a_distinct_item_is_computed_once_per_request(client, db, monkeypatch):
    """Each check costs queries in turn: a repeated pair reuses its answer (CR 1)."""
    key = await _key(db)
    org = await _org(db)
    calls = []

    async def counting(conn, organization_id, title, *, role_type=None):
        calls.append((organization_id, title, role_type))
        return await check_role_title(conn, organization_id, title, role_type=role_type)

    monkeypatch.setattr(roles_api, "check_role_title", counting)
    a = {"organization_id": org, "title": "Owner"}
    typed = {**a, "role_type": "org_owner"}

    results = (await _check(client, key, [a, typed, a, typed, a])).json()["results"]

    assert len(results) == 5
    assert calls == [(org, "Owner", None), (org, "Owner", "org_owner")]


async def test_an_empty_title_is_answered_reject_title_required(client, db):
    """Per item, as the create refuses it, rather than failing the whole batch."""
    key = await _key(db)
    org = await _org(db)

    (result,) = (await _check(client, key, [{"organization_id": org, "title": ""}])).json()[
        "results"
    ]

    assert (result["on_create"], result["reason_code"], result["parts"]) == (
        "reject",
        "title_required",
        None,
    )


async def test_the_check_writes_nothing(client, db):
    key = await _key(db)
    org = await _org(db)
    roles_before = await db.fetchval("SELECT count(*) FROM roles")

    resp = await _check(
        client,
        key,
        [
            {"organization_id": org, "title": "Founder & CEO"},
            {"organization_id": org, "title": "Owner", "role_type": "org_owner"},
        ],
    )

    assert resp.status_code == 200
    assert await db.fetchval("SELECT count(*) FROM roles") == roles_before


async def test_any_valid_key_may_check(client, db):
    """Read-only: no scope needed; the CLI's ``observations:write`` key works too."""
    org = await _org(db)
    item = [{"organization_id": org, "title": "Owner"}]
    for key in (await _key(db), await _key(db, ["observations:write"])):
        assert (await _check(client, key, item)).status_code == 200


async def test_a_missing_key_is_403_and_an_invalid_one_401(client, db):
    org = await _org(db)
    body = {"items": [{"organization_id": org, "title": "Owner"}]}
    assert (await client.post(CHECK, json=body)).status_code == 403
    assert (
        await client.post(CHECK, headers={"X-API-Key": "pm_nope"}, json=body)
    ).status_code == 401


@pytest.mark.parametrize("n", [0, 501])
async def test_items_are_bounded_1_to_500(client, db, n):
    key = await _key(db)
    items = [{"organization_id": generate_id(), "title": "Owner"}] * n
    assert (await _check(client, key, items)).status_code == 422


async def test_500_items_are_answered(client, db):
    """The upper bound, as one repeated pair: computed once, answered 500 times (CR 6)."""
    key = await _key(db)
    org = await _org(db)
    items = [{"organization_id": org, "title": "Owner"}] * 500
    results = (await _check(client, key, items)).json()["results"]
    assert len(results) == 500 and {r["on_create"] for r in results} == {"accept"}
