# Role Assignments list: server-side sortable headings (design for #936)

Status: **approved 2026-12-05.** The operator approved D1 (Open replaces Edit), asked for multi-sort to match the person and role tables (Q2, Q4, Q8, Q9 revised), and chose a three-key default: Status ↑, Person ↑, Start ↓ (Q9). Brief: #936 comment 7437298531; pre-flight corrections in comment 7437394200.

## Goal

Curators can sort the **Role Assignments list** (`/admin/role-assignments/`, `#ra-table`) by any heading. The sort covers the **whole filtered list**, not only the rows on the page. It survives search, the status filter (#306), page-size changes and pagination, and it shows in the URL.

This is the first admin list sorted on the server, so it sets the pattern for People, Orgs and Roles. Those lists adopt it later and are out of scope here.

## Facts that constrain the design (`origin/main` @ `9a91881d`, production read 2026-12-05)

- **Size.** 14,667 assignments in all, 13,552 of them active. The default page is 50 rows (`PAGE_SIZE_DEFAULT`). Only a sort on the server is honest at this size: a sort in the DOM would reorder one page out of 272.
- **Gaps in the data.**
  - 2,385 active rows have no `start_date`.
  - 252 active rows are not current and have no `end_date`.
  - Every current row has a NULL `end_date`, as the CHECK requires.
  - 623 archived rows are still `is_current`.
  - No active row lacks a person or org display name, and `roles.title` is `NOT NULL`.
- **Today's order.** `_LIST_ORDER` is `is_current DESC, person_name NULLS LAST, start_date DESC NULLS LAST, ra.id`.
  - `person_name` is the display name, sorted under the database default collation, `en_US.UTF-8`.
  - The People list sorts on `sort_key COLLATE "und-x-icu"` (#123).
- **Cost [measured].** `EXPLAIN ANALYZE` used the real `_LIST_SELECT`, citation LATERAL included, over the 13,552 active rows, with LIMIT 50 at OFFSET 0 and OFFSET 13,000.

  | Order | Time |
  |---|---|
  | Today's order | 104–152 ms |
  | Person (ICU) | ~90–250 ms |
  | Org (ICU, descending) | ~90–250 ms |
  | Role (ICU) | ~90–250 ms; one cold outlier at 468 ms |
  | End ("present" CASE, descending) | ~90–250 ms |

  Every plan is a top-N heapsort near the top of the list and a ~3 MB external merge deep in it. **No index is needed.** The only index that leads with a sortable column, `(person_id, role_id, start_date)`, serves none of these sorts and isn't needed at this size.
- **How the page swaps.**
  - The search box, the status `<select>` and the page-size `<select>` each `hx-get` the list into `#ra-list-region`, using `hx-include` for the other controls.
  - Pagination links come from `macros/pagination.html` as `<a href hx-get hx-push-url>` under `hx-boost="false"`, and carry `_qs` (`q`, `status`, `page_size`).
  - The hidden-matches notice links to `show_all_url`.
  - The region is `aria-live="polite"`.
- **The script.** `sortable-table.js` binds clicks to `th[data-sort-key] > button.th-sort` inside `table[data-sortable]`. The server-sorted table must **not** carry `data-sortable`.
- **A pre-existing bug.** The row's **Edit** button links to `/{id}/edit/`, a route #100 removed. It returns 404 in production, and `test_legacy_edit_page_removed` pins the 404.

## Decisions

### Q1. Parameter shape and URL: `?sort=<key>:<dir>`

- **Grammar:** `sort=org:asc,start:desc`, an ordered list of `key:dir` pairs. This is the same form as #895's `data-sort-state`, so one vocabulary serves both kinds of table.
  - Keys: `person`, `role`, `org`, `status`, `start`, `end`, `created`.
  - Directions: `asc`, `desc`.
- **Validation never fails the request.** `sort` is a plain `str` query parameter, not a `Literal` or a `Query(pattern=…)`, so a bad value is never a 422.
  - The parser splits on `,` and keeps each pair whose key is in the allow-list, in order. A missing or unknown direction reads as `asc`.
  - A repeated key keeps its first occurrence, so the list never holds more than the 7 keys.
  - Keys and directions match lowercase only, so `Start` is an unknown key.
  - Unknown keys are dropped. If nothing valid remains, the list uses the default.
- **Canonical form:** the default sort is **never written** to a URL. No `sort` parameter means the default. Existing bookmarks, the pagination URLs of the default view, and the redirects that land on the list are all unchanged.
- **Where it is carried** (only when not the default):
  - `_qs`, so pagination carries it;
  - `show_all_url`;
  - a hidden `<input type="hidden" name="sort">` rendered **inside** `#ra-list-region`. It is re-rendered with each response, so it always holds the current sort. The search box, the status select and the page-size select add `[name='sort']` to their `hx-include`.
  - With the default sort the input is absent, so nothing is sent and the pushed URL stays clean.
  - `hx-push-url="true"` on every control puts the sort in the address bar.

### Q2. Multi-sort, with the same gestures as the person and role tables

- **The same model as #895/#935:**
  - **Click** makes a column the only key. The primary key advances ascending → descending → the default.
  - **Shift-click** (or Shift+Enter / Shift+Space) advances a column in place. A new column is added at the lowest priority, and a column that passes descending drops out.
  - Once the curator's keys are used up, ties fall through the default chain, then `ra.id`, just as #895's comparator falls back to its default chain.
- **Why:** curators get the same interaction on every assignment table. A second key the curator chooses, such as Organization ↑ then Start ↓, gives an order across 13.5k rows that no fixed chain can.
- **The cycle is ported, not reinvented.** A Python `next_state(state, key, shift, default)` mirrors `sortable-table.js`'s `nextState` rule for rule. A shared fixture, `tests/fixtures/sort_cycle_cases.json` with columns `state`, `key`, `shift`, `default` and `next`, is read by both pytest and Vitest, so the two can't drift.
- **The status line and its hint are #895's, word for word:** `Sorted by Organization (ascending), then Start (descending). Shift-click a heading to add it to the sort.`

### Q3. The composite Assignment column splits into Person, Role and Organization

- The columns become **Person · Role · Organization · Status · Start · End · Created · Actions**. All but Actions are sortable.
- **Why split:**
  - A composite cell sorted by person shows role and org text, so it suggests an order it doesn't have.
  - Sorting by **Organization** gives a view across all of an org's roles that no other admin page offers. The person and role pages already cover the other two groupings.
- **Links follow the person page's table:** Person → `/admin/people/{id}/`, Role → `/admin/roles/{id}/`, Organization → `/admin/orgs/{id}/`.
  - The link to the assignment itself moves to an **Open** button in Actions, labelled `Open assignment: <person> – <role> @ <org>`.
  - Open **replaces the broken Edit button**. Editing happens inline on the detail page, so Open is where Edit was meant to go.
  - **Approved (D1, 2026-12-05):** this fixes the 404 here rather than in a separate issue, because the split rewrites that cell anyway.
- **Sort expressions:**

  | Key | ORDER BY term |
  |---|---|
  | `person` | `pn.sort_key COLLATE "und-x-icu"`, like the People list. Today `sort_key` = `display_name` for every person; the change follows the #123 rule. |
  | `role` | `r.title COLLATE "und-x-icu"` |
  | `org` | `dn.display_name COLLATE "und-x-icu"` |

- **Width:** eight columns sit inside the existing `.table-wrapper`, which scrolls sideways on narrow screens. The browser axe sweep checks the new layout.

### Q4. Controls: the #895 heading buttons, which load the region from the server

- Each sortable heading is rendered by `sortable.html`'s `sort_th`, the macro #895 and #935 already use, so the markup, look and ARIA are the same:
  - `<button type="button" class="th-sort">` with the label / sr-only state / icon / priority spans;
  - `aria-sort` only on the primary key's `<th>`, never `none`;
  - each key's state and priority in its accessible name, after the visible label (2.5.3).
- **New, server mode:** the button also carries `id="ra-sort-<key>"`, `hx-get="<click URL>"`, `data-sort-shift-url="<Shift-click URL>"`, `hx-target="#ra-list-region"` and `hx-push-url="true"`.
  - The server computes both URLs per heading with `next_state` (Q2).
  - The table does **not** carry `data-sortable`, so `sortable-table.js` never touches it.
- **Shift-click** needs a few lines of script, because a heading can't tell the two clicks apart without JavaScript.
  - A new document-delegated `htmx:configRequest` listener, in `server-sort.js` and loaded from `base.html` like the others (#237), reads `triggeringEvent.shiftKey`. When it is set, the listener sets `detail.path` to the button's `data-sort-shift-url`.
  - In htmx 2.0.8 both the request and the pushed URL are built from that path after the event (read from the vendored build), so the address bar shows the multi-key sort.
  - A plain click needs no script.
- **Buttons, not links.** The heading's job matches #895's, and Shift-click on a link belongs to the browser: it opens a new window.
  - The URL is still pushed, so the address bar can be copied, bookmarked and reloaded.
  - The admin requires JS (#287), so a button without an `href` is within policy.
- **The status line:** `<p id="ra-sort-status" class="sort-status" role="status">`, visible like the person and role tables' line, sits **outside** the swapped region, so it lives for the whole page.
  - Each region response updates its text through `hx-swap-oob="innerHTML:#ra-sort-status"`, an existing htmx feature already used by `_api_key_new_key_modal.html`. The element stays and only its text changes, so screen readers announce it.
  - A full page load renders the text on the server.
- **Focus survives the swap.** The activated button is replaced along with the region. htmx 2.0.8 then focuses the new element with the same `id` (read from the vendored build), so a keyboard user stays on the heading, ready for another Shift-click. The browser test asserts this.

### Q5. NULLs and "present"

Every term carries an explicit `NULLS LAST`, because PostgreSQL's own default for `DESC` is NULLS FIRST. Unknown values therefore go last in both directions.

| Key | Term (`{dir}` comes from a fixed map, never from the request) | Order |
|---|---|---|
| `start` | `ra.start_date {dir} NULLS LAST` | dated rows, then unknown |
| `end` | `CASE WHEN ra.is_current THEN 'infinity'::date ELSE ra.end_date END {dir} NULLS LAST` | ↑ dated, present, unknown · ↓ present, dated, unknown |
| `status` | `CASE WHEN ra.archived_at IS NOT NULL THEN 2 WHEN ra.is_current THEN 0 ELSE 1 END {dir}` | ↑ Current, Former, Archived (#895/#935 rank; an archived row ranks Archived even when `is_current`) |
| `created` | `ra.created_at {dir}` | NOT NULL |
| `person` / `role` / `org` | as in Q3, `{dir} NULLS LAST` | `(unnamed)` last |

- "Present" is `'infinity'::date`, a real date value, so it sorts as a value. Only a former row with no end date is unknown.
- The End cell keeps showing `—` for both current and unknown rows, as #895 does. The Status column tells them apart.

### Q6. Stable pagination (#297)

- `ORDER BY` is the curator's terms in priority order, then the default keys not already used, then **`ra.id`**. A builder, `order_by(state, spec)` (Q8), replaces the `_LIST_ORDER` constant.
- `test_list_pagination_stable.py` imports `_LIST_ORDER` today. It moves to the builder and is **parametrized over every key × direction**, seeding ties on each key.
- A unit test with no database asserts three things for every key, every direction and a sample of multi-key states:
  - every built `ORDER BY` ends in `ra.id`;
  - every nullable term carries `NULLS LAST`;
  - no request text reaches the SQL.

### Q7. Reset rules

| Change | Page | Sort |
|---|---|---|
| New sort (heading) | **resets to 1** (its `href` has no `page`) | — |
| Search text | resets to 1 (as today: no `page` sent) | **kept** (`hx-include`) |
| Status filter | resets to 1 (as today) | **kept** |
| Page size | resets to 1 (as today, `hx-vals` page 1) | **kept** |
| Pagination link / hidden-matches link | as clicked / 1 | **kept** (`_qs` / `show_all_url`) |
| Reload, Back/Forward, shared link | from the URL | from the URL |

A sort that stayed on page 12 would show rows unrelated to the ones the curator was reading, so a new sort always starts at page 1.

### Q8. Reuse: share the parsing and the heading markup, not the SQL

- **`src/api/admin/list_sort.py`** (new, beside `list_status.py` and `pagination.py`):
  - `SortSpec`: the allow-list mapping each key to its code-supplied term, its labels, the default, the tie-break chain and the unique final column.
  - `parse_sort(raw, spec)`, `order_by(state, spec)`, `next_state(state, key, shift, spec)` (the Q2 cycle) and `sort_param(state, spec)` (`""` when the state is the default).
  - Pure functions, unit-tested without a database.
- **`macros/sortable.html`:**
  - `sort_th` gains two optional arguments. `server=None`, when given (`{"id", "get", "shift", "target"}`), adds the `id`, `hx-get`, `data-sort-shift-url`, `hx-target` and `hx-push-url` attributes from Q4. `th_class=""` sets the `<th>` class, e.g. `col--date` on the date columns (CR 1). Without either, the output is byte-identical to today's.
  - `sort_status_text` is reused unchanged.
  - **`server-sort.js`:** the Shift-click path swap, generic over any `[data-sort-shift-url]`.
  - Existing pins stay green: `test_people_assignments_templates.py` and the Vitest markup parity.
- **What stays per list:** each list declares its own `SortSpec`, meaning its keys, SQL terms, default and chain, in its `*_queries.py`. People, Orgs and Roles adopt the pattern in later issues.

### Q9. The `is_current DESC` prefix is removed; the default becomes Status ↑ ①, Person ↑ ②, Start ↓ ③

- **No hidden first key.** Under a hidden prefix, choosing Start ↓ would show page 1 as current rows only, while the status line read "Sorted by Start (descending)". That is the same false impression the issue gives as its reason not to sort in the DOM.
- **The default is Status ↑ ①, Person ↑ ②, Start ↓ ③,** shown as three active keys with `aria-sort="ascending"` on Status, then `ra.id`.
  - The first two keys are #935's default for the role page, rendered the same way. Start ↓ keeps today's order within one person's rows (operator decision, 2026-12-05).
  - It keeps #895's use of Status as a **visible** key, never a prefix.
  - Under the default Active filter, the first page looks as it does today: current rows first, alphabetical by person.
- **The visible changes to today's default:**
  - names sort by the ICU collation;
  - under the All filter, the 623 archived rows that are still `is_current` sort last as Archived;

## Testing

| Tier | What it covers |
|---|---|
| **Unit** (`tests/api/admin/test_list_sort.py`) | `parse_sort`: an empty value, unknown keys dropped, bad directions, repeated keys (the first wins), order kept, upper-case keys read as unknown. `next_state` over the shared cycle fixture. `sort_param`'s canonical empty default. `order_by` for every key × direction and for multi-key states: the final `ra.id`, `NULLS LAST`, no request text in the SQL. |
| **Templates** (static, no DB: `test_sortable_macro.py`, `test_role_assignments_list_templates.py`) | `sort_th` in server mode: the `id`, `hx-get`, `data-sort-shift-url`, `aria-sort` only on the primary key, priorities in the accessible names. Its output without `server` byte-identical to today's. `#ra-table` without `data-sortable`. The hidden `sort` input present only when the sort isn't the default. The OOB status line. |
| **Targeted integration** (`test_role_assignments_list_sort.py`, `test_list_pagination_stable.py`, `test_a11y_render.py`; guards `test_role_assignments.py`, `test_list_ui.py`, `test_list_status_discoverability.py`) | Every key orders the list correctly, with NULLs last both ways and "present" placed. An unknown sort gives a 200 with the default. The sort is carried in pagination hrefs, `show_all_url` and the hidden input. The #297 sweep runs over every key × direction. The Open link replaces Edit. |
| **lxml a11y tier** (`test_a11y_render.py`) | The list route as it is, plus a `?sort=start:desc` variant. |
| **Browser** (`-m browser`, `PRE_SHIP_A11Y=on`) | An axe sweep of the list with a multi-key sort. An interaction test: a click and a Shift-click (mouse, and Shift+Enter) push the right URL, move `aria-sort`, show the priorities, update the status text and **keep focus on the heading**. Search and the status filter keep the sort, a sort from page 2 lands on page 1, and Back restores the earlier sort. |
| **Vitest** (`tests/js/server-sort.test.js`, `tests/js/sortable-table.test.js`) | `server-sort.js`: Shift swaps `detail.path` to `data-sort-shift-url`; a plain click and buttons without the attribute are left alone. `nextState` over the shared cycle fixture, the parity half of Q2. |
| **Guards that must stay green** | `test_mutation_fallback_sweep.py`, `test_js_required_policy.py`, `test_aria_labels.py`, `test_people_assignments_templates.py` |

## Docs

- `docs/UI.md` § Sortable Table Headings gets a short **"Server-sorted lists"** paragraph: the `?sort=key:dir,…` contract, `list_sort.py`, `sort_th`'s server mode and `server-sort.js`, the OOB status line, the reset rules, and a pointer to this doc. UI.md sits near its 10k budget. If the context-budget guard trips, the section moves out (move-then-repoint) rather than being squeezed.
- `docs/ACCESSIBILITY.md` § Sortable headings gets one line: on a server-sorted list the heading button's `id` keeps focus across the swap, and the status line lives outside the swapped region.

## Out of scope

- People, Orgs and Roles adopting the pattern. A follow-up issue after merge, if the operator wants one.
- The public API's list ordering (#297).
- New indexes, because the measurements above show none is needed.
- Showing "present" in the End cell.
- No version bump, no public API change, and the OpenAPI hash is unchanged.
