"""Real-browser smoke tests of flows the happy-dom Vitest tier only simulates (GH #368).

Two flows, thin end-state assertions — the slow real-DOM backstop behind the
fast Vitest inner loop (`tests/js/`), never a re-implementation of it:

1. **Typeahead select → HTMX swap → resulting DOM state.** The jurisdiction
   combobox on the New Role form: real keystrokes drive the debounced HTMX
   search, the factory (``typeahead-combobox.js``) opens the swapped-in
   dropdown, and keyboard selection fills the hidden id — with real focus and
   ``aria-*`` state that ``eval()``-mounted happy-dom can only approximate.
2. **People list merge flow (select rows → preview modal → confirm).** Enter
   merge mode, select two rows, open the merge-preview modal (#255), confirm —
   asserting the modal's real focus placement, the post-merge list-region swap,
   merge-mode exit on ``showFlash``, and that the winner's detail page reflects
   the merge.

A third case, ``test_typeahead_wires_on_hard_load``, covers the hard-load entry
path. This tier found that divergence (deferred-script vs inline-mount ordering)
as an xfail; #435 fixed it with the mount queue, so it is now a plain test.

``test_inline_edit_form_survives_its_overlay_note`` (#547) opens the role title
and assignment dates edit forms, outside and inside the producer's scope, and
waits out their overlay-note loads: a host that inherited the form's
``hx-target`` swapped the note (empty, or the one-line warning) over the whole
form. ``test_dup_badge_link_navigates_the_page`` (#547) clicks the People dup
badge's link: the host's own ``hx-target="this"``, inherited, loaded the
duplicates page into the badge. The static rule is
``test_self_loading_hosts.py``; these are the real-htmx seam.

``test_empty_state_row_follows_the_tbody`` (#683) cancels a new link row, adds
the first link and deletes it on an empty org: every write's answer is the whole
tbody, so the ``data-empty-row`` row leaves and returns with it. The static rule
is ``test_empty_state_sweep.py``; per-section round trips are
``test_empty_state_tables.py``. ``test_api_key_tbody_follows_create_and_delete``
(#687) is the settings tables' seam: a bad save retargets onto the new row, and
Generate's key modal carries the tbody out of band inside a ``<template>``.

``test_assignment_sort_and_archived_toggle_survive_swaps`` (#895/#897) sorts a
person's Role Assignments by Organization descending, then creates, edits and
archives through real tbody swaps: each answer arrives in the server's default
order and ``sortable-table.js`` must re-apply the curator's sort, while the
hidden archived rows and the toggle's count follow. It also checks
keyboard multi-sort, axe, and that a boosted link out of the table pushes a
clean URL. The fast tier is ``tests/js/sortable-table.test.js`` and
``archived-toggle.test.js``. ``test_role_assignment_sort_and_archived_toggle_survive_swaps``
(#935) runs the same flow on a role's Assignments table, sorted by Person, and
``test_role_assignment_sort_at_full_size`` times a re-sort at the largest
production role's size (2,133 rows).
``test_role_assignments_list_sorts_on_the_server`` (#936) drives the paginated
list's server-side sort: click, Shift-click and Shift+Enter push the sort into
the URL, focus stays on the heading across the region swap, a new sort lands on
page 1, and search, Back and reload keep it.
``test_list_swaps_announce_one_sentence`` (#971) records what lands in live
regions while Role Assignments sorts and pages and People searches: the one
status sentence, never the table.
``test_back_past_the_history_cache_restores_the_full_page`` (#970) empties
htmx's history cache and goes Back: the restore request carries HX-Request, and
the list must still answer with the whole page, not its region partial.

The failed-request tests (#1074) force a 500 or a dropped connection with
Playwright's ``route``, so nothing is written: every failure is said once, in
text, ``aria-busy`` clears, focus stays put, and a refusal that flashes its own
warning gains no second message. A dialog shows its own error inside itself (#1077),
at 320 px too. The fast tier is ``tests/js/request-status.test.js``.

The page-focus tests (#1073, #1081) follow boosted links and forms, archive and
unarchive, and a list's pager: 300 ms after the swap focus lands on the new page's
``h1``, or on the pager's control, ringed for a keyboard user only, and a pager's
status line is written 300 ms after that. A key press ends the wait and a new request
cancels it. A field htmx restored keeps focus. Sort, search, Back and the skip link
behave as before; a failed link is ``test_failed_load_says_so``. The fast tier is
``tests/js/page-focus.test.js``.

The narrow-window tests (#1071) hold the off-canvas menu to its states: closed, it
takes no Tab and is out of the accessibility tree; open, focus is on its first link,
clear of the top bar, with reduced motion too. A full pager and the merge bar fit
320 px. The page-by-page reflow sweep is ``test_a11y_browser.py``.

The merge-selection tests (#1128) pick a pair across two searches. Only a real htmx
settle step shows that the merge bar stays visible after one, and only real page
swaps that "Show all" and Back keep the pair. The fast tier is
``tests/js/merge-mode.test.js``.

Every navigation goes through ``goto_with_retry`` (#436) — a bounded retry on
Chromium renderer crashes, which this VM produces on ~1% of navigations.

Runs on the shared browser-tier session fixtures in ``conftest.py`` (#300/#426):
``live_server`` + ``page`` + ``seeded_ids``. Rows a flow mutates or depends on
beyond that seed are module-owned fixtures below — ``merge_pair`` (the merge
deletes one), ``org_merge_pair`` (the same, for orgs), ``dup_twins`` (a person dup
count), ``in_scope_ids`` (producer-scope rows), ``empty_org`` (a link-less org) —
so the shared session seed other files rely on stays as seeded. Session teardown
truncates, so no cleanup is needed.

Run (isolated, marker-gated — same constraints as ``test_a11y_browser.py``)::

    uv run --group browser --env-file /etc/power-map/.env --env-file .env \\
        pytest tests/api/admin/test_browser_smoke.py -m browser
"""

import asyncio
import json
import re
from urllib.parse import parse_qs, urlsplit

import asyncpg
import pytest
import pytest_asyncio
from fastapi.templating import Jinja2Templates

from src.core.db import generate_id
from tests.api.admin.axe import axe_check
from tests.api.admin.browser import goto_with_retry
from tests.api.admin.reflow import assert_reflows

# Skip cleanly when the browser extra isn't installed (default `uv run` syncs
# only the dev group). The `browser` fixture in conftest.py re-guards.
pytest.importorskip(
    "playwright.async_api",
    reason="install the browser group: uv sync --group browser && playwright install chromium",
)

pytestmark = [pytest.mark.browser]

# Disposable merge-pair names. Distinct prefix so the list search (?q=…) shows
# exactly these two rows — the shared seed's people never enter the flow.
_WINNER_NAME = "Smoke Merge Winner"
_LOSER_NAME = "Smoke Merge Loser"
_MERGE_QUERY = "Smoke%20Merge"
# A brand and its owner: no search finds both (#1128).
_OWNER_ORG, _BRAND_ORG = "Smoke Grower Farms", "Smoke Bamboo Brand"
# Same-named pair: similarity 1.0, so the People dup badge has a count and a link.
_DUP_TWIN_NAME = "Smoke Dup Twin"


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def merge_pair(browser_db, seeded_ids):
    """Two disposable duplicate people for the merge flow (committed, so the
    out-of-process server sees them).

    The merge CONFIRMS and deletes the loser, so these rows are owned by this
    module — the shared session seed (``seeded_ids``) stays intact for sibling
    browser-test files. Depends on ``seeded_ids`` so the shared seed is already
    committed before these rows join the list. No teardown: the session-scoped
    ``browser_db`` fixture truncates all data tables at teardown.
    """
    conn = await asyncpg.connect(browser_db)
    try:
        pair = {"winner_id": generate_id(), "loser_id": generate_id()}
        for pid, name in ((pair["winner_id"], _WINNER_NAME), (pair["loser_id"], _LOSER_NAME)):
            await conn.execute("INSERT INTO people (id) VALUES ($1)", pid)
            await conn.execute(
                "INSERT INTO person_names (id, person_id, name, is_canonical)"
                " VALUES ($1, $2, $3, TRUE)",
                generate_id(),
                pid,
                name,
            )
    finally:
        await conn.close()
    return pair


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def org_merge_pair(browser_db, seeded_ids):
    """Two disposable orgs for the two-search merge (#1128), owned like ``merge_pair``."""
    conn = await asyncpg.connect(browser_db)
    try:
        pair = {"winner_id": generate_id(), "loser_id": generate_id()}
        for oid, name in ((pair["winner_id"], _OWNER_ORG), (pair["loser_id"], _BRAND_ORG)):
            await conn.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
            await conn.execute(
                "INSERT INTO organization_names (id, organization_id, name, is_canonical)"
                " VALUES ($1, $2, $3, TRUE)",
                generate_id(),
                oid,
                name,
            )
    finally:
        await conn.close()
    return pair


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def dup_twins(browser_db, seeded_ids):
    """Two same-named people, so the People dup badge renders its link (#547).

    Module-owned like ``merge_pair``; the name stays clear of its ``?q=`` search.
    Drops the cached person dup count, which an earlier page load may have
    stored as 0 for the TTL.
    """
    conn = await asyncpg.connect(browser_db)
    try:
        for _ in range(2):
            pid = generate_id()
            await conn.execute("INSERT INTO people (id) VALUES ($1)", pid)
            await conn.execute(
                "INSERT INTO person_names (id, person_id, name, is_canonical)"
                " VALUES ($1, $2, $3, TRUE)",
                generate_id(),
                pid,
                _DUP_TWIN_NAME,
            )
        await conn.execute("DELETE FROM dup_count_cache WHERE entity_type = 'person'")
    finally:
        await conn.close()


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def in_scope_ids(browser_db, seeded_ids):
    """A disposable role and assignment inside the producer's row scope (#547).

    In scope, the overlay-note fragment is a real ``<p class="overlay-note">``
    rather than empty — the other face of the inherited-target bug, which swapped
    that line over the whole form. Owned by this module, like ``merge_pair``:
    the shared seed's role and assignment stay out of scope for sibling files.
    """
    conn = await asyncpg.connect(browser_db)
    try:
        ids = {"role_id": generate_id(), "assignment_id": generate_id()}
        await conn.execute(
            "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, 'Smoke Scoped Role')",
            ids["role_id"],
            seeded_ids["org_id"],
        )
        await conn.execute(
            "INSERT INTO role_assignments (id, person_id, role_id) VALUES ($1, $2, $3)",
            ids["assignment_id"],
            seeded_ids["person_id"],
            ids["role_id"],
        )
        for kind, key in (("role", "role_id"), ("assignment", "assignment_id")):
            await conn.execute(
                "INSERT INTO producer_crosswalk"
                " (id, source, kind, producer_id, exported_pm_id, pm_id, resolution)"
                " VALUES ($1, 'usa_wa', $2, $3, $4, $4, 'live')",
                generate_id(),
                kind,
                f"smoke-scoped-{kind}",
                ids[key],
            )
    finally:
        await conn.close()
    return ids


async def test_typeahead_select_fills_hidden_id(live_server, seeded_ids, page):
    """Typeahead combobox: keystrokes → HTMX search swap → keyboard select.

    Real-DOM behaviors the Vitest suite (`typeahead-combobox.test.js`)
    simulates: the debounced `hx-get` round-trip, the `htmx:afterSwap`
    dropdown-open, scoped `li` ids, `aria-activedescendant` keyboard
    navigation, and focus remaining on the input after selection.

    Reaches the New Role form via a **boosted navigation** from the roles list
    — the admin shell's normal mode (`hx-boost`), where htmx executes the
    form's inline factory-mount script after the deferred factory has loaded.
    The hard-load path converges via the #435 mount queue — covered separately
    by ``test_typeahead_wires_on_hard_load``.
    """
    page, _ = await goto_with_retry(page, f"{live_server}/admin/roles/")
    await page.click('a[href="/admin/roles/new/"]')  # boosted nav (hx-boost shell)
    await page.wait_for_selector("#role_type_id")

    # The jurisdictional sub-fields are hidden until a role type is picked.
    await page.select_option("#role_type_id", index=1)
    box = page.locator("#structural-jurisdictional")
    assert await box.is_visible()

    # Real keystrokes drive HTMX's `input changed delay:200ms` trigger; the
    # server-rendered results swap into the listbox and the factory opens it.
    inp = page.locator("#jurisdiction-search")
    await inp.click()
    await inp.press_sequentially("A11y State", delay=25)
    option = page.locator("#jurisdiction-search-results li[data-id]").first
    await option.wait_for(state="visible", timeout=15_000)
    assert await inp.get_attribute("aria-expanded") == "true"

    # Scoped-id contract: afterSwap prefixes each option id with the listbox id.
    li_id = await option.get_attribute("id")
    assert li_id.startswith("jurisdiction-search-results-")

    # Keyboard navigation: ArrowDown activates the option, Enter selects it.
    await inp.press("ArrowDown")
    assert await inp.get_attribute("aria-activedescendant") == li_id
    await inp.press("Enter")

    # Resulting DOM state: hidden id filled with the seeded jurisdiction, label
    # in the visible input, dropdown closed and emptied, clear button revealed,
    # and focus still on the combobox input (real focus — not simulatable).
    assert await page.input_value("#jurisdiction-id-hidden") == seeded_ids["jurisdiction_id"]
    assert await page.input_value("#jurisdiction-search") == "A11y State"
    assert await inp.get_attribute("aria-expanded") == "false"
    assert await page.locator("#jurisdiction-search-results li").count() == 0
    assert await page.locator("#jurisdiction-clear").is_visible()
    focused = await page.evaluate("document.activeElement && document.activeElement.id")
    assert focused == "jurisdiction-search"


