"""Assert admin.css uses co-purple brand tokens and correct focus glow."""

# Relative paths resolve from repo/worktree root — pytest must be invoked
# from the worktree root (e.g. `cd .worktrees/19-style-guide && uv run pytest`).
import re
from pathlib import Path

import pytest

CSS = Path("src/static/admin/admin.css").read_text()

_TEMPLATE_DIR = Path("src/templates")
# Unicode ranges covering common emoji blocks
_EMOJI_RE = re.compile(
    "[\U0001f300-\U0001faff"  # Misc symbols and pictographs
    "\U00002600-\U000027bf"  # Misc symbols
    "\U0001f900-\U0001f9ff]"  # Supplemental symbols
)


def test_brand_token_is_co_purple():
    assert "--color-brand: #6d4488" in CSS


def test_brand_hover_token_is_co_purple_700():
    assert "--color-brand-hover: #5a3870" in CSS


def test_border_focus_token_is_co_purple():
    assert "--color-border-focus: #6d4488" in CSS


def test_brand_subtle_token_exists():
    assert "--color-brand-subtle: #f5f0f8" in CSS


def test_brand_subtle_border_token_exists():
    assert "--color-brand-subtle-border: #ebe1f1" in CSS


def test_co_green_token_exists():
    assert re.search(r"--color-green:\s+#8cbe69", CSS)


def test_focus_glow_token_exists():
    assert "--color-brand-glow:" in CSS


def test_no_hardcoded_blue_shadow():
    assert "rgba(37,99,235" not in CSS


def test_dark_mode_class_override_exists():
    assert "html.dark" in CSS


def test_light_mode_class_override_exists():
    assert "html.light" in CSS


def test_dark_class_covers_badge_colors():
    assert "html.dark .badge--active" in CSS
    assert "html.dark .badge--inactive" in CSS
    assert "html.dark .badge--archived" in CSS
    assert "html.dark .alert--notice" in CSS
    assert "html.dark .flash--success" in CSS


def test_light_class_covers_badge_colors():
    assert "html.light .badge--active" in CSS
    assert "html.light .badge--inactive" in CSS
    assert "html.light .badge--archived" in CSS
    assert "html.light .alert--notice" in CSS
    assert "html.light .flash--success" in CSS


def _badge_blocks() -> tuple[str, str]:
    """(base block, @media-dark fallback block) for badge rules.

    Anchors on the base `.badge {` rule, then the *next* `@media
    (prefers-color-scheme: dark)` — the badge fallback, not the earlier `:root`
    token @media block. Bounds the @media slice by the following `@media` so it
    stays correct as rules are inserted."""
    base_start = CSS.index(".badge {")
    media_start = CSS.index("@media (prefers-color-scheme: dark)", base_start)
    next_media = CSS.find("@media", media_start + 10)
    if next_media == -1:  # badge @media is the last one in the file
        next_media = len(CSS)
    return CSS[base_start:media_start], CSS[media_start:next_media]


def test_media_query_dark_covers_badges():
    """No-JS @media fallback must also cover badge colors."""
    assert "prefers-color-scheme: dark" in CSS
    _, media_block = _badge_blocks()
    assert ".badge--active" in media_block
    assert ".badge--inactive" in media_block
    assert ".badge--archived" in media_block


def test_neutral_badge_has_light_dark_parity():
    """#248: badge--neutral (non-US country badge) needs the same four-block
    coverage as every other badge — base, @media dark, html.dark, html.light —
    else it falls back to bare `.badge` (no bg/fg) and renders inconsistently."""
    assert "html.dark .badge--neutral" in CSS
    assert "html.light .badge--neutral" in CSS
    base_block, media_block = _badge_blocks()
    assert ".badge--neutral" in base_block  # base rule
    assert ".badge--neutral" in media_block  # @media dark fallback


