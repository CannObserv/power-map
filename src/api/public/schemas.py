"""Pydantic response models for the public API v1."""

import math
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from src.core.citations import CITABLE_ENTITY_TYPES, CITABLE_FIELDS
from src.core.normalizers.email import EmailNormalizer
from src.core.record_ownership import Ownership
from src.core.refusals import ObservationReasonCode

# The `entity_identifier_types.entity_type` CHECK vocabulary. Aliased because
# this module's own `EntityType` (below) is a *different*, wider set — the
# entity kinds the wire addresses, which include `role` and
# `role_assignment_relationship`. Imported rather than re-declared so the
# published contract inherits the schema-parity guard in tests/core/test_types.py.
from src.core.types import EntityType as IdentifierEntityType
from src.core.types import MembershipType, PersonNameType

EntityType = Literal[
    "person",
    "organization",
    "jurisdiction",
    "role",
    "role_assignment",
    "role_assignment_relationship",
]


def _validate_embedding_values(v: list[float]) -> list[float]:
    """Reject non-finite elements and the zero vector (#299).

    Python's json.loads accepts bare ``NaN``/``Infinity`` literals, so they
    survive ``list[float]`` validation and would otherwise error deep in the
    pgvector layer (500). A zero-norm vector makes cosine similarity NaN,
    which serializes as ``similarity: null`` and breaks the response contract.
    """
    if any(not math.isfinite(x) for x in v):
        raise ValueError("embedding must contain only finite values")
    if all(x == 0.0 for x in v):
        raise ValueError("embedding must not be the zero vector")
    return v


# Shared by identify / verify / write request models — every embedding that
# crosses the API boundary is finite and non-zero, so cosine similarity over
# stored vectors can never be NaN.
EmbeddingVector = Annotated[list[float], AfterValidator(_validate_embedding_values)]


def fmt_ts(v: datetime | None) -> str | None:
    """Serialize a UTC datetime to ISO 8601 with Z suffix.

    `timespec="microseconds"` keeps the fraction fixed-width (#440): bare
    `.isoformat()` drops it entirely at whole seconds, so a client-supplied
    second-precision value — `recorded_at`, `accessed_at` — came back as
    `…T12:00:00Z` and broke consumers parsing `%S.%fZ`. The published contract
    (`docs/PUBLIC_API.md`, AGENTS.md) is six digits, always.
    """
    return v.isoformat(timespec="microseconds").replace("+00:00", "Z") if v else None


# What every timestamp serializer returns. The serializer's *return* annotation
# — not the `datetime` field's — is what pydantic publishes, so it carries two
# things the field would otherwise have supplied: the `format: date-time` marker
# a bare `-> str` erases, leaving generated clients with an untyped string
# (#440/7), and the nullability, which must match the field's own (#440/4) —
# `TimestampStr | None` on a required field advertises a null that can never
# occur. A serializer covering both required and optional fields is therefore
# split in two, one decorator per shape.
TimestampStr = Annotated[str, Field(json_schema_extra={"format": "date-time"})]


class OrgLifespan(BaseModel):
    """Org validity window (#469): start from the earliest `founded` event
    (earliest date within its precision), end from `v_org_lifespan` (latest
    date within precision of the earliest dissolved/merged_with/dated
    succeeded_by event). Either side null when no dated event bounds it."""

    start: date | None = None
    end: date | None = None


class OrgExactMatch(BaseModel):
    """The stored name or acronym that a search's ``q`` named exactly (#1001).

    Exact means equal after both sides are lowercased, trimmed and have each
    whitespace run collapsed to one space; punctuation still counts. ``value``
    is the stored string, as written. ``name_type`` is the name's type (legal,
    dba, former) and null for an acronym.
    """

    field: Literal["name", "acronym"]
    value: str
    is_canonical: bool
    name_type: str | None


class OrgBase(BaseModel):
    """Fields shared by an org search result and the org detail record."""

    id: str
    name: str | None = None
    acronym: str | None = None
    slug: str | None = None
    parent_id: str | None = None
    archived_at: datetime | None = None
    # Orgs-only domain axis (#240): operationally live vs. dissolved/defunct.
    # Orthogonal to archived_at. On search rows too since #1048 (reversing #240's
    # detail-only call), where `GET /orgs/search?active=` filters by it.
    # Required (no default): `_org_row_to_dict` maps it for search and detail, and
    # a default would silently mask a query that forgot to select `o.active`.
    active: bool
    # #469 succession annotation: one row per source key, continuity as an edge.
    # succeeded_by null = chain head ("the current manifestation"). lifespan is
    # required (no default) per the #240 `active` precedent: every handler runs
    # `_annotate_succession`, and a default would silently mask one that forgot.
    lifespan: OrgLifespan
    succeeds: str | None = None
    succeeded_by: str | None = None
    # #877 D9: the resolved kind, an `org-kinds` slug (a plain string, so a kind
    # added later never breaks an older client), and who decided it: `rules`,
    # `ai` or `operator`. Both null while undecided, dismissed or cleared.
    # Required (no default), as `lifespan`: every handler maps its row through
    # `_org_row_to_dict`, and a default would mask one whose query forgot them.
    org_kind_slug: str | None
    org_kind_source: str | None

    @field_serializer("archived_at")
    def _serialize_archived_at(self, v: datetime | None) -> TimestampStr | None:
        return fmt_ts(v)


class OrgSearchResult(OrgBase):
    """Single item in a search response."""

    # #1001: how q named this org exactly; null for a fuzzy or prefix hit, and in
    # identifier or q-less jurisdiction mode. When several stored strings equal q,
    # the first of canonical name, canonical acronym, other names, other acronyms.
    # Required (no default), as `lifespan`: a handler that forgot it would read as
    # "no exact match" and send a client to ask its operator.
    exact_match: OrgExactMatch | None


class SearchMeta(BaseModel):
    """Pagination metadata shared by all search responses."""

    limit: int
    offset: int
    count: int
    has_more: bool


class OrgSearchResponse(BaseModel):
    """Envelope for paginated org search results."""

    data: list[OrgSearchResult]
    meta: SearchMeta


class OrgName(BaseModel):
    """A single name variant for an organization."""

    id: str
    name: str
    name_type: str
    is_canonical: bool
    # Real-world validity (#239). YYYY-MM-DD; null start = unknown lower bound,
    # null end = still in effect. Consumers filter this list by date to resolve
    # "which name was in effect when".
    effective_start: date | None = None
    effective_end: date | None = None


class OrgAcronym(BaseModel):
    """A single acronym for an organization."""

    id: str
    acronym: str
    is_canonical: bool


class OrgIdentifier(BaseModel):
    """An external identifier attached to an organization."""

    id: str
    type_id: str
    type_slug: str
    value: str


class OrgAffiliationType(BaseModel):
    """A type of org-jurisdiction affiliation from the lookup table."""

    id: str
    slug: str
    display_name: str


class OrgJurisdictionAffiliation(BaseModel):
    """A single typed association between an org and a jurisdiction."""

    jurisdiction_id: str
    affiliation_type: OrgAffiliationType


class OrgDetail(OrgBase):
    """Full org record including name variants, acronyms, identifiers, and affiliations."""

    # #882: who may change `parent_id` through the observation API, relative to
    # the calling key — the only org column the `source_key_id` gate guards, so
    # it is named for it. `dataset` first: an id-addressed reparent is refused
    # `owned_by_dataset`, and a natural-key fill is skipped (`unapplied`).
    parent_ownership: Ownership
    created_at: datetime
    updated_at: datetime
    names: list[OrgName] = Field(default_factory=list)
    acronyms: list[OrgAcronym] = Field(default_factory=list)
    identifiers: list[OrgIdentifier] = Field(default_factory=list)
    jurisdiction_affiliations: list[OrgJurisdictionAffiliation] = Field(default_factory=list)

    @field_serializer("created_at", "updated_at")
    def _serialize_ts(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)


class PersonSearchResult(BaseModel):
    """Single item in a people search response."""

    id: str
    display_name: str | None = None
    # #880: as stored; None = PM holds none. The observation write only fills an
    # empty value, so this is how a producer sees what PM kept.
    personal_pronouns: str | None = None
    archived_at: datetime | None = None

    @field_serializer("archived_at")
    def _serialize_archived_at(self, v: datetime | None) -> TimestampStr | None:
        return fmt_ts(v)


class PersonSearchResponse(BaseModel):
    """Envelope for paginated people search results."""

    data: list[PersonSearchResult]
    meta: SearchMeta


_email_normalizer = EmailNormalizer()

#: The most holders one lookup answers; ``has_more`` says when there are more.
EMAIL_LOOKUP_MAX_HOLDERS = 50


class PersonEmailLookupRequest(BaseModel):
    """Body of ``POST /api/v1/people/lookup-by-email`` (#875).

    A body, never a query string: the access log writes the request line to the
    journal. ``email`` is normalised as storage normalises it; an invalid address
    is a 422, answered only to the caller who sent it.
    """

    email: str = Field(min_length=1, max_length=320)

    @field_validator("email")
    @classmethod
    def _normalise(cls, v: str) -> str:
        normalized = _email_normalizer.normalize(v).value
        if normalized is None:
            raise ValueError("email is empty")
        return normalized


