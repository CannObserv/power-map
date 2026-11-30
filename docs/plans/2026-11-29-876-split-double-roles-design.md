# Split double roles into single-office roles — design (#876)

Status: approved 2026-11-29. Open questions answered 2026-11-29 (fold, relay).
Follows #303 (org role-type vocabulary; [design](2026-11-24-org-role-type-vocabulary-design.md),
[revision](2026-11-29-303-role-vocabulary-revision-design.md)).

## Intent

`roles.role_type_id` holds one value, so a role titled "Founder & CEO" can count as a
founder or as an officer, never both. The operator ruled on #303 that such titles name
**two roles** and are split, not typed: rules give them no answer, and Jev answers
`none`. Until they are split they sit untyped in Type review and drop out of every
aggregate ("all officers" misses the CEO who also founded the company).

The work has two halves:

1. **Clear the backlog**: split the double roles in the data today, each split confirmed
   by a person.
2. **Catch later arrivals**: a double role created later, whether typed in the admin or
   written by an import or the API, is flagged, and a person can split it from the admin.

## Measured (production, read-only, 2026-11-29)

- **55 eligible, untyped roles**, none typed have a title of two or more known offices joined by
  `and`, `&` or `/` (the detector below). Jev answered `none` on 42 of them; the other 13
  have no Jev answer.
- **The detector misses some.** Examples: "Deputy Director and Associate Lobbyist",
  "Chair/District 1 Commissioner", "Co-Owner and Operating Manager". So the reviewed list
  must also accept roles a person adds.
- **Each role has one assignment**, except one role with two.
- **Nothing hangs off the roles themselves**, apart from one role with 2 citations and 2
  roles with an identifier. Emails, phones and links (226 contact methods and 164 links
  across the wider set) all sit on the **assignment**.
- **No assignment edges.** No `role_assignment_relationships` touch these roles. No
  addresses, no curation overlay, and none is producer-owned.
- **Where they came from.** 54 came from the one-time 2026-06 CSV import, which has no
  timer. One came from the cannabis-observer CLI's API key (2026-11-26), which matches or
  creates by title and can send it again.
- **Title collisions are rare.** 2 of the 55 have a part whose title already names a role
  on the same org. None has every part taken. No person already holds such a role.

## Goals

- **One core split operation.** Each confirmed part becomes its own role of the right
  type, on the same org, held by the same person over the same dates.
- **The backlog script.** It writes a worksheet of detected candidates, which the operator
  edits (fixing parts and types, adding missed roles, marking skips). Then it dry-runs and
  applies the reviewed decisions file. It is dry run by default; `--execute` writes.
- **Later arrivals reach a person.** Type review gets a "Double role" reason. Bulk accept
  never types a detected double role.
- **An admin Split action**, on the role page and from Type review, for splitting one role
  at a time.
- **A warning on admin entry.** When a role is created, or its title edited, in the admin
  and the detector matches, the save still succeeds, with a warning that names the parts
  and points to Split.

## Non-goals

- Jev doesn't propose split points. A deterministic detector proposes, and a person
  confirms. Jev's criteria and the #303 gold set stay as they are.
- Public API writes get no warning. Their double roles reach Type review instead.
- No undo. A split is reversed with the existing role merge.
- Jurisdictional seats, producer-owned roles and roles on guarded orgs (legislature,
  political party) are never split. They are outside #303's eligibility too.
- No schema change (no DDL).

## Anti-goals

- **The split must never lose or duplicate history.** The original role and assignment
  keep their ids, so producer anchors, citations and links stay valid.
