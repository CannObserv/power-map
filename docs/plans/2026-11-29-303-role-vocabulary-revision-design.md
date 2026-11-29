---
title: "#303 role vocabulary, revised: one org vocabulary for public and private orgs"
date: 2026-11-29
status: draft (awaiting operator approval)
supersedes: 2026-11-24-org-role-type-vocabulary-design.md (D1 and D2 in part; D3–D7 stand)
---

# #303 role vocabulary, revised

## Why

The role gold set (#303 comment 7249176170) showed the original split costing more than it bought. D1 kept `org_*` off every public office, so seats on public boards, councils and commissions were `none`. That exclusion was the whole reason `org_board_member` failed the bar: Jev read 13 of the 23 public seats as board seats unprompted, and the rule "Board Member" was wrong on 7 government boards. The operator's reading (2026-11-29): **an organization is an organization first, public or private.** Splitting the two adds confusion to the system and answers no question better. The planned public-office vocabulary (#913) is closed as superseded.

Two more calls came with it. The `org_executive` / `org_officer` line is thin: both are high-level staff leadership. Jev never confused them in 305 roles, so the merge is for simplicity, not accuracy. Its cost is that "who heads org X" is no longer typed, though the title still carries it. And everyone else on staff gets a designation, `org_staff`, instead of `none`: completeness is chosen over the #266 aggregation test, which reserved `org_staff` in the original D1.

## The vocabulary (replaces D1's table)

| slug | display name | concept |
|---|---|---|
| `org_owner` | Organization Owner | holds equity or ownership (incl. a principal or partner of a small firm) |
| `org_founder` | Organization Founder | founded the org |
| `org_officer` | Organization Officer | **leads the org or one of its major functions**: the chief executive, the C-suite, vice presidents, general counsel, an agency director or deputy director, a division head; an elected or appointed head of a public body (Mayor, Governor, County Executive, Attorney General, an elected Prosecuting Attorney); a judge |
| `org_board_member` | Organization Board Member | a seat on a governing or advisory body: a board, council, commission or advisory committee, public or private, including its chair |
| `org_member` | Organization Member | a member of a membership org (association, coalition, union, co-op, network); review-only, as before |
| `org_lobbyist` | Organization Lobbyist | lobbies for or on behalf of the org, as staff or under contract |
| `org_staff` | Organization Staff | **new**: everyone else employed there: managers, coordinators, specialists, analysts, staff attorneys, assistants, employees |

- **`org_executive` is retired** into `org_officer`. No role carries it today. Its retirement follows the `member` precedent (#266): a guarded `DO` block deletes the seeded row only when no role references it, and otherwise warns. The 106 live rules suggestions naming it are replaced by the next rules run.
- **`org_staff` is seeded** at the next free id in the seed's Crockford sequence (`01KX…0Q`), `shared`, with no jurisdiction flags.
- **`none`** now means no type fits: a title naming two roles (#876), or a title that isn't a position at the org.

## Public bodies (replaces D1's public-office exclusion; D2 narrows)

- `org_*` applies to a non-jurisdictional role on **any** org, public or private.
- **Unchanged:**
  - jurisdictional seats keep the types their producers set (`state_senator`, `committee_member`, …) and are never classified;
  - legislature and party orgs keep their own vocabularies (`committee_`, `chamber_`, `legislature_`, `party_`), so D2's guard stays as built (by org kind, or an identifier implying one);
  - D2's ambiguous titles still get no rules answer.

## The operator's earlier rulings, carried

- Principal / Partner / Managing Partner → `org_owner`.
- An association's President → `org_board_member`; its Secretary and Treasurer → `org_officer`.
- A President or Managing Director → `org_board_member`, the more powerful role.
- Agency lobbying staff (a legislative or state relations director) → `org_lobbyist`.
- An agency deputy director → `org_officer` (now inside its definition).
- "President & CEO" is a double role for #876. Split, it would be `org_board_member` plus `org_officer`.

## What changes in the build (PR 2, #914, reworked before merge)

- **Seed:** add `org_staff`, retire `org_executive`, and update the display names and docs (`SCHEMA_INDEXES.md` rule 2 and the catalog, `API_ROLES.md`). This is a change to the vocabulary producers may emit, so it takes a **minor bump** and a client regen (version only), as D7's seed did.
- **Rules** (`role-rules-3`): D1's executive titles (CEO, Chief Executive Officer, Executive Director, Interim Executive Director) suggest `org_officer`. "Board Member" and the other board titles now apply on government boards too. "Employee" and "Staff", as exact titles, suggest `org_staff`.
- **Jev's question:** the criteria follow the table above. A changed question means a full re-score.
- **The gold set:** relabelled under this revision. That means public seats, executive merged into officer, staff for the long tail, and judges and elected heads as officer. I draft the changes; you review the unsure rows plus a random 30; then a re-score, about 0.22 M tokens.
- **Observo relay**, with the operator's consent, after deploy: `org_executive` is gone (fold into `org_officer`), and `org_staff` is added.
- **PR 3** keeps its shape. Its trust set comes from the re-score.

## Out of scope

- The jurisdictional seat types (unchanged).
- Splitting double roles (#876).
