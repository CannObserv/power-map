"""#467: a merge must preserve assignment identity and tombstone what it deletes.

Merging an org used to migrate the loser role's assignments by INSERT-a-copy +
DELETE-the-original, reminting every ULID, and hard-deleted the loser's roles and
assignments without a tombstone. A producer holding `pm_assignment_id` anchors saw
its rows 404 with nothing to explain it.

The contract these tests pin:

1. a non-colliding assignment keeps its **id** across every merge path;
2. every role / role_assignment a merge hard-deletes gets a `deleted_entities`
   row carrying `merged_into` = the survivor, so its detail GET answers `410` +
   `merged_into` (#607) — a rebind, not a bare drop;
3. every producer anchor naming a row the merge deletes follows it to the
   survivor (#919): the applier reads the live crosswalk, not the tombstones, so
   an anchor left on the deleted id reads `stale` and blocks every `--execute`.

(A third clause, "subscriptions follow the entity", retired with ``GET /changes``
in #502.)
"""

import hashlib
import os
from datetime import date

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from src.api.admin.deps import get_db
from src.api.main import app
from src.core.db import generate_id
from src.core.ingestion.crosswalk import IN_SCOPE, PRODUCER_SOURCE

pytestmark = [
    pytest.mark.integration,
]

AUTH_HEADERS = {
    "X-ExeDev-UserID": "usr_test",
    "X-ExeDev-Email": "admin@test.com",
}


@pytest_asyncio.fixture(loop_scope="session")
async def db(db_pool):
    """Pool-acquired connection wrapped in a rolled-back transaction."""
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


@pytest_asyncio.fixture(loop_scope="session")
async def client(db):
    async def _get_db_override():
        yield db

    app.dependency_overrides[get_db] = _get_db_override
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", follow_redirects=True
    ) as c:
        yield c
    app.dependency_overrides.pop(get_db, None)


@pytest_asyncio.fixture(loop_scope="session")
async def api_key_id(db):
    """Insert an app_user + api_key; return the api_key_id."""
    uid, kid = generate_id(), generate_id()
    raw_key = "pm_" + os.urandom(16).hex()
    await db.execute("INSERT INTO app_users (id, email) VALUES ($1, $2)", uid, "m467@test.com")
    await db.execute(
        "INSERT INTO api_keys (id, user_id, label, key_prefix, key_hash) VALUES ($1,$2,$3,$4,$5)",
        kid,
        uid,
        "Merge Signals",
        raw_key[:8],
        hashlib.sha256(raw_key.encode()).hexdigest(),
    )
    return kid


async def _org(db, name):
    oid = generate_id()
    await db.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
    await db.execute(
        "INSERT INTO organization_names (id, organization_id, name, is_canonical)"
        " VALUES ($1, $2, $3, TRUE)",
        generate_id(),
        oid,
        name,
    )
    return oid


async def _role(db, org_id, title="Member"):
    rid = generate_id()
    await db.execute(
        "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, $3)", rid, org_id, title
    )
    return rid


async def _person(db, name="Merge Signals Person"):
    pid = generate_id()
    await db.execute("INSERT INTO people (id) VALUES ($1)", pid)
    await db.execute(
        "INSERT INTO person_names (id, person_id, name, is_canonical) VALUES ($1, $2, $3, TRUE)",
        generate_id(),
        pid,
        name,
    )
    return pid


async def _assign(db, person_id, role_id, start, source_key_id=None):
    """`start` is an ISO date string; asyncpg wants a real `date`."""
    aid = generate_id()
    await db.execute(
        "INSERT INTO role_assignments (id, person_id, role_id, start_date, source_key_id)"
        " VALUES ($1, $2, $3, $4, $5)",
        aid,
        person_id,
        role_id,
        date.fromisoformat(start),
        source_key_id,
    )
    return aid


async def _tombstone(db, entity_type, entity_id):
    return await db.fetchrow(
        "SELECT merged_into FROM deleted_entities WHERE entity_type=$1 AND entity_id=$2",
        entity_type,
        entity_id,
    )


