"""The journal survives a reboot (#944).

On 2026-12-02 the VM rebooted into an outage, and the journal was volatile
(`/run/log/journal`): only the current boot was kept, so the boot that went
down — and when the resolvconf shim first bit — could not be read. The drop-in
makes it persistent, capped, since the root disk runs near its limit (#665).
"""

from pathlib import Path

from scripts.check_infra_drift import MANIFEST, load_manifest

INFRA = Path(__file__).resolve().parents[1] / "infra"
DROPIN = INFRA / "journald.conf.d" / "90-power-map-persistent.conf"


def _directives(path: Path) -> dict[str, str]:
    pairs = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            pairs[key.strip()] = value.strip()
    return pairs


def test_the_dropin_is_a_journal_section():
    assert "[Journal]" in DROPIN.read_text().splitlines()


def test_the_journal_is_persistent():
    assert _directives(DROPIN)["Storage"] == "persistent"


def test_the_persistent_journal_is_capped():
    """Without a cap journald may take 10 % of the filesystem; `/` is 19 G and tight."""
    cap = _directives(DROPIN)["SystemMaxUse"]
    assert cap.endswith("M")
    assert 0 < int(cap.removesuffix("M")) <= 500


def test_the_dropin_installs_into_journald_conf_d():
    manifest = load_manifest(MANIFEST)
    assert manifest["journald.conf.d/90-power-map-persistent.conf"] == Path(
        "/etc/systemd/journald.conf.d/90-power-map-persistent.conf"
    )