async def test_typeahead_wires_on_hard_load(live_server, seeded_ids, page):
    """Hard (non-boosted) load of the New Role form wires the combobox too (#435).

    The inline mount in ``roles/form.html`` runs during parse, before any
    deferred ``<head>`` script — so it calls the mount **queue stub**
    (the inline, non-deferred block in ``base.html``) rather than the real
    factory. ``typeahead-combobox.js`` replaces the stub and drains the
    queue when it loads, which is what makes this path converge with the
    boosted nav covered by ``test_typeahead_select_fills_hidden_id``.
    """
    page, _ = await goto_with_retry(page, f"{live_server}/admin/roles/new/")
    await page.select_option("#role_type_id", index=1)
    inp = page.locator("#jurisdiction-search")
    await inp.click()
    await inp.press_sequentially("A11y State", delay=25)
    # If the factory were wired, its htmx:afterSwap handler would open the
    # dropdown (and prefix the option ids). Short timeout: the swap itself
    # lands well inside it; only the wiring is missing.
    await page.locator("#jurisdiction-search-results li[data-id]").first.wait_for(
        state="visible", timeout=5_000
    )
    assert await inp.get_attribute("aria-expanded") == "true"


async def test_new_role_org_lookup_picks_and_submits(live_server, seeded_ids, page):
    """The New Role org field is the org typeahead (#834), end to end.

    Picking from the lookup fills the hidden ``organization_id``; submitting
    creates the role under that org. Two comboboxes share the page (org +
    jurisdiction), so the org options must carry their own scoped ids.
    """
    page, _ = await goto_with_retry(page, f"{live_server}/admin/roles/new/")
    inp = page.locator("#org-search")
    await inp.click()
    await inp.press_sequentially("A11y Org One", delay=25)
    option = page.locator("#org-search-results li[data-id]").first
    await option.wait_for(state="visible", timeout=15_000)
    assert (await option.get_attribute("id")).startswith("org-search-results-")
    await inp.press("ArrowDown")
    await inp.press("Enter")
    assert await page.input_value("#org-id-hidden") == seeded_ids["org_id"]
    assert await page.locator("#org-clear").is_visible()

    await page.fill("#title", "Browser Lookup Role 834")
    await page.get_by_role("button", name="Create role").click()
    # The form starts on /admin/roles/new/, which a glob would match at once.
    await page.wait_for_url(re.compile(r"/admin/roles/(?!new/)[0-9A-Z]{26}/"))
    assert "A11y Org One" in await page.locator("#org-field").inner_text()


# Counts overlay-note loads as htmx settles them. ``htmx:afterSettle`` fires on
# the swap target, which is still in the document whichever element that is —
# so the count advances even when an inherited target swallowed the host.
_COUNT_NOTE_SETTLES = """() => {
  window.__noteSettles = 0;
  document.body.addEventListener('htmx:afterSettle', (e) => {
    const url = e.detail.xhr ? e.detail.xhr.responseURL : '';
    if (url.includes('variant=note')) window.__noteSettles += 1;
  });
}"""


async def _open_inline_edit(page, url: str, edit_path: str, notes: int):
    """Load ``url``, click the Edit whose ``hx-get`` ends ``edit_path``, and wait
    until the edit form's ``notes`` overlay-note hosts have loaded and settled."""
    page, _ = await goto_with_retry(page, url)
    await page.evaluate(_COUNT_NOTE_SETTLES)
    await page.click(f'button[hx-get$="{edit_path}"]')
    await page.wait_for_function(f"() => window.__noteSettles >= {notes}", timeout=5_000)
    return page


@pytest.mark.parametrize("scope", ["outside", "inside"])
@pytest.mark.parametrize(
    ("detail", "seed_key", "field", "edit_path", "notes", "inputs"),
    [
        ("/admin/roles/", "role_id", "#title-field", "/inline/title/edit/", 1, ("#title-input",)),
        (
            "/admin/role-assignments/",
            "assignment_id",
            "#dates-field",
            "/inline/dates/edit/",
            2,
            ("#start-date-input", "#end-date-input"),
        ),
    ],
)
async def test_inline_edit_form_survives_its_overlay_note(
    live_server,
    seeded_ids,
    in_scope_ids,
    page,
    scope,
    detail,
    seed_key,
    field,
    edit_path,
    notes,
    inputs,
):
    """#547: an edit form's overlay-note host loads into itself, not the form.

    The host sat inside the ``<form>`` with no ``hx-target``, inherited the
    form's, and swapped the note over the whole field: outside the producer's
    scope an empty note, so the label, input and buttons all vanished; inside
    it, the one-line note alone. Waits for the note loads to settle, then
    asserts the form is still there — with the note in it when in scope.
    """
    ids = seeded_ids if scope == "outside" else in_scope_ids
    url = f"{live_server}{detail}{ids[seed_key]}/"
    page = await _open_inline_edit(page, url, edit_path, notes)
    form = page.locator(f"{field} form")
    for selector in inputs:
        assert await form.locator(selector).is_visible(), f"{selector} gone once the note loaded"
    assert await form.locator('button[type="submit"]:has-text("Save")').is_visible()
    assert await form.locator(".overlay-note-host").count() == notes
    shown = notes if scope == "inside" else 0
    assert await form.locator(".overlay-note-host > .overlay-note").count() == shown


@pytest.mark.parametrize("start", ["/admin/people/", "/admin/"])
async def test_dup_badge_link_navigates_the_page(live_server, dup_twins, page, start):
    """#547: a boosted link inside a self-loading host navigates the page.

    The host names ``hx-target="this"`` for its own load. Inherited, that
    ``this`` still means the host, and htmx's boosted-link ``body`` fallback
    applies only when no ``hx-target`` is found — so the badge's link loaded
    the duplicates page into the badge. The host disinherits its target and swap.
    """
    page, _ = await goto_with_retry(page, f"{live_server}{start}")
    link = page.locator('[hx-get^="/admin/_dup-badge/people/"] a[href]').first
    await link.wait_for(state="visible", timeout=5_000)
    await link.click()
    await page.wait_for_selector('h1:has-text("Duplicate People")', timeout=5_000)
    assert await page.locator("main").count() == 1, "the duplicates page nested in the badge"
    assert await page.locator('[hx-get^="/admin/_dup-badge/people/"] h1').count() == 0


async def test_people_list_merge_flow(live_server, merge_pair, page):
    """People list merge: merge mode → select 2 rows → preview modal → confirm.

    Real-DOM behaviors the Vitest suites (`people-merge.test.js`,
    `merge-modal-script.test.js`) simulate: the delegated merge-mode toggle,
    checkbox selection driving the Keep buttons, the `hx-get` modal swap into
    the portal with its focus placement, the confirm POST's list-region swap,
    and merge-mode exit on the `showFlash` flash trigger.
    """
    winner, loser = merge_pair["winner_id"], merge_pair["loser_id"]
    page, _ = await goto_with_retry(page, f"{live_server}/admin/people/?q={_MERGE_QUERY}")
    await page.wait_for_selector(f'tr[data-person-id="{winner}"]')
    await page.wait_for_selector(f'tr[data-person-id="{loser}"]')

    # Enter merge mode (document-delegated toggle) and select both rows.
    await page.click("#people-merge-btn")
    winner_cb = page.locator(f'tr[data-person-id="{winner}"] input[name="merge-select"]')
    loser_cb = page.locator(f'tr[data-person-id="{loser}"] input[name="merge-select"]')
    await winner_cb.check()
    await loser_cb.check()

    # Two selected: the bar offers both Keep buttons; A is the first-checked row.
    bar = page.locator("#people-merge-bar")
    assert await bar.is_visible()
    keep_a = bar.locator(".merge-bar__keep-a")
    assert await keep_a.inner_text() == f'Keep "{_WINNER_NAME}"'

    # Keep winner → hx-get the merge-preview modal into the shared portal.
    await keep_a.click()
    await page.wait_for_selector("#merge-form")
    assert await page.locator("#merge-name-winner").inner_text() == _WINNER_NAME
    assert await page.locator("#merge-name-loser").inner_text() == _LOSER_NAME
    # The portal script focuses the first button in the modal (real focus).
    await page.wait_for_function(
        "document.activeElement && document.activeElement.id === 'merge-swap-btn'",
        timeout=5_000,
    )

    # Confirm the merge.
    await page.click("#merge-execute-btn")

    # Resulting DOM state: the list region re-renders without the loser, the
    # modal portal empties, and showFlash exits merge mode.
    await page.wait_for_selector(f'tr[data-person-id="{loser}"]', state="detached", timeout=15_000)
    await page.wait_for_selector(f'tr[data-person-id="{winner}"]')
    assert await page.locator("#merge-form").count() == 0
    await page.wait_for_function(
        "document.getElementById('people-merge-btn').textContent === 'Merge'", timeout=5_000
    )
    assert not await page.locator(f'tr[data-person-id="{winner}"] td.merge-col').is_visible()

    # The merged entity's page reflects the merge: the loser's canonical name
    # survives as an alias on the winner (default keep_name_ids all-checked).
    page, _ = await goto_with_retry(page, f"{live_server}/admin/people/{winner}/")
    assert _LOSER_NAME in await page.locator("#names-table").inner_text()


# Resolves once htmx has settled the list region, when the server's attributes are back
# on its elements. Armed before the search, read after it.
_ARM_SETTLE_JS = """(region) => {
  window.__settled = new Promise((resolve) => {
    document.addEventListener('htmx:afterSettle', function done(e) {
      if (e.target.id !== region) return;
      document.removeEventListener('htmx:afterSettle', done);
      requestAnimationFrame(() => resolve(true));
    });
  });
}"""


async def _search_list(page, region: str, query: str) -> None:
    """Search the list on ``page`` and wait until its region has settled."""
    await page.evaluate(_ARM_SETTLE_JS, region)
    await page.fill('input[name="q"]', query)
    await page.evaluate("window.__settled")


async def test_org_merge_pair_picked_across_two_searches(live_server, org_merge_pair, page):
    """#1128: search, tick, search again, tick, merge. The first row stays pinned and
    the bar stays up throughout, and closing the preview keeps the pair."""
    winner, loser = org_merge_pair["winner_id"], org_merge_pair["loser_id"]
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/")
    bar = page.locator("#orgs-merge-bar")
    await page.click("#orgs-merge-btn")

    await _search_list(page, "orgs-list-region", "Smoke Grower")
    assert await bar.is_visible(), "the settle step hid the merge bar"
    await page.check(f'input[name="merge-select"][value="{winner}"]')

    await _search_list(page, "orgs-list-region", "Smoke Bamboo")
    assert await bar.is_visible(), "the settle step hid the merge bar"
    pinned = page.locator(".merge-pinned tr[data-org-id]")
    assert await pinned.count() == 1
    assert await pinned.locator("input").is_checked()
    await page.check(f'input[name="merge-select"][value="{loser}"]')

    keep = bar.locator(".merge-bar__keep-a")
    assert await keep.inner_text() == f'Keep "{_OWNER_ORG}"'
    await keep.click()
    await page.wait_for_selector("#merge-form")
    await page.keyboard.press("Escape")
    await page.wait_for_selector("#merge-form", state="detached")
    assert await keep.is_enabled(), "closing the preview dropped the selection"

    await keep.click()
    await page.wait_for_selector("#merge-form")
    await page.click("#merge-execute-btn")
    await page.wait_for_function(
        "document.getElementById('orgs-merge-btn').textContent === 'Merge'", timeout=15_000
    )
    await page.wait_for_selector(".merge-pinned", state="detached")
    await page.wait_for_selector("#merge-form", state="detached")
    assert not await bar.is_visible()

    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/{winner}/")
    assert _BRAND_ORG in await page.locator("#names-table").inner_text()


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def inactive_org(browser_db, seeded_ids):
    """An inactive org, so an Active search for it offers "Show all" (#1128)."""
    conn = await asyncpg.connect(browser_db)
    try:
        oid = generate_id()
        await conn.execute("INSERT INTO organizations (id, active) VALUES ($1, FALSE)", oid)
        await conn.execute(
            "INSERT INTO organization_names (id, organization_id, name, is_canonical)"
            " VALUES ($1, $2, 'Smoke Dormant Org', TRUE)",
            generate_id(),
            oid,
        )
    finally:
        await conn.close()
    return oid