class PersonEmailHolder(BaseModel):
    """One active Person holding the address: its id and displayed name, never the address."""

    id: str
    display_name: str | None = None


class PersonEmailLookupMeta(BaseModel):
    """Holder count; ``has_more`` when more than ``EMAIL_LOOKUP_MAX_HOLDERS`` hold it."""

    count: int
    has_more: bool


class PersonEmailLookupResponse(BaseModel):
    """Every active holder of one email address, ordered by id (#875).

    More than one holder is a duplicate Person: ``count > 1``.
    """

    data: list[PersonEmailHolder]
    meta: PersonEmailLookupMeta


class PersonName(BaseModel):
    """A single public name variant for a person."""

    id: str
    name: str
    name_type: str
    locale: str | None = None
    is_canonical: bool


class PersonIdentifier(BaseModel):
    """An external identifier attached to a person."""

    id: str
    type_id: str
    type_slug: str
    value: str


class PersonDetail(PersonSearchResult):
    """Full person record including public name variants and identifiers."""

    created_at: datetime
    updated_at: datetime
    names: list[PersonName] = Field(default_factory=list)
    identifiers: list[PersonIdentifier] = Field(default_factory=list)
    voice_embeddings_count: int = 0

    @field_serializer("created_at", "updated_at")
    def _serialize_ts(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)


# ---------------------------------------------------------------------------
# Voice embeddings
# ---------------------------------------------------------------------------


# #972: the embedding provenance sub-key's shape — mirrored by the table's
# ``pep_community1_embed_source_ref_check`` in schema.sql.
EMBEDDING_SOURCE_REF_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9:_.-]{0,63}$"


class EmbeddingSource(BaseModel):
    """Source provenance for a voice embedding observation.

    ``(service, job_id, segment, ref)`` plus the person is the provenance key.
    ``ref`` (#972) is an optional sub-key, opaque to Power Map, that lets one
    segment hold several embeddings of one person (e.g. ``span:<digest>``,
    ``atom:<label>``). Omitted or null is one slot of its own: a writer that
    never sends a ref sees the pre-#972 key.
    """

    service: str
    job_id: str
    segment: int
    recorded_at: datetime
    ref: str | None = Field(
        default=None,
        pattern=EMBEDDING_SOURCE_REF_PATTERN,
        description=(
            "Optional provenance sub-key (#972): 1-64 characters, ASCII letters,"
            " digits and `:_.-`, starting with a letter or digit."
        ),
    )


class EmbeddingWriteRequest(BaseModel):
    """Request body for POST /api/v1/people/{id}/embeddings."""

    model_id: str
    embedding: EmbeddingVector
    activity_ms: int = Field(ge=0)
    audio_sample_rate_hz: int = Field(gt=0)
    source: EmbeddingSource


class EmbeddingWriteResponse(BaseModel):
    """Response for a successful embedding write (new or idempotent duplicate)."""

    embedding_id: str
    person_id: str
    created_at: datetime

    @field_serializer("created_at")
    def _serialize_created_at(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)


class EmbeddingPatchRequest(BaseModel):
    """Mutable metadata fields for PATCH /people/{id}/embeddings/{embedding_id}.

    At least one field must be provided.  The embedding vector, model_id, and
    provenance key fields (source_service, source_job_id, source_segment,
    source_ref) are identity — not patchable here.
    """

    activity_ms: int | None = Field(default=None, ge=0)
    audio_sample_rate_hz: int | None = Field(default=None, gt=0)
    recorded_at: datetime | None = None

    @model_validator(mode="after")
    def _require_at_least_one_field(self) -> "EmbeddingPatchRequest":
        if (
            self.activity_ms is None
            and self.audio_sample_rate_hz is None
            and self.recorded_at is None
        ):
            raise ValueError("at least one field must be provided")
        return self


class EmbeddingPatchResponse(BaseModel):
    """Response for a successful PATCH — returns all mutable fields after update."""

    embedding_id: str
    person_id: str
    activity_ms: int
    audio_sample_rate_hz: int
    recorded_at: datetime
    created_at: datetime

    @field_serializer("recorded_at", "created_at")
    def _serialize_ts(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)


class EmbeddingArchiveResponse(BaseModel):
    """Response for single soft-delete and restore."""

    embedding_id: str
    archived_at: datetime | None

    @field_serializer("archived_at")
    def _serialize_archived_at(self, v: datetime | None) -> TimestampStr | None:
        return fmt_ts(v)


class EmbeddingBatchArchiveResponse(BaseModel):
    """Response for batch soft-delete by source_job_id."""

    archived_count: int


class EmbeddingListItem(BaseModel):
    """Single row in an embedding listing response."""

    embedding_id: str
    model_id: str
    source_job_id: str
    source_segment: int
    source_ref: str | None
    recorded_at: datetime
    activity_ms: int
    archived_at: datetime | None
    created_at: datetime

    @field_serializer("recorded_at", "created_at")
    def _serialize_ts(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)

    @field_serializer("archived_at")
    def _serialize_optional_ts(self, v: datetime | None) -> TimestampStr | None:
        return fmt_ts(v)


class EmbeddingListResponse(BaseModel):
    """Paginated listing of voice embeddings for a person."""

    data: list[EmbeddingListItem]
    meta: SearchMeta


class IdentifyRequest(BaseModel):
    """Request body for POST /api/v1/people/identify."""

    model_id: str
    embedding: EmbeddingVector
    top_k: int = 5


class IdentifyMatch(BaseModel):
    """A single candidate match returned by the identify endpoint."""

    person_id: str
    person_name: str | None
    similarity: float
    embedding_id: str
    source_job_id: str
    recorded_at: datetime

    @field_serializer("recorded_at")
    def _serialize_recorded_at(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)


class IdentifyResponse(BaseModel):
    """Response envelope for POST /api/v1/people/identify."""

    matches: list[IdentifyMatch]


class IdentifyBatchRequest(BaseModel):
    """Request body for POST /api/v1/people/identify-batch (#638).

    Open-set identify for N query embeddings in one call — collapses the
    per-centroid identify loop into one read-bucket token.  The cap matches
    verify-batch; with ``top_k`` clamped to 25 it bounds a call at 1,250
    matches.  Every field applies to the whole batch, so per-batch context
    hints (observo#235) belong beside them, never inside ``embeddings``.
    """

    model_id: str
    embeddings: list[EmbeddingVector] = Field(min_length=1, max_length=50)
    top_k: int = 5


class IdentifyBatchGroup(BaseModel):
    """Per-embedding result group — ``embedding_index`` is the position of the
    query embedding in the request's ``embeddings`` list; ``matches`` holds
    what ``/identify`` returns for that embedding alone, with exact-distance
    ties ordered by ``embedding_id``."""

    embedding_index: int
    matches: list[IdentifyMatch]


class IdentifyBatchResponse(BaseModel):
    """Response envelope for POST /api/v1/people/identify-batch — one group per
    query embedding, in ``embeddings`` request order."""

    results: list[IdentifyBatchGroup]


class VerifyRequest(BaseModel):
    """Request body for POST /api/v1/people/verify — closed-set verification (#299).

    Scores the query embedding against a declared candidate set instead of the
    global top-K. Duplicate ``person_ids`` are deduped (first occurrence wins);
    the cap keeps the exact per-person scan bounded while fitting a
    legislature-scale roster in one call (#310: 25 → 500).
    """

    model_id: str
    embedding: EmbeddingVector
    person_ids: list[str] = Field(min_length=1, max_length=500)


class VerifyResult(BaseModel):
    """Per-candidate verification score.

    One result per requested person_id, always — a person with no active
    embeddings under the model (or an unknown/archived person id) comes back
    with ``similarity: null, embedding_id: null, n_embeddings: 0`` so callers
    can distinguish absence from a low score.
    """

    person_id: str
    similarity: float | None
    embedding_id: str | None
    n_embeddings: int


class VerifyResponse(BaseModel):
    """Response envelope for POST /api/v1/people/verify — results in request order."""

    results: list[VerifyResult]


class VerifyBatchRequest(BaseModel):
    """Request body for POST /api/v1/people/verify-batch (#310).

    Scores N query embeddings against one declared candidate set in a single
    call — collapses the per-centroid verify loop for archival-scale jobs.
    Duplicate ``person_ids`` are deduped (first occurrence wins).  The caps
    bound the exact scoring product at 50 × 500 = 25k pairs.
    """

    model_id: str
    embeddings: list[EmbeddingVector] = Field(min_length=1, max_length=50)
    person_ids: list[str] = Field(min_length=1, max_length=500)


class VerifyBatchGroup(BaseModel):
    """Per-embedding result group — ``embedding_index`` is the position of the
    query embedding in the request's ``embeddings`` list; ``results`` carries
    the per-candidate scores with the same semantics as ``VerifyResult``."""

    embedding_index: int
    results: list[VerifyResult]


