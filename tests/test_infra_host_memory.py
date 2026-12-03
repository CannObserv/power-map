"""The host-wide memory config that makes #537's unit settings effective (#541).

cgroup v2 protection is hierarchical: a child keeps at most what every ancestor
grants, and this host mounts cgroup2 without `memory_recursiveprot`, so
`power-map.service`'s `MemoryLow=` protects nothing unless `system.slice`
claims at least as much. The slice drop-in is that claim; it has to cover the
sum of every unit's `MemoryLow=`, or the newest claim silently gets nothing.

`vm.min_free_kbytes` keeps a reserve for atomic allocations — with no swap,
their failure in unrelated processes is how the 2026-09-16 sibling-VM outage
presented.

The kernel OOM killer is the only killer (#588). earlyoom was retired: every
heavy consumer here is a session, which exe.dev starts at `oom_score_adj` -1000
and which earlyoom skips just as the kernel does (#563), so all it could add
was an earlier trigger (<=10 % available, page cache counted) that reached
production before the kernel would have killed anything. Its one real job,
keeping `tailscaled` alive, moved to a unit drop-in the kernel honours: since
#568 every DNS lookup, the DB host's included, goes through it, so it ranks
below the API.

exe.dev used to start sessions at `oom_score_adj` -1000, which the OOM killer
never picks (#586); a block in `~/.profile` (docs/COMMANDS.md) raised login shells
to 0. exe.dev's 2026-12-02 bundle (`exe-init` be81182, live since that day's
reboot) starts them at 0 itself: a fresh ssh login recorded 0 on 2026-12-03. The
block stays as a guard. It records what exe.dev gave the session, in
`POWER_MAP_LOGIN_OOM_ADJ`, before any raise, and only in a shell exe.dev spawned
(parent `exe-init`, `sshd` or `sshd-session`); a nested login shell sees its own
raise (#946). The live check fails if exe.dev ever starts a session at -1000
again. The block is tracked in COMMANDS.md and pinned against the live `~/.profile`.

The reading is the session's, taken when it started: a long-lived session, or a VS
Code server kept across reconnects, keeps pinning that value. A change upstream
shows up in the first session started after it.
"""

import os
import re
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

from scripts.check_infra_drift import repo_files

INFRA = Path(__file__).resolve().parents[1] / "infra"
SLICE_DROPIN = INFRA / "system.slice.d" / "90-power-map-memory.conf"
SYSCTL = INFRA / "sysctl.d" / "90-power-map-memory.conf"
TAILSCALED_DROPIN = INFRA / "tailscaled.service.d" / "90-power-map-oom.conf"
API_UNIT = INFRA / "power-map.service"
COMMANDS_MD = INFRA.parent / "docs" / "COMMANDS.md"

HOST = "power-map"
OOM_FLOOR = -1000
# Exported by ~/.profile's #586 block: what exe.dev gave the session, before the raise.
LOGIN_ADJ_VAR = "POWER_MAP_LOGIN_OOM_ADJ"
PROFILE = Path.home() / ".profile"
# The processes exe.dev starts a session's login shell from: only there is the adj its own.
SPAWNERS = ("exe-init", "sshd", "sshd-session")

KERNEL_DEFAULT_MIN_FREE_KBYTES = 10993  # measured on this host, 2026-09-19
_UNITS = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


def _bytes(value: str) -> int:
    """systemd's memory-size syntax (base 1024), percentages refused."""
    m = re.fullmatch(r"(\d+)([KMGT]?)", value.strip())
    assert m, f"unparseable memory size {value!r}"
    return int(m.group(1)) * _UNITS[m.group(2)]


def _values(path: Path, key: str) -> list[str]:
    return [
        ln.split("=", 1)[1].strip()
        for ln in path.read_text().splitlines()
        if ln.strip().startswith(f"{key}=")
    ]


def test_the_slice_dropin_is_a_slice_section():
    assert "[Slice]" in SLICE_DROPIN.read_text().splitlines()


def test_the_slice_grants_at_least_every_units_memory_low_claim():
    claims = {
        unit.name: _bytes(v) for unit in INFRA.glob("*.service") for v in _values(unit, "MemoryLow")
    }
    [grant] = _values(SLICE_DROPIN, "MemoryLow")

    assert claims, "no unit claims MemoryLow= — the drop-in has nothing to cover"
    assert _bytes(grant) >= sum(claims.values()), (
        f"system.slice MemoryLow={grant} covers less than the units' claims {claims}"
    )


