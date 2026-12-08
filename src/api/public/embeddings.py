"""Public API v1 — voice embedding endpoints."""

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from src.api.deps import get_db
from src.api.public.deps import AuthedKey, require_scope
from src.api.public.gone import GONE_RESPONSES, not_found_or_gone
from src.api.public.ratelimit import BUCKET_EXTRA_KEY
from src.api.public.responses import CONFLICT, NOT_FOUND
from src.api.public.schemas import (
    EMBEDDING_SOURCE_REF_PATTERN,
    EmbeddingArchiveResponse,
    EmbeddingBatchArchiveResponse,
    EmbeddingListItem,
    EmbeddingListResponse,
    EmbeddingPatchRequest,
    EmbeddingPatchResponse,
    EmbeddingPresenceRequest,
    EmbeddingPresenceResponse,
    EmbeddingPresenceResult,
    EmbeddingWriteRequest,
    EmbeddingWriteResponse,
    IdentifyBatchGroup,
    IdentifyBatchRequest,
    IdentifyBatchResponse,
    IdentifyMatch,
    IdentifyRequest,
    IdentifyResponse,
    SearchMeta,
    VerifyBatchGroup,
    VerifyBatchRequest,
    VerifyBatchResponse,
    VerifyRequest,
    VerifyResponse,
    VerifyResult,
)
from src.core.db import generate_id
from src.core.embedding_registry import EmbeddingRegistry, ModelMeta

router = APIRouter(prefix="/people", tags=["public-api"])


def _get_registry(request: Request) -> EmbeddingRegistry:
    """Return the startup-loaded embedding model registry from app state."""
    return request.app.state.embedding_registry


def _vec_str(embedding: list[float]) -> str:
    """Format a Python list as a pgvector literal: ``[f1,f2,...]``."""
    return "[" + ",".join(str(v) for v in embedding) + "]"


def _require_queryable_model(model_id: str, registry: EmbeddingRegistry) -> ModelMeta:
    """Return ModelMeta or raise 422 for an unknown or non-queryable model.

    Gate for verify-family *read* endpoints (verify, verify-batch, presence):
    they 422 here rather than returning empty results — an all-null response
    would be indistinguishable from "no candidate has enrollments" (#299).
    Lifecycle/metadata endpoints use ``_require_model`` (existence only).
    """
    meta = registry.get(model_id)
    if meta is None or not meta.is_queryable:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown or non-queryable embedding model '{model_id}'",
        )
    return meta


def _clamp_top_k(top_k: int) -> int:
    """Clamp identify's ``top_k`` to [1, 25] — silently, never a 422."""
    return min(max(top_k, 1), 25)


def _identify_match(r: asyncpg.Record) -> IdentifyMatch:
    """Build one identify match from a row of either identify query."""
    return IdentifyMatch(
        person_id=r["person_id"],
        person_name=r["person_name"],
        similarity=float(r["similarity"]),
        embedding_id=r["embedding_id"],
        source_job_id=r["source_job_id"],
        recorded_at=r["recorded_at"],
    )


@router.post(
    "/identify",
    response_model=IdentifyResponse,
    operation_id="identifyPersonByVoice",
    openapi_extra={BUCKET_EXTRA_KEY: "read"},
)
async def identify_person(
    body: IdentifyRequest,
    _auth: AuthedKey = Depends(require_scope("voice_embeddings:read")),
    db=Depends(get_db),
    registry: EmbeddingRegistry = Depends(_get_registry),
) -> IdentifyResponse:
    """Return the top-k persons whose stored embeddings best match the query vector.

    Returns ``matches: []`` when the model is unknown or has no active embeddings.
    422 when the embedding dimension does not match the model's expected
    dimension, or the embedding is invalid (zero vector, non-finite values).
    """
    top_k = _clamp_top_k(body.top_k)

    meta = registry.get(body.model_id)
    if meta is None or not meta.is_queryable:
        return IdentifyResponse(matches=[])

    if len(body.embedding) != meta.dimension:
        raise HTTPException(
            status_code=422,
            detail=f"Embedding dimension {len(body.embedding)} does not match "
            f"model '{meta.model_id}' expected {meta.dimension}",
        )

    table = meta.table_name  # registry-controlled — not user input
    op = meta.operator
    vec = _vec_str(body.embedding)

    # An HNSW scan; it fills top_k past dead index entries only because every
    # pool connection starts with hnsw.iterative_scan set (POOL_SERVER_SETTINGS, #664).
    rows = await db.fetch(
        f"""
        SELECT e.id           AS embedding_id,
               e.person_id,
               v.display_name AS person_name,
               1 - (e.embedding {op} $1::vector) AS similarity,
               e.source_job_id,
               e.recorded_at
        FROM {table} e
        LEFT JOIN v_person_display_names v ON v.person_id = e.person_id
        WHERE e.archived_at IS NULL
        ORDER BY e.embedding {op} $1::vector
        LIMIT $2
        """,
        vec,
        top_k,
    )

    return IdentifyResponse(matches=[_identify_match(r) for r in rows])


