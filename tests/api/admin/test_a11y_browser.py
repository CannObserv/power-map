"""Real-browser axe-core a11y sweep over every full-page admin route (GH #300).

The browser tier that the render-based lxml sweep (#246, ``test_a11y_render``)
can't reach: axe-core's full ruleset — colour contrast, ARIA role validity,
landmark structure, focus order — needs a real browser DOM, not resolved HTML.

Scope (v1): **full pages only.** Each admin GET route is navigated in headless
Chromium; HTMX fragments and routes that redirect (HTMX-only partials served
without an ``HX-Request`` header) are skipped — they render standalone in the
lxml tier but are not meaningful documents in a browser. axe-after-interaction
(open edit rows, modals) and real-browser flow smoke are deliberate follow-ups.

``test_admin_full_page_reflows`` (#1071) opens the same pages at 320 CSS px, the
width of a 1280 px window at 400% zoom, and holds each to WCAG 1.4.10: neither the
document nor ``#main-content``, which scrolls by itself, is wider than the window.
A data table may scroll inside its own ``.table-wrapper``.

Reuses the single route enumeration + seed dataset from ``admin_routes`` (#300
step 0) so this tier and the lxml tier never drift.

**Isolation.** The BEGIN/ROLLBACK client (#288) can't cross the uvicorn process
boundary, and the design's ideal — a disposable ``CREATE DATABASE`` per session
— is unavailable: the managed-Postgres test role has no ``CREATEDB`` privilege.
So v1 uses the same truncate-and-seed pattern ``db_pool`` already applies to the
dedicated test DB at session start: reset data tables, seed once (committed so
the out-of-process server sees it), sweep, reset again on teardown. Safe because
the tier is marker-gated (``-m browser``) and runs in isolation — never
alongside the integration suite. A dbname guard refuses anything but the test DB.

The session fixtures this tier runs on — ``browser_db``, ``seeded_ids``,
``live_server``, ``browser``, ``page`` — live in ``conftest.py`` (#426), shared
with the sibling browser-test files (#367/#368). The axe-core plumbing —
SHA-pinned asset, run snippet, violation formatter, ``axe_check`` — lives in
``axe.py`` (#438), shared with the interaction tier, along with the
crash-resilient ``goto_with_retry`` every navigation here goes through (#436).

Run (never in pre-commit; one-time browser install required)::

    uv sync --group browser && uv run --group browser playwright install chromium
    uv run --env-file /etc/power-map/.env --env-file .env pytest \\
        tests/api/admin/test_a11y_browser.py -m browser
"""

from collections import Counter

import pytest

from tests.api.admin.a11y import is_full_document
from tests.api.admin.admin_routes import (
    ADMIN_GET_PATHS,
    EXTRA_HEADERS,
    QUERY_PARAMS,
    param_values,
)
from tests.api.admin.axe import axe_check
from tests.api.admin.browser import goto_with_retry

# Skip the whole module cleanly when the browser extra isn't installed (default
# `uv run` syncs only the `dev` group, so Playwright is absent there). The
# `browser` fixture (conftest.py) re-guards for any sibling module that forgets.
pytest.importorskip(
    "playwright.async_api",
    reason="install the browser group: uv sync --group browser && playwright install chromium",
)

pytestmark = [pytest.mark.browser]

# Routes that only render a partial for an HX-Request and otherwise 400 / 303 —
# HTMX-only, never standalone browser pages, so skipped. Every *other* route must
# render a real 200 (full page or a 200 fragment); an unexpected redirect/non-200
# there is a failure, not a silent skip (CR #2).
_HTMX_ONLY_PATHS = frozenset(EXTRA_HEADERS)

# Vacuous-pass guard (CR #1): if a global break (auth, base template) made every
# route redirect/error/skip, the sweep would pass with zero axe runs. Count the
# pages axe actually ran on and, when the *whole* parametrized set executed,
# assert the count clears the floor: the count measured on 2026-12-24 (#1058), so
# losing one page fails. Removing a page on purpose lowers it in the same commit.
# Mirrors the lxml tier's `_MIN_TOTAL_CONTROLS` guard. A filtered `-k` subset can't reach
# the full-set count, so the check no-ops there instead of false-failing.
#
# xdist caveat (same as test_a11y_render.py): these are process-global counters.
# Under `pytest-xdist` (not used yet) each worker runs only a shard, so `_cases_run`
# never reaches len(ADMIN_GET_PATHS) on any worker and the floor silently no-ops.
# Before enabling xdist, move the aggregate to a cross-worker mechanism (e.g. a
# `pytest_sessionfinish` hook) or the backstop disappears without warning.
_MIN_FULL_PAGES_SWEPT = 37
_pages_swept: Counter[str] = Counter()
_cases_run: Counter[str] = Counter()


