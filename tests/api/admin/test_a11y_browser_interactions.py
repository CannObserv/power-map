"""Axe-core a11y checks on post-interaction admin DOM states (GH #367).

The v1 browser sweep (``test_a11y_browser.py``, #300) runs axe over full pages
only. This module drives the page into interactive states server-side rendering
can't reach — inline edit rows, portal modals, merge mode — and runs axe on the
resulting DOM. Targeted interaction scripts, not a blanket sweep: a few
high-value states, each asserted reachable (a timed wait on a state marker)
before axe runs, so a broken interaction fails loudly instead of passing
vacuously against the pre-interaction page.

States covered:

- **Org contact inline edit row** — the ``edit-row`` swap pattern shared by
  every ancillary table (contacts/links/identifiers/names/...).
- **People list merge mode** — reveals the hidden ``.merge-col`` checkbox
  column (labelled "Select ... for merge", #366) and the Keep A/B merge bar.
- **People merge preview modal** — the #255 curated-merge modal opened into
  ``#merge-modal-portal`` over the list page.
- **Org merge search -> preview modals** — modal over a detail page: the
  typeahead search modal, its populated listbox, then the preview modal that
  replaces it in the portal (the full "Merge with..." Danger Zone flow).
- **Curation overlay slot lines** (#498) — loaded after the page by
  ``hx-trigger="load"``, so the full-page sweep (which runs at
  ``domcontentloaded``) scans their hosts empty; waited for, then axed.
- **Sticky chrome** (#1058) — not axe: Tab and Shift+Tab through a list taller than
  the window, checking that the focused control is never wholly covered.
- **Archived person delete confirm modal** (#426 archived seeds) — the
  ``hx-confirm`` interception is a real DOM modal (``admin-modal.js``), not a
  browser-native dialog, so it is axe-evaluable. Closed via Escape.

- **Pill toggle in forced colors** (#1094) — not axe, which has no rule for it: the
  painted track and thumb, off, on and disabled.

Nothing here mutates the shared session seed: every driven request is a GET
(edit-row, merge previews) and destructive confirms are never submitted — the
delete confirm is cancelled, merge forms are left unsubmitted.

Shares the #426 session fixtures (``live_server``, ``seeded_ids``, ``page``)
from ``conftest.py`` and the axe-core plumbing — SHA-pinned asset, run snippet,
violation formatter, ``axe_check`` — plus the crash-resilient ``goto_with_retry``
(#436) from ``axe.py`` (#438). Same marker (``-m browser``) and isolation
constraints as the full-page sweep; run it alone against the dedicated test DB
(see docs/TESTING.md).
"""

import pytest

from tests.api.admin.axe import axe_check
from tests.api.admin.browser import goto_with_retry

# Same gate as the full-page sweep: only `-m browser` runs may need Playwright.
pytest.importorskip(
    "playwright.async_api",
    reason="install the browser group: uv sync --group browser && playwright install chromium",
)

pytestmark = [pytest.mark.browser]

# Ceiling on every state-marker wait. Interaction swaps are local HTMX round
# trips against a warm local server — if a state isn't reached in 5s the
# interaction is broken, and a short ceiling keeps a red run fast.
_WAIT_MS = 5_000


async def _enter_people_merge_mode(page, live_server: str, seeded_ids: dict):
    """Drive the People list into merge mode with both active people selected.

    Ends with the merge bar's Keep buttons enabled (two selections) — the
    state the merge-preview test continues from. Returns the page it drove: a
    renderer-crash retry (#436) replaces it, so callers must rebind.
    """
    page, _ = await goto_with_retry(page, live_server + "/admin/people/")
    # Pre-interaction: the merge column exists but is hidden (display:none).
    assert not await page.locator("th.merge-col").first.is_visible(), (
        "merge column visible before entering merge mode — page state changed?"
    )
    await page.click("#people-merge-btn")
    await page.wait_for_selector("th.merge-col", state="visible", timeout=_WAIT_MS)
    for pid in (seeded_ids["person_id"], seeded_ids["person2_id"]):
        await page.check(f'input[name="merge-select"][value="{pid}"]')
    await page.wait_for_selector(".merge-bar__keep-a:not([disabled])", timeout=_WAIT_MS)
    return page