async def test_merge_selection_survives_show_all_and_back(
    live_server, seeded_ids, inactive_org, page
):
    """#1128: "Show all" and Back replace the whole page, and the pair stays pinned
    while that page is the list. Back from another page starts clean. Nothing is merged."""
    org = seeded_ids["org_id"]
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/")
    bar, keep = page.locator("#orgs-merge-bar"), page.locator(".merge-bar__keep-a")
    pinned = page.locator(".merge-pinned tr[data-org-id]")
    await page.click("#orgs-merge-btn")
    await _search_list(page, "orgs-list-region", "A11y Org One")
    await page.check(f'input[name="merge-select"][value="{org}"]')

    await _search_list(page, "orgs-list-region", "Smoke Dormant")
    await page.click(".hidden-matches a")
    dormant = page.locator(f'tbody:not(.merge-pinned) tr[data-org-id="{inactive_org}"] input')
    await dormant.check()
    assert await pinned.count() == 1
    assert await bar.is_visible()
    assert await keep.is_enabled()

    await _search_list(page, "orgs-list-region", "zzznomatch")
    assert await pinned.count() == 2
    await page.go_back()
    await page.wait_for_selector(
        f'tbody:not(.merge-pinned) tr[data-org-id="{inactive_org}"]', state="attached"
    )
    assert await pinned.count() == 2
    assert await bar.is_visible()
    assert await keep.is_enabled()

    await pinned.locator(f'a[href="/admin/orgs/{org}/"]').first.click()
    await page.wait_for_selector("#names-table")
    await page.go_back()
    await page.wait_for_selector("#orgs-merge-btn")
    await page.wait_for_function(
        "document.getElementById('orgs-merge-btn').textContent === 'Merge'", timeout=5_000
    )
    assert await pinned.count() == 0
    assert await dormant.count() == 1
    assert not await bar.is_visible()


@pytest.mark.parametrize(
    ("path", "prefix"), [("orgs", "orgs"), ("people", "people"), ("roles", "roles-list")]
)
async def test_merge_selection_stays_pinned_on_every_list(
    live_server, seeded_ids, page, path, prefix
):
    """#1128: a search that finds nothing keeps the bar, the pinned row and Cancel, and
    the state is axe-clean and fits 320 px. Nothing is merged."""
    page, _ = await goto_with_retry(page, f"{live_server}/admin/{path}/")
    await page.click(f"#{prefix}-merge-btn")
    first = page.locator(f"#{prefix}-table tbody tr[data-title]").first
    title = await first.get_attribute("data-title")
    await first.locator("input").check()

    await _search_list(page, f"{path}-list-region", "zzznomatch")
    bar = page.locator(f"#{prefix}-merge-bar")
    assert await bar.is_visible(), "the settle step hid the merge bar"
    assert title in await bar.inner_text()
    pinned = page.locator(".merge-pinned")
    assert await pinned.locator("th").inner_text() == "Selected to merge"
    assert await pinned.locator("input").is_checked()
    await axe_check(page, f"{path} list — selected row pinned, no results")

    await page.set_viewport_size({"width": 320, "height": 640})
    await assert_reflows(page, f"{path} list with a pinned row")

    await page.click(f"#{prefix}-merge-btn")
    assert await pinned.count() == 0
    assert not await bar.is_visible()


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def empty_org(browser_db, seeded_ids):
    """An org with no links, so its links table starts on the empty-state row (#683).

    Module-owned like ``merge_pair``: the flow adds and deletes its one link.
    """
    conn = await asyncpg.connect(browser_db)
    try:
        oid = generate_id()
        await conn.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
        await conn.execute(
            "INSERT INTO organization_names (id, organization_id, name, is_canonical)"
            " VALUES ($1, $2, 'Smoke Empty State Org', TRUE)",
            generate_id(),
            oid,
        )
    finally:
        await conn.close()
    return oid


async def test_empty_state_row_follows_the_tbody(live_server, empty_org, page):
    """The empty-state row tracks the table through real htmx swaps (#683).

    Cancel a new row → exactly one empty-state row; add the first link → the
    empty-state row is gone; delete the last → it is back. Each write's answer
    is the whole tbody (``_link_rows.html``), so the server owns the empty row.
    """
    empty = "#links-table tbody tr[data-empty-row]"
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/{empty_org}/")
    assert await page.locator(empty).count() == 1

    add = page.locator('button[data-new-row-id="link-row-new"]')
    await add.click()
    await page.wait_for_selector("#link-row-new")
    await page.click('#link-row-new button:has-text("Cancel")')
    await page.wait_for_selector("#link-row-new", state="detached")
    assert await page.locator(empty).count() == 1

    await add.click()
    await page.fill('#link-row-new input[name="url"]', "https://smoke.example/empty-state")
    await page.click('#link-row-new button[type="submit"]')
    await page.wait_for_selector(empty, state="detached", timeout=10_000)
    rows = page.locator("#links-table tbody tr")
    assert await rows.count() == 1
    assert "smoke.example/empty-state" in await rows.first.inner_text()

    await page.click('#links-table tbody button:has-text("Delete")')
    await page.click('[data-confirm-action="ok"]')  # admin-modal.js hx-confirm modal
    await page.wait_for_selector(empty, timeout=10_000)
    assert await page.locator("#links-table tbody tr").count() == 1


async def test_api_key_tbody_follows_create_and_delete(live_server, seeded_ids, page):
    """The settings API-key table through real htmx swaps (#687).

    A blank save lands its error on the new row (``HX-Retarget``); Generate
    answers with the one-time key modal and carries the tbody out of band inside
    a ``<template>`` (a bare ``<tbody>`` outside a table never reaches htmx);
    Delete re-renders the tbody. The shared seed's key survives untouched.
    """
    rows = "#api-keys-body > tr[id^='api-key-row-']"
    page, _ = await goto_with_retry(page, f"{live_server}/admin/settings/api-keys/")
    before = await page.locator(rows).count()
    assert before >= 1  # the shared seed's key

    await page.click('button[data-new-row-id="api-key-row-new"]')
    await page.wait_for_selector("#api-key-row-new")
    await page.fill('#api-key-row-new input[name="label"]', "   ")
    await page.locator('#api-key-row-new input[name="label"]').evaluate(
        "el => el.removeAttribute('required')"
    )
    await page.click('#api-key-row-new button[type="submit"]')
    await page.wait_for_selector('#api-key-row-new [role="alert"]', timeout=10_000)
    assert await page.locator(rows).count() == before + 1  # only the form row was swapped

    await page.fill('#api-key-row-new input[name="label"]', "Smoke Tbody Key")
    await page.click('#api-key-row-new button[type="submit"]')
    await page.wait_for_selector("#new-key-modal", timeout=10_000)
    await page.wait_for_selector("#api-key-row-new", state="detached", timeout=10_000)
    assert await page.locator(rows).count() == before + 1
    assert "Smoke Tbody Key" in await page.locator("#api-keys-body").inner_text()
    # The form aims at <body>, but adding a dialog isn't a page change (#1081).
    await page.wait_for_timeout(_WAIT_MS + 100)
    assert await page.evaluate(_FOCUSED) == "new-key-value"
    await page.evaluate("document.getElementById('new-key-modal').remove()")

    new_row = page.locator(f"{rows}:has-text('Smoke Tbody Key')")
    await new_row.locator('button:has-text("Delete")').click()
    await page.click('[data-confirm-action="ok"]')  # admin-modal.js hx-confirm modal
    await new_row.wait_for(state="detached", timeout=10_000)
    assert await page.locator(rows).count() == before


# Person Role Assignments sort + archived toggle (#895/#897). Org names sort
# apart from start dates, so "still sorted by org descending" and "back to the
# server's default" never agree on the same order.
_SORT_ORGS = ("Sortsmoke Alpha", "Sortsmoke Bravo", "Sortsmoke Charlie")
_FLASH_SETTLE_MS = 5_000


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def sort_person(browser_db, seeded_ids):
    """A person with three active assignments (starts 2001–2003, orgs A–C), one
    archived (Delta, 2004), and a spare role in org "Sortsmoke Able" for the
    create step. Module-owned: the flow creates, edits and archives rows."""
    conn = await asyncpg.connect(browser_db)
    ids = {"person_id": generate_id(), "ra": {}}
    try:
        await conn.execute("INSERT INTO people (id) VALUES ($1)", ids["person_id"])
        await conn.execute(
            "INSERT INTO person_names (id, person_id, name, is_canonical)"
            " VALUES ($1, $2, 'Sortsmoke Person', TRUE)",
            generate_id(),
            ids["person_id"],
        )

        async def role(org_name: str, title: str) -> str:
            oid, rid = generate_id(), generate_id()
            await conn.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
            await conn.execute(
                "INSERT INTO organization_names (id, organization_id, name, is_canonical)"
                " VALUES ($1, $2, $3, TRUE)",
                generate_id(),
                oid,
                org_name,
            )
            await conn.execute(
                "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, $3)",
                rid,
                oid,
                title,
            )
            return rid

        rows = [(org, f"200{i + 1}-01-01", False) for i, org in enumerate(_SORT_ORGS)]
        rows.append(("Sortsmoke Delta", "2004-01-01", True))
        for org, start, archived in rows:
            ra_id = generate_id()
            await conn.execute(
                "INSERT INTO role_assignments (id, person_id, role_id, start_date, archived_at)"
                " VALUES ($1, $2, $3, $4::text::date,"
                " CASE WHEN $5::bool THEN NOW() END)",
                ra_id,
                ids["person_id"],
                await role(org, "Sortsmoke Member"),
                start,
                archived,
            )
            ids["ra"][org] = ra_id
        await role("Sortsmoke Able", "Sortsmoke Spare Role")
    finally:
        await conn.close()
    return ids


async def _visible_orgs(page) -> list[str]:
    """Org sort keys of the assignment rows a curator can see, top to bottom."""
    return await page.evaluate(
        """() => [...document.querySelectorAll('#person-assignments-table tbody tr[data-sort-id]')]
              .filter((tr) => getComputedStyle(tr).display !== 'none')
              .map((tr) => tr.dataset.sortOrg)"""
    )


