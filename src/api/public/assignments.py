"""Public API v1 — assignment endpoints."""

from typing import Any

import asyncpg
from fastapi import APIRouter, Depends, Query, Request, Response

from src.api.deps import get_db
from src.api.public.citations import to_citation_claims, to_citation_results
from src.api.public.deps import (
    AuthedKey,
    identifier_filter,
    require_api_key,
    require_key,
    require_scope,
)
from src.api.public.etag import clock_token, conditional_response, make_etag
from src.api.public.gone import DETAIL_RESPONSES, not_found_or_gone
from src.api.public.identifier_reads import fetch_identifiers, identifier_match
from src.api.public.schemas import (
    AssignmentDetail,
    AssignmentListResponse,
    AssignmentObservationRequest,
    ObservationResponse,
)
from src.core.citations import CitationResult, write_citations
from src.core.identifier_taken import unique_violation_reason
from src.core.observation import (
    Disposition,
    IdentifierConflict,
    ObservationRejected,
    ReplacedIdentifier,
    log_replaced_identifiers,
    resolve_assignment,
    resolve_entity,
    retract_assignment,
    update_assignment_fields,
    write_additional_identifiers,
    write_addresses,
    write_contact_methods,
    write_links,
)
from src.core.record_ownership import dataset_owned, ownership
from src.core.refusals import ObservationReasonCode

router = APIRouter(prefix="/assignments", tags=["public-api"])


# The role summary every row carries (#899), aliased off the ``roles r`` join.
# ``role_id`` is NOT NULL REFERENCES roles(id), so the inner join drops no row.
_ROLE_COLUMNS = """r.title AS role_title, r.organization_id AS role_organization_id,
               r.archived_at AS role_archived_at"""


