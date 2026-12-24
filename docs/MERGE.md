# power-map — Dedup & Merge UI

The server-side merge data contract — id preservation, the one destructive case,
tombstones (#467) — plus the duplicate-detection
workflow and the merge-bar pattern that drives it, across the people, orgs and
roles list and detail screens.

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

The UI below decides *which* rows merge. This is what the server owes the data and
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

---

## Merge Bar Pattern


A fixed-position page overlay for bulk-select-and-merge on tables with potentially duplicate rows. Used on the Roles table of the org detail page (`role-merge.js`), the People list (`people-merge.js`), the Organizations list (`orgs-merge.js`), and the Roles list (`roles-merge.js`).

> **Shared engine (#250):** the three **list** flows (People, Orgs, Roles) are thin consumers of `merge-mode.js`, which exposes `window.createMergeMode(config)` — one boost-safe, document-delegated implementation parameterized by `{ tableId, btnId, btnWrapId, barId, listRegionId, rowAttr, nounPlural, buildPreviewUrl, untitledLabel }` plus the optional `{ previewTarget, groupAttr, canMerge, cannotMergeLabel }` (#251/#255) for group-scoped merges and portal override. `people-merge.js` / `orgs-merge.js` / `roles-merge.js` only supply config. `role-merge.js` (org-detail roles table) predates the factory and keeps its own `init()`-per-table lifecycle (#237). Load order in `base.html` matters: `merge-mode.js` must precede its consumers (`defer` preserves document order).

> **Preview modal (#255):** the Keep buttons no longer POST the merge directly with a bare `hx-confirm`. Each supplies `buildPreviewUrl(winner, loser, winnerEntry, loserEntry)` and the factory wires the Keep buttons to **`hx-get` the entity's `merge-preview` modal into `#merge-modal-portal`** (the shared portal in `base.html`); the modal *is* the confirm step. The modal form drives the actual merge POST and, on success in the list context, swaps the list region back in and closes the portal (shared `admin/_merge_modal_script.html`). Two shapes: **Orgs & People** post to a curated `.../merge-with/...` with per-name keep/drop checkboxes (loser's canonical name/acronym default **checked** = keep, #255 — this also applies to the detail/duplicates modals, which share the template) and `return_to=list`; **Roles** have no name selection, so their modal posts to the existing `.../merge/...` route. The lossy `keep_name_ids=None` bulk branch in `_execute_merge` was also made non-lossy (demote+transfer) as defense-in-depth. **#323:** the People modal annotates each `reading`/`romanization`/`mrz` row with a `(reading of "‹parent›")` note (`reading_of_name`, LEFT JOIN parent — same enrichment as the name-management read-row), and the curated drop keeps the parent of any *kept* child even when the parent is unchecked, so an explicitly-kept reading can't cascade away via `reading_of_id ON DELETE CASCADE`.

> **Same-org predicate (#251):** role merge is org-scoped (route `/admin/orgs/{org}/roles/{winner}/merge/{loser}/`, unique per `(organization_id, lower(title))`), but the Roles **list** is cross-org. So `roles-merge.js` supplies `groupAttr: 'orgId'` (the factory captures each row's `data-org-id` into the selection entry's `.group`) and `canMerge: (a, b) => a.group === b.group`. When two selected roles span different orgs the factory shows `cannotMergeLabel` ("Roles must be in the same organization to merge") and leaves both Keep buttons disabled — no preview `hx-get` is wired, so a doomed cross-org pair can't even open the modal. `buildPreviewUrl` reads the shared org from the winner entry's `.group`. People / Orgs omit these keys and are unaffected (always-mergeable).

> **Positioning:** `.merge-bar` is `position: fixed; bottom: 3rem; left: var(--sidebar-w); right: 0` — a full-width overlay above the sticky pagination, not a block contained by its parent element. It is placed inside `table-wrapper` in the DOM for logical proximity only; the containing block has no effect on layout.

### Required DOM structure

```html
<!-- Toggle button — outside the table -->
<button id="roles-merge-btn" class="btn btn--sm btn--secondary" type="button">Merge</button>

<!-- Table — data-org-id used by the JS to build merge POST URLs -->
<div class="table-wrapper" style="position:relative">
  <table id="roles-table" class="data-table" data-org-id="{{ org.id }}">
    <thead>
      <tr>
        <!-- Merge checkbox column — hidden until merge mode -->
        <th scope="col" class="merge-col" style="display:none;width:2rem;padding-right:0"></th>
        <th scope="col">Title</th>
        ...
      </tr>
    </thead>
    <tbody>
      {% for role in roles %}
      <tr data-title="{{ role.title or '' }}" data-role-id="{{ role.id }}">
        <td class="merge-col" style="display:none;padding-right:0">
          <input type="checkbox" name="merge-select" value="{{ role.id }}">
        </td>
        <td>...</td>
        ...
      </tr>
      {% endfor %}
    </tbody>
  </table>

  <!-- Merge action bar — hidden until merge mode; fixed-position overlay, placed here for DOM proximity -->
  <div id="roles-merge-bar" class="merge-bar" style="display:none">
    <span class="merge-bar__label">Merge roles:</span>
    <button class="btn btn--sm btn--primary merge-bar__keep-a" type="button"></button>
    <button class="btn btn--sm btn--primary merge-bar__keep-b" type="button"></button>
  </div>
</div>
```

### JS data contract (`role-merge.js`)

| Element / attribute | Purpose |
|---|---|
| `#roles-table` | Root — JS attaches change delegation and reads `data-org-id` |
| `data-org-id` | Used to build `/admin/orgs/{id}/roles/{keep}/merge/{discard}/` POST URL |
| `#roles-merge-btn` | Toggle button — JS toggles text ("Merge" ↔ "Cancel merge") and classes (`btn--secondary` ↔ `btn--ghost`) |
| `#roles-merge-bar` | Action bar — shown when merge mode is active |
| `.merge-col` | Column cells hidden/shown en bloc on mode toggle |
| `input[name="merge-select"]` | Per-row checkbox; `value` = role ID; `data-title` read from the parent `<tr>` |
| `tr[data-title]` | Used by both merge checkbox reading and the inline roles filter |
| `.merge-bar__keep-a` / `.merge-bar__keep-b` | JS sets `hx-post` and `hx-confirm` dynamically; calls `htmx.process()` after attribute mutation |

### Progressive disclosure states

| Checked count | Label | Button A | Button B |
|---|---|---|---|
| 0 | "Select 2 roles to merge:" | `—` (disabled) | `—` (disabled) |
| 1 | "Select 1 more:" | Selected role title (disabled) | `—` (disabled) |
| 2 | "Merge roles:" | `Keep "A"` (enabled, `hx-post` set) | `Keep "B"` (enabled, `hx-post` set) |

Max selection is 2; additional checkboxes are `disabled` once two are checked.

> This table describes `role-merge.js` (org-detail table), which still wires `hx-post` + `hx-confirm` directly. The **list** flows differ since #255: at two selections the factory wires `hx-get` to open the preview modal instead (see the "Preview modal (#255)" note above) — no `hx-post`/`hx-confirm` on the Keep buttons.

### Exit conditions

Merge mode exits automatically after a successful merge (JS listens for the `showFlash` event dispatched by the flash system after the server responds). An `error` flash changed nothing, so it leaves merge mode and the selection as they are (#1074).

### Client-side roles filter

The same `role-merge.js` also handles the roles filter input (`#roles-filter`). It filters `tr[data-title]` rows client-side by comparing `data-title.toLowerCase()` against the input value — no server round-trip.

```html
<input type="search" id="roles-filter" placeholder="Filter roles…"
       class="filter-card__search">
```

### List variants (`people-merge.js`, `orgs-merge.js`, `roles-merge.js`)

Both consume the shared `merge-mode.js` engine; the table below contrasts the list lifecycle against the org-detail roles table. Same DOM contract, five deltas:

| Delta | Roles (org detail) | People list |
|---|---|---|
| Table id / data-attrs | `#roles-table[data-org-id]`, rows carry `data-role-id` | `#people-table` (no `data-org-id`), rows carry `data-person-id` |
| Swap target | `#roles-table tbody` (rows only) | `#people-list-region` (entire region: table, caption count, sticky pagination) — keeps post-merge totals consistent |
| Sticky pagination | None on org detail roles table | `.pagination--sticky` present; JS hides it on `enterMergeMode`, restores on `exitMergeMode` / a `showFlash` that isn't an `error` — single sticky slot, no overlap |
| Filter input | Inline client-side `#roles-filter` | None; the list uses server-side search via the filter card |
| Region swap survival | Roles table never swapped wholesale | Filter card swaps `#people-list-region` on every search / status / page-size change. people-merge.js uses lazy element resolution, document-level event delegation, and re-applies merge-mode visual state on `htmx:afterSwap` so the UI keeps working through any swap |
| Boost survival (#249) | `role-merge.js` re-runs an idempotent `init()` on `htmx:load`, guarded by `table.dataset.mergeBound` | Loaded **site-wide from `base.html`** (was wrongly in the People list's `extra_head`, which hx-boost strips — Merge was a silent no-op). The toggle click is document-delegated (button element is replaced on each boosted nav); a `#people-list-region` partial swap **preserves** merge mode while a boosted full-page arrival (detected via `htmx:load`, same signal as role-merge.js — its loaded subtree carries the page-header merge button, a region swap's does not) **resets** to a clean state (no stale mode/selection) |

Since #255 the Keep button opens the preview modal (`buildPreviewUrl` → `GET /admin/people/{winner_id}/merge-preview/{loser_id}/?ctx=list`); the modal then POSTs the curated merge to `/admin/people/{winner_id}/merge-with/{loser_id}/` (with `keep_name_ids` + `return_to=list`). Both that route and the bulk `person_merge` (`/merge/`) share the list-region re-render: the route ([src/api/admin/people_merge.py](../src/api/admin/people_merge.py)) detects the list flow via `HX-Target == "people-list-region"` and returns `_region.html` instead of `_duplicates_region.html`. Filter state (`q`, `status`, `page`, `page_size`) is parsed from `HX-Current-URL` so the refreshed region respects the user's active filters; the shared query helper lives in [src/api/admin/people_queries.py](../src/api/admin/people_queries.py) and is used by both the list route and the merge routes' list-flow branch.

Merge button always renders (the People list mixes active + archived via the status filter); the `_btn-wrap` shows the `not-allowed` cursor + tooltip when fewer than 2 rows are visible in the current tbody. Selection state clears on `htmx:afterSwap` (search, pagination, page-size change) — cross-page selection persistence is intentionally not implemented.

The **Orgs list** (`orgs-merge.js`) mirrors the People list exactly, with rows carrying `data-org-id`; since #255 the Keep button opens `GET /admin/orgs/{winner}/merge-preview/{loser}/?winner={winner}&ctx=list` and the modal POSTs to `org_merge_with` (`/merge-with/`, curated names/acronyms + `return_to=list`). The route ([src/api/admin/orgs_merge.py](../src/api/admin/orgs_merge.py)) detects the list flow via `HX-Target == "orgs-list-region"` and returns `_region.html` instead of `_duplicates_region.html` (shared `_render_orgs_list_region` helper, used by both `org_merge` and `org_merge_with`); the shared query helper is [src/api/admin/orgs_queries.py](../src/api/admin/orgs_queries.py). The `HX-Current-URL` filter parsing is shared with People via [src/api/admin/list_filters.py](../src/api/admin/list_filters.py) (`parse_list_filters`); each route binds its own valid-status set. One difference from People: the org status axis is three-valued (`active` / `inactive` / `archived`), so the Orgs caller passes `inactive` as a valid status — copy-pasting the People set would collapse it to `active`. Page-size bounds live in [pagination.py](../src/api/admin/pagination.py) (`PAGE_SIZE_*`), used by both the route `Query` validators and the parser. A list-flow merge that drops conflicting role assignments appends the count to the flash (`_dropped_assignments_note`, shared with the detail-flow `org_merge_with`).

The **Roles list** (`roles-merge.js`, #251) is the cross-org variant, and differs from People/Orgs in three ways:

- **Namespaced IDs.** Both the org-detail roles table and the roles list would otherwise use `#roles-table` / `#roles-merge-*`. The list uses `#roles-list-table` / `#roles-list-merge-btn` / `#roles-list-merge-bar` / `#roles-list-merge-btn-wrap` so `role-merge.js` (which binds `#roles-table`) and `roles-merge.js` never double-bind. Rows carry `data-role-id` (row identity / count via `rowAttr`) **and** `data-org-id` (the same-org key via `groupAttr`).
- **Same-org predicate.** See the "Same-org predicate (#251)" note in § Merge Bar Pattern — `canMerge` gates the 2-selection enable point; cross-org pairs show the hint and stay disabled. Since #255 the Keep button opens `GET /admin/orgs/{org}/roles/{winner}/merge-preview/{loser}/?ctx=list` (org-scoped, built from the shared `entry.group`); the confirmation-style modal then POSTs to the org-scoped merge route below.
- **Backend reuses the org-detail merge route.** The merge POST needs no curated endpoint (roles have no name/acronym selection), so the modal posts to the existing `role_merge` (`/admin/orgs/{org}/roles/{winner}/merge/{loser}/`) in [src/api/admin/orgs_roles.py](../src/api/admin/orgs_roles.py), which gains an `HX-Target == "roles-list-region"` branch returning `admin/roles/_region.html` (filters re-derived from `HX-Current-URL`); without that header it keeps returning the org-detail `_role_rows.html` partial. A read-only `role_merge_preview` GET route (#255) renders the modal. The shared query helper is [src/api/admin/roles_queries.py](../src/api/admin/roles_queries.py); filter parsing reuses `parse_list_filters` with `extra_text_params=("org_q",)` for the roles-only organization-name filter (status axis is two-valued — roles have no `active` flag).