async def test_assignment_sort_and_archived_toggle_survive_swaps(live_server, sort_person, page):
    """A non-default sort and the hide-archived state survive real tbody swaps
    from create, edit-save and archive (#895/#897); axe-clean at the end.

    Each write's answer is the server's default order; sortable-table.js must
    re-apply "Organization descending" after it. The archive flash says the row
    is hidden, and the toggle's count follows.
    """
    table = "#person-assignments-table"
    org_th = f'{table} th[data-sort-key="org"]'
    toggle = 'button[data-archived-toggle="person-assignments-table"]'
    page, _ = await goto_with_retry(page, f"{live_server}/admin/people/{sort_person['person_id']}/")

    # Default: status, then start (all Former here, so by start); the archived row is hidden.
    assert await _visible_orgs(page) == list(_SORT_ORGS)
    assert await page.inner_text(toggle) == "Show archived (1)"

    # Organization, descending: click once (sole key, ascending), twice (descending).
    await page.click(f"{org_th} button")
    await page.click(f"{org_th} button")
    assert await page.get_attribute(org_th, "aria-sort") == "descending"
    desc = ["Sortsmoke Charlie", "Sortsmoke Bravo", "Sortsmoke Alpha"]
    assert await _visible_orgs(page) == desc

    # Create (tbody swap): the new row (start 2000 → first by default) lands last.
    await page.click('button[data-new-row-id="person-assignment-row-new"]')
    inp = page.locator("#role-search-display-new")
    await inp.click()
    await inp.press_sequentially("Sortsmoke Spare", delay=25)
    await page.locator("#role-search-results-new li[data-id]").first.wait_for(
        state="visible", timeout=15_000
    )
    await inp.press("ArrowDown")
    await inp.press("Enter")
    await page.fill("#start-date-input-new", "2000-01-01")
    await page.click('#person-assignment-row-new button[type="submit"]')
    await page.wait_for_selector("#person-assignment-row-new", state="detached", timeout=10_000)
    assert await _visible_orgs(page) == [*desc, "Sortsmoke Able"]
    assert await page.get_attribute(org_th, "aria-sort") == "descending"

    # Edit-save (tbody swap): Alpha's start moves to 2099 (last by default) but stays put.
    alpha = sort_person["ra"]["Sortsmoke Alpha"]
    await page.click(f'#person-assignment-row-{alpha} button[aria-label^="Edit assignment"]')
    await page.fill(f"#start-date-input-{alpha}", "2099-01-01")
    await page.click(f'#person-assignment-row-{alpha} button:has-text("Save")')
    await page.wait_for_selector(f"#start-date-input-{alpha}", state="detached", timeout=10_000)
    assert await _visible_orgs(page) == [*desc, "Sortsmoke Able"]

    # Archive (tbody swap) while archived rows are hidden: Bravo vanishes, the count follows.
    bravo = sort_person["ra"]["Sortsmoke Bravo"]
    await page.click(f'#person-assignment-row-{bravo} button[aria-label^="Archive assignment"]')
    await page.click('[data-confirm-action="ok"]')  # admin-modal.js hx-confirm modal
    await page.wait_for_function(
        "(sel) => document.querySelector(sel).textContent === 'Show archived (2)'",
        arg=toggle,
        timeout=10_000,
    )
    assert await _visible_orgs(page) == ["Sortsmoke Charlie", "Sortsmoke Alpha", "Sortsmoke Able"]
    assert "It's hidden: use Show archived to see it." in await page.inner_text("#flash-region")
    assert await page.get_attribute(org_th, "aria-sort") == "descending"

    # Show archived: every row, still by org descending.
    await page.click(toggle)
    assert await page.inner_text(toggle) == "Hide archived"
    assert await _visible_orgs(page) == [
        "Sortsmoke Delta",
        "Sortsmoke Charlie",
        "Sortsmoke Bravo",
        "Sortsmoke Alpha",
        "Sortsmoke Able",
    ]
    # CR 3: keyboard multi-sort. Shift+Enter and Shift+Space on a focused heading
    # button must reach the click handler with shiftKey set.
    role_btn = page.locator(f'{table} th[data-sort-key="role"] button')
    await role_btn.focus()
    await page.keyboard.press("Shift+Enter")
    assert await page.get_attribute(table, "data-sort-state") == "org:desc,role:asc"
    await page.keyboard.press("Shift+Space")
    assert await page.get_attribute(table, "data-sort-state") == "org:desc,role:desc"
    assert await page.get_attribute(org_th, "aria-sort") == "descending"

    # The archive flash fades in (flash-in, 0.2 s opacity); the steps since can
    # finish inside that window, and axe samples a half-transparent flash as a
    # contrast failure. Let running animations settle first.
    await page.wait_for_function(
        "() => document.getAnimations().every((a) => a.playState !== 'running')",
        timeout=_FLASH_SETTLE_MS,
    )
    await axe_check(page, "person detail — assignments sorted, archived shown")

    # CR 1: the archived state rides only on the table's writes. A boosted link
    # inside the table (htmx GET, pushed URL) must not carry it into the address bar.
    await page.click('#person-assignments-table tbody a:has-text("Sortsmoke Charlie")')
    await page.wait_for_url(re.compile(r"/admin/orgs/[0-9A-Z]{26}/"), timeout=10_000)
    assert "archived_hidden" not in page.url

    # CR 8 (kept by the operator): Back restores htmx's history snapshot, so the
    # curator returns to the view they left — sort and archived visibility — not
    # the default. A reload is a fresh server render: the default again.
    person_url = re.compile(rf"/admin/people/{sort_person['person_id']}/$")
    await page.go_back()
    await page.wait_for_url(person_url, timeout=10_000)
    await page.wait_for_selector(f"{table}[data-sort-state]", timeout=10_000)
    assert await page.get_attribute(table, "data-sort-state") == "org:desc,role:desc"
    assert await page.get_attribute(org_th, "aria-sort") == "descending"
    assert await page.inner_text(toggle) == "Hide archived"
    assert (await _visible_orgs(page))[0] == "Sortsmoke Delta"  # archived, shown

    await page.reload()
    await page.wait_for_selector(f"{table}[data-sort-state]", timeout=10_000)
    assert await page.get_attribute(table, "data-sort-state") == "status:asc,start:asc,end:asc"
    assert await page.get_attribute(org_th, "aria-sort") is None
    assert await page.inner_text(toggle) == "Show archived (2)"
    assert "Sortsmoke Delta" not in await _visible_orgs(page)


# Role detail Assignments sort + archived toggle (#935): the person flow above,
# on the role page's table, sorted by Person. Every row is Former, so the
# default (Status, then Person) orders by name and "Person descending" is its
# exact reverse.
_ROLE_SORT_PEOPLE = ("Rolesort Alpha", "Rolesort Bravo", "Rolesort Charlie")


async def _seed_person(conn, name: str) -> str:
    pid = generate_id()
    await conn.execute("INSERT INTO people (id) VALUES ($1)", pid)
    await conn.execute(
        "INSERT INTO person_names (id, person_id, name, is_canonical) VALUES ($1, $2, $3, TRUE)",
        generate_id(),
        pid,
        name,
    )
    return pid


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def sort_role(browser_db, seeded_ids):
    """A role with three Former assignments (Alpha–Charlie, starts 2001–2003),
    one archived (Delta), and a spare person "Rolesort Able" for the create
    step. Module-owned: the flow creates, edits and archives rows."""
    conn = await asyncpg.connect(browser_db)
    ids = {"role_id": generate_id(), "ra": {}}
    try:
        await conn.execute(
            "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, 'Rolesort Member')",
            ids["role_id"],
            seeded_ids["org_id"],
        )
        rows = [(name, f"200{i + 1}-01-01", False) for i, name in enumerate(_ROLE_SORT_PEOPLE)]
        rows.append(("Rolesort Delta", "2004-01-01", True))
        for name, start, archived in rows:
            ra_id = generate_id()
            await conn.execute(
                "INSERT INTO role_assignments (id, person_id, role_id, start_date, archived_at)"
                " VALUES ($1, $2, $3, $4::text::date, CASE WHEN $5::bool THEN NOW() END)",
                ra_id,
                await _seed_person(conn, name),
                ids["role_id"],
                start,
                archived,
            )
            ids["ra"][name] = ra_id
        await _seed_person(conn, "Rolesort Able")
    finally:
        await conn.close()
    return ids


async def _visible_people(page) -> list[str]:
    """Person sort keys of the assignment rows a curator can see, top to bottom."""
    return await page.evaluate(
        """() => [...document.querySelectorAll('#assignments-table tbody tr[data-sort-id]')]
              .filter((tr) => getComputedStyle(tr).display !== 'none')
              .map((tr) => tr.dataset.sortPerson)"""
    )


async def test_role_assignment_sort_and_archived_toggle_survive_swaps(live_server, sort_role, page):
    """#935: a Person-descending sort and the hide-archived state survive real
    tbody swaps from create, edit-save and archive on the role page; axe-clean."""
    table = "#assignments-table"
    person_th = f'{table} th[data-sort-key="person"]'
    toggle = 'button[data-archived-toggle="assignments-table"]'
    page, _ = await goto_with_retry(page, f"{live_server}/admin/roles/{sort_role['role_id']}/")

    # Default: Status, then Person; the archived row is hidden and counted.
    assert await _visible_people(page) == list(_ROLE_SORT_PEOPLE)
    assert await page.get_attribute(f'{table} th[data-sort-key="status"]', "aria-sort") == (
        "ascending"
    )
    assert await page.inner_text(toggle) == "Show archived (1)"

    # Person, descending: click once (ascending), twice (descending).
    await page.click(f"{person_th} button")
    await page.click(f"{person_th} button")
    assert await page.get_attribute(person_th, "aria-sort") == "descending"
    desc = list(reversed(_ROLE_SORT_PEOPLE))
    assert await _visible_people(page) == desc

    # Create (tbody swap): "Able" comes first by default, but lands last here.
    await page.click('button[data-new-row-id="assignment-row-new"]')
    inp = page.locator("#person-search-display-new")
    await inp.click()
    await inp.press_sequentially("Rolesort Able", delay=25)
    await page.locator("#person-search-results-new li[data-id]").first.wait_for(
        state="visible", timeout=15_000
    )
    await inp.press("ArrowDown")
    await inp.press("Enter")
    await page.fill("#start-date-input-new", "2000-01-01")
    await page.click('#assignment-row-new button[type="submit"]')
    await page.wait_for_selector("#assignment-row-new", state="detached", timeout=10_000)
    assert await _visible_people(page) == [*desc, "Rolesort Able"]
    assert await page.get_attribute(person_th, "aria-sort") == "descending"

    # Edit-save (tbody swap): Alpha becomes Current (first by default) but stays put.
    alpha = sort_role["ra"]["Rolesort Alpha"]
    await page.click(f'#assignment-row-{alpha} button[aria-label^="Edit assignment"]')
    await page.click(f"#assignment-row-{alpha} .toggle__track")  # the styled switch
    assert await page.is_checked(f"#is-current-cb-{alpha}")
    await page.click(f'#assignment-row-{alpha} button:has-text("Save")')
    await page.wait_for_selector(f"#is-current-cb-{alpha}", state="detached", timeout=10_000)
    assert await _visible_people(page) == [*desc, "Rolesort Able"]

    # Archive (tbody swap) while archived rows are hidden: Bravo vanishes, the count follows.
    bravo = sort_role["ra"]["Rolesort Bravo"]
    await page.click(f'#assignment-row-{bravo} button[aria-label^="Archive assignment"]')
    await page.click('[data-confirm-action="ok"]')  # admin-modal.js hx-confirm modal
    await page.wait_for_function(
        "(sel) => document.querySelector(sel).textContent === 'Show archived (2)'",
        arg=toggle,
        timeout=10_000,
    )
    assert await _visible_people(page) == ["Rolesort Charlie", "Rolesort Alpha", "Rolesort Able"]
    assert "It's hidden: use Show archived to see it." in await page.inner_text("#flash-region")

    # Show archived: every row, still by Person descending.
    await page.click(toggle)
    assert await page.inner_text(toggle) == "Hide archived"
    assert await _visible_people(page) == [
        "Rolesort Delta",
        "Rolesort Charlie",
        "Rolesort Bravo",
        "Rolesort Alpha",
        "Rolesort Able",
    ]

    await page.wait_for_function(
        "() => document.getAnimations().every((a) => a.playState !== 'running')",
        timeout=_FLASH_SETTLE_MS,
    )
    await axe_check(page, "role detail — assignments sorted, archived shown")

    # The archived state rides only on the table's writes, never a boosted link's URL.
    await page.click(f'{table} tbody a:has-text("Rolesort Charlie")')
    await page.wait_for_url(re.compile(r"/admin/people/[0-9A-Z]{26}/"), timeout=10_000)
    assert "archived_hidden" not in page.url


# The largest production role (WAGOP Member, 2026-12-01): 2,133 assignments,
# 109 current and 303 archived. #935 asks for the re-sort's cost at that size.
_BIG_ROLE_ROWS, _BIG_ROLE_CURRENT, _BIG_ROLE_ARCHIVED = 2_133, 109, 303
# A regression guard, not a target: 209–597 ms measured 2026-12-01 (on #935).
_BIG_ROLE_SORT_BUDGET_MS = 2_000


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def big_role(browser_db, seeded_ids):
    """A role with WAGOP Member's row count and status mix, one person each.

    Unlike the other module fixtures, this one cleans up after itself (#935
    CR 3): 2,133 near-identical names would otherwise reach every later
    browser test's people list, search and dup count until the session-end
    truncate.
    """
    conn = await asyncpg.connect(browser_db)
    role_id = generate_id()
    people = []
    try:
        await conn.execute(
            "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, 'Bigrole Member')",
            role_id,
            seeded_ids["org_id"],
        )
        names, assignments = [], []
        for i in range(_BIG_ROLE_ROWS):
            pid = generate_id()
            people.append((pid,))
            names.append((generate_id(), pid, f"Bigrole Person {(i * 7919) % _BIG_ROLE_ROWS:04d}"))
            current = i < _BIG_ROLE_CURRENT
            archived = _BIG_ROLE_CURRENT <= i < _BIG_ROLE_CURRENT + _BIG_ROLE_ARCHIVED
            start = f"{1990 + i % 35}-{1 + i % 12:02d}-01"
            assignments.append((generate_id(), pid, role_id, current, start, archived))
        await conn.executemany("INSERT INTO people (id) VALUES ($1)", people)
        await conn.executemany(
            "INSERT INTO person_names (id, person_id, name, is_canonical)"
            " VALUES ($1, $2, $3, TRUE)",
            names,
        )
        await conn.executemany(
            "INSERT INTO role_assignments"
            " (id, person_id, role_id, is_current, start_date, archived_at)"
            " VALUES ($1, $2, $3, $4, $5::text::date, CASE WHEN $6::bool THEN NOW() END)",
            assignments,
        )
    finally:
        await conn.close()
    yield role_id
    conn = await asyncpg.connect(browser_db)
    try:
        ids = [pid for (pid,) in people]
        async with conn.transaction():
            done = [
                await conn.execute("DELETE FROM role_assignments WHERE role_id = $1", role_id),
                await conn.execute("DELETE FROM person_names WHERE person_id = ANY($1)", ids),
                await conn.execute("DELETE FROM people WHERE id = ANY($1)", ids),
                await conn.execute("DELETE FROM roles WHERE id = $1", role_id),
            ]
        n = _BIG_ROLE_ROWS
        assert done == [f"DELETE {n}", f"DELETE {n}", f"DELETE {n}", "DELETE 1"], done
    finally:
        await conn.close()


