# power-map — Ancillary Rows: Merge Re-homing & Parent Touch

The rules that govern **ancillary rows** — the `links`, `contact_methods`,
`addresses`, `identifiers`, `field_confidence` and kindred records hanging off an
assignment, a role or an entity. They are polymorphic (`entity_type` + `entity_id`,
no FK), which is what makes each rule necessary: a merge must re-home them by hand,
a hard delete must drop them by hand (#605), and only a DB trigger can turn an edit
into a bump of the parent's `updated_at`, hence its detail ETag.

Observation write semantics per kind are in `docs/OBSERVATIONS.md` — assignments
in `docs/API_ASSIGNMENTS.md` — and the tables themselves in `docs/SCHEMA.md`. One
write rule lives here: replacing a one-holder identifier (#848).

---

## Merge dedup — role_assignment ancillary re-homing (#324)


`links` / `contact_methods` / `field_confidence` / `identifiers` / `import_provenance` attach to a `role_assignment` via `(entity_type='role_assignment', entity_id=<id>)` with **no FK** (identifiers scope through `entity_identifier_types`, no `entity_type` column). A merge that hard-deletes a duplicate assignment must **re-home its ancillary onto the surviving assignment first**, else those rows dangle off a dead id — invisible to every UI and read, and never pruned (the same migrate-before-delete hazard #265's archiver was built for, reached via the merge path).

Both conflict-delete sites — `person_merge.py` (core, #514) and `role_merge.py::merge_role_into` (core, #919; the admin role merge, org merge's role pairs and the role sweep call it) — fetch the `(loser_assignment, winner_assignment)` pairs and call `rehome_conflicting_assignment_ancillary` (from `src.core.ancillary_migrate`) **before** the DELETE (and `person_merge` derives its DELETE set from those same pairs, so re-homed and deleted rows are provably identical). `uq_role_assignment_person_role_start` guarantees a 1:1 loser→survivor target. Each row is re-pointed, or deleted when the survivor already carries an identical one (identity: `links (url, link_type_id)`, `contact_methods (contact_type, value)`, `field_confidence (field_name, value_hash)`, `identifiers (entity_identifier_type_id, value)`). `import_provenance` is **append-only** (no unique key, `key_fields=None`) — every row re-points wholesale, never dedups. For `links` / `contact_methods` / `identifiers` the re-point bumps the survivor's `updated_at` via that table's touch trigger (#327, one bump per moved row); the trigger-less `field_confidence` / `import_provenance` appear in no detail payload, so their moves need no touch (the manual outbox emit that once covered them went with the outbox, #651). See "Ancillary parent touch" below. Since #467 all three sites re-home the **collision rows only**: a loser assignment with no winner-side twin is re-pointed (`UPDATE ... SET role_id` / `SET person_id`), keeps its id, and so keeps its ancillary without any migration at all. Org merge used to be the subtle one — it re-created every loser assignment on the winner role under a new id before deleting, making the re-home target that new id — which is precisely the behaviour #467 retired; both of its conflict passes now fold through `merge_role_into`. Each deleted collision row is also tombstoned with `merged_into` naming its survivor (`src.core.merge_signals`), so a reader anchored to the deleted id gets `410` + `merged_into` rather than a bare `404` (#607).

**Guard:** the daily `power-map-ancillary-orphans.timer` (`scripts/audit_ancillary_orphans.py`, exit 3 on any orphan) counts these as `role_assignment.*` — see the #609 backstop below. **Existing-orphan cleanup:** `scripts/cleanup_role_assignment_ancillary_orphans.py` covers `links` / `contact_methods` / `field_confidence` / `identifiers` / `import_provenance` (`ORPHAN_TABLES`; `action='error'` rows are not orphans), and the audit names it only for those keys — merges leave no assignment tombstone, so recovery is heuristic per dead id (PDC filer→person→current seat; `first.last@` email→unique person→current seat; redundant-link purge; everything else reported for manual triage). Dry-run by default; `--execute` is supervised.

**Role-level ancillary (#326).** A role *definition* carries the same hazard for its own `links` / `contact_methods` (`entity_type='role'`, no FK — `role` is excluded from `field_confidence`/`import_provenance`), made routine by the admin contacts/links editors, and since #808 for its role-typed `identifiers` (`role_cannabis_observer`, scoped through `entity_identifier_types`; deduped on `(entity_identifier_type_id, value)`). `src.core.ancillary_migrate` mirrors the assignment machinery via a shared `_migrate_specs`: `rehome_role_ancillary` (merge: re-point + dedup onto the surviving role — the survivor's `updated_at` bump comes from the `links`/`contact_methods`/`identifiers` touch triggers, #327, so no manual touch; an un-re-homed role identifier would make #630's `trg_roles_identifiers` refuse the loser's delete) is called by all three role-deleting paths (`roles.py` hard-delete uses `delete_entity_ancillary` instead — a hard delete removes the rows, below; `orgs_roles.py::role_merge` and both `orgs_merge.py` role-pair deletes re-home). The same daily guard counts role orphans too, namespaced `role.*` in the breakdown. No dedicated cleanup script — the write paths are all covered, so a role orphan is an anomaly for manual triage.

## Hard delete — no survivor, so the rows go (#605)

An admin hard delete (people, orgs, jurisdictions, roles, role-assignments) has nothing to re-home onto. Each route calls `delete_entity_ancillary(db, entity_type, entity_id)` inside its delete transaction, ahead of the entity row: `links`, `contact_methods`, `identifiers` (scoped through `entity_identifier_types`), `field_confidence`, `import_provenance`, `entity_addresses` (and each `addresses` row no other link or event place still uses), `curation_overlay` (an assignment spelled `assignment`), `classification_suggestions` (#877), the entity's own `entity_events`, and the citations on the entity, its events and — for a person — its names. A type a table's CHECK excludes matches no row, so the helper needs no per-type matrix. Left behind, an identifier names a deleted id, and `resolve_entity` rejects the producer's next observation of it as `<type>_archived` (#481) — an unarchive that cannot happen — instead of minting a new entity.

**Backstop (#609):** a script or raw `DELETE` bypasses the helper, so `count_orphaned_polymorphic_rows` counts every table × each type its CHECK admits, keyed `<type>.<table>`, plus another entity's event still linking the id (`<type>.entity_events_linked`, #611); identifiers key on their type's `entity_type`, so a cross-type row (#617) counts too — no longer writable since `trg_identifiers_entity` (#622), and since #630 a raw delete of its entity is refused too, so new identifier orphans need a disabled trigger. `import_provenance` rows with `action='error'` carry a placeholder id no entity ever had, and are skipped. The daily audit reports them beside `citation.*`; `tests/core/test_ancillary_migrate_orphans.py` seeds through the #605 ratchet's `tests/polymorphic_seeders.py`, so a newly seeded table or type fails until it is counted.

**Outlives the entity on purpose:** `deleted_entities` (the tombstone), and each `producer_crosswalk` anchor naming it, resolved `deleted_no_successor` with `pm_id` NULL (#910): out of the applier's scope, so it neither reads `stale` nor lets the producer re-create the row.

**Inbound links refuse the delete (#608).** Another entity's event whose `linked_entity_id` names this one — archived included, since unarchiving would restore the link — is that entity's data, not this one's to drop, and its type may require the link. `inbound_link_conflict()` (`src/api/admin/entity_lookup.py`) runs first in the person and org delete transactions: it locks the entity row `FOR UPDATE`, then returns a reason naming each linking entity and event type, escaped for the warning flash that shows it (#1076); the curator archives and deletes those events first. The entity's own events, a self-link included, are not inbound. The referencing half is `trg_entity_events_linked_entity`: a new or changed link takes `FOR KEY SHARE` on the linked row and raises `foreign_key_violation` when it is missing — a real FK's behaviour, which the polymorphic column cannot have — so a link committing mid-delete is seen, not stranded. An unchanged link is not rechecked. Merge does not go through this check: it re-points onto the survivor instead (#611). The referenced half (#615) is `trg_people_inbound_event_links` / `trg_organizations_inbound_event_links`: a `DELETE` of a person or org that another entity's event still links to raises `foreign_key_violation`, the trigger named as its constraint — the backstop for scripts and any future route. Its rule is `inbound_link_conflict`'s (archived links block, own events do not); the named refusal still runs first, being the friendlier message.

**Identifiers restrict the delete (#630).** The identifier half of the same pair: `trg_identifiers_entity` (#622) refuses a write naming a missing entity, and `trg_people_identifiers` / `trg_organizations_identifiers` / `trg_roles_identifiers` (#808) / `trg_role_assignments_identifiers` / `trg_jurisdictions_identifiers` (shared `refuse_delete_while_identified(type)`) refuse a `DELETE` while an identifier still names the row through its type's `entity_type`, raising `foreign_key_violation` with the trigger as constraint. Restrict, not cascade: every path drops (`delete_entity_ancillary`) or re-homes (merges, `rehome_conflicting_assignment_ancillary` / `rehome_role_ancillary`) first, and one that forgets fails loudly instead of losing identifiers. `delete_entity_ancillary` locks the entity row `FOR UPDATE` first, so an identifier written mid-delete commits before its reads and goes with the rest; no admin delete reaches the trigger, and no route maps it to a 409.

**Guards:** `tests/api/admin/test_hard_delete_inbound_links.py` (the 409, its race), `tests/core/test_schema_event_linked_entity.py` and `tests/core/test_schema_entity_inbound_links.py` (the two triggers), `tests/core/test_schema_entity_identifiers.py` (#630); `tests/api/admin/test_hard_delete_ancillary.py` drives every route with a row in every polymorphic table and fails when a new `entity_id` table appears with neither a seeder nor a reason to survive; `test_hard_delete_sweep.py` fails an admin module (merge modules aside) with more entity `DELETE`s than helper calls. The helper raises `ValueError` on a type outside `HARD_DELETABLE_TYPES`.

---

## Replacing a one-holder identifier (#848)

An `additional_identifiers` item may carry `replaces`: the value the producer expects
to remove. The entity's `replaces` value goes and `identifier_value` is held instead,
inside the observation's one transaction, so the entity is never left without a link.
It serves one case: the site record a value names was deleted for good, and its
replacement has a new ULID (CannObserv/cli#1341). Without `replaces`, a second value
still answers `identifier_conflict`.

| The entity holds, of that type | Result |
|---|---|
| the old value | Old removed, new held. Reads as an attach (`auto-attached`). |
| the new value, not the old | Nothing written: a re-sent replace is a no-op. |
| both (a merge moves every identifier onto the survivor) | Old removed. |
| neither | `rejected`, `replaces_not_held: '<slug>'`. |
| the old value, while another entity holds the new one | `rejected`, `identifier_taken: '<slug>' held by [archived ]'<id>'` (#812). The old value stays. |

- **The six one-holder types only**, the set `uq_identifiers_cannabis_observer` covers
  (`UNIQUE_IDENTIFIER_TYPE_IDS`): the four `*_cannabis_observer` types and, since #879,
  `person_co_operator` / `org_co_operator`. Any other type answers `replaces_unsupported: '<slug>'`:
  it repeats across entities, is dataset-owned (#710) or is history. The item model is
  shared with jurisdiction observations, which have no such type, so a `replaces` there
  never applies: `replaces_unsupported` for a jurisdiction type, or the item's own type
  error first (unknown, internal, another entity's type).
- **`replaces` equal to `identifier_value`** answers `invalid`.
- **For `pm_*`-addressed observations, one replace per type per request.** That shape
  re-sends cleanly. A chain in one request (`A→B`, then `B→C`) applies once and is
  rejected when re-sent. Addressing the observation *by* a `*_cannabis_observer` value
  stays unsafe, as for any attach (`docs/IDENTIFIERS.md` § Identifier types): an
  unknown value creates an entity before the replace is judged.
- **The guard is the expected value, not provenance.** `identifiers` has no
  `source_key_id`, so nothing ties a row to the key that wrote it. Naming the old
  value stops a producer acting on a stale picture; it does not authorize. Neither
  step trusts the first read (`_swap_identifier`): the delete's own row count says
  whether the old value was still there, and the new value is read again before the
  insert. So two replaces racing on one entity cannot both add a value: the loser gets
  `replaces_not_held`, or a no-op if both asked for the same swap.
- **A replace racing a merge of the same entity can deadlock.** Postgres aborts one
  side, which answers 500 and changes nothing; re-send it. The replace locks the
  identifier row and then the parent (the touch trigger), as the admin panel's edit and
  delete do. A merge locks the parent first. No order suits both, and no route maps
  the abort to a rejection.
- **Order.** The `identifier_taken` check runs before the removal, as for an attach,
  and a lost race on the index rolls the whole observation back, the removal included.
  The #710 lock check runs too, but none of the six types is dataset-owned.
- **Archived entities** are refused by resolution before any identifier is read:
  `pm_id_not_found` for a `pm_*`-addressed one. An assignment matched to a retracted
  twin withholds the item and names `additional_identifiers` in `unapplied` (#391).
- **No per-item result and no audit row.** The response's disposition is the entity's.
  Two things record a replace. Each route writes one INFO line after its transaction
  commits: `identifier replaced: <type> <id> <slug> '<old>' -> '<new>'`. And
  `api_request_log` keeps the key and both bodies for 90 days, but it is best-effort:
  it sheds writes under load (`docs/CONVENTIONS.md` § API request log). The admin
  panel's edit and delete record nothing.
- **A server before v0.75.0 ignores `replaces`** and treats the item as a plain attach:
  `identifier_conflict` when the entity holds another value, and a silent attach of the
  new value when it holds none, where v0.75.0 answers `replaces_not_held`.

---

## Ancillary parent touch — DB touch triggers (#327)


**The bump that marks a parent changed by a polymorphic ancillary row belongs in a DB touch-cascade trigger, not in application code** — so *every* write path (admin CRUD, public observation, merge re-homing, a direct INSERT from a script) moves the parent's `updated_at`, and with it its detail ETag (#392), uniformly. An admin edit must change the ETag exactly like one made via the public API. The line is by ancillary kind:

- **User-facing state → trigger (single source, no manual touch anywhere):** `entity_addresses` (`trg_touch_entity_on_address_change`), `contact_methods` (`trg_touch_entity_on_contact_change`, #327), `links` (`trg_touch_entity_on_link_change`, #327), `identifiers` (`trg_touch_entity_on_identifier_change`), `person_names` / `org_acronyms` / affiliations / jurisdiction relationships. Each is polymorphic and dispatches on `entity_type` to bump the parent's `updated_at`, the input to its detail ETag (`make_etag`). The contact/link triggers cover all five entity types; the identifier trigger covers `organization`/`person`/`jurisdiction`/`role_assignment` (the last added in #327). Triggers fire **per row** — a bulk op over N rows bumps the parent N times (harmless: `NOW()` is fixed per transaction; matches how `entity_addresses` always behaved).
- **Ingestion telemetry → deliberately trigger-less:** `field_confidence` and `import_provenance` are written per-observation by `src/core/ingestion/pipeline.py`, so a trigger would bump the parent on every audit/confidence row. They stay trigger-less, and since neither appears in a detail payload, no path — a merge/cleanup re-home included — touches the parent for them (#651 retired the manual emit that once did).

**Consequences to preserve:**

- **Never** touch the parent for `contact_methods`/`links`/`identifiers` from application code — the trigger already did. This is why #327 *removed* the old manual emits in `observation.py` (`write_contact_methods`/`write_links`) and `rehome_role_ancillary` (both its tables are triggered), and narrowed the merge `rehome_*` emits to the trigger-less tables, which #651 then dropped. The admin shared factories (`_contacts_shared`/`_links_shared`/`_identifiers_shared`) do raw INSERT/UPDATE/DELETE and rely on the trigger — no app-layer touch.
- History note: `contact_methods`/`links` shipped **without** a trigger and every write path emitted manually (public + merge) while admin CRUD emitted nothing (#324/#326 accommodated the absence rather than choosing it). #327 added the triggers to converge them onto the `entity_addresses` model and deleted the now-redundant manual emits.
