# power-map — Lookup Tables & Classification

How a seeded lookup table takes a new row without refusing a deploy, and how an
organization's kind and a role's type are suggested and decided. Table
conventions are in [SCHEMA.md](SCHEMA.md); which slugs `role_types` accepts is in
[SCHEMA_INDEXES.md](SCHEMA_INDEXES.md) § Role-type vocabulary.

---

## Seeded lookups — slug reconciliation (#458)

Every seeded lookup pairs a ULID `id` PK with a UNIQUE `slug`
(`entity_identifier_types`, `link_types`, `entity_event_types`, `role_types`,
`jurisdiction_types`, `jurisdiction_relationship_types`,
`role_assignment_relationship_types`,
`organization_jurisdiction_affiliation_types`, `org_kinds`). The seed blocks conflict on the
PK, so a row an operator minted through admin Settings — same slug, *fresh*
ULID — collides on the slug instead: `ON CONFLICT (id)` never fires and the
INSERT raises `unique_violation`. The trigger is ordinary, not exotic: a
consumer is blocked on a type existing, someone unblocks them through the UI,
and the release that seeds it properly lands weeks later.

The abort **refuses the deploy**, whose `migrate` hook applies the schema before
the switch: nothing ships until someone repairs the row, on a release CI called
green, from state that exists only in production.

So each of those seeds runs in three statements, and adding a row to one means
adding it to the staging INSERT only:

```sql
DROP TABLE IF EXISTS pg_temp._seed_link_types;
CREATE TEMP TABLE _seed_link_types (LIKE link_types INCLUDING ALL);
INSERT INTO _seed_link_types (...) VALUES (...);         -- the seed rows, once
SELECT reconcile_seeded_slugs('link_types', '_seed_link_types');
INSERT INTO link_types (...) SELECT ... FROM _seed_link_types
ON CONFLICT (id) DO UPDATE SET ...;
DROP TABLE _seed_link_types;
```

`reconcile_seeded_slugs(p_target, p_seed)` clears the way per colliding slug:

- **seeded id free** → re-id the operator's row onto it, re-pointing FK children
  (discovered from `pg_constraint`, so a new child table is covered for free)
  in the *same statement* — FK checks on a plain NO ACTION reference fire at end
  of statement, so both halves land before they are checked; as two statements
  either half violates the FK. Deleting the row instead would take the
  identifier values hanging off it. The row's **`id` changes**, which is the
  point (it converges on the seeded ULID) but is also the one externally visible
  effect: `GET /api/v1/link-types` and `/role-types` return that id, and admin
  detail URLs embed it, so a consumer holding the old one must re-resolve by
  slug. No stale-304 risk — both catalogs validate with `catalog_validator`,
  which hashes the rows including `id`.
- **seeded id taken** → the release is *renaming* a slug onto one an operator
  already holds. The re-id has nowhere to land, so the occupant keeps its id,
  its children and its payload, and only its slug moves aside to
  `<slug>_superseded_<id>` (WARNING). An operator merges the two afterwards; the
  apply does not abort.

`ON CONFLICT (slug)` is not the fix — it drops the seeded ULID as the stable
anchor `schema.sql` and the tests reference, and it swaps the failure for the
mirror one (a seeded slug rename then collides on the PK). Blocking reserved
slugs in the admin form is not either: the collision is with slugs that are not
reserved *yet*.

