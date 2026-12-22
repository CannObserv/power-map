"""Where a run keeps what it writes (#1028).

A release is read-only, so a unit that writes sets ``StateDirectory=power-map``
and systemd exports ``STATE_DIRECTORY=/var/lib/power-map``. Without it a run
writes under its own tree's ``data/``: a worktree keeps its own state, and a unit
that lost its ``StateDirectory=`` fails on the read-only release instead of
writing somewhere unseen.
"""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def state_path(name: str) -> Path:
    """``name`` under the state directory; read per call, never cached at import."""
    directory = os.environ.get("STATE_DIRECTORY", "")
    if ":" in directory:
        raise ValueError(f"STATE_DIRECTORY names more than one directory: {directory}")
    return (Path(directory) if directory else ROOT / "data") / name