- **No email copied N times.** The ancillary data of a person-at-an-org isn't per office.
- **The warning must never block a save.** The detector can be wrong ("Research and
  Development Manager" is one office).

## Approaches considered

- **A. Admin Split only.** The backlog is worked one screen at a time from Type review.
  This is one path, but the 55 would be slow.
- **B. Backlog script plus admin Split.** _Chosen_, together with C. A reviewed CSV
  clears the 55 in one pass, and the admin action handles later arrivals. Both call one
  core function.
- **C. A warning at admin entry.** _Chosen_ as the complement. It catches what people
  type, but not imports or API writes, so it can't stand alone.

The operator picked **B + C** (2026-11-29).

## Decisions

### D1 — the split keeps the original as one of the parts

- **The kept part.** The original role is renamed to one part's title. It keeps its id, its
  assignments and everything attached to the role or its assignments.
  - The kept part is the **first part, in title order, whose title is free on the org**.
  - "Free" means within `uq_role_org_title`'s scope: same org, `lower(title)`, active,
    non-jurisdictional.
- **Every other part** gets either:
  - an **existing role**: an active, non-jurisdictional role on the org with that title,
    which the copy attaches to; or
  - a **new role**: minted on the org, with `notes` saying it was split from the original
    (title and id).
- **Every part is taken → fold** (operator ruling A, 2026-11-29). This is the double role
  a source sends again after its first split. The API matches by exact title, so a re-sent
  "Founder & CEO" mints a fresh role. Nothing in the data hits this case today.
  - The original's assignments are **re-pointed** (`UPDATE … SET role_id`, keeping their
    ids and ancillary) onto the first part's existing role.
  - They are **copied** onto every other part's role, under D2's rules.
  - A re-point that would hit `uq_role_assignment_person_role_start` is not done. That
    assignment stays on the original, and the split refuses.
  - The emptied original role is then **archived**. It is never hard-deleted, so its id
    still resolves. Its role-level citations are copied onto the part roles first.

Outside the fold, nothing is archived and nothing is deleted.

### D2 — what each new or attached part receives

- **Assignments.** Each active assignment of the original is **copied** onto the part's
  role. The copy keeps person, `start_date`, `end_date`, `is_current`, `membership_type`
  and `notes`, and gets a new id.
  - **Skip** a copy when the person already holds that role from the same start date
    (`uq_role_assignment_person_role_start`). The existing row already records it.
  - Copies pass the same lifespan check (`check_assignment_lifespan`) as any assignment.
    The org and dates are the original's, so a failure means the original is already in
    violation, and the split refuses.
- **Role-level citations** are **copied** to each part role other than the original: new or attached (revised in build, 2026-11-30; an attached role gains the evidence for its office too). They are the evidence for the
  compound title, which covers each office. This affects 1 role today.
- **Role-level identifiers** stay on the original only. They identify that record.
- **Assignment-level ancillary data** (contact methods, links, citations) **stays on the
  original assignment** and is not copied (anti-goal 2).

### D3 — refusals

A role is never split when:
- it is archived, jurisdictional, or producer-owned (in `producer_crosswalk`);
- its org is guarded (legislature, political party);
- any of its assignments has a `role_assignment_relationships` edge (0 today; which copy
  an edge should follow has no good answer, so a person settles it first);
- it has fewer than two parts, a part has an empty title, two parts share a title, or a
  type is not an `org_*` slug;
- it carries a type that is not an `org_*` slug.

**A typed role can be split** from the admin. The person's new part types replace the
old type, recorded as `set`. The worksheet and Type review consider **untyped** roles only;
all 55 today are untyped.

### D4 — types

- **Each part's type** is the one confirmed in the decisions file or on the Split screen.
- **Recording it.** Each part's type is recorded through `record_role_decision`
  (`manual_action='set'`, note `split #876`), so the suggestion store sees a person's
  decision. The original role keeps its old `rules`/`jev` rows, which a manual decision
  outranks.
- **An attached existing role** is typed only if it is still undecided
  (`undecided_only`). Otherwise its type stands, and the plan reports any difference.
- **A part may be left untyped** (type blank). It then goes the #303 way: `wake()` the
  drainer, and Jev asks about it.
- **Proposed types per part** (the operator can override each):
  - `rules_type(part)` where it answers;
  - President, Chair, Chairman, Chairman of the Board, Co-Chair → `org_board_member`
    (ruling 4);
  - Principal, Partner, Managing Partner → `org_owner`;
  - Secretary, Treasurer, VP → `org_officer`;
  - anything else → blank.

### D5 — the detector

`double_role_parts(title) -> list[str] | None`, in `src/core/role_split.py`:
- **Splits on** ` and `, `&`, `/`. Never on a comma: comma titles are almost always
  "Office, Unit" ("Manager, Operations").
- **Matches** when there are at least two parts and **every** part is a known office.
- **A known office** is one with a `rules_type` answer, one in `AMBIGUOUS_TITLES`, or one
  in the D4 extras (President, Chairman of the Board, VP, Owner, …).
- **One function, every use:** the worksheet, Type review, bulk accept and the admin
  warning all call it.
