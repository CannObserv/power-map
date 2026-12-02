"""The archive flash both assignment tables answer archived-toggle.js with (#897, #935)."""

from src.api.admin import people_assignments, roles_assignments_inline
from src.api.admin._assignments_shared import ARCHIVED_FLASH


def test_archived_flash_wording():
    assert ARCHIVED_FLASH == {
        False: "Assignment archived.",
        True: "Assignment archived. It's hidden: use Show archived to see it.",
    }


def test_both_tables_share_one_archived_flash():
    """One copy, so the person and role pages can't drift apart."""
    assert people_assignments.ARCHIVED_FLASH is ARCHIVED_FLASH
    assert roles_assignments_inline.ARCHIVED_FLASH is ARCHIVED_FLASH