@router.post(
    "/identify-batch",
    response_model=IdentifyBatchResponse,
    operation_id="identifyPeopleByVoiceBatch",
    openapi_extra={BUCKET_EXTRA_KEY: "read"},
)
async def identify_person_batch(
    body: IdentifyBatchRequest,
    _auth: AuthedKey = Depends(require_scope("voice_embeddings:read")),
    db=Depends(get_db),
    registry: EmbeddingRegistry = Depends(_get_registry),
) -> IdentifyBatchResponse:
    """Return the top-k matches for each of N query embeddings (#638).

    Multi-embedding form of ``/identify`` — one group per query embedding, in
    ``embeddings`` request order, each holding what ``/identify`` returns for
    that embedding alone — exact-distance ties, which ``/identify`` leaves in
    index order, are ordered by ``embedding_id``.  One SQL round-trip and one
    read-bucket token regardless of N.

    Identify semantics, not verify's: an unknown or non-queryable model yields
    ``matches: []`` in every group.  422 when any embedding is invalid (zero
    vector, non-finite values) or its dimension mismatches the model (the
    detail names the failing index) — the whole call, never a partial result.
    """
    top_k = _clamp_top_k(body.top_k)

    meta = registry.get(body.model_id)
    if meta is None or not meta.is_queryable:
        return IdentifyBatchResponse(
            results=[
                IdentifyBatchGroup(embedding_index=idx, matches=[])
                for idx in range(len(body.embeddings))
            ]
        )

    for i, emb in enumerate(body.embeddings):
        if len(emb) != meta.dimension:
            raise HTTPException(
                status_code=422,
                detail=f"Embedding at index {i} has dimension {len(emb)}; "
                f"model '{meta.model_id}' expected {meta.dimension}",
            )

    table = meta.table_name  # registry-controlled — not user input
    op = meta.operator
    vecs = [_vec_str(e) for e in body.embeddings]

    # The LATERAL body is /identify's query with the query vector as an outer
    # reference, so each embedding keeps the same ANN index scan; WITH
    # ORDINALITY carries its request position.  The outer id tiebreak only
    # orders exact-distance ties, which /identify leaves unordered.
    rows = await db.fetch(
        f"""
        SELECT (q.idx - 1)::int AS embedding_index,
               m.embedding_id,
               m.person_id,
               v.display_name AS person_name,
               1 - m.distance AS similarity,
               m.source_job_id,
               m.recorded_at
          FROM (SELECT t.idx, t.vec::vector AS vec
                  FROM unnest($1::text[]) WITH ORDINALITY AS t(vec, idx)) q
         CROSS JOIN LATERAL (
               SELECT e.id AS embedding_id,
                      e.person_id,
                      e.embedding {op} q.vec AS distance,
                      e.source_job_id,
                      e.recorded_at
                 FROM {table} e
                WHERE e.archived_at IS NULL
                ORDER BY e.embedding {op} q.vec
                LIMIT $2
               ) m
          LEFT JOIN v_person_display_names v ON v.person_id = m.person_id
         ORDER BY q.idx, m.distance, m.embedding_id
        """,
        vecs,
        top_k,
    )

    grouped: list[list[IdentifyMatch]] = [[] for _ in body.embeddings]
    for r in rows:
        grouped[r["embedding_index"]].append(_identify_match(r))

    return IdentifyBatchResponse(
        results=[
            IdentifyBatchGroup(embedding_index=idx, matches=matches)
            for idx, matches in enumerate(grouped)
        ]
    )