def _row_to_dict(r: Any) -> dict[str, Any]:
    return {
        "id": r["id"],
        "person_id": r["person_id"],
        "role_id": r["role_id"],
        "role": {
            "id": r["role_id"],
            "title": r["role_title"],
            "organization_id": r["role_organization_id"],
            "archived_at": r["role_archived_at"],
        },
        "is_current": r["is_current"],
        "start_date": r["start_date"],
        "end_date": r["end_date"],
        "notes": r["notes"],
        "membership_type": r["membership_type"],
        "archived_at": r["archived_at"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


@router.get(
    "",
    response_model=AssignmentListResponse,
    operation_id="listAssignments",
)
async def list_assignments(
    person_id: str | None = Query(default=None),
    role_id: str | None = Query(default=None),
    include_archived: bool = Query(default=False),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    id_filter: tuple[str | None, str | None] = Depends(identifier_filter),
    _: str = Depends(require_api_key),
    db=Depends(get_db),
) -> Any:
    """Return a paginated list of role assignments, optionally filtered.

    Each row embeds its role's ``{id, title, organization_id, archived_at}`` (#899).

    ``identifier_type`` + ``identifier_value`` (both or neither) narrow the list
    to assignments holding that identifier (#809) — every holder, as on listRoles.
    """
    id_type, id_value = id_filter
    rows = await db.fetch(
        f"""
        SELECT ra.id, ra.person_id, ra.role_id, ra.is_current, ra.start_date, ra.end_date,
               ra.notes, ra.membership_type, ra.archived_at, ra.created_at, ra.updated_at,
               {_ROLE_COLUMNS}
        FROM role_assignments ra
        JOIN roles r ON r.id = ra.role_id
        WHERE ($1::TEXT IS NULL OR ra.person_id = $1)
          AND ($2::TEXT IS NULL OR ra.role_id = $2)
          AND ($3 OR ra.archived_at IS NULL)
          AND {identifier_match("role_assignment", "ra.id", 6, 7)}
        -- id: unique tiebreaker for stable offset pagination; the active-row unique
        -- index doesn't cover archived rows, which can tie on (person, role, start) (#297)
        ORDER BY ra.person_id, ra.role_id, ra.start_date, ra.id
        LIMIT $4 OFFSET $5
        """,  # noqa: S608 — identifier_match and _ROLE_COLUMNS interpolate fixed strings only
        person_id,
        role_id,
        include_archived,
        limit + 1,
        offset,
        id_type,
        id_value,
    )

    has_more = len(rows) > limit
    page = rows[:limit]

    return {
        "data": [_row_to_dict(r) for r in page],
        "meta": {
            "limit": limit,
            "offset": offset,
            "count": len(page),
            "has_more": has_more,
        },
    }


async def _fetch_arrays(assignment_id: str, db: Any) -> tuple:
    """Fetch links, contact_methods, and addresses for an assignment."""
    links = await db.fetch(
        """
        SELECT l.id, l.url, l.link_type_id, l.is_active,
               lt.slug AS link_type_slug, lt.display_name AS link_type_name
        FROM links l
        JOIN link_types lt ON lt.id = l.link_type_id
        WHERE l.entity_type = 'role_assignment' AND l.entity_id = $1
        ORDER BY lt.slug, l.url
        """,
        assignment_id,
    )
    contact_methods = await db.fetch(
        """
        SELECT id, contact_type, value, display_label
        FROM contact_methods
        WHERE entity_type = 'role_assignment' AND entity_id = $1
        ORDER BY contact_type, value
        """,
        assignment_id,
    )
    addresses = await db.fetch(
        """
        SELECT ea.id, ea.address_id, ea.address_type, ea.valid_from, ea.valid_until,
               a.raw_input, a.standardized
        FROM entity_addresses ea
        JOIN addresses a ON a.id = ea.address_id
        WHERE ea.entity_type = 'role_assignment' AND ea.entity_id = $1
        ORDER BY ea.address_type, ea.valid_from DESC NULLS LAST
        """,
        assignment_id,
    )
    return links, contact_methods, addresses


@router.get(
    "/{assignment_id}",
    response_model=AssignmentDetail,
    operation_id="getAssignment",
    responses=DETAIL_RESPONSES,
)
async def get_assignment(
    assignment_id: str,
    request: Request,
    response: Response,
    auth: AuthedKey = Depends(require_key),
    db=Depends(get_db),
) -> Any:
    """Return a full assignment record with links, contact methods, addresses, and identifiers.

    ``ownership`` (#882) is relative to the calling key, so the ETag carries it.
    So does the role's ``updated_at`` (#899): no trigger on ``roles`` writes the
    assignment, and a renamed or archived role must not revalidate to a stale
    ``role`` summary.
    """
    row = await db.fetchrow(
        f"""
        SELECT ra.id, ra.person_id, ra.role_id, ra.is_current, ra.start_date, ra.end_date,
               ra.notes, ra.membership_type, ra.archived_at, ra.created_at, ra.updated_at,
               ra.source_key_id, {_ROLE_COLUMNS}, r.updated_at AS role_updated_at
        FROM role_assignments ra
        JOIN roles r ON r.id = ra.role_id
        WHERE ra.id = $1
        """,  # noqa: S608 — _ROLE_COLUMNS is a fixed string
        assignment_id,
    )
    if not row:
        return await not_found_or_gone(db, "role_assignment", assignment_id, "Assignment not found")

    held = await dataset_owned(db, "assignment", [assignment_id])
    owner = ownership(row["source_key_id"], auth.key_id, dataset=assignment_id in held)
    role_clock = row["role_updated_at"]
    etag = make_etag(row["id"], row["updated_at"], owner, clock_token(role_clock))
    cached = conditional_response(request, response, etag, max(row["updated_at"], role_clock))
    if cached is not None:
        return cached

    links, contact_methods, addresses = await _fetch_arrays(assignment_id, db)
    return {
        **_row_to_dict(row),
        "ownership": owner,
        "links": [dict(r) for r in links],
        "contact_methods": [dict(r) for r in contact_methods],
        "addresses": [dict(r) for r in addresses],
        "identifiers": await fetch_identifiers(db, "role_assignment", assignment_id),
    }


@router.post(
    "/observations",
    response_model=ObservationResponse,
    operation_id="submitAssignmentObservation",
)
async def submit_assignment_observation(
    req: AssignmentObservationRequest,
    auth: AuthedKey = Depends(require_scope("observations:write")),
    db=Depends(get_db),
) -> ObservationResponse:
    """Submit an assignment observation.

    Resolves by (person_id, role_id, start_date) or by pm_assignment_id.
    In pm_assignment_id mode supplied fields **update the tenure in place**
    (#311, supersedes the #289 NULL→dated-only backfill): start_date moves,
    an explicit ``end_date: null`` clears (reopen), is_current sets/clears —
    gated on source_key_id provenance. In standard mode an auto-attach applies
    only the open-tenure close; other deltas are echoed back in ``unapplied``.

    ``op="retract"`` (#391) archives the id-addressed tenure instead — the
    correction for a produced **artifact** (a tenure that never happened), which
    closing cannot express and un-producing would only orphan. Always id-addressed
    (natural-key → ``invalid``), refine payload and ancillary ignored, re-emit is a
    quiet ``auto-attached`` no-op.

    The retract is **authoritative**: a later natural-key re-observation attaches
    to the archived row rather than resurrecting it, and that attach **writes
    nothing at all** — bound deltas are withheld and ancillary (``links`` /
    ``contact_methods`` / ``addresses`` / ``citations``, #898) is skipped rather
    than pinned to a retracted row. Every withheld field name comes back in
    ``unapplied`` so a producer still emitting the tenure is told rather than
    silently no-op'd.

    Both archived outcomes — that attach and a re-emitted ``op="retract"`` — also
    set ``attached_archived: true`` (#477). ``auto-attached`` alone cannot
    separate them from a healthy attach to a live tenure, and ``unapplied`` never
    meant "archived"; inferring it from a field name there cost the downstream
    producer a month anchored to a retracted row (#474).

    ``provenance_claimed: true`` (#478) says this observation stamped
    ``source_key_id`` onto a row that had none. Asserting a span **identical** to
    what an unowned row already stores now claims it — before, provenance was
    only ever claimed as a side effect of a value change, so a correct row was
    unclaimable without falsifying a date. An *owned* row (same-source or
    foreign) is untouched by an identical assertion, as #311 CR round 1 requires.
    """
    is_pm_native = req.identifier_type == "pm_assignment_id"
    unapplied: list[str] = []
    attached_archived = False
    provenance_claimed = False
    replaced: list[ReplacedIdentifier] = []
    citation_results: list[CitationResult] = []
    try:
        if req.op == "retract":
            if not is_pm_native:
                raise ObservationRejected(ObservationReasonCode.INVALID)
            async with db.transaction():
                disposition = await retract_assignment(
                    db,
                    req.identifier_value,
                    person_id=req.person_id,
                    role_id=req.role_id,
                    source_key_id=auth.key_id,
                )
            # A retract against an already-archived tenure is answered
            # `auto-attached` (idempotent, no write). #477: say so — the
            # producer is re-emitting a retract PM already applied.
            return ObservationResponse(
                disposition=disposition.value,
                entity_id=req.identifier_value,
                entity_type="role_assignment",
                attached_archived=(disposition is Disposition.AUTO_ATTACHED) or None,
            )
        # Resolution + all writes share one transaction so any rejection or
        # constraint failure rolls the whole observation back — nothing
        # half-written (a REJECTED disposition is raised to trigger rollback).
        async with db.transaction():
            if is_pm_native:
                assignment_id, _, disposition, reason = await resolve_entity(
                    db, "pm_assignment_id", req.identifier_value
                )
                if disposition is Disposition.REJECTED:
                    raise ObservationRejected.of(reason)
                provenance_claimed = await update_assignment_fields(
                    db,
                    assignment_id,
                    start_date=req.start_date,
                    end_date=req.end_date,
                    end_date_set="end_date" in req.model_fields_set,
                    is_current=req.is_current,
                    source_key_id=auth.key_id,
                )
            else:
                resolution = await resolve_assignment(
                    db,
                    req.person_id,
                    req.role_id,
                    req.start_date,
                    end_date=req.end_date,
                    is_current=req.is_current,
                    notes=req.notes,
                    source_key_id=auth.key_id,
                )
                if resolution.disposition is Disposition.REJECTED:
                    raise ObservationRejected.of(resolution.reason)
                assignment_id = resolution.assignment_id
                disposition = resolution.disposition
                # Copy on read: `frozen=True` does not freeze the list itself, and
                # the archived branch below extends this in place — without the
                # copy that mutation reaches back into the returned resolution.
                unapplied = [*resolution.unapplied]
                attached_archived = resolution.attached_archived
            if attached_archived:
                # #391 anti-resurrection attach: the match is a *retracted* row.
                # Writing ancillary onto it would attach evidence to a
                # soft-deleted entity and, via the #327 touch triggers, bump
                # its updated_at.
                # Report what was withheld instead — the #311 signaling rule.
                unapplied += [
                    name
                    for name, supplied in (
                        ("links", req.links),
                        ("contact_methods", req.contact_methods),
                        ("addresses", req.addresses),
                        ("additional_identifiers", req.additional_identifiers),
                        ("citations", req.citations),
                    )
                    if supplied
                ]
            else:
                await write_links(db, assignment_id, "role_assignment", req.links)
                await write_contact_methods(
                    db, assignment_id, "role_assignment", req.contact_methods
                )
                await write_addresses(db, assignment_id, "role_assignment", req.addresses)
                replaced = await write_additional_identifiers(
                    db, assignment_id, "role_assignment", req.additional_identifiers
                )
                # #898: last, so a rejected citation rolls back everything above it.
                citation_results = await write_citations(
                    db,
                    "role_assignment",
                    assignment_id,
                    auth.key_id,
                    to_citation_claims(req.citations),
                )
    except ObservationRejected as exc:
        return ObservationResponse.rejected(exc.code, exc.detail)
    except IdentifierConflict as exc:
        return ObservationResponse.rejected(
            ObservationReasonCode.IDENTIFIER_CONFLICT,
            f"identifier_conflict: {exc.identifier_type_slug!r}",
        )
    except asyncpg.UniqueViolationError as exc:
        # #812: a lost race on uq_identifiers_cannabis_observer is identifier_taken.
        refusal = await unique_violation_reason(db, exc)
        return ObservationResponse.rejected(refusal.code, refusal)
    except (asyncpg.CheckViolationError, asyncpg.ForeignKeyViolationError):
        return ObservationResponse.rejected(ObservationReasonCode.DB_CONSTRAINT_VIOLATION)

    log_replaced_identifiers("role_assignment", assignment_id, replaced)
    return ObservationResponse(
        disposition=disposition.value,
        entity_id=assignment_id,
        entity_type="role_assignment",
        unapplied=unapplied or None,
        citations=to_citation_results(citation_results),
        # #477: `unapplied` says *what* was withheld, never *why*. Only this says
        # the addressed row is retracted — the signal usa-wa lacked for a month.
        attached_archived=attached_archived or None,
        # #478: this observation claimed a previously-unowned row. `auto-attached`
        # is identical either way, so without this a producer backfilling
        # provenance would need a read-back per row to know it worked.
        provenance_claimed=provenance_claimed or None,
    )