@pytest.fixture(scope="module", autouse=True)
def _assert_pages_swept_floor():
    """After the module runs, assert each sweep reached a floor of full pages —
    but only when its whole parametrized set executed (a filtered subset can't
    reach it and would false-fail). Catches a vacuous pass where a global break
    makes every route skip/fail out of the sweep (CR #1)."""
    yield
    for sweep, cases in _cases_run.items():
        if cases == len(ADMIN_GET_PATHS):
            assert _pages_swept[sweep] >= _MIN_FULL_PAGES_SWEPT, (
                f"the {sweep} sweep checked only {_pages_swept[sweep]} full pages across"
                f" {cases} routes (floor {_MIN_FULL_PAGES_SWEPT}) — pages may have silently"
                " stopped rendering as full documents (auth/base-template break?)"
            )


async def _open_full_page(sweep, path, live_server, seeded_ids, page):
    """Navigate to one admin GET route and count it for ``sweep``; returns (page, url).

    HTMX-only routes and 200 fragments are skipped, but an *unexpected*
    redirect/non-200 on any other route fails (CR #2)."""
    _cases_run[sweep] += 1
    if path in _HTMX_ONLY_PATHS:
        pytest.skip(f"{path} is HTMX-only (needs HX-Request) — not a standalone browser page")

    url = live_server + path.format_map(param_values(path, seeded_ids)) + QUERY_PARAMS.get(path, "")
    # Renderer crashes (#436) are retried on a fresh page — hence the rebind.
    page, resp = await goto_with_retry(page, url)
    assert resp is not None, f"no response for {url}"

    # Every non-HTMX-only route must render a real page. A silent redirect or
    # error here (e.g. auth broke → 307 to login) must fail, not skip, so it
    # can't drop out of coverage unnoticed.
    assert resp.request.redirected_from is None, (
        f"{path} unexpectedly redirected to {resp.url} — a full-page admin route must not redirect"
    )
    assert resp.status == 200, f"{url} -> {resp.status}: {(await resp.text())[:300]}"

    if not is_full_document(await resp.text()):
        pytest.skip(f"{path} renders an HTMX fragment — out of full-page axe scope")

    _pages_swept[sweep] += 1
    return page, url


@pytest.mark.parametrize("path", ADMIN_GET_PATHS)
async def test_admin_full_page_axe_clean(path, live_server, seeded_ids, page):
    """Run axe-core on every admin GET route that is a real full page."""
    page, url = await _open_full_page("axe", path, live_server, seeded_ids, page)
    await axe_check(page, url)


# --- Reflow at 320 CSS px (WCAG 1.4.10, #1071) -------------------------------

_NARROW = {"width": 320, "height": 800}
# 400% zoom of a 1280 x 1024 window: the size 1.4.10 is written for.
_ZOOMED = {"width": 320, "height": 256}

# What sticks out sideways. `main` scrolls by itself, so the document can read 320
# while main is wider. A table cell narrower than its text prints over the next one.
_REFLOW_JS = """
() => {
  const doc = document.documentElement, main = document.getElementById('main-content');
  const edge = main.getBoundingClientRect().left + main.clientWidth;
  const label = (e) => e.outerHTML.slice(0, 110);
  const wide = [...main.querySelectorAll('*')].filter((e) =>
    !e.parentElement.closest('.table-wrapper, .visually-hidden, .sr-only')
    && e.getBoundingClientRect().right > edge + 0.5);
  const cut = [...main.querySelectorAll('td, th')].filter((c) => c.scrollWidth > c.clientWidth + 1);
  return { doc: doc.scrollWidth, tall: doc.scrollHeight,
           main: main.scrollWidth, room: main.clientWidth,
           wide: wide.slice(0, 6).map(label), cut: cut.slice(0, 6).map(label) };
}
"""


async def _assert_reflows(page, context: str) -> None:
    """Nothing but a wrapped data table scrolls sideways, and no cell's text is cut."""
    got = await page.evaluate(_REFLOW_JS)
    width = page.viewport_size["width"]
    assert got["doc"] <= width, f"{context}: the document is {got['doc']} px wide\n{got}"
    if page.viewport_size["height"] > 480:  # `main` scrolls down, not the document
        assert got["tall"] <= page.viewport_size["height"], f"{context}: scrolls twice\n{got}"
    assert got["main"] <= got["room"], f"{context}: #main-content scrolls sideways\n{got}"
    assert not got["cut"], f"{context}: a table cell is narrower than its text\n{got}"