@router.post(
    "/verify",
    response_model=VerifyResponse,
    operation_id="verifyPersonByVoice",
    openapi_extra={BUCKET_EXTRA_KEY: "read"},
)
async def verify_person(
    body: VerifyRequest,
    _auth: AuthedKey = Depends(require_scope("voice_embeddings:read")),
    db=Depends(get_db),
    registry: EmbeddingRegistry = Depends(_get_registry),
) -> VerifyResponse:
    """Score the query embedding against a declared candidate set (#299).

    Closed-set verification, not open-set identification: one result per
    requested person_id, always, in request order (duplicates deduped, first
    occurrence wins).  ``similarity`` is the best (max cosine) across the
    person's active embeddings under ``model_id``; ``embedding_id`` is the
    winning enrollment.  A person with no active embeddings — including an
    unknown or archived person id — returns ``similarity: null,
    embedding_id: null, n_embeddings: 0``.  No server-side thresholding.

    Unlike identify's ``matches: []`` convention, an unknown or non-queryable
    model is a 422 — an all-null response would be indistinguishable from
    "no candidate has enrollments".  422 also on dimension mismatch.
    """
    meta = _require_queryable_model(body.model_id, registry)

    if len(body.embedding) != meta.dimension:
        raise HTTPException(
            status_code=422,
            detail=f"Embedding dimension {len(body.embedding)} does not match "
            f"model '{meta.model_id}' expected {meta.dimension}",
        )

    ordered_ids = list(dict.fromkeys(body.person_ids))

    table = meta.table_name  # registry-controlled — not user input
    op = meta.operator
    vec = _vec_str(body.embedding)

    # Aggregate form deliberately avoids the HNSW index (exact scores, no ANN
    # recall loss on a filtered scan); the person_id btree bounds the work to
    # the candidates' own rows.
    rows = await db.fetch(
        f"""
        SELECT person_id,
               count(*) AS n_embeddings,
               1 - min(embedding {op} $1::vector) AS similarity,
               -- id breaks exact-distance ties (identical enrollments) so the
               -- winning embedding_id is deterministic across calls (CR #299)
               (array_agg(id ORDER BY embedding {op} $1::vector, id))[1] AS embedding_id
          FROM {table}
         WHERE archived_at IS NULL
           AND person_id = ANY($2::text[])
         GROUP BY person_id
        """,
        vec,
        ordered_ids,
    )
    scored = {r["person_id"]: r for r in rows}

    return VerifyResponse(
        results=[
            VerifyResult(
                person_id=pid,
                similarity=float(scored[pid]["similarity"]) if pid in scored else None,
                embedding_id=scored[pid]["embedding_id"] if pid in scored else None,
                n_embeddings=scored[pid]["n_embeddings"] if pid in scored else 0,
            )
            for pid in ordered_ids
        ]
    )