class VerifyBatchResponse(BaseModel):
    """Response envelope for POST /api/v1/people/verify-batch — one group per
    query embedding, in ``embeddings`` request order."""

    results: list[VerifyBatchGroup]


class EmbeddingPresenceRequest(BaseModel):
    """Request body for POST /api/v1/people/embeddings/presence (#310).

    Bulk enrollment-presence query: which of these person_ids have ≥1 active
    embedding under ``model_id``.  Lets callers shrink verify candidate sets
    (once per launch + periodic refresh) instead of paying request payload for
    unenrolled candidates on every verify call.
    """

    model_id: str
    person_ids: list[str] = Field(min_length=1, max_length=1000)


class EmbeddingPresenceResult(BaseModel):
    """Active-enrollment count for one requested person_id — 0 for a person
    with no active embeddings under the model (or an unknown/archived id)."""

    person_id: str
    n_embeddings: int


class EmbeddingPresenceResponse(BaseModel):
    """Response envelope for POST /api/v1/people/embeddings/presence — results
    in request order, duplicates deduped (first occurrence wins)."""

    results: list[EmbeddingPresenceResult]


class LinkType(BaseModel):
    """A link type used to categorise web URLs attached to entities."""

    id: str
    slug: str
    display_name: str
    is_social: bool


class LinkTypesResponse(BaseModel):
    """Unpaginated list of all link types.

    Intentionally omits ``meta`` pagination — link_types is a small, stable
    lookup table returned in full. No limit/offset parameters are accepted.
    """

    data: list[LinkType]


class RoleType(BaseModel):
    """A role-type classifier (office) — the structural-match vocabulary (#268).

    ``slug`` is the stable value a producer sends as ``RoleObservationRequest.
    role_type`` and reads back on ``RoleDetail.role_type_slug``.
    ``expects_jurisdiction`` is an advisory hint that this office is normally
    attached with a jurisdiction (structural-tuple match); it is not enforced by
    ``resolve_role``. ``requires_qualifier`` (#273) IS enforced: a jurisdictional
    observation of such an office without a ``qualifier`` is rejected
    (``qualifier_required``) rather than minting a positionless seat.
    ``forbids_qualifier`` (#302) is the mirror, also enforced: the office is
    positionless (at-large seats), so supplying a ``qualifier`` is rejected
    (``qualifier_forbidden``). The two are mutually exclusive; both FALSE means
    the qualifier is optional (one seat per district, e.g. a state senator).
    ``occupancy`` (#506) says how many people hold one role of the office at a
    time: ``single`` (a senator, a positioned House seat) or ``shared`` (no
    claim; at-large seats hold N concurrent members). Audited, not enforced:
    two overlapping holders of a ``single`` seat are accepted and reported.
    """

    id: str
    slug: str
    display_name: str
    expects_jurisdiction: bool
    requires_qualifier: bool
    forbids_qualifier: bool
    occupancy: Literal["single", "shared"]


class OrgKind(BaseModel):
    """An organization kind (#877 D9): the vocabulary of ``org_kind_slug``.

    ``description`` is the meaning the classifiers are asked to apply, verbatim.
    """

    slug: str
    display_name: str
    description: str


class OrgKindsResponse(BaseModel):
    """Unpaginated list of every org kind, by slug; small and stable, so no ``meta``."""

    data: list[OrgKind]


class RoleTypesResponse(BaseModel):
    """Unpaginated list of all role types.

    Intentionally omits ``meta`` pagination — role_types is a small, stable
    lookup table returned in full. No limit/offset parameters are accepted.
    """

    data: list[RoleType]


class EntityEventType(BaseModel):
    """An entity event type used to classify life/organisational events."""

    id: str
    slug: str
    display_name: str
    applies_to: Literal["person", "organization", "both"]
    requires_year: bool
    requires_linked_entity: bool


class EntityEventTypesResponse(BaseModel):
    """Unpaginated list of all entity event types.

    Intentionally omits ``meta`` pagination — entity_event_types is a small,
    stable lookup table returned in full. No limit/offset parameters are accepted.
    """

    data: list[EntityEventType]


class OrganizationNameTypeEntry(BaseModel):
    """An organization name type's reference entry (#857)."""

    slug: str
    label: str
    meaning: str
    use_when: str
    not_for: str
    example: str


class PersonNameTypeEntry(OrganizationNameTypeEntry):
    """A person name type's reference entry, with how PM treats it (#857).

    Read ``presentable`` before showing a name: a ``misspelling`` is ``false`` —
    a search key, never an "also known as". ``display_rank`` is the place on the
    display ladder (lower wins; ``null`` = never displayed unasked);
    ``auto_promote`` = may become the displayed name with no hint;
    ``never_canonical`` = an ``is_canonical`` hint on it is ignored;
    ``landing_visibility`` = what the row is stored as when sent ``public``;
    ``renders_row`` = a rendering of another name row (``reading_of_id``);
    ``merge_distinct`` = a merge keeps it beside same-text names of other types;
    ``decomposable`` = PM suggests a structured-parts decomposition (parts may
    still be sent for any type).
    """

    display_rank: int | None
    auto_promote: bool
    never_canonical: bool
    # A string, not an enum, on purpose: the generated client parses a read-side
    # enum with Enum(value), which raises on a value added later (#857).
    landing_visibility: str
    renders_row: bool
    merge_distinct: bool
    decomposable: bool
    presentable: bool


class PersonNameTypesResponse(BaseModel):
    """Unpaginated list of every person name type, in dropdown order (#857)."""

    data: list[PersonNameTypeEntry]


class OrganizationNameTypesResponse(BaseModel):
    """Unpaginated list of every organization name type (#857)."""

    data: list[OrganizationNameTypeEntry]


class EntityIdentifierType(BaseModel):
    """An identifier type — the vocabulary a producer addresses entities by (#459).

    ``is_internal`` is the field worth reading before writing an observation. An
    internal type (the ``pm_*`` family) **addresses** an existing entity and can
    never mint one — a miss is rejected ``pm_id_not_found`` — and it is refused
    outright in ``additional_identifiers`` (an internal type is how you *reach*
    an entity, not a scheme you attach to one). Every other type auto-attaches
    on a known value and creates on an unknown one.
    """

    id: str
    slug: str
    entity_type: IdentifierEntityType
    display_name: str
    full_name: str
    is_internal: bool


class EntityIdentifierTypesResponse(BaseModel):
    """Unpaginated list of all identifier types.

    Intentionally omits ``meta`` pagination — entity_identifier_types is a small
    lookup table returned in full. No limit/offset parameters are accepted, and
    no ``entity_type`` filter: the catalog is tens of rows, every sibling
    catalog is unfiltered, and a filter would have to be baked into the ETag
    (``catalog_validator`` hashes only the rows it was handed).
    """

    data: list[EntityIdentifierType]


class ObservationPersonNameParts(BaseModel):
    """Structured name parts supplied by upstream source (pre-parsed, not auto-decomposed)."""

    given_names: list[str] = Field(default_factory=list)
    family_names: list[str] = Field(default_factory=list)
    additional_names: list[str] = Field(default_factory=list)
    honorific_prefix: str | None = None
    honorific_suffix: str | None = None
    primary_identifier: Literal["family", "given", "patronymic", "mononym"] | None = None


# Backwards-compatible alias — existing callers may import the old name.
ObservationNameParts = ObservationPersonNameParts


class ObservationPersonName(BaseModel):
    """A name claim included in a person observation.

    Identity = ``(name, name_type, locale, script)`` on the addressed person: an
    exact re-send is a no-op. ``sort_as`` and ``parts`` are payload, written once.

    ``op`` (#845): ``observe`` (default) adds the name if the person does not
    hold it; ``retract`` deletes the public row of this identity **that the
    calling key added** — another key's, or one with no recorded key, rejects
    the observation ``provenance_conflict``. On a retract every field but
    the identity is ignored.

    ``citations`` (#845): evidence for this name, attached to the name row —
    new or already held — in the same transaction. ``field_name`` is ``name``
    or omitted.
    """

    name: str
    # The person name-type vocabulary itself (#857): each type's meaning and how
    # PM treats it are served by GET /api/v1/person-name-types.
    name_type: PersonNameType = "legal"
    locale: str | None = None  # BCP 47
    script: str | None = None  # ISO 15924
    sort_as: str | None = None
    parts: ObservationPersonNameParts | None = None  # upstream-supplied structure only
    is_canonical: bool = False
    op: Literal["observe", "retract"] = "observe"
    citations: list["CitationObservationItem"] = Field(default_factory=list)


# Backwards-compatible alias.
ObservationName = ObservationPersonName


