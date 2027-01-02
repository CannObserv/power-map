# Merge selection across searches: design (#1128)

**Status:** approved 2027-01-01, for the Organizations, People and Roles lists.

## Goal

A curator can pick a merge pair that no single search finds ("Grow Op Farms", and its brand
"Phat Panda") without losing the first pick.

## What happened before

All three lists share `src/static/admin/merge-mode.js`.

- Each list refresh cleared the selection, by design (#250).
- The merge bar vanished after a search. `htmx:afterSwap` showed it, then htmx's settle step put
  the server's `style="display:none"` back, because the bar keeps its `id` across the swap.
  Measured in Chromium: `flex` at `afterSwap`, `none` at `afterSettle`.
- Fewer than two results disabled the button while it read "Cancel merge".
- A refused merge's `warning` flash (#523) ended merge mode.

## Approaches

| Approach | Trade-off |
|---|---|
| **Pin the rows in the browser (chosen)** | One change in the shared script, no route change. The script owns a few rows the server didn't render |
| Keep the selection in the merge bar only | Smallest change, but the row is out of sight and can't be unticked |
| Server renders the pinned rows | Always fresh rows, but the ids travel through three routes, their queries and the pushed URL |

## Decisions

- **The selection ends** when the merge succeeds, on Cancel, or on leaving the list. It survives a
  refused merge, a closed preview, and the same list loading as a whole page ("Show all").
- **Rows move only on a refresh.** Ticking a box moves nothing under the pointer or the focus. An
  unticked pinned row stays until the next refresh, so a misclick can be undone.
- **Pinned rows get their own `<tbody>`** with a `scope="rowgroup"` heading, "Selected to merge".
  The caption still counts the results alone.
- **A search says what is still selected** (added 2027-01-02, from the review). The list's status
  line (#971) gets a second sentence after the count: `Still selected to merge: "Grow Op Farms".`
  One line, so one announcement. Like the pinned rows, it changes only on a refresh or Cancel.
- **A result that is also pinned is hidden, not removed**, so Cancel can show it again.
- **Visual state is applied twice**, on `htmx:afterSwap` and `htmx:afterSettle`.

## Out of scope

- The org detail page's roles table (`role-merge.js`), which is never swapped wholesale.
- Paging in merge mode: the pager stays hidden.
- Setting a carried-over name's type (`dba`) in the merge preview.
