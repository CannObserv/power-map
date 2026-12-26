"""Shared axe-core plumbing for the browser test tier (GH #438).

The vendored asset + its SHA pin, the in-page ``axe.run`` snippet, the violation
formatter and the inject-once-then-run-and-assert helper used to be duplicated
verbatim in ``test_a11y_browser.py`` (#300) and
``test_a11y_browser_interactions.py`` (#367) — the duplication was forced by a
parallel-batch read-only constraint (#433 Batch B) that no longer applies.

Deliberately **not** merged into ``a11y.py``: that module is lxml-based and is
imported by the fast non-browser tier, which must never pull in browser
plumbing. And, mirroring ``conftest.py``'s lazy-import discipline, nothing here
imports Playwright at module scope — the ``page`` argument is duck-typed, so
this module stays importable (and unit-testable) without the browser extra.

Crash-resilient navigation lives in ``browser.py`` — separate on purpose, so a
non-a11y browser test can navigate without importing the axe SHA verification.
"""

import hashlib
from pathlib import Path

from src.core.logging import get_logger

logger = get_logger(__name__)

# SHA-pinned vendored axe-core (see tests/vendor/README.md). Verified at import
# so a corrupted or silently-swapped copy fails loudly, not with garbage results.
# This is the single pin for the whole browser tier (#438).
AXE_PATH = Path(__file__).parents[2] / "vendor" / "axe-core-4.14.1.min.js"
AXE_SHA256 = "29348999450cdf2849a8e70b7912fc2da85a849da39c0d0d5394f51d4a9ed95c"
AXE_SOURCE = AXE_PATH.read_text(encoding="utf-8")
if hashlib.sha256(AXE_SOURCE.encode("utf-8")).hexdigest() != AXE_SHA256:
    raise RuntimeError(
        f"{AXE_PATH.name} SHA-256 mismatch — vendored axe-core is corrupt or was swapped;"
        " re-download the pinned version (see tests/vendor/README.md)"
    )

# What axe runs: the tags for the contract's target, WCAG 2.2 AA
# (docs/ACCESSIBILITY.md), plus the best-practice rules (#1058). An untagged run
# leaves target-size (2.5.8) off: only its wcag22aa tag turns it on.
# tests/test_a11y_contract.py holds the list to the contract.
AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]

# Both themes, as dark-mode.js sets them. Before #1058 only light was swept, and
# white text on the dark theme's buttons stood at 2.9:1.
THEMES = ("light", "dark")

# Held while axe reads the page, so it scores the settled look. A theme switch
# starts color transitions, and .htmx-request dims a region while its request is
# in flight: axe would report either blend as a contrast failure.
STEADY_CSS = """
*, *::before, *::after { transition: none !important; animation: none !important; }
.htmx-request, .htmx-request * { opacity: 1 !important; }
"""

SET_THEME_JS = """
(theme) => {
  const root = document.documentElement, before = root.className;
  root.classList.remove('light', 'dark');
  root.classList.add(theme);
  return before;
}
"""

# In-page axe run. Restrict to violations; return only the fields the failure
# message needs (rule id, impact, help URL, and a css selector per node).
AXE_RUN_JS = """
async ({ tags, skip }) => {
  const r = await axe.run(document, {
    runOnly: { type: 'tag', values: tags }, resultTypes: ['violations'],
    rules: Object.fromEntries(skip.map((id) => [id, { enabled: false }])),
  });
  return r.violations.map(v => ({
    id: v.id,
    impact: v.impact,
    help: v.help,
    helpUrl: v.helpUrl,
    nodes: v.nodes.map(n => n.target.join(' ')),
  }));
}
"""


def format_violations(context: str, violations: list[dict]) -> str:
    """Render axe violations as a failure message.

    ``context`` identifies what was swept — the full-page sweep passes the URL,
    the interaction tier the state name — so one format serves both callers.
    """
    lines = [f"{context}: {len(violations)} axe-core violation(s):"]
    for v in violations:
        lines.append(f"  [{v['impact']}] {v['id']} — {v['help']} ({v['helpUrl']})")
        for target in v["nodes"][:5]:
            lines.append(f"      at: {target}")
        if len(v["nodes"]) > 5:
            lines.append(f"      … +{len(v['nodes']) - 5} more node(s)")
    return "\n".join(lines)


async def axe_check(page, context: str, *, skip: tuple[str, ...] = ()) -> None:
    """Run axe on the page's current DOM in each theme and assert zero violations.

    Injects the vendored axe-core once per document — portal swaps and HTMX row
    swaps keep the same document, so repeated checks after further interaction
    reuse the already-injected copy. ``skip`` names rules to leave out: a known
    gap with its own issue, never a way past a new failure.
    """
    if not await page.evaluate("() => !!window.axe"):
        await page.add_script_tag(content=AXE_SOURCE)
    steady = await page.add_style_tag(content=STEADY_CSS)
    failures = []
    for theme in THEMES:
        before = await page.evaluate(SET_THEME_JS, theme)
        violations = await page.evaluate(AXE_RUN_JS, {"tags": AXE_TAGS, "skip": list(skip)})
        await page.evaluate("(c) => { document.documentElement.className = c; }", before)
        if violations:
            failures.append(format_violations(f"{context} [{theme}]", violations))
    await steady.evaluate("(el) => el.remove()")
    assert not failures, "\n".join(failures)