def test_the_sysctl_file_raises_min_free_kbytes_and_sets_nothing_else():
    lines = [
        ln.strip()
        for ln in SYSCTL.read_text().splitlines()
        if ln.strip() and not ln.lstrip().startswith("#")
    ]
    keys = {ln.split("=", 1)[0].strip(): ln.split("=", 1)[1].strip() for ln in lines}

    assert set(keys) == {"vm.min_free_kbytes"}
    assert int(keys["vm.min_free_kbytes"]) > KERNEL_DEFAULT_MIN_FREE_KBYTES


def _oom_score_adj(path: Path) -> int:
    [value] = _values(path, "OOMScoreAdjust")
    return int(value)


def test_tailscaled_dropin_is_a_service_section():
    assert "[Service]" in TAILSCALED_DROPIN.read_text().splitlines()


def test_tailscaled_ranks_below_the_api_it_resolves_for():
    """Killing tailscaled frees ~52 MiB and takes the API's DNS with it (#568)."""
    assert OOM_FLOOR < _oom_score_adj(TAILSCALED_DROPIN) < _oom_score_adj(API_UNIT)


def test_earlyoom_stays_retired():
    """#588: nothing on this host is both reachable and worth killing early."""
    assert not (INFRA / "default" / "earlyoom").exists()
    install = re.compile(r"apt(-get)?\s+install\b.*\bearlyoom")
    assert not install.search(COMMANDS_MD.read_text())


def test_every_host_file_has_an_install_line():
    """Every file under `infra/*/` (terraform aside) has a `sudo install` line.

    The host runs copies; a file COMMANDS.md never installs is never applied.
    Top-level units are out of scope: they install by `cp` in their own blocks.
    The enumeration is the drift guard's (#560), so the two cannot disagree.
    """
    install_lines = [
        ln for ln in COMMANDS_MD.read_text().splitlines() if ln.startswith("sudo install ")
    ]
    host_files = [f"infra/{rel}" for rel in repo_files(INFRA) if "/" in rel]

    assert host_files
    for rel in host_files:
        assert any(rel in ln for ln in install_lines), f"{rel} has no install line"


def _profile_block() -> str:
    """The `~/.profile` block COMMANDS.md tracks: the one ```sh fence naming #586."""
    blocks = re.findall(r"```sh\n(.*?)```", COMMANDS_MD.read_text(), flags=re.S)
    tracked = [b for b in blocks if "#586" in b]
    assert len(tracked) == 1, (
        f"docs/COMMANDS.md must hold exactly one ```sh block naming #586, found {len(tracked)}"
    )
    return tracked[0]


def _login_adj(env: dict[str, str]) -> int | None:
    """The session's adj as exe.dev gave it, or `None` if no login shell recorded one."""
    raw = env.get(LOGIN_ADJ_VAR, "").strip()
    return int(raw) if re.fullmatch(r"-?\d+", raw) else None


def _block_probe() -> str:
    """The tracked block, then a line printing (recorded, current adj) for the test."""
    return _profile_block() + f'printf "%s %s" "${LOGIN_ADJ_VAR}" "$(cat /proc/$$/oom_score_adj)"'


def _run_block(prefix: list[str], env: dict[str, str] | None = None) -> tuple[str, str]:
    """Run the probe in `sh`, behind `prefix` (choom, sudo, a named parent); (recorded, now).

    Starts from this environment minus any inherited record, plus `env`; fails loudly
    (`check=True`) if the wrapper or the shell does, rather than in the parsing.
    """
    clean = {k: v for k, v in os.environ.items() if k != LOGIN_ADJ_VAR}
    out = subprocess.run(
        [*prefix, "sh", "-c", _block_probe()],
        env={**clean, **(env or {})},
        capture_output=True,
        text=True,
        check=True,
    )
    recorded, now = out.stdout.split(" ")
    return recorded, now


