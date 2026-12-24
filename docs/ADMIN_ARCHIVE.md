# power-map — The Admin Archive Model

How the admin archives, unarchives and hard-deletes an entity: the
`archived_at` column, the route pairs and their responses, and why unarchive is
fallible on `roles` / `role_assignments` (#424). The other server-side
conventions every admin route follows are in [ADMIN.md](ADMIN.md).

---

## Archive model

`archived_at TIMESTAMPTZ` — NULL = active, non-NULL = archived.

- Hard delete: gated on `archived_at IS NOT NULL` — every refusal is `refused_delete` (#1076, `docs/HTMX.md` § Archive gate): the reason in a warning flash; drops polymorphic rows via `delete_entity_ancillary` (#605, `docs/ANCILLARY.md`); a person or org another entity's event links to → refused, naming the links (#608)
- `POST /{id}/unarchive/`: sets `archived_at = NULL`, preserves prior `active` state (returns 409 if not archived)
- Archive: returns 409 if already archived — enforced across all entity types (orgs, people, roles, role-assignments)
- Flash on detail pages: `org_detail`, `person_detail`, `ra_detail` accept `?flash=` param via `resolve_query_flash`; add entity-specific flash keys to the module-level `_FLASH_MESSAGES` dict. `resolve_query_flash` also falls back to `SHARED_FLASH_MESSAGES` (`saved`/`removed`/`invalid`/`exists`) — the generic ancillary-fallback keys (#351) — so a target route need not re-declare them; a route-local key of the same name still wins

**Danger Zone interaction model (#281, extended #287).** The Danger Zone actions on entity-detail pages share one HTMX model across **all five** entity types (orgs, people, jurisdictions, roles, role-assignments — the last two were `<form method="POST">` holdouts until #287). Archive / unarchive / delete are `hx-post` / `hx-delete` buttons (no `<form method="POST">`), and each route branches on `is_htmx(request)`:

- HTMX, **archive/unarchive** (target = detail page) → `Response(status_code=204, headers={"HX-Location": target})`. `HX-Location` is a client-side `htmx.ajax('GET', target)` that swaps the response `innerHTML` into `<body>` — **not** a full navigation. It is safe here only because detail GET routes (`org_detail`/`person_detail`/`ra_detail`/…) render the **full page unconditionally** (no `is_htmx` branch), so the body-swap lands the whole layout.
- HTMX, **delete** (target = list page) → `Response(status_code=200, headers={"HX-Redirect": target})` — a real `window.location` navigation (#376). **Do not use `HX-Location` here:** its follow-up ajax GET carries `HX-Request`, so the list route's `is_htmx(request)` returns the `_region.html` **partial** (table only) and HTMX swaps that fragment into `<body>` — you lose header/nav/chrome. `HX-Redirect` issues a plain browser GET (no HX headers) → the list renders full `list.html`. Same pattern as `roles.py::role_delete`. The `?flash=deleted` query rides along on the navigation.
- non-HTMX → `RedirectResponse(target, status_code=303)` — same target. **Note:** the controls are bare `hx-post`/`hx-delete` buttons (no `<form>`), so they require JS; this 303 branch serves direct/non-HTMX POST clients (API, tests), **not** JS-disabled browsers, where the buttons are inert. That is the settled, admin-wide policy — see `§ JavaScript is required` (#287).

`target` for archive/unarchive is the detail page (`/admin/{entities}/{id}/?flash=archived|unarchived`); for delete it is the list page (`?flash=deleted`). The **detail vs list target** distinction is exactly why archive/unarchive can use `HX-Location` but delete must use `HX-Redirect` (list routes render partials under `is_htmx`; detail routes render full). All four entity deletes (orgs, people, jurisdictions, role-assignments) plus roles follow the `HX-Redirect` rule. 409-on-already-in-state guards fire before the branch, so they hold for both request kinds. The org "Restore from archive" control in `orgs/partials/_active_toggle.html` follows the same `hx-post` model.

**All five entities carry all three actions (#424).** People, jurisdictions, roles and role-assignments have explicit archive / unarchive / delete controls; orgs restore via the `_active_toggle.html` partial. Roles were the holdout — archive was a one-way door whose only exit was an irreversible delete — until #424 added `role_unarchive` on the people/jurisdictions shape.

**Restoring can be legitimately blocked (#424).** A **unique index partial on `archived_at IS NULL`** encodes identity among *active* rows only, so archiving a row frees its slot and a new row may reoccupy it before the restore. Four tables carry one:

| Table | Index | Slot | Unarchive path |
|---|---|---|---|
| `roles` | `uq_role_org_title` | (org, `lower(title)`) — role with no jurisdiction | `role_unarchive` — **handled** |
| `roles` | `uq_role_structural` | (org, role_type, jurisdiction, qualifier) — role with one | `role_unarchive` — **handled** |
| `role_assignments` | `uq_role_assignment_person_role_start` | (person, role, start_date) | `ra_unarchive` — **handled** |
| `role_assignment_relationships` | `uq_assignment_relationship_identity` | (from, to, rel_type) | none today |
| `citations` | `uq_citation_identity` | (entity_type, entity_id, field_name, url) | none today |

**The rule is conditional, not a fixed list of two entities:** any unarchive path onto a table in this list needs the treatment below. Relationships and citations are safe today only because nothing sets their `archived_at` back to NULL — add such a path and it inherits the hazard. `people`, `organizations`, `jurisdictions` and `entity_events` carry no `archived_at`-partial unique index, which is why their unarchive handlers are a bare `UPDATE` (verify before assuming a new table joins them: `grep -B3 'archived_at IS NULL' src/core/schema.sql | grep 'CREATE UNIQUE INDEX'`).

The treatment, on `role_unarchive` and `ra_unarchive`:

- The `UPDATE` runs inside `async with db.transaction():` — a savepoint. A plain `execute` that raises leaves the connection's transaction aborted and the response path unusable (same idiom and reason as `ra_create`, #288).
- `asyncpg.UniqueViolationError` is caught and surfaced as a **flash**, not a 409: htmx swaps no 4xx, so the curator would get only the generic "That didn't save. Try again." (#1074), not the reason. HTMX → `Response(204, headers=flash_trigger("warning", …))` (warning = reject, per `§ Flash notifications → Level taxonomy`); non-HTMX → 303 to the detail page with the shared `exists` key.
- **The message names the remedy the colliding index actually allows.** Roles branch on `jurisdiction_id`: a seat role's identity is its structural tuple (role type + jurisdiction + qualifier), not its title, so "rename it" is not on offer there — only "archive the role holding the seat". Same split as `role_create`'s create-time `UniqueViolation` branch. The conflicting title is DB-derived → `markupsafe.escape()`.
- The 409 stays for the "not archived" precondition, which is a race, not a curator-actionable state.
