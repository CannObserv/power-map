# Events with a month and day but no year (design for #947 Part 2)

Status: **approved by the operator 2026-12-03.** Brief: #947 comment 7380073855 (questions (a)–(c), the four enforcement points). Part 1, where a failed save keeps what was typed, shipped as PR #951.

## Goal

A curator can record a person's birthday when the birth year is unknown: "14 March", with no year. Today the save fails at three of the four places listed below.

## Decisions taken in conversation (2026-12-03)

- **(a) Relax the year rule on `birth`.** There is no separate `birthday` type. A birth with no year is still a birth.
- **Approach A, chosen from three.**
  - **A (chosen):** drop the table-wide month-requires-year rule, and turn `requires_year` off for `birth`.
  - **B (not chosen):** a new per-type `allows_yearless` flag. The rule would move into a trigger or both write paths. That is more machinery to block yearless dates on types where they do no harm.
  - **C (not chosen):** carve `birth` out of the database check by its type id. That hard-codes one type into the schema.
- **(b) follows from A.** Every type whose `requires_year` is false may carry a month (and day) without a year. That is `birth`, `marriage`, `divorce`, `naturalization`, `other`, `renamed`, `merged_with`, `split_from` and `succeeded_by`. **`death`, `founded` and `dissolved` keep requiring a year**, so org lifespans (#307) are untouched.

## Facts that constrain the design (`origin/main` @ `8cd16bc8`)

- **Production, read-only, 2026-12-03.** There are **0 person events**. There are 478 org events, all with a year, none written through the API.
- **Nothing reads a birth event.** No age, no person lifespan and no merge or match signal reads one. `grep -rn birth src` finds only the seed and name types.
- **The year-before-month rule is a single table-wide CHECK**, `chk_month_requires_year` (`schema.sql:2853`). The public API has no Pydantic rule for it. A violation reaches the database, and `_apply_one_event` turns it into `rejected` / `invalid`.
- **Event identity in observations is `(event_type, linked_entity)`** (`docs/OBSERVATIONS.md` § events). The date is the mutable payload. Content dedup on create (`observation.py:2190`–`:2198`) and the merge path's twin query (`ancillary_migrate.py:496`) both compare dates with `IS NOT DISTINCT FROM`, which already handles a NULL year. So the brief's identity concern falls away.
- **Lifespans ignore yearless events already.** `v_org_lifespan` and the `orgs.py:276` read both filter `event_year IS NOT NULL`. `docs/OBSERVATIONS.md` § org lifespan already says "an end event without a year … derives no bound."
- **usa-wa emits only dated events.** `desired_entity_events.sql:58` filters `event_year is not null`, and `desired_organization_lineage.sql` uses `effective_year`. Neither changes.
- **The wire shape doesn't change.** `PartialDate` and `ObservationEventItem` already type every part `int | None`. What changes is the set of accepted inputs, and the `requires_year` flag that `GET /entity-event-types` serves for `birth`.

## The design

### 1. Database (`src/core/schema.sql`)

- Remove `chk_month_requires_year` from the inline `CREATE TABLE entity_events`.
- In the existing `entity_events` reconciliation `DO` block (`:3085`–`:3134`, the one that adds `chk_at_requires_year`), add `ALTER TABLE entity_events DROP CONSTRAINT IF EXISTS chk_month_requires_year;`. It is idempotent, and it relaxes rather than tightens, so no `check_violation` handler is needed. That block comes after `trg_updated_at_entity_events` (`:2905`). This is right, and the block should not move: AGENTS.md's short form says reconciliation blocks go before the `set_updated_at()` trigger, but `docs/SCHEMA.md:33` limits that rule to blocks that backfill, and a DROP updates no rows. The daily schema-parity audit then sees the same set of constraints on a fresh build and on production.
- **Every other chain link stays:** day requires month, hour requires day, minute requires hour, second requires minute. So do `chk_at_requires_year` and the year range check.
- In the event-type seed (`:2644`), change `birth`'s `requires_year` from `TRUE` to `FALSE`. The seed's `ON CONFLICT (id) DO UPDATE` carries the change to production when the schema is applied.
- One consequence, accepted: a `birth` with no date at all becomes valid. An example is "born in Spokane" with a place and no date. Nothing reads it, and it's true information.

### 2. Admin form (`src/api/admin/_events_shared.py`)

- `_validate_date_time` drops the "A year is required when a month is provided" check. The rest of the chain stays, mirroring the database.
- **29 February:** with no year, February allows 29 days. The calendar check's error drops the year: "Day 30 does not exist in February." With a year, today's behaviour and message stay. The `# type: ignore` that assumed a year goes.
- The route's per-type `requires_year` check is unchanged. It now passes for `birth`, because of the seed flip.
- The form template needs no change: month, day and year are already independent inputs.

### 3. Admin display and sort (question (c), my calls)

**Display:** `_event_row.html` prints a yearless date as the day and short month, the way it prints a dated one, minus the year:

```
Type    Date             Place
Birth   14 Mar           Spokane
Birth   Mar              —
Other   14 Mar 09:00     —        (a time is allowed; the chain doesn't forbid it)
Death   2 Feb 1999       —
```

The current template nests everything under `{% if ev.event_year is not none %}`. Restructure it so each part prints when present.

**An hour without a minute (a bug today, fixed here):** the validator and the database allow an hour with no minute, since the chain only makes a minute require an hour. The current template runs `"%02d"|format(ev.event_minute)` whenever there is an hour, and Jinja raises `TypeError` on a None minute. So such an event saves, then its row fails to render. In the restructured template, an hour alone prints as `09h`. `:MM` prints only when there is a minute, and `:SS` only when there is a second. Never make up a `:00`. A test renders a row with an hour and no minute, with and without a year.

**Sort:** the admin list (`_EVENT_FETCH_QUERY`, `:119`) becomes `archived_at IS NOT NULL, event_year DESC NULLS LAST, event_month DESC NULLS LAST, event_day DESC NULLS LAST, created_at DESC`. Yearless events sort after dated ones, and the admin order matches the public API's order (`people.py:395`, `orgs.py:647`). The public order is unchanged.

### 4. Public API and contract

- No code change in `observation.py`. `_create_event` and `_refine_event_in_place` check the per-type `requires_year`, which now passes for `birth`. The database no longer refuses a month without a year.
- `docs/API_EVENTS.md`:
  - `:49`: the `event_year` row's example of a `requires_year: true` type changes from `birth` to `death`.
  - `:50`: `event_month` becomes "1–12; may stand without `event_year` unless the type's `requires_year` is set."
  - `:68`: the precision chain now starts at month: day requires month, down to second, and a year is required only by the type flag or by `event_at`.
  - Nothing else in the reference docs needs changing. `requires_year` appears only at `:49`, and there is no table of types. `:64` and `:66` use `birth` as examples of a person-only type and of differing years, and both stay correct.
- **Version: 0.92.0 → 0.93.0, a minor bump.** Input that was rejected is now accepted, and a catalog flag changed. Bump `pyproject.toml` and `package.json` together, then run `uv run python -m scripts.regenerate_client`. The generated code may not change, since the shape didn't. The version must still move in step.

### 5. Tests (TDD: a failing test first, for each)

- **Schema:** the reconciliation must be proved on a database that still has the constraint, as production does. Checking that it is absent after `apply_schema` proves nothing: a fresh build has no inline CHECK, and the shared test DB loses it on the first run and never gets it back. So the test first adds `chk_month_requires_year` back, then runs `apply_schema`, then asserts the constraint is absent. This is the reverse of the harness in `tests/core/test_schema_constraint_migrations.py` (drop → apply → restored, `docs/SCHEMA_INDEXES.md:26`). Also: `birth.requires_year` is false after the apply. A `birth` insert with month and day but no year succeeds. A `death` row with no year is still refused by the route and observation checks.
- **Admin:**
  - create and edit `birth` with "14 March", no year, for a person;
  - month without a year on an org `other` event;
  - 29 February with no year saves, and 30 February with no year gives the yearless message;
  - `death` with no year still errors;
  - the read row renders `14 Mar` and `Mar`, and `14 Mar 09h` for an hour without a minute (§ 3);
  - yearless events sort after dated ones.
- **API:** an observation of `birth` with `event_month` and `event_day` and no year comes back `new`, and reads back with `date.year: null`. A refine that removes a `birth` year is accepted. `GET /entity-event-types` shows `birth` with `requires_year: false`.
- **Existing tests that assume the old rules** (found by the builder check):
  - `test_org_events_observations_db_constraint_isolated` (`test_observation_events.py:942`), `…_constraint_isolated_bad_first` (`:975`, found while building PR 1) and `…_refine_constraint_isolated` (`:1007`) use month-without-year only to trip *a* database check. Their subject is per-event isolation. Repoint all three to `event_day` without `event_month`, which `chk_day_requires_month` still refuses. This happens in PR 1 (§ 6).
  - `test_requires_year_missing_rejected` (`:294`) uses `birth` as the year-required type. Move it to `death`.
  - `test_event_with_month_but_no_year_is_rejected` (`:338`): its premise is reversed. It becomes the "birth with month and no year comes back `new`" case above. The chain is still covered by the repointed day-without-month tests.
  - `test_orgs_events.py:512`, a parametrized case expecting "year is required when a month": drop that case, and add the yearless-month save to the admin tests above.

### 6. Rollout

- **Two PRs (my call, from the builder check).** `tests/conftest.py:150` applies the schema to the shared `TEST_DATABASE_URL` at the start of every test session. The first integration run on the relaxing branch drops `chk_month_requires_year` there, and main has no step that adds it back. Main's three isolation tests (`:942`, `:975`, `:1007`) would then fail for every other worktree.
  - **PR 1, tests only, to main first:** repoint those three tests to day-without-month. They pass on today's schema and on the relaxed one.
  - **PR 2:** everything else.
  - With PR 1 merged, main's tests no longer depend on the constraint. Another session's run re-applies main's seed, setting `birth.requires_year` back to TRUE, and that could flip it in the middle of PR 2's run. So PR 2's integration runs go alone, as is already the practice for the shared test DB.
- Admin-visible, plus a public contract change. A minor bump, a regenerated client, and a release tag per #631.
- The schema change only relaxes, and `ExecStartPre` applies it before the new code serves, so the order is safe either way. Use the usual `pre-restart-check.sh` then restart. There's no backfill: production has no rows to change.
- **Check production after the restart**, as `docs/SCHEMA_INDEXES.md:26` requires: read-only, confirm `pg_constraint` has no `chk_month_requires_year` on `entity_events` and that `birth`'s `requires_year` is false. No test write to production.
- Relay: one line to the usa-wa and cli consumers saying `birth` no longer requires a year and a month may stand without one. Nothing breaks for them.

## Goals, non-goals, anti-goals

- **Goal:** a curator saves "14 March" on a person's birth with no year, in the admin and through the API.
- **Non-goals:**
  - a recurring "birthday" fact, an upcoming-birthdays list, or ages;
  - using birth dates as a duplicate-matching signal;
  - public HTML display;
  - #952's validation gaps.
- **Anti-goals:**
  - a yearless event that bounds an org lifespan;
  - `death`, `founded` or `dissolved` without a year;
  - any change to event identity or the observation dedup rules.

## Left to the builder

- Exact wording of the admin error messages beyond the February one.
- Whether the read-row template change shares a small macro with any other partial-date display, if one exists.
- Test placement: new admin cases go in `test_people_events.py` and `test_orgs_events.py`, or `test_events_shared.py`; API cases go in `test_observation_events.py`.
