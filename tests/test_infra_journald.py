"""The journal survives a reboot (#944).

On 2026-12-02 the VM rebooted into an outage and only the new boot was
readable. The exeuntu image sets ``Storage=persistent``
(``/etc/systemd/journald.conf.d/persistent.conf``) but masks
``systemd-journal-flush.service``. Both files are dated 2026-02-18 21:51:37, the
image's build. Nothing ever asks journald to flush, so it never leaves
``/run/log/journal``, and a reboot empties that. ``/var/log/journal`` sat empty.

The fix is a tracked oneshot that does the masked unit's one job. It does not
unmask exe.dev's unit: a mask is host state no repo file can carry, and this
unit is under ``power-map-infra-drift``'s missing and disabled checks. The cap
is the cohort's (provisioner#61, ``zz-cannobserv-journal.conf``, 512M), so no
power-map drop-in sets one: ``zz-`` sorts after it and would win anyway.
"""

import configparser
from pathlib import Path

from scripts.check_infra_drift import MANIFEST, load_manifest, repo_files

INFRA = Path(__file__).resolve().parents[1] / "infra"
UNIT = INFRA / "power-map-journal-flush.service"
COMMANDS_MD = INFRA.parent / "docs" / "COMMANDS.md"


def _unit() -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str
    parser.read_string(UNIT.read_text())
    return parser


def test_the_unit_flushes_the_runtime_journal_once():
    service = _unit()["Service"]
    assert service["Type"] == "oneshot"
    assert service["ExecStart"] == "/usr/bin/journalctl --flush"
    assert "User" not in service  # the flush needs root


def test_the_unit_waits_for_var_and_journald():
    unit = _unit()["Unit"]
    assert "/var/log/journal" in unit["RequiresMountsFor"]
    assert "systemd-journald.service" in unit["After"].split()


def test_the_unit_runs_every_boot():
    assert _unit()["Install"]["WantedBy"] == "multi-user.target"


def test_the_unit_is_tracked_and_installed_by_name():
    assert MANIFEST.exists()
    assert load_manifest(MANIFEST)[UNIT.name] == Path("/etc/systemd/system") / UNIT.name
    assert f"infra/{UNIT.name}" in COMMANDS_MD.read_text()


def test_no_power_map_drop_in_sets_the_journal_cap():
    """The cohort owns the cap; a power-map one would be silently overridden."""
    assert not any(rel.startswith("journald.conf.d/") for rel in repo_files(INFRA))
