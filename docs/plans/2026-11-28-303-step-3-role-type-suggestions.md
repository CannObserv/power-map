---
title: "#303 step 3: role-type suggestions, gold set, bulk accept, review"
date: 2026-11-28
status: approved (operator, 2026-11-28)
---

# #303 step 3: role-type suggestions, gold set, bulk accept and review

Design: [`2026-11-24-org-role-type-vocabulary-design.md`](2026-11-24-org-role-type-vocabulary-design.md) (approved), D2 (guards), D3 (title fixes), D4 (sources, gold set, bar) and D5 (creation-time suggestions). It reuses what #877 built for org kinds (v0.78.0–v0.84.0): the `classification_suggestions` store, which already admits `entity_type='role'` / `field='role_type'`; `classification_runs`, which already admits `role_type`; the Jev client; the drainer and its timer; the bulk-accept CLI, which already takes `--field`; and the review queue.

## Problem

No role has an `org_*` type. Measured read-only on 2026-11-28:

- 1,834 of 2,287 active roles are untyped. All of them are non-jurisdictional, and none is on an archived org.
- None has a suggestion yet.
- By the org's kind: business 604, government 578, association 123, legislature 79, nonprofit 7, political party 1, and **442 on orgs still in the kind review queue**.

The seven slugs were seeded in v0.77.0. Without suggestions and an operator's acceptance, they stay unused.

## Approach

The role field joins the org field in the same machinery. It does not fork into a second copy. Three PRs, each paused for merge and deploy authorization.

- **PR 1: plumbing (Jev for roles off).**
  - **Roles module.** `src/core/role_classification.py` holds:
    - the rules source: D1's exact titles, case-folded and trimmed, minus D2's ambiguous titles;
    - the D2 guard: no `org_*` answer from any source for a role whose org is a legislature or party, by kind or by identifier;
    - the Jev question: the seven slugs plus `none`. Criteria are written in code, because `role_types` has no description column. The state sent is the title, the org's display name, its kind and its identifier kinds, never a person's name;
    - `record_role_decision`: the only path from a suggestion to `roles.role_type_id`. It fills only a NULL type, under the row lock, and writes the manual row;
    - a carry for role merges.
  - **Shared code generalized.** Field-agnostic pieces are pulled out of `classification.py`: latest answers, the decision shape, the bulk-outcome logic and the queue reader become per-field. `jev_client.ask_kind` becomes `ask(state, questions)`.
  - **Drainer and timer.** The drain runs both fields under the one existing lock: org kinds first, then roles. Jev for roles has its own flag, `JEV_ROLE_SUGGESTIONS_ENABLED`, off by default, so the backlog isn't asked before the gold set fixes the question. Rules answers for roles are written as soon as PR 1 deploys.
  - **Creation hooks.** `wake()` is called on every path that creates a role, guarded by a sweep test like the org one.
  - **Admin.** A Type suggestions panel on the role page, like the org Kind panel.
  - **Health card.** Backlog and tokens are shown per field.
- **PR 2: gold set and score.**
  - About 300 roles, stratified: the rules tier, the ambiguous titles and the long tail. Sampled with the salt `gold-303:`.
  - I draft the labels from the definitions before any Jev call. You review the unsure rows plus 30 random ones.
  - The harness refuses to send while the labels have uncommitted changes, and it caps spend.
  - Rules and Jev are scored per slug against the bar: **at least 90 % precision at the threshold, on at least 20 answers**. A slug short of answers fails closed.
  - You approve a per-slug trust set for both rules and Jev. Then you turn the flag on and the backlog drains.
- **PR 3: bulk accept and review.**
  - `accept_classification_suggestions.py --field role_type` accepts trusted slices only. It applies D3's title fixes to the rows it accepts, and skips a row whose fix would collide with another title on the same org (`title_collision`).
  - The review queue gains `?field=role_type`.
  - Each run is dry by default. `--execute` runs only on your word.