# ---------------------------------------------------------------------------
# 1. Identity preservation — the incident itself
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("submit_pairs", [True, False], ids=["role_pairs", "safeguard"])
async def test_org_merge_repoints_non_colliding_assignment_keeping_its_id(
    client, db, api_key_id, submit_pairs
):
    """A loser assignment with no winner-side twin keeps its ULID and provenance.

    Both conflict-resolution blocks in `_execute_merge` are covered: the explicit
    `merge_role_pairs` one and the safeguard that catches unsubmitted conflicts.
    """
    win_org, lose_org = await _org(db, "Transportation Cmte"), await _org(db, "Cmte on Transp")
    win_role, lose_role = await _role(db, win_org), await _role(db, lose_org)
    person = await _person(db)
    # Winner-side row exists on the SAME role title but a different tenure, so the
    # role titles collide while the assignments do not.
    await _assign(db, await _person(db, "Sitting Member"), win_role, "2021-01-01")
    historical = await _assign(db, person, lose_role, "1999-01-01", source_key_id=api_key_id)

    data = {"merge_role_pairs": f"{win_role}:{lose_role}"} if submit_pairs else {}
    response = await client.post(
        f"/admin/orgs/{win_org}/merge-with/{lose_org}/",
        data=data,
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )
    assert response.status_code == 303

    row = await db.fetchrow(
        "SELECT role_id, source_key_id FROM role_assignments WHERE id=$1", historical
    )
    assert row is not None, "assignment id was reminted — producer anchors break"
    assert row["role_id"] == win_role
    assert row["source_key_id"] == api_key_id


