# power-map — Dedup & Merge Contract

The server-side merge data contract — id preservation, the one destructive case,
tombstones (#467) — plus the duplicate-detection
workflow. The merge bar that drives it from the people, orgs and roles screens is
in [MERGE_BAR.md](MERGE_BAR.md).

---

## Dedup Workflow


1. **Banner** on the org list while the count is non-zero — `.alert--notice` with a link to the review screen
2. **Review screen** at `/admin/orgs/duplicates/` — shows potential duplicate pairs
3. **Actions:** merge, **link as successors** (orgs, #469), or dismiss per pair — HTMX partial response + `flash_trigger`, which also fires `refreshDupBadge`
4. **Badges:** the list banners and the dashboard/entities cards are self-loading hosts on `/admin/_dup-badge/{people,orgs}/?variant=banner|card` (`hx-trigger="load, refreshDupBadge from:body"`), so each action re-counts them in place. Host markup: `docs/HTMX.md` § HTMX attribute inheritance (#547)
5. **Cache:** `count_org_duplicates(db)` / `count_person_duplicates(db)` are TTL-cached 5 min in the `dup_count_cache` table, shared by every worker. Call `invalidate_dup_count_cache(db)` after merge, link, or dismiss

### Merge vs. succession — who owns the key (#469)

An upstream re-key of a continuous org (WSL committee `3532` → `31651`) presents
as an identically-named pair, but the two rows are two **source records**: a
producer keys each external identifier value to its own org, and merging makes
that mapping N:1 — breaking the `API_ORGS.md` one-key-one-org contract and every
producer-held anchor (the #467 failure). The rubric is mechanical:

- Both candidates carry **the same external identifier type with distinct
  values** → two source records → **link as successors**. Merge stays possible
  behind an explicit acknowledgement (the source itself may have double-keyed).
- Same key twice, or a keyless hand-entered dupe → true duplicate → **merge**.

Machinery, all in `orgs_succession.py` + `orgs_merge.py`:

- **Guardrail:** `org_merge_preview` detects same-type/distinct-value external
  (`NOT is_internal`) identifiers; the modal names the type + both values,
  ships Execute disabled behind a `merge-identifier-conflict-cb` checkbox, and
  offers "Link as successors instead".
- **Link verb:** `GET .../link-successor-preview/...` modal (direction radio,
  defaulting from assignment-activity recency; optional date) → `POST
  /{pred}/link-successor/{succ}/` writes one `succeeded_by` event on the
  predecessor. A dated link also ends the predecessor's lifespan (#307 view).
  A pair already in one chain (either direction, transitively) is rejected with
  a warning — no double edges, no cycles — and `uq_entity_events_succession_edge`
  (partial unique index on active edges) backstops the concurrent race the
  app-level check cannot see. The modal targets the duplicates region only when
  opened with `ctx=duplicates`; elsewhere it uses `hx-swap="none"` (a dangling
  `hx-target` would abort the POST with `htmx:targetError`).
- **Chain exclusion:** the duplicate detector excludes any pair inside one
  succession chain via `v_org_succession_pairs` (symmetric transitive closure
  of active `succeeded_by` edges — shared-successor siblings count). Linked
  chains never re-present as duplicates.
- **Continuity banner:** org detail shows the org's chain neighbours
  (`_succession_banner.html`), predecessor linking forward, successor back.

---

## Data Contract — what a merge may and may not change (#467)

The UI ([MERGE_BAR.md](MERGE_BAR.md)) decides *which* rows merge. This is what the server owes the data and
its consumers once it does. All five paths share it: org merge
([orgs_merge.py](../src/api/admin/orgs_merge.py) `_execute_merge`), person merge
([person_merge.py](../src/core/person_merge.py) `merge_person_into` — in core since
#514 so the desired-state applier runs the admin's own merge; the routes in
[people_merge.py](../src/api/admin/people_merge.py) call it), and role merge
([role_merge.py](../src/core/role_merge.py) `merge_role_into`, #919: the admin's
`role_merge`, org merge's role pairs and the role sweep all fold through it).

**Identity is preserved, not re-minted.** Migrating a role assignment onto the
surviving role or person is an `UPDATE ... SET role_id` / `SET person_id`. The row
keeps its ULID, its `source_key_id`, and every ancillary row hanging off its
`entity_id`. Org merge used to migrate the loser role's assignments by inserting
copies and deleting the originals; the data survived and every producer-held
`pm_assignment_id` anchor broke silently. `merge_role_into` is the single role fold
now, shared by both of `_execute_merge`'s conflict passes (via `_absorb_role`), the
admin role merge and the sweep — near-identical copies drifted: one dropped
`source_key_id` (#324), the sweep's skipped tombstones, and the org one the type carry.
Guard: `test_merge_identity_sweep.py` fails any merge module containing an
`INSERT INTO role_assignments`.

**The submitted pairs are scoped before they are trusted.** `merge_role_pairs`
arrives as form input, and `_absorb_role` hard-deletes the loser role it is handed
*and* publishes a `role/deleted merged_into=…` row for it. `_execute_merge`
therefore drops any pair whose winner role is not in the winner org or whose loser
role is not in the loser org, logging `merge_role_pair_out_of_scope`; a dropped
pair that is a genuine conflict is still resolved by the safeguard pass. The
preview modal only ever renders in-scope pairs, so this bites on manipulation, not
on normal use.

**The survivor may not descend from the loser (#523).** Org merge re-points the
loser's children onto the winner, so a winner anywhere below the loser would become
its own ancestor and `trg_no_org_cycle` would raise. `_execute_merge` checks
`_descends_from` before any write and raises `OrgMergeCycle`. It also maps the
trigger's `RaiseError` to that exception, for a reparent racing the check. Both
merge routes turn it into a `warning` flash with `HX-Reswap: none`; the non-HTMX
fallback is a 303 to `?flash=invalid`. The preview names the relationship, ships
Execute disabled behind `data-merge-blocked` (no acknowledgement lifts it), and
offers the reverse merge. Guard: `test_org_merge_cycle.py`.

**The one destructive case, and its bound.** A loser assignment sharing
`(person_id, role_id, start_date)` with a winner row cannot be re-pointed —
`uq_role_assignment_person_role_start` holds that tuple once. Only those rows are
deleted. `dropped_assignments` counts them and the merge flash reports the count;
the preview modal states it *before* the merge, alongside how many assignments will
move with their ids intact. Archived assignments always re-point: the unique index
is partial on active rows, so a retracted tenure is never the collision.

**Every hard delete is announced.** Each deleted role and role_assignment gets a
`deleted_entities` row via
[`record_merge_tombstones`](../src/core/merge_signals.py), with `merged_into` naming
**that row's** survivor (the sibling assignment, the absorbing role) rather than the
parent merge's winner. Its detail GET then answers `410` + `merged_into`
(`docs/PUBLIC_API.md` § Retired ids, #607): a rebind, not a bare drop. A parent
org/person tombstone does not substitute: a consumer anchored on an assignment id
reads that id, not its parent's. Merge tombstones never expire. Guard:
`test_merge_identity_sweep.py` fails any admin module that hard-deletes a role or
role_assignment without tombstone machinery. (The subscription mirror that sat
beside each tombstone retired with the change feed, #502.)

**Producer anchors follow the survivor (#919).** Beside each tombstone, the merge
calls [`repoint_anchors`](../src/core/ingestion/crosswalk.py) for the same pairs, so
a `producer_crosswalk` anchor on a deleted row names its survivor (`merged`). The
applier reads the live crosswalk, not tombstones: an anchor left on a deleted id reads
`stale` and blocks every `--execute`. Guard: the anchor ratchet in
`test_merge_identity_sweep.py` (tombstones == re-points per module; no script deletes
an anchored row itself).

**Curator overrides follow the entity (#514).** `curation_overlay` rows are keyed
on an id with no FK, and the mapping layer joins them on the *surviving* `pm_id`,
so an override left on a merged-away id would stop applying without a word.
Wherever a path tombstones a loser it also calls
[`rehome_curation_overlay`](../src/core/ancillary_migrate.py) for the same pairs:
the org, person or role itself, and every dropped duplicate assignment. The table
holds one *active* override per (entity, field), so on a clash the survivor's
override stands and the loser's is archived — as an unpin is (#498) — and carried
across as history with the loser's other archived pins. A pin whose *value*
is an org id (`organization.parent_id`) is re-pointed loser → survivor as the
live column is, and one left naming its own org is archived (#498). Guard: `test_merge_identity_sweep.py` fails a
merge module whose tombstone and `rehome_curation_overlay` call counts differ.

**Events follow the entity too (#611).** `entity_events` names a person or org
twice, neither with an FK: as an event's owner and as another event's link target
(a predecessor's `succeeded_by`). Before the person/org DELETE, both paths call
[`rehome_entity_events`](../src/core/ancillary_migrate.py): the loser's own events
move to the survivor with their ids and citations, and every link naming the loser
re-points to it. Archived rows move too. Three collisions are settled in the same pass:
a **content twin** (same owner, type, partial date and link, the observation
dedup key, archived rows included) collapses into the row already naming the
survivor, which takes the moving row's citations; a **self-link** is archived; a
second active **succession edge** on one pair archives the later by
`(created_at, id)`, the `uq_entity_events_succession_edge` rule. The touch trigger
bumps every org whose owned or linked event moved, so ETags move without a manual
emit. A producer still naming the loser in an event refine or
retract's `linked_entity` is now refused `identity_immutable` (the stored link names
the survivor), and a collapsed twin's `pm_event_id` answers `event_not_found`; the
loser's 410 `merged_into` is the id to follow. Guard: `test_merge_identity_sweep.py`
fails a merge module with more person/org DELETEs than `rehome_entity_events` calls.
The re-home is a system operation, not curation: it moves dataset-owned links
(#592) like any other, unrefused, and the next applier run reconciles them against
`org_lineage` — a moved link the dataset no longer names is archived (gated).

**Voice embeddings follow the person (#979).** Every `person_embeddings_<model>`
table cascades on `people`, so before the DELETE `merge_person_into` calls
[`rehome_person_embeddings`](../src/core/embedding_merge.py) for each table in
`embedding_model_registry`, deprecated ones included. Live and archived rows move
with their ids. **Key collision:** the key `(source_service, source_job_id,
source_segment, person_id, source_ref)`, `NULLS NOT DISTINCT`, spans archived
rows. Where both people hold a row on one key, the survivor's row stands and the
loser's is deleted, whatever either row's state. A live loser row under an archived
survivor twin is the one loss: that voice stops matching until the row is
restored. Both previews count `moved` / `dropped` / `live_lost` from the same
predicate. After the merge, a producer write on that key to the survivor answers as
the survivor's row does: 200 if live, 409 if archived. The embedding routes answer
404 on the loser's id; `GET /people/{id}` answers 410 + `merged_into`. Guard: a
merge module's `DELETE FROM people` count may not exceed its
`rehome_person_embeddings` calls.

**A person's scalars survive the loser (#880).** `notes` append to the survivor's
under a merge line; `personal_pronouns` fill a NULL survivor from the loser and never
replace the survivor's own (the observation write's fill-if-empty rule). Both are
PM's, not a dataset's (`desired_people.sql`). Guard: `tests/core/test_person_merge.py`.