class ObservationOrgName(BaseModel):
    """A name claim included in an org observation."""

    name: str
    name_type: Literal["legal", "dba", "former"] = "legal"
    is_canonical: bool = False
    # Real-world validity (#239). Stored only on a newly inserted name row;
    # ingestion is append-only, so dates sent for an already-present name are a
    # no-op (curate name-timeline transitions in admin). NULL start = unknown
    # lower bound, NULL end = still in effect.
    effective_start: date | None = None
    effective_end: date | None = None

    @model_validator(mode="after")
    def _check_effective_date_order(self) -> "ObservationOrgName":
        if (
            self.effective_start is not None
            and self.effective_end is not None
            and self.effective_start > self.effective_end
        ):
            raise ValueError("effective_start must be <= effective_end")
        return self


class ObservationAcronym(BaseModel):
    """An acronym claim included in an org observation."""

    acronym: str
    is_canonical: bool = False


class ObservationLink(BaseModel):
    """A web URL claim included in an observation."""

    url: str
    link_type_id: str | None = None  # XOR with link_type_slug
    link_type_slug: str | None = None

    @model_validator(mode="after")
    def _xor_link_type(self) -> "ObservationLink":
        has_id = self.link_type_id is not None
        has_slug = self.link_type_slug is not None
        if has_id and has_slug:
            raise ValueError("Specify link_type_id or link_type_slug, not both")
        if not has_id and not has_slug:
            raise ValueError("One of link_type_id or link_type_slug is required")
        return self


class ObservationContactMethod(BaseModel):
    """A contact method claim (email or phone)."""

    contact_type: Literal["email", "phone"]
    value: str  # raw value — normalized before storage
    display_label: str | None = None

    @field_validator("display_label", mode="before")
    @classmethod
    def _normalize_display_label(cls, v: object) -> object:
        return v or None


class ObservationAddress(BaseModel):
    """An address claim included in an observation."""

    raw_input: str
    address_type: Literal["mailing", "physical", "other"] = "other"
    display_name: str | None = None  # optional label, e.g. "Seattle Office"
    # Validity window (#256); ISO YYYY-MM-DD. NULL = open-ended on that side.
    # Supply only when an upstream source carries dates — dateless claims stay
    # window-agnostic in write_addresses (see docs/SCHEMA.md
    # § Address validity windows (#181), #256 decision).
    valid_from: date | None = None
    valid_until: date | None = None

    @field_validator("display_name", mode="before")
    @classmethod
    def _normalize_display_name(cls, v: object) -> object:
        return v or None

    @model_validator(mode="after")
    def _check_valid_range(self) -> "ObservationAddress":
        if (
            self.valid_from is not None
            and self.valid_until is not None
            and self.valid_from > self.valid_until
        ):
            raise ValueError("valid_from must be <= valid_until")
        return self


class ObservationRoleAssignment(BaseModel):
    """A role assignment claim — references an existing, unarchived role by its power-map ID.

    An unknown or archived role rejects the whole observation (``role_not_found``).
    """

    role_id: str  # power-map ULID
    start_date: str | None = None  # ISO 8601 date string, YYYY-MM-DD
    end_date: str | None = None


class ObservationAdditionalIdentifier(BaseModel):
    """An additional identifier claim to attach to the resolved entity.

    ``replaces`` (#848) turns the attach into a swap: the entity's value
    ``replaces`` is removed and ``identifier_value`` is held instead, in the
    observation's one transaction. Only the one-holder types take it — the four
    ``*_cannabis_observer`` and the two ``*_co_operator`` ones
    (``replaces_unsupported`` otherwise). An entity holding neither value
    rejects the observation ``replaces_not_held``; one already holding the new
    value and not the old is a no-op, so a replace can be re-sent.
    """

    identifier_type_slug: str
    identifier_value: str
    replaces: str | None = None


# ── Citations (#319) ──────────────────────────────────────────────────────────


class CitationObservationItem(BaseModel):
    """One citation claim in a citation observation batch (#319).

    Identity = (entity, field_name, url); title/excerpt/accessed_at are mutable
    payload with **full-replace** semantics — a refine writes the whole mutable set,
    so a field omitted from the claim is cleared to NULL (same model as event
    refine). Send the complete payload on every observe/refine. ``pm_citation_id``
    addresses an existing citation for id-scoped refine/retract; absent → natural-key
    observe (refine-or-create). ``op``: ``observe`` (default) refines/creates,
    ``retract`` archives the pm_citation_id row.
    """

    field_name: str | None = None
    url: str | None = None
    title: str | None = None
    excerpt: str | None = None
    accessed_at: datetime | None = None
    op: Literal["observe", "retract"] = "observe"
    pm_citation_id: str | None = None


class CitationObservationsRequest(BaseModel):
    """Payload for POST /api/v1/citations/{entity_type}/{entity_id}/observations."""

    citations: list[CitationObservationItem] = Field(default_factory=list)


class CitationObservationResult(BaseModel):
    """Per-citation outcome (#319). ``reason`` is a machine-readable slug on rejection."""

    disposition: str  # 'new' | 'auto-attached' | 'updated' | 'retracted' | 'rejected'
    citation_id: str | None = None  # None only when disposition == 'rejected'
    reason: str | None = None  # rejection reason slug; None on non-rejected
    # #477: True when the `auto-attached` landed on a *retracted* citation —
    # either the anti-resurrection dedup or a re-emitted retract. None otherwise.
    attached_archived: bool | None = None


class CitationObservationsResponse(BaseModel):
    """Per-citation results of a partial-success citation observation batch (#319)."""

    results: list[CitationObservationResult] = Field(default_factory=list)


class CitationRead(BaseModel):
    """A citation as returned by the read endpoint (#319)."""

    id: str
    entity_type: str
    entity_id: str
    field_name: str | None = None
    url: str | None = None
    title: str | None = None
    excerpt: str | None = None
    accessed_at: datetime | None = None
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def _serialize_ts(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)

    @field_serializer("accessed_at", "archived_at")
    def _serialize_optional_ts(self, v: datetime | None) -> TimestampStr | None:
        return fmt_ts(v)


class CitationListResponse(BaseModel):
    """Paginated citation list: {data, meta} (#319)."""

    data: list[CitationRead] = Field(default_factory=list)
    meta: SearchMeta


class CitationLookupItem(BaseModel):
    """One citation identity to look up (#900): ``(entity_type, entity_id, field_name, url)``.

    An omitted ``field_name`` means the whole-entity citation (NULL), not "any
    field": the item names exactly the row a re-send would hit.
    """

    entity_type: str = Field(
        description="One of: " + ", ".join(f"`{t}`" for t in sorted(CITABLE_ENTITY_TYPES)) + "."
    )
    entity_id: str
    url: str = Field(min_length=1, description="Matched exactly, as stored.")
    field_name: str | None = Field(
        default=None,
        description=(
            "Omit for the whole-entity citation. Otherwise a field citable on "
            "`entity_type`; any other value fails the whole call with 422."
        ),
    )

    @model_validator(mode="after")
    def _citable(self) -> "CitationLookupItem":
        if self.entity_type not in CITABLE_ENTITY_TYPES:
            raise ValueError(f"entity_type must be one of {sorted(CITABLE_ENTITY_TYPES)}")
        allowed = CITABLE_FIELDS[self.entity_type]
        if self.field_name is not None and self.field_name not in allowed:
            raise ValueError(
                f"field_name {self.field_name!r} is not citable on {self.entity_type}: "
                f"one of {sorted(allowed)}, or omit it"
            )
        return self


class CitationLookupRequest(BaseModel):
    """Request body for POST /api/v1/citations/lookup (#900).

    Duplicates are answered each time, so results line up with ``items`` by
    position (unlike ``verify`` / ``orgs/batch-get``, which dedupe).
    """

    items: list[CitationLookupItem] = Field(
        min_length=1, max_length=500, description="Identities to look up, 1–500."
    )


class CitationLookupResult(BaseModel):
    """Whether one identity is cited (#900); the item's identity is echoed back.

    ``cited``: an active row holds it. ``retracted``: only archived rows do, and a
    re-send would quietly attach to the newest (``auto-attached`` with
    ``attached_archived``, #477). ``absent``: no row, or an entity id Power Map
    does not hold. ``citation_id`` is the matched row, null iff ``absent``.
    """

    entity_type: str
    entity_id: str
    url: str
    field_name: str | None
    outcome: Literal["cited", "retracted", "absent"]
    citation_id: str | None


class CitationLookupResponse(BaseModel):
    """Response for POST /api/v1/citations/lookup: one result per item, in request order."""

    results: list[CitationLookupResult]


