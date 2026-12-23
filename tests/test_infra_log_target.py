"""systemd's own messages reach the journal (#1028).

The VM image's ``container-overrides.conf`` sets ``LogTarget=console``, so from
2026-12-02 to 2026-12-23 no "Starting", "Failed" or "Main process exited" line
from PID 1 was in the journal, and a unit that failed before its own code ran
(``200/CHDIR``, ``start-limit-hit``) left no reason there.

systemd reads every ``system.conf.d`` drop-in in order of file name and the last
assignment wins, so ours has to sort after the image's.
"""

from pathlib import Path

DROPIN = (
    Path(__file__).resolve().parents[1] / "infra" / "system.conf.d" / "zz-power-map-log-target.conf"
)
# The image's drop-in, as shipped (Feb 2026).
IMAGE_DROPIN = "container-overrides.conf"


def test_the_dropin_sets_only_the_log_target() -> None:
    """``journal-or-kmsg`` is systemd's own default: kmsg before journald is up."""
    directives = [
        ln.strip()
        for ln in DROPIN.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.startswith("#")
    ]
    assert directives == ["[Manager]", "LogTarget=journal-or-kmsg"]


def test_the_dropin_is_read_after_the_images() -> None:
    assert DROPIN.is_file()
    assert DROPIN.name > IMAGE_DROPIN
