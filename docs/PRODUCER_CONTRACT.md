# power-map — The producer contract: the write response, refusal codes, record ownership, minted ids

What a producer acts on around an observation write (#882): the `ObservationResponse` every write returns, the stable `reason_code` on a refusal, and a record's `ownership` before a write; and how it creates a person or organization that holds no external identifier (#879). The write semantics themselves are in [OBSERVATIONS.md](OBSERVATIONS.md); the response shape is below, § Observation writes. Auth, scopes and the other meta-level contracts are in [PUBLIC_API.md](PUBLIC_API.md).

---

## Observation writes — shared behavior


All `POST /*/observations` endpoints return an `ObservationResponse` with the following fields:

| Field | Type | Notes |
|-------|------|-------|
| `disposition` | `string` | `"new"`, `"auto-attached"`, or `"rejected"` |
| `entity_id` | `string \| null` | ULID of the matched or created entity; `null` on `rejected` |
| `entity_type` | `string \| null` | Entity type string; `null` on `rejected` |
| `reason` | `string \| null` | Human-readable rejection cause; `null` on non-rejected responses |
| `reason_code` | `ObservationReasonCode \| null` | #882: the stable code for a rejection, set on every `rejected` and `null` otherwise. The contract to act on; see "Reason codes" below |
| `unapplied` | `list[string] \| null` | #311: fields supplied but not applied on a natural-key auto-attach (see the assignments section). Populated by assignment observations, and by org observations whose parent fill a subscribed dataset owns (#882: the parent field supplied); `null` elsewhere and on clean attaches |
| `events` | `list[EventObservationResult] \| null` | #321: per-event dispositions when the payload carried `events`. `null` when none submitted. On this all-or-nothing embedded path a rejected event raises → whole observation `rejected`, so `events` is present only on full success. Each item: `{disposition, event_id?, reason?}` |
| `citations` | `list[CitationObservationResult] \| null` | #319: per-citation dispositions when the payload carried `citations[]`; `null` when none were submitted, and present only on full success (the embedded path is all-or-nothing) |
| `names` | `list[NameObservationResult] \| null` | #845: per-name dispositions on a people observation that carried `names[]` (`new`, `auto-attached`, `retracted`, `not-public`), each `{disposition, name_id?, citations?}`; `null` when none were submitted, and present only on full success. See `docs/API_PEOPLE.md` § Name observations |
| `attached_archived` | `bool \| null` | #477: `true` when an `auto-attached` addressed an **archived** row rather than a live one — the #391 anti-resurrection attach, or a re-emitted `op="retract"`. Absent/`null` otherwise, never `false`. Treat `true` as "PM asserts this never happened — stop re-emitting it"; `unapplied` never carried that meaning. Currently populated only by assignment observations; the per-item results for events / citations / relationships carry their own. See [OBSERVATIONS.md](OBSERVATIONS.md) §"Anti-resurrection is labelled" |
| `provenance_claimed` | `bool \| null` | #478: `true` when this observation stamped `source_key_id` onto a row that had none. Absent/`null` otherwise, never `false`. Assignment observations only, on the `pm_assignment_id` path — asserting a span **identical** to what an unowned row already stores now claims it, so a producer can backfill provenance without falsifying a date, and can tell "already yours" from "now yours" without a read-back per row. An *owned* row (same-source or foreign) is untouched by an identical assertion. See [API_ASSIGNMENTS.md](API_ASSIGNMENTS.md) §"Write semantics & provenance" |

**Act on `reason_code`; log `reason`.** `reason_code` (#882) is an enum in the OpenAPI schema, so the generated client carries it, and a value is never renamed without a deprecation release. A minor release may **add** codes: treat one you don't recognise as an ordinary refusal, never as a parse error (the generated client passes an unknown code through as a plain string). `reason` is a diagnostic aid, not a stable API contract. Its format (e.g. `"unknown_identifier_type: 'org_wa_legislature_chamber'"`) may change across releases. Do not pattern-match on specific reason strings in production code; use it for logging and debugging only. To avoid `unknown_identifier_type` in the first place, discover the registered slugs from `GET /api/v1/entity-identifier-types` instead of hardcoding them (#459) — value conventions per slug are in [IDENTIFIERS.md](IDENTIFIERS.md).

#### Event `reason` slugs

Every `reason_code`, what each means and which are transient: § Reason codes below.

**Event `reason` slugs are a contract, though.** Unlike the top-level `reason`, per-event `EventObservationResult.reason` (#321) is a stable machine-readable slug: one transient — `linked_entity_unresolved` (self-heals once the linked entity anchors) — and the rest terminal: `identity_immutable`, `event_not_found`, `provenance_conflict`, `applies_to_mismatch`, `missing_required_field`, `unknown_event_type`, `invalid`, `event_owned_by_dataset` (#592: a `succeeded_by`/`merged_with`/`split_from` link between two orgs a subscribed dataset anchors — create, refine and retract alike; correct it at the dataset).

### Event observations — refine-in-place & partial-success (#321)

Events reach PM two ways. **Embedded** (`events: [...]` in a `POST /*/observations` payload) is all-or-nothing. The **event-native** surface `POST /api/v1/orgs/{org_id}/events/observations` (`observations:write`; body `{ "events": [...] }`) is **partial-success** — each event lands under its own savepoint and returns its own disposition in `EventObservationsResponse.results` (`{disposition, event_id?, reason?}`), so one rejected event never rolls back its siblings. 404 if the org id doesn't resolve.

Each event item is the shape listed under people/org observations, plus:

| Field | Notes |
|-------|-------|
| `pm_event_id` | optional. When set, **refines an existing event in place**: the mutable set (`date`/`notes`/`place`/`visibility`) is replaced; identity (`event_type`, `linked_entity`) is immutable — a change there → `identity_immutable`. An unchanged re-emit is a no-op (`auto-attached`, no clock bump). Gated on `source_key_id` provenance (`provenance_conflict` on a foreign source). Absent → natural create with content dedup. |
| `op` | `observe` (default) or `retract` (#322). `retract` **archives** the `pm_event_id` event (`archived_at`, never hard-delete) → `retracted`; the owning entity's detail ETag changes. The only correction for a mis-linked **dateless** linked event (`succeeded_by`/`split_from`/`merged_with`), so a re-link = create-new + retract-old. Requires `pm_event_id` (else `invalid`); `event_type` must match the stored row (else `identity_immutable`); same-or-NULL provenance (`provenance_conflict`); refine payload ignored. Re-retracting an already-archived event is a no-op (`auto-attached`, no clock bump). |

Per-event `disposition` ∈ `new｜auto-attached｜updated｜retracted｜rejected`. The `succeeded_by` event type (org renamed-continuity link) lives on the **predecessor**, `linked_entity_id` → successor; a `succeeded_by` whose successor isn't anchored yet returns `linked_entity_unresolved` and self-heals on a later cycle.

---

## Reason codes

A code is the slug at the head of `reason` (the text before `: `), except for the three cases in the last two rows.

| Area | Codes |
|---|---|
| Resolving the entity | `unknown_identifier_type`, `pm_id_not_found`, `person_archived`, `organization_archived`, `role_archived`, `jurisdiction_archived`, `role_assignment_archived`, `entity_type_not_creatable`, `entity_type_mismatch`, `jurisdiction_new_requires_create_data`, `unknown_jurisdiction_type`, `unique_violation` |
| Roles | `org_not_found`, `role_type_not_found`, `jurisdiction_not_found`, `role_type_required_for_jurisdiction`, `qualifier_required`, `qualifier_forbidden`, `title_required` |
| Assignments | `person_not_found`, `role_not_found`, `assignment_not_found`, `is_current_end_date_conflict`, `start_after_end_date`, `start_date_conflict` |
| Org parent | `parent_not_found`, `parent_cycle`, `active_on_archived_org` (`org_not_found` as for roles) |
| Assignments and org parent | `owned_by_dataset`: a subscribed dataset owns the row, and its nightly apply would revert the write; correct it at the dataset. Read `ownership` / `parent_ownership` first (#882) |
| Identifiers | `identifier_conflict`, `identifier_taken`, `identifier_type_mismatch`, `identifier_locked`, `replaces_unsupported`, `replaces_not_held` |
| Embedded events, citations, names | the per-item slugs below (`linked_entity_unresolved` and `entity_unresolved` are transient), and `name_is_canonical`, `name_is_last`, `name_has_readings`, `name_has_foreign_citations` |
| Any write | `identity_immutable`, `missing_required_field`, `db_constraint_violation`, `invalid` |
| **`provenance_conflict`** | The same-or-NULL `source_key_id` gate, on every surface: another key owns the row. Its `reason` text is the same slug (#888) |
| **`invalid`** | Also every free-text validation message: an unknown link, contact or affiliation type, an address the normaliser refused, a parent lookup that matched other than once. An additional identifier of an unknown type is `unknown_identifier_type` |

**One gate, one name (#882).** Wherever the same-or-NULL `source_key_id` gate refuses (assignments, org parent, events, citations, RA→RA edges, names), the refusal's `reason_code` is `provenance_conflict`. Every refusal carries a code, the contract a producer acts on; the table above lists them, and `tests/core/test_refusal_code_sweep.py` holds every refusal site under `src/` to one.

## Record ownership

**The principle.** A `source_key_id` gate exists exactly where the observation API can overwrite or remove a value. Who created a row is not who may overwrite it: the column never doubles as creation provenance. `tests/core/test_source_key_gates.py` holds every table carrying the column to a declaration:

| Table | The column is |
|---|---|
| `role_assignments` | a gate: the id-addressed tenure update and retract (#311/#391) |
| `organizations` | a gate on the **parent** only: an id-addressed reparent (#334). Claimed on the first parent write, not at creation |
| `entity_events`, `citations`, `role_assignment_relationships` | a gate: the id-addressed refine and retract (#321/#319/#301) |
| `person_names` | a gate: the name retract (#845) |
| `organization_names` | a stamp: the API only adds org names (#162) |

People and roles carry none: nothing on either row is overwritable through the API.

**A dataset owns some rows outright.** A row whose `producer_crosswalk` anchor is in scope (`live`, `merged`) is the subscribed dataset's, and its nightly apply writes it without consulting `source_key_id` (#499). An observation write there would be reverted, so:

- an id-addressed assignment update or retract, or an id-addressed reparent, is refused **`owned_by_dataset`**, checked before the `source_key_id` gate, whoever holds the stamp;
- an identical assertion never claims a dataset row (#478's claim stops there);
- the natural-key close-enrichment and the write-if-null parent fill are **skipped**, not refused, so the rest of the observation lands, and the field is listed in `unapplied`.

**Ownership on reads.** `AssignmentDetail.ownership` and `OrgDetail.parent_ownership` answer `self | other | none | dataset` relative to the calling key, from one helper the refusal shares (`src/core/record_ownership.py`). `dataset` comes first; otherwise the gate's own answer (`none` = unowned, claimable). The detail ETag carries the value. List rows carry none.

**`Ownership` is a closed set.** `self`, `other`, `none` and `dataset` are the whole vocabulary: a fifth value would be a breaking change, so it would ship as one. (Reason codes are open — see PUBLIC_API.md: a minor release may add one.)

---

## Creating a record with no external identifier

A person or organization has no natural key (a name isn't identity), so a producer that knows only a name creates one by minting a ULID and observing *by* `person_co_operator` / `org_co_operator` (#879, CannObserv/cli#1386). A role and an assignment need no such id: each re-sends safely on its natural key ([API_ROLES.md](API_ROLES.md), [API_ASSIGNMENTS.md](API_ASSIGNMENTS.md)). Before creating plain roles, `POST /roles/title-check` says per (org, title) which offices a double title names and what the create would do, so the producer holds none of Power Map's role criteria (#987, [API_ROLES.md](API_ROLES.md) § Title check).

- **Create, re-send, recover.** An unknown value creates the record (`new`); a re-send of the same value attaches to it (`auto-attached`), with no retry window to outlive. After a timeout, `people/search` / `orgs/search` with `identifier_type` + `identifier_value` say whether the create landed. A `429` needs no such check: the request was not processed, so re-send it unchanged after `Retry-After` ([PUBLIC_API.md](PUBLIC_API.md) § Rate Limits). Address the record by its `pm_*` id from then on.
- **Two exceptions to "re-send attaches".** A re-send naming an archived record is refused (`person_archived` / `organization_archived`, #481): archiving keeps identifiers, so the value stays taken. An admin hard delete removes the record's identifiers with it, so the value is free again and a re-send creates a new record.
- **Mint once per real person or org, and keep the value.** A fresh ULID for someone already in Power Map is a duplicate: finding them first (name search, operator confirmation) is the producer's job. Citations are recommended, not enforced: embed them as `citations[]` on the observation (people, orgs, roles, assignments; #898), so one write carries the record and its evidence, all-or-nothing. For a record that already exists, `POST /citations/lookup` answers in one read which of a batch of citations it holds, so a re-send that would change nothing can be skipped (#900, [PUBLIC_API.md](PUBLIC_API.md) § Citations).
- **One value, one record.** The value is under `uq_identifiers_cannabis_observer` ([IDENTIFIERS.md](IDENTIFIERS.md) § Identifier types): attaching it to a second record is refused `identifier_taken`. A curator merge moves it to the survivor; `replaces` swaps it ([ANCILLARY.md](ANCILLARY.md) § Replacing).
- **Provenance.** People carry no `source_key_id`, so the slug is also the record of which producer minted the record.