class ObservationEventItem(BaseModel):
    """A lifecycle event claim included in an observation."""

    # #321: when set, addresses an existing event by PM id — supplied mutable
    # fields (date/notes/place/visibility) update it in place; identity
    # (event_type, linked_entity) is immutable. Absent → natural create/dedup.
    pm_event_id: str | None = None

    # #322: "observe" (default) creates/refines; "retract" archives the
    # pm_event_id-addressed event (the only correction for a dateless linked
    # event — succeeded_by/split_from/merged_with — which has no mutable field
    # to refine). Retract is always id-addressed; identity + provenance gated,
    # payload ignored.
    op: Literal["observe", "retract"] = "observe"

    event_type_id: str | None = None
    event_type_slug: str | None = None  # XOR with event_type_id

    event_year: int | None = None
    event_month: int | None = None
    event_day: int | None = None
    event_hour: int | None = None
    event_minute: int | None = None
    event_second: int | None = None

    event_place_text: str | None = None
    event_place_address_id: str | None = None
    linked_entity_type: Literal["person", "organization"] | None = None
    linked_entity_id: str | None = None
    notes: str | None = None
    visibility: Literal["public", "legal_only", "hidden"] = "public"

    @model_validator(mode="after")
    def _xor_event_type(self) -> "ObservationEventItem":
        has_id = self.event_type_id is not None
        has_slug = self.event_type_slug is not None
        if has_id and has_slug:
            raise ValueError("Specify event_type_id or event_type_slug, not both")
        if not has_id and not has_slug:
            raise ValueError("One of event_type_id or event_type_slug is required")
        return self

    @model_validator(mode="after")
    def _linked_entity_pair(self) -> "ObservationEventItem":
        has_type = self.linked_entity_type is not None
        has_id = self.linked_entity_id is not None
        if has_type != has_id:
            raise ValueError(
                "linked_entity_type and linked_entity_id must both be present or both absent"
            )
        return self


class PeopleObservationRequest(BaseModel):
    """Payload for POST /api/v1/people/observations."""

    identifier_type: str
    identifier_value: str

    names: list[ObservationPersonName] = Field(default_factory=list)
    personal_pronouns: str | None = None
    role_assignments: list[ObservationRoleAssignment] = Field(default_factory=list)
    links: list[ObservationLink] = Field(default_factory=list)
    contact_methods: list[ObservationContactMethod] = Field(default_factory=list)
    addresses: list[ObservationAddress] = Field(default_factory=list)
    additional_identifiers: list[ObservationAdditionalIdentifier] = Field(default_factory=list)
    events: list[ObservationEventItem] = Field(default_factory=list)
    # #319: source citations attached to the resolved person (whole-entity or a
    # citable field). Embedded = all-or-nothing with the observation.
    citations: list["CitationObservationItem"] = Field(default_factory=list)

    @model_validator(mode="after")
    def _single_canonical_name(self) -> "PeopleObservationRequest":
        # A retract's payload is ignored (#845), its is_canonical included.
        if sum(1 for n in self.names if n.is_canonical and n.op == "observe") > 1:
            raise ValueError("At most one name per request may have is_canonical=True")
        return self

    @model_validator(mode="after")
    def _no_name_both_observed_and_retracted(self) -> "PeopleObservationRequest":
        # #845: retracts are applied before observes whatever the list order, so
        # one identity in both would be an order the request cannot express.
        def identities(op: str) -> set[tuple]:
            return {(n.name, n.name_type, n.locale, n.script) for n in self.names if n.op == op}

        if identities("observe") & identities("retract"):
            raise ValueError("A name cannot be both observed and retracted in one request")
        return self


class ObservationJurisdictionAffiliation(BaseModel):
    """A jurisdiction affiliation claim in an observation payload."""

    jurisdiction_id: str
    affiliation_type_slug: str


class OrganizationObservationRequest(BaseModel):
    """Payload for POST /api/v1/orgs/observations."""

    identifier_type: str
    identifier_value: str

    names: list[ObservationOrgName] = Field(default_factory=list)
    org_acronyms: list[ObservationAcronym] = Field(default_factory=list)
    organization_parent_id: str | None = None
    organization_parent_name: str | None = None
    organization_parent_acronym: str | None = None
    links: list[ObservationLink] = Field(default_factory=list)
    contact_methods: list[ObservationContactMethod] = Field(default_factory=list)
    addresses: list[ObservationAddress] = Field(default_factory=list)
    additional_identifiers: list[ObservationAdditionalIdentifier] = Field(default_factory=list)
    jurisdiction_affiliations: list[ObservationJurisdictionAffiliation] = Field(
        default_factory=list
    )
    events: list[ObservationEventItem] = Field(default_factory=list)
    # #319: source citations attached to the resolved org (whole-entity or a
    # citable field). Embedded = all-or-nothing with the observation.
    citations: list["CitationObservationItem"] = Field(default_factory=list)
    # Orgs-only domain axis (#240). None/omitted ⇒ leave the flag unchanged;
    # an explicit bool asserts it. Rejected when the target org is archived.
    active: bool | None = None

    @model_validator(mode="after")
    def _xor_org_parent(self) -> "OrganizationObservationRequest":
        parent_fields = [
            self.organization_parent_id,
            self.organization_parent_name,
            self.organization_parent_acronym,
        ]
        if sum(1 for f in parent_fields if f is not None) > 1:
            raise ValueError(
                "Specify at most one of organization_parent_id, "
                "organization_parent_name, organization_parent_acronym"
            )
        return self

    @model_validator(mode="after")
    def _single_canonical_name(self) -> "OrganizationObservationRequest":
        if sum(1 for n in self.names if n.is_canonical) > 1:
            raise ValueError("At most one name per request may have is_canonical=True")
        return self

    @model_validator(mode="after")
    def _single_canonical_acronym(self) -> "OrganizationObservationRequest":
        if sum(1 for a in self.org_acronyms if a.is_canonical) > 1:
            raise ValueError("At most one acronym per request may have is_canonical=True")
        return self


class EventObservationResult(BaseModel):
    """Per-event outcome (#321/#322). ``reason`` is a machine-readable slug on rejection."""

    disposition: str  # 'new' | 'auto-attached' | 'updated' | 'retracted' | 'rejected'
    event_id: str | None = None  # None only when disposition == 'rejected'
    reason: str | None = None  # rejection reason slug; None on non-rejected
    # #477: True when the `auto-attached` landed on an *archived* event — either
    # the anti-resurrection content dedup or a re-emitted retract. None otherwise.
    attached_archived: bool | None = None


class OrgEventObservationsRequest(BaseModel):
    """Payload for POST /api/v1/orgs/{org_id}/events/observations (#321)."""

    events: list[ObservationEventItem] = Field(default_factory=list)


class EventObservationsResponse(BaseModel):
    """Per-event results of a partial-success event observation batch (#321)."""

    results: list[EventObservationResult] = Field(default_factory=list)


class NameObservationResult(BaseModel):
    """Per-name outcome on a people observation (#845), in ``names`` request order.

    ``disposition``: ``new`` (the name was added), ``auto-attached`` (the person
    already held it), ``retracted`` (``op="retract"``), or ``not-public``.

    ``name_id`` addresses the name row — the ``person_name`` entity of the
    citations API. It is null on ``not-public``, and on a ``retracted`` that
    found no public row of that identity to delete (nothing was removed).

    ``not-public``: the claim was accepted, but the name is not public — a
    ``deadname`` (always stored ``legal_only``), or a name a curator has hidden,
    which a re-send does not republish. No id and no citation results. For a
    ``deadname`` it does not say whether the name was already held; for any
    other type it means the person already holds the name, non-publicly.
    """

    disposition: str  # 'new' | 'auto-attached' | 'retracted' | 'not-public'
    name_id: str | None = None
    # Per-citation results when the name carried citations[]; None otherwise.
    citations: list["CitationObservationResult"] | None = None


class ObservationResponse(BaseModel):
    """Response returned by POST /api/v1/observations."""

    # 'auto-attached', 'new', 'rejected', or — assignments only (#391) —
    # 'retracted' when op="retract" archived the id-addressed tenure.
    disposition: str
    entity_id: str | None = None  # None only when disposition == 'rejected'
    entity_type: EntityType | None = None  # None when rejected
    reason: str | None = None  # human-readable rejection cause; None on non-rejected
    # #882: the stable code for a rejection, the contract a producer acts on —
    # `reason` stays diagnostic text. Set on every `rejected`, null otherwise.
    reason_code: ObservationReasonCode | None = None
    # #311: fields supplied but not applied on a natural-key auto-attach (e.g. a
    # differing non-NULL end_date). None on new/rejected and on clean attaches.
    unapplied: list[str] | None = None
    # #321: per-event dispositions when the payload carried events. None when no
    # events were submitted. On the all-or-nothing embedded path, present only on
    # full success (a rejected event raises → whole observation rejected).
    events: list[EventObservationResult] | None = None
    # #319: per-citation dispositions when the payload carried citations[]. None
    # when none submitted; present only on full success (all-or-nothing embedded).
    citations: list["CitationObservationResult"] | None = None
    # #845: per-name outcomes on a people observation that carried names[]. None
    # when none were submitted; present only on full success (all-or-nothing).
    names: list[NameObservationResult] | None = None
    # #477: True when an `auto-attached` disposition addressed a *retracted* row
    # rather than a live one — the #391 anti-resurrection attach, or a re-emitted
    # `op="retract"`. Additive and optional: None (absent) on every other
    # outcome, so a healthy observation stays quiet. Producers must treat True as
    # "PM asserts this tenure never happened — stop re-emitting it"; the
    # presence of a name in `unapplied` never carried that meaning (#311/#474).
    attached_archived: bool | None = None
    # #478: True when this observation stamped `source_key_id` onto a row that
    # had none — assignments only, on the `pm_assignment_id` path. Additive and
    # optional on the same terms as `attached_archived`: None (absent) when
    # nothing was claimed, never False. It is the only way to tell "already
    # yours" from "now yours" without a read-back per row, which is what a
    # producer backfilling provenance across thousands of pre-#311 rows needs.
    provenance_claimed: bool | None = None

    @classmethod
    def rejected(
        cls, code: ObservationReasonCode, reason: str | None = None
    ) -> "ObservationResponse":
        """A refusal: its stable ``reason_code``, and its text (the code's, unless given)."""
        return cls(
            disposition="rejected",
            reason=code.value if reason is None else reason,
            reason_code=code,
        )