**Outside these three PRs:**
- Producers that set types themselves (observations, usa-wa, the legislative scripts) are unchanged.
- The role page's existing type select records a manual `set` or `clear` when it changes a non-jurisdictional role's type, so bulk accept treats that role as touched.
- There is no public API change (D7), so no version bump.

## Tradeoffs / alternatives

- **A parallel copy of `classification.py` for roles.** Rejected. The page-versus-script and drain-lock seams that #906's code review fixed would exist twice, and drift.
- **A `description` column on `role_types` for Jev's criteria.** That is how org kinds do it. Rejected for now: it changes `GET /role-types` (a minor bump plus a client regen) for text only the classifier reads. It's an open question below.
- **Ask Jev about roles on undecided orgs without a kind.** Rejected. Each role is asked once per model, so those 442 roles would keep an answer made without their org's kind. They wait, and the drainer picks each one up when its org is decided.
- **One PR.** Rejected. The gold set has to fix the question before the backlog is asked, and bulk accept needs the scores.

## Steps

1. **PR 1, generalize.** Pull the field-agnostic store, decision, bulk and queue helpers out of `classification.py`, behind the existing org tests, with no behaviour change. Generalize `jev_client` to `ask(state, questions)`. Done when the org suites pass unchanged.
2. **PR 1, roles core.** Add `role_classification.py`: the rules source and D2 guard, the Jev question, `record_role_decision` and the merge carry, wired into `orgs_roles.role_merge`. Done when unit and integration tests pass, including a sweep test that nothing but `record_role_decision` turns a suggestion into a `role_type_id`.
3. **PR 1, drain, hooks, admin.**
   - The drain runs both fields under one lock.
   - The flag gates Jev for roles only.
   - `wake()` is called on every role-creating path, with a sweep test.
   - The role page gets its Type suggestions panel, and the type select records manual rows.
   - The health card shows each field.

   Done at the ship gate. Then CR, PR, a pause for merge and deploy, and a dry run of the rules on production with counts posted.
4. **PR 2, gold set.** Sample, draft labels, and send the review sheet (unsure rows plus 30 random) to you. Commit `gold.csv` (role_id, slug) once you approve.
5. **PR 2, score.** Run the harness on `jev-1.14.0` and post the per-slug results to #303, as aggregates only. You approve the trust set, then you turn the flag on and the backlog drains.
6. **PR 3.** Bulk accept `--field role_type` with D3's title fixes, and the review queue's field switch. Ship gate, CR, merge and deploy. Then a dry run with aggregates posted, and `--execute` only on your word.

## Decisions (operator, 2026-11-28)

- Plan approved.
- **Jev's criteria live in code**, not in a `role_types` column: no API change.
- **D4 per slug**: a rules slug, like a Jev slug, is bulk-accepted only once it clears the bar on the gold set.
- **My call, not yet ruled on:** rules suggest `org_executive` for "Executive Director" on a government org, as D1 reads. A suggestion decides nothing, and the gold set scores the slug before any bulk accept.

## Revisions during PR 1 (2026-11-28)

