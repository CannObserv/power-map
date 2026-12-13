"""Tests for GET /api/v1/role-types (#268).

Public read catalog of the role_types classifier — the role-type vocabulary
producers attach to. Mirrors the link-types lookup endpoint.

Per-test markers (not a module-level ``pytestmark``): the DB-backed cases carry
``@pytest.mark.integration``; the keyless auth-reject case is a pure unit test
(``unit_client``, never touches the DB) so it runs in the fast suite.
"""

import hashlib
import os

import pytest
import pytest_asyncio

from src.core.db import generate_id


@pytest_asyncio.fixture(loop_scope="session")
async def api_key(db):
    """Insert a test app_user + api_key; yield raw_key; clean up."""
    uid = generate_id()
    kid = generate_id()
    raw_key = "pm_" + os.urandom(16).hex()
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
    await db.execute(
        "INSERT INTO app_users (id, email) VALUES ($1,$2)", uid, "roletypetest@test.com"
    )
    await db.execute(
        "INSERT INTO api_keys (id, user_id, label, key_prefix, key_hash) VALUES ($1,$2,$3,$4,$5)",
        kid,
        uid,
        "Role Type Test Key",
        raw_key[:8],
        key_hash,
    )
    return raw_key


@pytest.mark.integration
async def test_role_types_with_valid_key_returns_200(client, api_key):
    response = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
    assert response.status_code == 200


@pytest.mark.integration
async def test_role_types_response_has_data_list(client, api_key):
    response = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
    body = response.json()
    assert "data" in body
    assert isinstance(body["data"], list)
    # Unpaginated catalog — no meta envelope.
    assert "meta" not in body


@pytest.mark.integration
async def test_role_types_items_have_required_fields(client, api_key):
    response = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
    item = response.json()["data"][0]
    assert set(item) == {
        "id",
        "slug",
        "display_name",
        "expects_jurisdiction",
        "requires_qualifier",
        "forbids_qualifier",
        "occupancy",
    }
    assert isinstance(item["expects_jurisdiction"], bool)
    assert isinstance(item["requires_qualifier"], bool)
    assert isinstance(item["forbids_qualifier"], bool)


@pytest.mark.integration
async def test_role_types_at_large_office_is_positionless(client, api_key):
    """The #302 at-large seat is discoverable and flagged positionless.

    A producer reads this catalog to learn the vocabulary — the pair
    (requires_qualifier=False, forbids_qualifier=True) is what tells it the
    office takes no position at all, as distinct from state_senator's
    (False, False) "one per district, qualifier optional".
    """
    response = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
    by_slug = {r["slug"]: r for r in response.json()["data"]}
    at_large = by_slug["state_representative_at_large"]
    assert at_large["display_name"] == "State Representative (At-Large)"
    assert at_large["expects_jurisdiction"] is True
    assert at_large["requires_qualifier"] is False
    assert at_large["forbids_qualifier"] is True
    assert by_slug["state_senator"]["forbids_qualifier"] is False


@pytest.mark.integration
async def test_role_types_occupancy_tells_single_seats_from_shared(client, api_key):
    """#506: a producer reads which offices one person holds at a time.

    The qualifier pair says how a seat is named; ``occupancy`` says how many hold
    it. A senator's seat and a positioned House seat are ``single``; the at-large
    seat is ``shared`` (N concurrent holders on one role).
    """
    response = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
    by_slug = {r["slug"]: r for r in response.json()["data"]}
    assert by_slug["state_senator"]["occupancy"] == "single"
    assert by_slug["state_representative"]["occupancy"] == "single"
    assert by_slug["state_representative_at_large"]["occupancy"] == "shared"
    assert by_slug["committee_member"]["occupancy"] == "shared"


@pytest.mark.integration
async def test_role_types_seeded_offices_present_and_expect_jurisdiction(client, api_key):
    """The #261 seeded offices are present and flagged expects_jurisdiction=True."""
    response = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
    by_slug = {r["slug"]: r for r in response.json()["data"]}
    assert {"state_representative", "state_senator"} <= set(by_slug)
    assert by_slug["state_representative"]["display_name"] == "State Representative"
    assert by_slug["state_senator"]["expects_jurisdiction"] is True
    assert by_slug["state_representative"]["expects_jurisdiction"] is True