class JurisdictionObservationRequest(BaseModel):
    """Payload for POST /api/v1/jurisdictions/observations."""

    # Required: identifier used for match-or-create
    identifier_type: str
    identifier_value: str

    # Required for NEW disposition; ignored on AUTO_ATTACHED
    jurisdiction_slug: str | None = None
    jurisdiction_name: str | None = None
    jurisdiction_type_slug: str | None = None

    # Applied on NEW only; silently ignored on AUTO_ATTACHED.
    # These are core entity fields on the jurisdiction row itself — unlike
    # attribute tables (links, contact_methods, etc.) they are not appended
    # on AUTO_ATTACHED, to preserve the integrity of first-submitted data.
    jurisdiction_valid_from: date | None = None
    jurisdiction_valid_until: date | None = None
    jurisdiction_notes: str | None = None

    # Generic attribute claims (same as other entity types)
    links: list[ObservationLink] = Field(default_factory=list)
    contact_methods: list[ObservationContactMethod] = Field(default_factory=list)
    addresses: list[ObservationAddress] = Field(default_factory=list)
    additional_identifiers: list[ObservationAdditionalIdentifier] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_valid_range(self) -> "JurisdictionObservationRequest":
        if (
            self.jurisdiction_valid_from is not None
            and self.jurisdiction_valid_until is not None
            and self.jurisdiction_valid_from > self.jurisdiction_valid_until
        ):
            raise ValueError("jurisdiction_valid_from must be <= jurisdiction_valid_until")
        return self

    @model_validator(mode="after")
    def _check_jur_slug_consistency(self) -> "JurisdictionObservationRequest":
        if (
            self.identifier_type == "jur_slug"
            and self.jurisdiction_slug is not None
            and self.identifier_value != self.jurisdiction_slug
        ):
            raise ValueError(
                "identifier_value must equal jurisdiction_slug when identifier_type is 'jur_slug'"
            )
        return self


class EventTypeInline(BaseModel):
    """Event type embedded in event list items."""

    id: str
    slug: str
    display_name: str


class PartialDate(BaseModel):
    """Partial date/time with explicit precision."""

    year: int | None = None
    month: int | None = None
    day: int | None = None
    hour: int | None = None
    minute: int | None = None
    second: int | None = None
    # The fully-resolved instant, when the parts add up to one (#440: a
    # `datetime` + serializer, not a handler-built string — same bytes on the
    # wire, and OpenAPI now types it `string`/`date-time` like every other
    # timestamp).
    at: datetime | None = None

    @field_serializer("at")
    def _serialize_at(self, v: datetime | None) -> TimestampStr | None:
        return fmt_ts(v)


class EventPlaceAddress(BaseModel):
    """Structured address linked to an event place."""

    id: str
    city: str | None = None
    region: str | None = None
    standardized: str | None = None
    precision: str | None = None


class EntityEvent(BaseModel):
    """Single event item in a list response."""

    id: str
    event_type: EventTypeInline
    date: PartialDate
    event_place_text: str | None = None
    event_place_address: EventPlaceAddress | None = None
    linked_entity_type: Literal["person", "organization"] | None = None
    linked_entity_id: str | None = None
    notes: str | None = None
    visibility: Literal["public", "legal_only", "hidden"]
    verified_at: datetime | None = None
    created_at: datetime

    @field_serializer("created_at")
    def _serialize_ts(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)

    @field_serializer("verified_at")
    def _serialize_optional_ts(self, v: datetime | None) -> TimestampStr | None:
        return fmt_ts(v)


class EntityEventsResponse(BaseModel):
    """Paginated list of entity events."""

    data: list[EntityEvent]
    meta: SearchMeta


# ---------------------------------------------------------------------------
# Tombstoned detail reads (#607)
# ---------------------------------------------------------------------------


class EntityGone(BaseModel):
    """Body of a detail GET's ``410 Gone``: the id was merged away or deleted (#607).

    Read from the ``deleted_entities`` tombstone. ``merged_into`` is the live end
    of the merge chain — the id to re-anchor to — or ``null`` when the id (or the
    chain it leads down) was genuinely deleted. A merge tombstone never expires.
    """

    id: str
    entity_type: EntityType
    deleted_at: datetime
    merged_into: str | None = Field(
        description=(
            "Where the id went: the current id of the row it was merged into, "
            "following later merges to the end of the chain. null for a genuine "
            "delete. May name an archived row, which its own GET still answers."
        ),
    )

    @field_serializer("deleted_at")
    def _serialize_ts(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)


# ---------------------------------------------------------------------------
# Batch org read (#654)
# ---------------------------------------------------------------------------


class OrgBatchGetRequest(BaseModel):
    """Request body for POST /api/v1/orgs/batch-get (#654).

    Many ``getOrg`` reads in one call and one read-bucket token. Duplicate ids
    are deduped, first occurrence wins (the ``verify`` precedent). The cap is
    on the raw list, before the dedupe.
    """

    ids: list[str] = Field(
        min_length=1,
        max_length=100,
        description=(
            "Org ids to read, 1–100. A string that is not an org id is `not_found`. "
            "One containing NUL or a lone UTF-16 surrogate fails the whole call "
            "with 422, as text Postgres cannot store does on every route."
        ),
    )
    etags: dict[str, str] = Field(
        default_factory=dict,
        max_length=100,
        description=(
            "Per-id `If-None-Match` value, at most 100 entries. An id whose ETag "
            "still matches answers `not_modified`. Compared exactly as `getOrg` "
            "compares the header, so either endpoint's ETag revalidates on the "
            "other. Keys not in `ids` are ignored."
        ),
    )


class OrgBatchOk(BaseModel):
    """``getOrg``'s ``200``: the org (archived included) and its ETag."""

    outcome: Literal["ok"]
    id: str
    etag: str
    org: OrgDetail


class OrgBatchNotModified(BaseModel):
    """``getOrg``'s ``304``: the caller's ETag for this id still matches."""

    outcome: Literal["not_modified"]
    id: str
    etag: str


class OrgBatchMerged(BaseModel):
    """``getOrg``'s ``410`` with ``merged_into`` set: re-anchor to ``merged_into``."""

    outcome: Literal["merged"]
    id: str
    merged_into: str = Field(
        description="The live end of the merge chain. May name an archived org."
    )
    deleted_at: datetime

    @field_serializer("deleted_at")
    def _serialize_ts(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)


class OrgBatchGone(BaseModel):
    """``getOrg``'s ``410`` with ``merged_into: null``: deleted, or merged down a
    chain that ends in a delete."""

    outcome: Literal["gone"]
    id: str
    deleted_at: datetime

    @field_serializer("deleted_at")
    def _serialize_ts(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)


class OrgBatchNotFound(BaseModel):
    """``getOrg``'s ``404``: PM has no record of the id (malformed ids included)."""

    outcome: Literal["not_found"]
    id: str


OrgBatchResult = Annotated[
    OrgBatchOk | OrgBatchNotModified | OrgBatchMerged | OrgBatchGone | OrgBatchNotFound,
    Field(discriminator="outcome"),
]


class OrgBatchGetResponse(BaseModel):
    """Response for POST /api/v1/orgs/batch-get: one result per distinct id, in
    request order. ``outcome`` selects the variant; a new outcome would be a
    breaking change for a generated client."""

    results: list[OrgBatchResult]


# ---------------------------------------------------------------------------
# Error bodies and the API root (#618)
# ---------------------------------------------------------------------------


class ErrorDetail(BaseModel):
    """Body of a 401, 403, 404, 409 or 429: ``HTTPException(status, detail="...")``.

    Declared so a generated client types those responses instead of handing
    back raw bytes. A route's own 422 has the same shape but is published under
    ``HTTPValidationError``, whose ``detail`` admits a string (``src/api/openapi.py``).
    """

    detail: str


class ApiRootResponse(BaseModel):
    """``GET /api/v1/``: the key is valid and the API version it reached."""

    status: str
    version: str


# ---------------------------------------------------------------------------
# Jurisdiction schemas (#168)
# ---------------------------------------------------------------------------


class JurisdictionType(BaseModel):
    """A jurisdiction type from the lookup table."""

    id: str
    slug: str
    display_name: str


