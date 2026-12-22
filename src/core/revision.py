"""The build this process runs, read once from the release's ``REVISION`` (#1028).

``scripts/deploy.sh`` writes ``REVISION`` last, beside ``src/``, holding the
commit's first 12 hex digits. A checkout has none and reads ``dev``. ``/health``,
the admin's ``asset_version`` and the deploy's own probe (``REVISION_PROBE`` in
``scripts/deploy_hooks.sh``) all read this one value, so what the deploy
verifies is what the app reports.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEV = "dev"
_SHA12 = re.compile(r"[0-9a-f]{12}")


def read_revision(root: Path = ROOT) -> str:
    """The sha12 in ``root/REVISION``, or ``dev`` when there is no usable one."""
    try:
        text = (root / "REVISION").read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return DEV
    return text if _SHA12.fullmatch(text) else DEV


# Read at import: a process keeps the build it started on, whatever `live` does next.
REVISION: str = read_revision()