async def test_role_assignment_sort_at_full_size(live_server, big_role, page):
    """#935: time each heading's re-sort at 2,133 rows, layout included.

    The click handler sorts synchronously, so the span from click() to a forced
    layout covers the sort, the DOM moves and the reflow. Prints the figures
    (run with -s); asserts only a generous budget.
    """
    page, _ = await goto_with_retry(page, f"{live_server}/admin/roles/{big_role}/")
    assert await page.locator("#assignments-table tbody tr[data-sort-id]").count() == (
        _BIG_ROLE_ROWS
    )
    timings = await page.evaluate(
        """() => {
            const out = [];
            for (const key of ['person', 'person', 'start', 'end', 'status']) {
              const btn = document.querySelector(
                `#assignments-table th[data-sort-key="${key}"] button`);
              const t0 = performance.now();
              btn.click();
              void document.body.offsetHeight;
              const ms = Math.round(performance.now() - t0);
              out.push([document.querySelector('#assignments-table').dataset.sortState, ms]);
            }
            return out;
        }"""
    )
    print(f"\n#935 re-sort at {_BIG_ROLE_ROWS} rows (ms): {timings}")
    assert max(ms for _, ms in timings) < _BIG_ROLE_SORT_BUDGET_MS, timings


# Role Assignments list: server-side sort (#936). Thirty Former assignments
# (Listsort P01–P30, starts 2001–2030) in one org, two pages at 25 per page.
_LIST_SORT_URL = "/admin/role-assignments/?q=Listsort&status=active&page_size=25"


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def list_sort_rows(browser_db, seeded_ids):
    """Thirty assignments under the search token "Listsort", one role."""
    conn = await asyncpg.connect(browser_db)
    try:
        oid, rid = generate_id(), generate_id()
        await conn.execute("INSERT INTO organizations (id) VALUES ($1)", oid)
        await conn.execute(
            "INSERT INTO organization_names (id, organization_id, name, is_canonical)"
            " VALUES ($1, $2, 'Listsort Org', TRUE)",
            generate_id(),
            oid,
        )
        await conn.execute(
            "INSERT INTO roles (id, organization_id, title) VALUES ($1, $2, 'Listsort Clerk')",
            rid,
            oid,
        )
        for i in range(1, 31):
            await conn.execute(
                "INSERT INTO role_assignments (id, person_id, role_id, start_date)"
                " VALUES ($1, $2, $3, $4::text::date)",
                generate_id(),
                await _seed_person(conn, f"Listsort P{i:02d}"),
                rid,
                f"{2000 + i}-01-01",
            )
    finally:
        await conn.close()


async def _list_people(page) -> list[str]:
    """The Person cells of the list's rows, top to bottom."""
    return await page.eval_on_selector_all(
        "#ra-table tbody tr td:first-child a", "(as) => as.map((a) => a.textContent.trim())"
    )


def _sort_of(url: str) -> str | None:
    return (parse_qs(urlsplit(url).query).get("sort") or [None])[0]


async def _swap(page, action, url_test) -> None:
    """Run ``action``, then wait for the pushed URL and for htmx to settle.

    htmx binds swapped-in elements in its settle step (20 ms after the swap), so
    a key press landing inside that window hits a heading htmx hasn't bound yet.
    No person is that fast; the test waits for htmx:afterSettle instead.
    """
    await page.evaluate(
        """() => { window.__raSettled = false;
                   document.addEventListener('htmx:afterSettle',
                     () => { window.__raSettled = true; }, { once: true }); }"""
    )
    await action()
    await page.wait_for_url(url_test, timeout=10_000)
    await page.wait_for_function("() => window.__raSettled", timeout=10_000)


async def test_role_assignments_list_sorts_on_the_server(live_server, list_sort_rows, page):
    """Click and Shift-click (mouse and Shift+Enter) re-sort the whole list on the
    server; the URL, aria-sort, priorities and status line follow; focus stays
    on the heading; a new sort lands on page 1; search keeps the sort; Back and
    reload restore it; axe-clean."""
    start = "#ra-sort-start"
    start_th = '#ra-table th[data-sort-key="start"]'
    status_line = "#ra-list-status"
    page, _ = await goto_with_retry(page, f"{live_server}{_LIST_SORT_URL}")

    # Default: Status ↑, Person ↑, Start ↓ — all Former, so by name.
    assert await page.get_attribute('#ra-table th[data-sort-key="status"]', "aria-sort") == (
        "ascending"
    )
    assert (await _list_people(page))[:2] == ["Listsort P01", "Listsort P02"]

    # Page 2, then a new sort: back to page 1, whole list by start.
    await _swap(
        page, lambda: page.click('.pagination a:has-text("Next")'), re.compile(r"[?&]page=2")
    )
    await _swap(page, lambda: page.click(start), lambda u: _sort_of(u) == "start:asc")
    assert "page=2" not in page.url
    assert await page.get_attribute(start_th, "aria-sort") == "ascending"
    assert (await _list_people(page))[0] == "Listsort P01"
    assert await page.evaluate("() => document.activeElement.id") == "ra-sort-start"
    assert await page.text_content(status_line) == (
        "Showing 1–25 of 30. Sorted by Start (ascending)."
    )

    # Shift-click (mouse) adds Person as key 2; Start stays primary.
    await _swap(
        page,
        lambda: page.click("#ra-sort-person", modifiers=["Shift"]),
        lambda u: _sort_of(u) == "start:asc,person:asc",
    )
    assert await page.get_attribute(start_th, "aria-sort") == "ascending"
    person_state = await page.inner_text('#ra-table th[data-sort-key="person"] .th-sort__state')
    assert person_state == ", sorted ascending, priority 2"

    # Shift+Enter on the focused Start heading advances it in place.
    await page.focus(start)
    await _swap(
        page,
        lambda: page.keyboard.press("Shift+Enter"),
        lambda u: _sort_of(u) == "start:desc,person:asc",
    )
    assert (await _list_people(page))[0] == "Listsort P30"
    assert await page.evaluate("() => document.activeElement.id") == "ra-sort-start"

    # Search keeps the sort (the hidden input rides hx-include).
    await _swap(page, lambda: page.fill('input[name="q"]', "Listsort P1"), lambda u: "P1" in u)
    assert _sort_of(page.url) == "start:desc,person:asc"
    assert (await _list_people(page))[0] == "Listsort P19"

    await axe_check(page, "role assignments list — multi-key server sort")

    # Back restores the earlier view; a reload renders the URL's sort.
    await page.go_back()
    await page.wait_for_url(lambda u: "P1" not in u, timeout=10_000)
    assert _sort_of(page.url) == "start:desc,person:asc"
    assert await page.get_attribute(start_th, "aria-sort") == "descending"
    await page.reload()
    await page.wait_for_selector(start_th, timeout=10_000)
    assert await page.get_attribute(start_th, "aria-sort") == "descending"
    assert (await _list_people(page))[0] == "Listsort P30"


async def test_back_past_the_history_cache_restores_the_full_page(
    live_server, list_sort_rows, page
):
    """#970: a Back that misses htmx's history cache re-fetches the URL with
    HX-Request + HX-History-Restore-Request and swaps the answer into <body>; the
    list must answer with the whole page, not its region partial."""
    page, _ = await goto_with_retry(page, f"{live_server}{_LIST_SORT_URL}")
    await _swap(page, lambda: page.click("#ra-sort-start"), lambda u: _sort_of(u) == "start:asc")

    # Empty the cache (as 10+ later navigations would), then go Back.
    await page.evaluate(
        """() => { sessionStorage.removeItem('htmx-history-cache');
                   window.__raRestored = false;
                   document.addEventListener('htmx:historyRestore',
                     (e) => { window.__raRestored = e.detail.cacheMiss === true; },
                     { once: true }); }"""
    )
    await page.go_back()
    await page.wait_for_url(lambda u: _sort_of(u) is None, timeout=10_000)
    await page.wait_for_function("() => window.__raRestored", timeout=10_000)

    # htmx:historyRestore fires after the swap: the DOM is final, so count (no
    # auto-wait) and fail fast if the body holds only the region partial.
    assert await page.locator("h1").count() == 1
    assert await page.locator("header.admin-topbar").count() == 1
    assert await page.locator("#ra-list-region").count() == 1
    assert await page.inner_text("h1") == "Role Assignments"
    assert await page.text_content("#ra-list-status") == (
        "Showing 1–25 of 30. Sorted by Status (ascending), then Person (ascending),"
        " then Start (descending)."
    )
    assert (await _list_people(page))[0] == "Listsort P01"


# Every live region whose content changes during a swap — what a screen reader
# is handed. role=status/alert/log are live by role; aria-live="off" is not.
_RECORD_LIVE = """() => {
  window.__liveTouched = new Set();
  const live = '[aria-live]:not([aria-live="off"]), [role="status"], [role="alert"], [role="log"]';
  window.__liveObserver = new MutationObserver((records) => {
    for (const r of records) {
      const el = r.target.nodeType === 1 ? r.target : r.target.parentElement;
      const region = el && el.closest(live);
      if (region) window.__liveTouched.add(region);
    }
  });
  window.__liveObserver.observe(document.body,
    { subtree: true, childList: true, characterData: true });
}"""

_ANNOUNCED = """() => { window.__liveObserver.disconnect();
  return [...window.__liveTouched].map((el) => el.textContent.replace(/\\s+/g, ' ').trim()); }"""


async def _announced(page, action, url_test) -> list[str]:
    await page.evaluate(_RECORD_LIVE)
    await _swap(page, action, url_test)
    await page.wait_for_timeout(2 * _WAIT_MS + 100)  # a pager's line is written last (#1081)
    return await page.evaluate(_ANNOUNCED)


async def test_list_swaps_announce_one_sentence(live_server, list_sort_rows, page):
    """#971: a list swap hands screen readers its status sentence, not the table."""
    page, _ = await goto_with_retry(page, f"{live_server}{_LIST_SORT_URL}")
    said = await _announced(
        page, lambda: page.click("#ra-sort-start"), lambda u: _sort_of(u) == "start:asc"
    )
    assert said == ["Showing 1–25 of 30. Sorted by Start (ascending)."]

    said = await _announced(
        page, lambda: page.click('.pagination a:has-text("Next")'), re.compile(r"[?&]page=2")
    )
    assert said == ["Showing 26–30 of 30. Sorted by Start (ascending)."]

    page, _ = await goto_with_retry(page, f"{live_server}/admin/people/?q=Listsort")
    said = await _announced(
        page, lambda: page.fill('input[name="q"]', "Listsort P1"), lambda u: "P1" in u
    )
    assert said == ["Showing 1–10 of 10."]


@pytest.mark.parametrize(
    ("path", "prefix"), [("orgs", "orgs"), ("people", "people"), ("roles", "roles-list")]
)
async def test_search_in_merge_mode_announces_the_selection(
    live_server, seeded_ids, page, path, prefix
):
    """#1128: a search says, in the same announcement, which row is still selected."""
    page, _ = await goto_with_retry(page, f"{live_server}/admin/{path}/")
    await page.click(f"#{prefix}-merge-btn")
    first = page.locator(f"#{prefix}-table tbody tr[data-title]").first
    title = await first.get_attribute("data-title")
    await first.locator("input").check()

    said = await _announced(
        page, lambda: page.fill('input[name="q"]', "zzznomatch"), lambda u: "zzz" in u
    )
    assert said == [f'No matches. Still selected to merge: "{title}".']


# Failed requests (#1074). Each failure is forced in the browser, so the server
# never sees the request and the shared seed stays as seeded.
_SAVE_FAILED = "That didn't save. Try again."
_NO_ANSWER = "No answer from the server. Check whether it saved before trying again."
_LOAD_FAILED = "That didn't load. Try again."
_FAILURES = ["500", "dropped"]
# A write that got no answer may still have been saved.
_WRITE_FAILED = {"500": _SAVE_FAILED, "dropped": _NO_ANSWER}


async def _force_failure(page, pattern, how: str) -> None:
    """Answer every request matching ``pattern`` with a 500 page, or with nothing."""

    async def handle(route):
        if how == "dropped":
            await route.abort()
        else:
            await route.fulfill(status=500, content_type="text/html", body="<h1>Traceback</h1>")

    await page.route(pattern, handle)


async def _flashes(page) -> list[tuple[str, str]]:
    """(class, text) of each flash on the page."""
    return [
        tuple(f)
        for f in await page.eval_on_selector_all(
            "#flash-region .flash",
            "(els) => els.map((e) => [e.className, e.querySelector('.flash__body').textContent])",
        )
    ]


async def _assert_one_error(page, message: str) -> None:
    """Exactly one error flash, reading ``message``, and nothing left busy."""
    await page.wait_for_selector("#flash-region .flash", timeout=5_000)
    await page.wait_for_timeout(300)  # a second flash would have landed by now
    assert await _flashes(page) == [("flash flash--error", message)]
    assert await page.locator("[aria-busy]").count() == 0


async def _wait_until_bound(page) -> None:
    """Wait for htmx to bind what it just swapped in, ~20 ms after it's visible.

    Until then a form submits natively and leaves the page. ``htmx-added`` comes
    off as the binding runs.
    """
    await page.wait_for_function("() => !document.querySelector('.htmx-added')")