class JurisdictionRelationshipType(BaseModel):
    """A jurisdiction relationship type from the lookup table."""

    id: str
    slug: str
    display_name: str
    category: str
    is_symmetric: bool


class JurisdictionIdentifier(BaseModel):
    """An external identifier attached to a jurisdiction."""

    id: str
    type_id: str
    type_slug: str
    value: str


class JurisdictionListItem(BaseModel):
    """Single item in a jurisdiction list response."""

    id: str
    slug: str
    name: str
    type: JurisdictionType
    valid_from: date | None = None
    valid_until: date | None = None
    recorded_at: datetime
    superseded_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    archived_at: datetime | None = None

    @field_serializer("recorded_at", "created_at", "updated_at")
    def _serialize_ts(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)

    @field_serializer("superseded_at", "archived_at")
    def _serialize_optional_ts(self, v: datetime | None) -> TimestampStr | None:
        return fmt_ts(v)


class JurisdictionResponse(JurisdictionListItem):
    """Full jurisdiction record including identifiers."""

    identifiers: list[JurisdictionIdentifier] = Field(default_factory=list)


class JurisdictionListResponse(BaseModel):
    """Paginated list of jurisdictions."""

    data: list[JurisdictionListItem]
    meta: SearchMeta


class JurisdictionRelationship(BaseModel):
    """A typed edge in the jurisdiction graph."""

    id: str
    from_id: str
    to_id: str
    rel_type: JurisdictionRelationshipType
    valid_from: date | None = None
    valid_until: date | None = None
    recorded_at: datetime
    superseded_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("recorded_at", "created_at", "updated_at")
    def _serialize_ts(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)

    @field_serializer("superseded_at")
    def _serialize_optional_ts(self, v: datetime | None) -> TimestampStr | None:
        return fmt_ts(v)


class JurisdictionRelationshipsResponse(BaseModel):
    """Paginated list of jurisdiction relationships."""

    data: list[JurisdictionRelationship]
    meta: SearchMeta


class JurisdictionLineageResponse(BaseModel):
    """Ordered chain of jurisdictions returned by the lineage endpoint."""

    data: list[JurisdictionListItem]


# ---------------------------------------------------------------------------
# Role schemas (#176)
# ---------------------------------------------------------------------------


class RoleListItem(BaseModel):
    """Single item in a role list response."""

    id: str
    organization_id: str
    title: str
    notes: str | None = None
    established_on: date | None = None
    abolished_on: date | None = None
    # Structural fields (#261): populated for a role with a jurisdiction, null
    # for a role without one.
    role_type_id: str | None = None
    role_type_slug: str | None = None
    jurisdiction_id: str | None = None
    qualifier: str | None = None
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def _serialize_ts(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)

    @field_serializer("archived_at")
    def _serialize_optional_ts(self, v: datetime | None) -> TimestampStr | None:
        return fmt_ts(v)


class RoleListResponse(BaseModel):
    """Paginated list of roles."""

    data: list[RoleListItem]
    meta: SearchMeta


class RoleTitleCheckItem(BaseModel):
    """One (organization, title) pair to check (#987), as a plain role create would send it.

    ``role_type`` is optional and given as the create would give it: a typed
    create is never listed in Type review. There is no ``jurisdiction_id``: a
    jurisdictional role matches on its structural key, not its title.
    """

    organization_id: str
    title: str = Field(description="As the create would send it. Empty answers `reject`.")
    role_type: str | None = Field(default=None, description="A `role_types` slug, or omit.")


class RoleTitleCheckRequest(BaseModel):
    """Request body for POST /api/v1/roles/title-check (#987).

    Duplicates are answered each time, so results line up with ``items`` by position.
    """

    items: list[RoleTitleCheckItem] = Field(
        min_length=1, max_length=500, description="Pairs to check, 1–500."
    )


class RoleTitleCheckResult(BaseModel):
    """What a plain role create of one item would do (#987); the item is echoed back.

    ``parts``: the offices the title names, in order, when Power Map reads it as
    a double role, else null, whatever ``on_create`` is. ``on_create``:

    - ``reject``: the create is refused; ``reason_code`` is its own code.
    - ``exists``: an active role on the org holds the title (any case); the create
      attaches to ``role_id`` and creates nothing (a typed one fills an untyped
      role's type, #266).
    - ``flag``: the create makes a role Type review lists at once as a Double role.
    - ``accept``: the create makes a role; nothing lists it as a Double role.

    ``role_id`` is set iff ``exists``; ``reason_code`` iff ``reject``.
    """

    organization_id: str
    title: str
    role_type: str | None
    parts: list[str] | None
    on_create: Literal["accept", "flag", "reject", "exists"]
    role_id: str | None
    reason_code: ObservationReasonCode | None


class RoleTitleCheckResponse(BaseModel):
    """Response for POST /api/v1/roles/title-check: one result per item, in request order."""

    results: list[RoleTitleCheckResult]


class RoleObservationRequest(BaseModel):
    """Payload for POST /api/v1/roles/observations.

    Two resolution modes (mutually exclusive):
      - Standard:  organization_id + title (match or create by org+title)
      - PM-native: identifier_type="pm_role_id" + identifier_value=<role ULID>
                   (attach to known role; never creates; organization_id/title not required)
    """

    identifier_type: str | None = None
    identifier_value: str | None = None

    organization_id: str | None = None
    title: str | None = None

    notes: str | None = None
    established_on: date | None = None
    abolished_on: date | None = None

    # Structural fields (#261): role_type + jurisdiction (+ qualifier) make a role
    # a durable role tied to a district. role_type is a role_types slug (e.g.
    # "state_representative"); jurisdiction_id is a PM jurisdiction ULID; qualifier
    # disambiguates roles in one district (e.g. "Position 1").
    role_type: str | None = None
    jurisdiction_id: str | None = None
    qualifier: str | None = None

    links: list[ObservationLink] = Field(default_factory=list)
    contact_methods: list[ObservationContactMethod] = Field(default_factory=list)
    addresses: list[ObservationAddress] = Field(default_factory=list)
    # #808: role-typed external identifiers (role_cannabis_observer). Same rules as
    # the other entity types: internal refused, another type's slug is
    # identifier_type_mismatch, a different value of a held type is
    # identifier_conflict, a value another role holds is identifier_taken (#812)
    # — and a rejection writes nothing, the role included.
    additional_identifiers: list[ObservationAdditionalIdentifier] = Field(default_factory=list)
    # #898: source citations on the resolved role (whole-entity, `title` or `notes`).
    # Embedded = all-or-nothing with the observation, as on people/orgs (#319).
    citations: list[CitationObservationItem] = Field(default_factory=list)

    @field_validator("qualifier", mode="before")
    @classmethod
    def _normalize_qualifier(cls, v: object) -> object:
        """Trim whitespace and collapse empty/whitespace-only to None."""
        if isinstance(v, str):
            v = v.strip()
        return v or None

    @model_validator(mode="after")
    def _check_qualifier_needs_jurisdiction(self) -> "RoleObservationRequest":
        if self.qualifier is not None and self.jurisdiction_id is None:
            raise ValueError(
                "qualifier requires jurisdiction_id (it disambiguates roles in a district)"
            )
        return self

    @model_validator(mode="after")
    def _check_resolution_mode(self) -> "RoleObservationRequest":
        if self.identifier_type is not None:
            if self.identifier_type != "pm_role_id":
                raise ValueError("identifier_type must be 'pm_role_id' when supplied")
            if not self.identifier_value:
                raise ValueError("identifier_value is required when identifier_type is supplied")
        else:
            if not self.organization_id:
                raise ValueError("organization_id is required when identifier_type is absent")
            # Required on every create (#497): the producer owns a jurisdictional
            # role's title now that PM no longer synthesizes one (#267, retracted
            # by #490), and a plain role's title is its match key.
            if not self.title:
                raise ValueError("title is required")
        return self

    @model_validator(mode="after")
    def _check_date_order(self) -> "RoleObservationRequest":
        if (
            self.established_on is not None
            and self.abolished_on is not None
            and self.established_on > self.abolished_on
        ):
            raise ValueError("established_on must be <= abolished_on")
        return self


class RoleLink(BaseModel):
    """A link attached to a role."""

    id: str
    url: str
    link_type_id: str
    link_type_slug: str
    link_type_name: str
    is_active: bool


class RoleContactMethod(BaseModel):
    """A contact method attached to a role."""

    id: str
    contact_type: str
    value: str
    display_label: str | None = None


class RoleAddress(BaseModel):
    """An address attached to a role."""

    id: str
    address_id: str
    address_type: str
    raw_input: str | None = None
    standardized: str | None = None
    valid_from: date | None = None
    valid_until: date | None = None


class RoleIdentifier(BaseModel):
    """An external identifier attached to a role (#808)."""

    id: str
    type_id: str
    type_slug: str
    value: str


class RoleDetail(RoleListItem):
    """Full role record including links, contact methods, addresses, and identifiers."""

    links: list[RoleLink] = Field(default_factory=list)
    contact_methods: list[RoleContactMethod] = Field(default_factory=list)
    addresses: list[RoleAddress] = Field(default_factory=list)
    identifiers: list[RoleIdentifier] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Assignments