@pytest.mark.integration
async def test_role_types_member_elect_offices_mirror_their_seats(client, api_key):
    """#883: usa-wa#600's member-elect seats are in the catalog, flagged as their seats.

    A producer resolves a `seat-elect:` role by slug and has no way to add one (#302).
    """
    response = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
    by_slug = {r["slug"]: r for r in response.json()["data"]}
    flags = ("expects_jurisdiction", "requires_qualifier", "forbids_qualifier", "occupancy")
    for seat in ("state_representative", "state_senator"):
        elect = by_slug[f"{seat}_elect"]
        assert {f: elect[f] for f in flags} == {f: by_slug[seat][f] for f in flags}
    assert by_slug["state_senator_elect"]["display_name"] == "State Senator-elect"


@pytest.mark.integration
async def test_role_types_committee_officer_elect_offices_mirror_their_officers(client, api_key):
    """#1011: usa-wa#676's projected committee officers are in the catalog, flagged as
    the officers they project. A producer resolves the role by slug, with no way to add one (#302).
    """
    response = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
    by_slug = {r["slug"]: r for r in response.json()["data"]}
    flags = ("expects_jurisdiction", "requires_qualifier", "forbids_qualifier", "occupancy")
    for officer in (
        "committee_chair",
        "committee_vice_chair",
        "committee_ranking_member",
        "committee_assistant_ranking_member",
    ):
        elect = by_slug[f"{officer}_elect"]
        assert {f: elect[f] for f in flags} == {f: by_slug[officer][f] for f in flags}
        assert elect["display_name"] == f"{by_slug[officer]['display_name']}-elect"


@pytest.mark.integration
async def test_role_types_coarse_member_retired(client, api_key):
    """The #269 coarse `member` classifier is gone (#266).

    It conflated committee with party membership, so "all members" mixed the two.
    Split into committee_member + party_member and dropped from the catalog.
    """
    response = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
    by_slug = {r["slug"]: r for r in response.json()["data"]}
    assert "member" not in by_slug
    assert {"committee_member", "party_member"} <= set(by_slug)


@pytest.mark.integration
async def test_role_types_legislative_vocab_seeded(client, api_key):
    """The #266 legislative vocab is seeded, all non-jurisdictional.

    Coarse types (chamber_leader/chamber_officer/legislature_staff/party_member)
    and the committee positions all have expects_jurisdiction=False and
    requires_qualifier=False — none is a districted per-position seat.
    """
    response = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
    by_slug = {r["slug"]: r for r in response.json()["data"]}
    expected = {
        "chamber_leader": "Chamber Leader",
        "chamber_officer": "Chamber Officer",
        "committee_chair": "Committee Chair",
        "committee_vice_chair": "Committee Vice Chair",
        "committee_ranking_member": "Committee Ranking Member",
        "committee_assistant_ranking_member": "Committee Assistant Ranking Member",
        "committee_member": "Committee Member",
        "legislature_staff": "Legislative Staff",
        "party_member": "Party Member",
    }
    assert set(expected) <= set(by_slug)
    for slug, display_name in expected.items():
        assert by_slug[slug]["display_name"] == display_name
        assert by_slug[slug]["expects_jurisdiction"] is False
        assert by_slug[slug]["requires_qualifier"] is False


# The #303 organization vocabulary: (slug, display_name). Coarse functions, the
# org's own label carried by the free-text title (#266 rule 3).
_ORG_VOCAB = {
    "org_owner": "Organization Owner",
    "org_founder": "Organization Founder",
    "org_officer": "Organization Officer",
    "org_board_member": "Organization Board Member",
    "org_lobbyist": "Organization Lobbyist",
    "org_member": "Organization Member",
    "org_staff": "Organization Staff",
}


@pytest.mark.integration
async def test_role_types_org_vocab_seeded(client, api_key):
    """The #303 `org_*` vocabulary is discoverable before any producer emits it.

    role_types has no remote write path, so a producer learns these slugs only
    from this catalog. All seven are non-jurisdictional, take no qualifier
    policy, and make no single-holder claim (co-owners, co-CEOs, boards).
    `org_executive` is retired into `org_officer` (2026-11-29 revision).
    """
    response = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
    by_slug = {r["slug"]: r for r in response.json()["data"]}
    assert set(_ORG_VOCAB) <= set(by_slug)
    assert "org_executive" not in by_slug
    for slug, display_name in _ORG_VOCAB.items():
        row = by_slug[slug]
        assert row["display_name"] == display_name
        assert row["expects_jurisdiction"] is False
        assert row["requires_qualifier"] is False
        assert row["forbids_qualifier"] is False
        assert row["occupancy"] == "shared"