@router.post(
    "/verify-batch",
    response_model=VerifyBatchResponse,
    operation_id="verifyPeopleByVoiceBatch",
    openapi_extra={BUCKET_EXTRA_KEY: "read"},
)
async def verify_person_batch(
    body: VerifyBatchRequest,
    _auth: AuthedKey = Depends(require_scope("voice_embeddings:read")),
    db=Depends(get_db),
    registry: EmbeddingRegistry = Depends(_get_registry),
) -> VerifyBatchResponse:
    """Score N query embeddings against one declared candidate set (#310).

    Multi-embedding form of ``/verify`` — one group per query embedding, in
    ``embeddings`` request order, each carrying the full per-candidate result
    list with #299 semantics (candidate request order, dedup first-occurrence
    wins, ``similarity: null`` = no active enrollment, best enrollment wins
    with a deterministic id tiebreak).  One SQL round-trip regardless of N.

    422 on unknown/non-queryable model, or when any embedding's dimension
    mismatches (the detail names the failing index).
    """
    meta = _require_queryable_model(body.model_id, registry)

    for i, emb in enumerate(body.embeddings):
        if len(emb) != meta.dimension:
            raise HTTPException(
                status_code=422,
                detail=f"Embedding at index {i} has dimension {len(emb)}; "
                f"model '{meta.model_id}' expected {meta.dimension}",
            )

    ordered_ids = list(dict.fromkeys(body.person_ids))

    table = meta.table_name  # registry-controlled — not user input
    op = meta.operator
    vecs = [_vec_str(e) for e in body.embeddings]

    # Same exact-scan shape as /verify (no ANN recall loss); WITH ORDINALITY
    # carries each query vector's request position through the aggregate.
    rows = await db.fetch(
        f"""
        SELECT (q.idx - 1)::int AS embedding_index,
               e.person_id,
               count(*) AS n_embeddings,
               1 - min(e.embedding {op} q.vec) AS similarity,
               (array_agg(e.id ORDER BY e.embedding {op} q.vec, e.id))[1] AS embedding_id
          FROM (SELECT t.idx, t.vec::vector AS vec
                  FROM unnest($1::text[]) WITH ORDINALITY AS t(vec, idx)) q
         CROSS JOIN {table} e
         WHERE e.archived_at IS NULL
           AND e.person_id = ANY($2::text[])
         GROUP BY q.idx, e.person_id
        """,
        vecs,
        ordered_ids,
    )
    scored = {(r["embedding_index"], r["person_id"]): r for r in rows}

    def _result(idx: int, pid: str) -> VerifyResult:
        r = scored.get((idx, pid))
        return VerifyResult(
            person_id=pid,
            similarity=float(r["similarity"]) if r is not None else None,
            embedding_id=r["embedding_id"] if r is not None else None,
            n_embeddings=r["n_embeddings"] if r is not None else 0,
        )

    return VerifyBatchResponse(
        results=[
            VerifyBatchGroup(
                embedding_index=idx,
                results=[_result(idx, pid) for pid in ordered_ids],
            )
            for idx in range(len(body.embeddings))
        ]
    )


@router.post(
    "/embeddings/presence",
    response_model=EmbeddingPresenceResponse,
    operation_id="queryEmbeddingPresence",
    openapi_extra={BUCKET_EXTRA_KEY: "read"},
)
async def query_embedding_presence(
    body: EmbeddingPresenceRequest,
    _auth: AuthedKey = Depends(require_scope("voice_embeddings:read")),
    db=Depends(get_db),
    registry: EmbeddingRegistry = Depends(_get_registry),
) -> EmbeddingPresenceResponse:
    """Bulk enrollment-presence query (#310).

    Returns the active-embedding count under ``model_id`` for each requested
    person_id — one result per id, request order, duplicates deduped (first
    occurrence wins).  An unknown/archived person or one with no active
    enrollments returns ``n_embeddings: 0`` (no 404).  Presence exists to
    pre-filter verify candidate sets, so a non-queryable model is a 422,
    mirroring verify.
    """
    meta = _require_queryable_model(body.model_id, registry)

    ordered_ids = list(dict.fromkeys(body.person_ids))

    table = meta.table_name  # registry-controlled — not user input
    rows = await db.fetch(
        f"""
        SELECT person_id, count(*) AS n_embeddings
          FROM {table}
         WHERE archived_at IS NULL
           AND person_id = ANY($1::text[])
         GROUP BY person_id
        """,
        ordered_ids,
    )
    counts = {r["person_id"]: r["n_embeddings"] for r in rows}

    return EmbeddingPresenceResponse(
        results=[
            EmbeddingPresenceResult(person_id=pid, n_embeddings=counts.get(pid, 0))
            for pid in ordered_ids
        ]
    )