# ---------------------------------------------------------------------------


class AssignmentRoleSummary(BaseModel):
    """The assignment's role, embedded so a reader needs no per-role GET (#899).

    The live role: a merge repoints ``role_id``, so this is always the survivor.
    """

    id: str
    title: str
    organization_id: str
    archived_at: datetime | None = Field(
        default=None,
        description="The role's own archive state, independent of the assignment's.",
    )

    @field_serializer("archived_at")
    def _serialize_optional_ts(self, v: datetime | None) -> TimestampStr | None:
        return fmt_ts(v)


class AssignmentListItem(BaseModel):
    """Single item in an assignment list response."""

    id: str
    person_id: str
    role_id: str
    # Required, like membership_type: no silent default masks a handler omission.
    role: AssignmentRoleSummary
    is_current: bool
    start_date: date | None = None
    end_date: date | None = None
    notes: str | None = None
    # Required, like OrgBase.active (#240): no silent default masks a handler omission.
    membership_type: MembershipType = Field(
        description=(
            "Whether the holder holds the role in their own right (`principal`) or serves"
            " under a principal (`substitute`, `ex_officio`, `acting`). Read-only:"
            " maintained by the producing dataset (#671); only principals count toward"
            " a seat's capacity."
        ),
    )
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def _serialize_ts(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)

    @field_serializer("archived_at")
    def _serialize_optional_ts(self, v: datetime | None) -> TimestampStr | None:
        return fmt_ts(v)


class AssignmentListResponse(BaseModel):
    """Paginated list of assignments."""

    data: list[AssignmentListItem]
    meta: SearchMeta


class AssignmentLink(BaseModel):
    """A link attached to a role assignment."""

    id: str
    url: str
    link_type_id: str
    link_type_slug: str
    link_type_name: str
    is_active: bool


class AssignmentContactMethod(BaseModel):
    """A contact method attached to a role assignment."""

    id: str
    contact_type: str
    value: str
    display_label: str | None = None


class AssignmentAddress(BaseModel):
    """An address attached to a role assignment."""

    id: str
    address_id: str
    address_type: str
    raw_input: str | None = None
    standardized: str | None = None
    valid_from: date | None = None
    valid_until: date | None = None


class AssignmentIdentifier(BaseModel):
    """An external identifier attached to a role assignment (#809)."""

    id: str
    type_id: str
    type_slug: str
    value: str


class AssignmentDetail(AssignmentListItem):
    """Full assignment record including links, contact methods, addresses, and identifiers."""

    # #882: who may change the tenure (`start_date`, `end_date`, `is_current`)
    # through the observation API, relative to the calling key. `dataset` first:
    # the nightly apply reverts an observation write, and one is refused
    # `owned_by_dataset`. Required: a handler that forgot it must fail loudly.
    ownership: Ownership
    links: list[AssignmentLink] = Field(default_factory=list)
    contact_methods: list[AssignmentContactMethod] = Field(default_factory=list)
    addresses: list[AssignmentAddress] = Field(default_factory=list)
    identifiers: list[AssignmentIdentifier] = Field(default_factory=list)


class AssignmentObservationRequest(BaseModel):
    """Payload for POST /api/v1/assignments/observations.

    Two resolution modes (mutually exclusive):
      - Standard:  person_id + role_id (match or create by person+role+start_date)
      - PM-native: identifier_type="pm_assignment_id" + identifier_value=<assignment ULID>
                   (attach to known assignment; never creates; person_id/role_id not required)

    ``op`` is ``observe`` (default) or ``retract`` (#391). ``retract`` archives the
    id-addressed assignment — always PM-native, refine payload ignored.
    """

    identifier_type: str | None = None
    identifier_value: str | None = None
    # #391: retract is a verb, not mutable payload — spelled `op` for parity with
    # events (#322) / citations (#319) / relationships (#301), all of which carry
    # the same guard set (identity-immutable, provenance gate, no-op re-emit).
    op: Literal["observe", "retract"] = "observe"

    person_id: str | None = None
    role_id: str | None = None
    start_date: date | None = None
    # end_date: JSON null ≠ omitted (#311) — the handler checks model_fields_set;
    # in PM-native mode an explicit null clears the bound (reopen).
    end_date: date | None = None
    # Tri-state (#311): None = omitted; NEW inserts treat None as False.
    is_current: bool | None = None
    notes: str | None = None

    links: list[ObservationLink] = Field(default_factory=list)
    contact_methods: list[ObservationContactMethod] = Field(default_factory=list)
    addresses: list[ObservationAddress] = Field(default_factory=list)
    # #809: assignment-typed external identifiers (role_assignment_cannabis_observer,
    # role_wa_pdc). Ancillary like links: withheld (and named in `unapplied`) on a
    # #391 retracted-twin attach, ignored on op="retract".
    additional_identifiers: list[ObservationAdditionalIdentifier] = Field(default_factory=list)
    # #898: source citations on the resolved assignment (whole-entity or a tenure
    # field). All-or-nothing with the observation (#319); withheld like the
    # ancillary above on a retracted-twin attach, ignored on op="retract".
    citations: list[CitationObservationItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_resolution_mode(self) -> "AssignmentObservationRequest":
        if self.identifier_type is not None:
            if self.identifier_type != "pm_assignment_id":
                raise ValueError("identifier_type must be 'pm_assignment_id' when supplied")
            if not self.identifier_value:
                raise ValueError("identifier_value is required when identifier_type is supplied")
        elif self.op == "retract":
            # A natural-key retract is answered by the handler with a
            # `rejected`/`invalid` disposition rather than a 422 — same contract
            # shape the other retract surfaces speak (#391).
            pass
        else:
            if not self.person_id or not self.role_id:
                raise ValueError(
                    "person_id and role_id are required when identifier_type is absent"
                )
        return self

    @model_validator(mode="after")
    def _check_constraints(self) -> "AssignmentObservationRequest":
        if self.op == "retract":
            return self  # refine payload is ignored on a retract — don't validate it
        if self.is_current and self.end_date is not None:
            raise ValueError("is_current cannot be True when end_date is set")
        if (
            self.start_date is not None
            and self.end_date is not None
            and self.start_date > self.end_date
        ):
            raise ValueError("start_date must be <= end_date")
        return self


# ---------------------------------------------------------------------------
# Role-assignment relationships (#301)
# ---------------------------------------------------------------------------


class RelationshipObservationItem(BaseModel):
    """One relationship claim in an observation batch (#301).

    Identity = (from_pm_assignment_id, to_pm_assignment_id, rel_type); valid_from /
    valid_until / notes are mutable payload with **full-replace** semantics — a
    refine writes the whole mutable set, so an omitted field is cleared to NULL.
    ``pm_relationship_id`` addresses an existing edge for id-scoped refine/retract
    (identity immutable); absent → natural-key observe (refine-or-create). ``op``:
    ``observe`` (default) refines/creates, ``retract`` archives the pm_relationship_id row.
    """

    from_pm_assignment_id: str | None = None
    to_pm_assignment_id: str | None = None
    rel_type: str = "staff_of"
    valid_from: date | None = None
    valid_until: date | None = None
    notes: str | None = None
    op: Literal["observe", "retract"] = "observe"
    pm_relationship_id: str | None = None


class RelationshipObservationsRequest(BaseModel):
    """Payload for POST /api/v1/assignment-relationships/observations."""

    relationships: list[RelationshipObservationItem] = Field(default_factory=list)


class RelationshipObservationResult(BaseModel):
    """Per-relationship outcome (#301). ``reason`` is a machine-readable slug on rejection."""

    disposition: str  # 'new' | 'auto-attached' | 'updated' | 'retracted' | 'rejected'
    relationship_id: str | None = None  # None only when disposition == 'rejected'
    reason: str | None = None  # rejection reason slug; None on non-rejected
    # #477: True when the `auto-attached` landed on an *archived* edge — either
    # the anti-resurrection dedup or a re-emitted retract. None otherwise.
    attached_archived: bool | None = None


class RelationshipObservationsResponse(BaseModel):
    """Per-relationship results of a partial-success observation batch (#301)."""

    results: list[RelationshipObservationResult] = Field(default_factory=list)


class RelationshipRead(BaseModel):
    """A role-assignment relationship as returned by the read endpoint (#301)."""

    id: str
    from_assignment_id: str
    to_assignment_id: str
    rel_type: str
    valid_from: date | None = None
    valid_until: date | None = None
    notes: str | None = None
    archived_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def _serialize_ts(self, v: datetime) -> TimestampStr:
        return fmt_ts(v)

    @field_serializer("archived_at")
    def _serialize_optional_ts(self, v: datetime | None) -> TimestampStr | None:
        return fmt_ts(v)


class RelationshipListResponse(BaseModel):
    """Paginated relationship list: {data, meta} (#301)."""

    data: list[RelationshipRead] = Field(default_factory=list)
    meta: SearchMeta
