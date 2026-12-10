# Applier re-key: a moved `span_key` keeps its PM row (#998): design

Brief: #998 comment 7570949214 (coordinator, #818). Checked against `origin/main` @ `e57078ca`:
every line reference in the brief holds (`applier.py:735-772` is `_diff_absent`'s pairing,
`applier_report.py:283/367` the supersession lines, `WRITE_KINDS` as quoted).

## Goal

When usa-wa moves an assignment's `span_key` (a tenure deepened, or a mid-biennium succession
re-keyed), the applier moves the anchor's `producer_id` in place and updates the row's dates. It
no longer archives the PM row and creates a twin. The row keeps its id, links (#301 relationships
the archive would cascade), `field_confidence` rows, overlay pins and citations.
`scripts/repoint_assignment_anchors.py` stays as the manual fallback.

## What exists

- **Pairing** (`_diff_absent`): each archive lists the published rows on the binding's
  `supersession` tuple. For `desired_role_assignments` that is `[person_id, role_id]`, resolved
  through the crosswalk. That is exactly usa-wa's (`member_id`, `role_key`): `role_key` is per seat
  (`seat:house:ld-19:position-2`), and a usa-wa role is a PM role 1:1. It is not narrower. It lists
  anchored and unanchored rows alike, and it ignores dates.
- **New key**: `scope_rows` keeps a desired row with no `pm_id` only when the live crosswalk has
  **no** row for its key, under any resolution. So a create's key is always unanchored. That is the
  script's "new key not anchored" check.
- **The re-diff** inside an execute sees this run's creates through `minted`
  (`(entity, producer_id) → pm_id`, applied by `_with_minted` before `scope_rows`). A re-key needs
  the same thing.

## Approach

### Manifest

The entity target gets an optional `rekey` block:

```yaml
desired_role_assignments:
  target:
    supersession: [person_id, role_id]
    rekey:                        # #998: a moved key keeps its row
      window: [start_date, end_date]   # PM columns: the tenure a key names
```

- `rekey` requires `supersession`, which is also the matching tuple. One tuple, so the report's
  pairing and the re-key's can't drift apart.
- `window` names two PM columns of the target table, in the order from and to. The published
  value of each comes from the binding that owns it, a column binding on the same table; where
  that binding is silent (no row, or a null), the entity's `identity` stands in. For assignments, `start_date` and `end_date` both come from
  `desired_role_assignment_dates`. The loader refuses a window column that no binding supplies.