@pytest.mark.parametrize("path", ADMIN_GET_PATHS)
async def test_admin_full_page_reflows(path, live_server, seeded_ids, page):
    """At 320 px each full page fits the window, and axe (target size) still passes."""
    await page.set_viewport_size(_NARROW)
    page, url = await _open_full_page("reflow", path, live_server, seeded_ids, page)
    await page.wait_for_load_state("networkidle")  # self-loading panels add rows
    await _assert_reflows(page, url)
    # Skipped: a table with no control in it scrolls from the keyboard in Chromium and
    # Firefox, which focus a scroll container themselves, but not in Safari. That needs
    # a script: #1088.
    await axe_check(page, f"{url} at 320 px", skip=("scrollable-region-focusable",))


_LONG_VALUE_PATHS = (
    "/admin/role-assignments/{ra_id}/",
    "/admin/imports/{batch_id}/",
    "/admin/activity/requests/{log_id}/",
)
# The seed's values are short; production has URLs, file names and long emails.
_LONG_VALUES_JS = """
() => {
  const spots = 'h1, #breadcrumb-current, .admin-topbar__user > span, .detail-grid dd, td code';
  const hit = [...document.querySelectorAll(spots)].filter((e) => !e.children.length);
  for (const e of hit) e.textContent = 'x'.repeat(70);
  return hit.length;
}
"""


@pytest.mark.parametrize("path", _LONG_VALUE_PATHS)
async def test_long_values_reflow(path, live_server, seeded_ids, page):
    """A value with no break point wraps instead of widening the page."""
    await page.set_viewport_size(_NARROW)
    url = live_server + path.format_map(param_values(path, seeded_ids))
    page, _ = await goto_with_retry(page, url)
    await page.wait_for_load_state("networkidle")
    assert await page.evaluate(_LONG_VALUES_JS) >= 3
    await _assert_reflows(page, url)


_ROW_FORM_PATHS = (
    "/admin/people/{person_id}/",
    "/admin/orgs/{org_id}/",
    "/admin/jurisdictions/{jurisdiction_id}/",
)
_ROW_FORM_BUTTONS = (
    "#main-content button[hx-get*='/events/'], #main-content button[hx-get*='/addresses/']"
)


@pytest.mark.parametrize("path", _ROW_FORM_PATHS)
async def test_an_open_row_form_reflows(path, live_server, seeded_ids, page):
    """An event or address form open in its table scrolls inside the table's wrapper.

    Its visually hidden text is absolutely positioned, so a wrapper that isn't
    positioned doesn't clip it: it widened the page, and lengthened the document
    under `main`'s own scrolling at every width."""
    await page.set_viewport_size(_NARROW)
    url = live_server + path.format_map(param_values(path, seeded_ids))
    page, _ = await goto_with_retry(page, url)
    await page.wait_for_load_state("networkidle")
    forms = await page.locator(_ROW_FORM_BUTTONS).evaluate_all(
        "(all) => all.map((b) => b.getAttribute('hx-get'))"
    )
    assert any(f.endswith("/new-row/") for f in forms), forms
    for form in forms:
        page, _ = await goto_with_retry(page, url)
        await page.wait_for_load_state("networkidle")
        async with page.expect_response(lambda r, form=form: r.url.endswith(form)):
            await page.locator(f"button[hx-get='{form}']").click()
        await page.locator("#main-content .table-wrapper td[colspan] form").first.wait_for()
        await _assert_reflows(page, form)


async def test_a_row_a_script_restyled_still_wraps(live_server, seeded_ids, page):
    """Setting any inline style makes the browser rewrite the attribute as
    `display: flex`, with a space, and the narrow CSS has to match that as well."""
    await page.set_viewport_size(_NARROW)
    path = "/admin/orgs/{org_id}/"
    page, _ = await goto_with_retry(
        page, live_server + path.format_map(param_values(path, seeded_ids))
    )
    got = await page.evaluate(
        """() => {
          const row = [...document.querySelectorAll('#main-content [style*="display:flex"]')]
            .find((e) => !e.closest('.table-wrapper') && !e.style.flexWrap);
          row.style.display = 'none';
          row.style.display = 'flex';
          return [row.getAttribute('style'), getComputedStyle(row).flexWrap];
        }"""
    )
    assert "display: flex" in got[0], got
    assert got[1] == "wrap", got


async def test_a_zoomed_window_is_not_all_top_bar(live_server, seeded_ids, page):
    """At 400% zoom the window is short too: a pinned bar would leave no room for the
    page, so it scrolls away with it."""
    await page.set_viewport_size(_ZOOMED)
    path = "/admin/role-assignments/{ra_id}/"
    url = live_server + path.format_map(param_values(path, seeded_ids))
    page, _ = await goto_with_retry(page, url)
    await page.wait_for_load_state("networkidle")
    await _assert_reflows(page, url)
    await page.locator(".admin-footer").scroll_into_view_if_needed()
    bar = await page.evaluate(
        "() => document.querySelector('.admin-topbar').getBoundingClientRect().bottom"
    )
    assert bar <= 0, f"the top bar still covers {bar} px of a 256 px window"
