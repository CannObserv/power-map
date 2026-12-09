# power-map — Admin Table & List Conventions

The conventions admin tables and lists follow, built on the components in
[UI.md](UI.md): empty-state rows and the tbody contract, `hx-push-url` on list
filters, the re-sort response, sortable headings and archived rows, and the
row-key contract every multi-instance form-row partial follows.

---

## Empty-State Table Rows


Every `<tbody>` that can be empty carries a fallback row via Jinja `{% else %}`, marked `data-empty-row`:

```html
{# admin/orgs/partials/_name_rows.html #}
{% for n in names %}
{% include "admin/orgs/partials/_name_row.html" %}
{% else %}
<tr data-empty-row><td colspan="5" style="text-align:center;color:var(--color-text-muted)">No names</td></tr>
{% endfor %}
```

- `colspan` must match the actual column count of the table.
- Text: `"No {plural noun}"` — lower-case, no punctuation.
- Color: `var(--color-text-muted)` — never a lighter value.
- No icon, no call-to-action link inside the cell — those belong in the section header row.
- `data-empty-row` is the stable marker tests and scripts key on — never the text.

### The tbody contract (#683)

A per-row swap can't add or drop the empty-state row: adding the first item left "No …" below it, deleting the last left a bare tbody. So on a multi-value detail table **the server owns the whole tbody**:

- The loop above lives in one `_<x>_rows.html` partial, fed by one module-level fetch function (`fetch_links`, `fetch_citations`, …). The detail page `{% include %}`s it inside `<tbody>`; every create / edit / delete route renders it. First paint and every write share one query and one template.
- Write controls (new-row form, edit-row form, Delete) target the tbody: `hx-target="#<x>-table tbody" hx-swap="innerHTML"` — never `#<x>-row-<id>` or `closest tr`.
- A validation error re-renders the form row with `headers=retarget_form_row("<x>-row-new" | f"<x>-row-{id}")` (HX-Retarget + `HX-Reswap: outerHTML`), so only that row is replaced. Status 200 for HTMX — htmx swaps no 4xx; `form_row_status(request, errors, 422, row_id)` keeps the 4xx for non-HTMX clients. Both helpers live in `src/api/admin/deps.py`.
- Cancel on a new row removes it client-side; the empty-state row, never removed, stays exactly once.
- A modal that finishes a write (the address confirm modal's Keep / Accept) targets the same tbody.
- Settings tables too (#687). API-key Generate swaps in its key modal, so the tbody goes out of band inside `<template>` (the parser drops a bare `<tbody>`).
- Trade-off: a write re-renders every row, so an edit row or citations sub-row left open elsewhere in the same table closes. Accepted — the alternative is per-row OOB bookkeeping, the bug class this replaced.

Guards: `tests/api/admin/test_empty_state_sweep.py` (static — row-targeting write controls, unmarked empty rows, detail pages inlining an empty row, unretargeted or 4xx form-row renders; its allowlist: pins and the list-page delete modal) and `tests/api/admin/test_empty_state_tables.py` (each section's add-first / edit / bad save / delete-last round trip). Settings: `test_settings_tbody.py`. Real-htmx seams: `test_browser_smoke.py`'s `test_empty_state_row_follows_the_tbody` and `test_api_key_tbody_follows_create_and_delete`.

### Jinja2 include variable scoping

`{% include %}` shares the caller's full template context, but the partial uses variables by name. If a partial references `person_id` while the outer template's context only contains `person`, bind it around the include:

```html
{% with person_id=person.id %}{% include "admin/people/partials/_name_rows.html" %}{% endwith %}
```

Do this for every `{% include %}` of that partial in the same template — Jinja2 `{% set %}` in a `{% for %}` loop does not leak out of the loop body.

---

## `hx-push-url` on List Filters


All list-view search inputs and filter selects include `hx-push-url="true"` so that filter state is reflected in the browser URL. This enables:

- Bookmarking a filtered view
- Browser back/forward restoring the filter state
- Copying the URL to share a filtered result

```html
<input type="search" name="q" value="{{ q }}"
       hx-get="/admin/orgs/"
       hx-trigger="input delay:300ms, search"
       hx-target="#orgs-list-region"
       hx-include="[name='status'],[name='page_size']"
       hx-push-url="true">

<select name="status"
        hx-get="/admin/orgs/"
        hx-trigger="change"
        hx-target="#orgs-list-region"
        hx-include="[name='q'],[name='page_size']"
        hx-push-url="true">
  ...
</select>
```

- Each filter `hx-include`s the other active filters so the URL reflects the full combined state.
- Page-size selects add `hx-vals='{"page": 1}'` to reset pagination on page-size change.
- No `aria-live` on the region: its status line announces each swap (#971, `docs/ACCESSIBILITY.md`).

---

## Re-sort Response: `_rows.html` vs. `_row.html`


Row-level HTMX editing normally returns a single updated row (`hx-swap="outerHTML"` on `#{row-id}`). When a mutation can change the **sort order** of the table, return a full tbody replacement instead.

### When to use each

| Response | Swap | Use when |
|---|---|---|
| `_row.html` single row | `hx-target="#{row-id}" hx-swap="outerHTML"` | Edit doesn't affect ordering (value, label, URL) |
| `_rows.html` full tbody | `hx-target="#{table-id} tbody" hx-swap="innerHTML"` | Edit may reorder (canonical flag, type affecting sort) |

### `_rows.html` partial

A minimal partial that re-renders all rows from a fresh sorted query result:

```html
{# admin/{entity}/partials/_{subsection}_rows.html #}
{% for n in names %}
{% include "admin/{entity}/partials/_{subsection}_row.html" %}
{% else %}
<tr><td colspan="4" style="text-align:center;color:var(--color-text-muted)">No names</td></tr>
{% endfor %}
```

The route fetches all rows with the canonical sort (`ORDER BY is_canonical DESC, name_type, name`) and passes the full list as `names` (or equivalent). The client-side `hx-target` on the form points at `#{table-id} tbody`.

### Non-HTMX path

Always use `RedirectResponse` to the detail page — the full page reload re-renders with the correct sort naturally.

### New-row (create) also uses `_rows.html`

Even the create route uses `_rows.html` (not the new single row) when the new row must be inserted in sorted position rather than prepended. Contrast with `docs/UI.md` § Section-Level Add Button (section-level add button) where `hx-swap="afterbegin"` prepends the blank form row — create POST then replaces the full tbody to insert the saved row in its sorted position.

---

## Sortable Table Headings (#895) and Archived Rows (#897)

`sortable-table.js` sorts a fully rendered table client-side (person, role #935 assignments). Gestures, NULL rules: `docs/plans/2026-12-01-person-assignments-sort-filter-design.md`; ARIA: [ACCESSIBILITY.md § Sortable headings](ACCESSIBILITY.md#sortable-headings-895).

- **Markup:** `table[data-sortable][data-sort-default][data-sort-status]`; headings `th[data-sort-key][data-sort-type] > button.th-sort` (`admin/macros/sortable.html`); rows `tr[data-sort-id][data-sort-<key>]`, the edit row too. Rows without `data-sort-id` stay pinned on top.
- **State lives on the `<table>`:** `data-sort-state`, re-applied after each tbody `htmx:afterSwap`. The server's `ORDER BY` equals the default.
- **Archived rows** (`archived-toggle.js`): `.table--hide-archived` hides `tr[data-archived]` (CSS); `button[data-archived-toggle="<table id>"]` flips it and keeps its N; `tr[data-archived-placeholder]` stands in when all are archived. `archived_hidden` rides the table's writes, never `hx-vals` (inherited, it leaks into a boosted link's URL).
- **Server-sorted lists** (#936): SQL sort via `list_sort.py`, headings in `server` mode, no `data-sortable`; status line outside the region. Design: `docs/plans/2026-12-05-role-assignments-list-sort-design.md`.

---

## Multi-instance form-row partials: row-key contract


Inline form-row partials under `src/templates/admin/**/partials/_*_form_row.html` may render multiple times in the same DOM (e.g. an inline "+ Add" row alongside an open edit drawer for the same entity type). Without a per-row id suffix, the second `initTypeaheadCombobox(...)` call resolves every `getElementById` lookup to the first form's elements — typing in form #2 silently mutates form #1's hidden field and form #2's listbox never renders. (Issue #125 surfaced this on the person-name typeahead row.)

### Convention

Every multi-instance form-row partial accepts an optional `row_key` template variable, defaulting to `'new'` for the standard "+ Add" inline row:

```jinja
{# Module-level header — point at this STYLE.md section, not a paragraph per file #}
{%- set row_key = row_key | default('new') -%}
<tr id="entity-row-{{ row_key }}">
  <input id="entity-search-display-{{ row_key }}"
         aria-controls="entity-search-results-{{ row_key }}" ...>
  <input type="hidden" id="entity-id-hidden-{{ row_key }}" name="entity_id">
  <ul id="entity-search-results-{{ row_key }}" ...></ul>
  <script>
    window.initTypeaheadCombobox({
      inputId: 'entity-search-display-{{ row_key }}',
      listboxId: 'entity-search-results-{{ row_key }}',
      hiddenId: 'entity-id-hidden-{{ row_key }}',
    });
  </script>
</tr>
```

Rules:

- Every `id="..."` gets the `-{{ row_key }}` suffix.
- Matching `aria-controls` and `initTypeaheadCombobox` arguments get the same suffix.
- `name=` attributes stay unchanged so form submission posts the right field.
- Callers can omit `row_key` for the standard inline-add row; pass `row_key=<entity.id>` (or any unique-on-the-page string) for edit drawers and other multi-row contexts.
- The standard inline-add row renders `id="<entity>-row-new"` (the `'new'` default). Its "+ Add" button opts into the duplicate-row guard via `data-new-row-id="<entity>-row-new"` (+ `hx-sync="this:drop"`), and the new-row Cancel dispatches `powerMap:newRowClosed` — see `docs/ADMIN.md` ("+ Add duplicate-row guard"). Wire all three when adding a new multi-instance partial.

### Singleton-only partials

Some partials are guaranteed singletons (one parent per org, one org field per role, one open merge modal at a time). They DO NOT need the row-key dance — but the audit conclusion belongs in the partial's top-of-file comment so future contributors don't copy the singleton pattern into a multi-instance flow:

- `src/templates/admin/orgs/partials/_parent_form.html` — singleton (swap target `#parent-row`)
- `src/templates/admin/roles/partials/_org_form.html` — singleton (swap target `#org-field`)
- `src/templates/admin/orgs/_merge_search_modal.html` — modal portal pattern (one open at a time)

### Test coverage

`tests/js/typeahead-row-key-collision.test.js` is the regression guard. It builds two forms in the same DOM with distinct row-keys, evals the real `typeahead-combobox.js` factory, and asserts a selection in form B never mutates form A's hidden field — and that `aria-controls` on each input points at its own listbox. Add cases there when introducing a new multi-instance partial.
