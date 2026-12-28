# Runbook — the desired state: pull it, build it (#496, #497)

Moved out of `docs/RUNBOOKS.md` for its token budget (the #444 rule: a section
that grows a doc past 10k moves whole, it is not shortened). The #490 PM-side
chain's first two steps: the puller (#496) and the mapping project's build. The
third, the diff-applier's dry run / execute, is in
[RUNBOOK_DIFF_APPLIER.md](RUNBOOK_DIFF_APPLIER.md). `docs/COMMANDS.md` §
Scheduled timers names the two nightly units: the 09:00 pull and the 09:30
build-and-apply.

---

## Pull usa-wa dataset snapshots (idempotent, #496)


`scripts/pull_datasets.py` is step 1 of the #490 PM-side pipeline: catalog →
verified, verbatim, versioned local snapshots.

```bash
uv run "${env_args[@]}" python -m scripts.pull_datasets                     # every pinned dataset
uv run "${env_args[@]}" python -m scripts.pull_datasets --dataset persons   # one of them
```

**Auth is an exe.dev VM bearer token in `USA_WA_TOKEN`** (header
`X-Exedev-Authorization`), minted with
`ssh exe.dev ssh-key generate-api-key --vm=usa-wa`. usa-wa's `/datasets` surface
sits behind a **private** proxy, and this is the failure worth knowing: an
absent or wrong token does not produce a 401. The proxy answers 307 with an HTML
login page, so a client that follows redirects and checks only for a 2xx parses
that page as a catalog and reports an empty one. The puller therefore does not
follow redirects, asserts the content type, and names every auth-shaped outcome
as authentication — and the script refuses to start with no token at all.