def test_neutral_inactive_badges_meet_text_contrast():
    """#248 CR: neutral/inactive badge text must avoid the low-contrast
    --color-inactive token. Light bg (#f1f5f9) pairs with a darker AA hex
    (#556070, ~5.8:1); dark bg (#1e293b) pairs with --color-text-muted (~5.7:1)."""
    badge_lines = [
        ln for ln in CSS.splitlines() if ".badge--inactive" in ln or ".badge--neutral" in ln
    ]
    assert badge_lines, "no badge--inactive/neutral rules found"
    assert not any("--color-inactive" in ln for ln in badge_lines)
    for ln in badge_lines:
        if "#f1f5f9" in ln:  # light bg
            assert "#556070" in ln, ln
        elif "#1e293b" in ln:  # dark bg
            assert "--color-text-muted" in ln, ln


def _template_badge_variants() -> set[str]:
    """Every `badge--X` modifier class referenced in admin templates."""
    variants: set[str] = set()
    for tmpl in _TEMPLATE_DIR.rglob("*.html"):
        variants.update(re.findall(r"badge--([a-z-]+)", tmpl.read_text()))
    return variants


def test_every_template_badge_variant_is_defined_in_css():
    """Every `badge--X` used in a template must have a CSS rule. A referenced-but-
    undefined variant falls back to bare `.badge` (no bg/fg) — the #248 bug class."""
    undefined = sorted(
        v for v in _template_badge_variants() if not re.search(rf"\.badge--{v}\b", CSS)
    )
    assert not undefined, f"badge--X used in templates but undefined in admin.css: {undefined}"


_JS_PATH = Path("src/static/admin/dark-mode.js")
JS = _JS_PATH.read_text() if _JS_PATH.exists() else ""


def test_dark_mode_js_exists():
    assert _JS_PATH.exists()


def test_dark_mode_js_uses_pm_color_scheme_key():
    assert "pm-color-scheme" in JS


def test_dark_mode_js_toggles_dark_class():
    assert "classList" in JS
    assert "'dark'" in JS or '"dark"' in JS


def test_btn_disabled_has_opacity():
    assert ".btn:disabled" in CSS
    assert "opacity: 0.4" in CSS


def test_no_bare_emojis_in_templates():
    """All emojis must be wrapped in <span aria-hidden="true">."""
    violations = []
    for tmpl in _TEMPLATE_DIR.rglob("*.html"):
        text = tmpl.read_text()
        for lineno, line in enumerate(text.splitlines(), 1):
            # Skip lines that already have aria-hidden wrapping
            if 'aria-hidden="true"' in line:
                continue
            if _EMOJI_RE.search(line):
                violations.append(f"{tmpl}:{lineno}: {line.strip()[:80]}")
    msg = 'Bare emojis found (wrap in <span aria-hidden="true">):\n' + "\n".join(violations)
    assert not violations, msg


# --- Token contrast, every theme (#1058) --------------------------------------

_TOKEN_RE = re.compile(r"(--color-[\w-]+):\s*(#[0-9a-fA-F]{6})\b")

# (foreground, background, minimum): 4.5 for text (1.4.3), 3 for a focus ring, a field's
# border or a toggle's track (1.4.11). axe sees these only on states it reaches; this holds
# the pairs. A toggle's thumb is held by two of them: border-field on surface-1 when off,
# on-accent on brand when on (#1094). A typeahead's active option is border-focus on
# surface-0, beside neighbours on surface-1 (#1097).
_CONTRAST_PAIRS = [
    ("--color-text", "--color-surface-0", 4.5),
    ("--color-text", "--color-surface-1", 4.5),
    ("--color-text", "--color-surface-alt", 4.5),
    ("--color-text-muted", "--color-surface-0", 4.5),
    ("--color-text-muted", "--color-surface-1", 4.5),
    ("--color-text-muted", "--color-surface-alt", 4.5),
    ("--color-brand", "--color-surface-0", 4.5),
    ("--color-brand", "--color-surface-1", 4.5),
    ("--color-brand", "--color-brand-subtle", 4.5),
    ("--color-brand-hover", "--color-brand-subtle-border", 4.5),
    ("--color-on-accent", "--color-brand", 4.5),
    ("--color-on-accent", "--color-brand-hover", 4.5),
    ("--color-on-accent", "--color-danger", 4.5),
    ("--color-danger", "--color-surface-1", 4.5),
    ("--color-sidebar-text", "--color-sidebar-bg", 4.5),
    ("--color-sidebar-text-active", "--color-sidebar-bg", 4.5),
    ("--color-border-focus", "--color-surface-0", 3.0),
    ("--color-border-focus", "--color-surface-1", 3.0),
    ("--color-border-focus", "--color-surface-alt", 3.0),
    ("--color-border-field", "--color-surface-0", 3.0),
    ("--color-border-field", "--color-surface-1", 3.0),
    ("--color-border-field", "--color-surface-alt", 3.0),
    ("--color-brand", "--color-surface-alt", 3.0),
]


