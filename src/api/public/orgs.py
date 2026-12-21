"""Public API v1 — organization endpoints."""

from typing import Any

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from src.api.deps import get_db
from src.api.public.citations import to_citation_claims
from src.api.public.deps import (
    AuthedKey,
    identifier_filter,
    require_api_key,
    require_key,
    require_scope,
)
from src.api.public.etag import conditional_response, if_none_match_matches, make_etag
from src.api.public.events import (
    events_collection_validator,
    row_to_event,
)
from src.api.public.gone import DETAIL_RESPONSES, not_found_or_gone, resolve_merged_into
from src.api.public.identifier_reads import identifier_holders
from src.api.public.ratelimit import BUCKET_EXTRA_KEY
from src.api.public.responses import NOT_FOUND, NOT_MODIFIED_OR_NOT_FOUND
from src.api.public.schemas import (
    CitationObservationResult,
    EntityEventsResponse,
    EventObservationResult,
    EventObservationsResponse,
    ObservationResponse,
    OrganizationObservationRequest,
    OrgBatchGetRequest,
    OrgBatchGetResponse,
    OrgBatchGone,
    OrgBatchMerged,
    OrgBatchNotFound,
    OrgBatchNotModified,
    OrgBatchOk,
    OrgBatchResult,
    OrgDetail,
    OrgEventObservationsRequest,
    OrgSearchResponse,
)
from src.core import classification
from src.core.citations import write_citations
from src.core.identifier_taken import unique_violation_reason
from src.core.merge_history import fetch_tombstones
from src.core.observation import (
    Disposition,
    IdentifierConflict,
    ObservationRejected,
    apply_event_observations,
    log_replaced_identifiers,
    lookup_org_parent_by_acronym,
    lookup_org_parent_by_name,
    resolve_entity,
    write_additional_identifiers,
    write_addresses,
    write_contact_methods,
    write_entity_events,
    write_links,
    write_names,
    write_org_acronyms,
    write_org_active,
    write_org_jurisdiction_affiliations,
    write_org_parent,
)
from src.core.record_ownership import Ownership, dataset_owned, ownership
from src.core.refusals import ObservationReasonCode

router = APIRouter(prefix="/orgs", tags=["public-api"])