- **The subscription is the pins (#536).** Each `usa_wa` source in
  `src/core/ingestion/mapping/models/sources.yml` carries `meta.schema_major` and
  `meta.contract_hash` — the contract its model was written against — and those
  sources are the whole subscription, so the nightly takes no flags. `--dataset`
  only narrows it; an unpinned name exits 2. A version whose `contract_hash`
  differs from its pin is refused, not landed; the major only words the refusal
  (moved: the models need a change; same: review, then re-pin). The INCOMPATIBLE
  line names the published schema and contract hash — both values a re-pin
  needs. Re-pinning is a diff to that file, reviewed with the model change it
  implies. Majors are per
  dataset and never compared across datasets (usa-wa#385).
- **Hash-skip.** A version already in the store is not re-fetched; a night with
  nothing new upstream costs one catalog request.
- **Landing is atomic.** Files are verified into a staging directory and moved
  into place, so a version directory exists only when the snapshot in it is
  complete. Presence means completeness. Verification is the length the catalog
  states, then its digest — a truncated transfer says so in bytes rather than as
  two unequal hashes.
- **A snapshot lands without `datapackage.json` only on a 404**, the publisher
  stating there is none (logged at WARNING). Any other failure fetching it — a
  500 that outlasts the retry, an expired token — fails the dataset instead,
  because hash-skip would otherwise make a one-second blip a permanently
  schema-less snapshot for the life of that version.
- **A transient failure is waited out (#833).** Every request (the catalog and
  each file) retries a connect or DNS failure, a timeout, a 5xx or a 429 on one
  645 s budget for the whole run, then fails in that run; a 401/403, a 404 or
  the login page answers at once. A run that recovered logs one WARNING
  (`GET … succeeded after N attempts`). The unit's `TimeoutStartSec=1260` ends
  the worst case before desired-state can fire at 09:30
  ([ALERTING.md § Transient failures](ALERTING.md#transient-failures-833)).
- **Each version carries `snapshot.json`** — name, version, schema version,
  digest, contract hash, row count, `generated_at`. That is what lets a consumer verify a
  snapshot without a second catalog fetch that may answer with a newer version
  by then.
- **Pruning spares the version just landed**, whatever `--keep` says.
- **The catalog carries the publisher's heartbeat (#551, usa-wa#386).**
  `checked_at` says the publisher completed a run — it advances every night
  whether or not anything minted — and `stale_after` is the deadline for the
  next one (the 08:00 run plus 45 minutes of grace). Both are written verbatim
  to `pull.json` at the store root, which the build reads — beside `offered`,
  the version the catalog names for every dataset, landed or not (#535). A fresh `checked_at`
  covers the **publisher**, not everything upstream of it: a failed source
  harvest and a registrar conflict both leave it fresh. A catalog published
  before usa-wa#386 carries neither, and absent is never late.
- **Exit 1** on a failed verification, a contract its pin refuses, a subscribed
  dataset the catalog does not carry, or a pull past `stale_after`. The last two
  matter for the same reason: a renamed dataset that pulls nothing, and a
  producer behind its clock, are both indistinguishable from a quiet night —
  every dataset reads `unchanged` and the run is otherwise green.

Writes only into `data/usa_wa_snapshots/` (gitignored) — never the database, so
there is no `--execute` gate here. The gated step is the applier (#499).

---

## Build the desired state (mapping project, #497)


The dbt-duckdb project at `src/core/ingestion/mapping/` turns usa-wa's snapshots
into PM-shaped **desired-state** tables — the diffable artifact the applier
(#499) reads. It is the only place usa-wa's ontology lives in PM
(`tests/test_src_core_wa_free.py` keeps the rest of `src/core` free of it).

Three steps, each file-to-file except the export:

```bash
uv run "${env_args[@]}" python -m scripts.pull_datasets                       # 1. snapshots (#496)
uv run --group mapping "${env_args[@]}" python -m scripts.export_pm_tables    # 2. PM's tables (scripts/export_pm_tables.py TABLES) → _pm/*.parquet (read-only; DSN echoed)
uv run --group mapping "${env_args[@]}" python -m scripts.build_desired_state # 3. dbt build → data/desired_state/*.parquet
```

- **A model rewritten for a new contract re-pins it in the same diff.** Each
  `usa_wa` source in `models/sources.yml` carries the `schema_major` and
  `contract_hash` its model reads (#536), and step 1 lands nothing else — see
  § Pull usa-wa dataset snapshots above. That gate covers
  **landing**; step 3 resolves each source to the newest version the store
  holds, which between a re-pin's deploy and the next successful pull is still
  the old-contract one. So the build checks it (#553): a held contract that is
  not its pin **fails step 3** by name — the dataset, the version, and both
  contracts — and `power-map-desired-state.service` stops the chain there, so
  the applier never sees a desired state built from the wrong shape. The held
  contract is read from `snapshot.json`, falling back to that version's
  `datapackage.json`, which is where the four sources landed before #536 carry
  it. A version stating one **nowhere** is pre-usa-wa#385: it warns and does not
  refuse, since nothing can be compared and no re-mint is worth blocking every
  build on. Pull after deploying a re-pin, before building — now a check, not
  only a habit. The check is `build_desired_state.py`'s, not `run_dbt`'s: every
  fixture build goes through `run_dbt` against a store that states no contract,
  so a hand-run of it builds unchecked.
- **Models never open a database.** PM's tables — the crosswalk, the overlay,
  the role-type vocabulary and (#592) `organizations.active` — cross the seam as Parquet
  (step 2), so `dbt build` is hermetic and its tests run in the unit tier on
  fixtures. Neither step 2 nor 3 carries `--execute`: nothing writes a database.
- **`manifest.yml` is the contract #499 reads** — per table: key, retraction
  policy (`none` / `report` / `archive`), owned columns, and for events the
  owned types. `desired_entity_events` owns `dissolved`;
  `desired_organization_lineage` owns the three org links (#592); the other org
  events in PM have no producer column and are never diffed.
- **Output types are declared, never inferred (#569).** Each table's `types`
  in `manifest.yml` names every exported column's duckdb type. duckdb types a
  bare `NULL` `INTEGER` whatever the rows, and a source read without
  `all_varchar` by its data; the applier reads either by name and never
  notices. `test_output_types.py` holds the build to the manifest from an
  empty store and a populated one. A new or changed mart column updates `types`.
- **Persons:** identity plus one legal name; pronouns, notes and every non-legal
  name stay PM's. **Person identifiers (#710):** each WA Legislature key in
  usa-wa's `person_crosswalk` (`usa_wa_legislature_roster` →
  `person_wa_legislature_roster`, `wa_legislature_member_id` →
  `person_wa_legislature_member_id`), presence only (`retraction: none`, no
  owned column), on the key's own person while in scope, else its tombstone's
  survivor. `exclusive: true`: a key another PM row holds, or that a second
  desired row claims, is a `conflict`, never a second holder. Locked
  (`DATASET_OWNED_IDENTIFIER_TYPES`): on an anchored person admin add, edit and
  delete and the observation API refuse them, so they come only from usa-wa. **Organizations:** identity, legal name
  (`coalesce(long_name, name)` — no dba), acronym, a row-scoped parent claim
  (House/Senate/Joint/chambers only), and `dissolved` from `last_biennium`
  (year = first year + 1; none at the dataset's newest biennium). usa-wa's
  `active` is taken **at create and never after** (#1099): the INSERT writes it (a
  null as `TRUE`, PM's default) and the create's `diff.jsonl` entry shows it. From
  then on PM keeps `organizations.active` (#592): no update, no overlay pin, and an
  org bound to a row PM already holds keeps PM's flag. The warn
  test `org_active_divergence` names the anchored orgs with no `last_biennium`
  (Joint/Other, parties, chambers) where usa-wa's flag differs — a curator acts
  through `set_org_active`. Committees are left to `dissolved`, so a biennium
  rollover's all-inactive night raises nothing. The export carries PM's flag
  (`_pm/organizations.parquet`) for it.
  **Before an execute that creates orgs, read `active` on each org create in
  `diff.jsonl`.** At a biennium rollover (next: 2027-01-01) usa-wa marks every
  committee inactive until the new roster attests it, so a live committee created
  then stays inactive, and the warn test skips it once it has a `last_biennium`.
  Wait for the roster, or correct it after with the org's admin active toggle.
  Desired state built before #1099 deployed has no flag: an execute that creates an
  org from it ends `rolled_back`, nothing written. Rebuild first.
- **Org links (#592):** `org_lineage`'s `succeeded_by` / `merged_with` /
  `split_from`, one row per link whose **both** orgs are in scope; only the year
  is owned (PM keeps month and day). A link with an end that is a create,
  archived, a tombstone or unpublished is named by `unresolved_org_lineage` and
  lands the night after its create executes. No overlay: such a link is
  **locked** — admin and the observation API refuse it — so a correction goes
  upstream to usa-wa. An unknown slug halts the build.
- **Seat capacity and membership (#671):** `role_periods` lands one row per
  period under its role's PM id (`desired_role_capacity_periods`); a period whose
  role claims nothing is named by `unresolved_role_capacity_periods`, and a
  `max_holders` that is not a number halts the build, as does a period the
  table's CHECKs would refuse (`desired_role_capacity_periods_invalid`). `assignments`' 1.8.0
  `membership_type` lands per span (`desired_role_assignment_membership`),
  pinnable; an unknown value halts.
- **The overlay wins by presence.** An *active* `curation_overlay` row (a pin)
  overrides the mapped value even when its value is null (the row then drops
  out); an unpinned one is archived and applies nowhere. Its vocabulary —
  person `name`, organization `legal_name`, `acronym`, `parent_id`,
  `dissolved_year`, assignment `start_date`, `end_date`, `is_current`,
  `membership_type`, role `title` — is enforced per entity type by `overlay_field_unmapped`, so
  a row naming a field no model maps is warned by name and applied nowhere; a
  `dissolved_year` that is not an integer is named by `overlay_value_malformed`
  and the producer's year stands. Pins are written by the admin: an edit that
  moves a producer-owned value pins it (`docs/ADMIN_OVERLAY.md`). A pin reaches
  the desired state at the next export and build — the chain's steps 2 and 3 —
  so the export must run first after a deploy that changes its columns.
- **A blank published name warns, never halts** (usa-wa#364 had five, since
  fixed). Staging trims and nullifies; identity lands and no name is asserted,
  so PM's own legal name stands.
- **Every warning is a named no-claim, never a halt** — one bad row, producer's
  or curator's, costs only its own claim. `not_null_stg_usa_wa__persons_name_full`
  / `…organizations_name`: blank name, identity lands, no name asserted.
  `accepted_values_stg_usa_wa__organizations_org_type…`: an org_type the
  vocabulary has not met, no parent determined. `malformed_bienniums`: not
  `YYYY-YY`, dropped, no `dissolved` claimed. `unresolved_org_parents`: a
  determined parent PM cannot resolve, or its chamber/legislature anchor missing
  from the dataset, no claim. `not_null_desired_*_merges_survivor_pm_id`: a
  tombstone whose survivor is out of scope, report, never act.
  `overlay_field_unmapped`: a curator row naming a field no model maps, applied
  nowhere. `overlay_value_malformed`: a pinned value its slot cannot read (a
  non-integer dissolved year, a non-date assignment date), applied nowhere.
  `unresolved_org_lineage` (#592): a published link with an end out of scope, no
  claim. `org_active_divergence` (#592): usa-wa's `active` differs from PM's on
  an org with no `last_biennium`, a hint, nothing applied.
  `unresolved_assignment_roles`: a span whose role_key names no published role,
  kept (dropping it would archive a live tenure) but never created.
  `role_create_pm_would_refuse` (#529): a role PM has no row for that its own
  guards would refuse to create — no title, a district without a type, a missing
  or stray position (#273/#302) — dropped from `desired_roles`, since those are
  triggers and a CHECK that fire mid-transaction. An **anchored** role is never
  dropped: absence is what archives it. A qualifier with no district is not
  carried (#956): on a committee officer it is part of the title, which
  identifies the role.
  `not_null_stg_usa_wa__roles_entity_id` (#883; over 150 halts): a role on its
  first night, before usa-wa binds it; it and its **unanchored** spans and
  periods wait a night (anchored: `unresolved_assignment_roles`).
  `published_role_type_unknown_to_pm` (#883): a `role_type` PM lacks; its creates read `stale`, so seed it by deploy (#302).
  `build_desired_state` prints each WARN node, with up to ten stored rows
  (`store_failures`), and exits 0. Beside the key tests (unique, non-null
  `span_key`, `role_key`, `producer_id`), one test halts:
  `desired_role_assignment_dates_current_has_no_end`, a current span with an
  end date, which the database's CHECK would refuse.
- **The real-snapshot check** (`tests/core/ingestion/mapping/test_real_snapshot.py`,
  `-m integration`) asserts measured counts (seeded by the design doc,
  re-measured by #655) against the landed store and skips by name when steps 1–2
  have not been run in that checkout.

Design and measurements: `docs/plans/2026-09-10-mapping-project-design.md`.
