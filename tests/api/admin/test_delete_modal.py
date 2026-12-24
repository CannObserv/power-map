"""Structural tests for the delete confirmation modal template."""

import re
from pathlib import Path

TEMPLATE = Path("src/templates/admin/partials/delete_modal.html").read_text()


def test_error_container_present():
    """Modal must have an error container for inline feedback."""
    assert 'id="modal-error"' in TEMPLATE


def test_error_container_hidden_by_default():
    """Error container must be hidden until an error occurs."""
    assert "hidden" in TEMPLATE


def test_error_container_has_role_alert():
    """Error container must be announced by screen readers."""
    assert 'role="alert"' in TEMPLATE


def test_after_request_checks_successful():
    """hx-on::after-request must gate close on event.detail.successful."""
    assert "event.detail.successful" in TEMPLATE


def test_after_request_no_unconditional_close():
    """Must not call __pmCloseModal() unconditionally in hx-on::after-request."""
    match = re.search(r'hx-on::after-request="([^"]+)"', TEMPLATE)
    assert match, "hx-on::after-request attribute not found"
    attr_value = match.group(1)
    assert attr_value.strip() != "window.__pmCloseModal()"
    assert "successful" in TEMPLATE


def test_handles_409_with_friendly_message():
    """A 409 response should produce a human-readable message."""
    assert "409" in TEMPLATE or "archived" in TEMPLATE.lower()


def test_close_nulls_out_handle_delete_result():
    """close() must null out __pmHandleDeleteResult to prevent stale reuse."""
    assert "window.__pmHandleDeleteResult = null" in TEMPLATE


def test_delete_button_has_type_button():
    """Delete button must have type=button to prevent accidental form submit."""
    match = re.search(r"<button[^>]*hx-delete[^>]*>", TEMPLATE, re.DOTALL)
    assert match, "Delete button with hx-delete not found"
    assert 'type="button"' in match.group(0)


def test_409_shows_the_server_detail():
    """A 409's JSON ``detail`` is what the curator needs (#608): which events still
    link here, or which records block the delete — not a blanket 'archive first'."""
    script = TEMPLATE[TEMPLATE.index("<script>") :]
    assert "JSON.parse(xhr.responseText).detail" in script
    assert "conflictDetail(event.detail.xhr)" in script
    assert "innerHTML" not in script  # textContent only: the detail carries DB-derived names


def test_delete_button_owns_its_errors():
    """The modal shows its own error, so the global failure flash skips it (#1074)."""
    match = re.search(r"<button[^>]*hx-delete[^>]*>", TEMPLATE, re.DOTALL)
    assert "data-own-errors" in match.group(0)
