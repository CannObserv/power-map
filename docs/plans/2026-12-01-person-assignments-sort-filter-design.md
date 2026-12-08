# Person Role Assignments: sortable headings and show/hide archived (design for #895 and #897)

Status: **approved 2026-12-01** (decisions a, b and c as written). #896 ("+ Add citation") needed no design. It is already on the branch.

## Goal

On the person detail page's **Role Assignments** table (`#person-assignments-table`):

- **#895:** curators can sort by any heading, through none, then ascending, then descending, with an icon showing each sort's state and direction. Curators can also sort by more than one column. The issue asked for a default of start, then end, then organization, all ascending. The operator later changed it to start, then status, then end, and then (#994) to **status, then start, then end**, all ascending (§ 3).
- **#897:** a control shows or hides archived rows and never hides them silently.

Both changes act on one table, and both must survive the tbody swaps the table already does.

## Facts that constrain the design (`origin/main` @ `9323faf5`)

- Rows: at most 34 per person; median 1, p95 12. All rows render on every load, with no pagination.
- Create, edit-save and archive replace the **whole tbody** (`hx-swap="innerHTML"`). Opening the edit row and Cancel each replace **one row** (`outerHTML`). Error paths use `HX-Retarget` to swap the form row or edit row only. The `<table>`, `<thead>` and `<section>` are never swapped.
- The page is reached by hx-boost navigation, so the script must load from `base.html`, use document-delegated listeners, and initialise on `htmx:load` as well as `DOMContentLoaded` (#237).
- Archived rows carry only **Open**: no Edit and no Archive.
- In production, 2,455 assignments have no `start_date`. `end_date` is NULL on every current row, as the CHECK requires, and on some former rows.

## Decisions

### 1. Sorting runs client-side, and the server emits the default order

- A new script, `src/static/admin/sortable-table.js`, sorts the rows already in the DOM. Round-trips to the server would add query parameters to four routes for a 34-row table.
- The script is generic: it acts on `table[data-sortable]` and `th[data-sort-key]`, and reads each row's `data-sort-<key>` attributes. The roles-page follow-up can then reuse it without changes. This PR wires up only the person table.
- `fetch_person_assignments` changes its `ORDER BY` to match the default, ending on a unique column (#297's spirit):
  ```sql
  ORDER BY CASE WHEN ra.archived_at IS NOT NULL THEN 2 WHEN ra.is_current THEN 0 ELSE 1 END,
           ra.start_date ASC NULLS LAST,
           CASE WHEN ra.is_current THEN 'infinity'::date ELSE ra.end_date END ASC NULLS LAST,
           ra.id
  ```
- The client also applies the active sort when the page loads. That re-sort is idempotent, so any difference between Postgres collation and `Intl.Collator` corrects itself immediately and never shows up later as a jump after a mutation.

### 2. Interaction: click to sort by one column, Shift-click to sort by several

Each sortable `<th>` wraps its label in a `<button type="button">`, following the APG sortable-table pattern. The Actions column isn't sortable.

| Gesture | Effect |
|---|---|
| **Click** | Makes this column the **only** sort key. If it was already the primary key, it advances: ascending → descending → back to the default order, shown as active. Any other column starts at ascending. *(Refined while building: an earlier wording read "next direction" for every column, which would have turned a first click on Organization, third in the default, into Z→A.)* |
| **Shift + click** (or Shift+Enter / Shift+Space) | Moves this column to its next direction **without touching the other keys**. A column not yet in the sort is added at the lowest priority. A column that reaches none drops out, and the remaining keys are renumbered. |

- **Why a modifier key, not "clicks add in order":** with a three-key default, an additive model makes the common request, "sort by Role only", take several clicks to clear the other keys. Plain click → single sort is what curators already expect from spreadsheets and data grids; Shift-click is the usual way to add a column in data grids (AG Grid, MUI, Tabulator).
- **Discoverability:** a visible status line above the table states the current sort and the gesture. For example: *"Sorted by Start (ascending), then Status (ascending), then End (ascending). Shift-click a heading to add it to the sort."* The line is `role="status"`, so screen readers hear each change; it is the only live region.
- **Icons** (`aria-hidden`): an unsorted column shows a muted ⇅. A sorted column shows ▲ or ▼, plus its priority number when more than one key is active. Direction never relies on colour alone.
- **ARIA:** `aria-sort` goes **only** on the primary key's `<th>`. ARIA says to set it on one header at a time, and to omit it rather than write `none`. Every other key's state is spoken through its button's accessible name: the visible label plus visually hidden text, e.g. `End, sorted ascending, priority 2`. Because the name starts with the visible label, it satisfies 2.5.3, Label in Name.

**What each column sorts by:**

| Column | Key | Missing value |
|---|---|---|
| Organization | Display name, compared with `Intl.Collator(…, {sensitivity: 'base', numeric: true})` | `(unnamed)` (NULL) goes last in both directions |
| Role | Title, same collator | `(untitled)` goes last in both directions |
| Start | ISO date | NULL goes last in both directions |
| End | ISO date; a **current** row's end means "present", which falls after every date | See § 3 |
| Status | Lifecycle rank, ascending: **Current → Former → Archived** (alphabetical order would put Archived first, which means nothing) | — |

- **Ties:** after the curator's own keys, the sort always falls back to the default chain (status, start, end) and then to the row id. Equal keys therefore always land in the same order.

### 3. The default order, and where NULLs go

- The default is **Status ↑ ①, Start ↑ ②, End ↑ ③**, shown as active on first paint, with `aria-sort="ascending"` on Status.
  - Status ascending is Current, then Former, then Archived. Current assignments lead the table; each status group runs chronologically.
  - Organization is not in the default chain. Rows equal on all three keys fall back to the row id.
  - *(Changed by the operator on 2026-12-01, after #933 shipped Start ①, End ②, Organization ③, to Start ①, Status ②, End ③; and again on 2026-12-08 (#994) to Status first.)*
- **An unknown value goes last in both directions.** An unknown start isn't "earliest", and in descending order it isn't "latest" either. Putting it last keeps dated rows together in both directions, and it matches how spreadsheets treat blanks.
- **"Present" is a value, not a gap.** A current row's End sorts after every real date when ascending and first when descending. A *former* row with no end date is unknown, so it goes last in both directions.
- So End ascending runs: dated rows, then current rows, then unknown. End descending runs: current rows, then dated rows, then unknown.

### 4. State lives on the `<table>`, isn't stored, and Back restores it

- The sort keys live in a `data-sort-state` attribute on the `<table>`. The archived visibility lives in a class on the `<table>` (§ 6). Neither element is ever swapped.
- Nothing goes in `sessionStorage` or `localStorage`. A reload, or opening the page from a link, returns to the default. `sessionStorage` would survive a reload, which is against the brief's intent. `localStorage` would carry one person's sort onto another person's page. With at most 34 rows, re-sorting costs one click.
- **Back and forward restore the last view.** The page is reached by boosted navigation, so htmx snapshots it before leaving, and Back restores that snapshot. The snapshot includes `data-sort-state`, the row order and the hide-archived class, so the curator comes back to the sort and archived visibility they left. *(Kept by the operator on 2026-12-01, after code review finding 8 showed that this note first said navigation always returned to the default. `test_browser_smoke.py` asserts both Back and reload.)*

### 5. Re-applying the state after swaps

- A document-delegated `htmx:afterSwap` listener checks whether the swap target is a `tbody` inside `table[data-sortable]`. If so, it re-applies the sort, recounts archived rows and refreshes the toggle (§ 6). This covers **create, edit-save and archive**.
- **Single-row swaps** (opening the edit row, Cancel) replace a row where it stands, so the order stays correct. `_assignment_edit_row.html` carries the same `data-sort-*` attributes as the read row, so clicking a heading while a row is in edit mode moves it with its data.
- Rows with no sort data stay **pinned** where they are, at the top: the new-assignment form row (`afterbegin`), the empty-state row and the all-archived placeholder (§ 6).

### 6. #897: the archived control

- **Control:** a `<button type="button" class="btn btn--sm btn--secondary">`, left of **+ Add assignment**, as the operator suggested.
  - Its wording matches Voice Embeddings (#284): **Show archived (N)** / **Hide archived**.
  - Its `aria-label` reads `Show N archived assignment(s)` / `Hide archived assignments`.
  - It takes no `aria-pressed`, because its label already changes and the two together read as contradictory.
- **Default: hidden.** This matches Embeddings, and 525 people carry archived rows that are noise for most edits. **N is always on the control**, so nothing is hidden silently (#306's spirit).
  - With N = 0, the control is absent, as on Embeddings. The script reveals it the moment an archive makes N ≥ 1.
- **Where it renders:** the server renders the first state: the button label, N, and the `assignments--hide-archived` class on the table. The first paint is correct before the script runs.
  - A CSS rule, `.assignments--hide-archived tr[data-archived] { display: none }`, does the hiding. It survives every swap with no JavaScript.
  - The script flips the class and recounts N from `tr[data-archived]` after each tbody swap.
- **All rows archived:** when every row is archived, `_assignment_rows.html` emits a placeholder row: *"No active role assignments — N archived hidden."* CSS shows it only under the hide class. The server re-renders the tbody on every mutation, so the placeholder is always right.
- **Archiving while archived rows are hidden:** the row disappears, and N on the control goes up by one. The flash says so as well:
  - The script adds `archived_hidden` (`1` or `0`) to every request from inside the table that carries a body, through `htmx:configRequest`. *(Changed in code review: an inherited `hx-vals` on the `<table>` was also sent with the boosted org, role and Open links, and ended up in the URL they pushed.)*
  - When `archived_hidden=1`, the archive route's flash reads *"Assignment archived. It's hidden: use Show archived to see it."* Otherwise it stays *"Assignment archived."*
  - The route reads one optional form field. The non-HTMX 303 fallback is unchanged.

## Testing

| Tier | What it covers |
|---|---|
| **Vitest** (`tests/js/sortable-table.test.js`) | The comparator: NULLs last both ways, "present", collation, the Status rank, the tie-break chain. The state machine: click and Shift-click cycles, falling back to the default, renumbering. `aria-sort` and the buttons' accessible names. Re-applying after a simulated create, save or archive swap. Single-row swaps that leave the order alone. Pinned rows. The toggle's label, count and class, and the `archived_hidden` field it adds to requests. |
| **Python unit** (static templates) | The `th` buttons and `data-sort-key`. The `data-sort-*` and `data-archived` attributes on the read and edit rows. The toggle markup. The placeholder row. |
| **Targeted integration** | `fetch_person_assignments` order: NULL starts last, current rows as "present", organization, then `ra.id`. The archive flash with and without `archived_hidden`. The detail page's initial toggle state and count. |
| **Browser** (`-m browser`, `PRE_SHIP_A11Y=on`) | The axe sweep over the person page with the new controls. An interaction test proving that a non-default sort and the hide state survive a real create, edit-save and archive. |
| **Guards that must stay green** | `test_mutation_fallback_sweep.py`, `test_js_required_policy.py`, `test_aria_labels.py` |

## Docs

- `docs/UI.md` gets a new § **Sortable table headings**: the markup contract (`data-sortable`, `data-sort-key`, `data-sort-*`), the gestures, the ARIA, the pinned rows, the hide-archived class and the placeholder. *(Correction: this note first said UI.md was at about 6k tokens. It was at about 9.5k, so the section is kept to a pointer-style contract, and UI.md now sits at its 10k budget. Its next addition should split the file.)*
- `docs/ACCESSIBILITY.md` gets a one-line pointer for the `aria-sort` rule.

## Out of scope

- The roles detail page's `#assignments-table` (Person, Start, End, Current) has the same shape. It is a follow-up issue that reuses `sortable-table.js`; this set doesn't widen to it. Shipped as #935, with the operator's default Status ↑, Person ↑ and the archived toggle.
- Server-side sort parameters, shareable sort URLs, and persisting a sort across reloads.
- Unarchiving from the person page. Archived rows keep **Open** only; restoring one happens on the assignment's own page, as it does today.
- No version bump, no public API change, and the OpenAPI hash is unchanged.