async def _open_contact_edit(page, live_server, seeded_ids):
    """The seeded org contact's inline edit row, once the page's own loads settle."""
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/{seeded_ids['org_id']}/")
    await page.wait_for_load_state("networkidle")
    row = f"#contact-row-{seeded_ids['org_sub']['contact_id']}"
    await page.click(f'{row} button[aria-label^="Edit contact"]')
    save = page.locator(f'{row} form button[type="submit"]')
    await save.wait_for(state="visible", timeout=5_000)
    await _wait_until_bound(page)
    return page, save


@pytest.mark.parametrize("how", _FAILURES)
async def test_failed_save_says_so(live_server, seeded_ids, page, how):
    """A failed ``hx-post`` flashes an error in text; the form and focus stay."""
    page, save = await _open_contact_edit(page, live_server, seeded_ids)
    await _force_failure(page, "**/edit-row/", how)
    await save.focus()
    await page.keyboard.press("Enter")
    await _assert_one_error(page, _WRITE_FAILED[how])
    assert await save.evaluate("(b) => b === document.activeElement")


@pytest.mark.parametrize("how", _FAILURES)
@pytest.mark.parametrize(
    ("control", "pattern"),
    [
        ("search", re.compile(r"P1")),
        ("pagination", re.compile(r"[?&]page=2")),
        ("boosted link", "**/admin/people/"),
    ],
)
async def test_failed_load_says_so(live_server, list_sort_rows, page, control, pattern, how):
    """A failed GET reads as a load, never as a save, and the old page stays."""
    page, _ = await goto_with_retry(page, f"{live_server}{_LIST_SORT_URL}")
    await page.wait_for_load_state("networkidle")
    await _force_failure(page, pattern, how)
    if control == "search":
        sender = page.locator('input[name="q"]')
        await sender.fill("Listsort P1")
    else:
        sender = page.locator(
            '.pagination a:has-text("Next")'
            if control == "pagination"
            else '.admin-sidebar a[href="/admin/people/"]'
        ).first
        await sender.focus()
        await page.keyboard.press("Enter")
    await _assert_one_error(page, _LOAD_FAILED)
    assert await sender.evaluate("(e) => e === document.activeElement")
    assert (await _list_people(page))[0] == "Listsort P01"


async def test_error_flash_stays_until_the_retry_works(live_server, seeded_ids, page):
    """The error outlives the four-second dismissal; the save that works removes it.
    The retry is answered by hand, so nothing is written."""
    page, save = await _open_contact_edit(page, live_server, seeded_ids)
    await _force_failure(page, "**/edit-row/", "500")
    await save.click()
    await _assert_one_error(page, _SAVE_FAILED)
    await page.wait_for_timeout(4_500)
    await _assert_one_error(page, _SAVE_FAILED)
    await page.unroute("**/edit-row/")
    await page.route("**/edit-row/", lambda r: r.fulfill(status=204, body=""))
    await save.click()
    await page.wait_for_selector("#flash-region .flash", state="detached", timeout=5_000)


async def test_failed_background_loads_say_so_once(live_server, seeded_ids, page):
    """An org page loads several fragments on its own: an outage is one message."""
    failed = []
    page.on("requestfailed", lambda r: failed.append(r.url))
    await _force_failure(page, "**/admin/_overlay/**", "dropped")
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/{seeded_ids['org_id']}/")
    await _assert_one_error(page, _LOAD_FAILED)
    assert len(failed) > 1, "only one fragment failed, so nothing was collapsed"


@pytest.mark.parametrize("how", _FAILURES)
async def test_failed_back_says_so(live_server, list_sort_rows, page, how):
    """A Back that misses the history cache moves the URL, then loads: say it failed."""
    page, _ = await goto_with_retry(page, f"{live_server}{_LIST_SORT_URL}")
    await _swap(page, lambda: page.click("#ra-sort-start"), lambda u: _sort_of(u) == "start:asc")
    await page.evaluate("sessionStorage.removeItem('htmx-history-cache')")
    await _force_failure(page, "**/admin/role-assignments/**", how)
    await page.go_back()
    await _assert_one_error(page, _LOAD_FAILED)


async def test_back_from_the_history_cache_is_not_busy(live_server, list_sort_rows, page):
    """htmx snapshots the page while the list region is still marked busy."""
    page, _ = await goto_with_retry(page, f"{live_server}{_LIST_SORT_URL}")
    await _swap(page, lambda: page.click("#ra-sort-start"), lambda u: _sort_of(u) == "start:asc")
    await page.evaluate(
        """() => { window.__raRestored = false;
                   document.addEventListener('htmx:historyRestore',
                     () => { window.__raRestored = true; }, { once: true }); }"""
    )
    await page.go_back()
    await page.wait_for_function("() => window.__raRestored", timeout=10_000)
    assert await page.locator("[aria-busy]").count() == 0


@pytest.mark.parametrize("status", [204, 200])
async def test_refusal_flashes_only_its_warning(live_server, seeded_ids, page, status):
    """The two refusal shapes (ADMIN_ARCHIVE.md's 204, ``htmx_refusal``'s 200) aren't failures."""
    page, save = await _open_contact_edit(page, live_server, seeded_ids)
    trigger = json.dumps({"showFlash": {"level": "warning", "body": "Refused."}})
    headers = {"HX-Trigger": trigger, "HX-Reswap": "none"}
    await page.route("**/edit-row/", lambda r: r.fulfill(status=status, headers=headers, body=""))
    await save.click()
    await page.wait_for_selector("#flash-region .flash", timeout=5_000)
    await page.wait_for_timeout(300)
    assert await _flashes(page) == [("flash flash--warning", "Refused.")]
    assert await page.locator("[aria-busy]").count() == 0


async def test_retargeted_validation_error_is_not_busy(live_server, seeded_ids, page):
    """An error answer lands on its own row (HX-Retarget), so htmx settles that row
    and not the table body the request marked busy."""
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/{seeded_ids['org_id']}/")
    await page.click('button[data-new-row-id="email-row-new"]')
    form = page.locator("#email-row-new form")
    await form.wait_for(state="visible", timeout=5_000)
    await _wait_until_bound(page)
    await form.evaluate("(f) => { f.noValidate = true; }")
    await form.locator('[name="value"]').fill("not-an-email")
    await form.locator('button[type="submit"]').click()
    await page.wait_for_selector("#email-row-new .alert--error", timeout=5_000)
    await page.wait_for_load_state("networkidle")
    assert await page.locator("[aria-busy]").count() == 0
    assert await _flashes(page) == []


@pytest.mark.parametrize("how", _FAILURES)
async def test_failed_delete_flashes_once(live_server, seeded_ids, page, how):
    """``hx-confirm`` closes its dialog before the request, so the page must say it."""
    pid = seeded_ids["archived_person_id"]
    page, _ = await goto_with_retry(page, f"{live_server}/admin/people/{pid}/")
    await page.wait_for_load_state("networkidle")
    await _force_failure(page, f"**/admin/people/{pid}/", how)
    await page.click(".danger-zone button[hx-delete][hx-confirm]")
    await page.click('[data-confirm-action="ok"]')
    await _assert_one_error(page, _WRITE_FAILED[how])
    assert await page.evaluate("document.activeElement.hasAttribute('hx-delete')")


@pytest_asyncio.fixture(loop_scope="session")
async def refused_org(browser_db, seeded_ids):
    """An archived org another org's event links to, so its delete is refused (#608).

    Owned by the test that asks: it restores the org and adds the link itself.
    """
    conn = await asyncpg.connect(browser_db)
    try:
        oid, owner = generate_id(), generate_id()
        for i, name, archived in (
            (oid, "Smoke Refused Org", True),
            (owner, "Smoke <i>Linking</i> Org", False),
        ):
            await conn.execute(
                "INSERT INTO organizations (id, archived_at)"
                " VALUES ($1, CASE WHEN $2 THEN now() END)",
                i,
                archived,
            )
            await conn.execute(
                "INSERT INTO organization_names (id, organization_id, name, is_canonical)"
                " VALUES ($1, $2, $3, TRUE)",
                generate_id(),
                i,
                name,
            )
        yield conn, oid, owner
    finally:
        await conn.close()


@pytest.mark.parametrize("why", ["active", "linked"])
async def test_refused_delete_says_why(live_server, refused_org, page, why):
    """#1076: the server's reason in one warning, and no "That didn't save" beside it.

    ``active`` is the stale page: Delete shows on an archived record only, so the
    org is restored under an open page.
    """
    conn, oid, owner = refused_org
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/{oid}/")
    await page.wait_for_load_state("networkidle")
    if why == "active":
        await conn.execute("UPDATE organizations SET archived_at = NULL WHERE id = $1", oid)
    else:
        await conn.execute(
            "INSERT INTO entity_events"
            " (id, entity_type, entity_id, event_type_id, linked_entity_type, linked_entity_id)"
            " SELECT $1, 'organization', $2, id, 'organization', $3"
            " FROM entity_event_types WHERE slug = 'succeeded_by'",
            generate_id(),
            owner,
            oid,
        )
    url = page.url
    async with page.expect_response(lambda r: r.request.method == "DELETE") as answer:
        await page.click(".danger-zone button[hx-delete][hx-confirm]")
        await page.click('[data-confirm-action="ok"]')
    assert (await answer.value).status == 204
    await page.wait_for_selector("#flash-region .flash", timeout=5_000)
    await page.wait_for_timeout(300)  # a second flash would have landed by now
    [(level, body)] = await _flashes(page)
    assert level == "flash flash--warning"
    # Shown as text, so the name's markup was escaped on the way.
    expected = "archive it first" if why == "active" else "Succeeded By on Smoke <i>Linking</i> Org"
    assert expected in body
    assert await page.locator("#flash-region .flash[role='alert']").count() == 1
    assert await page.locator("[aria-busy]").count() == 0
    assert page.url == url
    assert await page.evaluate("document.activeElement.hasAttribute('hx-delete')")
    if why == "linked":  # the longest reason: it must outlast the 4 s other warnings get
        await page.wait_for_timeout(4_500)
        assert await _flashes(page) == [(level, body)]
        await page.click("#flash-region .flash__close")
        assert await _flashes(page) == []


async def _select_people_to_merge(page, live_server, seeded_ids):
    page, _ = await goto_with_retry(page, f"{live_server}/admin/people/")
    await page.wait_for_load_state("networkidle")
    await page.click("#people-merge-btn")
    for key in ("person_id", "person2_id"):
        await page.check(f'input[name="merge-select"][value="{seeded_ids[key]}"]')
    return page


async def test_failed_merge_preview_keeps_the_selection(live_server, seeded_ids, page):
    """Any flash used to end merge mode; an error must leave the pair to retry."""
    page = await _select_people_to_merge(page, live_server, seeded_ids)
    await _force_failure(page, "**/merge-preview/**", "500")
    await page.click(".merge-bar__keep-a")
    await _assert_one_error(page, _LOAD_FAILED)
    assert await page.locator('input[name="merge-select"]:checked').count() == 2


@pytest.mark.parametrize("how", _FAILURES)
@pytest.mark.parametrize(
    ("button", "pattern", "messages"),
    [
        ("#merge-execute-btn", "**/merge-with/**", _WRITE_FAILED),
        ("#merge-swap-btn", "**/merge-preview/**", dict.fromkeys(_FAILURES, _LOAD_FAILED)),
    ],
)
async def test_merge_modal_shows_its_own_error(
    live_server, seeded_ids, page, button, pattern, messages, how
):
    """In the merge modal the error is an alert inside the dialog, with no flash."""
    page = await _select_people_to_merge(page, live_server, seeded_ids)
    await page.click(".merge-bar__keep-a")
    await page.wait_for_selector("#merge-form", timeout=5_000)
    await _force_failure(page, pattern, how)
    await page.focus(button)
    await page.keyboard.press("Enter")
    alert = page.locator("#merge-form .alert--error[role='alert']")
    await alert.wait_for(state="visible", timeout=5_000)
    await page.wait_for_timeout(300)
    assert await alert.all_text_contents() == [messages[how]]
    assert await _flashes(page) == []
    assert await page.locator("[aria-busy]").count() == 0
    assert await page.evaluate("(s) => document.activeElement.matches(s)", button)
    await axe_check(page, "people list — merge preview modal, failed request")


async def _assert_dialog_shows_each_failure(page, pattern, how, send, message, focused) -> None:
    """``send`` fails twice, and each time the open dialog alone says so (#1077).

    The second answer is held back, to see the first alert go when the request does.
    """
    await _force_failure(page, pattern, how)
    await send()
    alert = page.locator(".modal .alert--error[role='alert']")
    await alert.wait_for(state="visible", timeout=5_000)
    first = await alert.element_handle()

    held, answer = asyncio.Event(), asyncio.Event()

    async def hold(route):
        held.set()
        await answer.wait()
        await route.fallback()  # to _force_failure's handler

    await page.route(pattern, hold)
    await send()
    await asyncio.wait_for(held.wait(), timeout=5)
    assert await alert.count() == 0, "the last error is still up while the retry runs"
    answer.set()
    await alert.wait_for(state="visible", timeout=5_000)
    await page.wait_for_timeout(300)  # a flash would have landed by now

    assert not await first.evaluate("(e) => e.isConnected"), "the same alert isn't read twice"
    assert await alert.all_text_contents() == [message]
    assert await alert.evaluate("(e) => e.nextElementSibling.className") == "modal__actions"
    # Clear of the field above, whose focus ring would cover its edge.
    gap = """(e) => e.getBoundingClientRect().top
                    - e.previousElementSibling.getBoundingClientRect().bottom"""
    assert await alert.evaluate(gap) >= 8
    assert await _flashes(page) == []
    assert await page.locator("[aria-busy]").count() == 0
    assert await page.evaluate("(s) => document.activeElement.matches(s)", focused)
    context = f"{page.url} — dialog, failed {pattern}"
    await axe_check(page, context)
    await page.set_viewport_size(_NARROW)
    await assert_reflows(page, f"{context} at 320 px")
    await axe_check(page, f"{context} at 320 px", skip=("scrollable-region-focusable",))


