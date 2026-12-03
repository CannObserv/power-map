---
title: "#947 Part 2, PR 2: build yearless events per the approved design"
date: 2026-12-03
status: approved
---

# #947 Part 2, PR 2: yearless events

Design (approved): `docs/plans/2026-12-03-yearless-events-design.md`. This plan is only the order of work. Every rule lives in the design.

## Problem

A curator can't save "14 March" on a person's birth when the year is unknown. The design settles what to build. The building has one ordering hazard. Once a test session on this branch applies its schema, the shared test DB has `chk_month_requires_year` dropped, and main has no step that adds it back. Until PR 1 (#953) merges, main's three isolation tests would then fail for every other worktree.

## Approach

Test first, in the design's § 5 order. Red runs are safe at any time, because before step 3 the branch's schema is main's. After `schema.sql` changes, **no integration run until #953 is merged**. Until then, only DB-free checks: ruff, unit tests, template render checks without the DB. This branch carries a cherry-pick of #953's commit so its own tests are already repointed. After #953 merges, a rebase drops the duplicate.

## Tradeoffs / alternatives

- **Wait for #953 before starting:** rejected. Writing tests, running them red and writing the code don't touch the shared DB. Only the green integration run does.
- **Green run against a private DB:** rejected. This host has no CREATEDB (#300), so there's only the one shared test DB.

## Steps

1. Cherry-pick #953's `7c2f1f59` onto `feat/947-yearless-events`. *(Not needed: #953 merged as `80578bf3` before the build started, so the branch was rebased onto main instead.)*
2. **Red.** Write every § 5 test in one commit:
   - **Schema:** re-add `chk_month_requires_year`, apply the schema, assert it's absent. Also: `birth`'s `requires_year` is false, and a yearless `birth` insert works.
   - **Admin:**
     - person `birth` "14 March" with no year, on create and on edit;
     - org `other` with a month only;
     - 29 February with no year saves, and 30 February gives the yearless message;
     - `death` with no year still errors;
     - read rows show `14 Mar`, `Mar` and `14 Mar 09h`;
     - yearless events sort after dated ones.
   - **API:** a yearless `birth` comes back `new` and reads back `year: null`. A refine that drops the year is accepted. The catalog shows `birth` with `requires_year: false`.
   - **Moved:** `:294` moves to `death`, `:338` is reversed, and `test_orgs_events.py:512` drops its month-without-year case.

   Run the touched modules with `-m integration` on main's schema and record the failures as the red evidence.
3. **Green, schema:**
   - remove the inline CHECK;
   - add `DROP CONSTRAINT IF EXISTS` to the `:3085` `DO` block;
   - flip `birth`'s seed.

   No DB run.
4. **Green, admin:**
   - in `_validate_date_time`, drop the month-requires-year check and allow 29 February when there's no year, with the yearless message;
   - restructure `_event_row.html`, including the hour-only `09h`;
   - change the `_EVENT_FETCH_QUERY` order.

   Check with ruff and the unit tier.
5. **Docs and version:** `API_EVENTS.md` lines `:49`, `:50` and `:68`; `pyproject.toml` and `package.json` to 0.93.0; `uv lock`; `scripts.regenerate_client`.
6. **Once #953 is merged:** rebase on `origin/main`. Run the touched integration modules **alone**, plus `tests/core/test_schema_constraint_migrations.py`. They go green, or I fix them.
7. CR, push, and open the PR, with the body grepped for closing keywords. **Pause for you to merge.**
8. **Only with your go-ahead to pull and restart:**
   - `pre-restart-check.sh`, then restart;
   - the read-only production check from design § 6;
   - tag `v0.93.0`;
   - one-line notes to the usa-wa and cli maintainers that `birth` no longer needs a year.

## Open questions / risks

- **Merging #953 is your call.** It blocks step 6, not steps 1–5.
- Between steps 6 and 7, another session's test run puts main's seed back (`birth` requiring a year) in the middle of a run. If step 6 flakes on `birth`, I re-run it alone before suspecting the code.