- **Step 1's bulk-accept and review-queue generalization moves to PR 3**, the first PR that uses them for roles: PR 1 then changes less live code. Step 1 shipped the store, decisions, merge carry, rules and Jev writes, and the ask loop.
- **"Fills only a NULL type" became "never overwrites a type it didn't set"**: `record_role_decision` acts on an untyped or `org_*`-typed role, so an operator can change their own decision; a producer's type and a seat are refused.
- **The D2 identifier guard reads `implies_org_kind_id`** (an identifier implying `legislature` or `political_party`) instead of naming identifier slugs: `src/core` stays WA-free (#497).

## PR 2 outcome (2026-11-29)

- **Gold set:** 305 roles (`docs/research/role-type/gold.csv`), sampled from `role_classification.ASKABLE` by `scripts/role_type_gold.py`. Labels were drafted before any Jev call, then the operator's rulings were applied: public-body seats `none` (their types: #913); principal/partner `org_owner`; association officers board/officer; a President or Managing Director `org_board_member`, the more powerful role; agency lobbying staff `org_lobbyist`; agency deputy directors `org_officer`; "President & CEO" a double role (#876). Applying them retired two rules titles (`role-rules-2`).
- **Score** (`jev-1.14.0`, threshold 0.7; #303 comment 7249176170): `org_owner`, `org_founder`, `org_executive`, `org_officer` and `org_lobbyist` clear the bar for **both** Jev and the rules. `org_board_member` fails both (public boards), and `org_member` has 5 answers (review-only). The trust sets await the operator's approval; they are recorded in PR 3's bulk accept.
- **Vocabulary revision** (`docs/plans/2026-11-29-303-role-vocabulary-revision-design.md`, approved 2026-11-29; #913 closed as superseded). One org vocabulary for public and private orgs: `org_executive` folded into `org_officer`, `org_staff` added (v0.86.0), and `role-rules-3`. The same 305 roles were relabelled: public seats became `org_board_member`; elected heads, judges and function heads became `org_officer`; the staff long tail became `org_staff`. The operator reviewed 14 unsure rows by pattern ruling, plus a fresh random 30. `score` now answers the rules from each gold title with the shipping `RULES_VERSION`, not from prod's last run.
- **Re-score** (#303 comment 7250958586; it supersedes the score above): Jev clears the bar for `org_owner`, `org_founder`, `org_officer`, `org_board_member`, `org_lobbyist` and `org_staff`; the rules clear it for all of those but `org_staff`, which has 4 rules answers. `org_member` stays review-only. The trust sets await the operator's approval.

## PR 3 (2026-11-29): the calls made in building it

- **Scope is `ASKABLE`**, the gold set's population: bulk accept and Type review cover untyped eligible roles on an org whose kind is settled. A role on an org still in Kind review waits there, as it does for Jev.
- **Per slug, no acceptance by definition (D4).** A rules type is accepted only when it is trusted for the deployed `RULES_VERSION`, so a new rules version trusts nothing until it is re-scored. An untrusted rules type (`org_staff`) waits for Jev to agree at a trusted level. Any Jev answer that names something else makes the role `disagree`, as for orgs.
- **Trust sets in code**, keyed like `TRUSTED_JEV_KINDS`: `TRUSTED_RULES_ROLE_TYPES` (by rules version) and `TRUSTED_JEV_ROLE_TYPES` (by model), as approved (#303 comment 7251064239).
- **Stale rules refuse `--execute`.** A live rules row answers for the version that wrote it, so the run refuses while `plan_rules` would still write anything.
- **D3's title fix shares the acceptance's transaction.** A fix that would collide (`uq_role_org_title`'s scope) makes the row `title_collision`, and it waits for review.
- **Type review is `?field=role_type`** on the Kind review route. It has its own rows template, a sidebar link and dashboard counts, and adds no new route.
- `JevView` and `BulkResult` (now with `retitled`) moved to `classification_store`, re-exported from `classification` unchanged.

## Open questions / risks

- **Jev's criteria live in code (recommended) or in a `role_types.description` column.** The column is a public API change.
- **Roles on government orgs (578).** *(Settled by the 2026-11-29 revision: one vocabulary for every org.)* D1 says an agency's executive director is `org_executive`, but elected and appointed seats stay out of `org_*`. Rules will suggest `org_executive` for "Executive Director" on a government org. Should it, or should government orgs get Jev and review only?
- **Your four open calls from the design, which the gold set will test:** `Employee` stays untyped; an agency head counts as `org_executive`; Jev's options include `none`; the 90 % / 20-answer bar.
- **Rules accepted by definition (decision C for orgs) or only per slug once scored (D4).** This plan follows D4. A rules slug short of 20 gold answers fails closed, so a small slug like `org_lobbyist` may need its gold stratum padded.
- **Risk: the generalize step touches code that is live on production.** Step 1 is behaviour-preserving and lands with PR 1's ship gate, but it is the largest diff.