@router.post(
    "/{person_id}/embeddings",
    response_model=EmbeddingWriteResponse,
    operation_id="writePersonEmbedding",
    responses={**GONE_RESPONSES, **CONFLICT},
)
async def write_person_embedding(
    person_id: str,
    body: EmbeddingWriteRequest,
    auth: AuthedKey = Depends(require_scope("voice_embeddings:write")),
    db=Depends(get_db),
    registry: EmbeddingRegistry = Depends(_get_registry),
) -> EmbeddingWriteResponse | JSONResponse:
    """Write a voice embedding observation for a person.

    Idempotent on the (source_service, source_job_id, source_segment, person_id,
    source_ref) unique constraint, NULLS NOT DISTINCT — a missing ``source.ref``
    is one slot of its own (#972).  A duplicate write against an *active* row
    returns 200 with the existing row's id.  409 if the conflicting row is
    archived (restore or change the provenance key first).
    404 if the person does not exist or is archived; 410 if it was merged away
    (``merged_into`` names the survivor) or deleted (#982).
    422 on dimension mismatch, unknown/write-disabled model, or invalid
    embedding (zero vector, non-finite values).
    """
    meta = registry.get(body.model_id)
    if meta is None or not meta.accepts_writes:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown or write-disabled embedding model '{body.model_id}'",
        )

    if len(body.embedding) != meta.dimension:
        raise HTTPException(
            status_code=422,
            detail=f"Embedding dimension {len(body.embedding)} does not match "
            f"model '{meta.model_id}' expected {meta.dimension}",
        )

    person = await db.fetchrow(
        "SELECT id, archived_at FROM people WHERE id = $1",
        person_id,
    )
    if person is None:
        return await not_found_or_gone(db, "person", person_id, "Person not found")
    if person["archived_at"] is not None:
        raise HTTPException(status_code=404, detail="Person not found")

    table = meta.table_name  # registry-controlled — not user input
    new_id = generate_id()
    vec = _vec_str(body.embedding)

    # The person check above takes no lock. A write racing a person merge (#979)
    # waits in the FK check on the merge's FOR UPDATE and finds the person gone
    # when the merge commits: answer as the person check would have, from the
    # tombstone the merge committed with the delete (410, #982; 404 without
    # one). The savepoint keeps the connection's transaction usable for that read.
    try:
        async with db.transaction():
            row = await db.fetchrow(
                f"""
                INSERT INTO {table}
                    (id, person_id, embedding, embedding_dim,
                     activity_ms, audio_sample_rate_hz,
                     source_service, source_job_id, source_segment, source_ref,
                     recorded_at, created_by_key_id)
                VALUES ($1, $2, $3::vector, $4, $5, $6, $7, $8, $9, $10, $11, $12)
                ON CONFLICT (source_service, source_job_id, source_segment, person_id, source_ref)
                DO NOTHING
                RETURNING id, created_at
                """,
                new_id,
                person_id,
                vec,
                len(body.embedding),
                body.activity_ms,
                body.audio_sample_rate_hz,
                body.source.service,
                body.source.job_id,
                body.source.segment,
                body.source.ref,
                body.source.recorded_at,
                auth.key_id,
            )
    except asyncpg.ForeignKeyViolationError as exc:
        # Matched on the column, not the constraint: an auto-named FK truncates
        # at 63 characters, so a longer model table's name would not match.
        if not (exc.detail or "").startswith("Key (person_id)="):
            raise
        return await not_found_or_gone(db, "person", person_id, "Person not found")

    if row is None:
        # Conflict — fetch the active existing row only, on the full key. The ref
        # matches null-safely, as the key does: a no-ref write must never pick up
        # a ref'd row on the same segment, nor the other way round (#972).
        row = await db.fetchrow(
            f"""
            SELECT id, created_at FROM {table}
            WHERE source_service = $1
              AND source_job_id  = $2
              AND source_segment = $3
              AND person_id      = $4
              AND source_ref IS NOT DISTINCT FROM $5
              AND archived_at IS NULL
            """,
            body.source.service,
            body.source.job_id,
            body.source.segment,
            person_id,
            body.source.ref,
        )
        if row is None:
            # The only matching row is archived — the slot is occupied but inactive
            raise HTTPException(
                status_code=409,
                detail=(
                    "An archived embedding with this provenance already exists. "
                    "Restore it before reusing this provenance key, or use "
                    "PATCH to correct its metadata."
                ),
            )

    return EmbeddingWriteResponse(
        embedding_id=row["id"],
        person_id=person_id,
        created_at=row["created_at"],
    )