async def test_org_contact_edit_row_axe_clean(live_server, seeded_ids, page):
    """Open the seeded org contact's inline edit row and axe the edited state."""
    contact_id = seeded_ids["org_sub"]["contact_id"]
    page, _ = await goto_with_retry(page, live_server + f"/admin/orgs/{seeded_ids['org_id']}/")
    row = f"#contact-row-{contact_id}"
    # Pre-interaction: the read row has no form.
    assert await page.locator(f"{row} form").count() == 0, "edit form present before interaction"
    await page.click(f'{row} button[aria-label^="Edit contact"]')
    await page.wait_for_selector(f'{row} form input[name="value"]', timeout=_WAIT_MS)
    await axe_check(page, "org detail — contact inline edit row open")


async def test_org_overlay_slot_lines_axe_clean(live_server, seeded_ids, page):
    """#498: the seeded org is in the producer's scope with its acronym pinned, so
    once the lines load the page carries every state — a Pinned badge with its
    value, pinner and Unpin; a filled slot's value and Pin (the legal name); and,
    #838, an empty slot's *none* with no control (parent, dissolved year). The
    full-page sweep cannot see them (it runs before HTMX loads anything); this waits."""
    page, _ = await goto_with_retry(page, live_server + f"/admin/orgs/{seeded_ids['org_id']}/")
    await page.wait_for_selector(".overlay-slot .badge--pinned", timeout=_WAIT_MS)
    await page.wait_for_selector('.overlay-slot button[hx-post$="/pin/"]', timeout=_WAIT_MS)
    await page.wait_for_selector('.overlay-slot__text em:text-is("none")', timeout=_WAIT_MS)
    await axe_check(page, "org detail — curation overlay slot lines loaded")


async def test_person_archived_embedding_and_historical_names_axe_clean(
    live_server, seeded_ids, page
):
    """The person detail's two "show more" query states, which the full-page sweep
    never requests: archived embeddings (Restore, Delete permanently) and
    historical names (#1058 CR 4)."""
    url = f"/admin/people/{seeded_ids['person_id']}/?show_archived_embeddings=1&show_historical=1"
    page, _ = await goto_with_retry(page, live_server + url)
    row = page.locator("#person-embeddings-table tr", has_text="Delete permanently")
    assert await row.count() == 1, "the archived embedding isn't shown"
    assert await page.locator("a", has_text="Hide legal/historical names").count() == 1
    await axe_check(page, "person detail — archived embeddings and historical names shown")


async def test_people_list_merge_mode_axe_clean(live_server, seeded_ids, page):
    """Enable merge mode on the People list — revealed .merge-col checkboxes
    (labelled 'Select … for merge') and the two-selection merge bar — and axe."""
    page = await _enter_people_merge_mode(page, live_server, seeded_ids)
    await axe_check(page, "people list — merge mode, two selected, merge bar shown")


async def test_people_merge_preview_modal_axe_clean(live_server, seeded_ids, page):
    """Open the merge preview modal (Keep button → portal) over the People list
    and axe it. The merge form is never submitted."""
    page = await _enter_people_merge_mode(page, live_server, seeded_ids)
    await page.click(".merge-bar__keep-a")
    await page.wait_for_selector("#merge-modal-portal #merge-form", timeout=_WAIT_MS)
    await axe_check(page, "people list — merge preview modal open")