async def test_org_merge_repoints_archived_assignment_keeping_its_id(client, db):
    """Archived loser assignments re-point too — a retracted tenure keeps its anchor."""
    win_org, lose_org = await _org(db, "Archived Win"), await _org(db, "Archived Lose")
    win_role, lose_role = await _role(db, win_org), await _role(db, lose_org)
    person = await _person(db)
    retracted = await _assign(db, person, lose_role, "2005-01-01")
    await db.execute("UPDATE role_assignments SET archived_at=NOW() WHERE id=$1", retracted)

    response = await client.post(
        f"/admin/orgs/{win_org}/merge-with/{lose_org}/",
        data={"merge_role_pairs": f"{win_role}:{lose_role}"},
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert await db.fetchval("SELECT role_id FROM role_assignments WHERE id=$1", retracted) == (
        win_role
    )


# ---------------------------------------------------------------------------
# 2. Tombstones — the notification gap
# ---------------------------------------------------------------------------


async def test_org_merge_tombstones_dropped_duplicate_assignment(client, db):
    """A genuine (person, role, start) collision is still dropped — but announced."""
    win_org, lose_org = await _org(db, "Dup Win"), await _org(db, "Dup Lose")
    win_role, lose_role = await _role(db, win_org), await _role(db, lose_org)
    person = await _person(db)
    survivor = await _assign(db, person, win_role, "2020-01-01")
    dropped = await _assign(db, person, lose_role, "2020-01-01")

    response = await client.post(
        f"/admin/orgs/{win_org}/merge-with/{lose_org}/",
        data={"merge_role_pairs": f"{win_role}:{lose_role}"},
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert await db.fetchval("SELECT id FROM role_assignments WHERE id=$1", dropped) is None

    tomb = await _tombstone(db, "role_assignment", dropped)
    assert tomb is not None, "dropped assignment vanished with no tombstone"
    assert tomb["merged_into"] == survivor


async def test_org_merge_carries_the_loser_roles_identifier_to_its_pair(client, db):
    """#808: `_absorb_role` re-homes the loser role's identifiers before deleting it.

    Without the re-home, #630's trg_roles_identifiers refuses the delete and the
    whole merge fails.
    """
    win_org, lose_org = await _org(db, "Ident Win"), await _org(db, "Ident Lose")
    win_role, lose_role = await _role(db, win_org), await _role(db, lose_org)
    iid = generate_id()
    await db.execute(
        "INSERT INTO identifiers (id, entity_id, entity_identifier_type_id, value)"
        " SELECT $1, $2, id, '01SITEROLE' FROM entity_identifier_types"
        " WHERE slug = 'role_cannabis_observer'",
        iid,
        lose_role,
    )

    response = await client.post(
        f"/admin/orgs/{win_org}/merge-with/{lose_org}/",
        data={"merge_role_pairs": f"{win_role}:{lose_role}"},
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert await db.fetchval("SELECT id FROM roles WHERE id=$1", lose_role) is None
    assert await db.fetchval("SELECT entity_id FROM identifiers WHERE id=$1", iid) == win_role


async def test_org_merge_tombstones_emptied_loser_role(client, db):
    """The loser role is hard-deleted; its tombstone names the role that replaced it."""
    win_org, lose_org = await _org(db, "Role Tomb Win"), await _org(db, "Role Tomb Lose")
    win_role, lose_role = await _role(db, win_org), await _role(db, lose_org)

    response = await client.post(
        f"/admin/orgs/{win_org}/merge-with/{lose_org}/",
        data={"merge_role_pairs": f"{win_role}:{lose_role}"},
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert await db.fetchval("SELECT id FROM roles WHERE id=$1", lose_role) is None

    tomb = await _tombstone(db, "role", lose_role)
    assert tomb is not None, "loser role vanished with no tombstone"
    assert tomb["merged_into"] == win_role


async def test_role_merge_tombstones_and_preserves_ids(client, db):
    """The org-detail role-merge route owes the same tombstones (#467)."""
    org = await _org(db, "Role Merge Signals Org")
    # Same-org role merge is not title-scoped: two distinct titles collapse into one.
    win_role, lose_role = await _role(db, org, "Chair"), await _role(db, org, "Chairman")
    person = await _person(db)
    survivor = await _assign(db, person, win_role, "2020-01-01")
    dropped = await _assign(db, person, lose_role, "2020-01-01")
    kept = await _assign(db, await _person(db, "Other"), lose_role, "2018-01-01")

    response = await client.post(
        f"/admin/orgs/{org}/roles/{win_role}/merge/{lose_role}/",
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert await db.fetchval("SELECT role_id FROM role_assignments WHERE id=$1", kept) == win_role

    assert (await _tombstone(db, "role_assignment", dropped))["merged_into"] == survivor
    assert (await _tombstone(db, "role", lose_role))["merged_into"] == win_role


async def test_person_merge_tombstones_dropped_duplicate_assignment(client, db):
    """Person merge drops (role, start) collisions — announce them too (#467)."""
    org = await _org(db, "Person Merge Signals Org")
    role = await _role(db, org)
    winner, loser = await _person(db, "Jane A Doe"), await _person(db, "Jane Doe")
    survivor = await _assign(db, winner, role, "2020-01-01")
    dropped = await _assign(db, loser, role, "2020-01-01")

    response = await client.post(
        f"/admin/people/{winner}/merge-with/{loser}/",
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert (await _tombstone(db, "role_assignment", dropped))["merged_into"] == survivor


# ---------------------------------------------------------------------------
# 3. Blast radius is stated before the merge, not after
# ---------------------------------------------------------------------------


async def test_merge_preview_reports_assignment_blast_radius(client, db):
    """The preview modal states how many assignments move and how many collapse."""
    win_org, lose_org = await _org(db, "Preview Win"), await _org(db, "Preview Lose")
    win_role, lose_role = await _role(db, win_org), await _role(db, lose_org)
    shared = await _person(db, "Shared Member")
    await _assign(db, shared, win_role, "2020-01-01")
    await _assign(db, shared, lose_role, "2020-01-01")  # collides → dropped
    await _assign(db, await _person(db, "Historic A"), lose_role, "1999-01-01")
    await _assign(db, await _person(db, "Historic B"), lose_role, "2001-01-01")

    response = await client.get(
        f"/admin/orgs/{win_org}/merge-preview/{lose_org}/",
        headers=AUTH_HEADERS,
    )
    assert response.status_code == 200
    assert "2 role assignments" in response.text
    assert "1 duplicate role assignment" in response.text


# ---------------------------------------------------------------------------
# 4. `merge_role_pairs` is form input — it may not name arbitrary roles
# ---------------------------------------------------------------------------


async def test_merge_role_pairs_outside_the_org_pair_are_ignored(client, db, api_key_id):
    """A pair naming a role from neither org must not delete it or tombstone it.

    `_absorb_role` hard-deletes the loser role it is handed and tombstones it
    `merged_into=…`. Since the pairs arrive as unvalidated form input, an
    unfiltered list lets a manipulated submit both destroy an unrelated role and
    point its id's `410` at a false survivor (#607).
    """
    win_org, lose_org = await _org(db, "Scoped Win"), await _org(db, "Scoped Lose")
    win_role = await _role(db, win_org)
    bystander_org = await _org(db, "Bystander Org")
    bystander_role = await _role(db, bystander_org, "Treasurer")
    keeper = await _assign(db, await _person(db), bystander_role, "2019-01-01")

    response = await client.post(
        f"/admin/orgs/{win_org}/merge-with/{lose_org}/",
        data={"merge_role_pairs": f"{win_role}:{bystander_role}"},
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )
    assert response.status_code == 303

    assert await db.fetchval("SELECT id FROM roles WHERE id=$1", bystander_role) == bystander_role
    assert await db.fetchval("SELECT role_id FROM role_assignments WHERE id=$1", keeper) == (
        bystander_role
    )
    assert await _tombstone(db, "role", bystander_role) is None


async def test_merge_role_pairs_naming_an_archived_role_are_ignored(client, db):
    """An archived loser role survives a merge — a crafted pair must not change that.

    The bulk `UPDATE roles SET organization_id` re-parents archived roles onto the
    winner, so an archived role is data the merge preserves. Scoping the submitted
    pairs by org alone lets a crafted submit delete one anyway and publish a
    `role/deleted merged_into=…` for a role that never conflicted with anything.
    The preview only ever offers active conflicts (`r_l.archived_at IS NULL`).
    """
    win_org, lose_org = await _org(db, "Arch Scope Win"), await _org(db, "Arch Scope Lose")
    win_role = await _role(db, win_org)
    retired_role = await _role(db, lose_org, "Retired Seat")
    await db.execute("UPDATE roles SET archived_at=NOW() WHERE id=$1", retired_role)

    response = await client.post(
        f"/admin/orgs/{win_org}/merge-with/{lose_org}/",
        data={"merge_role_pairs": f"{win_role}:{retired_role}"},
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )
    assert response.status_code == 303

    row = await db.fetchrow("SELECT organization_id FROM roles WHERE id=$1", retired_role)
    assert row is not None, "archived role destroyed by an out-of-scope pair"
    assert row["organization_id"] == win_org, "archived role should re-parent, not vanish"
    assert await _tombstone(db, "role", retired_role) is None


# ---------------------------------------------------------------------------
# 5. Curator overrides follow the entity (#514)
#
# `curation_overlay` is keyed on (entity_type, entity_id) with no FK, and the
# mapping layer joins it on the surviving pm_id — so an override left on a
# merged-away id stops applying without a word. Every merge path carries it
# wherever it tombstones a loser; the sweep holds the paths to that.
# ---------------------------------------------------------------------------


async def _override(db, entity_type, entity_id, field, value):
    await db.execute(
        "INSERT INTO curation_overlay (id, entity_type, entity_id, field, value)"
        " VALUES ($1, $2, $3, $4, $5)",
        generate_id(),
        entity_type,
        entity_id,
        field,
        value,
    )


async def _override_owner(db, entity_type, field, value):
    return await db.fetchval(
        "SELECT entity_id FROM curation_overlay WHERE entity_type=$1 AND field=$2 AND value=$3",
        entity_type,
        field,
        value,
    )


async def test_person_merge_carries_person_and_dropped_assignment_overrides(client, db):
    org = await _org(db, "Overlay Person Org")
    role = await _role(db, org)
    winner, loser = await _person(db, "Grace B Hopper"), await _person(db, "Grace Hopper")
    survivor = await _assign(db, winner, role, "2020-01-01")
    dropped = await _assign(db, loser, role, "2020-01-01")
    await _override(db, "person", loser, "name", "Grace Brewster Hopper")
    await _override(db, "assignment", dropped, "end_date", "2021-06-30")

    response = await client.post(
        f"/admin/people/{winner}/merge-with/{loser}/",
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert await _override_owner(db, "person", "name", "Grace Brewster Hopper") == winner
    assert await _override_owner(db, "assignment", "end_date", "2021-06-30") == survivor


async def test_org_merge_carries_org_role_and_dropped_assignment_overrides(client, db):
    win_org, lose_org = await _org(db, "Overlay Win"), await _org(db, "Overlay Lose")
    win_role, lose_role = await _role(db, win_org), await _role(db, lose_org)
    person = await _person(db)
    survivor = await _assign(db, person, win_role, "2020-01-01")
    dropped = await _assign(db, person, lose_role, "2020-01-01")
    await _override(db, "organization", lose_org, "acronym", "OVL")
    await _override(db, "role", lose_role, "title", "Overlay Member")
    await _override(db, "assignment", dropped, "end_date", "2022-01-31")

    response = await client.post(
        f"/admin/orgs/{win_org}/merge-with/{lose_org}/",
        data={"merge_role_pairs": f"{win_role}:{lose_role}"},
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert await _override_owner(db, "organization", "acronym", "OVL") == win_org
    assert await _override_owner(db, "role", "title", "Overlay Member") == win_role
    assert await _override_owner(db, "assignment", "end_date", "2022-01-31") == survivor


async def test_role_merge_carries_role_and_dropped_assignment_overrides(client, db):
    org = await _org(db, "Overlay Role Org")
    win_role, lose_role = await _role(db, org, "Chair"), await _role(db, org, "Chairman")
    person = await _person(db)
    survivor = await _assign(db, person, win_role, "2020-01-01")
    dropped = await _assign(db, person, lose_role, "2020-01-01")
    await _override(db, "role", lose_role, "title", "Chair (curated)")
    await _override(db, "assignment", dropped, "end_date", "2023-12-31")

    response = await client.post(
        f"/admin/orgs/{org}/roles/{win_role}/merge/{lose_role}/",
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert await _override_owner(db, "role", "title", "Chair (curated)") == win_role
    assert await _override_owner(db, "assignment", "end_date", "2023-12-31") == survivor


async def test_org_merge_repoints_a_childs_parent_pin_to_the_survivor(client, db):
    """#498: a parent_id pin holds an org id. The merge moves the child's live parent
    to the survivor and deletes the loser; a pin still naming the loser would have
    the applier re-parent the child under a row that no longer exists."""
    win_org, lose_org = await _org(db, "Parent Pin Win"), await _org(db, "Parent Pin Lose")
    child = await _org(db, "Parent Pin Child")
    await db.execute("UPDATE organizations SET parent_id=$1 WHERE id=$2", lose_org, child)
    await _override(db, "organization", child, "parent_id", lose_org)

    response = await client.post(
        f"/admin/orgs/{win_org}/merge-with/{lose_org}/",
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )

    assert response.status_code == 303
    live = await db.fetchval("SELECT parent_id FROM organizations WHERE id=$1", child)
    pinned = await db.fetchval(
        "SELECT value FROM curation_overlay"
        " WHERE entity_id=$1 AND field='parent_id' AND archived_at IS NULL",
        child,
    )
    assert live == pinned == win_org


# ---------------------------------------------------------------------------
# 6. Producer anchors follow the survivor (#919)
# ---------------------------------------------------------------------------

_ANCHOR_TABLE = {
    "person": "people",
    "organization": "organizations",
    "role": "roles",
    "assignment": "role_assignments",
}


async def _anchor(db, kind, pm_id):
    """A live producer anchor on ``pm_id``; returns its producer id."""
    producer_id = generate_id()
    await db.execute(
        "INSERT INTO producer_crosswalk"
        " (id, source, kind, producer_id, exported_pm_id, pm_id, resolution)"
        " VALUES ($1, $2, $3, $4, $5, $5, 'live')",
        generate_id(),
        PRODUCER_SOURCE,
        kind,
        producer_id,
        pm_id,
    )
    return producer_id


async def _anchor_state(db, producer_id):
    row = await db.fetchrow(
        "SELECT exported_pm_id, pm_id, resolution FROM producer_crosswalk WHERE producer_id=$1",
        producer_id,
    )
    return tuple(row)


async def _dangling(db, producer_ids):
    """Anchors in the applier's scope whose row is gone: what a dry run reads `stale`."""
    out = []
    for producer_id in producer_ids:
        kind, pm_id, resolution = await db.fetchrow(
            "SELECT kind, pm_id, resolution FROM producer_crosswalk WHERE producer_id=$1",
            producer_id,
        )
        exists = await db.fetchval(
            f"SELECT EXISTS (SELECT 1 FROM {_ANCHOR_TABLE[kind]} WHERE id=$1)", pm_id
        )
        if resolution in IN_SCOPE and not exists:
            out.append((kind, pm_id))
    return out


async def test_role_merge_repoints_the_anchors_of_every_row_it_deletes(client, db):
    org = await _org(db, "Anchor Role Merge Org")
    win_role, lose_role = await _role(db, org, "Chair"), await _role(db, org, "Chairman")
    person = await _person(db)
    survivor = await _assign(db, person, win_role, "2020-01-01")
    dropped = await _assign(db, person, lose_role, "2020-01-01")
    role_anchor = await _anchor(db, "role", lose_role)
    ra_anchor = await _anchor(db, "assignment", dropped)

    response = await client.post(
        f"/admin/orgs/{org}/roles/{win_role}/merge/{lose_role}/",
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert await _anchor_state(db, role_anchor) == (lose_role, win_role, "merged")
    assert await _anchor_state(db, ra_anchor) == (dropped, survivor, "merged")
    assert await _dangling(db, [role_anchor, ra_anchor]) == []


async def test_org_merge_repoints_the_anchors_of_every_row_it_deletes(client, db):
    win_org, lose_org = await _org(db, "Anchor Win"), await _org(db, "Anchor Lose")
    win_role, lose_role = await _role(db, win_org), await _role(db, lose_org)
    person = await _person(db)
    survivor = await _assign(db, person, win_role, "2020-01-01")
    dropped = await _assign(db, person, lose_role, "2020-01-01")
    org_anchor = await _anchor(db, "organization", lose_org)
    role_anchor = await _anchor(db, "role", lose_role)
    ra_anchor = await _anchor(db, "assignment", dropped)

    response = await client.post(
        f"/admin/orgs/{win_org}/merge-with/{lose_org}/",
        data={"merge_role_pairs": f"{win_role}:{lose_role}"},
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert await _anchor_state(db, org_anchor) == (lose_org, win_org, "merged")
    assert await _anchor_state(db, role_anchor) == (lose_role, win_role, "merged")
    assert await _anchor_state(db, ra_anchor) == (dropped, survivor, "merged")
    assert await _dangling(db, [org_anchor, role_anchor, ra_anchor]) == []


async def test_person_merge_repoints_the_anchors_of_every_row_it_deletes(client, db):
    org = await _org(db, "Anchor Person Merge Org")
    role = await _role(db, org)
    winner, loser = await _person(db, "Anchor A Doe"), await _person(db, "Anchor Doe")
    survivor = await _assign(db, winner, role, "2020-01-01")
    dropped = await _assign(db, loser, role, "2020-01-01")
    person_anchor = await _anchor(db, "person", loser)
    ra_anchor = await _anchor(db, "assignment", dropped)

    response = await client.post(
        f"/admin/people/{winner}/merge-with/{loser}/",
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert await _anchor_state(db, person_anchor) == (loser, winner, "merged")
    assert await _anchor_state(db, ra_anchor) == (dropped, survivor, "merged")
    assert await _dangling(db, [person_anchor, ra_anchor]) == []


async def test_role_merge_into_itself_is_refused(client, db):
    """CR 1: the merge POST refuses a self-merge, as its preview does."""
    org = await _org(db, "Self Merge Org")
    role = await _role(db, org, "Chair")
    kept = await _assign(db, await _person(db), role, "2020-01-01")

    response = await client.post(
        f"/admin/orgs/{org}/roles/{role}/merge/{role}/",
        headers=AUTH_HEADERS,
        follow_redirects=False,
    )

    assert response.status_code == 400
    assert await db.fetchval("SELECT role_id FROM role_assignments WHERE id=$1", kept) == role
