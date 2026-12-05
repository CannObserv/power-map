# Role Assignments list: server-side sortable headings (design for #936)

Status: **awaiting approval**. Brief: #936 comment 7437298531; pre-flight corrections in comment 7437394200.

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

- **Grammar:** `sort=start:desc`. This is the same `key:dir` form as #895's `data-sort-state`, so one vocabulary serves both kinds of table.
  - Keys: `person`, `role`, `org`, `status`, `start`, `end`, `created`.
  - Directions: `asc`, `desc`.
- **Validation never fails the request.** `sort` is a plain `str` query parameter, not a `Literal` or a `Query(pattern=…)`, so a bad value is never a 422.
  - The parser splits on `,`, then takes the **first** pair whose key is in the allow-list. A missing or unknown direction reads as `asc`.
  - Keys and directions match lowercase only, so `Start` is an unknown key.
  - Unknown keys are ignored. If nothing valid remains, the list uses the default.
  - A URL written by a later multi-key version therefore still works here.
- **Canonical form:** the default sort is **never written** to a URL. No `sort` parameter means the default. Existing bookmarks, the pagination URLs of the default view, and the redirects that land on the list are all unchanged.
- **Where it is carried** (only when not the default):
  - `_qs`, so pagination carries it;
  - `show_all_url`;
  - a hidden `<input type="hidden" name="sort">` rendered **inside** `#ra-list-region`. It is re-rendered with each response, so it always holds the current sort. The search box, the status select and the page-size select add `[name='sort']` to their `hx-include`.
  - With the default sort the input is absent, so nothing is sent and the pushed URL stays clean.
  - `hx-push-url="true"` on every control puts the sort in the address bar.

### Q2. A single key, plus a fixed tie-break chain

- One key at a time. Ties then fall through a **fixed chain**, the default order with the chosen key removed: **Status ↑ → Person ↑ → Start ↓ → `ra.id`**.
- **Why not Shift-click multi-sort here:**
  - The controls are links (Q4), and Shift-click on a link belongs to the browser: it opens a new window. Taking it over would need JavaScript on every heading and would break a gesture people already know.
  - On a 13.5k-row list, a second key mostly decides the order of ties, and the fixed chain already does that predictably.
  - One key keeps the URL, the parser and the ARIA simple: one `aria-sort`, no priority numbers.
  - #895 is multi-key because its table holds at most 34 rows and re-sorts at no cost. That reason doesn't carry over.
- **The status line** (Q4) says `Sorted by Start (descending).`, without #895's Shift-click hint.

### Q3. The composite Assignment column splits into Person, Role and Organization

- The columns become **Person · Role · Organization · Status · Start · End · Created · Actions**. All but Actions are sortable.
- **Why split:**
  - A composite cell sorted by person shows role and org text, so it suggests an order it doesn't have.
  - Sorting by **Organization** gives a view across all of an org's roles that no other admin page offers. The person and role pages already cover the other two groupings.
- **Links follow the person page's table:** Person → `/admin/people/{id}/`, Role → `/admin/roles/{id}/`, Organization → `/admin/orgs/{id}/`.
  - The link to the assignment itself moves to an **Open** button in Actions, labelled `Open assignment: <person> – <role> @ <org>`.
  - Open **replaces the broken Edit button**. Editing happens inline on the detail page, so Open is where Edit was meant to go.
  - *Operator call:* this fixes the 404 here rather than in a separate issue, because the split rewrites that cell anyway.
- **Sort expressions:**

  | Key | ORDER BY term |
  |---|---|
  | `person` | `pn.sort_key COLLATE "und-x-icu"`, like the People list. Today `sort_key` = `display_name` for every person; the change follows the #123 rule. |
  | `role` | `r.title COLLATE "und-x-icu"` |
  | `org` | `dn.display_name COLLATE "und-x-icu"` |

- **Width:** eight columns sit inside the existing `.table-wrapper`, which scrolls sideways on narrow screens. The browser axe sweep checks the new layout.

### Q4. Controls: links styled as the #895 buttons, with the #895 ARIA

