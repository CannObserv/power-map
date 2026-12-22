# power-map Public API — Organizations

Per-resource endpoint behaviour for **Organizations**: filters, response shapes, and the
implicit rules this collection follows. Auth, pagination and conditional requests are in
`docs/PUBLIC_API.md`; write semantics in
`docs/OBSERVATIONS.md`; the other resources are indexed in `docs/API_ENTITIES.md`.

---

## Organizations


### Endpoints

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/api/v1/orgs/search` | API key | Search by display name or identifier. Params: `q`, `identifier_type` + `identifier_value` (takes precedence over `q` and `jurisdiction`; returns every holder, ordered by `id`, #811), `jurisdiction` (slug or ULID — filters to orgs with a `governing` affiliation for that jurisdiction), `include_archived`, `active` (opt-in filter, § Search — `active`), `limit`, `offset`. Each result carries `exact_match` and exact hits sort first (§ Search — `exact_match`). |
| `GET` | `/api/v1/orgs/{id}` | API key | Detail by ULID. Returns names, acronyms, identifiers, jurisdiction affiliations, `created_at`, and `updated_at` on top of the search-result fields (§ Detail). ETag caching — see `docs/PUBLIC_API.md` § Caching — detail endpoints. Merged/deleted id → `410` + `merged_into` (§ Retired ids). |
| `POST` | `/api/v1/orgs/batch-get` | API key | Many detail reads in one call and **one read-bucket token** (#654): one `getOrg` outcome per distinct id. See § Batch read. |
| `GET` | `/api/v1/orgs/{id}/events` | API key | Paginated lifecycle events for an organization. Params: `limit` (default 20, max 100), `offset`. Public-visibility and active events only. ETag caching — see the events response-shape section. |
| `POST` | `/api/v1/orgs/observations` | `observations:write` scope | Submit an organization identity observation. |
| `GET` | `/api/v1/org-kinds` | API key | The org-kind catalog (#877 D9): `{slug, display_name, description}` per kind, by slug, the vocabulary of `org_kind_slug` (§ Org kind). Unpaginated; ETag (content hash, [Conditional requests](PUBLIC_API.md#conditional-requests)). |
| `GET` | `/api/v1/organization-name-types` | API key | The org name-type reference (#857): per type, `meaning`, `use_when`, `not_for`, `example` (`docs/NAME_TYPES.md`). Unpaginated; ETag (content hash, [Conditional requests](PUBLIC_API.md#conditional-requests)). |

### Search — `exact_match` (#1001)

`q` matches fuzzily (prefix FTS over every name, acronym and the notes; [PUBLIC_API.md](PUBLIC_API.md) § Search), so each search result says whether `q` **exactly** named it: `exact_match` is `null`, or the stored string `q` equals:

| Field | Description |
|-------|-------------|
| `field` | `name` or `acronym` |
| `value` | The stored string, as written (`"DBHR"`, not the caller's `"dbhr "`) |
| `is_canonical` | Whether it is the org's canonical name / acronym |
| `name_type` | `legal`, `dba` or `former` for a name; `null` for an acronym |

- **Exact** = equal after lowercasing both sides, trimming, and collapsing each whitespace run to one space. Punctuation still counts: `WA-HCA-DBHR` does not exactly name `WA HCA DBHR`, though FTS matches it. Every name variant (any `name_type`) and every acronym counts, canonical or not.
- **One per result.** When several stored strings equal `q`, the first of: canonical name, canonical acronym, other names, other acronyms.
- **Exact hits sort first**, in that same order, then the usual rank → name → `id`. So an exact name ranked low by `ts_rank` reaches page 1.
- `null` on a fuzzy or prefix hit, in `identifier_type` mode, and in `jurisdiction` mode without `q`. With `jurisdiction` + `q` it works as above.
- Search only: `getOrg` and `batchGetOrgs` don't carry it.

### Search — `active` (#1048)

Every org read carries `active`, search rows included (#1048 reversed #240's detail-only rule). A boolean, the orgs-only domain axis: operationally live (`true`) vs. dissolved/defunct (`false`). **Orthogonal to `archived_at`**: an org can be `active` and archived, or inactive and not archived.

- **Filter:** `active=true` or `active=false` keeps only orgs whose flag equals it, in every mode (identifier, `jurisdiction` with or without `q`, `q`). Omitted, nothing is filtered, so default results are unchanged.
- **Not a mode.** `active` alone, with no `q`, `jurisdiction` or identifier, still returns the empty envelope.
- **Orthogonal to `include_archived`.** `active=false` does not reach an archived org; `include_archived=true` still has to admit it.

### Detail — `GET /api/v1/orgs/{id}`

Returns every search-result field except `exact_match`, plus:

| Field | Description |
|-------|-------------|
| `names` | Array of `{id, name, name_type, is_canonical, effective_start, effective_end}`. `effective_start`/`effective_end` are `YYYY-MM-DD` or `null` — the name's real-world validity (null start = unknown lower bound, null end = still in effect). Filter this array by date to resolve which name was in effect at a given time. |
| `acronyms` | Array of `{id, acronym, is_canonical}` |
| `identifiers` | Array of `{id, type_id, type_slug, value}` |
| `jurisdiction_affiliations` | Array of `{jurisdiction_id, affiliation_type: {id, slug, display_name}}`. Empty array when no affiliations exist. |
| `parent_ownership` | #882: who may change `parent_id` through the observation API, **relative to the calling key** — the only org column the provenance gate guards. `dataset`: a subscribed dataset owns it (an id-addressed reparent is refused `owned_by_dataset`; a natural-key fill is skipped and listed in `unapplied`); `self` / `other` (refused `provenance_conflict`) / `none` (the first parent write claims it). The ETag carries it |
| `created_at` | ISO 8601 UTC timestamp |
| `updated_at` | ISO 8601 UTC timestamp |

Supports conditional requests. Every 200 response includes `ETag`, `Last-Modified`, `Cache-Control: no-cache`, and `Vary: X-API-Key` headers. Pass the ETag back as `If-None-Match` to receive 304 on cache hit. `updated_at` advances whenever any child table (names, acronyms, identifiers, affiliations) changes — and when an entity event **linking to** this org changes (#469), so the succession fields below never go stale under the ETag.

### Org kind (#877 D9)

Every org read (`searchOrgs`, `getOrg`, `batchGetOrgs`) carries two fields, both `null` while the kind is undecided, after a dismiss (no kind applies) and after a clear:

| Field | Description |
|-------|-------------|
| `org_kind_slug` | The resolved kind: a slug from `GET /api/v1/org-kinds` (`business`, `government`, `legislature`, …). A plain string, so a kind added later never breaks an older client. |
| `org_kind_source` | Who decided it: `rules` (an identifier rule, accepted by an operator or the operator-run bulk accept), `ai` (the AI classifier's answer, accepted the same way) or `operator` (an operator chose the kind). |

Only an operator decision, or the bulk accept an operator runs, sets a kind: a suggestion alone never does. A decision changes the org's `updated_at`, so its ETag. Producers don't write kinds.

### Batch read — `POST /api/v1/orgs/batch-get` (#654)

`getOrg` for up to 100 ids per call, for a follower that re-reads every org it
links. Body `{"ids": [...], "etags": {"<id>": "<etag>"}}`; `etags` is optional,
at most 100 entries. Returns `{results: [...]}`: one result per **distinct** id,
in request order (a repeated id is dropped after its first occurrence), each
carrying its `id`. Each result is the answer `getOrg` would give that id,
discriminated on `outcome`:

| `outcome` | `getOrg` equivalent | Fields |
|---|---|---|
| `ok` | `200` — archived orgs included | `id`, `etag`, `org` (the exact `OrgDetail`) |
| `not_modified` | `304` — `etags[id]` still matches | `id`, `etag` |
| `merged` | `410` with `merged_into` | `id`, `merged_into` (live end of the chain), `deleted_at` |
| `gone` | `410` with `merged_into: null` | `id`, `deleted_at` |
| `not_found` | `404` — includes a string that is not an org id | `id` |

- **One bad id never fails the batch** — for any id Postgres can store. Only
  the envelope can `422`: `ids` empty or over 100 (counted before the dedupe),
  `etags` over 100 entries, a non-string value, or text Postgres cannot store —
  NUL or a lone surrogate in an id or an `etags` key fails the whole call with
  `type: "string_unstorable"` (`loc: ["body","ids",<i>]`), as on every route
  (#663, `PUBLIC_API.md` § Unstorable text).
- **ETags are interchangeable with `getOrg`'s.** `etags[id]` is compared exactly
  as `If-None-Match` is (weak comparison, tag lists, `*` — § Conditional requests
  in `PUBLIC_API.md`), against the same tag, ownership included (`"<id>-<updated_at_ms>-<ownership>"`, #882). An `etags`
  key not in `ids` is ignored. There is no whole-batch `304`, and the response
  itself carries no `ETag`.
- **Set-based.** The query count does not grow with the number of ids, except
  one merge-chain walk per `merged` result.
- **Generated client.** `batch_get_orgs` parses each result into its own class
  (`OrgBatchOk`, `OrgBatchNotModified`, `OrgBatchMerged`, `OrgBatchGone`,
  `OrgBatchNotFound`), so dispatch with `isinstance`. A new `outcome` would be a
  breaking change: an older client cannot parse it.

### Succession annotation (#469)

Search results **and** detail both carry three nullable fields:

| Field | Description |
|-------|-------------|
| `lifespan` | `{start, end}`, each `YYYY-MM-DD` or `null`. `start` = earliest `founded` event, resolved to the **earliest** date within its precision (year-only → Jan 1); `end` = the #307 derived end (earliest dated `dissolved`/`merged_with`/`succeeded_by`, **latest** within precision). Neither bound ever claims more than the source supports. |
| `succeeds` | ULID of the predecessor org (an active, public `succeeded_by` event points here), or `null`. |
| `succeeded_by` | ULID of the successor org, or `null`. **`succeeded_by: null` = the chain head — "the current manifestation."** |

An upstream re-key (WSL committee `3532` → `31651`) is **two org records linked
by succession**, never a merge: each external identifier keeps a permanent 1:1
org anchor, and continuity is the edge. Name search stays list-shaped (it always
was — names collide across chambers and eras); disambiguate chain members by
`lifespan` window, or take the chain head for "current". Identifier search
remains the exact-resolution channel: it returns every org holding the value, and
more than one (`count > 1`, or `has_more`) is a duplicate link (#811). Full chain traversal = follow the pointers
or read `/orgs/{id}/events`.

### Renames and the name timeline

A rename is modeled as **one durable organization**, never a fork. The organization's external identifier (e.g. `org_wa_legislature_committee_id`) stays anchored to the same record for the entity's entire life — **one WSL Id = one committee** is a stable invariant; consumers should treat the identifier as the durable anchor and the name as following it. The complement (#469): a source **re-key** is not a rename — a new identifier value gets its own org record, linked to the old one by a `succeeded_by` event, so the invariant holds from both directions. On rename, the prior name is retained as a `former` name and a new canonical name is added; both carry `effective_start`/`effective_end`, so a consumer resolves "which name was in effect when" by filtering the `names` array by date — no separate as-of endpoint. Name-timeline transitions (closing the old interval, promoting the new canonical) are curated in Power-Map; the observation feed is append-only and never displaces a canonical name. Any name or date change advances the org's `updated_at`, so its detail ETag changes and a conditional re-read picks up the new dates.

### Observation write — `POST /orgs/observations`

Upserts an organization by identifier using the same match-or-create semantics as the other observation write endpoints.

**Request fields:**

| Field | Required | Notes |
|-------|----------|-------|
| `identifier_type` | always | Must be a registered organization identifier type slug — see **Organization identifier types** below |
| `identifier_value` | always | Value for the identifier |
| `names` | optional | List of `{name, name_type, is_canonical?, effective_start?, effective_end?}` — `name_type` must be `legal`, `dba`, or `former` (default `legal`); `is_canonical` defaults to `false`. Exact-match dedup. Set `is_canonical: true` on at most one entry to designate it as the canonical name (422 otherwise); when no entry carries the hint the first name written for an org with no existing canonical is auto-promoted. The hint is ignored if a canonical already exists (never displaces). `effective_start`/`effective_end` (`YYYY-MM-DD`; `effective_start` must be ≤ `effective_end` if both supplied — 422 otherwise) are stored **only on a newly written name row**; dates sent for an already-present name are a no-op — name-timeline transitions are curated in Power-Map, not driven by the feed. |
| `org_acronyms` | optional | List of `{acronym, is_canonical?}` — `is_canonical` defaults to `false`. Exact-match dedup. Set `is_canonical: true` on at most one entry to designate it as canonical (422 otherwise); when no entry carries the hint the first acronym written for an org with no existing canonical is auto-promoted. The hint is ignored if a canonical already exists (never displaces). |
| `organization_parent_id` | optional | ULID of the parent org. Mutually exclusive with `organization_parent_name` and `organization_parent_acronym` — supply at most one. **Apply semantics depend on `identifier_type` (#334):** when the org is id-addressed by `pm_org_id`, the parent is **authoritative** — it *replaces* the org's current parent (reparent), gated on producer provenance (`organizations.source_key_id`, claimed on first parent write; a parent owned by another key → `rejected: provenance_conflict`; unknown/archived parent → `parent_not_found`; a self-parent or ancestor loop → `parent_cycle`). When the org is matched by any **other** identifier, the parent is **write-if-null** — set only if the org has no parent yet, never overwriting an existing one (a fill that would close an ancestor loop is still rejected `parent_cycle`). **A dataset-owned org (#882):** a reparent is refused `owned_by_dataset`; a write-if-null fill is **skipped**, not refused — the rest of the observation lands — and the field supplied (`organization_parent_id`, `_name` or `_acronym`) is listed in `unapplied`, unless the org already holds that parent. Read `parent_ownership` first. |
| `organization_parent_name` | optional | Canonical name of the parent org. Resolves to a single active org; rejected if zero or multiple matches. Same apply semantics as `organization_parent_id` once resolved. |
| `organization_parent_acronym` | optional | Canonical acronym of the parent org. Resolves to a single active org; rejected if zero or multiple matches. Same apply semantics as `organization_parent_id` once resolved. |
| `links` | optional | List of `{url, link_type_id XOR link_type_slug}` |
| `contact_methods` | optional | List of `{contact_type, value, display_label?}` — `contact_type` must be `email` or `phone`; `display_label` is an optional short human-readable label (e.g. `"Main Office"`, `"Committee Hotline"`) |
| `addresses` | optional | List of `{raw_input, address_type, valid_from?, valid_until?}` — `address_type` must be `mailing`, `physical`, or `other` (default `other`). `valid_from`/`valid_until` (`YYYY-MM-DD`, optional; `valid_from` ≤ `valid_until`, 422 otherwise) bound the address validity window; NULL/omitted = open-ended on that side. A **dateless** claim dedups against any existing window (never resurrects an admin-ended address); a **dated** claim dedups on the exact window and records a fresh row for a new one (#256). |
| `additional_identifiers` | optional | List of `{identifier_type_slug, identifier_value}` — for attaching secondary identifier schemes. **Internal (`pm_*`) types are refused here** (`rejected`, `Internal identifier type … cannot be assigned via observations`) — they address the entity via `identifier_type`, they are not attachable. **A type for another entity type is refused** (`identifier_type_mismatch: '<slug>'`, #617). **One value per type per entity:** re-sending the same value is a no-op, a *different* value for a type the entity already carries rejects the whole observation (`reason: identifier_conflict: '<slug>'`). **One holder per site ULID:** a `*_cannabis_observer` value another entity holds `identifier_taken: '<slug>' held by [archived ]'<id>'` (#812, `docs/IDENTIFIERS.md` § Identifier types). **Replace (#848):** an item may add `replaces: <the value held>` to swap a `*_cannabis_observer` value in one write — `replaces_not_held: '<slug>'` when the entity holds neither value, `replaces_unsupported: '<slug>'` on any other type (`docs/ANCILLARY.md` § Replacing). |
| `jurisdiction_affiliations` | optional | List of `{jurisdiction_id, affiliation_type_slug}` — typed org-to-jurisdiction associations. `affiliation_type_slug` must match a value in `organization_jurisdiction_affiliation_types` (seeded values: `governing`, `registered`). Idempotent (duplicate rows silently ignored). Invalid `jurisdiction_id` or unknown `affiliation_type_slug` → `rejected`. |
| `events` | optional | List of event claims — same shape as for `POST /people/observations`. See `docs/API_EVENTS.md` § Observation `events` surface. |
| `active` | optional | Boolean. Sets the orgs-only `active` axis (operationally live vs. dissolved/defunct). **Omitted or `null` ⇒ the flag is left unchanged**; an explicit bool asserts it. An **archived** org is rejected before any write (`organization_archived: '<id>'` by an external identifier, #481; `pm_id_not_found` by `pm_org_id`) — archiving is an admin lifecycle gate, so an archived row is not a valid observation target; `active_on_archived_org` is left for an org archived concurrently with the request. A redundant assertion (value already matches) is a true no-op and leaves `updated_at` (and the ETag) unchanged. |

**Organization identifier types:** the registered set is a live catalog — query
`GET /api/v1/entity-identifier-types` (filter `entity_type == "organization"`
client-side) rather than hardcoding slugs, since admin curates the table. Value
conventions per slug — which PDC filer_id `org_wa_pdc` versus `org_wa_pdc_committee`
holds, and the rest — are in [IDENTIFIERS.md](IDENTIFIERS.md) §"Identifier types",
the single home for them; the catalog carries no value-format column. An organization
with no external identifier is created by a producer-minted `org_co_operator` value (#879,
[PRODUCER_CONTRACT.md](PRODUCER_CONTRACT.md) § Creating a record with no external identifier).

**Disposition semantics:**

| Disposition | Condition |
|-------------|-----------|
| `new` | Identifier not seen before; organization created |
| `auto-attached` | Identifier already known; existing entity returned |
| `rejected` | Unknown identifier type; identifier belongs to a non-organization entity; identifier belongs to an archived org (`organization_archived: '<id>'`, #481); an unknown identifier whose entity type cannot be created (`entity_type_not_creatable: 'role_assignment'`, #604); an internal type in `additional_identifiers`; an `additional_identifiers` type for another entity type (`identifier_type_mismatch: '<slug>'`, #617); a conflicting `additional_identifiers` value (`identifier_conflict: '<slug>'`); a site ULID another org holds (`identifier_taken: '<slug>' held by '<id>'`, #812); ambiguous parent lookup (0 or 2+ matches); `active` asserted on an org archived concurrently with the request (`reason: active_on_archived_org`); `active` asserted on an org hard-deleted concurrently with the request (`reason: org_not_found`); DB constraint violation. A human-readable `reason` string is always present on rejected responses. |

**When to include `display_label`:** Add a label when the contact method serves a specific named function — e.g. `"Main Office"`, `"Committee Hotline"`, `"Press Inquiries"`. Omit it when the value alone is self-explanatory.
