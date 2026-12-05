# List region announcements — design (#971)

**Status:** approved 2026-12-05 — D1–D3 as recommended; the real screen-reader check is deferred.

## Goal

A search, filter, page or sort change on an admin list tells a screen-reader
user, in one short sentence, what they are now looking at — instead of reading
the whole table, or nothing.

## What happens today (measured)

Rule since #19 (`530e402c`): every HTMX swap target carries
`aria-live="polite" aria-atomic="false"` (`docs/ACCESSIBILITY.md` § HTMX live
regions, `docs/HTMX.md` § Live regions, `docs/UI.md` list filters). Ten
regions follow it: eight list regions (people, orgs, roles, jurisdictions,
pins, activity names, classification review, role assignments) and the two
duplicates regions (people, orgs).

An htmx swap replaces the region's children, and a polite live region announces
its *additions* (`aria-relevant` default `additions text`): the new table is
an addition, so its whole text is handed to the screen reader.

Spike: `@guidepup/virtual-screen-reader` 0.33 (ARIA live-region rules) inside
real Chromium on the live admin pages, real htmx doing the swap; read-only
GETs; nothing kept in the repo.

| Swap | Today | Region `aria-live` removed, nothing added |
|---|---|---|
| Role Assignments, sort click (25 rows) | 5 announcements, ~418 words: caption, every heading, all 25 rows, pagination | 28 words: the #936 sort line |
| Role Assignments, Next page | ~436 words | 40 words — the sort line again, no page or count |
| People, search "smith" (50 rows) | ~304 words: the table, then "Showing 1–50 of 60 ‹ Prev 1 2 Next ›" | **nothing** |

At the default page size of 50 the first two roughly double. The virtual
reader also spoke the #936 sort line twice and the hidden `sort` input's value
(`person:asc`); both look like artefacts of the tool (a hidden input is not in
Chromium's accessibility tree), not something NVDA or VoiceOver would say. Not
verified with a real screen reader — see Open questions.

So removing `aria-live` alone trades a flood for silence. Each list needs a
short announcement of its own.

## Approach

1. **No list or duplicates region is a live region.** Drop `aria-live` and
   `aria-atomic` from the ten regions. The `aria-busy` listeners in
   `base.html` stay (harmless, still mark the region busy).
2. **One status line per list**, `role="status"`, placed just before the
   region (outside it: a live region swapped in with new content is not
   reliably announced — the reason #936 put `#ra-sort-status` outside), and
   updated out of band by every region response, the way #936 updates
   `#ra-sort-status`. A full-page render carries no OOB copy. As built, the
   macro decides that itself by calling `is_htmx(request)`, a Jinja global
   on every admin env (`inject_is_htmx_into_admin_templates`), rather than a
   per-route `status_oob` flag: merge, roles-of-an-org and review-decision
   routes render regions too, and a flag each must remember is a flag one
   will forget. #936's `sort_oob` goes; boosted navigation and history
   restores (#970) render the line fresh.
3. **Text:** one sentence from data the region already renders:
   - `Showing 26–50 of 13552.` (the pagination's own numbers)
   - `No matches.` when the total is 0
   - plus the hidden-matches clause when it shows
     (`3 more outside the current status filter.`)
   - Role Assignments adds its sort sentence (see D2).
   The line is `sr-only` on lists whose count is already visible in the
   pagination; Role Assignments' sort line stays visible, with the count part
   `sr-only` inside the same element — one status element per list, so one
   announcement per swap.
4. **Mutations stay with flash.** Merge, dismiss, link-successor and review
   accept/set/dismiss already send `flash_trigger(...)`; the status line also
   updates when they re-render the region (the count changed), which is true
   information, not a repeat of the table.
5. **One shared macro** renders the line (initial and OOB), so ten templates
   don't each spell it.

## Decisions for approval

- **D1 — duplicates regions:** they change only on mutations, all flashed →
  no status line, just drop `aria-live`. *Recommended.*
- **D2 — Role Assignments wording:** today every swap would re-announce
  "Sorted by …. Shift-click a heading to add it to the sort." (~25 words).
  Recommended: the status line says `Showing 26–50 of 13552. Sorted by Status
  (ascending), then Person (ascending), then Start (descending).`; the
  Shift-click hint moves to a static visible note beside it (read once when
  the user reaches it, not on every page change). Alternative: keep #936's
  text as is (longer on every swap).
- **D3 — guards:** a static sweep (no `aria-live` on a region that holds a
  `<table>`; every list page with a `*-list-region` has its status line; every
  region template emits the OOB line under `status_oob`), plus one browser
  test on Role Assignments and People that records what lands in live regions
  during a swap (an in-page MutationObserver, no new dependency) and asserts it
  is the one sentence. *Recommended over adding the virtual reader as a dev
  dependency.*

## Docs

`ACCESSIBILITY.md` § HTMX live regions becomes the rule (lists are not live;
status line; small live regions — flash, form phrases, split preview — stay
live). `HTMX.md` § Live regions and the `UI.md` list-filters line become
pointers to it (`UI.md` is over budget, #969: net shrink there).

## Out of scope

- The `UI.md` split (#969).
- Small live regions that are fine as they are: `#flash-region`, the name-parts
  editor status, `#split-preview`, the relationship phrase.
- Detail-page tbody swaps (not live regions).

## Open questions

- A real screen-reader spot check (NVDA or VoiceOver) — before or after the
  build? The finding stands on the ARIA rules and the spike; a manual check
  would confirm the after state.