Re-pointing a child row fires that table's touch trigger (#327), so a
reconciliation bumps the affected parents' `updated_at` — expected, and
confined to the deploy that reconciles. It also fires any guard trigger on the
child: `trg_identifiers_entity` (#622) treats the re-id as no reference change,
since the entity type stays, so an orphaned identifier rides along rather than
aborting the apply. A new guard on a child table needs the same exemption.
The referenced-side identifier guard (#630) fires only on an entity `DELETE`,
which reconciliation never issues, so it needs none.
The `RAISE WARNING` for a parked slug goes to the Postgres log, which
`apply-schema.sh` does not echo; the parked row is visible in admin Settings
under its `_superseded_` slug.

Guards: `tests/core/test_schema_seed_reconciliation.py` (live-PG, both
outcomes, child data survival) and `test_schema_seed_reconciliation_sweep.py`
(structural — a slug-keyed lookup may not be seeded by a bare
`INSERT … VALUES`).

---

## Org kinds and classification suggestions (#877)

What an organization *is*, decided by an operator from sources that only suggest. Design: `docs/plans/2026-11-24-org-kind-suggestions-design.md`.

- `org_kinds` — 11 seeded kinds (slug-keyed, #458 reconciliation). One kind per org; when kinds overlap the most specific wins. `description` is the Jev criterion text: changing one means re-scoring the gold set
- `organizations.org_kind_id` — the resolved kind, NULL = undecided. **Written only by `src.core.classification.record_decision`** (and `carry_kind_on_merge`); `tests/core/test_classification_write_sweep.py` refuses any other writer. No producer, applier or importer path sets it, so the curation overlay never applies
- `entity_identifier_types.implies_org_kind_id` — the rules source as reference data (seeded in `schema.sql`, so `src/core` stays WA-free); UBI and PDC registrations (lobbyist employer or campaign-finance committee filer) imply nothing; a rule change bumps `classification.RULES_VERSION`
- `classification_suggestions` — every source's answer (`rules` / `jev` / `manual`), append-only, polymorphic with no FK (`organization` → `org_kind`; `role` → `role_type`, #303). Latest non-ignored row per source is its answer. `manual_action` accept / set / dismiss decide; clear un-decides; an accept names its `accepted_source` (rules / jev), the provenance the panel reads. One live Jev row per entity, field and model (`uq_classification_suggestions_live_jev`; a re-ask sets `ignored_at` first). Rules rows are written only on change, so an absent rules row means "no rule". Merge keeps the survivor's decision (or takes the loser's) and drops the loser's derived rows; hard delete drops them all (`docs/ANCILLARY.md`). Never on the public API
- `classification_runs` (phase 2) — one row per drain that asked Jev or failed (origin `wake` / `tick` / `cli` / `timer` / `reask`; asked, answered, failed, tokens, a short error that never carries the key). The dashboard's AI-suggestions card reads it; an idle drain writes nothing, so it is never pruned
- **The drain** (`classification.drain`): rules for every active org, then Jev for active orgs with no live answer from the pinned `JEV_MODEL`, under `pg_try_advisory_lock` so one runs at a time. The in-process drainer (`src/core/classification_drainer.py`, started in the lifespan; `CLASSIFICATION_DRAINER=off` leaves it out, as the test suite does) **acquires its own pool connection**: like the request-log writer, a documented exception to `Depends(get_db)`, because it is not a route. Every `src/` path that inserts an organization calls `wake()` (swept by `tests/core/test_classification_drainer.py`)
- **Role types** (#303 step 3, `src/core/role_classification.py`; the shared machinery is `classification_store.py`, a `FieldSpec` per field). `roles.role_type_id` keeps its other writers (producers, the structural edit); the one path from a suggestion to it is `record_role_decision`: `org_*` types only, never over a type it didn't set, never on a seat. `tests/core/test_role_classification_write_sweep.py` refuses another module that reads the store and writes the column. Eligible: an active, non-jurisdictional role, not in `producer_crosswalk`, whose org isn't a legislature or party by kind or by an identifier implying one. Rules (`RULES_VERSION`; `role-rules-3` follows the 2026-11-29 revision: one vocabulary for public and private orgs, `org_executive` folded into `org_officer`, `org_staff` added): the exact titles, never D2's ambiguous ones or a double title (#876: `double_role_parts` detects one; bulk accept leaves it as `double` and `role_split.py` splits it into one role per office, keeping the original's id). The drain runs roles after orgs under the same lock; Jev asks untyped eligible roles on an org whose kind is set or dismissed, behind `JEV_ROLE_SUGGESTIONS_ENABLED` plus the master flag. The structural edit records a type change as a manual `set` / `clear` (note `role page`); a role merge carries the decision (`carry_role_type_on_merge`). Bulk accept (`--field role_type`) and Type review take per-slug trust sets (`TRUSTED_RULES_ROLE_TYPES` by rules version, `TRUSTED_JEV_ROLE_TYPES` by model). Every role insert in `src/` calls `wake()` too
