"""Shared by the person and role pages' inline assignment tables (#935)."""

# The archive flash, keyed by "are archived rows hidden on the curator's page?"
# — the archived_hidden field archived-toggle.js adds to the table's writes (#897).
ARCHIVED_FLASH = {
    False: "Assignment archived.",
    True: "Assignment archived. It's hidden: use Show archived to see it.",
}
