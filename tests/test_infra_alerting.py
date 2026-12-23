"""Every scheduled timer checks in with co-status; the API dispatches its own failure (#566).

Two push paths replace ``systemctl --failed`` as the only failure signal:

- **Each ``power-map-*.timer`` service** runs ``scripts/status_checkin.py`` as
  ``ExecStopPost=`` against its own co-status monitor (CannObserv/status#36).
  A unit without it is a timer whose failures, and whose silence, reach no one.
- **``power-map.service``** carries ``OnFailure=`` to a Notifier dispatch
  handler (CannObserv/notifier#114), with ``RestartMode=direct`` and a start
  limit so that a crash loop ends in ``failed`` exactly once.

These read the tracked units, not the live host: the #560 drift guard holds the
installed copies to them.
"""

import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from scripts.status_checkin import parse_exit_kinds

INFRA = Path(__file__).resolve().parents[1] / "infra"
LIVE = "/srv/power-map/live"
# The release drift check (#1028) is the vendored core's unit: it checks in from
# its own module, with its own key, and tests/deploy/test_deploy_drift.py holds it.
# Its monitor is the drift table's, not a STATUS_MONITOR_ID=.
DRIFT = "power-map-drift"
TIMERS = sorted(t for t in INFRA.glob("power-map-*.timer") if t.stem != DRIFT)
SERVICES = [t.with_suffix(".service") for t in TIMERS]
API = INFRA / "power-map.service"
HANDLER = INFRA / "power-map-notify-failure@.service"

# The interpreter WorkingDirectory= resolved, never python through the link: a run
# that outlives a switch would import the next release's packages (skills#649).
RELEASE_PYTHON = """/bin/sh -c 'exec "$$(pwd -P)/.venv/bin/$$0" "$$@"' python"""
# Relative to WorkingDirectory=, so the hook is the live release's too.
HOOK = "-/usr/bin/python3 scripts/status_checkin.py %n"
STATUS_KEY = "status-checkin:/etc/power-map/status-api.key"
NOTIFIER_KEY = "notifier-api:/etc/power-map/notifier-api.key"
ULID = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")

# The monitor ids came from status#36 (comment 6128848036, 2026-10-12); each
# unit's comment names its monitor. Pending, every unit carried an empty id and
# the hook skipped; this stays as the switch a re-provisioning would flip back.
MONITOR_IDS_PENDING = False
# Units whose monitor is requested but not yet provisioned: each carries an
# empty id, so the hook skips, logged, and names its request. Empty since #665's
# two disk monitors landed (CannObserv/status#48, 2026-10-16; both units retired
# by #705) and again since #877's classification monitor landed
# (CannObserv/status#144, 2026-11-27); a new timer adds its name here until its
# id arrives.
PENDING_MONITORS: frozenset[str] = frozenset()
PENDING_REQUEST = "CannObserv/status#144"


def directives(path: Path) -> dict[str, list[tuple[str, str]]]:
    """``{section: [(key, value), ...]}`` in file order; repeated keys kept."""
    sections: dict[str, list[tuple[str, str]]] = {}
    current = ""
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            sections.setdefault(current, [])
            continue
        key, _, value = line.partition("=")
        sections.setdefault(current, []).append((key.strip(), value.strip()))
    return sections


def values(path: Path, section: str, key: str) -> list[str]:
    return [v for k, v in directives(path).get(section, []) if k == key]


