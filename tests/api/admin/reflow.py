"""The WCAG 1.4.10 check the browser-test files share (#1071, #1077).

Nothing here imports Playwright, as in ``browser.py``: ``page`` is duck-typed.
"""

# What sticks out sideways. `main` scrolls by itself, so the document can read 320
# while main is wider. An open dialog is out of both: it's `position: fixed` and
# `.modal` scrolls inside itself. A table cell narrower than its text prints over
# the next one.
_REFLOW_JS = """
() => {
  const doc = document.documentElement, main = document.getElementById('main-content');
  const edge = main.getBoundingClientRect().left + main.clientWidth;
  const label = (e) => e.outerHTML.slice(0, 110);
  const wide = [...main.querySelectorAll('*')].filter((e) =>
    !e.parentElement.closest('.table-wrapper, .visually-hidden, .sr-only')
    && e.getBoundingClientRect().right > edge + 0.5);
  const cut = [...main.querySelectorAll('td, th')].filter((c) => c.scrollWidth > c.clientWidth + 1);
  const dialogs = [...document.querySelectorAll('[aria-modal="true"]')]
    .map((d) => (d.matches('.modal') ? d : d.querySelector('.modal')))
    .filter((m) => m.scrollWidth > m.clientWidth
      || m.getBoundingClientRect().right > doc.clientWidth + 0.5);
  return { doc: doc.scrollWidth, tall: doc.scrollHeight,
           main: main.scrollWidth, room: main.clientWidth,
           wide: wide.slice(0, 6).map(label), cut: cut.slice(0, 6).map(label),
           dialogs: dialogs.map((m) => `${m.scrollWidth} px in ${m.clientWidth}: ${label(m)}`) };
}
"""


async def assert_reflows(page, context: str) -> None:
    """Nothing but a wrapped data table scrolls sideways, and no cell's text is cut."""
    got = await page.evaluate(_REFLOW_JS)
    width = page.viewport_size["width"]
    assert got["doc"] <= width, f"{context}: the document is {got['doc']} px wide\n{got}"
    if page.viewport_size["height"] > 480:  # `main` scrolls down, not the document
        assert got["tall"] <= page.viewport_size["height"], f"{context}: scrolls twice\n{got}"
    assert got["main"] <= got["room"], f"{context}: #main-content scrolls sideways\n{got}"
    assert not got["cut"], f"{context}: a table cell is narrower than its text\n{got}"
    assert not got["dialogs"], f"{context}: the open dialog scrolls sideways\n{got}"