- **Conservative on purpose.** It misses some doubles, which a person can add or split by
  hand, rather than flag single offices. Its known-office list grows by code change.

### D6 — Type review and bulk accept

- **New reason** `double`, labelled "Double role", ranked **first** in Type review. Its row
  carries a **Split** button to the role's Split screen.
  - The row **keeps its type controls**. Typing the role there is how a person says "not a
    double": a manual `set` takes it out of the queue for good.
  - **Its own query.** The `double` rows come from a query over eligible, untyped,
    undecided roles. It is **not** gated on the org's kind (`ASKABLE`), so a double role on
    an org whose kind is still under review still reaches a person.
- **Bulk accept** gets a guard: `bulk_outcome` returns `double` for a detected title before
  any other check. Bulk accept never types it, whatever Jev answered.

### D7 — the backlog script

`scripts/split_double_roles.py`, following the conventions in `docs/RUNBOOKS.md`
§ Operational scripts:
- **`--worksheet PATH`**: writes a CSV of every eligible role the detector matches. One row
  per role: `role_id, org, title, parts, types, decision`, with parts and types
  `|`-separated and `decision` blank. The operator edits it: fixes parts and types, sets
  `decision` to `split` or `skip`, and adds rows for roles the detector missed. **`skip` means "not now"** and writes
  nothing; to rule a title a single office, type the role in Type review.
- **`--decisions PATH`**: validates every row against D3 and prints the plan:
  - per role: which part is kept, which roles are new and which existing roles get
    attached;
  - aggregate counts.
  It writes only with `--execute`. Each role splits in its own transaction, so one refusal
  doesn't stop the run, and the end report lists every refusal with its reason.
- **Privacy.** Worksheets live under `data/split-876/`, which is git-ignored, as `data/gold-303/`
  is. Only aggregates go to GitHub.

### D8 — the admin Split screen

`GET /admin/roles/{role_id}/split/`, a full page (D3 refusals show as a notice instead of
the form):
- **It shows** the title, the org and the assignments.
- **It offers one row per part**: title input plus type select, pre-filled from the
  detector. Built (2026-11-30) as four fixed rows, a row with no title ignored: the
  data's double titles name two or three offices, and fixed rows need no JS.
- **Preview.** `POST …/split/preview/` (HTMX) renders D1's plan: which part is kept, what is
  new and what is attached.
- **Submit.** `POST …/split/` applies the split. It follows the mutation-route rules: an
  HTMX partial plus a `with_flash` redirect fallback.
- **On success** it lands on the original role's page, with a flash listing the parts and
  linking to each new role.
- **Entry points:** a **Split** button in the role page header, and the Type review row
  (D6).
- **Docs:** ADMIN_PANELS gets the screen.

### D9 — the warning at admin entry

- **Where:** `POST /admin/roles/new/`, the org page's new-role row, and the inline title
  edit.
- **What:** after a successful save whose title the detector matches, a flash (built at `success` level, the #353 taxonomy's level for a save that happened; the body carries the caveat):
  "This title may name more than one role (Founder, CEO). Split it from the role page." It includes
  a link to the role's Split screen.
- **No blocking.** The save is never refused or delayed.

## Shipping

- **Two PRs on one branch line:**
  1. Core split, detector, D6 and the script. This is enough to clear the backlog.
  2. The admin Split screen and the D9 warning.
- **Version:** one minor bump per PR. There is no public-schema change, but the client
  version is still bumped and regenerated, per convention.
- **Relay to the CLI.** The cannabis-observer CLI wrote one of the 55 (via its API key,
  2026-11-26). Per the operator (2026-11-29), CannObserv/cli is asked to send one role per
  office, and is told that a re-sent double title is folded (D1). Filed as
  CannObserv/cli#1441 (2026-11-29).
- **Backlog run.** After PR 1 deploys: worksheet, then operator review, then a dry run,
  then `--execute` on the operator's OK. The #876 comment carries aggregates only.

## Left to the builder

- The module layout around `src/core/role_split.py`: dataclasses for plan and result, and
  how the script and the admin share the plan renderer.
- The exact list of extra known offices, within D5's conservative rule.
- The Split screen's markup and add/remove-part mechanics, within `docs/UI.md`,
  `docs/HTMX.md` and `docs/ACCESSIBILITY.md`.
- Test layout. Integration tests stay targeted to the new modules.