_TYPED_ADDRESS = {
    "address_line_1": "100 main street southwest",
    "address_line_2": "suite 200",
    "city": "olympia",
    "region": "WA",
    "postal_code": "98501",
    "country": "US",
    "address_type": "mailing",
}
_FOUND_ADDRESS = _TYPED_ADDRESS | {"standardized": "100 MAIN ST SW STE 200, OLYMPIA WA 98501"}
_KEEP, _ACCEPT = ".modal__actions .btn--secondary", ".modal__actions .btn--primary"


async def _open_address_confirm(page, live_server, seeded_ids, entity: str, id_name: str):
    """The confirm dialog over a new address row, in its real template.

    The answer is stubbed, because the server's normalizer has no address service here.
    """
    dialog = (
        Jinja2Templates(directory="src/templates")
        .get_template(f"admin/{entity}/partials/_address_confirm_modal.html")
        .render(
            {id_name: seeded_ids[id_name]},
            addr_id=None,
            original=_TYPED_ADDRESS,
            normalized=_FOUND_ADDRESS | {"latitude": None, "longitude": None},
            validation_status="confirmed_missing_secondary",
            validation_provider="usps",
        )
    )

    async def confirm(route):
        await route.fulfill(
            status=200,
            content_type="text/html",
            headers={"HX-Retarget": "#address-confirm-portal", "HX-Reswap": "innerHTML"},
            body=dialog,
        )

    page, _ = await goto_with_retry(page, f"{live_server}/admin/{entity}/{seeded_ids[id_name]}/")
    await page.wait_for_load_state("networkidle")
    await page.route("**/addresses/", confirm)
    await page.click("button[hx-get$='/addresses/new-row/']")
    await page.wait_for_selector("#addresses-table form")
    await _wait_until_bound(page)
    await page.fill("#addresses-table [name='address_line_1']", _TYPED_ADDRESS["address_line_1"])
    await page.click("#addresses-table form button[type='submit']")
    await page.wait_for_selector("#addr-confirm-title", timeout=5_000)
    await _wait_until_bound(page)
    return page


@pytest.mark.parametrize(("button", "how"), [(_KEEP, "500"), (_ACCEPT, "dropped")])
@pytest.mark.parametrize(
    ("entity", "id_name"),
    [("orgs", "org_id"), ("people", "person_id"), ("jurisdictions", "jurisdiction_id")],
)
async def test_address_confirm_shows_its_own_error(
    live_server, seeded_ids, page, entity, id_name, button, how
):
    page = await _open_address_confirm(page, live_server, seeded_ids, entity, id_name)

    async def send():
        await page.focus(button)
        await page.keyboard.press("Enter")

    await _assert_dialog_shows_each_failure(
        page, "**/addresses/", how, send, _WRITE_FAILED[how], button
    )


@pytest.mark.parametrize("how", _FAILURES)
@pytest.mark.parametrize("request_", ["search", "preview"])
async def test_merge_search_shows_its_own_error(live_server, seeded_ids, page, request_, how):
    """The preview is sent by a script, so it names the dialog as its source."""
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/{seeded_ids['org_id']}/")
    await page.wait_for_load_state("networkidle")
    await page.click('.danger-zone button[hx-get$="/merge-search/"]')
    await page.wait_for_selector("#merge-target-display", timeout=5_000)
    await _wait_until_bound(page)
    terms = iter(["A11y Org Two", "A11y Org Tw"])

    async def send():
        await page.fill("#merge-target-display", next(terms))
        if request_ == "preview":
            await page.wait_for_selector("#merge-target-results li[data-id]", timeout=5_000)
            await page.keyboard.press("ArrowDown")
            await page.keyboard.press("Enter")

    pattern = "**/merge-target-search/**" if request_ == "search" else "**/merge-preview/**"
    await _assert_dialog_shows_each_failure(
        page, pattern, how, send, _LOAD_FAILED, "#merge-target-display"
    )


# --- Focus after a swap that takes the focused control (#1073, #1081) --------

_WAIT_MS = 300  # page-focus.js's WAIT
_FOCUSED = """() => { const e = document.activeElement;
    return e.tagName === 'H1' ? 'h1: ' + e.textContent.trim()
      : e.dataset.pager ? 'pager: ' + e.dataset.pager : e.id || e.tagName; }"""
_RING = """() => { const s = getComputedStyle(document.activeElement);
    return s.outlineStyle === 'none' ? null : s.outlineStyle + ' ' + s.outlineWidth; }"""
_IN_MAIN = "() => document.getElementById('main-content').contains(document.activeElement)"
_PEOPLE_LINK = '.admin-sidebar a[href="/admin/people/"]'


async def _change_page(page, action, url_test) -> None:
    """Run ``action``, then wait for the page change itself to settle: a boosted one, or
    an ``HX-Location`` answer's, which htmx sends from <body>.

    ``_swap`` takes the first settle, which can be the old page's own dup badge.
    """
    await page.evaluate(
        """() => { window.__pageSettled = false;
                   document.addEventListener('htmx:afterSettle',
                     (e) => { const { boosted, requestConfig: sent } = e.detail;
                       if (boosted || (sent && sent.elt === document.body))
                         window.__pageSettled = true; }); }"""
    )
    await action()
    await page.wait_for_url(url_test, timeout=10_000)
    await page.wait_for_function("() => window.__pageSettled", timeout=10_000)


async def _focus_after_the_wait(page) -> str:
    await page.wait_for_timeout(_WAIT_MS + 100)
    return await page.evaluate(_FOCUSED)


async def _go_to_people(page) -> None:
    """Follow the sidebar's People link, a boosted page change."""
    await _change_page(page, lambda: page.click(_PEOPLE_LINK), re.compile(r"/admin/people/$"))


@pytest.mark.parametrize(("how", "ring"), [("keyboard", "solid 2px"), ("mouse", None)])
async def test_page_change_focuses_the_heading(live_server, seeded_ids, page, how, ring):
    """The heading takes focus, so a screen reader reads it and Tab goes on into the
    page. Only a keyboard user sees the ring."""
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/")
    if how == "keyboard":
        await page.focus(_PEOPLE_LINK)
        await _change_page(
            page, lambda: page.keyboard.press("Enter"), re.compile(r"/admin/people/$")
        )
    else:
        await _go_to_people(page)
    assert await _focus_after_the_wait(page) == "h1: People"
    assert await page.evaluate(_RING) == ring
    await axe_check(page, f"people list — heading focused by {how}")
    await page.keyboard.press("Tab")
    assert await page.evaluate(_IN_MAIN)


async def test_page_change_from_the_mobile_menu_focuses_the_heading(live_server, seeded_ids, page):
    """Closing the menu focuses its button, and htmx restores that on the new page."""
    await page.set_viewport_size({"width": 390, "height": 800})
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/")
    await page.click("#nav-toggle")
    await _go_to_people(page)
    assert await _focus_after_the_wait(page) == "h1: People"


async def test_skip_link_works_after_a_page_change(live_server, seeded_ids, page):
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/")
    await _go_to_people(page)
    await page.focus(".skip-link")
    await page.keyboard.press("Enter")
    await page.wait_for_url(re.compile(r"#main-content$"), timeout=5_000)
    await page.keyboard.press("Tab")
    assert await page.evaluate(_IN_MAIN)


async def test_whole_page_filter_focuses_the_heading(live_server, seeded_ids, page):
    """API Requests filters with a boosted form: the whole page is replaced, and the
    field that sent it has no id to restore focus by."""
    page, _ = await goto_with_retry(page, f"{live_server}/admin/activity/requests/")
    await page.fill('input[name="q"]', "people")
    await _change_page(page, lambda: page.keyboard.press("Enter"), re.compile(r"[?&]q=people"))
    assert await _focus_after_the_wait(page) == "h1: API Requests"


@pytest.mark.parametrize(
    ("sender", "lands_on"),
    [("#start_date", "start_date"), ("button[type=submit]", "h1: New Role Assignment")],
)
async def test_refused_form_keeps_the_field(live_server, seeded_ids, page, sender, lands_on):
    """A refused save renders the form again with a 200. Sent from a field, focus stays
    on that field; sent from the button, which has no id, it goes to the heading."""
    page, _ = await goto_with_retry(page, f"{live_server}/admin/role-assignments/new/")
    form = page.locator("#main-content form")
    await form.locator('[name="person_id"]').select_option(seeded_ids["person_id"])
    await form.locator('[name="role_id"]').select_option(seeded_ids["role_id"])
    # The page's own script keeps "current" and an end date apart; the server refuses both.
    await form.evaluate(
        """(f) => { f.elements.is_current.checked = true;
                    f.elements.start_date.value = '2020-01-01';
                    f.elements.end_date.disabled = false;
                    f.elements.end_date.value = '2021-01-01'; }"""
    )
    await form.locator(sender).focus()
    await _change_page(page, lambda: page.keyboard.press("Enter"), re.compile(r"/new/$"))
    assert await page.locator('#main-content [role="alert"]').count() == 1
    assert await _focus_after_the_wait(page) == lands_on


async def test_region_swaps_leave_focus_alone(live_server, list_sort_rows, page):
    """Sort, search and filter keep focus on their control, after the wait too."""
    page, _ = await goto_with_retry(page, f"{live_server}{_LIST_SORT_URL}")
    await page.focus("#ra-sort-start")
    await _swap(page, lambda: page.keyboard.press("Enter"), lambda u: _sort_of(u) == "start:asc")
    assert await page.evaluate(_FOCUSED) == "ra-sort-start"

    await page.focus("#ra-status-filter")
    await _swap(
        page, lambda: page.select_option("#ra-status-filter", "all"), re.compile(r"status=all")
    )
    assert await page.evaluate(_FOCUSED) == "ra-status-filter"

    await _swap(page, lambda: page.fill('input[name="q"]', "Listsort P"), lambda u: "P" in u)
    await page.wait_for_timeout(_WAIT_MS + 100)
    assert await page.evaluate("() => document.activeElement.name") == "q"


# When focus lands and when a status line is written, on the page's own clock: "settle"
# is the swap of the page or list region.
_TIMELINE = """() => {
  const log = (window.__timeline = []);
  const add = (what) => log.push([what, performance.now()]);
  document.addEventListener('htmx:afterSettle', (e) => {
    const { target, requestConfig: sent } = e.detail;
    if (!sent || !(sent.elt === document.body || sent.elt.dataset.pager)) return;
    window.__scrolledAt = document.getElementById('main-content').scrollTop;
    add('settle');
  }, true);
  document.addEventListener('focusin', (e) => {
    const d = e.target.dataset;
    add('focus ' + (d.pager || e.target.tagName));
  });
  new MutationObserver((records) => {
    for (const r of records)
      if (r.addedNodes.length && r.target.matches && r.target.matches('[role=status]'))
        add('line ' + r.target.textContent.replace(/\\s+/g, ' ').trim());
  }).observe(document.body, { subtree: true, childList: true });
}"""

_PAGED_URL = "/admin/role-assignments/?q=Listsort&status=active&page_size=10"  # three pages


def _pager(key: str) -> str:
    return f'.pagination [data-pager="{key}"]'


@pytest.mark.parametrize(
    ("start", "key", "how", "lands_on", "says"),
    [
        (1, "next", "keyboard", "next", "Showing 11–20 of 30."),
        (2, "next", "keyboard", "3", "Showing 21–30 of 30."),  # the last page: no Next
        (2, "prev", "keyboard", "1", "Showing 1–10 of 30."),  # the first: no Prev
        (1, "3", "mouse", "3", "Showing 21–30 of 30."),
    ],
)
async def test_pager_keeps_focus(
    live_server, list_sort_rows, page, start, key, how, lands_on, says
):
    """The pressed control goes with its region. 300 ms later focus is on the same one in
    the new region, or on the current page's number; the status line comes 300 ms after."""
    page, _ = await goto_with_retry(page, f"{live_server}{_PAGED_URL}&page={start}")
    await _wait_until_bound(page)
    if how == "keyboard":
        await page.focus(_pager(key))
    await page.evaluate(_TIMELINE)
    if how == "keyboard":
        await page.keyboard.press("Enter")
    else:
        await page.click(_pager(key))
    await page.wait_for_function(
        "() => window.__timeline.some(([what]) => what.startsWith('line'))", timeout=10_000
    )

    timeline = await page.evaluate("window.__timeline")
    if how == "mouse":
        assert timeline.pop(0)[0] == f"focus {key}"  # the click itself
    (_, settled), (focus, focused), (line, written) = timeline
    assert focus == f"focus {lands_on}"
    assert line.startswith(f"line {says}")
    assert focused - settled >= _WAIT_MS - 1
    assert written - focused >= _WAIT_MS - 1
    assert await page.evaluate(_FOCUSED) == f"pager: {lands_on}"
    assert await page.evaluate(_RING) == ("solid 2px" if how == "keyboard" else None)
    scrolled = "() => document.getElementById('main-content').scrollTop - window.__scrolledAt"
    assert await page.evaluate(scrolled) == 0
    await axe_check(page, f"role assignments list — focus on pager control {lands_on}")