@pytest.fixture
def spawned_by(tmp_path: Path):
    """Prefix that runs the probe as a child of a process whose `comm` is `name`.

    A copy of `sh` named for the spawner stays the probe shell's parent: the
    trailing `true` keeps it from exec'ing its last command.
    """

    def prefix(name: str) -> list[str]:
        parent = tmp_path / name
        if not parent.exists():
            shutil.copy(shutil.which("sh"), parent)
        return [str(parent), "-c", '"$@"; true', name]

    return prefix


def test_the_block_records_before_it_raises():
    block = _profile_block()
    assert block.index(LOGIN_ADJ_VAR) < block.index("echo 0 >")
    assert f"export {LOGIN_ADJ_VAR}" in block


def test_the_block_records_and_raises_a_session_born_at_the_floor(spawned_by):
    """Unprivileged choom can only raise, so run the floor case as root when we can."""
    if os.geteuid() != 0 and subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode:
        pytest.skip("needs root to start a shell at -1000")
    # sudo resets the environment, so no inherited record reaches the shell.
    prefix = ["sudo", "-n", "choom", "-n", str(OOM_FLOOR), "--", *spawned_by("exe-init")]
    assert _run_block(prefix) == (str(OOM_FLOOR), "0")


def test_the_block_keeps_the_outermost_record():
    """`.profile` runs again in a nested login shell, already raised: it must not
    overwrite exe.dev's value with its own 0."""
    recorded, _ = _run_block([], {LOGIN_ADJ_VAR: str(OOM_FLOOR)})
    assert recorded == str(OOM_FLOOR)


def test_the_block_leaves_a_session_above_the_floor_alone(spawned_by):
    recorded, now = _run_block(["choom", "-n", "500", "--", *spawned_by("exe-init")])
    assert (recorded, now) == ("500", "500")


@pytest.mark.parametrize("spawner", SPAWNERS)
def test_the_block_records_in_a_shell_exe_dev_spawned(spawned_by, spawner):
    recorded, _ = _run_block(["choom", "-n", "500", "--", *spawned_by(spawner)])
    assert recorded == "500"


def test_a_nested_login_shell_records_nothing(spawned_by):
    """2026-12-03: `bash -l` inside a session that predates the record recorded its
    already-raised 0, and the live pin then failed as if exe.dev had changed."""
    recorded, now = _run_block(["choom", "-n", "0", "--", *spawned_by("bash")])
    assert (recorded, now) == ("", "0")


@pytest.mark.parametrize(
    "env,expected",
    [
        ({LOGIN_ADJ_VAR: "-1000"}, -1000),
        ({LOGIN_ADJ_VAR: "0"}, 0),
        ({}, None),
        ({LOGIN_ADJ_VAR: ""}, None),
        ({LOGIN_ADJ_VAR: "junk"}, None),
    ],
)
def test_login_adj_reads_only_a_number(env, expected):
    assert _login_adj(env) == expected


@pytest.mark.skipif(socket.gethostname() != HOST, reason=f"not {HOST}")
def test_the_live_profile_carries_the_tracked_block():
    """A rebuilt VM re-adds it by hand; a stale copy records nothing and the pin goes blind."""
    assert _profile_block() in PROFILE.read_text(), (
        f"{PROFILE} lacks the #586/#946 block from docs/COMMANDS.md; copy it in"
    )


@pytest.mark.skipif(socket.gethostname() != HOST, reason=f"not {HOST}")
def test_exe_dev_no_longer_starts_sessions_at_the_floor():
    """#586, fixed upstream: exe.dev's 2026-12-02 bundle starts sessions at 0."""
    adj = _login_adj(dict(os.environ))
    if adj is None:
        pytest.skip(
            f"no {LOGIN_ADJ_VAR}: this process doesn't descend from a login shell exe.dev "
            "spawned since ~/.profile records it (#946). Measure from a fresh "
            "`ssh power-map.exe.xyz` login; a VS Code reconnect can reuse its server's "
            "original environment"
        )
    assert adj != OOM_FLOOR, (
        f"exe.dev started this session at oom_score_adj {OOM_FLOOR} again, a regression of "
        "#586's upstream fix (exe-init be81182). ~/.profile's raise still covers login "
        "shells, not what forks from a server started before it; re-measure the kernel's "
        "victim order in docs/COMMANDS.md and reopen #586"
    )