def _require_model(model_id: str, registry: EmbeddingRegistry) -> ModelMeta:
    """Return ModelMeta or raise 422 for unknown model_id.

    Existence-only gate for lifecycle/metadata endpoints (patch, delete,
    restore, list) — archives/listings must stay reachable even for a model
    whose querying or writes are disabled.  Scoring endpoints use
    ``_require_queryable_model`` instead.
    """
    meta = registry.get(model_id)
    if meta is None:
        raise HTTPException(
            status_code=422,
            detail=f"Unknown embedding model '{model_id}'",
        )
    return meta


@router.patch(
    "/{person_id}/embeddings/{embedding_id}",
    response_model=EmbeddingPatchResponse,
    operation_id="patchPersonEmbedding",
    responses={**NOT_FOUND, **CONFLICT},
)
async def patch_person_embedding(
    person_id: str,
    embedding_id: str,
    body: EmbeddingPatchRequest,
    model_id: str = Query(...),
    _auth: AuthedKey = Depends(require_scope("voice_embeddings:write")),
    db=Depends(get_db),
    registry: EmbeddingRegistry = Depends(_get_registry),
) -> EmbeddingPatchResponse:
    """Update mutable metadata fields on an active voice embedding.

    Only ``activity_ms``, ``audio_sample_rate_hz``, and ``recorded_at`` are
    patchable.  The embedding vector, ``model_id``, and provenance key fields
    (``source_service``, ``source_job_id``, ``source_segment``) are identity
    and cannot be changed.

    404 if the embedding is not found — also under a merged-away person id,
    never 410: the route answers for the embedding, which a merge moved to the
    survivor (#979/#982).
    409 if the embedding is archived (restore it first).
    422 for unknown model or if no fields are provided.
    """
    meta = _require_model(model_id, registry)
    table = meta.table_name  # registry-controlled — not user input

    updates: dict[str, object] = {}
    if body.activity_ms is not None:
        updates["activity_ms"] = body.activity_ms
    if body.audio_sample_rate_hz is not None:
        updates["audio_sample_rate_hz"] = body.audio_sample_rate_hz
    if body.recorded_at is not None:
        updates["recorded_at"] = body.recorded_at

    existing = await db.fetchrow(
        f"SELECT id, archived_at FROM {table} WHERE id = $1 AND person_id = $2",
        embedding_id,
        person_id,
    )
    if existing is None:
        raise HTTPException(status_code=404, detail="Embedding not found")
    if existing["archived_at"] is not None:
        raise HTTPException(
            status_code=409, detail="Embedding is archived; restore it before patching"
        )

    cols = list(updates.keys())
    vals = list(updates.values())
    set_clause = ", ".join(f"{col} = ${i + 3}" for i, col in enumerate(cols))

    row = await db.fetchrow(
        f"""
        UPDATE {table}
           SET {set_clause}
         WHERE id = $1 AND person_id = $2 AND archived_at IS NULL
         RETURNING id, person_id, activity_ms, audio_sample_rate_hz, recorded_at, created_at
        """,
        embedding_id,
        person_id,
        *vals,
    )
    if row is None:
        # Archived between the pre-check SELECT and the UPDATE (concurrent archive)
        raise HTTPException(
            status_code=409, detail="Embedding is archived; restore it before patching"
        )

    return EmbeddingPatchResponse(
        embedding_id=row["id"],
        person_id=row["person_id"],
        activity_ms=row["activity_ms"],
        audio_sample_rate_hz=row["audio_sample_rate_hz"],
        recorded_at=row["recorded_at"],
        created_at=row["created_at"],
    )