@pytest.mark.integration
async def test_role_types_requires_qualifier_seeded(client, api_key):
    """requires_qualifier (#273) is True only for per-position offices.

    House seats are per-position (Position 1/2) so `state_representative`
    requires a qualifier; a state senator (one per district) and a plain
    committee member do not.
    """
    response = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
    by_slug = {r["slug"]: r for r in response.json()["data"]}
    assert by_slug["state_representative"]["requires_qualifier"] is True
    assert by_slug["state_senator"]["requires_qualifier"] is False
    assert by_slug["committee_member"]["requires_qualifier"] is False


@pytest.mark.integration
async def test_role_types_non_structural_defaults_false(client, api_key, db):
    """A role_type inserted without the flag surfaces expects_jurisdiction=false (default)."""
    rid = generate_id()
    # Per-run-unique slug so a crash-orphaned row can never collide on the next
    # run's slug UNIQUE constraint.
    slug = f"cr_test_nonstructural_{rid[-8:].lower()}"
    await db.execute(
        "INSERT INTO role_types (id, slug, display_name) VALUES ($1,$2,$3)",
        rid,
        slug,
        "CR Test Non-Structural",
    )
    try:
        response = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
        by_slug = {r["slug"]: r for r in response.json()["data"]}
        assert slug in by_slug
        assert by_slug[slug]["expects_jurisdiction"] is False
    finally:
        await db.execute("DELETE FROM role_types WHERE id=$1", rid)


@pytest.mark.integration
async def test_role_types_sorted_by_slug(client, api_key):
    response = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
    slugs = [r["slug"] for r in response.json()["data"]]
    assert slugs == sorted(slugs)


def test_role_types_without_key_returns_403(unit_client):
    response = unit_client.get("/api/v1/role-types")
    assert response.status_code == 403


@pytest.mark.integration
async def test_role_types_with_invalid_key_returns_401(client):
    response = await client.get("/api/v1/role-types", headers={"X-API-Key": "pm_invalid"})
    assert response.status_code == 401


# ── conditional GET (#392) ────────────────────────────────────────────────────


@pytest.mark.integration
async def test_role_types_etag_round_trips_to_304(client, api_key):
    first = await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})
    assert first.status_code == 200
    etag = first.headers["etag"]

    r = await client.get(
        "/api/v1/role-types", headers={"X-API-Key": api_key, "If-None-Match": etag}
    )
    assert r.status_code == 304
    assert r.content == b""
    assert r.headers["vary"] == "X-API-Key"
    assert "last-modified" not in r.headers


@pytest.mark.integration
async def test_role_types_etag_changes_on_in_place_edit(client, db, api_key):
    """The governed vocabulary churns by design (#266) — renames must invalidate."""
    before = (await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})).headers[
        "etag"
    ]
    await db.execute(
        "UPDATE role_types SET display_name = display_name || ' (renamed)'"
        " WHERE id = (SELECT id FROM role_types ORDER BY slug LIMIT 1)"
    )
    after = await client.get(
        "/api/v1/role-types", headers={"X-API-Key": api_key, "If-None-Match": before}
    )
    assert after.status_code == 200, "in-place rename still revalidated as unchanged"


@pytest.mark.integration
async def test_role_types_etag_changes_on_flag_flip(client, db, api_key):
    """`requires_qualifier` is enforced (#273) — a flag flip changes the contract."""
    before = (await client.get("/api/v1/role-types", headers={"X-API-Key": api_key})).headers[
        "etag"
    ]
    await db.execute(
        "UPDATE role_types SET requires_qualifier = NOT requires_qualifier"
        " WHERE id = (SELECT id FROM role_types ORDER BY slug LIMIT 1)"
    )
    after = await client.get(
        "/api/v1/role-types", headers={"X-API-Key": api_key, "If-None-Match": before}
    )
    assert after.status_code == 200