def environment(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    for value in values(path, "Service", "Environment"):
        name, _, val = value.strip('"').partition("=")
        env[name] = val
    return env


def test_there_are_thirteen_timers_each_with_a_service():
    """status#36 holds one monitor per timer; a new timer needs a new monitor.

    #740 retired the a11y timer, so its monitor (co-power-map-a11y) is offboarded too.
    #705 retired the two disk timers for the canonical disk GC: its sensor took
    over co-power-map-disk-headroom, and co-power-map-disk-prune is retired
    (CannObserv/status#107). #877 added the classification timer (status#144).
    """
    assert len(TIMERS) == 13
    assert all(s.exists() for s in SERVICES)


@pytest.mark.parametrize("service", SERVICES, ids=lambda p: p.stem)
def test_every_timer_service_checks_in_after_every_run(service):
    assert values(service, "Service", "ExecStopPost") == [HOOK]


@pytest.mark.parametrize("service", SERVICES, ids=lambda p: p.stem)
def test_the_key_is_a_credential_with_an_empty_fallback(service):
    """``SetCredential=`` keeps a missing key file from failing the unit (243).

    Its value must be non-empty (systemd ignores ``status-checkin:`` as invalid
    syntax, leaving no fallback), so a lone newline, which the hook strips to
    "no key" (co-status's ``hc-ping-key`` precedent).
    """
    assert values(service, "Service", "LoadCredential") == [STATUS_KEY]
    assert values(service, "Service", "SetCredential") == ["status-checkin:\\n"]
    assert not any("STATUS" in k and "KEY" in k for k in environment(service))


@pytest.mark.parametrize("service", SERVICES, ids=lambda p: p.stem)
def test_every_timer_service_names_its_monitor(service):
    """The comment names the status#36 monitor, so an id pasted into the wrong unit shows."""
    assert "STATUS_MONITOR_ID" in environment(service)
    assert f"# co-status monitor: co-{service.stem}" in service.read_text()


@pytest.mark.parametrize("service", SERVICES, ids=lambda p: p.stem)
def test_exit_kinds_parse_cleanly(service):
    raw = environment(service).get("STATUS_EXIT_KINDS")
    if raw is None:
        return
    pairs = [p for p in raw.split(",") if p.strip()]
    assert len(parse_exit_kinds(raw)) == len(pairs), raw


def test_monitor_ids_are_distinct_ulids_or_all_pending():
    ids = {s.stem: environment(s)["STATUS_MONITOR_ID"] for s in SERVICES}
    if MONITOR_IDS_PENDING:
        assert list(ids.values()) == [""] * len(SERVICES)
        return
    pending = {stem: i for stem, i in ids.items() if stem in PENDING_MONITORS}
    provisioned = [i for stem, i in ids.items() if stem not in PENDING_MONITORS]
    assert all(i == "" for i in pending.values()), pending
    assert all(ULID.match(i) for i in provisioned), provisioned
    assert len(set(provisioned)) == len(provisioned)


@pytest.mark.parametrize("stem", sorted(PENDING_MONITORS))
def test_a_pending_unit_names_the_request_its_id_will_come_from(stem):
    assert (
        f"# co-status monitor: co-{stem} ({PENDING_REQUEST};"
        in (INFRA / f"{stem}.service").read_text()
    )


def test_every_pending_monitor_names_a_real_timer():
    """A stale name here would let a provisioned unit keep an empty id unnoticed."""
    assert PENDING_MONITORS <= {s.stem for s in SERVICES}


@pytest.mark.parametrize("service", SERVICES, ids=lambda p: p.stem)
def test_no_unit_still_promises_onfailure_later(service):
    assert "OnFailure= later" not in service.read_text()
    assert "drive OnFailure=" not in service.read_text()


@pytest.mark.parametrize("service", SERVICES, ids=lambda p: p.stem)
def test_timer_services_do_not_open_github_issues_for_alerts(service):
    """#566 retired the GitHub-issue alert path; #740 retired its last holder, the a11y sweep."""
    text = service.read_text()
    assert "GitHub issue" not in text
    assert "gh (/bin/gh)" not in text


# --- power-map.service: OnFailure= through Notifier --------------------------


def test_the_api_dispatches_its_own_failure():
    assert values(API, "Unit", "OnFailure") == ["power-map-notify-failure@%n.service"]


def test_a_crash_loop_ends_in_failed_exactly_once():
    """``RestartMode=direct`` keeps each restart out of ``failed``; the limit ends the loop.

    ``always``, not ``on-failure`` (#1028): with the database unreachable at start,
    uvicorn's multi-worker parent exits 0, which ``on-failure`` takes for a clean
    stop, so the API would stay down with no restart and no alert.
    """
    assert values(API, "Service", "Restart") == ["always"]
    assert values(API, "Service", "RestartMode") == ["direct"]
    [interval] = values(API, "Unit", "StartLimitIntervalSec")
    [burst] = values(API, "Unit", "StartLimitBurst")
    [restart_sec] = values(API, "Service", "RestartSec")
    # A refused connect ends a start after ~10 s [measured,
    # docs/plans/2026-12-22-releases.md]: ten of them must fit the interval. A
    # connect that hangs takes ~68 s and must not, so the API comes back by
    # itself after an egress-IP outage (#748).
    pause = int(restart_sec.rstrip("s"))
    assert int(burst) * (10 + pause) < int(interval)
    assert int(burst) * (68 + pause) > int(interval)


def test_the_handler_logs_first_then_dispatches_fail_open():
    starts = values(HANDLER, "Service", "ExecStart")
    assert starts[0].startswith("/usr/bin/logger ")
    assert "%i" in starts[0]
    assert starts[1] == f"-{RELEASE_PYTHON} -m scripts.notify_unit_failure %i"
    assert values(HANDLER, "Service", "Type") == ["oneshot"]
    # `-`: a missing or dangling live link fails the API at CHDIR, and without it
    # would fail this handler the same way, before its first line is logged.
    assert values(HANDLER, "Service", "WorkingDirectory") == [f"-{LIVE}"]


def test_the_handler_reads_its_key_as_a_credential():
    assert values(HANDLER, "Service", "LoadCredential") == [NOTIFIER_KEY]
    assert values(HANDLER, "Service", "SetCredential") == ["notifier-api:\\n"]


def test_the_handler_has_no_onfailure_of_its_own():
    """A failing handler would recurse."""
    assert values(HANDLER, "Unit", "OnFailure") == []


def test_the_handler_names_its_template_and_channels():
    env = environment(HANDLER)
    """Provisioned on notifier#114 (2026-10-12): the template, plus Slack and Mailgun."""
    assert env["NOTIFIER_URL"] == "http://notifier:9000"
    assert ULID.match(env["NOTIFIER_TEMPLATE_ID"])
    channels = env["NOTIFIER_CHANNEL_IDS"].split(",")
    assert len(channels) == 2 and all(ULID.match(c) for c in channels)


def test_the_handler_is_the_only_onfailure_target():
    targets = {v for unit in INFRA.glob("*.service") for v in values(unit, "Unit", "OnFailure")}
    assert targets == {"power-map-notify-failure@%n.service"}


# --- every unit runs the release (#1028) ------------------------------------


def test_the_api_starts_the_releases_uvicorn_and_nothing_before_it():
    """A venv entry point: its shebang names the release, so the link is safe here.
    The build syncs and the deploy's migrate hook applies the schema."""
    assert values(API, "Service", "ExecStartPre") == []
    (start,) = values(API, "Service", "ExecStart")
    assert start.startswith(f"{LIVE}/.venv/bin/uvicorn src.api.main:app ")


@pytest.mark.parametrize("service", SERVICES, ids=lambda p: p.stem)
def test_every_timer_service_starts_the_releases_python(service):
    assert values(service, "Service", "WorkingDirectory") == [LIVE]
    for start in values(service, "Service", "ExecStart"):
        assert start.startswith(f"{RELEASE_PYTHON} -m scripts."), start


@pytest.mark.parametrize("service", [*SERVICES, HANDLER], ids=lambda p: p.stem)
def test_a_unit_started_through_sh_logs_under_its_own_name(service):
    assert values(service, "Service", "SyslogIdentifier") == ["%N"]


WRITERS = {"power-map-datasets-pull", "power-map-desired-state", "power-map-schema-parity"}


@pytest.mark.parametrize("service", [*SERVICES, API, HANDLER], ids=lambda p: p.stem)
def test_the_units_that_write_have_a_state_directory(service):
    """The release is read-only; ``src/core/state.py`` reads what systemd exports."""
    want = ["power-map"] if service.stem in WRITERS else []
    assert values(service, "Service", "StateDirectory") == want


# --- systemd itself parses them ---------------------------------------------

# Lines systemd-analyze prints for a unit it misreads. Host-specific findings (a
# missing executable on a CI runner) are deliberately not in this list.
PARSE_ERRORS = ("Invalid syntax", "Unknown key", "Unknown section", "Failed to parse")


def test_systemd_parses_every_touched_unit_cleanly():
    """The empty ``SetCredential=status-checkin:`` was ignored as invalid, silently."""
    analyze = shutil.which("systemd-analyze")
    if analyze is None:
        pytest.skip("systemd-analyze not available")
    units = [*SERVICES, API, HANDLER]
    proc = subprocess.run(
        [analyze, "verify", *map(str, units)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    errors = [ln for ln in proc.stderr.splitlines() if any(e in ln for e in PARSE_ERRORS)]
    assert errors == []


def test_the_release_drift_check_names_its_monitor() -> None:
    """Without one it checks, logs and sends nothing, and exits 1 (CannObserv/status#221)."""
    table = tomllib.loads((INFRA.parent / "pyproject.toml").read_text(encoding="utf-8"))
    monitor = table["tool"]["deploying-releases"]["drift"]["monitor"]
    assert ULID.match(monitor), monitor
