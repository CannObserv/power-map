# power-map Public API — Roles

Per-resource endpoint behaviour for **Roles**: filters, response shapes, and the
implicit rules this collection follows. Auth, pagination and conditional requests are in
`docs/PUBLIC_API.md`; write semantics in
`docs/OBSERVATIONS.md`; the other resources are indexed in `docs/API_ENTITIES.md`.

---

## Roles


### Endpoints

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/api/v1/roles` | API key | Paginated list of roles, optionally filtered by org or identifier. |
| `GET` | `/api/v1/roles/{id}` | API key | Full role record (links, contact methods, addresses, identifiers) with ETag caching. Merged/deleted id → `410` + `merged_into` (`docs/PUBLIC_API.md` § Retired ids). |
| `GET` | `/api/v1/role-types` | API key | Full (unpaginated) catalog of role-type classifiers — the structural-match vocabulary. ETag caching (content hash) — see [Conditional requests](PUBLIC_API.md#conditional-requests). |
| `POST` | `/api/v1/roles/observations` | `observations:write` scope | Submit a role observation (match-or-create). |
| `POST` | `/api/v1/roles/title-check` | API key (read bucket) | Per (org, title): a double title's `parts`, and what a plain role create would do (#987). |

### List — `GET /api/v1/roles`

Ordered by `(organization_id, title, id)` — the `id` tiebreaker gives a stable total order, so offset pagination is complete even when rows share an org and title.

Query parameters:

| Parameter | Default | Notes |
|-----------|---------|-------|
| `organization_id` | (none) | Filter to roles owned by this org ULID. Highly recommended; without it the list spans all orgs. |
| `include_archived` | `false` | Include archived roles (`archived_at` non-null). |
| `identifier_type` + `identifier_value` | (none) | Both or neither (else 422). Narrows to roles holding that identifier (#808) — **every** holder, paginated and ordered as usual, ANDed with `organization_id`; the same filter `GET /assignments` takes. A slug for another entity type, an unknown slug, or `pm_role_id` (stored as no row) matches nothing. Rules → `docs/IDENTIFIERS.md` §"Identifier types". |
| `limit` | 20 | 1–100 |
| `offset` | 0 | |

Response item fields: `id`, `organization_id`, `title`, `notes`, `established_on`, `abolished_on`, `role_type_id`, `role_type_slug`, `jurisdiction_id`, `qualifier`, `archived_at`, `created_at`, `updated_at`.

**Structural fields (#261):** a role with a jurisdiction carries `role_type_id` + `role_type_slug` (the office, e.g. `state_representative`), `jurisdiction_id` (the district), and `qualifier` (position label, e.g. `"Position 1"`; NULL for single-position offices like a state senator). All four are `null` on a plain role (no jurisdiction). Aggregate by these: all Representatives → filter `role_type_slug`; all roles in a district → filter `jurisdiction_id`.

### Role types — `GET /api/v1/role-types`

The machine-readable catalog of role-type classifiers (#268), so producers of structured roles discover the `role_type` match-key vocabulary instead of hardcoding it. Unpaginated `{"data": [...]}` (small, stable set); no query parameters.

Item fields: `id`, `slug`, `display_name`, `expects_jurisdiction`, `requires_qualifier`, `forbids_qualifier`, `occupancy`.

- `slug` — the stable value sent as `RoleObservationRequest.role_type` and returned as `RoleDetail.role_type_slug`.
- `expects_jurisdiction` — advisory hint that this office is normally attached with a `jurisdiction_id` (structural-tuple match). It is a producer hint, **not** enforced: `resolve_role` will let a jurisdiction-expecting type be used in title mode. Sending an **unknown** `role_type` is already rejected (`role_type_not_found`), so an unrecognized slug can never mint a role — this endpoint is what keeps a producer from sending a *valid-but-wrong* slug.
- `requires_qualifier` — **enforced** (unlike `expects_jurisdiction`): the office is per-position, so a jurisdictional observation that omits `qualifier` is rejected (`qualifier_required`, #273) instead of minting a positionless seat. True for `state_representative` (per-position House seats).
- `forbids_qualifier` — **enforced**, the mirror of the above (#302): the office is *positionless*, so a jurisdictional observation that **supplies** a `qualifier` is rejected (`qualifier_forbidden`) instead of minting a second, self-contradictory seat. True for `state_representative_at_large` (the pre-1965 WA House, whose seats were fungible and never designated).

Read the two flags as a pair — they are mutually exclusive, and the combination is what tells a producer how to treat `qualifier`:

| `requires_qualifier` | `forbids_qualifier` | Meaning | Example |
|---|---|---|---|
| `true` | `false` | Qualifier **required** | `state_representative` (Position 1/2), `state_representative_elect` |
| `false` | `true` | Qualifier **rejected** — office is positionless | `state_representative_at_large` |
| `false` | `false` | Qualifier optional; one seat per district | `state_senator`, `state_senator_elect` |

An empty or whitespace-only `qualifier` counts as **absent** on both paths — it never satisfies `requires_qualifier`, never trips `forbids_qualifier`, and is stored as NULL.

`occupancy` (#506) says how many people hold one role of the office at a time: `single` for `state_senator` and `state_representative` and their `_elect` types, `shared` (no claim) for everything else, including the at-large seat, whose N members are N concurrent assignments on one role. It is **audited, not enforced**: two overlapping holders of a `single` seat are accepted, and the daily seat-occupancy audit reports them (`docs/AUDITS.md`). A same-day handoff (one span ends the day the next begins) is succession, not overlap. One known exception to `single`: the 1889–90 Senate seated several senators in some districts, and both PM and usa-wa model those as one `state_senator` seat (usa-wa#362), so their co-senators read as overlaps. The audit's baseline counts them.

**Member-elect types (#883, usa-wa#600):** `state_representative_elect` and `state_senator_elect` mirror their seats' flags. A 2026 winner holds a `seat-elect:` role of that type from election day to the day before the term opens (2026-11-03 → 2027-01-10): the assignment is not current, and their seat assignment starts 2027-01-11. A re-elected incumbent holds the seat and the seat-elect role at once, two roles, never an occupancy overlap.

**Projected committee officer types (#1011, usa-wa#676):** `committee_chair_elect`, `committee_vice_chair_elect`, `committee_ranking_member_elect` and `committee_assistant_ranking_member_elect` mirror their officers' flags (all `false`, `shared`). A caucus's pick for a 2027-28 committee office holds a role of its own on the committee (`Chair-elect`, `Vice Chair-elect, Operating`), dated from the caucus's decision to the eve of day one (… → 2027-01-10), never current. The start is usa-wa's `valid_from_latest` (usa-wa#727): the decision's date where a source gives one (House Democrats 2026-12-04), else the first caucus revision naming the pick (Senate Democrats 2026-12-01), never election day; the role's capacity period keeps usa-wa's own date. The chamber's vote on day one is the officer role's span; nothing links the two but the member and the committee.

```jsonc
{
  "data": [
    { "id": "01KX…01", "slug": "state_representative",          "display_name": "State Representative",           "expects_jurisdiction": true,  "requires_qualifier": true,  "forbids_qualifier": false, "occupancy": "single" },
    { "id": "01KX…0D", "slug": "state_representative_at_large", "display_name": "State Representative (At-Large)", "expects_jurisdiction": true,  "requires_qualifier": false, "forbids_qualifier": true,  "occupancy": "shared" },
    { "id": "01KX…02", "slug": "state_senator",                 "display_name": "State Senator",                  "expects_jurisdiction": true,  "requires_qualifier": false, "forbids_qualifier": false, "occupancy": "single" },
    { "id": "01KX…0A", "slug": "committee_member",              "display_name": "Committee Member",               "expects_jurisdiction": false, "requires_qualifier": false, "forbids_qualifier": false, "occupancy": "shared" }
  ]
}
```

The coarse `member` classifier (#269) was **retired** by #266 — it conflated committee with party membership, so "all members" mixed the two. It is split into `committee_member` and `party_member`, both jurisdiction-less classifiers: a role tagged with either still matches by `(organization_id, lower(title))` (send a `title` like `"Member"`), and the type is stored on the role so memberships aggregate without relying on the free-text title.

The organization vocabulary (#303) is seven coarse, jurisdiction-less functions for any org, public or private: `org_owner`, `org_founder`, `org_officer` (the chief executive included), `org_board_member`, `org_lobbyist`, `org_member`, `org_staff`. `org_executive` was retired into `org_officer` (v0.86.0). Send the org's own label as the `title` (`"CEO"`, `"Executive Director"`, `"Co-Owner"`) and the function as `role_type`; a typed observation that matches an untyped role of the same title fills its type in place. A slug the catalog doesn't list is rejected (`role_type_not_found`), so read this endpoint rather than hardcoding the list.

### Detail — `GET /api/v1/roles/{id}`

Returns all list item fields plus:

| Field | Description |
|-------|-------------|
| `links` | Array of `{id, url, link_type_id, link_type_slug, link_type_name, is_active}` |
| `contact_methods` | Array of `{id, contact_type, value, display_label (nullable)}` |
| `addresses` | Array of `{id, address_id, address_type, raw_input (nullable), standardized (nullable), valid_from (nullable date), valid_until (nullable date)}` — `valid_from`/`valid_until` bound the validity window (`YYYY-MM-DD`); NULL = open-ended on that side |
| `identifiers` | Array of `{id, type_id, type_slug, value}` — external types only, as on people and orgs (#808) |

Supports ETag / `If-None-Match` conditional requests; 304 on cache hit.

### Observation write — `POST /roles/observations`

Two mutually exclusive resolution modes:

- **Standard** — match or create. A **plain role** (no jurisdiction) matches by `(organization_id, lower(title))`. A **role with a jurisdiction** (supply `jurisdiction_id`) matches by `(organization_id, role_type, jurisdiction_id, qualifier)`, so distinct roles sharing a title never collapse and a title-only submission never attaches to a role with a jurisdiction. No external identifier type needed. `title` is **required in both cases** and stored as supplied. (#267 had made it optional for a role with a jurisdiction, with PM synthesizing and preferring its own form; #497 retracts that under the #490 design — the producer owns the title, and PM's overrides live in the curation overlay. **Breaking**, see § Versioning in `PUBLIC_API.md`.)
- **PM-native** — attach to a known role by its PM ULID. Supply `identifier_type="pm_role_id"` + `identifier_value=<role ULID>`. Never creates; returns `rejected` if the ULID is unknown or archived.

**Request fields:**

| Field | Required | Notes |
|-------|----------|-------|
| `identifier_type` | PM-native mode | Must be `"pm_role_id"` when supplied. Mutually exclusive with `organization_id`/`title`. |
| `identifier_value` | PM-native mode | Role ULID. Required when `identifier_type` is present. |
| `organization_id` | standard mode | ULID of the owning organization. Must exist and be active; unknown/archived org → `rejected`. |
| `title` | standard mode | Role title, stored as supplied. For a plain role it is the case-insensitive match key against existing roles without a jurisdiction in the same org; for a role with a jurisdiction it is not part of the identity but is still **required** (#497 — PM no longer synthesizes one). |
| `role_type` | with jurisdiction | `role_types` slug (e.g. `state_representative`, `state_senator`). Required when `jurisdiction_id` is supplied; unknown slug → `rejected`. |
| `jurisdiction_id` | with jurisdiction | PM jurisdiction ULID. When present, matching/uniqueness switches to structural identity. A superseded/redistricted (historical) district is valid — only a soft-deleted (archived) district is rejected — so roles can be created against the district that was in effect. |
| `qualifier` | with jurisdiction; required for per-position offices, rejected for positionless ones | Position label disambiguating roles in one district (e.g. `"Position 1"`). Requires `jurisdiction_id` (422 otherwise). NULL/omitted for single-position offices; **required** when the `role_type` has `requires_qualifier` (e.g. `state_representative`) — omitting it → `qualifier_required` reject (#273); **rejected** when the `role_type` has `forbids_qualifier` (e.g. `state_representative_at_large`) — supplying it → `qualifier_forbidden` reject (#302). Blank/whitespace counts as omitted on both paths. |
| `notes` | optional | Free text. Only written on NEW. |
| `established_on` | optional | ISO 8601 date. Only written on NEW. |
| `abolished_on` | optional | ISO 8601 date. Only written on NEW. Must be >= `established_on` if both supplied. |
| `links` | optional | List of `{url, link_type_id XOR link_type_slug}`. Written on both NEW and AUTO_ATTACHED (append-only). |
| `contact_methods` | optional | List of `{contact_type, value, display_label?}` — `contact_type` must be `email` or `phone`; `display_label` is an optional short human-readable label. Written on both NEW and AUTO_ATTACHED (append-only). |
| `addresses` | optional | List of `{raw_input, address_type, valid_from?, valid_until?}`. Written on both NEW and AUTO_ATTACHED (append-only). `valid_from`/`valid_until` (`YYYY-MM-DD`, optional; `valid_from` ≤ `valid_until`, 422 otherwise) bound the address validity window; NULL/omitted = open-ended on that side. A **dateless** claim dedups against any existing window (never resurrects an admin-ended address); a **dated** claim dedups on the exact window and records a fresh row for a new one (#256). |
| `additional_identifiers` | optional | List of `{identifier_type_slug, identifier_value}` (#808) — `role_cannabis_observer`. Same rules as on people and orgs: internal (`pm_*`) refused, another entity type's slug `identifier_type_mismatch: '<slug>'`, a held value a no-op, a different value for a held type `identifier_conflict: '<slug>'`, a `*_cannabis_observer` value another entity holds `identifier_taken: '<slug>' held by [archived ]'<id>'` (#812, `docs/IDENTIFIERS.md` § Identifier types). **Replace (#848):** an item may add `replaces: <the value held>` to swap a `*_cannabis_observer` value in one write — `replaces_not_held: '<slug>'` when the entity holds neither value, `replaces_unsupported: '<slug>'` on any other type (`docs/ANCILLARY.md` § Replacing). |
| `citations` | optional | #898: citation items ([PUBLIC_API.md](PUBLIC_API.md) § Citations) attached to the resolved role, whole-entity or `field_name` `title` / `notes`. All-or-nothing with the observation: a rejected citation (e.g. `citable_field_unknown`) rejects it, a role the natural key would have created included. Per-citation dispositions echo in `citations` on full success. |

**Disposition semantics:**

| Disposition | Condition |
|-------------|-----------|
| `new` | No active matching role found (plain: `(org_id, lower(title))`; with jurisdiction: `(org_id, role_type, jurisdiction_id, qualifier)`); role created (standard mode only) |
| `auto-attached` | Active matching role already exists (standard) or known ULID supplied (PM-native); attribute writes still applied |
| `rejected` | Nothing is written — resolution and payload share one transaction (#456, roles since #808), so a role the natural key would have created is rolled back too. Organization unknown or archived; unknown/archived ULID (PM-native); unknown `role_type` slug; a role with a jurisdiction missing `role_type`; a jurisdictional observation of a `requires_qualifier` office missing `qualifier` (`qualifier_required` — #273); a jurisdictional observation of a `forbids_qualifier` office supplying one (`qualifier_forbidden` — #302); unknown or archived `jurisdiction_id`; a create with no `title` (`title_required`); an unknown `link_type_slug`; an `additional_identifiers` or `citations` refusal (above); DB constraint violation. A human-readable `reason` string is always present on rejected responses. |

**Note:** `notes`, `established_on`, and `abolished_on` are only written on NEW disposition. They are intentionally not updated on AUTO_ATTACHED to preserve first-submitter authority over these core role fields.

### Title check — `POST /api/v1/roles/title-check` (#987)

Read-only, any valid key, read bucket. For a producer to call before it creates plain roles, so it encodes none of Power Map's criteria (office vocabulary, separators, eligibility). `{"items": [{organization_id, title, role_type?}]}`, 1–500; `{"results": [...]}` in request order (duplicates too), item echoed. Plain roles only: no `jurisdiction_id`, since a jurisdictional role matches on its structural key, not its title.

- `parts`: the offices a double title names, in order (`"Founder & CEO"` → `["Founder", "CEO"]`), else null. Reported whatever `on_create` is.
- `on_create`: what `POST /roles/observations` with that `organization_id`, `title` and `role_type` would do:

| `on_create` | The create | Detail |
|---|---|---|
| `reject` | Refused | `reason_code`: the observation's own code (`org_not_found`, `title_required`, `role_type_not_found`) |
| `exists` | Attaches to an active role on the org with the title (any case); creates nothing. A typed create fills an untyped role's type (#266). | `role_id` |
| `flag` | Creates a role Type review lists at once as a Double role (untyped, on an org whose roles are classified, #876) | — |
| `accept` | Creates a role nothing lists as a Double role: a plain title, a typed create, or an org that is a legislature or party by kind or identifier | — |

Each distinct item costs a few queries in turn (a repeated item is computed once), so a batch of hundreds of distinct pairs takes seconds: send each pair once per run. Built from the create's own code (`plan_role`, the queue's org eligibility), not a copy of its rules, and pinned against the create in tests. Nothing rejects a double title today; if a create ever does, the check answers `reject` with no change on the producer's side.