# Page scripts' own 300 ms timers, stretched, so a test can act during the wait on a
# host of any speed.
_LONG_WAIT_MS = 3_000
_STRETCH_THE_WAIT = f"""(() => {{ const set = window.setTimeout;
  window.setTimeout = (fn, ms, ...rest) =>
    set(fn, ms === {_WAIT_MS} ? {_LONG_WAIT_MS} : ms, ...rest); }})()"""


async def test_key_press_ends_the_pagers_wait(live_server, list_sort_rows, page):
    """Tab goes on from the pager, not from the top of the page."""
    await page.add_init_script(_STRETCH_THE_WAIT)
    page, _ = await goto_with_retry(page, f"{live_server}{_PAGED_URL}")
    await _swap(page, lambda: page.click(_pager("2")), re.compile(r"[?&]page=2"))
    assert await page.evaluate(_FOCUSED) == "BODY"
    await page.keyboard.press("Tab")
    assert await page.evaluate(_FOCUSED) == "pager: 3"  # the stop after page 2
    assert "Showing 1–10" in await page.text_content("#ra-list-status")


async def test_new_request_cancels_the_pagers_wait(live_server, list_sort_rows, page):
    """While the new request runs, the old wait moves no focus and writes no line."""
    await page.add_init_script(_STRETCH_THE_WAIT)
    page, _ = await goto_with_retry(page, f"{live_server}{_PAGED_URL}")
    await _swap(page, lambda: page.click(_pager("next")), re.compile(r"[?&]page=2"))
    await page.evaluate(_TIMELINE)

    async def slowly(route):
        await asyncio.sleep((_LONG_WAIT_MS + 1_000) / 1_000)
        await route.continue_()

    await page.route("**/role-assignments/?*page=3*", slowly)
    # Sent by script, so that no click moves focus first.
    await page.evaluate(
        """() => { const next = document.querySelector('[data-pager="next"]');
                   htmx.ajax('GET', next.getAttribute('hx-get'),
                     { source: next, target: '#ra-list-region' }); }"""
    )
    await page.wait_for_timeout(_LONG_WAIT_MS + 500)
    assert await page.evaluate("window.__timeline") == []
    assert await page.evaluate(_FOCUSED) == "BODY"

    await page.wait_for_function(
        "() => window.__timeline.some(([what]) => what.startsWith('line'))", timeout=20_000
    )
    said = [what.split(" of")[0] for what, _ in await page.evaluate("window.__timeline")]
    assert said == ["settle", "focus 3", "line Showing 21–30"]


async def _overtake_a_page_turn(page, then: str) -> tuple[asyncio.Event, asyncio.Event]:
    """Press Next, then ``then``, with both answers held. Returns what releases each."""
    page_2, other = asyncio.Event(), asyncio.Event()

    async def hold(route):
        await (page_2 if re.search(r"[?&]page=2\b", route.request.url) else other).wait()
        await route.continue_()

    await page.route("**/role-assignments/?*", hold)
    for control in (_pager("next"), then):
        async with page.expect_request("**/role-assignments/?*"):
            await page.click(control)
    return page_2, other


async def _wait_for_rows(page, shown: str) -> None:
    await page.wait_for_function(
        "(shown) => document.querySelector('.pagination__info').textContent.trim() === shown",
        arg=shown,
        timeout=10_000,
    )


async def _lines_written(page) -> list[str]:
    timeline = [what for what, _ in await page.evaluate("window.__timeline")]
    return [what.split(" of")[0] for what in timeline if what.startswith("line")]


async def test_a_second_page_turn_replaces_the_first(live_server, list_sort_rows, page):
    """Next, then 3 before page 2 is in: only page 3 is shown, and only its count read."""
    page, _ = await goto_with_retry(page, f"{live_server}{_PAGED_URL}")
    await _wait_until_bound(page)
    await page.evaluate(_TIMELINE)
    page_2, page_3 = await _overtake_a_page_turn(page, _pager("3"))
    page_2.set()
    page_3.set()
    await _wait_for_rows(page, "Showing 21–30 of 30")
    await page.wait_for_function(
        "() => window.__timeline.some(([what]) => what.startsWith('line'))", timeout=10_000
    )
    assert await _lines_written(page) == ["line Showing 21–30"]


async def test_a_sort_after_a_page_turn_drops_its_count(live_server, list_sort_rows, page):
    """Next, then a sort before page 2 is in. Page 2 comes first and takes the sort button
    with it, so its count is held when the sorted rows replace it."""
    await page.add_init_script(_STRETCH_THE_WAIT)
    page, _ = await goto_with_retry(page, f"{live_server}{_PAGED_URL}")
    await _wait_until_bound(page)
    await page.evaluate(_TIMELINE)
    page_2, sorted_rows = await _overtake_a_page_turn(page, "#ra-sort-start")
    page_2.set()
    await _wait_for_rows(page, "Showing 11–20 of 30")
    sorted_rows.set()
    await _wait_for_rows(page, "Showing 1–10 of 30")
    await page.wait_for_timeout(2 * _LONG_WAIT_MS + 500)
    assert await _lines_written(page) == []


@pytest.mark.parametrize(
    ("entity", "id_name"),
    [
        ("orgs", "org_id"),
        ("people", "person_id"),
        ("roles", "role_id"),
        ("role-assignments", "assignment_id"),
        ("jurisdictions", "jurisdiction_id"),
    ],
)
async def test_archive_and_unarchive_focus_the_heading(
    live_server, seeded_ids, page, entity, id_name
):
    """Both answer HX-Location: a whole page, not boosted. The page's own requests as it
    loads (overlay slots, the kind panel) don't cancel the wait."""
    url = f"/admin/{entity}/{seeded_ids[id_name]}/"
    page, _ = await goto_with_retry(page, f"{live_server}{url}")
    await _wait_until_bound(page)
    heading = f"h1: {(await page.text_content('h1')).strip()}"
    for verb in ("archive", "unarchive"):
        await page.focus(f'[hx-post="{url}{verb}/"]')
        await _change_page(
            page, lambda: page.keyboard.press("Enter"), re.compile(rf"flash={verb}d")
        )
        assert await _focus_after_the_wait(page) == heading
        assert await page.evaluate(_RING) == "solid 2px"
        assert await page.locator("#flash-region .flash").count() == 1


async def test_key_press_ends_the_page_changes_wait(live_server, seeded_ids, page):
    await page.add_init_script(_STRETCH_THE_WAIT)
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/")
    await _go_to_people(page)
    assert await page.evaluate(_FOCUSED) == "BODY"
    await page.keyboard.press("Shift")
    assert await page.evaluate(_FOCUSED) == "h1: People"


@pytest.mark.parametrize(
    ("cached", "during_the_wait"), [(True, False), (False, False), (True, True)]
)
async def test_back_leaves_focus_alone(live_server, seeded_ids, page, cached, during_the_wait):
    """Back restores a page, from htmx's cache or from the server, and moves no focus."""
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/")
    await _go_to_people(page)
    if not during_the_wait:
        assert await _focus_after_the_wait(page) == "h1: People"
    if not cached:
        await page.evaluate("sessionStorage.removeItem('htmx-history-cache')")
    await page.evaluate(
        """() => { window.__restored = null;
                   document.addEventListener('htmx:historyRestore',
                     (e) => { window.__restored = { miss: e.detail.cacheMiss === true }; },
                     { once: true }); }"""
    )
    await page.go_back()
    await page.wait_for_function("() => window.__restored", timeout=10_000)
    await page.wait_for_timeout(_WAIT_MS + 100)  # a late focus move would have landed by now
    assert await page.evaluate("() => window.__restored.miss") is not cached
    assert await page.inner_text("h1") == "Organizations"
    assert await page.evaluate(_FOCUSED) == "BODY"


# --- The shell in a narrow window (#1071) ------------------------------------

_PHONE = {"width": 390, "height": 800}
_NARROW = {"width": 320, "height": 800}
_IN_SIDEBAR = "() => document.getElementById('admin-sidebar').contains(document.activeElement)"
# Can a hit test at the focused element's middle reach it, or is something on top?
_FOCUS_ON_TOP = """() => { const e = document.activeElement, r = e.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return !!hit && e.contains(hit); }"""


async def _tab_stops_in_sidebar(page, presses: int) -> int:
    """Tab from the skip link; how many of the next ``presses`` stops the sidebar takes."""
    await page.focus(".skip-link")
    taken = 0
    for _ in range(presses):
        await page.keyboard.press("Tab")
        taken += await page.evaluate(_IN_SIDEBAR)
    assert await page.evaluate(_IN_MAIN), "Tab never got past the shell"
    return taken


def _menu(page):
    """The main navigation as the accessibility tree has it: absent while hidden."""
    return page.get_by_role("navigation", name="Main navigation")


async def test_closed_mobile_menu_takes_no_tab(live_server, seeded_ids, page):
    """The closed menu is only off screen to the eye unless it's hidden for everyone:
    before #1071 focus vanished into it for 18 stops."""
    await page.set_viewport_size(_PHONE)
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/")
    assert await _tab_stops_in_sidebar(page, 10) == 0
    assert await _menu(page).count() == 0


async def test_desktop_sidebar_takes_tab(live_server, seeded_ids, page):
    page, _ = await goto_with_retry(page, f"{live_server}/admin/orgs/")
    links = await page.locator("#admin-sidebar a").count()
    assert links >= 18
    assert await _tab_stops_in_sidebar(page, links + 8) == links
    assert await _menu(page).count() == 1


@pytest.mark.parametrize("motion", ["no-preference", "reduce"])
async def test_mobile_menu_opens_on_its_first_link(live_server, seeded_ids, page, motion):
    """Opened on the page with the tallest top bar, the menu starts below the bar.
    With reduced motion a transition on ``visibility`` would refuse the focus."""
    await page.emulate_media(reduced_motion=motion)
    await page.set_viewport_size(_NARROW)
    url = f"{live_server}/admin/role-assignments/{seeded_ids['assignment_id']}/"
    page, _ = await goto_with_retry(page, url)
    await page.focus("#nav-toggle")
    await page.keyboard.press("Enter")
    toggle = page.locator("#nav-toggle")
    assert await toggle.get_attribute("aria-expanded") == "true"
    first = page.locator("#admin-sidebar a").first
    assert await first.evaluate("(a) => a === document.activeElement")
    await page.wait_for_timeout(400)  # the slide is 220 ms
    assert await page.evaluate(_FOCUS_ON_TOP), "the menu's first link is under the top bar"
    assert await _menu(page).count() == 1

    await page.keyboard.press("Escape")
    assert await toggle.get_attribute("aria-expanded") == "false"
    assert await page.evaluate(_FOCUSED) == "nav-toggle"
    await page.wait_for_timeout(400)
    await page.keyboard.press("Tab")
    assert not await page.evaluate(_IN_SIDEBAR)
    assert await _menu(page).count() == 0


# Each control's box against the window: a fixed bar that overflows can't be scrolled to.
_OFF_SCREEN = """(sel) => [...document.querySelectorAll(sel)].filter((e) => {
    const r = e.getBoundingClientRect();
    return r.width && (r.left < -0.5 || r.right > document.documentElement.clientWidth + 0.5);
  }).map((e) => e.textContent.trim())"""


async def test_pager_fits_a_narrow_window(live_server, list_sort_rows, page):
    """The seeded lists have one page, so the sweep never sees a pager's links."""
    await page.set_viewport_size(_NARROW)
    page, _ = await goto_with_retry(page, f"{live_server}{_LIST_SORT_URL}")
    assert await page.locator(".pagination .btn").count() >= 4
    assert await page.evaluate(_OFF_SCREEN, ".pagination > *") == []
    main = "() => { const m = document.getElementById('main-content');"
    assert await page.evaluate(main + " return m.scrollWidth - m.clientWidth; }") <= 0


async def test_merge_bar_fits_a_narrow_window(live_server, seeded_ids, page):
    await page.set_viewport_size(_NARROW)
    page = await _select_people_to_merge(page, live_server, seeded_ids)
    assert await page.locator("#people-merge-bar .btn:visible").count() == 2
    assert await page.evaluate(_OFF_SCREEN, "#people-merge-bar > *") == []
