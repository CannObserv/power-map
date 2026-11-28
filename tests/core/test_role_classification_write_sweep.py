"""Only src/core/role_classification.py turns a suggestion into ``roles.role_type_id`` (#303).

``role_type_id`` has other writers (observations, usa-wa, the role page, the
legislative scripts), and they set types themselves. What must not happen is a
second path from the suggestion store to the column: one that read
``classification_suggestions`` and wrote ``role_type_id`` would bypass
``record_role_decision``'s guards (org types only, never over a producer's
type). This sweep fails on any module under ``src/`` or ``scripts/`` that
does both, outside the owner.
"""

import re
from pathlib import Path

OWNER = Path("src/core/role_classification.py")
_WRITES = (
    re.compile(r"\bSET\b[^;]*?\brole_type_id\s*=", re.IGNORECASE | re.DOTALL),
    re.compile(r"INSERT\s+INTO\s+roles\s*\([^)]*\brole_type_id\b", re.IGNORECASE),
)


def _bridges(paths) -> list[str]:
    hits = []
    for path in paths:
        if path == OWNER:
            continue
        text = path.read_text()
        reads_store = "classification_suggestions" in text
        if reads_store and "role_type_id" in text and any(p.search(text) for p in _WRITES):
            hits.append(str(path))
    return sorted(hits)


def test_only_the_owner_bridges_suggestions_to_role_type_id():
    files = [*Path("src").rglob("*.py"), *Path("scripts").rglob("*.py")]
    assert _bridges(files) == [], "set role_type_id from a suggestion via record_role_decision"


def test_owner_writes_the_column():
    """The owner itself matches the write patterns, so they aren't vacuous."""
    assert any(p.search(OWNER.read_text()) for p in _WRITES)


def test_sweep_catches_a_stray_bridge(tmp_path):
    stray = tmp_path / "stray.py"
    stray.write_text(
        'SQL = "UPDATE roles SET role_type_id = (SELECT value FROM classification_suggestions)"\n'
    )
    assert _bridges([stray]) == [str(stray)]
