"""The release deploy's settings agree with the rest of the repo (#1028).

``test_deploy_drift.py`` holds pyproject.toml's drift table equal to the hooks;
these hold the hooks equal to what else names the same things.
"""

import subprocess
import tomllib
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
HOOKS = REPO / "scripts" / "deploy_hooks.sh"


def _array(name: str) -> list[str]:
    script = f'source "$1"; printf "%s\\n" "${{{name}[@]}}"'
    return subprocess.run(
        ["bash", "-c", script, "_", str(HOOKS)], capture_output=True, text=True, check=True
    ).stdout.split("\n")[:-1]


def test_the_host_configs_are_the_manifests_non_unit_files():
    """The deploy compares what infra-drift compares: neither list may miss a file."""
    installed = tomllib.loads((REPO / "infra" / "installed.toml").read_text())["installed"]
    host_files = {f"{rel}={path}" for rel, path in installed.items() if "/" in rel}
    assert host_files
    assert set(_array("HOST_CONFIGS")) == host_files


def test_ci_jobs_is_the_gate_workflows_job():
    """The core refuses a commit whose run lacks a named job; a rename would refuse every deploy."""
    jobs = yaml.safe_load((REPO / ".github" / "workflows" / "gate.yml").read_text())["jobs"]
    assert set(_array("CI_JOBS")) <= {job["name"] for job in jobs.values()}