@router.post(
    "/observations",
    response_model=ObservationResponse,
    operation_id="submitOrgObservation",
)
async def submit_org_observation(
    request: OrganizationObservationRequest,
    auth: AuthedKey = Depends(require_scope("observations:write")),
    db=Depends(get_db),
) -> ObservationResponse:
    """Submit an organization identity observation; attach to existing org or create a new one."""
    try:
        # Resolution + all writes share one transaction so any rejection rolls
        # the whole observation back — nothing half-written (#456 CR2). See the
        # people route for the full rationale: resolve_entity creates on an
        # unseen identifier, so running it outside left a bare Organization committed
        # behind a "rejected" response that withheld entity_id.
        async with db.transaction():
            entity_id, entity_type, disposition, reason = await resolve_entity(
                db, request.identifier_type, request.identifier_value
            )
            if disposition is Disposition.REJECTED:
                raise ObservationRejected.of(reason)
            if entity_type != "organization":
                raise ObservationRejected(
                    ObservationReasonCode.ENTITY_TYPE_MISMATCH,
                    f"entity_type_mismatch: {entity_type!r}",
                )

            # resolve_entity already refused an archived org (#481); this guard is
            # the backstop for one archived between resolve and here (#240).
            if request.active is not None:
                await write_org_active(db, entity_id, request.active)
            await write_names(db, entity_id, entity_type, auth.key_id, request.names)
            await write_links(db, entity_id, entity_type, request.links)
            await write_contact_methods(db, entity_id, entity_type, request.contact_methods)
            await write_addresses(db, entity_id, entity_type, request.addresses)
            await write_org_acronyms(db, entity_id, request.org_acronyms)

            parent_id: str | None = None
            parent_field: str | None = None
            if request.organization_parent_id:
                parent_id, parent_field = request.organization_parent_id, "organization_parent_id"
            elif request.organization_parent_name:
                parent_id = await lookup_org_parent_by_name(db, request.organization_parent_name)
                parent_field = "organization_parent_name"
            elif request.organization_parent_acronym:
                parent_id = await lookup_org_parent_by_acronym(
                    db, request.organization_parent_acronym
                )
                parent_field = "organization_parent_acronym"

            unapplied: list[str] = []
            if parent_id:
                # Authoritative (reparent) only when the org was id-addressed by
                # pm_org_id — the producer proves it means exactly this org
                # (#334). Natural / external-identifier matches stay write-if-null.
                # #882: a dataset-owned org skips that fill, and the response says so.
                applied = await write_org_parent(
                    db,
                    entity_id,
                    parent_id,
                    source_key_id=auth.key_id,
                    authoritative=request.identifier_type == "pm_org_id",
                )
                if not applied and parent_field is not None:
                    unapplied.append(parent_field)

            replaced = await write_additional_identifiers(
                db, entity_id, entity_type, request.additional_identifiers
            )
            event_results = await write_entity_events(
                db, entity_id, entity_type, auth.key_id, request.events
            )
            await write_org_jurisdiction_affiliations(
                db, entity_id, request.jurisdiction_affiliations
            )
            citation_results = await write_citations(
                db, entity_type, entity_id, auth.key_id, to_citation_claims(request.citations)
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

    log_replaced_identifiers(entity_type, entity_id, replaced)
    return ObservationResponse(
        disposition=disposition.value,
        entity_id=entity_id,
        entity_type=entity_type,
        unapplied=unapplied or None,
        events=[
            EventObservationResult(
                disposition=r.disposition.value,
                event_id=r.event_id,
                reason=r.reason,
                attached_archived=r.attached_archived or None,
            )
            for r in event_results
        ]
        or None,
        citations=[
            CitationObservationResult(
                disposition=r.disposition.value,
                citation_id=r.citation_id,
                reason=r.reason,
                attached_archived=r.attached_archived or None,
            )
            for r in citation_results
        ]
        or None,
    )


@router.post(
    "/{org_id}/events/observations",
    response_model=EventObservationsResponse,
    operation_id="submitOrgEventObservations",
    responses=NOT_FOUND,
)
async def submit_org_event_observations(
    org_id: str,
    request: OrgEventObservationsRequest,
    auth: AuthedKey = Depends(require_scope("observations:write")),
    db=Depends(get_db),
) -> EventObservationsResponse:
    """Observe lifecycle events on an org, **partial-success** (#321/#322).

    The event-native producer surface: each event lands independently under its
    own savepoint, so one rejected event (e.g. a ``succeeded_by`` whose successor
    isn't anchored yet → ``linked_entity_unresolved``) never rolls back its
    siblings. ``pm_event_id`` refines an event in place; absent it, a natural
    create with content dedup. ``op="retract"`` archives the ``pm_event_id``
    event — the only correction for a dateless linked event, so a re-link is
    create-new + retract-old in one batch (#322). Returns per-event dispositions
    + reason slugs.
    """
    exists = await db.fetchval("SELECT 1 FROM organizations WHERE id=$1", org_id)
    if not exists:
        raise HTTPException(status_code=404, detail="organization not found")

    async with db.transaction():
        results = await apply_event_observations(
            db, org_id, "organization", auth.key_id, request.events
        )
    return EventObservationsResponse(
        results=[
            EventObservationResult(
                disposition=r.disposition.value,
                event_id=r.event_id,
                reason=r.reason,
                attached_archived=r.attached_archived or None,
            )
            for r in results
        ]
    )


async def _annotate_succession(db: Any, orgs: list[dict[str, Any]]) -> None:
    """Attach lifespan {start,end} + succeeds/succeeded_by to org payloads (#469).

    One batched query per page. `start` resolves a founded event to the
    EARLIEST date within its precision (year-only → Jan 1) — the mirror of
    v_org_lifespan's latest-within-precision end, so neither bound ever claims
    more than the source supports. The succession pointers expose event *data*,
    so they respect visibility='public' (lifespan dates, like v_org_lifespan,
    do not filter on it — they are derived state, not event exposure).
    """
    if not orgs:
        return
    rows = await db.fetch(
        """
        SELECT ids.id,
               ls.ended_on   AS lifespan_end,
               fs.started_on AS lifespan_start,
               sb.linked_entity_id AS succeeded_by,
               sc.entity_id  AS succeeds
        FROM unnest($1::text[]) AS ids(id)
        LEFT JOIN v_org_lifespan ls ON ls.organization_id = ids.id
        LEFT JOIN LATERAL (
            SELECT min(
                CASE
                    WHEN ev.event_day IS NOT NULL
                        THEN make_date(ev.event_year, ev.event_month, ev.event_day)
                    WHEN ev.event_month IS NOT NULL
                        THEN make_date(ev.event_year, ev.event_month, 1)
                    ELSE make_date(ev.event_year, 1, 1)
                END) AS started_on
            FROM entity_events ev
            JOIN entity_event_types t ON t.id = ev.event_type_id
            WHERE ev.entity_type = 'organization' AND ev.entity_id = ids.id
              AND t.slug = 'founded'
              AND ev.archived_at IS NULL AND ev.event_year IS NOT NULL
        ) fs ON TRUE
        LEFT JOIN LATERAL (
            SELECT ev.linked_entity_id
            FROM entity_events ev
            JOIN entity_event_types t ON t.id = ev.event_type_id
            WHERE ev.entity_type = 'organization' AND ev.entity_id = ids.id
              AND t.slug = 'succeeded_by'
              AND ev.archived_at IS NULL AND ev.visibility = 'public'
              AND ev.linked_entity_id IS NOT NULL
            ORDER BY ev.created_at, ev.id
            LIMIT 1
        ) sb ON TRUE
        LEFT JOIN LATERAL (
            SELECT ev.entity_id
            FROM entity_events ev
            JOIN entity_event_types t ON t.id = ev.event_type_id
            WHERE ev.entity_type = 'organization' AND ev.linked_entity_id = ids.id
              AND t.slug = 'succeeded_by'
              AND ev.archived_at IS NULL AND ev.visibility = 'public'
            ORDER BY ev.created_at, ev.id
            LIMIT 1
        ) sc ON TRUE
        """,
        [o["id"] for o in orgs],
    )
    by_id = {r["id"]: r for r in rows}
    for o in orgs:
        r = by_id[o["id"]]
        o["lifespan"] = {"start": r["lifespan_start"], "end": r["lifespan_end"]}
        o["succeeds"] = r["succeeds"]
        o["succeeded_by"] = r["succeeded_by"]


# #877 D9: the resolved kind and the latest manual row that decided it, for
# every org read. The lateral reads only an org with a kind: none means no source.
_KIND_COLUMNS = (
    "k.slug AS org_kind_slug, km.manual_action AS org_kind_action,"
    " km.accepted_source AS org_kind_accepted_source"
)
_KIND_JOIN = """LEFT JOIN org_kinds k ON k.id = o.org_kind_id
        LEFT JOIN LATERAL (
            SELECT m.manual_action, m.accepted_source FROM classification_suggestions m
            WHERE m.entity_type = 'organization' AND m.entity_id = o.id
              AND m.field = 'org_kind' AND m.source = 'manual' AND m.ignored_at IS NULL
            ORDER BY m.created_at DESC, m.id DESC LIMIT 1
        ) km ON o.org_kind_id IS NOT NULL"""


def _exact_key(expr: str) -> str:
    """SQL for the exact-match key of ``expr`` (#1001): lowercased, whitespace runs
    collapsed to one space, trimmed. Punctuation is kept, so it is stricter than FTS."""
    return rf"lower(btrim(regexp_replace({expr}, '\s+', ' ', 'g')))"


def _exact_cte(q_param: str) -> str:
    """A CTE ``_exact``: per org, the best stored name or acronym equal to ``q_param``.

    One row per org whose names or acronyms hold q exactly, ranked by ``prio``:
    canonical name 0, canonical acronym 1, other names 2, other acronyms 3; ``id``
    breaks a tie. A NULL ``q_param`` yields no rows. An exact hit is also an FTS hit
    (equal text tokenizes the same), so callers keep their FTS ``WHERE``. The one
    exception: a string with no word in it (``&``) tokenizes to nothing, so FTS, and
    so search, never returns it.
    """
    key_q = _exact_key(q_param)
    return f"""_exact AS (
        SELECT DISTINCT ON (m.organization_id)
            m.organization_id, m.field, m.value, m.is_canonical, m.name_type, m.prio
        FROM (
            SELECT organization_id, 'name' AS field, name AS value, is_canonical,
                   name_type, CASE WHEN is_canonical THEN 0 ELSE 2 END AS prio, id
            FROM organization_names
            WHERE {_exact_key("name")} = {key_q}
            UNION ALL
            SELECT organization_id, 'acronym', acronym, is_canonical,
                   NULL, CASE WHEN is_canonical THEN 1 ELSE 3 END, id
            FROM organization_acronyms
            WHERE {_exact_key("acronym")} = {key_q}
        ) m
        ORDER BY m.organization_id, m.prio, m.id
    )"""


_EXACT_COLUMNS = (
    "ex.field AS exact_field, ex.value AS exact_value,"
    " ex.is_canonical AS exact_is_canonical, ex.name_type AS exact_name_type"
)
_NO_EXACT_COLUMNS = (
    "NULL::text AS exact_field, NULL::text AS exact_value,"
    " NULL::boolean AS exact_is_canonical, NULL::text AS exact_name_type"
)
_EXACT_JOIN = "LEFT JOIN _exact ex ON ex.organization_id = o.id"


def _exact_match(r: Any) -> dict[str, Any] | None:
    """Map a search row's ``exact_*`` columns to an ``OrgExactMatch`` body, or None."""
    if r["exact_field"] is None:
        return None
    return {
        "field": r["exact_field"],
        "value": r["exact_value"],
        "is_canonical": r["exact_is_canonical"],
        "name_type": r["exact_name_type"],
    }


def _org_row_to_dict(r: Any) -> dict[str, Any]:
    """Map an org row to the common base fields shared by search and detail."""
    acronym = r["acronym"]
    return {
        "id": r["id"],
        "name": r["name"],
        "acronym": acronym,
        # slug derived from canonical acronym (lower); null when no acronym exists
        "slug": acronym.lower() if acronym else None,
        "parent_id": r["parent_id"],
        "archived_at": r["archived_at"],  # datetime; serialized to Z-suffix by schema
        "active": r["active"],  # #240 axis; on search rows too since #1048
        "org_kind_slug": r["org_kind_slug"],
        "org_kind_source": classification.kind_source(
            r["org_kind_action"], r["org_kind_accepted_source"]
        ),
    }


async def _org_search_page(db: Any, rows: list, limit: int, offset: int) -> dict[str, Any]:
    """Shape ``limit + 1`` fetched rows into one search page with a real has_more."""
    page = rows[:limit]
    data = [{**_org_row_to_dict(r), "exact_match": _exact_match(r)} for r in page]
    await _annotate_succession(db, data)
    return {
        "data": data,
        "meta": {
            "limit": limit,
            "offset": offset,
            "count": len(page),
            "has_more": len(rows) > limit,
        },
    }


@router.get(
    "/search",
    response_model=OrgSearchResponse,
    operation_id="searchOrgs",
)
async def search_orgs(
    q: str = Query(default=""),
    limit: int = Query(default=10, ge=1),
    offset: int = Query(default=0, ge=0),
    include_archived: bool = Query(default=False),
    active: bool | None = Query(default=None),
    jurisdiction: str | None = Query(default=None),
    id_filter: tuple[str | None, str | None] = Depends(identifier_filter),
    _: str = Depends(require_api_key),
    db=Depends(get_db),
) -> Any:
    """Search organizations by name, acronym, or name variant.

    Parameter precedence (first match wins, others ignored):
    1. identifier_type + identifier_value — every org holding that identifier, ordered by
       id and paginated by limit and offset (#811). Identifiers are not unique: more
       than one holder (count > 1, or has_more) is a duplicate link, and an archived
       holder shows only with include_archived=true.
    2. jurisdiction (slug or ULID) — filters to orgs with a governing affiliation; q further
       narrows as in 3 when provided.
    3. q alone — full-text search over names, acronyms and notes, the last token
       matching as a prefix (#316); not substring.

    Each result's ``exact_match`` names the stored name or acronym that q equals
    (case and whitespace aside), or is null; exact hits sort first (#1001).

    Each result carries ``active`` (#240). The ``active`` filter (#1048) keeps only
    orgs whose flag equals it, in every mode; omitted, it filters nothing. It is not
    a mode of its own, and orthogonal to ``include_archived``.
    """
    limit = min(limit, 50)
    id_type, id_value = id_filter

    if id_type is not None:
        rows = await db.fetch(
            f"""
            SELECT
                o.id,
                n.name,
                a.acronym,
                o.parent_id,
                o.archived_at,
                o.active,
                {_KIND_COLUMNS},
                {_NO_EXACT_COLUMNS}
            FROM organizations o
            LEFT JOIN organization_names n ON n.organization_id = o.id AND n.is_canonical = TRUE
            LEFT JOIN organization_acronyms a ON a.organization_id = o.id AND a.is_canonical = TRUE
            {_KIND_JOIN}
            WHERE o.id IN ({identifier_holders("organization", 1, 2)})
              AND ($3 OR o.archived_at IS NULL)
              AND ($6::boolean IS NULL OR o.active = $6)
            ORDER BY o.id  -- holder order has no meaning; unique for pagination (#297)
            LIMIT $4 OFFSET $5
            """,  # noqa: S608 — identifier_holders interpolates fixed strings only
            id_type,
            id_value,
            include_archived,
            limit + 1,
            offset,
            active,
        )
        return await _org_search_page(db, rows, limit, offset)

    if jurisdiction is not None:
        return await _search_by_jurisdiction(
            db, jurisdiction, q.strip(), limit, offset, include_archived, active
        )

    if not q.strip():
        return {
            "data": [],
            "meta": {"limit": limit, "offset": offset, "count": 0, "has_more": False},
        }

    # Fetch limit+1 to determine has_more without a COUNT(*) query.
    rows = await db.fetch(
        f"""
        WITH {_exact_cte("$1")}
        SELECT
            o.id,
            n.name,
            a.acronym,
            o.parent_id,
            o.archived_at,
            o.active,
            {_KIND_COLUMNS},
            {_EXACT_COLUMNS}
        FROM (SELECT pm_prefix_tsquery('pm_simple', $1) AS tsq) _q,
             organizations o
        LEFT JOIN organization_names n ON n.organization_id = o.id AND n.is_canonical = TRUE
        LEFT JOIN organization_acronyms a ON a.organization_id = o.id AND a.is_canonical = TRUE
        {_EXACT_JOIN}
        {_KIND_JOIN}
        WHERE ($3 OR o.archived_at IS NULL)
          AND ($5::boolean IS NULL OR o.active = $5)
          AND o.search_tsv @@ _q.tsq
        ORDER BY
            ex.prio NULLS LAST,  -- exact hits first (#1001)
            ts_rank(o.search_tsv, _q.tsq) DESC,
            n.name NULLS LAST,
            o.id  -- unique tiebreaker: stable offset pagination under rank/name ties (#297)
        LIMIT $2 OFFSET $4
        """,
        q.strip(),
        limit + 1,
        include_archived,
        offset,
        active,
    )

    return await _org_search_page(db, rows, limit, offset)


async def _search_by_jurisdiction(
    db: Any,
    jurisdiction: str,
    q: str,
    limit: int,
    offset: int,
    include_archived: bool,
    active: bool | None,
) -> dict[str, Any]:
    """Return orgs with a governing affiliation for the given jurisdiction slug or ULID.

    When q is non-empty, further narrows by full-text search over names, acronyms and
    notes, the last token matching as a prefix (#316).
    """
    # $5 is nullable (q omitted → NULL); a lateral subquery would need an extra guard,
    # so pm_prefix_tsquery is called twice instead. It is STRICT, so both calls return
    # NULL when $5 is NULL, which is safe: the WHERE short-circuits via IS NULL and
    # ORDER BY ranks as NULL LAST.
    rows = await db.fetch(
        f"""
        WITH {_exact_cte("$5")}
        SELECT
            o.id,
            n.name,
            a.acronym,
            o.parent_id,
            o.archived_at,
            o.active,
            {_KIND_COLUMNS},
            {_EXACT_COLUMNS}
        FROM organizations o
        JOIN organization_jurisdiction_affiliations aff ON aff.organization_id = o.id
        JOIN organization_jurisdiction_affiliation_types at_ ON at_.id = aff.affiliation_type_id
        JOIN jurisdictions j ON j.id = aff.jurisdiction_id
        LEFT JOIN organization_names n ON n.organization_id = o.id AND n.is_canonical = TRUE
        LEFT JOIN organization_acronyms a ON a.organization_id = o.id AND a.is_canonical = TRUE
        {_EXACT_JOIN}
        {_KIND_JOIN}
        WHERE at_.slug = 'governing'
          AND (j.id = $1 OR j.slug = $1)
          AND ($2 OR o.archived_at IS NULL)
          AND ($6::boolean IS NULL OR o.active = $6)
          AND ($5::text IS NULL OR o.search_tsv @@ pm_prefix_tsquery('pm_simple', $5))
        ORDER BY
            ex.prio NULLS LAST,  -- exact hits first (#1001)
            ts_rank(o.search_tsv, pm_prefix_tsquery('pm_simple', $5)) DESC NULLS LAST,
            n.name NULLS LAST,
            o.id  -- unique tiebreaker: stable offset pagination under rank/name ties (#297)
        LIMIT $3 OFFSET $4
        """,
        jurisdiction,
        include_archived,
        limit + 1,
        offset,
        q.strip() if q else None,
        active,
    )
    return await _org_search_page(db, rows, limit, offset)


@router.post(
    "/batch-get",
    response_model=OrgBatchGetResponse,
    operation_id="batchGetOrgs",
    openapi_extra={BUCKET_EXTRA_KEY: "read"},
)
async def batch_get_orgs(
    body: OrgBatchGetRequest,
    auth: AuthedKey = Depends(require_key),
    db=Depends(get_db),
) -> OrgBatchGetResponse:
    """Read many orgs in one call: one ``getOrg`` answer per distinct id (#654).

    Each result is the outcome ``getOrg`` would give that id: ``ok`` (200, the
    same body and ETag), ``not_modified`` (304 against ``etags[id]``),
    ``merged`` / ``gone`` (410 with or without ``merged_into``), ``not_found``
    (404). One bad id never fails the batch; text Postgres cannot store fails
    the whole call with 422 at the boundary (#663). Results come in request order,
    duplicates dropped after their first occurrence. Set-based: the query count
    does not grow with the number of ids, except one merge walk per ``merged``.
    """
    ids = list(dict.fromkeys(body.ids))
    results: dict[str, OrgBatchResult] = {}
    rows = await _fetch_org_rows(db, ids)
    owners = await _parent_ownerships(db, list(rows.values()), auth.key_id)

    fresh: list[tuple[Any, str]] = []
    for org_id, row in rows.items():
        etag = make_etag(row["id"], row["updated_at"], owners[org_id])
        if if_none_match_matches(body.etags.get(org_id), etag):
            results[org_id] = OrgBatchNotModified(outcome="not_modified", id=org_id, etag=etag)
        else:
            fresh.append((row, etag))

    details = await _org_details(db, [row for row, _ in fresh], owners)
    for (row, etag), detail in zip(fresh, details, strict=True):
        results[row["id"]] = OrgBatchOk(
            outcome="ok", id=row["id"], etag=etag, org=OrgDetail.model_validate(detail)
        )

    misses = [i for i in ids if i not in rows]
    tombstones = await fetch_tombstones(db, "organization", misses) if misses else {}
    for org_id in misses:
        results[org_id] = await _retired_result(db, org_id, tombstones.get(org_id))

    return OrgBatchGetResponse(results=[results[i] for i in ids])


async def _retired_result(db: Any, org_id: str, tombstone: Any) -> OrgBatchResult:
    """The batch outcome for an id with no live row: ``getOrg``'s 410 or 404."""
    if tombstone is None:
        return OrgBatchNotFound(outcome="not_found", id=org_id)
    merged_into = await resolve_merged_into(db, "organization", tombstone)
    if merged_into is None:
        return OrgBatchGone(outcome="gone", id=org_id, deleted_at=tombstone["deleted_at"])
    return OrgBatchMerged(
        outcome="merged", id=org_id, merged_into=merged_into, deleted_at=tombstone["deleted_at"]
    )


@router.get(
    "/{org_id}",
    response_model=OrgDetail,
    operation_id="getOrg",
    responses=DETAIL_RESPONSES,
)
async def get_org(
    org_id: str,
    request: Request,
    response: Response,
    auth: AuthedKey = Depends(require_key),
    db=Depends(get_db),
) -> Any:
    """Return full org record with names, acronyms, and identifiers.

    ``parent_ownership`` (#882) is relative to the calling key, so the ETag carries it.
    """
    row = (await _fetch_org_rows(db, [org_id])).get(org_id)
    if not row:
        return await not_found_or_gone(db, "organization", org_id, "Organization not found")

    owners = await _parent_ownerships(db, [row], auth.key_id)
    etag = make_etag(row["id"], row["updated_at"], owners[org_id])
    cached = conditional_response(request, response, etag, row["updated_at"])
    if cached is not None:
        return cached

    return (await _org_details(db, [row], owners))[0]


@router.get(
    "/{org_id}/events",
    response_model=EntityEventsResponse,
    operation_id="listOrgEvents",
    responses=NOT_MODIFIED_OR_NOT_FOUND,
)
async def list_org_events(
    org_id: str,
    request: Request,
    response: Response,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _: str = Depends(require_api_key),
    db=Depends(get_db),
) -> Any:
    """Return public, active lifecycle events for an organization."""
    exists = await db.fetchval("SELECT 1 FROM organizations WHERE id = $1", org_id)
    if not exists:
        raise HTTPException(status_code=404, detail="Organization not found")

    etag, last = await events_collection_validator(db, org_id, "organization", limit, offset)
    cached = conditional_response(request, response, etag, last)
    if cached is not None:
        return cached

    rows = await db.fetch(
        """
        SELECT
            ee.id,
            ee.event_year, ee.event_month, ee.event_day,
            ee.event_hour, ee.event_minute, ee.event_second,
            ee.event_at,
            ee.event_place_text, ee.event_place_address_id,
            ee.linked_entity_type, ee.linked_entity_id,
            ee.notes, ee.visibility, ee.verified_at, ee.created_at,
            eet.id AS event_type_id,
            eet.slug AS event_type_slug,
            eet.display_name AS event_type_display_name,
            pa.city AS place_city, pa.region AS place_region,
            pa.standardized AS place_standardized, pa.precision AS place_precision
        FROM entity_events ee
        JOIN entity_event_types eet ON eet.id = ee.event_type_id
        LEFT JOIN addresses pa ON pa.id = ee.event_place_address_id
        WHERE ee.entity_id = $1
          AND ee.entity_type = 'organization'
          AND ee.visibility = 'public'
          AND ee.archived_at IS NULL
        -- ee.id: unique tiebreaker for stable offset pagination under date/created_at ties (#297)
        ORDER BY ee.event_year DESC NULLS LAST, ee.event_month DESC NULLS LAST,
                 ee.event_day DESC NULLS LAST, ee.created_at DESC, ee.id DESC
        LIMIT $2 OFFSET $3
        """,
        org_id,
        limit + 1,
        offset,
    )

    has_more = len(rows) > limit
    page = rows[:limit]

    return {
        "data": [row_to_event(r) for r in page],
        "meta": {
            "limit": limit,
            "offset": offset,
            "count": len(page),
            "has_more": has_more,
        },
    }


async def _fetch_org_rows(db: Any, org_ids: list[str]) -> dict[str, Any]:
    """Fetch the org rows (canonical name + acronym joined) for *org_ids*, keyed by id.

    The row carries ``updated_at``, so a caller computes the ETag from it before
    fetching anything else (version-first, see ``collection_etag``).
    """
    rows = await db.fetch(
        f"""
        SELECT
            o.id,
            o.parent_id,
            o.archived_at,
            o.active,
            o.created_at,
            o.updated_at,
            o.source_key_id,
            n.name,
            a.acronym,
            {_KIND_COLUMNS}
        FROM organizations o
        LEFT JOIN organization_names n ON n.organization_id = o.id AND n.is_canonical = TRUE
        LEFT JOIN organization_acronyms a ON a.organization_id = o.id AND a.is_canonical = TRUE
        {_KIND_JOIN}
        WHERE o.id = ANY($1::text[])
        """,
        org_ids,
    )
    return {r["id"]: r for r in rows}


async def _parent_ownerships(db: Any, rows: list[Any], key_id: str) -> dict[str, Ownership]:
    """Each org's ``parent_ownership`` for the calling key (#882) — one query for a list.

    Read before the ETag, which carries it, so ``getOrg`` and the batch agree.
    """
    held = await dataset_owned(db, "organization", [r["id"] for r in rows])
    return {r["id"]: ownership(r["source_key_id"], key_id, dataset=r["id"] in held) for r in rows}


async def _org_details(
    db: Any, rows: list[Any], owners: dict[str, Ownership]
) -> list[dict[str, Any]]:
    """Build the ``OrgDetail`` payload for each org row, in order.

    The one place the detail payload is assembled — ``getOrg`` passes one row,
    the batch read (#654) many — so the two cannot drift. ``owners`` is
    :func:`_parent_ownerships`' answer for the same rows.
    """
    if not rows:
        return []
    arrays = await _fetch_detail_arrays(db, [r["id"] for r in rows])
    bases = [_org_row_to_dict(r) for r in rows]
    await _annotate_succession(db, bases)

    details = []
    for row, base in zip(rows, bases, strict=True):
        a = arrays[row["id"]]
        details.append(
            {
                **base,
                "parent_ownership": owners[row["id"]],
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "names": a["names"],
                "acronyms": a["acronyms"],
                "identifiers": a["identifiers"],
                "jurisdiction_affiliations": [
                    {
                        "jurisdiction_id": r["jurisdiction_id"],
                        "affiliation_type": {
                            "id": r["affiliation_type_id"],
                            "slug": r["affiliation_type_slug"],
                            "display_name": r["affiliation_type_display_name"],
                        },
                    }
                    for r in a["affiliations"]
                ],
            }
        )
    return details


async def _fetch_detail_arrays(db: Any, org_ids: list[str]) -> dict[str, dict[str, list]]:
    """Fetch names, acronyms, identifiers, and jurisdiction affiliations for many orgs.

    Four queries whatever the number of orgs. Returns ``{org_id: {"names": [...],
    "acronyms": [...], "identifiers": [...], "affiliations": [...]}}``, each list
    in the per-org order ``getOrg`` has always used.
    """
    names = await db.fetch(
        """
        SELECT organization_id, id, name, name_type, is_canonical, effective_start, effective_end
        FROM organization_names
        WHERE organization_id = ANY($1::text[])
        ORDER BY organization_id, is_canonical DESC, name_type, name
        """,
        org_ids,
    )
    acronyms = await db.fetch(
        """
        SELECT organization_id, id, acronym, is_canonical
        FROM organization_acronyms
        WHERE organization_id = ANY($1::text[])
        ORDER BY organization_id, is_canonical DESC, acronym
        """,
        org_ids,
    )
    identifiers = await db.fetch(
        """
        SELECT i.entity_id AS organization_id,
               i.id, i.entity_identifier_type_id AS type_id, t.slug AS type_slug, i.value
        FROM identifiers i
        JOIN entity_identifier_types t ON t.id = i.entity_identifier_type_id
        WHERE i.entity_id = ANY($1::text[]) AND t.entity_type = 'organization'
          AND NOT t.is_internal
        ORDER BY i.entity_id, t.slug, i.value
        """,
        org_ids,
    )
    affiliations = await db.fetch(
        """
        SELECT
            aff.organization_id,
            aff.jurisdiction_id,
            at_.id  AS affiliation_type_id,
            at_.slug AS affiliation_type_slug,
            at_.display_name AS affiliation_type_display_name
        FROM organization_jurisdiction_affiliations aff
        JOIN organization_jurisdiction_affiliation_types at_ ON at_.id = aff.affiliation_type_id
        WHERE aff.organization_id = ANY($1::text[])
        ORDER BY aff.organization_id, at_.slug, aff.jurisdiction_id
        """,
        org_ids,
    )
    out: dict[str, dict[str, list]] = {
        i: {"names": [], "acronyms": [], "identifiers": [], "affiliations": []} for i in org_ids
    }
    for key, rows in (
        ("names", names),
        ("acronyms", acronyms),
        ("identifiers", identifiers),
        ("affiliations", affiliations),
    ):
        for r in rows:
            item = dict(r)
            out[item.pop("organization_id")][key].append(item)
    return out