@router.delete(
    "/{person_id}/embeddings/{embedding_id}",
    response_model=EmbeddingArchiveResponse,
    operation_id="softDeletePersonEmbedding",
    responses=NOT_FOUND,
)
async def soft_delete_embedding(
    person_id: str,
    embedding_id: str,
    model_id: str = Query(...),
    _auth: AuthedKey = Depends(require_scope("voice_embeddings:write")),
    db=Depends(get_db),
    registry: EmbeddingRegistry = Depends(_get_registry),
) -> EmbeddingArchiveResponse:
    """Soft-delete a single embedding row by setting ``archived_at``.

    Idempotent — re-deleting an already-archived row returns 200 with the
    existing ``archived_at``.  404 if the embedding or person is not found —
    under a merged-away person id too, as on patch (#982).
    """
    meta = _require_model(model_id, registry)
    table = meta.table_name  # registry-controlled — not user input

    row = await db.fetchrow(
        f"""
        UPDATE {table}
           SET archived_at = COALESCE(archived_at, now())
         WHERE id = $1 AND person_id = $2
         RETURNING id, archived_at
        """,
        embedding_id,
        person_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Embedding not found")

    return EmbeddingArchiveResponse(
        embedding_id=row["id"],
        archived_at=row["archived_at"],
    )


@router.delete(
    "/{person_id}/embeddings",
    response_model=EmbeddingBatchArchiveResponse,
    operation_id="batchSoftDeletePersonEmbeddings",
    responses=GONE_RESPONSES,
)
async def batch_soft_delete_embeddings(
    person_id: str,
    model_id: str = Query(...),
    source_job_id: str = Query(...),
    _auth: AuthedKey = Depends(require_scope("voice_embeddings:write")),
    db=Depends(get_db),
    registry: EmbeddingRegistry = Depends(_get_registry),
) -> EmbeddingBatchArchiveResponse | JSONResponse:
    """Batch soft-delete all active embeddings for ``person_id`` matching ``source_job_id``.

    Every row under the job goes, whatever its ``source_ref`` (#972) — the
    no-ref row and every ref'd row alike.  Already-archived rows are skipped.
    Returns ``archived_count`` (may be 0).
    404 if the person does not exist or is archived; 410 if it was merged away
    or deleted (#982) — a merge moved its rows to ``merged_into`` (#979).
    """
    meta = _require_model(model_id, registry)
    table = meta.table_name  # registry-controlled — not user input
    person = await db.fetchrow(
        "SELECT id, archived_at FROM people WHERE id = $1",
        person_id,
    )
    if person is None:
        return await not_found_or_gone(db, "person", person_id, "Person not found")
    if person["archived_at"] is not None:
        raise HTTPException(status_code=404, detail="Person not found")

    rows = await db.fetch(
        f"""
        UPDATE {table}
           SET archived_at = now()
         WHERE person_id = $1 AND source_job_id = $2 AND archived_at IS NULL
         RETURNING id
        """,
        person_id,
        source_job_id,
    )
    return EmbeddingBatchArchiveResponse(archived_count=len(rows))


@router.post(
    "/{person_id}/embeddings/{embedding_id}/restore",
    response_model=EmbeddingArchiveResponse,
    operation_id="restorePersonEmbedding",
    responses={**NOT_FOUND, **CONFLICT},
)
async def restore_embedding(
    person_id: str,
    embedding_id: str,
    model_id: str = Query(...),
    _auth: AuthedKey = Depends(require_scope("voice_embeddings:write")),
    db=Depends(get_db),
    registry: EmbeddingRegistry = Depends(_get_registry),
) -> EmbeddingArchiveResponse:
    """Restore a soft-deleted embedding by clearing ``archived_at``.

    404 if the embedding is not found — under a merged-away person id too, as
    on patch (#982).  409 if it is already active.
    """
    meta = _require_model(model_id, registry)
    table = meta.table_name  # registry-controlled — not user input

    existing = await db.fetchrow(
        f"SELECT id, archived_at FROM {table} WHERE id = $1 AND person_id = $2",
        embedding_id,
        person_id,
    )
    if existing is None:
        raise HTTPException(status_code=404, detail="Embedding not found")
    if existing["archived_at"] is None:
        raise HTTPException(status_code=409, detail="Embedding is already active")

    await db.execute(
        f"UPDATE {table} SET archived_at = NULL WHERE id = $1 AND person_id = $2",
        embedding_id,
        person_id,
    )
    return EmbeddingArchiveResponse(embedding_id=embedding_id, archived_at=None)


@router.get(
    "/{person_id}/embeddings",
    response_model=EmbeddingListResponse,
    operation_id="listPersonEmbeddings",
    responses=GONE_RESPONSES,
)
async def list_person_embeddings(
    person_id: str,
    model_id: str = Query(...),
    include_archived: bool = Query(default=False),
    source_job_id: str | None = Query(default=None),
    source_segment: int | None = Query(default=None),
    source_ref: str | None = Query(default=None, pattern=EMBEDDING_SOURCE_REF_PATTERN),
    has_source_ref: bool | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    _auth: AuthedKey = Depends(require_scope("voice_embeddings:read")),
    db=Depends(get_db),
    registry: EmbeddingRegistry = Depends(_get_registry),
) -> EmbeddingListResponse | JSONResponse:
    """List voice embeddings for a person.

    By default returns only active (non-archived) rows.  Pass
    ``include_archived=true`` to include archived rows.  Pass ``source_job_id``
    to restrict the list to a single provenance job (index-backed; mirrors the
    batch-delete surface) — omit it to enumerate the person's full set.  Pass
    ``source_segment`` with ``source_job_id`` to pinpoint one provenance row
    (#299 — e.g. finding the archived row behind a write 409 in a single call).
    ``source_ref`` (#972) narrows to rows with that ref; ``has_source_ref=false``
    to rows with no ref (the key's null slot — a pre-ref write's 409 recovery),
    ``true`` to ref'd rows.  Omit both for any.  ``source_ref`` with
    ``has_source_ref=false`` asks for a ref and no ref at once: 422.
    404 if the person does not exist or is archived; 410 if it was merged away
    or deleted (#982) — a merge moved its rows to ``merged_into`` (#979).
    """
    if source_ref is not None and has_source_ref is False:
        raise HTTPException(
            status_code=422,
            detail="source_ref and has_source_ref=false contradict each other",
        )
    meta = _require_model(model_id, registry)
    table = meta.table_name  # registry-controlled — not user input
    person = await db.fetchrow(
        "SELECT id, archived_at FROM people WHERE id = $1",
        person_id,
    )
    if person is None:
        return await not_found_or_gone(db, "person", person_id, "Person not found")
    if person["archived_at"] is not None:
        raise HTTPException(status_code=404, detail="Person not found")

    rows = await db.fetch(
        f"""
        SELECT id, source_job_id, source_segment, source_ref, recorded_at,
               activity_ms, archived_at, created_at
          FROM {table}
         WHERE person_id = $1
           AND ($2 OR archived_at IS NULL)
           AND ($5::text IS NULL OR source_job_id = $5)
           AND ($6::int IS NULL OR source_segment = $6)
           AND ($7::text IS NULL OR source_ref = $7)
           AND ($8::bool IS NULL OR (source_ref IS NOT NULL) = $8)
         -- id (ULID PK) is a unique tiebreaker: required so offset pagination
         -- is stable when rows share a created_at, e.g. bulk-ingested from one
         -- job (#297).
         ORDER BY created_at DESC, id DESC
         LIMIT $3 OFFSET $4
        """,
        person_id,
        include_archived,
        limit + 1,
        offset,
        source_job_id,
        source_segment,
        source_ref,
        has_source_ref,
    )

    has_more = len(rows) > limit
    page = rows[:limit]

    count_row = await db.fetchrow(
        f"""
        SELECT count(*) AS n FROM {table}
         WHERE person_id = $1 AND ($2 OR archived_at IS NULL)
           AND ($3::text IS NULL OR source_job_id = $3)
           AND ($4::int IS NULL OR source_segment = $4)
           AND ($5::text IS NULL OR source_ref = $5)
           AND ($6::bool IS NULL OR (source_ref IS NOT NULL) = $6)
        """,
        person_id,
        include_archived,
        source_job_id,
        source_segment,
        source_ref,
        has_source_ref,
    )

    return EmbeddingListResponse(
        data=[
            EmbeddingListItem(
                embedding_id=r["id"],
                model_id=model_id,
                source_job_id=r["source_job_id"],
                source_segment=r["source_segment"],
                source_ref=r["source_ref"],
                recorded_at=r["recorded_at"],
                activity_ms=r["activity_ms"],
                archived_at=r["archived_at"],
                created_at=r["created_at"],
            )
            for r in page
        ],
        meta=SearchMeta(
            limit=limit,
            offset=offset,
            count=count_row["n"],
            has_more=has_more,
        ),
    )