_MEDIA_DARK = "@media (prefers-color-scheme: dark) {\n  :root {"


def _block_after(marker: str) -> str:
    """The first block after ``marker``, as written."""
    start = CSS.index("{", CSS.index(marker) + len(marker) - 1)
    return CSS[start : CSS.index("}", start)]


def _tokens_after(marker: str) -> dict[str, str]:
    """The color tokens declared in the first block after ``marker``."""
    return dict(_TOKEN_RE.findall(_block_after(marker)))


_LIGHT = _tokens_after(":root {")
_THEMES = {
    "root": _LIGHT,
    "media-dark": _LIGHT | _tokens_after(_MEDIA_DARK),
    "html.dark": _LIGHT | _tokens_after("\nhtml.dark {"),
    "html.light": _LIGHT | _tokens_after("\nhtml.light {"),
}


def _luminance(hex_color: str) -> float:
    channels = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(a: str, b: str) -> float:
    lighter, darker = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


@pytest.mark.parametrize("theme", _THEMES)
def test_token_pairs_meet_contrast(theme):
    """WCAG 1.4.3 / 1.4.11: every pair the design uses, in every theme block."""
    tokens = _THEMES[theme]
    failures = [
        f"{fg} on {bg}: {_contrast(tokens[fg], tokens[bg]):.2f}, needs {minimum}"
        for fg, bg, minimum in _CONTRAST_PAIRS
        if _contrast(tokens[fg], tokens[bg]) < minimum
    ]
    assert not failures, f"{theme}:\n  " + "\n  ".join(failures)


def test_theme_blocks_agree():
    """The @media fallback and the explicit classes declare the same colors."""
    assert _THEMES["media-dark"] == _THEMES["html.dark"]
    assert _THEMES["root"] == _THEMES["html.light"]
    # _THEMES fills a gap from :root, but a page doesn't: a token html.light leaves
    # out takes its dark value when the OS is dark.
    media, dark, light = (
        set(re.findall(r"(--color-[\w-]+):", _block_after(marker)))
        for marker in (_MEDIA_DARK, "\nhtml.dark {", "\nhtml.light {")
    )
    assert media == dark == light


def test_accent_fills_take_the_on_accent_token():
    """White on the dark theme's lighter brand and danger fills was 2.9:1 (#1058)."""
    for selector in (".skip-link", ".btn--primary", ".btn--primary:hover", ".btn--danger"):
        rule = re.search(rf"^{re.escape(selector)} \{{([^}}]*)\}}", CSS, re.MULTILINE)
        assert rule, f"no {selector} rule"
        assert re.search(r"(?<!-)color: var\(--color-on-accent\)", rule.group(1)), selector


def test_no_text_uses_the_inactive_token():
    """--color-inactive is 2.6:1 on a white card; muted text stops at --color-text-muted."""
    assert not re.findall(r"(?<!-)color:\s*var\(--color-inactive\)", CSS)


def test_links_in_alerts_take_the_alert_text_color():
    """The brand color on the dark notice was 3.91:1 (#1074). Each alert's own text
    color is held on its background in both themes, so a link inherits it."""
    assert re.search(r"^\.alert a:not\(\.btn\) \{ color: inherit; \}", CSS, re.MULTILINE)
    rules = re.findall(r"\.alert--(\w+)\s*\{ background: (#\w{6}); color: (#\w{6});", CSS)
    assert len(rules) >= 16, f"found {len(rules)}: four levels in four theme blocks"
    low = [
        f"{level}: {_contrast(fg, bg):.2f}" for level, bg, fg in rules if _contrast(fg, bg) < 4.5
    ]
    assert not low


