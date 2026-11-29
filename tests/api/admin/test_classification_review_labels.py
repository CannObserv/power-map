"""Every review-queue reason has a label (#877 phase 3b; role types, #303 step 3).

Jinja renders a missing label key as an empty string, so a reason added to a
field's ``ReviewReason`` without one would show a blank badge.
"""

from src.api.admin.classification_review import REASON_LABELS, ROLE_REASON_LABELS
from src.core import classification
from src.core import role_classification as rc


def test_every_review_reason_has_a_label():
    assert set(REASON_LABELS) == set(classification.REVIEW_REASONS)


def test_every_role_review_reason_has_a_label():
    assert set(ROLE_REASON_LABELS) == set(rc.REVIEW_REASONS)