async def test_org_merge_search_and_preview_modals_axe_clean(live_server, seeded_ids, page):
    """Drive the org Danger Zone 'Merge with…' flow: search modal over the
    detail page, populated typeahead listbox, then the preview modal that
    replaces it in the portal. Axe at each state; the merge is never posted."""
    page, _ = await goto_with_retry(page, live_server + f"/admin/orgs/{seeded_ids['org_id']}/")
    assert await page.locator("#merge-modal-portal .modal").count() == 0, (
        "merge portal already populated before interaction"
    )
    await page.click('.danger-zone button[hx-get$="/merge-search/"]')
    await page.wait_for_selector("#merge-modal-portal .modal", timeout=_WAIT_MS)
    await axe_check(page, "org detail — merge search modal open")

    await page.fill("#merge-target-display", "A11y Org Two")
    await page.wait_for_selector('#merge-target-results li[role="option"]', timeout=_WAIT_MS)
    await axe_check(page, "org detail — merge search modal, typeahead results shown")

    await page.click('#merge-target-results li[role="option"]')
    await page.wait_for_selector("#merge-modal-portal #merge-form", timeout=_WAIT_MS)
    await axe_check(page, "org detail — merge preview modal open")


async def test_archived_person_delete_confirm_modal_axe_clean(live_server, seeded_ids, page):
    """Open the Danger Zone delete confirm modal on an archived person detail
    page (#426 archived seeds), axe it, then cancel via Escape — the DELETE is
    never issued. hx-confirm renders a DOM modal here (admin-modal.js), so the
    state is axe-evaluable, unlike a browser-native confirm()."""
    page, _ = await goto_with_retry(
        page, live_server + f"/admin/people/{seeded_ids['archived_person_id']}/"
    )
    assert await page.locator(".modal-backdrop").count() == 0, "modal open before interaction"
    await page.click(".danger-zone button[hx-delete][hx-confirm]")
    await page.wait_for_selector("#pm-confirm-title", timeout=_WAIT_MS)
    await axe_check(page, "archived person detail — delete confirm modal open")
    # Cancel non-destructively and confirm the modal tears down.
    await page.keyboard.press("Escape")
    await page.wait_for_selector(".modal-backdrop", state="detached", timeout=_WAIT_MS)


# How much of the focused element a hit test can reach: 0 of 9 points means it
# sits wholly under something else.
_FOCUS_REACH_JS = """
() => {
  const el = document.activeElement;
  if (!el || el === document.body) return null;
  const r = el.getBoundingClientRect();
  let reached = 0, over = '';
  for (const fx of [0.1, 0.5, 0.9]) for (const fy of [0.1, 0.5, 0.9]) {
    const hit = document.elementFromPoint(r.left + r.width * fx, r.top + r.height * fy);
    if (hit && (hit === el || el.contains(hit))) reached++;
    else if (hit) over = hit.className || hit.tagName;
  }
  return { el: el.outerHTML.slice(0, 120), reached, over: String(over) };
}
"""


async def _assert_focus_never_hidden(page, *, min_stops: int) -> None:
    """Tab, then Shift+Tab, through the page: no focused control may be wholly
    covered (WCAG 2.4.11, #1058). The page must overflow, or nothing could be."""
    main = page.locator(".admin-main")
    # Narrow and short, the document scrolls instead of main (#1071).
    overflow = await main.evaluate(
        """(m) => { const d = document.documentElement;
                   return Math.max(m.scrollHeight - m.clientHeight,
                                   d.scrollHeight - d.clientHeight); }"""
    )
    assert overflow > 0, "the list fits the window, so nothing can hide focus"
    hidden, stops = [], 0
    for key in ("Tab", "Shift+Tab"):
        for _ in range(100):
            await page.keyboard.press(key)
            state = await page.evaluate(_FOCUS_REACH_JS)
            if state is None:  # past the last (or first) control
                break
            stops += 1
            if state["reached"] == 0:
                hidden.append(f"{key}: {state['el']} is under {state['over']}")
    assert stops >= min_stops, f"only {stops} focus stops: the page did not render its controls"
    assert not hidden, "focus hidden under sticky chrome (2.4.11):\n  " + "\n  ".join(hidden)


# A low desktop window, a phone, and 400% zoom of a 1280 x 1024 window (#1071). Under
# 768 px the closed menu's 18 links take no Tab, so there are fewer stops each way.
_LOW, _PHONE, _ZOOMED = (1280, 420), (320, 800), (320, 256)