# --- Field borders and focus rings (#1072) ------------------------------------

_FIELD_RULES = (
    ".form-group input, .form-group select, .form-group textarea",
    ".filter-card__search",
    ".filter-card__field select, .filter-card__field input[type=search]",
)
_HOUSE_RING = "outline: 2px solid var(--color-border-focus);"


def _rule(selector: str) -> str:
    """The declarations of the one rule in admin.css with exactly this selector."""
    bodies = re.findall(rf"^{re.escape(selector)} \{{([^}}]*)\}}", CSS, re.MULTILINE)
    assert len(bodies) == 1, f"{len(bodies)} rules for {selector!r}"
    return bodies[0]


@pytest.mark.parametrize("selector", _FIELD_RULES)
def test_fields_take_the_field_border(selector):
    """The border is all that shows where an empty field is: 1.23:1 on --color-border (1.4.11)."""
    assert "border: 1px solid var(--color-border-field);" in _rule(selector)


@pytest.mark.parametrize(
    "selector",
    [
        *(", ".join(f"{s}:focus-visible" for s in rule.split(", ")) for rule in _FIELD_RULES),
        ".typeahead-clear:focus-visible",
        ".toggle input[type=checkbox]:focus-visible + .toggle__track",
        ".typeahead-results li.is-active",
    ],
)
def test_focus_is_the_house_outline(selector):
    """An outline, because forced-colors mode draws no box-shadow (2.4.7)."""
    assert _HOUSE_RING in _rule(selector)


def test_active_option_ring_is_inset():
    """The list clips what overflows it, so an outside ring is cut off (#1097)."""
    assert "outline-offset: -2px;" in _rule(".typeahead-results li.is-active")


def test_every_outline_is_the_house_ring():
    """`outline: none` left fields with a box-shadow, which forced colors drops (2.4.7).

    Any other value fails too, because `0 none` and `transparent` also hide the ring."""
    rules = re.sub(r"/\*.*?\*/", "", CSS, flags=re.DOTALL)
    declared = re.findall(r"(?<![\w-])(outline[\w-]*)\s*:\s*([^;}]*)", rules)
    rings = [(prop, value.strip()) for prop, value in declared if prop != "outline-offset"]
    assert rings
    assert set(rings) == {("outline", "2px solid var(--color-border-focus)")}


def test_every_color_token_used_is_declared():
    """`var(--color-focus, …)` named a token nobody declared, so its faint fallback won."""
    assert "var(--color-focus" not in CSS
    declared = set(re.findall(r"(--color-[\w-]+):", CSS))
    assert set(re.findall(r"var\((--color-[\w-]+)", CSS)) <= declared


# --- Pill toggle and placeholders (#1094) -------------------------------------

_TOGGLE_ON = ".toggle input[type=checkbox]:checked + .toggle__track"


def test_toggle_takes_colors_the_pairs_hold():
    """The track shows where the control is, and the thumb shows its state (1.4.11).

    Off was 1.23:1 on white, and a white thumb on the dark theme's brand 2.94:1."""
    assert "background: var(--color-border-field);" in _rule(".toggle__track")
    assert "background: var(--color-brand);" in _rule(_TOGGLE_ON)
    assert "background: var(--color-surface-1);" in _rule(".toggle__thumb")
    assert "background: var(--color-on-accent);" in _rule(f"{_TOGGLE_ON} .toggle__thumb")


def test_placeholders_take_the_muted_text_color():
    """The browser's own #757575 was 3.17:1 on a dark field (1.4.3).

    Firefox fades a placeholder, so the opacity is part of the color."""
    assert _rule("::placeholder").split() == "color: var(--color-text-muted); opacity: 1;".split()
    assert len(re.findall(r"::(?:-[a-z-]+-)?(?:input-)?placeholder\b", CSS)) == 1
