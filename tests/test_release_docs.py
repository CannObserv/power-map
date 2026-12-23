"""Nothing here still says production runs the development checkout (#1028).

Until 2026-12-22 every unit ran `/home/exedev/power-map`, so a pull was a deploy
and the units were copied in by hand. They run `/srv/power-map/live` now, and
`scripts/deploy.sh` builds it and installs them. An instruction from before that
is worse than none: a hand-copied unit is what the drift checks report.

`docs/plans/` is history and is left as written.
"""

import re
import subprocess
from pathlib import Path

import pytest

# Reads .skills/merge_mode: runs on a skills-vendor/ bump's commit too (#751).
pytestmark = pytest.mark.vendored

ROOT = Path(__file__).resolve().parents[1]
SELF = Path(__file__).resolve().relative_to(ROOT).as_posix()

COPIES_A_UNIT = re.compile(r"(?:sudo cp|tee) .*(?:infra/|/etc/systemd/system/)power-map")
CHECKOUT_IS_PRODUCTION = re.compile(
    r"checkout(?:'s venv)? \(?(?:is\s+)?production's|production's (?:\S+ )?working\s+directory",
    re.I,
)


def _tracked(*patterns: str) -> list[Path]:
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", "--", *patterns],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    names = [n for n in out.split("\0") if n and not n.startswith("docs/plans/") and n != SELF]
    return [ROOT / n for n in names]


def _flat(path: Path) -> str:
    """The text on one line, comment markers dropped, so a wrapped sentence still matches."""
    return re.sub(r"\s*\n\s*#?\s*", " ", path.read_text(encoding="utf-8"))


def test_no_doc_installs_a_unit_by_hand() -> None:
    docs = _tracked("*.md")
    assert len(docs) > 20, "the listing is broken"
    hits = [
        f"{p.relative_to(ROOT)}: {ln.strip()}"
        for p in docs
        for ln in p.read_text(encoding="utf-8").splitlines()
        if COPIES_A_UNIT.search(ln)
    ]
    assert hits == [], "a deploy installs the units (docs/COMMANDS.md § Deploy)"


def test_nothing_calls_the_checkout_production() -> None:
    files = _tracked("*.md", "scripts/", "infra/", "tests/", ".skills/merge_mode")
    hits = [
        f"{p.relative_to(ROOT)}: {m.group(0)}"
        for p in files
        if p.suffix in {".md", ".py", ".sh", ".bats", ".conf", ""}
        for m in CHECKOUT_IS_PRODUCTION.finditer(_flat(p))
    ]
    assert hits == [], "production runs /srv/power-map/live (docs/COMMANDS.md § Deploy)"
