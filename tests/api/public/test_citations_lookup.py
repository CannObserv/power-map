"""Endpoint tests for ``POST /api/v1/citations/lookup`` (#900).

A read-bucket batch existence check: per item ``{entity_type, entity_id, url,
field_name?}``, is that exact citation identity ``cited`` (an active row),
``retracted`` (only archived rows), or ``absent``? Decisions 1–5 of the #900
brief are pinned here, one section each.
"""

import hashlib
import os
from datetime import datetime

import pytest
import pytest_asyncio

from src.api.public import ratelimit as rl
from src.core.db import generate_id

pytestmark = [pytest.mark.integration]

LOOKUP = "/api/v1/citations/lookup"


async def _key_with_scopes(db, scopes: list[str]) -> str:
    uid, kid = generate_id(), generate_id()
    raw = "pm_" + os.urandom(16).hex()
    await db.execute("INSERT INTO app_users (id, email) VALUES ($1,$2)", uid, f"{kid}@test.com")
    await db.execute(
        "INSERT INTO api_keys (id, user_id, label, key_prefix, key_hash) VALUES ($1,$2,$3,$4,$5)",
        kid,
        uid,
        "lookup key",
        raw[:8],
        hashlib.sha256(raw.encode()).hexdigest(),
    )
    for s in scopes:
        await db.execute("INSERT INTO api_key_scopes (api_key_id, scope_id) VALUES ($1,$2)", kid, s)
    return raw


@pytest_asyncio.fixture(loop_scope="session")
async def read_key(db) -> str:
    return await _key_with_scopes(db, ["citations:read"])


@pytest_asyncio.fixture(loop_scope="session")
async def write_key(db) -> str:
    return await _key_with_scopes(db, ["citations:write"])


@pytest_asyncio.fixture(loop_scope="session")
async def person(db) -> str:
    pid = generate_id()
    await db.execute("INSERT INTO people (id) VALUES ($1)", pid)
    return pid


async def _cite(db, entity_id, url, *, field_name=None, archived_at=None, entity_type="person"):
    """Insert a citation row directly; return its id."""
    cid = generate_id()
    await db.execute(
        """INSERT INTO citations (id, entity_type, entity_id, field_name, url, archived_at)
           VALUES ($1, $2, $3, $4, $5, $6)""",
        cid,
        entity_type,
        entity_id,
        field_name,
        url,
        datetime.fromisoformat(archived_at) if archived_at else None,
    )
    return cid


def _item(entity_id, url, *, field_name=None, entity_type="person") -> dict:
    item = {"entity_type": entity_type, "entity_id": entity_id, "url": url}
    if field_name is not None:
        item["field_name"] = field_name
    return item


async def _lookup(client, key, items):
    return await client.post(LOOKUP, headers={"X-API-Key": key}, json={"items": items})


# ── decision 1: full identity; omitted field_name = the whole-entity citation ──


async def test_omitted_field_name_matches_only_the_whole_entity_citation(
    client, db, read_key, person
):
    field_cid = await _cite(db, person, "https://s/a", field_name="notes")
    r = await _lookup(
        client,
        read_key,
        [_item(person, "https://s/a"), _item(person, "https://s/a", field_name="notes")],
    )
    assert r.status_code == 200, r.text
    whole, field = r.json()["results"]
    assert whole["outcome"] == "absent"  # not "any field"
    assert whole["citation_id"] is None
    assert field["outcome"] == "cited"
    assert field["citation_id"] == field_cid


async def test_whole_entity_citation_is_not_a_field_citation(client, db, read_key, person):
    await _cite(db, person, "https://s/w")
    r = await _lookup(client, read_key, [_item(person, "https://s/w", field_name="notes")])
    assert r.status_code == 200, r.text
    assert r.json()["results"][0]["outcome"] == "absent"


async def test_url_must_match_exactly(client, db, read_key, person):
    await _cite(db, person, "https://s/x")
    r = await _lookup(client, read_key, [_item(person, "https://s/x/")])
    assert r.json()["results"][0]["outcome"] == "absent"


# ── decision 2: tri-state, request order, the id a re-send would attach to ──


async def test_tri_state_in_request_order_with_identity_echoed(client, db, read_key, person):
    active = await _cite(db, person, "https://s/live")
    archived = await _cite(db, person, "https://s/gone", archived_at="2026-01-01T00:00:00Z")
    items = [
        _item(person, "https://s/none"),
        _item(person, "https://s/gone"),
        _item(person, "https://s/live"),
    ]
    r = await _lookup(client, read_key, items)
    assert r.status_code == 200, r.text
    results = r.json()["results"]
    assert [x["outcome"] for x in results] == ["absent", "retracted", "cited"]
    assert [x["citation_id"] for x in results] == [None, archived, active]
    for sent, got in zip(items, results, strict=True):
        assert got["entity_type"] == sent["entity_type"]
        assert got["entity_id"] == sent["entity_id"]
        assert got["url"] == sent["url"]
        assert got["field_name"] is None


async def test_retracted_names_the_newest_archived_row(client, db, read_key, person):
    """The row the writer's anti-resurrection attaches to (archived_at DESC, id DESC)."""
    await _cite(db, person, "https://s/r", archived_at="2026-01-01T00:00:00Z")
    newest = await _cite(db, person, "https://s/r", archived_at="2026-06-01T00:00:00Z")
    r = await _lookup(client, read_key, [_item(person, "https://s/r")])
    result = r.json()["results"][0]
    assert result["outcome"] == "retracted"
    assert result["citation_id"] == newest


