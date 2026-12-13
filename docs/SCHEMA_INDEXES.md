# power-map — Unique Indexes & Search

The unique indexes that encode entity identity, the governed role-type vocabulary,
the seed-reconciliation rule for lookups with a UNIQUE natural key, and the
full-text search configuration. Table and column conventions live in
`docs/SCHEMA.md`; write semantics in `docs/OBSERVATIONS.md`.

---

## Unique Indexes (PostgreSQL 15+)


- Role uniqueness is **split by whether the role has a jurisdiction** (#261):
  - `uq_role_structural` — `roles(organization_id, role_type_id, jurisdiction_id, qualifier) NULLS NOT DISTINCT WHERE jurisdiction_id IS NOT NULL AND archived_at IS NULL` — the identity of a role with a jurisdiction is chamber + role type + district + position; `NULLS NOT DISTINCT` makes a NULL `qualifier` unique per district (one senator).
  - `uq_role_org_title` — `roles(organization_id, lower(title)) WHERE jurisdiction_id IS NULL AND archived_at IS NULL` — a role without a jurisdiction keeps title-based identity.
  - A role with a jurisdiction must name its role type: `chk_role_jurisdiction_needs_role_type` (`jurisdiction_id IS NULL OR role_type_id IS NOT NULL`).
- `uq_role_assignment_person_role_start` — `role_assignments(person_id, role_id, start_date) NULLS NOT DISTINCT WHERE archived_at IS NULL`
- All created inside `DO … EXCEPTION WHEN unique_violation` blocks so `apply_schema` is safe on DBs with existing duplicates (logs WARNING instead of raising)
- Schema tests for `uq_role_org_title` are guarded by a `require_uq_role_org_title` fixture that skips when the index is absent
- **Titles of roles with a jurisdiction are not identity, but are required (#497):** `title` is not part of such a role's identity (matching keys on the tuple) and is stored as supplied; a titleless create is rejected `title_required`, the same reason a plain role has always got. #267 had `resolve_role` synthesize a canonical title, prefer it over the observer's, and reject an unsynthesizable titleless role `role_title_unavailable`; the #490 design retracts all of that — the producer owns the title, PM's overrides live in the curation overlay, and `role_title_unavailable` no longer fires.
- **`role_types` catalog is publicly observable (#268):** `GET /api/v1/role-types` returns the classifier vocabulary (`id, slug, display_name, expects_jurisdiction, requires_qualifier`) so producers discover the `role_type` slugs instead of hardcoding them. `expects_jurisdiction` is an **advisory** hint that the office is normally attached with a jurisdiction — `resolve_role` does not enforce it. An unknown `role_type` slug is already rejected (`role_type_not_found`), so the endpoint's role is to prevent a *valid-but-wrong* slug (which would mint a duplicate role).
- **`requires_qualifier` is enforced (#273):** a per-position office (e.g. `state_representative` — House seats are Position 1/2) sets `requires_qualifier=TRUE`; `resolve_role` **rejects** a jurisdictional observation of it with a missing/blank `qualifier` (`qualifier_required`) rather than minting a positionless seat (the #267 spurious-mint). `state_senator` is `FALSE` (one per district — `NULLS NOT DISTINCT` keeps the NULL-qualifier senator unique). Unlike `expects_jurisdiction`, this is a hard guard, not a hint. **Defense in depth:** a DB trigger (`trg_role_requires_qualifier` → `enforce_role_requires_qualifier()`) enforces the same rule at the data layer, so admin/direct-`INSERT` paths that bypass `resolve_role` also can't mint one (raises `check_violation`). Can't be a `CHECK` — it references `role_types`.

**Bootstrap sequence for a dirty DB:** (1) merge each duplicate role pair through the admin role merge, which re-homes assignments and ancillary, then archive the redundant row of any duplicate `(person, role, start_date)` assignment still left (the index skips archived rows), (2) re-run `apply_schema` (or restart the service) to create the indexes, (3) verify with `\d roles` / `\d role_assignments` in psql. (`deduplicate_roles.py` retired, #634.)

**Inline constraint additions need a companion DO block (#307 CR round 2).** `CREATE TABLE IF NOT EXISTS` no-ops on an existing table, so a `CHECK`/`CONSTRAINT` added inline to the CREATE reaches only fresh DBs — prod silently lacked `entity_events_event_year_check` and `chk_at_requires_year` for exactly this reason. Any inline constraint change must ship with an idempotent `DO $$ … $$` migration that ADDs the constraint when absent (guard on `pg_constraint` by `conrelid`/`conname`) and replaces it when the clause is stale, wrapped in `EXCEPTION WHEN check_violation` → `RAISE WARNING` so `apply_schema` survives dirty data. Verify against prod (`pg_get_constraintdef`), not just the test DB — the test DB's table may be young enough to have gotten the inline form. Reference: the `entity_events` reconciliation block in `schema.sql`; regression harness: `tests/core/test_schema_constraint_migrations.py` (drop constraint → `apply_schema` → assert restored).

**ADD-when-absent, not just replace-if-stale (#312).** A replace-if-stale guard (`IF EXISTS (constraint AND check_clause NOT LIKE '…') THEN DROP+re-add`, the #168 idiom) no-ops when the constraint is *entirely absent* — so it never heals a table that predates the constraint. A #312 prod-vs-test sweep caught five more in that state (`field_confidence_entity_type_check`, `import_provenance_entity_type_check`, and the three `import_batches_*_count_check`s): the entity_type pair had only the #168 replace-if-stale guard, the count checks had no reconciliation at all. Their #312 blocks ADD the current full shape when absent (guard on `pg_constraint` presence). Note the contrast: #176's unconditional `DROP CONSTRAINT IF EXISTS + ADD` heals absent *and* stale in one statement (that's why `contact_methods`/`entity_addresses` never drifted), but it hard-aborts `apply_schema` on a violating row — prefer the `EXCEPTION WHEN check_violation → RAISE WARNING` DO-block form on any constraint that could meet dirty data at deploy time.

**The drift class covers *modifiers*, not just presence (#315).** The same `IF NOT EXISTS` no-op masks an inline modifier added after the table shipped — an FK's `ON DELETE` action, a CHECK clause body — even when the constraint itself is present. Prod's `entity_events_event_place_address_id_fkey` sat at plain NO ACTION (`confdeltype='a'`) while the code's inline `REFERENCES addresses(id) ON DELETE SET NULL` never applied, so hard-deleting an address referenced by an event *errored* in prod but nulled the ref on fresh DBs. Reconciliation for this variant keys on the wrong *action*, not absence — `SELECT conname WHERE contype='f' AND confdeltype <> 'n'` then DROP+re-add with the intended action (idempotent: a correct FK is untouched). Because the constraint is present, an absence-only guard (and any presence-only diff) no-ops here — the drift is only visible by comparing the **full `pg_get_constraintdef`**. Reference: the `entity_events_event_place_address_id_fkey` block in `schema.sql`; harness: `tests/core/test_schema_constraint_migrations.py::test_apply_schema_repairs_fk_on_delete_action` (reproduces the wrong-action shape, not mere absence).

**Backfill-before-trigger (#392).** A reconciliation block that *backfills a
column* must appear **before** any `set_updated_at()` trigger on that table.
File order is execution order, and the trigger overwrites `NEW.updated_at` with
`NOW()` — so a backfill placed after it is silently clobbered on every row it
touches. Fresh-DB tests cannot catch this: on a fresh DB the backfill has no rows
to fix, so the ordering never matters and the guard passes. Moved here from
`docs/SCHEMA.md` (#518), which stated it in an index line.

**Continuous guard: prod-vs-reference parity audit (#315).** A companion DO block only heals prod on deploy *if someone wrote it* — the drift above was caught twice by manual CR sweeps, after it had already sat in prod. `scripts/audit_schema_constraint_parity.py` (daily `power-map-schema-parity.timer`, exit 3 on drift) snapshots every constraint's full `pg_get_constraintdef` on a reference DB (`PARITY_REFERENCE_URL`, default `TEST_DATABASE_URL`) and on prod, and fails when prod is missing or disagrees on any reference constraint — catching drift from *any* source (manual DDL, partial migration, a deploy whose `apply_schema` no-op'd a new inline constraint), FK actions included. Logic + the reference-fidelity caveat: `src/core/schema_parity.py`. Note why a fresh-DB-only unit guard can't replace it: most inline constraints (measured: 73) have **no** reconciliation block — they shipped correctly with their `CREATE TABLE` and never needed one — so "apply_schema must restore every dropped constraint" would flag all 73; the fresh DB structurally cannot tell "inline-only but fine" from "inline-only and drifted in prod." Only a comparison against real prod state can. The drop-reapply harness covers the *reconciled* subset; the parity audit covers everything else.

**The parity audit also covers functions & triggers (#331).** The same silent-drift window applies to the `CREATE OR REPLACE` function/trigger surface — the `touch_parent_*` functions + `trg_touch_entity_*` triggers that bump a parent's `updated_at`, hence its ETag (#327). They self-heal on the next `apply_schema` (every restart of `power-map`), but a partial apply or hand-applied hotfix can leave a stale body running undetected. So the audit snapshots functions (`pg_get_functiondef`, keyed on signature so overloads stay distinct; **extension-owned** and non-plain aggregate/window/procedure functions excluded via a `pg_depend deptype='e'` anti-join — `pg_trgm`/`vector`/`unaccent` install hundreds into `public` that aren't ours to guard) and triggers (`pg_get_triggerdef`, `NOT tgisinternal`, same extension anti-join) alongside constraints, with the per-kind report namespaced `constraint.*`/`function.*`/`trigger.*`. **PG-version caveat:** `pg_get_functiondef`/`pg_get_triggerdef` formatting can legitimately differ across PG majors, so those two kinds are **skipped on a reference-vs-target major mismatch** (loud WARNING) rather than misreported as body drift — keep `PARITY_REFERENCE_URL` on prod's major. Constraints are version-stable and always diff.

**And unique indexes (#816).** A unique index built in a warn-don't-abort `DO` block (`uq_role_org_title`, `uq_role_structural`, `uq_role_assignment_person_role_start`, `uq_identifiers_cannabis_observer`) skips itself on a duplicate so the restart never aborts (#398/#748); the journal WARNING was its only trace. The audit's fourth kind, `unique_index`, compares every standalone unique index's `pg_get_indexdef` plus `indisvalid` (an invalid one — a failed hand-run `CONCURRENTLY` build, which `IF NOT EXISTS` never rebuilds — is a mismatch). PKs and an index a PK/UNIQUE/EXCLUDE constraint owns are left to the constraint kind; the filter is on `contype`, since an FK's `conindid` points at the referenced table's index. Non-unique indexes are out of scope (a missing one costs speed, not correctness). Version-sensitive like functions/triggers. A new unique index needs a literal name in `schema.sql` (tests reject an unnamed `CREATE INDEX ON` or one built from an `EXECUTE` string), or its absence reads as a pending deploy.

### Seeded lookups — slug reconciliation (#458)

Every seeded lookup pairs a ULID `id` PK with a UNIQUE `slug`
(`entity_identifier_types`, `link_types`, `entity_event_types`, `role_types`,
`jurisdiction_types`, `jurisdiction_relationship_types`,
`role_assignment_relationship_types`,
`organization_jurisdiction_affiliation_types`). The seed blocks conflict on the
PK, so a row an operator minted through admin Settings — same slug, *fresh*
ULID — collides on the slug instead: `ON CONFLICT (id)` never fires and the
INSERT raises `unique_violation`. The trigger is ordinary, not exotic: a
consumer is blocked on a type existing, someone unblocks them through the UI,
and the release that seeds it properly lands weeks later.

The abort is not survivable. `apply-schema.sh` is `ExecStartPre=` on the API
unit, so a failed apply means the **service does not start** — mid-deploy, on a
release CI called green, from state that exists only in production.

So each of those seeds runs in three statements, and adding a row to one means
adding it to the staging INSERT only:

```sql
CREATE TEMP TABLE _seed_link_types (LIKE link_types INCLUDING DEFAULTS);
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

### Role-type vocabulary — governance (#266)

`role_types` is a **flat, global aggregation key** — its stated purpose is to let "all X across orgs/jurisdictions" aggregate without matching free-text titles. It is *not* a label for every distinct office. New slugs are gated by four rules so the catalog doesn't proliferate into a WA-flavored, domain-ambiguous grab-bag:

1. **Aggregation test — a slug exists only if you would query "all of them" across orgs/jurisdictions.** If the answer is no, it stays a free-text `roles.title` and gets no type. A one-off, non-recurring position doesn't earn a type until it recurs; a coarse *category* whose members you'd query together (`chamber_officer` covers a chamber's institutional officers — Secretary of the Senate, a future Chief Clerk) does earn one even at one row today, because the category — not the single title — is the aggregation. This is the primary guardrail against proliferation.
2. **Domain-prefix convention.** Every non-jurisdictional slug is prefixed by the org-kind it attaches to: `committee_`, `chamber_`, `legislature_`, `party_`, `org_` (#303: an organization's ownership, governance, management, membership and representation, for any org, public or private, without a more specific prefix — never on a legislature or party org, never on a jurisdictional seat). A seed sweep enforces the list. The prefix disambiguates a bare noun that means different things per domain (a `member` on a committee vs a party) and yields coarse rollups for free (`WHERE slug LIKE 'legislature_%'`) — so you rarely need a separate coarse type. The rule reaches **non-jurisdictional slugs only** — jurisdictional seat types are unprefixed by scope, not by exemption, so a new one (`state_representative_at_large`, #302) is unprefixed for the same reason its siblings are. `state_representative` and `state_senator` are *additionally* grandfathered against renaming: they predate the convention, and renaming a public-API-visible slug (`GET /api/v1/role-types`) is breaking and buys nothing.
3. **Concept in the type, jurisdiction label in the title.** Types stay jurisdiction-neutral; the jurisdiction-specific label is the producer's, carried by the free-text `title` (#497 retired PM's renderer, `src/core/role_title.py`). Don't mint `wa_speaker` — the type is the concept, the label is the title.
4. **Coarse where a long tail exists.** When distinct titles share a domain but few would ever be aggregated individually (the committee-staff tail: `Counsel`, `Research Analyst`, `Fiscal Coordinator`, …), use one coarse type (`legislature_staff`) + the specific free-text title, not a slug per title. Coarse types set `expects_jurisdiction=FALSE`; the specific office is not structurally recoverable (accepted tradeoff — e.g. `chamber_leader` aggregates "all chamber leaders" but not "all Speakers cross-state").

**Reserved, not seeded.** Obvious near-term peers of a seeded concept (`chamber_majority_leader`, `chamber_minority_leader`, `chamber_president_pro_tempore`, `chamber_speaker_pro_tempore`; `org_board_chair`) are documented here but **seeded only on first observation** — don't front-load the vocabulary ahead of data (rule 1).

**"On first observation" means a human seeds it, not the observation.** `role_types` has **no remote write path** — the seed `INSERT … ON CONFLICT` in `src/core/schema.sql` is the only writer in the codebase; the public endpoint is GET-only and the admin role-type control is a `<select>` over existing rows. `resolve_role` rejects an unknown slug outright (`role_type_not_found`), so an observation of an unseeded type does not create it — it bounces, silently, as a disposition rather than an error. Seed the row and deploy **before** a producer starts emitting it.

**At-large / block-voting multi-member seats (#302).** Where a chamber fills N *fungible, individually-undesignated* seats per district from one candidate pool (WA House 1889–1965, before Ch. 52 Laws of 1965 introduced Position 1 / Position 2), the seat is its own **`state_representative_at_large`** role type — `expects_jurisdiction=TRUE`, `requires_qualifier=FALSE`, `forbids_qualifier=TRUE`. Seeded ahead of the data (against rule 1's default) precisely because of the paragraph above: usa-wa's pre-1965 records are imminent and every one of them would otherwise be rejected. Three rules follow:

- **Multiplicity is assignments, not rows.** One at-large role per (chamber, district) with `qualifier` NULL, and N **concurrent `role_assignments`** on it. Fungible means un-individuated: the seat is not the identity, the membership is. `uq_role_assignment_person_role_start` keys on `(person_id, role_id, start_date)` and no overlap constraint exists, so concurrent occupancy is already legal. That holds for every type: a single seat's two concurrent holders are reported by the seat-occupancy audit (`role_types.occupancy='single'`, #506), never refused. Never mint `Position 1`/`Position 2` (or an "at-large seat k of N" qualifier) for an at-large era — both fabricate a designation that legally did not exist and force an arbitrary person→seat pick.
- **The NULL qualifier is unambiguous by construction.** "At-large, no position ever existed" cannot be confused with "positioned seat, position unknown" because `requires_qualifier=TRUE` + `trg_role_requires_qualifier` make a NULL-qualifier `state_representative` unrepresentable on every path (#273). The data-gap shape does not exist to collide with.
- **`forbids_qualifier` is the symmetric guard, and it is load-bearing.** `requires_qualifier=FALSE` only *permits* a NULL qualifier — on its own it does not forbid a value, so a producer's stray `qualifier` would mint a **second** role for the district titled `"… (At-Large), LD-N, Position 1"`: the same silent spurious-seat failure #267/#273 close from the other direction. `forbids_qualifier=TRUE` rejects it as `qualifier_forbidden` in `resolve_role`, with `trg_role_forbids_qualifier` backstopping admin and direct-INSERT paths. The two flags are mutually exclusive (`chk_role_type_qualifier_policy`); both FALSE means the qualifier is optional (`state_senator`). Blank/whitespace is absence on both paths and normalizes to NULL.
- **Eras coexist on one district row via the roles' own lifespan.** At-large role `abolished_on` = the designation cutover; the positioned roles' `established_on` = the same date. `uq_role_structural` has no temporal predicate, but it keys on `role_type_id`, so the at-large role's NULL qualifier only has to be unique *within its own type* — all three roles (at-large, Position 1, Position 2) coexist on a single `jurisdictions` row without colliding.

**Accepted cost: district identity is conflated across redistricting.** usa-wa attaches pre-1965 tenures to the **current** `usa-wa-ld-N` rows, so 1901's LD-5 and today's LD-5 are one row — even though the 1965 redistricting that created Positions also redrew the map. This is a deliberate call, not an oversight: jurisdictions carry no geometry (they are identity + name + type + validity window + graph edges), so no boundary fidelity is lost — what is lost is the ability to say *which* LD-5 a historical role belonged to. Nothing enforces this either way; a consumer inferring district continuity from a shared `jurisdiction_id` will be wrong for pre-1965 rows. #448 tracks per-era jurisdiction rows if that ever needs to be recovered.

Seat **cardinality** ("this office has N indistinct seats") is not a property of the type: N varies by district and era, and by era on one role (LD-19 seated five in 1889–90, then one), so a `roles.seat_count` column could not hold it either. It lives in `role_capacity_periods` (#671), a role's `max_holders` per period, landed from usa-wa's `role_periods` and read only by the seat-occupancy audit → `docs/SCHEMA.md` §"Core rules".

**Current catalog (post-#266, post-#302, post-#303, post-#883, post-#1011):** `state_representative`, `state_senator`, `state_representative_at_large`, `state_representative_elect`, `state_senator_elect` (jurisdictional seats; the `_elect` pair is a member-elect's seat, flags mirroring its seat's — unprefixed by rule 2's scope; the first two also grandfathered against rename); `chamber_leader`, `chamber_officer` (coarse); `committee_chair`, `committee_vice_chair`, `committee_ranking_member`, `committee_assistant_ranking_member`, `committee_member`, and an `_elect` twin of each of the four officers (#1011: a caucus's projected officer, flags mirroring the officer's); `legislature_staff` (coarse); `party_member` (coarse); `org_owner`, `org_founder`, `org_officer`, `org_board_member`, `org_lobbyist`, `org_member`, `org_staff` (coarse, #303 — the org's own label, CEO / President / Executive Director, stays in the title). The pre-#266 coarse `member` was split into `committee_member` + `party_member` and dropped; `org_executive` was folded into `org_officer` (2026-11-29). A producer's slug that breaks these rules is translated in the mapping, never seeded: usa-wa's `president_of_the_senate` lands as `chamber_leader`, beside the Speaker (#974, `stg_usa_wa__roles`).

### Entity search — last-token prefix FTS (#316)

Every `search_tsv @@ …` predicate (orgs, people, roles, role-assignments — both the public `search` endpoints and the admin list `*_queries.py` filters) goes through **`pm_prefix_tsquery(cfg, q)`**, never bare `plainto_tsquery`. It is the single source of truth for query-side FTS: it reuses `plainto_tsquery` for normalization (unaccent, punctuation split, stopwords) and appends `:*` to the last lexeme so the trailing token matches as a **prefix** — `"Ollie Gar"` matches `"Ollie Garrett"`, and single-token queries prefix too (`"Ja"` → `"Jane …"`). Prefix-only, not infix. It is `IMMUTABLE STRICT` (NULL in → NULL out, so nullable-`q` call sites like orgs-by-jurisdiction keep working) and injection-safe (plainto strips all tsquery operators before the `::text` round-trip). Known limitation: a partial *hyphenated* final token doesn't prefix-match (the `<->`-linked compound is required exact) — see `docs/PUBLIC_API.md`. When adding a new searchable entity, use `pm_prefix_tsquery` for the `@@` predicate; do not re-inline `plainto_tsquery`. Jurisdictions are the deliberate exception (ILIKE on name/slug, no `search_tsv`).

### `pg_trgm` extension

Enabled via `CREATE EXTENSION IF NOT EXISTS pg_trgm` in `apply_schema`. Required for org duplicate detection (`similarity()` function). Re-run `apply_schema` (or restart) to install on existing databases. Gracefully degrades to `org_dup_count = 0` if not installed.
