"""An ancillary write still changes its parent's detail ETag (#651 Keep, #327, #392).

The touch-parent triggers outlived the change outbox they used to feed: they
bump the parent's ``updated_at``, and every detail ETag is keyed on that column
(``make_etag``). This suite drives one write to each touch-triggered
ancillary table through raw SQL — the path an app-layer bump would miss — and
reads the parent's ETag back over the public API.

Committing variants (#288): ``now()`` is frozen inside one transaction, so the
rollback client could never see ``updated_at`` advance. Each test records what
it commits in ``committed_entities``, whose teardown purges it with every
ancillary row it owns (#819).
"""

import hashlib
import os
from collections.abc import Awaitable, Callable
from email.utils import parsedate_to_datetime

import pytest
import pytest_asyncio

from src.core.db import generate_id
from tests.db_utils import drop_committed_key

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture(loop_scope="session")
async def db(committing_db):
    return committing_db


@pytest_asyncio.fixture(loop_scope="session")
async def client(committing_client):
    return committing_client


@pytest_asyncio.fixture(loop_scope="session")
async def api_key(db):
    uid, kid = generate_id(), generate_id()
    raw_key = "pm_" + os.urandom(16).hex()
    await db.execute(
        "INSERT INTO app_users (id, email) VALUES ($1,$2)", uid, f"etag-{uid}@test.com"
    )
    await db.execute(
        "INSERT INTO api_keys (id, user_id, label, key_prefix, key_hash) VALUES ($1,$2,$3,$4,$5)",
        kid,
        uid,
        "Ancillary ETag Key",
        raw_key[:8],
        hashlib.sha256(raw_key.encode()).hexdigest(),
    )
    yield raw_key
    await drop_committed_key(db, kid, uid)


# ── parents: entity_type → (create, detail path) ─────────────────────────────
#
# A create returns ``(target_id, detail_id)``: the id the ancillary row names,
# and the id whose detail ETag must move. They differ only for the two citable
# sub-entities, whose citation trigger touches the owning entity instead. Each
# records what it commits in ``made`` after what it points at, so the reverse
# order ``committed_entities`` purges in deletes children first.


async def _org(db, made) -> str:
    oid = generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
    made.append(("organization", oid))
    return oid


async def _person(db, made) -> str:
    pid = generate_id()
    await db.execute("INSERT INTO people (id) VALUES ($1)", pid)
    made.append(("person", pid))
    return pid


async def _role(db, made) -> str:
    rid = generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title) VALUES ($1,$2,'Director')",
        rid,
        await _org(db, made),
    )
    made.append(("role", rid))
    return rid


async def _assignment(db, made) -> str:
    raid = generate_id()
    await db.execute(
        "INSERT INTO role_assignments (id, person_id, role_id, is_current) VALUES ($1,$2,$3,TRUE)",
        raid,
        await _person(db, made),
        await _role(db, made),
    )
    made.append(("role_assignment", raid))
    return raid


async def _jurisdiction(db, made) -> str:
    jid = generate_id()
    type_id = await db.fetchval("SELECT id FROM jurisdiction_types WHERE slug='state'")
    await db.execute(
        "INSERT INTO jurisdictions (id, slug, name, type_id) VALUES ($1,$2,$3,$4)",
        jid,
        f"etag-{jid}",
        f"ETag Probe {jid}",
        type_id,
    )
    made.append(("jurisdiction", jid))
    return jid


async def _person_name(db, made) -> tuple[str, str]:
    pid, nid = await _person(db, made), generate_id()
    await db.execute(
        "INSERT INTO person_names (id, person_id, name, name_type, is_canonical, visibility)"
        " VALUES ($1,$2,'ETag Probe','alias',FALSE,'public')",
        nid,
        pid,
    )
    return nid, pid