- Only bindings that declare `rekey` get the behaviour. Roles and every other binding are
  unchanged (out of scope: other datasets' identity rules).

### Engine: `_diff_absent` decides re-keys

An absent row becomes a **re-key candidate** only if it would otherwise be an `archive`. That means
its anchor is in scope and has no `retracted_at`, and its PM row exists and is live. On top of
that, the script's guards apply: the anchor's resolution is `live` (not `merged`). A candidate is
paired with the binding's **unanchored** published rows (would-be creates) when both hold:

1. **The same supersession tuple.** The live row's (`person_id`, `role_id`) equals the published
   row's identity, resolved the same way `_diff_absent` resolves it today. A published row naming
   an entity this run mints can't match, as now.
2. **Overlapping windows, inclusive.** The window compared is the **live PM row's** window against
   the **published** window. Neither side's key biennium is used. A null `from` is −∞ and a null
   `to` is +∞ (an open tenure).

A pairing is acted on only if it is **1:1 both ways**: the dropped row has exactly one overlapping
candidate, and that candidate overlaps exactly one dropped row. Then:

- the dropped key's `archive` entry becomes a **`rekey`** entry: `entry_id`, `producer_id` and
  `pm_id` stay those of the old key, `changes = {"producer_id": (old, new)}`, and the reason names
  both keys;
- its `pm_id` stays out of `archived_now`, so it keeps its slot, and no create or restore may take it;
- `diff_desired` records `rekeyed[(entity, new)] = pm_id` and fills that `pm_id` into the new key's
  desired rows in **every** binding of the entity (`_with_minted`'s substitution, reused). From there
  the new key is an anchored row everywhere: the entity binding's entry for it is a `noop`, and the
  date binding's `update` runs the existing move check (`_diff_moves`).

Anything else falls back to archive + create, as today. When a dropped row had at least one
overlapping candidate, its archive carries `effects.rekey_refused`, set to `many_to_one`,
`one_to_many` or `anchor_merged`, and `summary.md` lists it. An archive with no overlapping
candidate is unchanged, byte for byte.

## The brief's seven questions

### 1. Matching

**Is overlap of the published windows enough?** Overlap of the **live row's** window and the
**published** one is enough. The 5 later-key rows (Ormsby, Schmick, N. Smith, Herrera, Liias) and
the 2 earlier-key rows (Chase, Upthegrove) kept their dates, so the live and published windows are
identical and overlap trivially. Each of the 61 deepened windows contains its live row. The key's
biennium moving past the start doesn't matter, because the rule never reads a key. A member who
held one seat twice is safe too. The other tenure is still anchored, so it is never a candidate.
An undeepened tenure that comes back under a new key overlaps only its own predecessor.

The live window is PM's. A curator's pin on `start_date` (the overlay) makes it differ from what
usa-wa last published. A pin moves dates within the same tenure, so in practice it still overlaps,
and if it doesn't, the row falls back to archive + create. A re-key also keeps the pin, which a
create would lose.

**"Only the last `span_key` segment differs": no.** That check is usa-wa ontology. The span_key's
layout is `member | role_key | span_kind | discriminator | biennium`, and per #497 usa-wa's
ontology lives only in `ingestion/mapping/`. The engine is manifest-driven and never parses a key.
The structural content of segments 1–4 is already covered: member and `role_key` are the
supersession tuple, and `span_kind` and the discriminator (`chamber-house`, `ld-19-position-2`)
follow from the per-seat role. Overlap plus 1:1 covers what the segment check guarded against in
the script, which is a typo in a hand-made pairs file. Here the pairs come from data, not a file.
The script keeps the check, because it still reads a hand-made file.

### 2. Entry kind: a new kind, `rekey`, gated

`update` with effects was rejected for three reasons. An `update` counts under `updates`, which is
unlimited by default, so a re-key would be ungated. `plan_statements` writes an `update` to the
target table, so it would need a special case for a crosswalk write. And the summary would hide a
change of identity among date updates.

- **Gate:** a new threshold, `rekeys: 0` in `manifest.yml`, with `--allow-rekeys N` on
  `apply_desired_state.py`. A re-key rewrites identity, the key the next build joins on, so it is
  gated like `archives` and `creates`. The date updates that follow it count under `updates` as
  they do today (`--max-updates`). #993's execute would then have needed `--allow-rekeys 68`
  instead of the script plus a rebuild.
- **Digest and streak (#551/#553):** `digest_view` hashes a `rekey` like any actionable entry
  (`entry_id`, kind, `producer_id`, `pm_id`, changes). Two runs re-keying the same pairs agree, so
  the streak works unchanged. **Today's clean noop keeps its digest:** a digest covers actionable
  entries only, and a diff with no archives has no re-keys. The one visible change is that
  `counts` and the ledger line gain `"rekey": 0`. `may_execute` and `pending_since` read `digest`
  and the non-noop counts, so the gate and #656's pending check are unaffected.
- **`summary.md`:** the per-table table gains a `rekey` column. A **Re-keys** section lists
  `old → new (pm_id)` for each re-key, after the supersession section. A **Not re-keyed** section
  lists each `rekey_refused` archive with its reason.
- **`WRITE_KINDS`** gains `rekey`, and so does `BLOCKING_KINDS` through it: a re-key still pending
  in the in-transaction re-diff blocks the commit.

### 3. Order within a plan

The order becomes **re-keys**, then archives, restores, creates, children and columns. A re-key
writes only `producer_crosswalk`:

```sql
UPDATE producer_crosswalk SET producer_id = $new
 WHERE source = $1 AND kind = $2 AND producer_id = $old
   AND pm_id = $pm AND resolution = 'live' AND retracted_at IS NULL
RETURNING id
```

That is the script's `_write`, plus its plan-time checks repeated at write time. Exactly one row
must return, otherwise `VerificationFailed` and the whole transaction rolls back (the script's
"anchor moved under the run"). The CLI records it as `rolled_back` and exits 1, like a failed
re-diff: re-run. The re-key can't collide on `(source, kind, producer_id)`. Its new key has
no crosswalk row (`scope_rows`), no create in the plan mints that key, since it is not a create,
and an old key is absent from the snapshot, so nothing re-mints it. Running re-keys first is
therefore a choice, not a need: identity settles before any row write, which keeps the order
readable.

**Does a re-keyed row's `start_date` move still pass the conflict check against the same plan's
creates?** Yes, and it goes through the existing path, not a new one. The move is the date
binding's ordinary `update`, so `_diff_moves` checks its new slot `(person_id, role_id,
start_date)` against live holders, this plan's creates (`create_slots`), restores and other moves,
and any of those makes it a `conflict`. In the other direction, the row stays live and out of
`archived_now`, so a restore onto its **current** slot conflicts with it. A create can't want that
slot: it would share the row's start, so it overlaps, the pairing becomes one-to-many, and the row
falls back to archive + create. #993's rebuild dry run (`142224Z`, after the re-point) had 216 creates beside
the 61 start moves and 0 conflicts, so its shape doesn't hit this.

### 4. Merge phase (#514): re-keys defer

A plan with an actionable merge writes merges and nothing else (`_apply_merges`). A `rekey`
entry is simply not written. In `verdict_for`, `rekeys` is not among `MERGE_PHASE_THRESHOLDS`, so
its count goes to `deferred`, like creates and archives. The next diff, against the merged state,
decides the re-keys again. A merge can move an assignment's `person_id` and so change the
supersession tuple, which is why deferring is right, not just consistent. A test asserts it.

### 5. Retracted anchors never re-key

This holds by construction, because only would-be `archive` entries are candidates:

- `retracted_at` set and the row live (PM restored it): `retract`, as today, not a candidate;
- `retracted_at` set and the row archived: `noop`, not a candidate;
- resolution `merged`: not a candidate. It falls back to archive and is reported `anchor_merged`
  when it had a match. That is the script's `resolution != 'live'` refusal.

The write-time `WHERE` repeats `retracted_at IS NULL AND resolution = 'live'`, so an anchor
retracted between the diff and the write rolls the plan back instead of being moved. Tests cover
each case.

### 6. Periods: scope cut, archive + insert stays

`role_capacity_periods` keeps archive + insert. The reasons:

- **Nothing is lost.** No table references a period id, so archive + insert loses no data. The
  issue says the cost was "only gate noise".
- **The gate is the point.** A changed `valid_from` is a re-tiling of capacity, and `owns_rows:
  all` makes the period table the dataset's outright. An in-place `valid_from` update would count
  under `updates`, which is unlimited by default, and so take re-tiling out from under the archive
  gate. That trades a visible, deliberate `--allow-archives 98` for silence.
- **It would be a second mechanism in a different shape.** Periods are a `child` binding keyed on
  `valid_from`. A key-column update in the child shape needs its own pairing rules (1:1 per role,
  everything else equal, and what to do about the period that ends where the moved one now starts)
  and its own slot check on `uq_role_capacity_period_start`. None of that shares code with the
  entity re-key.

If gate noise becomes a burden, the follow-up is to report the pairs (an archive and an insert on
one role whose other columns are equal) in `summary.md`, like supersession, without changing the
writes. I'd file that only if asked.

### 7. Tests

**Unit tier** (`tests/core/ingestion/test_applier_rekey.py`, `FakeLiveStore`), with #993's shape as
the fixture: 68 anchored House spans with live rows, a snapshot that drops their keys and publishes
the new ones, plus unrelated noop rows:

- 61 deepened rows: `rekey` plus a `start_date` update (one also moves its end, as Sullivan
  did);
- 5 later-key rows and 2 earlier-key rows, dates kept: `rekey` and no date update;
- **ambiguous many-to-one:** two dropped spans of one member and seat that both overlap one new
  key. Both archive with `rekey_refused: many_to_one`, and the new key is a `create`;
- **one-to-many:** one dropped span that overlaps two new keys falls back (`one_to_many`);
- no overlap (a later, separate tenure): a plain archive, effects unchanged;
- a retracted anchor whose row is live: `retract`, never `rekey`. One whose row is archived:
  `noop`. A merged anchor falls back with `anchor_merged`;
- a re-keyed row whose start moves onto a slot a same-plan create holds: the date update is a
  `conflict`;
- merge phase: a `rekey` is deferred, not written;
- report: the `rekey` threshold, `--allow-rekeys`, the summary sections, and a digest that ignores
  prose. The no-archive diff's digest is unchanged by this feature, pinned against a fixture digest
  computed before the change;
- writer: re-key statements come first, with the guarded SQL, and a refused row raises;
- manifest: `rekey` without `supersession`, or with a window column no binding supplies, is
  refused.

**Integration tier** (`test_applier_rekey_db.py`, run targeted only): a small #993-shaped fixture on
the test DB (a deepened row, a later-key row, an earlier-key row and a many-to-one pair) with a
#301 link on one re-keyed row. `apply_diff` commits, then:

- the in-transaction re-diff is clean: no blocking kinds;
- a fresh build-equivalent diff, with desired rows carrying the new `pm_id`s as the next export
  would, is **all `noop`**;
- the re-keyed rows keep their ids, the link is still live, `exported_producer_id` and `pm_id` are
  untouched, and the old keys are gone from the crosswalk.

## Rollout and hazard

The applier writes production only through supervised executes, and the nightly is dry-only. The
first nightly after deploy must reproduce the previous nightly's verdict and digest. The baseline
today is 12-09's confirming dry run `2026-12-09T142445Z`: clean, all noop, digest `4f53cda18c2b`.

After deploy, run one dry run against production (read-only, no `--execute`). Expected: clean, the
same digest as the latest nightly, and `rekey: 0`. The deploy needs no restart (no schema change):
a pull, as for #996.

No public API or wire change, so no version bump. `docs/RUNBOOK_DIFF_APPLIER.md` gains the `rekey`
kind, `--allow-rekeys` and the refused reasons, within its token budget (#428). It also gains a
note that `repoint_assignment_anchors.py` remains for a pairing the applier refuses.

## Out of scope

- Other datasets' identity rules, and roles: no `rekey` block.
- Periods (question 6).
- Any change to `repoint_assignment_anchors.py`.
- A public API or wire change.
