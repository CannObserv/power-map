"""Where a run writes: ``$STATE_DIRECTORY`` under systemd, ``data/`` in a checkout (#1028)."""

from pathlib import Path

import pytest

from src.core.state import state_path

ROOT = Path(__file__).resolve().parents[2]


def test_the_unit_state_directory_wins(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("STATE_DIRECTORY", "/var/lib/power-map")
    assert state_path("applier") == Path("/var/lib/power-map/applier")


@pytest.mark.parametrize("value", [None, ""])
def test_a_checkout_writes_its_own_data(monkeypatch: pytest.MonkeyPatch, value: str | None):
    monkeypatch.delenv("STATE_DIRECTORY", raising=False)
    if value is not None:
        monkeypatch.setenv("STATE_DIRECTORY", value)
    assert state_path("applier") == ROOT / "data" / "applier"


def test_two_state_directories_are_refused(monkeypatch: pytest.MonkeyPatch):
    """systemd joins several with a colon; guessing one would write somewhere unseen."""
    monkeypatch.setenv("STATE_DIRECTORY", "/var/lib/a:/var/lib/b")
    with pytest.raises(ValueError, match="STATE_DIRECTORY"):
        state_path("applier")
