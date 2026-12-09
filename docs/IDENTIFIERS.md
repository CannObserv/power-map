# power-map — Identifier Types

The identity vocabulary every observation addresses an entity by (#459): the
registry, its read endpoint, and the value conventions per slug. The write
semantics that use it — identity versus payload, refine-in-place, `op="retract"`,
the `source_key_id` gate — are in [OBSERVATIONS.md](OBSERVATIONS.md).

---

## Identifier types — the identity vocabulary (#459)

Every observation addresses its entity by `identifier_type` + `identifier_value`. The
registered set is a **live catalog, not a constant**: admin curates the table
(`settings_identifier_types.py`), so query
`GET /api/v1/entity-identifier-types` rather than hardcoding slugs — it returns
`id, slug, entity_type, display_name, full_name, is_internal`. An *unknown* slug is rejected outright
(`unknown_identifier_type`); a **valid-but-wrong** one is not — it silently mints a
duplicate entity, and identity duplication propagates into every assignment, event and
citation hung off the fork.

| Method | Path | Auth | Notes |
|---|---|---|---|
| `GET` | `/api/v1/entity-identifier-types` | API key | Unpaginated list of the whole vocabulary, `ORDER BY slug`. No `entity_type` filter — filter client-side. ETag caching (content hash) — see [Conditional requests](PUBLIC_API.md#conditional-requests). |

`is_internal` splits the vocabulary in two:

- **Internal (`pm_*`)** — addresses an existing entity by its PM ULID and can never
  create one (`pm_id_not_found` on a miss). Refused in `additional_identifiers`: an
  internal type is how you *reach* an entity, not a scheme you attach to one.
- **External** — auto-attaches on a known value (`auto-attached`), creates on an
  unknown one (`new`). A known value on an **archived** entity is rejected
  `<entity_type>_archived: '<id>'` and nothing is written (#481): archiving keeps the
  identifiers, so the producer's fix is an admin unarchive, not a new identifier.
  An unknown value whose entity type cannot be created bare (`role_wa_pdc` →
  `role_assignment`, `role_cannabis_observer` → `role`) is rejected
  `entity_type_not_creatable: '<type>'`, never `new` (#604).
  In `additional_identifiers`, an external type for another entity type (an `org_ubi`
  on a person) is rejected `identifier_type_mismatch: '<slug>'` (#617). The admin identifier
  panels refuse the same posts (another entity type's, or any `pm_*`) with a 400. Every
  writer, the importer and `scripts/` included, meets `trg_identifiers_entity` (#622): a row
  whose `entity_id` is not in its type's table (archived counts) raises
  `foreign_key_violation`. It checks on insert and when the reference — entity id, or the
  type's `entity_type` — changes; a retype within one entity type is not a change, so seed
  reconciliation's re-id never aborts `apply_schema` on an orphan. The referenced half
  (#630): deleting a person, org, role (#808), assignment or jurisdiction an identifier still names
  raises the same, so a `scripts/` delete drops or re-homes identifiers first. Guards:
  `tests/core/test_schema_identifier_entity.py`, `tests/core/test_schema_entity_identifiers.py`.

**Value conventions.** The catalog has no value-format column, so these stay here — the
ones worth knowing before minting:

| Slug | Entity | Value |
|---|---|---|
| `person_wa_pdc` | person | PDC numeric person-stable `person_id` |
| `person_wa_pdc_filer` | person | PDC per-filer registration key (#293) |
| `person_wa_pdc_lobbyist_agent` | person | PDC lobbyist `agent_id`; one person may carry several (#295) |
| `person_wa_legislature_member_id` | person | WSL member id — sponsor wire, bottoms out at 1991 |
| `person_wa_legislature_roster` | person | `<name fold>:<first session year>`, e.g. `aeolson:1923` — the archival 1889–2025 roster below the member-id floor (#456) |
| `observo_speaker` | person | opaque Observo ULID |
| `person_cannabis_observer` | person | cannabis.observer Person record `ulid` (#808) |
| `org_cannabis_observer` | organization | cannabis.observer Organization record `ulid` (#808) |
| `role_cannabis_observer` | role | cannabis.observer Role record `ulid` — a role **definition** (#808) |
| `role_assignment_cannabis_observer` | role_assignment | cannabis.observer Role Assignment record `ulid` (#809). The older `role_wa_pdc` uses a bare `role_` prefix for an assignment type; this family spells `role_` for a role and `role_assignment_` for an assignment |
| `person_co_operator` | person | a ULID the producer mints for a person with no external identifier (#879) |
| `org_co_operator` | organization | a ULID the producer mints for an organization with no external identifier (#879) |
| `org_ubi` | organization | WA Unified Business Identifier |
| `org_wa_pdc` | organization | PDC **lobbyist-firm** filer_id, numeric |
| `org_wa_pdc_committee` | organization | PDC **campaign-finance** committee filer_id, e.g. `LABORG 503` (#296) |
| `org_wa_party` | organization | bare lowercase party slug — `democratic`, `republican` (#270) |
| `org_wa_legislature_committee_id` | organization | WSL numeric `committee_id` (successor committees get their own id) |
| `org_wa_legislature` | organization | the legislature-level anchor (#225) |
| `org_wa_legislature_chamber` | organization | chamber key — `usa_wa_house` / `usa_wa_senate` (#225) |

**The `*_cannabis_observer` family is attached, never addressed (#808, CannObserv/cli#1295).**
They are external, so addressing an observation *by* one creates on an unknown value — a
not-yet-linked site ULID would mint a duplicate person or org. The safe contract: address
by `pm_person_id` / `pm_org_id` / `pm_role_id` / `pm_assignment_id`, attach the site
ULID through `additional_identifiers`, and read it back on the entity's detail `GET`.
Lookup by one: `GET /roles`, `GET /assignments`, `people/search`, `orgs/search` take
`identifier_type` + `identifier_value`, return every holder paged by `id` (archived:
`include_archived=true`); `count > 1`/`has_more` = duplicate (#811).

**Producer-minted ids are addressed: that is the create (#879).** `person_co_operator`
/ `org_co_operator` create a person or organization that holds no external identifier:
[PRODUCER_CONTRACT.md](PRODUCER_CONTRACT.md) § Creating a record with no external identifier.

**One value, one entity (#812, #879).** A value of any of the four
`*_cannabis_observer` types or the two `*_co_operator` types appears once in
`identifiers` — one entity, one row, archived holders included
(`uq_identifiers_cannabis_observer`, which keeps its #812 name; every other type still
repeats across entities).
Attaching a value another entity holds rejects the observation
`identifier_taken: '<slug>' held by '<id>'`, or `held by archived '<id>'`: archiving
keeps identifiers (#481), so the fix is to unarchive or merge the holder, not to send a
new value. It is distinct from `identifier_conflict` (this entity already holds a
*different* value of the type), which is checked first; to swap that value, send
`replaces` (#848, `docs/ANCILLARY.md` § Replacing). A writer committing the value
between that check and the insert loses on the index and gets the same reason (a bare
`identifier_taken` if the violation can't be read back). The admin panels refuse it
with a warning naming the holder. So a list filter's `meta.count > 1` can only be a
duplicate that predates the index, whose `DO` block warns and skips while one exists.

**The WA scheme types are history, not contract (#502).** The `*_wa_*` slugs above (and
`role_wa_pdc`) hold identifiers recorded before the #490 cutover. The rows stay, and
`schema.sql` keeps seeding the types so a rebuilt database can hold what references
them. But the nightly applier writes none of them, and usa-wa's published crosswalk owns
the WA scheme graph: don't build a new integration on one. Two exceptions (#710):
`person_wa_legislature_roster` and `person_wa_legislature_member_id` are asserted from
usa-wa's `person_crosswalk` on every anchored person (`desired_person_identifiers`),
and every PM door refuses adding, editing or deleting one there — an observation's
`additional_identifiers` answers `identifier_locked: '<slug>'` unless the person
already holds the value (`docs/ADMIN_OVERLAY.md` § Locked).
