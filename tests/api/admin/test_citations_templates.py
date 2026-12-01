"""Static assertions for the shared citations panel template (#896).

The panel's add button is a section-level Add like every other on the detail
pages (docs/UI.md § Section-Level Add Button): ``+ Add citation`` with
``btn--secondary``. When the panel names its subject (an inline drawer), the
button's accessible name names it too, so the entity's own panel and an open
drawer never expose two identical "Add citation" buttons.
"""

import re

from jinja2 import Environment, FileSystemLoader

_ENV = Environment(loader=FileSystemLoader("src/templates"), autoescape=True)
_PANEL = "admin/citations/partials/_citations_panel.html"


def _render(**ctx) -> str:
    """Render the panel with a minimal context."""
    base = {
        "cit_base": "/people/p1/citations",
        "citable_fields": [],
        "entity_id": "p1",
        "citations": [],
    }
    return _ENV.get_template(_PANEL).render(**{**base, **ctx})


def _add_button(html: str) -> str:
    """Return the opening tag + label of the panel's add-citation button."""
    m = re.search(r"<button\b[^>]*data-new-row-id=\"citation-row-new-[^\"]*\"[^>]*>[^<]*", html)
    assert m, "add-citation button not found"
    return m.group(0)


def test_add_button_label_has_plus_prefix():
    assert _add_button(_render()).rstrip().endswith(">+ Add citation")


def test_add_button_is_secondary_like_other_section_adds():
    tag = _add_button(_render())
    assert "btn--secondary" in tag
    assert "btn--primary" not in tag


def test_add_button_names_subject_when_set():
    tag = _add_button(_render(subject_label="Jane Doe (legal)"))
    assert 'aria-label="Add citation for Jane Doe (legal)"' in tag


def test_add_button_has_no_aria_label_without_subject():
    assert "aria-label" not in _add_button(_render())
