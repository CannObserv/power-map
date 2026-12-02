"""The journal survives a reboot (#944, provisioner#3).

On 2026-12-02 the VM rebooted into an outage and only the new boot was
readable. The Feb-2026 exeuntu image sets ``Storage=persistent``
(``/etc/systemd/journald.conf.d/persistent.conf``) but masks
``systemd-journal-flush.service``, so journald never leaves ``/run/log/journal``.

The fix is the cohort's (address-validator#241, wslcb-licensing-tracker#186):
unmask the flush, a static ``sysinit.target`` dependency, so no enable is needed.
``power-map-infra-drift`` fails while it is masked. The cap is the cohort's
(provisioner#61, ``zz-cannobserv-journal.conf``, 512M), which sorts after any
power-map drop-in and would win anyway, so power-map ships none.
"""

from pathlib import Path

from scripts.check_infra_drift import repo_files

INFRA = Path(__file__).resolve().parents[1] / "infra"
COMMANDS_MD = INFRA.parent / "docs" / "COMMANDS.md"


def test_commands_md_unmasks_the_flush():
    text = COMMANDS_MD.read_text()
    assert "sudo systemctl unmask systemd-journal-flush.service" in text


def test_no_power_map_unit_stands_in_for_the_flush():
    """The cohort unmasks; a stand-in oneshot would diverge from it."""
    assert not any("journal" in rel for rel in repo_files(INFRA))