async def _org_event(db, made) -> tuple[str, str]:
    oid, eid = await _org(db, made), generate_id()
    founded = await db.fetchval("SELECT id FROM entity_event_types WHERE slug='founded'")
    await db.execute(
        "INSERT INTO entity_events (id, entity_type, entity_id, event_type_id, event_year)"
        " VALUES ($1,'organization',$2,$3,1970)",
        eid,
        oid,
        founded,
    )
    return eid, oid


def _itself(create: Callable[..., Awaitable[str]]) -> Callable[..., Awaitable[tuple[str, str]]]:
    """A top-level entity is both what the ancillary row names and whose ETag moves."""

    async def _create(db, made) -> tuple[str, str]:
        entity_id = await create(db, made)
        return entity_id, entity_id

    return _create


_PARENTS: dict[str, tuple[Callable[..., Awaitable[tuple[str, str]]], str]] = {
    "organization": (_itself(_org), "/api/v1/orgs/{}"),
    "person": (_itself(_person), "/api/v1/people/{}"),
    "role": (_itself(_role), "/api/v1/roles/{}"),
    "role_assignment": (_itself(_assignment), "/api/v1/assignments/{}"),
    "jurisdiction": (_itself(_jurisdiction), "/api/v1/jurisdictions/{}"),
    # Citable sub-entities: the citation trigger touches the owner (#319).
    "person_name": (_person_name, "/api/v1/people/{}"),
    "entity_event": (_org_event, "/api/v1/orgs/{}"),
}


# ── ancillary writes: one INSERT per touch-triggered table ───────────────────


async def _link(db, entity_type: str, entity_id: str) -> None:
    lt_id = await db.fetchval("SELECT id FROM link_types WHERE slug='website'")
    await db.execute(
        "INSERT INTO links (id, entity_type, entity_id, url, link_type_id) VALUES ($1,$2,$3,$4,$5)",
        generate_id(),
        entity_type,
        entity_id,
        f"https://example.gov/{entity_id}",
        lt_id,
    )


async def _contact(db, entity_type: str, entity_id: str) -> None:
    await db.execute(
        "INSERT INTO contact_methods (id, entity_type, entity_id, contact_type, value)"
        " VALUES ($1,$2,$3,'email',$4)",
        generate_id(),
        entity_type,
        entity_id,
        f"{entity_id.lower()}@example.gov",
    )


async def _identifier(db, entity_type: str, entity_id: str) -> None:
    type_id = await db.fetchval(
        "SELECT id FROM entity_identifier_types WHERE entity_type=$1 ORDER BY slug LIMIT 1",
        entity_type,
    )
    await db.execute(
        "INSERT INTO identifiers (id, entity_id, entity_identifier_type_id, value)"
        " VALUES ($1,$2,$3,$4)",
        generate_id(),
        entity_id,
        type_id,
        f"ETAG-{entity_id}",
    )


async def _address(db, entity_type: str, entity_id: str) -> None:
    aid = generate_id()
    await db.execute(
        "INSERT INTO addresses (id, address_line_1, city, region, postal_code, country)"
        " VALUES ($1,'123 Main St','Olympia','WA','98501','US')",
        aid,
    )
    await db.execute(
        "INSERT INTO entity_addresses (id, entity_type, entity_id, address_id, address_type)"
        " VALUES ($1,$2,$3,$4,'mailing')",
        generate_id(),
        entity_type,
        entity_id,
        aid,
    )


async def _citation(db, entity_type: str, entity_id: str) -> None:
    await db.execute(
        "INSERT INTO citations (id, entity_type, entity_id, url, title) VALUES ($1,$2,$3,$4,'t')",
        generate_id(),
        entity_type,
        entity_id,
        f"https://example.gov/src/{entity_id}",
    )


_ANCILLARY = {
    "links": _link,
    "contact_methods": _contact,
    "identifiers": _identifier,
    "entity_addresses": _address,
    "citations": _citation,
}

_TOP_LEVEL = ("organization", "person", "role", "role_assignment", "jurisdiction")