- Each sortable heading is `<th scope="col" [aria-sort]>` holding `<a class="th-sort" id="ra-sort-<key>" href="…" hx-get="…" hx-target="#ra-list-region" hx-push-url="true">`. The thead sets `hx-boost="false"`, as pagination does.
- **Why links, not buttons:**
  - Activating a heading moves to a new URL that can be shared, bookmarked and opened in a new tab. That is a link's role, and the pagination macro already uses this form on this page.
  - #895 used buttons because its sort never left the page.
  - The `href` also serves a non-HTMX client (#287): a full page render.
- **Same look and the same ARIA** as `sortable.html`:
  - the `.th-sort__label` / `.th-sort__state` (sr-only) / `.th-sort__icon` spans;
  - `aria-sort` only on the active key's `<th>`, never `none`;
  - an accessible name that starts with the visible label, e.g. `Start, sorted descending` (2.5.3).
  - CSS gains `a.th-sort { text-decoration: none; }`. Colour is already `inherit`.
- **The status line:** `<p id="ra-sort-status" role="status" class="sr-only">` sits **outside** the swapped region, so it lives for the whole page.
  - Each region response updates its text through `hx-swap-oob="innerHTML:#ra-sort-status"`, an existing htmx feature already used by `_api_key_new_key_modal.html`. The element stays and only its text changes, so screen readers announce it.
  - A full page load renders the text on the server.
- **Focus survives the swap.** The activated link is replaced along with the region. htmx 2.0.8 then focuses the new element with the same `id` (read from the vendored build), so a keyboard user stays on the heading. The browser test asserts this.
- **The click cycle mirrors #895's plain click:**
  - another column → ascending;
  - the active column, ascending → descending;
  - the active column, descending → back to the default.
  - The server computes each heading's `href` from that cycle.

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

- `ORDER BY` is the chosen term, then the chain terms with that key removed, then **`ra.id`**. A builder, `list_order(state)`, replaces the `_LIST_ORDER` constant.
- `test_list_pagination_stable.py` imports `_LIST_ORDER` today. It moves to the builder and is **parametrized over every key × direction**, seeding ties on each key.
- A unit test with no database asserts three things for every key and direction:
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
  - `parse_sort(raw, spec)`, `order_by(state, spec)`, `next_state(state, key, spec)` (the Q4 cycle) and `sort_param(state, spec)` (`""` when the state is the default).
  - Pure functions, unit-tested without a database.
- **`macros/sortable.html`:**
  - The inner spans move into a private macro, shared by `sort_th` (#895's buttons, output unchanged) and a new `sort_link_th(key, label, state, href, id)`.
  - `sort_status_text` gains `hint=true`. The server-sorted list passes `hint=false`.
  - Existing pins stay green: `test_people_assignments_templates.py` and the Vitest markup parity.
- **What stays per list:** each list declares its own `SortSpec`, meaning its keys, SQL terms, default and chain, in its `*_queries.py`. People, Orgs and Roles adopt the pattern in later issues.

### Q9. The `is_current DESC` prefix is removed, and Status becomes the visible default key

- **No hidden first key.** Under the old prefix, choosing Start ↓ would show page 1 as current rows only, while the status line read "Sorted by Start (descending)". That is the same false impression the issue gives as its reason not to sort in the DOM.
- **The default is Status ↑, then the chain (Person ↑, Start ↓, `ra.id`),** with `aria-sort="ascending"` on Status.
  - This matches #935's operator decision for the role page (Status ↑, Person ↑).
  - It keeps #895's use of Status as a **visible** key, never a prefix.
  - Under the default Active filter, the first page looks as it does today: current rows first, alphabetical by person.
- **The only visible changes to today's default:**
  - names now sort by the ICU collation;
  - under the All filter, the 623 archived rows that are still `is_current` sort last as Archived instead of among the current rows.

## Testing

| Tier | What it covers |
|---|---|
| **Unit** (`tests/api/admin/test_list_sort.py`) | `parse_sort`: an empty value, unknown keys, bad directions, several pairs (the first valid one wins), upper-case keys read as unknown. `next_state`'s cycle. `sort_param`'s canonical empty default. `order_by` for every key × direction: the final `ra.id`, `NULLS LAST`, no request text in the SQL. |
| **Templates** (static, no DB) | `sort_link_th` markup: `aria-sort` only on the active key, the sr-only state, the `id`, `hx-get`/`href` parity. `sort_th`'s output byte-identical to today's. `#ra-table` without `data-sortable`. The hidden `sort` input present only when the sort isn't the default. The OOB status line. |
| **Targeted integration** (`test_role_assignments.py`, `test_list_pagination_stable.py`, `test_list_ui.py`, `test_list_status_discoverability.py`) | Every key orders the list correctly, with NULLs last both ways and "present" placed. An unknown sort gives a 200 with the default. The sort is carried in pagination hrefs, `show_all_url` and the hidden input. The #297 sweep runs over every key × direction. The Open link replaces Edit. |
| **lxml a11y tier** (`test_a11y_render.py`) | The list route as it is, plus a `?sort=start:desc` variant. |
| **Browser** (`-m browser`, `PRE_SHIP_A11Y=on`) | An axe sweep of the list with a non-default sort. An interaction test that a heading click pushes the URL, moves `aria-sort`, updates the status text and **keeps focus on the heading**. Search and the status filter keep the sort, a sort from page 2 lands on page 1, and Back restores the earlier sort. |
| **Vitest** | Only if JS changes. None is planned: `sortable-table.js` is untouched, and the template test pins that `#ra-table` lacks `data-sortable`. |
| **Guards that must stay green** | `test_mutation_fallback_sweep.py`, `test_js_required_policy.py`, `test_aria_labels.py`, `test_people_assignments_templates.py` |

## Docs

- `docs/UI.md` § Sortable Table Headings gets a short **"Server-sorted lists"** paragraph: the `?sort=key:dir` contract, `list_sort.py`, `sort_link_th`, the OOB status line, the reset rules, and a pointer to this doc. UI.md sits near its 10k budget. If the context-budget guard trips, the section moves out (move-then-repoint) rather than being squeezed.
- `docs/ACCESSIBILITY.md` § Sortable headings gets one line: a server-sorted heading is a link, its `id` keeps focus across the swap, and its status line lives outside the swapped region.

## Out of scope

- People, Orgs and Roles adopting the pattern. A follow-up issue after merge, if the operator wants one.
- Multi-key sort on server-sorted lists.
- The public API's list ordering (#297).
- New indexes, because the measurements above show none is needed.
- Showing "present" in the End cell.
- No version bump, no public API change, and the OpenAPI hash is unchanged.
