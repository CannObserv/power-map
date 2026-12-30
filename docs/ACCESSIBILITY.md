# power-map — Accessibility (WCAG 2.2 AA)

What this repo puts in front of people, the standard it holds, the rules its
templates and scripts follow, and the test tier that enforces each. The
`ensuring-accessibility` skill reads the contract below: `a11y audit` runs its
`guard:` rows, and `writing-plans` and `coordinating-epics` run `design-review` on
work that touches the UI (#1058).

## Contract

Read by a script, so keep it to `- key: value` lines (grammar:
`bash .claude/skills/ensuring-accessibility/scripts/read-contract.sh --help`).
`tests/test_a11y_contract.py` holds it to the tests, the ship gate and axe's tags.

<!-- a11y:contract -->
- target: WCAG 2.2 AA
- surface: jinja
- surface: htmx
- surface: cli
- guard: lint | commit | uv run pytest tests/api/admin/test_aria_labels.py
- guard: contrast | commit | uv run pytest tests/api/admin/test_css.py
- guard: other | commit | uv run pytest tests/a11y/test_a11y_cli.py
- guard: render | ship | uv run --env-file /etc/power-map/.env --env-file .env pytest tests/api/admin/test_a11y_render.py -m integration
- guard: browser | ship | uv run --group browser --env-file /etc/power-map/.env --env-file .env pytest tests/api/admin/test_a11y_browser.py -m browser
- guard: interaction | ship | uv run --group browser --env-file /etc/power-map/.env --env-file .env pytest tests/api/admin/test_a11y_browser_interactions.py tests/api/admin/test_browser_smoke.py -m browser
- manual: docs/ACCESSIBILITY.md#screen-reader-testing
<!-- /a11y:contract -->

- **lint**: template source: names, row-action labels, `title`, optional cues.
- **contrast**: every colour-token pair the design uses, in all four theme blocks.
- **other**: `--help` of each shell script, piped and under a pty (§ Command-line output).
- **render** (#246): lxml over every admin GET route: names and id references resolve.
- **browser** (#300): axe on every full page, in light and in dark.
- **interaction** (#367): axe on states no route renders (modals, inline edit rows,
  merge mode), focus under sticky chrome, forced colors, what a list swap announces,
  and what a failed request says.

The `ship` rows need `TEST_DATABASE_URL`, and the browser ones Chromium. They
truncate or share one test DB, so run them one at a time.
`scripts/pre-ship.sh` does, under a lock, when a diff touches
`scripts/pre-ship-a11y-paths` (#740). There are no `trigger:` rows, because that
file is the list. Running them by hand: `docs/TESTING.md` § Browser Testing.

**Floors.** The render tier fails below 451 controls and the browser tier below 37
pages, the counts measured on 2026-12-24. Removing a page or a control on purpose
lowers its floor in the same commit.

### The WCAG 2.2 criteria

| Criterion | Here |
|---|---|
| 1.4.10 Reflow | Nothing scrolls sideways at 320 px but a table in its wrapper. Browser tier (§ Reflow) |
| 2.4.11 Focus Not Obscured | `.admin-main`'s `scroll-padding-block` clears the sticky table head, pagination and merge bars. Interaction tier |
| 2.5.7 Dragging Movements | Nothing drags. Name parts reorder with buttons. Manual |
| 2.5.8 Target Size | axe `target-size`, 24 px. `.btn` and text fields are 44 px high |
| 3.2.6 Consistent Help | No help link or contact on any page, so nothing to keep consistent. Manual |
| 3.3.7 Redundant Entry | Manual, on any flow of more than one step |
| 3.3.8 Accessible Authentication | Sign-in is exe.dev's, outside this repo |

**Known gaps:** #1088 (a table with no control in it can't be scrolled from the keyboard in
Safari, 2.1.1) and #1109 (a typeahead's list can run below the window, 2.4.7). Until they close, the admin doesn't fully meet the target.

---

## Emoji

All decorative emojis must be wrapped — never bare:

```html
<span aria-hidden="true">🌱🏛️🔍</span>
```

## Focus rings

Use `:focus-visible` (not `:focus`):

```css
outline: 2px solid var(--color-border-focus);
outline-offset: 2px;
```

## Focus after a swap

A swap can take the control that had focus with it (2.4.3). `page-focus.js`, loaded by
`base.html`, then moves focus on (#1073, #1081). No per-page work: give a page an `h1`, and
page a list with the `pagination.html` macro.

| After | Focus |
|---|---|
| A page change: a boosted link or form, or an `HX-Location` answer (archive, unarchive) | The `h1`, or the target of the link's `#fragment` |
| A refused form that renders again, sent from a field with an `id` | That field: htmx restores it, and the script leaves it |
| A list's pager | The same control, by `data-pager`; the current page's number if it's gone or disabled |
| Any other region swap: sort, search, filter, a row's buttons | Not moved. A control keeps it if it's outside the region or has an `id` |
| Back, or a request that failed | Not moved |

**The wait.** Focus moves 300 ms after the swap, and a pager's status line is written 300 ms
after that. On a pager, Orca with Firefox read both 228 times of 228, and 0 of 213 with focus
moved at the swap (gregoryfoster/skills#927). Nothing else was tried. A pager control gets no
`id`, because htmx would restore focus by it at the swap.

- Any key press moves focus at once, so Tab doesn't start from the top of the page.
- A request that replaces the page or list cancels both. Any other the person makes cancels
  the focus move. The page's own cancel nothing.

The script sets `tabindex="-1"` where needed, so nothing joins the Tab order. The ring shows
only to a keyboard user (`:focus-visible`). Nothing else announces a page change: a live
region would say the name twice.

Guards: `tests/js/page-focus.test.js`, and #1073 and #1081 in `test_browser_smoke.py`.

## Reflow

At 320 CSS px, a 1280 px window at 400% zoom, a page scrolls down only (1.4.10, #1071).
`.admin-main` scrolls by itself, so the document can read 320 px while `main` is wider:
check both.

- **A data table** goes in a `.table-wrapper` and scrolls inside it. The wrapper is positioned,
  so it also clips the visually hidden text of a form open in a row. A `table-layout: fixed`
  table also takes a `min-width`, or its last flexible column collapses and prints over the
  next. Label and value pairs take `.data-table--facts`, and wrap instead.
- **A row of controls** wraps. The narrow CSS does this for `.pagination`, `.merge-bar` and any
  inline `display:flex` outside a table, with or without a space.
- **A value with no break point** (URL, id, email) wraps in an `h1`, a `.detail-grid dd` and
  the breadcrumb. Anywhere else, give it `overflow-wrap: anywhere`.
- **The top bar's height varies** once it wraps, so nothing may be placed by `--topbar-h`.
  A window that is short as well (480 px or less) scrolls the bar, pager and merge bar away with the page.

**The off-canvas menu** (768 px and below) is `visibility: hidden` while closed, so it takes no
Tab and isn't read (2.4.3, 4.1.2). `visibility` stays out of the open state's `transition`:
with reduced motion the menu would still be hidden when `open()` moves focus into it.

Guards: `test_a11y_browser.py::test_admin_full_page_reflows` over every full page, the tests
after it (one opens the event and address forms), and the #1071 cases in `test_browser_smoke.py`. `assert_reflows` checks an open dialog too, and the #1077 cases run it on the address-confirm and merge-search ones. No guard opens the other edit rows or modals.

## Icon-only buttons

Always include `aria-label`:

```html
<button aria-label="Toggle navigation">&#9776;</button>
```

## Row-action buttons

Every `btn--sm` in a read-row partial must have `aria-label`. Multiple identical labels
("Edit", "Delete") across rows on the same page fail SC 2.4.6 / 4.1.2.

Pattern: `aria-label="[Action] [entity-specific descriptor]"`

- **[Action]**: the visible text, word for word, because a voice user says what they see
  (2.5.3 Label in Name; axe checks it, #1058): `aria-label="Cite name X"` on a button that
  reads "Cite", never "Citations for X". One of (`Edit`, `Delete`, `Archive`, `Unarchive`, `View`, `Open`, `Cite`, `Remove`, `Unlink`, `Copy`, `Revoke`, `Grant`, `Close`).
  A count that changes after render goes in an `aria-hidden` span, so the label can't go stale.
  Exception: where the visible text *is* the descriptor (the API-key scope panel's Grant buttons show the scope id, not the verb), prefix the action in the `aria-label` (`aria-label="Grant {{ st.id }}"`). WCAG 2.5.3 (Label in Name) still holds — the visible scope id is contained in the accessible name.
- **[entity-specific descriptor]**: the row's most natural identifier — name, value, address type, etc.
  Address rows use `a.address_type` (e.g. `"Edit mailing address"`) since the full formatted address is unwieldy. If an entity has two addresses of the same type, labels will collide — acceptable given the rarity of this case.

```html
<button aria-label="Edit name {{ n.name }}">Edit</button>
<button aria-label="Delete contact {{ c.value }}">Delete</button>
<button aria-label="Archive assignment at {{ ra.org_name or '(unnamed)' }}">Archive</button>
<a aria-label="Edit {{ org.canonical_name or '(unnamed)' }}">Edit</a>
```

**Excluded**: Save/Cancel in form rows (`*_form_row.html`, `*_edit_row.html`) — only one row is
editable at a time, so disambiguation is not needed. Static linting enforced by
`tests/api/admin/test_aria_labels.py`.

**Looped buttons outside `*_rows?.html`**: the lint auto-discovers `*_row.html` / `*_rows.html`
partials only. A partial that renders repeated action buttons in a loop under a different name
(e.g. `settings/partials/_api_key_scopes.html` — per-scope Revoke/Grant) hits the same SC 2.4.6
problem but is missed by the glob. Add such files to `_EXTRA_LOOPED_BUTTON_TEMPLATES` in the lint
rather than widening the glob — most non-row partials carry single buttons (Close/Save) that
legitimately need no `aria-label`. Note the lint checks `aria-label` **presence**, not accessible
name by any mechanism, so a button labeled via visible text alone still needs an `aria-label` to
pass; when adding one, fold any `.visually-hidden` descriptor into the `aria-label` (it overrides
the text-node name) so nothing is dropped. (#247)

## Status badges

Entity state (active / inactive / archived / current / former, validation status, import
action, etc.) is **always conveyed by badge text** — never by color or icon alone (WCAG
1.4.1 Use of Color). Row-level styling (`tr.is-archived` strike-through, `tr.is-inactive`
muted first cell) is **redundant** with the in-row text badge and must never be the sole
signal; the `.badge` background color is decorative reinforcement only.

When adding a status indicator, render a text label inside the `.badge`. If a state must
appear without visible text (a space-constrained icon or colored dot), expose the state
name in a `.visually-hidden` span or `aria-label`. Audit 2026-06 (#245): no color-only or
icon-only status indicators exist in the admin UI — keep it that way.

## Presence indicators (notes) (#318)

Distinct from status badges: a **presence indicator** is an icon-only marker that some
optional payload exists, not an entity state. Assignment read rows
(`people/partials/_assignment_row.html`, `roles/partials/_assignment_row.html`) show a
`role="img" aria-label="Has notes"` glyph when `ra.notes` is set. Rules:

- The indicator carries an accessible name via `aria-label` (never a bare glyph, never
  `title`) — this does **not** breach the "no icon-only *status*" rule above, because entity
  status is still conveyed by its text `.badge` alongside.
- **Never render the note text inline.** Provenance can be long or sensitive; the row shows
  only that a note exists. Read/author the text on the standalone assignment page
  (`/admin/role-assignments/{id}/` → `_notes_read.html` / `_notes_form.html`), reached via
  the row's **Open** link. The inline create/edit forms deliberately carry no notes control
  (row real estate).

## Role & assignment attachment panels (#326)

Role and role-assignment detail pages carry the same shared-factory attachment panels as
orgs/people/jurisdictions:

- **Contacts** (email + phone) and **Links** on both — `roles_{contacts,links}.py` and
  `role_assignments_{contacts,links}.py`, thin wirings of `make_contacts_router` /
  `make_links_router` (`entity_type` `'role'` / `'role_assignment'`).
- **Identifiers** on both — `roles_identifiers.py` (since #808) and
  `role_assignments_identifiers.py`. The picker excludes internal types, so the offered
  public types are `role_cannabis_observer` and `role_wa_pdc` /
  `role_assignment_cannabis_observer` respectively.
- Partials mirror the org set under `roles/partials/` and `role_assignments/partials/`
  (context id keys `role_id` / `ra_id`); detail handlers fetch the arrays into context. The
  `+ Add` buttons are gated on an active (non-archived) role/assignment; existing rows stay
  read-visible.
- **Role-level ancillary cleanup (CR).** A role's own `contact_methods`/`links`
  (`entity_type='role'`, no FK — the assignment-only `ancillary_migrate` #324 machinery does
  not cover these) must be cleaned like the assignment case, else the #326 editors orphan
  them. `src.core.ancillary_migrate` grew `rehome_role_ancillary` (merge: re-point + dedup
  onto the surviving role, its touch triggers bumping the survivor) and `delete_role_ancillary`
  (hard-delete: drop the rows; generalised to every entity type as `delete_entity_ancillary`, #605). Wired into all three role-deleting paths: `roles.py`
  hard-delete, and `role_merge.py::merge_role_into` (admin role merge, org-merge role pairs, sweep).
- **Addresses deliberately excluded** — the address editor is hand-built per entity (not a
  shared factory) and semantically thin on a role/assignment; the public observation API
  still accepts them.
- **Parent touch (#327):** these shared admin routers do raw INSERT/UPDATE/DELETE; the
  `contact_methods`/`links`/`identifiers` touch triggers bump the parent's `updated_at`, so
  an admin edit changes its detail ETag exactly as a public observation does.

## HTMX live regions

A list region is **not** a live region (#971): a swap would hand a screen reader the
whole table. Each list page renders one `role="status"` line just before its region
(`list_status`, `admin/macros/list_status.html`: "Showing 26–50 of 120.", "No matches.",
plus hidden matches; Role Assignments adds its sort), and every region template rewrites
it out of band (`list_status_oob`, on an `is_htmx` request only), after a pager once focus
has moved (§ Focus after a swap). Mutations announce
through flash. Live regions whose whole content is the message stay live: `#flash-region`,
the name-parts status, `#split-preview`, the relationship phrase. Guards:
`test_list_status.py`, `test_browser_smoke.py::test_list_swaps_announce_one_sentence`.
Design: `docs/plans/2026-12-05-list-region-announcements-design.md`.

While a request runs, its swap target carries `aria-busy="true"`. It clears when the
request ends, however it ends. No per-form work needed: `request-status.js`, loaded by
`base.html`, does this and the failure message below.

**When a request fails (#1074).** htmx swaps no 4xx or 5xx, so the page stays as it was. A
4xx, a 5xx, a dropped connection or a timeout puts one `error` flash in `#flash-region`:

| Request | Message |
|---|---|
| A write (`hx-post`, `hx-delete`, …) answered with a 4xx or 5xx | That didn't save. Try again. |
| A write that got no answer, so it may have saved | No answer from the server. Check whether it saved before trying again. |
| Any GET: search, paging, a boosted link, Back, a fragment that loads itself | That didn't load. Try again. |

- The text is one of these constants, never the response body, because `flash.js` writes HTML.
- Focus stays on the control that sent the request, so it can be retried.
- An `error` flash stays until it's dismissed, or until the same control succeeds. A
  refused delete's warning stays until it's dismissed or another flash follows (#1076, 2.2.1).
  Every other flash leaves after four seconds.
- The same message shows once for failures within a second of each other, so an outage
  doesn't stack a flash per fragment.
- A refusal the server expects is not a failure: answer 204, or `htmx_refusal`, with a
  `warning` flash that says why. A bare 4xx only ever gets the constant.
- An `error` flash leaves merge mode and its selection alone. Any other flash ends it.

**A dialog shows its own error (#1077)**, because `aria-modal` may keep a screen reader from
hearing a flash outside it. Put `data-own-errors` on its `.modal`: a failure from inside
becomes a `role="alert"` above `.modal__actions`, a new element each time, and goes when the
dialog sends again. A dialog closed by then gets the flash. A script's `htmx.ajax` must name a
`source` inside the dialog, or htmx sends from `<body>` and the error flashes.

Guards: `tests/js/request-status.test.js`, `tests/js/flash.test.js`, two #1077 lints in
`test_aria_labels.py`, and the `test_failed_*`, `*_shows_its_own_error` and `*_not_busy`
cases in `test_browser_smoke.py`.

## Sortable headings (#895)

Each sortable heading's label sits in a `<button>` inside its `<th>`. `aria-sort` goes on the primary key's `<th>` only, never `aria-sort="none"`. The other keys' state is visually hidden text inside the button, after the visible label (2.5.3, Label in Name). One `role="status"` line announces each change. On a server-sorted list (#936) the status line stays outside the swapped region, and the heading button's `id` keeps focus across the swap. Contract: [UI_TABLES.md § Sortable Table Headings](UI_TABLES.md#sortable-table-headings-895-and-archived-rows-897).

## Form labels

Every `<input>` (except `type="hidden"`), `<select>`, and `<textarea>` must have a
programmatic **accessible name**. A `placeholder` is **not** a label — it disappears on
input and many screen readers skip it (SC 1.3.1 / 4.1.2). `<select>` can't
carry a placeholder at all, so it always needs an explicit name.

Three acceptable mechanisms:

1. **Visible `<label for>`** — preferred for full-page forms (`*/form.html`) where vertical
   space is free:
   ```html
   <label for="name">Canonical name</label>
   <input id="name" name="name" type="text">
   ```
2. **Wrapping `<label>`** — when the control sits inside its label:
   ```html
   <label>Visibility <select name="visibility">…</select></label>
   ```
3. **`aria-label`** — for the dense inline form-row / edit-row grids
   (`*_form_row.html`, `*_edit_row.html`, `_event_form_row.html`) where a visible `<label>`
   would break the layout. Mirror the placeholder's intent as a concise noun phrase; keep the
   `placeholder` for the visual hint:
   ```html
   <input type="text" name="event_place_text" aria-label="Place" placeholder="Place (optional)">
   <select name="event_type_id" aria-label="Event type">…</select>
   ```

Repeated controls across rows (e.g. a per-row merge checkbox) need a **disambiguating**
descriptor, same rule as row-action buttons (SC 2.4.6):

```html
<input type="checkbox" name="merge-select" aria-label="Select {{ role.title or '(untitled)' }} for merge">
```

Do **not** rely on `title` for the accessible name (see *`title` attributes* below). Enforced
at two tiers (#246): static template lint in `tests/api/admin/test_aria_labels.py` (fast,
pre-render, per-file heuristic) and the authoritative rendered-DOM sweep in
`tests/api/admin/test_a11y_render.py` (integration tier — fetches every admin GET route and
resolves label ancestry and id references against real output).

## Optional-field cue

Inline form rows signal "(optional)" only in the `placeholder`, which assistive tech reads
unreliably (same reason `placeholder` is not a label, above). Mark an optional inline field on
**both** channels:

- **Visible:** keep the `(optional)` suffix in the `placeholder`.
- **Assistive tech:** add `aria-describedby` pointing to a `.visually-hidden` hint element
  (defined in `admin.css`). Namespace the hint `id` with the row key so multiple open rows
  don't collide.

```html
<input type="text" name="event_place_text" aria-label="Place"
       aria-describedby="event-place-opt-{{ _le_key }}"
       placeholder="Place (optional)">
<span class="visually-hidden" id="event-place-opt-{{ _le_key }}">Optional</span>
```

When the parenthetical carries more than optionality (a format hint), put the full text in the
hint: `Optional — city, postal, or street precision`.

Fields with a visible `<label>` don't need this — the label already names the field accessibly;
append `(optional)` to the label text instead. Static linting:
`tests/api/admin/test_aria_labels.py::test_optional_placeholder_cue_has_describedby`.

## Form hints

Link hint text to its input via `aria-describedby`:

```html
<input id="acronym" name="acronym" aria-describedby="acronym-hint">
<div class="form-group__hint" id="acronym-hint">Short abbreviation.</div>
```

Hint `id` convention: `{field_name}-hint`.

## Modal focus management

All modals must trap focus and restore it on close. Open modal states are axe-swept
by the interaction tier (#367), including stacked modals and the archived-entity
delete confirm. The `hx-confirm` dialog (`admin-modal.js`) is the canonical example:

- Capture `document.activeElement` (the trigger) before moving focus
- On open: focus first interactive element inside the modal
- Tab / Shift-Tab: cycle within the modal's focusable elements
- Escape: close and restore focus
- On confirm: close and restore focus, then send the request. A refused delete answers with
  a warning flash naming the reason and the next step (#1076, 3.3.1, 3.3.3)

## `title` attributes

Do **not** use the HTML `title` attribute — its tooltip is invisible to keyboard and
touch users and is announced inconsistently by screen readers, so it must never be the
sole carrier of information (table-cell expansions, badge state, button purpose).
Surface the text visibly, in a `.visually-hidden` span, or via `aria-label`:

```html
<!-- avoid: full name only reachable on mouse hover -->
<td title="{{ ident.type_full_name }}">{{ ident.type_name }}</td>
<!-- prefer: expansion exposed to assistive tech -->
<td>{{ ident.type_name }}<span class="visually-hidden"> — {{ ident.type_full_name }}</span></td>
```

Static linting enforced by `tests/api/admin/test_aria_labels.py::test_no_title_attribute`
(`data-*` attributes such as `data-title` are unaffected).

## Muted text

Minimum color: `var(--color-text-muted)`. Never use anything lighter: `--color-inactive` is
2.6:1 on a card, so it is never a text color.

## Text on a fill

Text on a brand or danger fill takes `var(--color-on-accent)`: white in light, near-black in
dark. White on the dark theme's lighter fills was 2.8–2.9:1 (#1058). A new pair goes in
`_CONTRAST_PAIRS` (`tests/api/admin/test_css.py`).

## Skip link

`.skip-link` targets `#main-content`:

```html
<a class="skip-link" href="#main-content">Skip to main content</a>
```

Hidden off-screen by default, visible on `:focus`.

## Reduced motion

All animations and transitions collapse to `0.01ms` under `prefers-reduced-motion: reduce`.

## Command-line output

For the scripts an operator runs (1.4.1, 1.3.1, 3.3.1):

- **Plain text.** No script prints color today. One that starts to turns it off for
  `NO_COLOR`, for `TERM=dumb` and off a terminal, and never lets color carry the meaning.
- **A status carries its word** (`ERROR:`, `WARN:`), and an error names the next step.
- **No spinner or `\r` redraw** off a terminal.
- **`--help` is plain**, usage first.

`tests/a11y/test_a11y_cli.py` checks the `--help` of each script in
`tests/a11y/conftest.py`. It is the skill's file, copied unedited: re-copy it, never patch
it. Left out, because they take no `--help`: `scripts/check_version_sync.sh`,
`scripts/deploy_hooks.sh` and `scripts/load-env.sh` (both sourced),
`scripts/sync-schema-to-do.sh`, `scripts/write-db-secrets.sh`. The Python scripts under
`scripts/` have no guard: review them by hand.

## Screen-reader testing

The static lints in `tests/api/admin/test_aria_labels.py` catch missing accessible names
structurally, but cannot verify the *announced experience*. Manually screen-read admin
changes that touch **forms, tables/rows, modals, badges, or live regions** before merging.

**Recommended combos** (cover at least one; use both platforms for high-traffic flows):

| Platform | Screen reader | Browser |
|---|---|---|
| macOS | VoiceOver (⌘F5) | Safari (primary), Chrome |
| Windows | NVDA (free) | Firefox (primary), Chrome |
| Linux | Orca | Firefox |

**Checklist:**

- **Forms** — every field announces a name + role; `(optional)` is spoken; hints
  (`aria-describedby`) are read.
- **Row actions** — repeated "Edit"/"Delete" buttons announce their entity-specific label,
  not a bare verb.
- **Status badges** — the state word ("Archived", "Inactive") is spoken; nothing conveys
  state by color or icon alone.
- **Table cells** — no information is mouse-hover-only (no `title`-only expansions).
- **Modals** — focus moves in on open, is trapped, and returns to the trigger on close
  (Esc + button); the modal exposes an accessible name.
- **Live regions** — flash messages and list status lines are announced without stealing
  focus; a list swap says one sentence, not the table (#971); a failed request is
  announced once, in the merge modal too (#1074); a refused delete says its reason (#1076).
- **Skip link** — the first Tab from page load reveals "Skip to main content" and jumps to
  `#main-content`.

**When:** before merging any admin-template change that adds or restructures the element
types above. Pure copy or style tweaks that don't change structure or semantics don't
require a manual SR pass.
