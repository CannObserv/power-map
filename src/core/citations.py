"""Citation write logic — source provenance for a fact (#319).

A citation is human-checkable evidence (url / title / excerpt / accessed_at)
attached to an entity or one of its fields. Distinct from the actor / ingestion /
confidence provenance axes; curated, observable, retractable.

**Identity** = ``(entity_type, entity_id, field_name, url)`` with
``NULLS NOT DISTINCT`` (active rows) — so a NULL ``url`` is one distinct slot:
at most one URL-less citation per ``(entity, field)``. ``title`` / ``excerpt`` /
``accessed_at`` are mutable payload, never identity.

Mirrors the events model (#321/#322):

- **observe** (default) — no ``pm_citation_id`` → match identity → refine that
  active row in place (diff-before-write no-op → ``auto-attached``) else create
  (``new``); ``pm_citation_id`` → id-addressed refine (identity immutable).
- **retract** — ``op="retract"`` archives the id-addressed row (``archived_at``,
  never hard-delete); already-archived is a no-op; anti-resurrection: re-observing
  retracted content auto-attaches to the archived row rather than reviving it.

``field_name`` (non-NULL) is validated against :data:`CITABLE_FIELDS`.

Two transports (like events): :func:`write_citations` is all-or-nothing (embedded
on a parent observation); :func:`apply_citation_observations` is partial-success
(the citation-native surface — per-claim savepoint + disposition + reason slug).
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

import asyncpg

from src.core.db import generate_id
from src.core.logging import get_logger
from src.core.observation import ObservationRejected
from src.core.refusals import ObservationReasonCode

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

# Single source of truth for citable entity types + their existence-check table.
# CITABLE_ENTITY_TYPES derives from the keys; the orphan audit in
# ancillary_migrate imports this same map (no duplicate that can drift, #319 CR).
# person_names is queried by id only (no visibility filter): a legal_only/hidden
# name is still citable and no display is performed (allow-listed in
# tests/core/test_visible_names_filter.py).
CITABLE_ENTITY_TABLES: dict[str, str] = {
    "organization": "organizations",
    "person": "people",
    "role": "roles",
    "role_assignment": "role_assignments",
    "jurisdiction": "jurisdictions",
    "person_name": "person_names",
    "entity_event": "entity_events",
}

CITABLE_ENTITY_TYPES = frozenset(CITABLE_ENTITY_TABLES)

# Per-entity-type field allowlist (#319). field_name NULL is always allowed
# (a whole-entity citation); a non-NULL field_name outside its entity's set is
# rejected ``citable_field_unknown`` — prevents a typo'd field from stranding a
# citation that renders against no column. Governed like role-types (#266) /
# statuses (#306): conservative, grows as real citation targets emerge.
CITABLE_FIELDS: dict[str, frozenset[str]] = {
    "organization": frozenset({"notes"}),
    "person": frozenset({"notes"}),
    "role": frozenset({"title", "notes"}),
    "role_assignment": frozenset({"start_date", "end_date", "is_current", "notes"}),
    "jurisdiction": frozenset({"notes"}),
    "person_name": frozenset({"name"}),
    "entity_event": frozenset({"date", "place", "notes"}),
}


class CitationDisposition(StrEnum):
    """Per-claim outcome of a citation observation (#319)."""

    NEW = "new"
    AUTO_ATTACHED = "auto-attached"  # identity match no-op / anti-resurrection / already-retracted
    UPDATED = "updated"  # refine-in-place changed mutable payload
    RETRACTED = "retracted"  # op=retract archived the row
    REJECTED = "rejected"


class CitationRejectReason(StrEnum):
    """Machine-readable citation rejection reasons (#319).

    Transient (self-heals on a later cycle, ordering-tolerance): ``entity_unresolved``.
    All others terminal.
    """

    ENTITY_UNRESOLVED = "entity_unresolved"  # transient
    IDENTITY_IMMUTABLE = "identity_immutable"
    CITATION_NOT_FOUND = "citation_not_found"
    PROVENANCE_CONFLICT = "provenance_conflict"
    CITABLE_FIELD_UNKNOWN = "citable_field_unknown"
    MISSING_REQUIRED_FIELD = "missing_required_field"
    INVALID = "invalid"


@dataclass(frozen=True)
class CitationResult:
    """Outcome of applying one citation claim; the writer's per-claim return unit."""

    disposition: CitationDisposition
    citation_id: str | None = None
    reason: str | None = None  # CitationRejectReason slug on REJECTED, else None
    # #477: the AUTO_ATTACHED match was an *archived* row — the anti-resurrection
    # dedup, or a retract re-emitted against an already-archived citation.
    attached_archived: bool = False


@dataclass
class CitationClaim:
    """One citation claim (transport-agnostic input to the writers).

    ``entity_type`` / ``entity_id`` (the citation *target*) are passed to the
    writer, not carried here. ``op`` is ``observe`` (default) or ``retract``.
    """

    field_name: str | None = None
    url: str | None = None
    title: str | None = None
    excerpt: str | None = None
    accessed_at: datetime | None = None
    op: str = "observe"
    pm_citation_id: str | None = None


def claims_from(items: Iterable) -> list[CitationClaim]:
    """Map wire citation items onto claims, field for field.

    ``items`` is anything carrying a claim's attributes — the API's
    ``CitationObservationItem``, which core never imports. One mapping for every
    transport: the native endpoint, an observation's ``citations[]``, and a
    person name's own (#845).
    """
    return [
        CitationClaim(
            field_name=c.field_name,
            url=c.url,
            title=c.title,
            excerpt=c.excerpt,
            accessed_at=c.accessed_at,
            op=c.op,
            pm_citation_id=c.pm_citation_id,
        )
        for c in items
    ]


class _CitationRejected(Exception):
    """Internal: a per-claim domain rejection carrying a CitationRejectReason slug."""

    def __init__(self, reason: CitationRejectReason) -> None:
        self.reason = reason
        super().__init__(reason)


class _SavepointRollback(Exception):
    """Internal: unwind a per-claim savepoint once its result is decided."""

    def __init__(self, result: CitationResult) -> None:
        self.result = result
        super().__init__()


async def _citable_entity_exists(conn, entity_type: str, entity_id: str) -> bool:
    """True if the citation target resolves to a live row of the given kind."""
    table = CITABLE_ENTITY_TABLES[entity_type]
    return bool(await conn.fetchval(f"SELECT 1 FROM {table} WHERE id=$1", entity_id))


def _claim_payload(claim: CitationClaim) -> dict:
    return {"title": claim.title, "excerpt": claim.excerpt, "accessed_at": claim.accessed_at}


async def _apply_one_citation(
    conn: asyncpg.Connection,
    entity_type: str,
    entity_id: str,
    key_id: str | None,
    claim: CitationClaim,
) -> CitationResult:
    """Apply one citation claim; return its outcome (never raises for a domain
    rejection — those come back as ``CitationResult(REJECTED, reason=...)``)."""
    if entity_type not in CITABLE_ENTITY_TYPES:
        return CitationResult(CitationDisposition.REJECTED, None, CitationRejectReason.INVALID)
    try:
        if claim.op == "retract":
            return await _retract_citation(conn, entity_type, entity_id, key_id, claim)
        if claim.op != "observe":
            raise _CitationRejected(CitationRejectReason.INVALID)

        # field_name allowlist gates every observe path (identity-relevant).
        if claim.field_name is not None and claim.field_name not in CITABLE_FIELDS.get(
            entity_type, frozenset()
        ):
            raise _CitationRejected(CitationRejectReason.CITABLE_FIELD_UNKNOWN)
        # The url-or-title requirement is scoped to the create branch only (#319 CR):
        # an id-addressed refine has identity pinned by pm_citation_id, and a
        # natural-key refine matches an existing row that already satisfies
        # chk_citation_url_or_title — neither needs url/title resupplied.

        if claim.pm_citation_id is not None:
            return await _refine_citation_in_place(conn, entity_type, entity_id, key_id, claim)
        return await _create_or_refine_natural(conn, entity_type, entity_id, key_id, claim)
    except _CitationRejected as exc:
        return CitationResult(CitationDisposition.REJECTED, None, exc.reason)


async def _create_or_refine_natural(
    conn, entity_type: str, entity_id: str, key_id: str | None, claim: CitationClaim
) -> CitationResult:
    """Natural-key observe: match identity → refine active row, else anti-resurrect
    an archived twin, else create. Entity must exist (ordering-tolerance)."""
    if not await _citable_entity_exists(conn, entity_type, entity_id):
        raise _CitationRejected(CitationRejectReason.ENTITY_UNRESOLVED)

    active = await conn.fetchrow(
        """SELECT id, source_key_id, title, excerpt, accessed_at
           FROM citations
           WHERE entity_type=$1 AND entity_id=$2
             AND field_name IS NOT DISTINCT FROM $3
             AND url IS NOT DISTINCT FROM $4
             AND archived_at IS NULL""",
        entity_type,
        entity_id,
        claim.field_name,
        claim.url,
    )
    if active is not None:
        return await _refine_row(conn, active, key_id, claim, id_addressed=False)

    # No active twin. An archived twin means this content was retracted — a
    # retract is authoritative, so re-observation auto-attaches to it rather than
    # minting a fresh active row (anti-resurrection, mirrors events #322).
    archived_id = await conn.fetchval(
        """SELECT id FROM citations
           WHERE entity_type=$1 AND entity_id=$2
             AND field_name IS NOT DISTINCT FROM $3
             AND url IS NOT DISTINCT FROM $4
             AND archived_at IS NOT NULL
           ORDER BY archived_at DESC, id DESC LIMIT 1""",
        entity_type,
        entity_id,
        claim.field_name,
        claim.url,
    )
    if archived_id is not None:
        # #477: labelled, so a producer can tell this from a dedup onto a live row.
        return CitationResult(
            CitationDisposition.AUTO_ATTACHED, archived_id, attached_archived=True
        )

    # Genuine create — the row must satisfy chk_citation_url_or_title. Enforced
    # here (the true create branch, #319 CR) so a refine never trips it.
    if claim.url is None and claim.title is None:
        raise _CitationRejected(CitationRejectReason.MISSING_REQUIRED_FIELD)

    new_id = generate_id()
    await conn.execute(
        """INSERT INTO citations
               (id, entity_type, entity_id, field_name, url, title, excerpt,
                accessed_at, source_key_id)
           VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)""",
        new_id,
        entity_type,
        entity_id,
        claim.field_name,
        claim.url,
        claim.title,
        claim.excerpt,
        claim.accessed_at,
        key_id,
    )
    logger.info("Created citation id=%s entity=%s/%s", new_id, entity_type, entity_id)
    return CitationResult(CitationDisposition.NEW, new_id)


async def _refine_citation_in_place(
    conn, entity_type: str, entity_id: str, key_id: str | None, claim: CitationClaim
) -> CitationResult:
    """id-addressed refine: immutable identity, diff-before-write, provenance gate."""
    existing = await conn.fetchrow(
        """SELECT id, field_name, url, source_key_id, title, excerpt, accessed_at
           FROM citations
           WHERE id=$1 AND entity_type=$2 AND entity_id=$3 AND archived_at IS NULL""",
        claim.pm_citation_id,
        entity_type,
        entity_id,
    )
    if existing is None:
        raise _CitationRejected(CitationRejectReason.CITATION_NOT_FOUND)

    # Identity is immutable — a supplied, differing field_name or url addresses a
    # *different* citation, never a silent reclassify.
    if claim.field_name is not None and claim.field_name != existing["field_name"]:
        raise _CitationRejected(CitationRejectReason.IDENTITY_IMMUTABLE)
    if claim.url is not None and claim.url != existing["url"]:
        raise _CitationRejected(CitationRejectReason.IDENTITY_IMMUTABLE)

    return await _refine_row(conn, existing, key_id, claim, id_addressed=True)


async def _refine_row(
    conn, existing, key_id: str | None, claim: CitationClaim, *, id_addressed: bool
) -> CitationResult:
    """Shared refine tail for both natural-key and id-addressed observe paths.

    Diff-before-write precedes the provenance gate (an identical redelivery by a
    foreign key stays a quiet no-op, exactly as the events refine does).
    """
    payload = _claim_payload(claim)
    if all(existing[col] == val for col, val in payload.items()):
        return CitationResult(CitationDisposition.AUTO_ATTACHED, existing["id"])

    if existing["source_key_id"] is not None and existing["source_key_id"] != key_id:
        logger.warning(
            "citation refine source mismatch citation=%s owner=%s caller=%s",
            existing["id"],
            existing["source_key_id"],
            key_id,
        )
        raise _CitationRejected(CitationRejectReason.PROVENANCE_CONFLICT)

    await conn.execute(
        """UPDATE citations SET
               title=$2, excerpt=$3, accessed_at=$4,
               source_key_id=COALESCE(source_key_id, $5)
           WHERE id=$1 AND archived_at IS NULL""",
        existing["id"],
        claim.title,
        claim.excerpt,
        claim.accessed_at,
        key_id,
    )
    logger.info("Refined citation id=%s (id_addressed=%s)", existing["id"], id_addressed)
    return CitationResult(CitationDisposition.UPDATED, existing["id"])


async def _retract_citation(
    conn, entity_type: str, entity_id: str, key_id: str | None, claim: CitationClaim
) -> CitationResult:
    """id-addressed void (#322 model): archive so readers drop the anchor.

    - no ``pm_citation_id`` → ``invalid`` (retract is always id-addressed)
    - id unresolved (or belongs to another entity) → ``citation_not_found``
    - already archived → diff-gate no-op (``auto-attached``, no clock bump);
      checked before provenance so a foreign re-emit stays quiet (mirrors refine)
    - supplied field_name/url differs from the stored row → ``identity_immutable``
    - live row, foreign non-NULL ``source_key_id`` → ``provenance_conflict``
    - else archive it → ``retracted``
    """
    if claim.pm_citation_id is None:
        raise _CitationRejected(CitationRejectReason.INVALID)

    existing = await conn.fetchrow(
        """SELECT id, field_name, url, source_key_id, archived_at
           FROM citations WHERE id=$1 AND entity_type=$2 AND entity_id=$3""",
        claim.pm_citation_id,
        entity_type,
        entity_id,
    )
    if existing is None:
        raise _CitationRejected(CitationRejectReason.CITATION_NOT_FOUND)

    if existing["archived_at"] is not None:
        return CitationResult(
            CitationDisposition.AUTO_ATTACHED, existing["id"], attached_archived=True
        )

    if claim.field_name is not None and claim.field_name != existing["field_name"]:
        raise _CitationRejected(CitationRejectReason.IDENTITY_IMMUTABLE)
    if claim.url is not None and claim.url != existing["url"]:
        raise _CitationRejected(CitationRejectReason.IDENTITY_IMMUTABLE)

    if existing["source_key_id"] is not None and existing["source_key_id"] != key_id:
        logger.warning(
            "citation retract source mismatch citation=%s owner=%s caller=%s",
            existing["id"],
            existing["source_key_id"],
            key_id,
        )
        raise _CitationRejected(CitationRejectReason.PROVENANCE_CONFLICT)

    await conn.execute(
        """UPDATE citations
               SET archived_at = now(), source_key_id = COALESCE(source_key_id, $2)
           WHERE id=$1 AND archived_at IS NULL""",
        existing["id"],
        key_id,
    )
    logger.info("Retracted citation id=%s", existing["id"])
    return CitationResult(CitationDisposition.RETRACTED, existing["id"])


async def write_citations(
    conn: asyncpg.Connection,
    entity_type: str,
    entity_id: str,
    key_id: str | None,
    claims: list[CitationClaim],
) -> list[CitationResult]:
    """Apply embedded citation claims **all-or-nothing** (#319).

    The first rejection raises :class:`ObservationRejected` carrying the reason
    slug, rolling the whole (parent) observation back. Returns the per-claim
    results on full success. For per-claim partial-success use
    :func:`apply_citation_observations`.
    """
    results: list[CitationResult] = []
    for claim in claims:
        result = await _apply_one_citation(conn, entity_type, entity_id, key_id, claim)
        if result.disposition is CitationDisposition.REJECTED:
            # A citation slug is a code too (tests/core/test_refusals.py holds it).
            raise ObservationRejected(ObservationReasonCode(result.reason))
        results.append(result)
    return results


async def apply_citation_observations(
    conn: asyncpg.Connection,
    entity_type: str,
    entity_id: str,
    key_id: str | None,
    claims: list[CitationClaim],
) -> list[CitationResult]:
    """Apply citation claims **partial-success** (#319) — the citation-native surface.

    Each claim runs in its own savepoint: a rejection (domain slug or DB
    constraint) rolls back only that claim and is reported alongside the ones that
    landed. **Must run inside the caller's transaction** so the batch shares one
    outer commit.
    """
    results: list[CitationResult] = []
    for claim in claims:
        try:
            async with conn.transaction():
                result = await _apply_one_citation(conn, entity_type, entity_id, key_id, claim)
                if result.disposition is CitationDisposition.REJECTED:
                    raise _SavepointRollback(result)
        except _SavepointRollback as sr:
            result = sr.result
        except asyncpg.PostgresError:
            # Any per-claim DB error (unique/check/FK, or a rarer not-null/data
            # error) rolls back only this claim's savepoint and is isolated as a
            # rejection so siblings still land — the partial-success contract (#319
            # CR: widened from the three-error tuple to the PostgresError base).
            result = CitationResult(
                CitationDisposition.REJECTED, None, CitationRejectReason.INVALID
            )
        results.append(result)
    return results


# ---------------------------------------------------------------------------
# Lookup (#900)
# ---------------------------------------------------------------------------


class CitationState(StrEnum):
    """What a natural-key re-send of one citation identity would meet (#900)."""

    CITED = "cited"  # an active row: the re-send refines it (auto-attached / updated)
    RETRACTED = "retracted"  # archived rows only: anti-resurrection auto-attaches
    ABSENT = "absent"  # no row: the re-send creates one (or entity_unresolved)


@dataclass(frozen=True)
class CitationIdentity:
    """A citation's natural key; ``field_name`` None = the whole-entity citation."""

    entity_type: str
    entity_id: str
    field_name: str | None
    url: str


# One statement for the whole batch, so the query count does not grow with it.
# The active match mirrors _create_or_refine_natural's first lookup; the archived
# one its anti-resurrection pick (archived_at DESC, id DESC), consulted only when
# no active row exists, exactly as the writer does. No entity-existence check:
# an unknown id simply has no rows.
_LOOKUP_SQL = """
    SELECT i.ord, a.id AS active_id, r.id AS archived_id
    FROM unnest($1::text[], $2::text[], $3::text[], $4::text[])
         WITH ORDINALITY AS i(entity_type, entity_id, field_name, url, ord)
    LEFT JOIN LATERAL (
        SELECT c.id FROM citations c
        WHERE c.entity_type = i.entity_type AND c.entity_id = i.entity_id
          AND c.field_name IS NOT DISTINCT FROM i.field_name
          AND c.url = i.url
          AND c.archived_at IS NULL
        LIMIT 1  -- uq_citation_identity allows one; never let a row multiply
    ) a ON true
    LEFT JOIN LATERAL (
        SELECT c.id FROM citations c
        WHERE a.id IS NULL
          AND c.entity_type = i.entity_type AND c.entity_id = i.entity_id
          AND c.field_name IS NOT DISTINCT FROM i.field_name
          AND c.url = i.url
          AND c.archived_at IS NOT NULL
        ORDER BY c.archived_at DESC, c.id DESC
        LIMIT 1
    ) r ON true
    ORDER BY i.ord
"""


async def lookup_citations(
    conn: asyncpg.Connection, identities: list[CitationIdentity]
) -> list[tuple[CitationState, str | None]]:
    """Answer, per identity and in order, its :class:`CitationState` and matched id.

    Read-only. The id is the active row (``cited``), the archived row a re-send
    would attach to (``retracted``), or None (``absent``). Duplicates are answered
    each time. ``uq_citation_identity`` guarantees at most one active row.
    """
    if not identities:
        return []
    rows = await conn.fetch(
        _LOOKUP_SQL,
        [i.entity_type for i in identities],
        [i.entity_id for i in identities],
        [i.field_name for i in identities],
        [i.url for i in identities],
    )
    answers: list[tuple[CitationState, str | None]] = []
    for row in rows:
        if row["active_id"] is not None:
            answers.append((CitationState.CITED, row["active_id"]))
        elif row["archived_id"] is not None:
            answers.append((CitationState.RETRACTED, row["archived_id"]))
        else:
            answers.append((CitationState.ABSENT, None))
    return answers