@pytest.mark.parametrize(
    ("window", "min_stops"),
    [(_LOW, 80), (_PHONE, 44), (_ZOOMED, 44)],
    ids=["low", "phone", "zoomed"],
)
async def test_focus_is_never_hidden_under_sticky_chrome(
    live_server, seeded_ids, page, window, min_stops
):
    """The sticky table head and pagination bar: `.admin-main`'s scroll padding
    keeps the focused control clear of both."""
    await page.set_viewport_size({"width": window[0], "height": window[1]})
    page, _ = await goto_with_retry(page, live_server + "/admin/role-assignments/")
    await _assert_focus_never_hidden(page, min_stops=min_stops)


@pytest.mark.parametrize(
    ("window", "min_stops"),
    [(_LOW, 40), (_PHONE, 20), (_ZOOMED, 20)],
    ids=["low", "phone", "zoomed"],
)
async def test_focus_is_never_hidden_under_the_merge_bar(
    live_server, seeded_ids, page, window, min_stops
):
    """The merge bar is fixed over the end of the page, so the footer needs room
    below it to scroll clear."""
    await page.set_viewport_size({"width": window[0], "height": window[1]})
    page = await _enter_people_merge_mode(page, live_server, seeded_ids)
    await _assert_focus_never_hidden(page, min_stops=min_stops)


# --- Pill toggle in forced colors (#1094) -------------------------------------

# Each system color is read off a probe element, so the test holds whatever palette
# the browser emulates.
_TOGGLE_PAINT_JS = """() => {
  const input = document.querySelector('td form .toggle input');
  const track = input.nextElementSibling, thumb = track.firstElementChild;
  const probe = document.body.appendChild(document.createElement('i'));
  const system = (name) => {
    probe.style.backgroundColor = name;
    return getComputedStyle(probe).backgroundColor;
  };
  const read = (checked, disabled) => {
    Object.assign(input, {checked, disabled});
    const t = getComputedStyle(track), box = track.getBoundingClientRect();
    const dot = thumb.getBoundingClientRect();
    return {
      canvas: system('Canvas'),
      edge: t.borderTopStyle === 'solid' && t.borderTopWidth !== '0px' ? t.borderTopColor : null,
      track: t.backgroundColor,
      thumb: getComputedStyle(thumb).backgroundColor,
      left: dot.left - box.left,
      right: box.right - dot.right,
    };
  };
  const states = {
    off: read(false, false), on: read(true, false),
    disabled_off: read(false, true), disabled_on: read(true, true),
  };
  probe.remove();
  return states;
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
async def test_toggle_shows_its_state_in_forced_colors(live_server, seeded_ids, page, scheme):
    """Forced colors replaces backgrounds, which are all the pill was drawn with (1.4.11)."""
    page, _ = await goto_with_retry(page, f"{live_server}/admin/people/{seeded_ids['person_id']}/")
    # After the goto: a crash retry returns a fresh page, which wouldn't have it.
    await page.emulate_media(forced_colors="active", color_scheme=scheme)
    await page.add_style_tag(content="*, *::before, *::after { transition: none !important; }")
    await page.locator("button[hx-get$='/names/new-row/']").first.click()
    await page.wait_for_selector("td form .toggle input", state="attached", timeout=_WAIT_MS)

    states = await page.evaluate(_TOGGLE_PAINT_JS)

    for name, paint in states.items():
        assert paint["edge"] not in (None, paint["canvas"]), f"{name}: no visible track, {paint}"
        assert paint["thumb"] != paint["track"], f"{name}: no visible thumb, {paint}"
        # Position is the cue that isn't a color: off at the left end, on at the right.
        near, far = ("right", "left") if name.endswith("on") else ("left", "right")
        assert 0 < paint[near] < paint[far], f"{name}: thumb at the wrong end, {paint}"
    assert states["on"]["track"] != states["off"]["track"], states
    assert states["disabled_on"]["edge"] != states["on"]["edge"], states
