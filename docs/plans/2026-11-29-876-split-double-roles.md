---
title: "#876 split double roles: implementation plan"
date: 2026-11-29
status: draft
---

# #876 split double roles: implementation plan

Design (approved 2026-11-29): [2026-11-29-876-split-double-roles-design.md](2026-11-29-876-split-double-roles-design.md).

## Problem

**55 eligible roles** carry a title naming two offices, such as "Founder & CEO".
- They can't be typed, so they drop out of every role-type aggregate.
- Later arrivals land the same way. That includes a CLI re-send of a title already split, because the public API matches roles by exact title.

**What's missing:**
- a reviewed way to split them;
- a flag that brings new ones to a person;
- a nudge when someone types one in the admin.

## Approach

**One core module, `src/core/role_split.py`, with:**
- the detector (D5);
- the proposed type per part (D4);
- `plan_split` / `apply_split`, covering D1–D3 and the fold.

**Two callers sit on it:**
- **PR 1:** the backlog script, `scripts/split_double_roles.py`. It does worksheet → reviewed decisions → dry run → `--execute`. The same PR adds Type review's `double` reason and the bulk-accept guard, through `role_classification`.
- **PR 2:** the admin Split screen, plus the non-blocking save warning (D9).

**TDD throughout:**
- unit tests for the detector and the pure planning rules;
- targeted integration tests (only the new modules) for apply, fold, refusals and the routes.

## Tradeoffs / alternatives

- **Put split logic in `role_classification.py`.** Rejected: that module is about types. Splitting moves assignments and citations, so it gets its own module. `role_classification` only imports the detector.
- **Reuse `orgs_merge._absorb_role` for the fold.** Rejected:
  - it hard-deletes the loser and tombstones it, while the design says the fold archives it;
  - it lives in an admin module.

  The fold re-points with its own `UPDATE … SET role_id`, under the same identity-preserving rule (#467).
- **Gate `double` rows on `ASKABLE`, like the rest of Type review.** Rejected by the design (D6): a double role on an org whose kind isn't settled would never reach a person. The queue input reads eligible untyped roles and carries an `askable` flag. A non-askable role is listed only when it is a double.

## Steps

**PR 1: core, Type review, script**

1. **Detector and proposals.** Add `double_role_parts(title)` and `proposed_type(part)` to `src/core/role_split.py`.
   - Unit tests cover the 55 title shapes measured on prod, generalised (no real titles from data beyond the issue's examples).
   - They also cover:
     - comma titles, which must never match;
     - single offices with "and";
     - D4's mapping per part.
2. **Type review and bulk guard.**
   - `bulk_outcome` takes the title and returns `double` first.
   - Add `double` to `QueueReason`; `order_review` puts it first.
   - The queue input SQL covers eligible untyped roles plus the `askable` flag. `plan_bulk_accept` keeps askable rows only.
   - The admin label is "Double role". The row's **Split** link arrives with PR 2's route (step 7), so PR 1 never links to a page that doesn't exist yet.
   - Tests: the unit tests, the existing bulk/queue integration modules, and the Type review admin test.
3. **`plan_split` / `apply_split`.**
   - `plan_split(db, role_id, parts)` returns a `SplitPlan`: the kept part, new/attach per part, the fold flag, and the copy/skip counts. Or it returns refusal reasons (D3).
   - `apply_split` runs one transaction per role. It does the rename or fold, mints or attaches the part roles, copies assignments (with the lifespan check and the start-date skip) and role-level citations, and records `set` decisions (`undecided_only` on attached roles). It calls `wake()` for parts left untyped.
   - Integration tests:
     - a plain split;
     - attach to an existing role;
     - a fold, with archive and re-point that keep ids;
     - every refusal;
     - ancillary rows staying on the original assignment.
4. **Backlog script.** `scripts/split_double_roles.py`, with three modes:
   - `--worksheet PATH`;
   - `--decisions PATH`, which prints the plan;
   - `--decisions PATH --execute`.

   It echoes its target first and keeps going past each refusal. Add `data/split-876/` to `.gitignore`. Tests cover: the CSV round trip, a row the operator added by hand, `skip`, and a dry run writing nothing.
5. **Docs and version.**
   - RUNBOOKS (script pointer), ADMIN_PANELS (the Type review reason), and the step-3 plan's reason list if it names them.
   - Minor bump in `pyproject.toml` + `package.json`, then `npm install --package-lock-only`, `uv lock` ×2, and regenerate the client.
6. **Ship PR 1, then run the backlog.**
   1. CR, then merge, deploy and tag, each on your sentence.
   2. Worksheet → your review → dry run → `--execute` on your OK.
   3. Post aggregates only to #876.

**PR 2: admin Split screen and warning**

7. **Split screen.**
   - Routes:
     - `GET /admin/roles/{id}/split/`;
     - `POST …/split/preview/` (HTMX);
     - `POST …/split/` (HTMX partial plus `with_flash` fallback).
   - Four fixed part rows, a row with no title ignored (revised in build: no add/remove JS needed).
   - Entry points: the **Split** button on the role page header, and a **Split** link on Type review's `double` rows.
   - Tests: the routes, a refusal notice, the a11y checks, and the mutation-fallback sweep.
8. **Save warning (D9).** After a successful save whose title the detector matches, show a warning flash with a Split link on three paths:
   - role create;
   - the org-page new-role row;
   - the inline title edit.

   Tests cover each path, including that the save still happens.
9. **Docs, version, ship PR 2.** Update ADMIN_PANELS, bump the minor version and regenerate the client, then CR, merge and deploy on your sentence.

## Open questions / risks

- **Detector misses.** The detector is conservative, so the worksheet will miss some doubles. Your review adds those rows by hand (design D5).
- **Type review grows.** The queue will also list doubles on orgs whose kind isn't settled. That is expected (D6), but the queue count will grow by however many such roles exist. The dry run reports the number.
- **CLI re-sends before cli#1441 lands.** One CLI-written role could be re-sent before cli#1441 is acted on. It then arrives as a fold case, which PR 1's script and PR 2's screen both handle.