# Every touch-triggered ancillary table, on every parent its trigger dispatches
# to — which is every entity type the table's CHECK admits. ``identifiers`` has
# every top-level type since #808, ``entity_addresses`` no assignment ones; ``citations`` adds
# the two sub-entities its trigger resolves to their owner.
_CASES = [
    *(("links", t) for t in _TOP_LEVEL),
    *(("contact_methods", t) for t in _TOP_LEVEL),
    *(("identifiers", t) for t in _TOP_LEVEL),
    *(("entity_addresses", t) for t in ("organization", "person", "role", "jurisdiction")),
    *(("citations", t) for t in (*_TOP_LEVEL, "person_name", "entity_event")),
]


@pytest.mark.parametrize(("table", "entity_type"), _CASES)
async def test_ancillary_insert_changes_parent_etag(
    client, db, api_key, committed_entities, table, entity_type
):
    create, path = _PARENTS[entity_type]
    entity_id, detail_id = await create(db, committed_entities)
    url = path.format(detail_id)
    headers = {"X-API-Key": api_key}

    r1 = await client.get(url, headers=headers)
    assert r1.status_code == 200, r1.text
    etag1 = r1.headers["etag"]

    await db.execute("SELECT pg_sleep(0.002)")
    await _ANCILLARY[table](db, entity_type, entity_id)

    r2 = await client.get(url, headers=headers)
    assert r2.headers["etag"] != etag1, f"{table} on {entity_type} left the parent ETag unchanged"

    r3 = await client.get(url, headers={**headers, "If-None-Match": etag1})
    assert r3.status_code == 200


# ── the embedded role summary (#899) ─────────────────────────────────────────
#
# Not a touch trigger: no trigger on ``roles`` writes ``role_assignments``, so the
# assignment detail folds its role's ``updated_at`` into the ETag itself. A role
# rename or archive must still miss an old validator, or a client holding it
# gets a 304 over a stale ``role`` summary.


@pytest.mark.parametrize(
    ("change", "expect"),
    [
        ("title = 'Renamed Director'", {"title": "Renamed Director"}),
        ("archived_at = NOW()", {}),
    ],
    ids=["rename", "archive"],
)
async def test_role_change_changes_assignment_etag(
    client, db, api_key, committed_entities, change, expect
):
    # Inserted an hour stale (BEFORE UPDATE triggers don't fire on INSERT), so
    # the role's clock and the assignment's are seconds apart on the wire too.
    raid = generate_id()
    await db.execute(
        "INSERT INTO role_assignments (id, person_id, role_id, is_current, updated_at)"
        " VALUES ($1,$2,$3,TRUE, NOW() - INTERVAL '1 hour')",
        raid,
        await _person(db, committed_entities),
        await _role(db, committed_entities),
    )
    committed_entities.append(("role_assignment", raid))
    url = f"/api/v1/assignments/{raid}"
    headers = {"X-API-Key": api_key}

    r1 = await client.get(url, headers=headers)
    assert r1.status_code == 200, r1.text
    etag1 = r1.headers["etag"]

    await db.execute("SELECT pg_sleep(0.002)")
    role_id = r1.json()["role_id"]
    await db.execute(f"UPDATE roles SET {change} WHERE id = $1", role_id)  # noqa: S608 — fixed literals

    r2 = await client.get(url, headers={**headers, "If-None-Match": etag1})
    assert r2.status_code == 200, "a role change left the assignment ETag unchanged"
    role = r2.json()["role"]
    assert {k: role[k] for k in expect} == expect
    if change == "archived_at = NOW()":
        assert role["archived_at"] is not None
    # Last-Modified is informational (ETag-only revalidation) but must not
    # understate: the role wrote last, so its clock is the one served.
    role_clock = await db.fetchval("SELECT updated_at FROM roles WHERE id = $1", role_id)
    served = parsedate_to_datetime(r2.headers["last-modified"])
    assert served == role_clock.replace(microsecond=0)