async def test_retracted_agrees_with_what_a_resend_would_do(
    client, db, read_key, write_key, person
):
    """Crosses the seam: the id the lookup names is the one a re-send attaches to."""
    await _cite(db, person, "https://s/seam", archived_at="2026-01-01T00:00:00Z")
    newest = await _cite(db, person, "https://s/seam", archived_at="2026-03-01T00:00:00Z")
    r = await _lookup(client, read_key, [_item(person, "https://s/seam")])
    w = await client.post(
        f"/api/v1/citations/person/{person}/observations",
        headers={"X-API-Key": write_key},
        json={"citations": [{"url": "https://s/seam", "title": "again"}]},
    )
    sent = w.json()["results"][0]
    assert sent["disposition"] == "auto-attached"
    assert sent["attached_archived"] is True
    assert r.json()["results"][0]["citation_id"] == sent["citation_id"] == newest


async def test_an_active_row_wins_over_archived_twins(client, db, read_key, person):
    await _cite(db, person, "https://s/both", archived_at="2026-01-01T00:00:00Z")
    active = await _cite(db, person, "https://s/both")
    r = await _lookup(client, read_key, [_item(person, "https://s/both")])
    result = r.json()["results"][0]
    assert result["outcome"] == "cited"
    assert result["citation_id"] == active


# ── decision 3: no existence check on the entity ──


async def test_unknown_entity_id_answers_absent(client, read_key):
    r = await _lookup(client, read_key, [_item(generate_id(), "https://s/a")])
    assert r.status_code == 200, r.text
    assert r.json()["results"][0]["outcome"] == "absent"


# ── decision 4: validation is whole-request; duplicates answered each time ──


async def test_non_citable_entity_type_is_422(client, read_key, person):
    r = await _lookup(client, read_key, [_item(person, "https://s/a", entity_type="widget")])
    assert r.status_code == 422


async def test_field_not_citable_on_that_entity_type_is_422(client, read_key, person):
    """``title`` is citable on a role, not on a person (CITABLE_FIELDS)."""
    r = await _lookup(
        client,
        read_key,
        [_item(person, "https://s/ok"), _item(person, "https://s/a", field_name="title")],
    )
    assert r.status_code == 422


@pytest.mark.parametrize("url", [None, ""])
async def test_url_is_required(client, read_key, person, url):
    item = {"entity_type": "person", "entity_id": person}
    if url is not None:
        item["url"] = url
    r = await _lookup(client, read_key, [item])
    assert r.status_code == 422


async def test_empty_items_is_422(client, read_key):
    r = await _lookup(client, read_key, [])
    assert r.status_code == 422


async def test_cap_is_500_items(client, db, read_key, person):
    cid = await _cite(db, person, "https://s/cap")
    ok = await _lookup(client, read_key, [_item(person, "https://s/cap")] * 500)
    assert ok.status_code == 200, ok.text
    assert len(ok.json()["results"]) == 500
    assert {x["citation_id"] for x in ok.json()["results"]} == {cid}
    over = await _lookup(client, read_key, [_item(person, "https://s/cap")] * 501)
    assert over.status_code == 422


async def test_duplicate_items_are_answered_each_time(client, db, read_key, person):
    cid = await _cite(db, person, "https://s/dup")
    items = [
        _item(person, "https://s/dup"),
        _item(person, "https://s/n"),
        _item(person, "https://s/dup"),
    ]
    r = await _lookup(client, read_key, items)
    results = r.json()["results"]
    assert [x["outcome"] for x in results] == ["cited", "absent", "cited"]
    assert results[0]["citation_id"] == results[2]["citation_id"] == cid


# ── decision 5: citations:read; no conditional GET ──


async def test_write_scope_alone_is_403(client, write_key, person):
    r = await _lookup(client, write_key, [_item(person, "https://s/a")])
    assert r.status_code == 403


async def test_no_etag_on_the_answer(client, read_key, person):
    r = await _lookup(client, read_key, [_item(person, "https://s/a")])
    assert r.status_code == 200
    assert "etag" not in r.headers


# ── the read bucket ──


async def test_lookup_drains_the_read_bucket(client, read_key, person, monkeypatch):
    monkeypatch.setattr(rl, "_READ_REFILL_PER_S", 0.001)
    monkeypatch.setattr(rl, "_READ_BURST", 2)
    for _ in range(2):
        assert (await _lookup(client, read_key, [_item(person, "https://s/a")])).status_code == 200
    assert (await _lookup(client, read_key, [_item(person, "https://s/a")])).status_code == 429


async def test_an_exhausted_write_bucket_does_not_touch_the_lookup(
    client, read_key, person, monkeypatch
):
    monkeypatch.setattr(rl, "_WRITE_REFILL_PER_S", 0.001)
    monkeypatch.setattr(rl, "_WRITE_BURST", 1)
    write = f"/api/v1/citations/person/{person}/observations"
    await client.post(write, headers={"X-API-Key": read_key}, json={"citations": []})
    spent = await client.post(write, headers={"X-API-Key": read_key}, json={"citations": []})
    assert spent.status_code == 429  # the write bucket really is empty
    r = await _lookup(client, read_key, [_item(person, "https://s/a")])
    assert r.status_code == 200, r.text
