"""Pin `.github/workflows/gate.yml` to the local gate's own definition (#727).

CI re-runs `pre-commit run --all-files`, the definition every commit runs, so
nothing reaches `main` past a gate a developer could not have run, whether a
Dependabot PR, a `--no-verify` commit or a stale hook. Never a hand-copied job
list: one that drifts from `.pre-commit-config.yaml` checks something other
than what a developer's commit checked, and still shows green. These tests
fail when the two drift:

- a hook whose tool the runner doesn't provision (it would fail, or worse, skip);
- an optional dependency group CI doesn't sync (its tests `importorskip` into
  skips, and the run reads green having run less: #450, #497);
- a second command, a `SKIP=`, a path filter, or a `push` trigger beyond `main`;
- an image pulled from Docker Hub (skills#793).

The DB tiers (integration, browser) stay local (#579). Nothing here may name a
secret or a DSN.
"""

import json
import re
import shlex
from pathlib import Path

import pytest
import yaml

from tests.optional_groups import OPTIONAL_GROUPS

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "gate.yml"
PRE_COMMIT = REPO_ROOT / ".pre-commit-config.yaml"

GATE = "uv run pre-commit run --all-files --show-diff-on-failure"
# The first word of a hook's entry → the step that puts it on the runner's PATH.
PROVIDERS = {
    "uv": "astral-sh/setup-uv",
    "npm": "actions/setup-node",
    "npx": "actions/setup-node",
    "terraform": "hashicorp/setup-terraform",
}
# When Docker Hub's token service, auth.docker.io, fails, every pull from Docker
# Hub fails at "Initialize containers", before any step runs, and the commit
# has no verdict: `gate` is required (#1025), so no PR merges and wait-main
# never proves a merge (skills#793). Credentials don't help: they ask the
# same service. Pull from another registry: for an Official Image,
# public.ecr.aws/docker/library/<name> serves the same one.
DOCKER_HUB = {
    "docker.io",
    "index.docker.io",
    "registry-1.docker.io",
    "registry.hub.docker.com",
}
# An image this repo pulls from Docker Hub on purpose, the reason beside it.
DOCKER_HUB_ALLOWED: set[str] = set()
HUB_ADVICE = (
    "pulled from Docker Hub, whose auth outages fail the job before any step "
    "runs; use another registry or name it in DOCKER_HUB_ALLOWED"
)


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8")) if WORKFLOW.is_file() else {}


def _triggers() -> dict:
    """The `on:` table. PyYAML reads the bare key `on` as boolean True."""
    doc = _workflow()
    return doc.get("on", doc.get(True)) or {}


def _jobs() -> dict[str, dict]:
    return _workflow().get("jobs") or {}


def _steps() -> list[dict]:
    return [step for job in _jobs().values() for step in job.get("steps", [])]


def _runs() -> list[str]:
    return [" ".join(step["run"].split()) for step in _steps() if "run" in step]


def _uses(action: str) -> list[dict]:
    return [s for s in _steps() if s.get("uses", "").split("@")[0] == action]


def _hooks() -> list[dict]:
    config = yaml.safe_load(PRE_COMMIT.read_text(encoding="utf-8"))
    return [hook for repo in config["repos"] for hook in repo["hooks"]]


def _registry(image: str) -> str:
    """Where an image is pulled from, by Docker's reference grammar: the first
    component names a registry only with a `.`, `:` or capital in it, or as
    `localhost` (distribution/reference's splitDockerDomain)."""
    first, slash, _ = image.partition("/")
    named = "." in first or ":" in first or first != first.lower()
    if slash and (named or first == "localhost"):
        return first
    return "docker.io"


def _images() -> list[tuple[str, str]]:
    """Every image a job pulls before its steps run: container, services and
    `docker://` steps, as (where, image)."""
    found = []
    for job_id, job in _jobs().items():
        container = job.get("container")
        if container:
            image = container.get("image") if isinstance(container, dict) else container
            found.append((f"{job_id}.container", image))
        for svc_id, svc in (job.get("services") or {}).items():
            image = svc.get("image") if isinstance(svc, dict) else svc
            found.append((f"{job_id}.services.{svc_id}", image))
        for step in job.get("steps", []):
            uses = str(step.get("uses", ""))
            if uses.startswith("docker://"):
                found.append((f"{job_id}.uses", uses.removeprefix("docker://")))
    # GitHub starts no service, and pulls nothing, for an empty image.
    return [(where, str(image)) for where, image in found if image]


def _unreadable(image: str) -> bool:
    """An expression where the registry is named: nothing in the file says
    where it pulls from. One past the first `/` leaves the registry readable."""
    return "${{" in image.partition("/")[0]


def _from_docker_hub(image: str) -> bool:
    if image in DOCKER_HUB_ALLOWED:
        return False
    return _unreadable(image) or _registry(image) in DOCKER_HUB


def test_workflow_exists() -> None:
    assert WORKFLOW.is_file(), "no PR workflow: a Dependabot PR reaches main past no gate"


def test_ci_runs_the_local_definition_and_nothing_else() -> None:
    """One gate command, after the provisioning steps. A job list copied from the hooks
    drifts from them; a second command checks something no commit checked."""
    gate = [r for r in _runs() if "pre-commit" in r]
    assert gate == [GATE], f"expected exactly one `{GATE}`, found {gate}"
    others = [r for r in _runs() if r != GATE]
    allowed = re.compile(r"^(npm ci|uv sync( --group [\w-]+)+)$")
    assert all(allowed.match(r) for r in others), f"not provisioning: {others}"


def test_no_hook_is_skipped() -> None:
    """`SKIP=` is a second, hand-kept list of what CI leaves out."""
    text = WORKFLOW.read_text(encoding="utf-8")
    assert not re.search(r"\bSKIP\b", text), "SKIP= drops hooks the local gate runs"


@pytest.mark.parametrize("hook", _hooks(), ids=lambda h: h["id"])
def test_every_hook_tool_is_provisioned(hook: dict) -> None:
    """A tool the runner lacks fails the hook, which is loud; a new hook needing a
    binary no step installs must fail here first, with the fix named."""
    assert hook["language"] == "system", f"{hook['id']}: only `system` hooks are mapped"
    tool = shlex.split(hook["entry"])[0]
    if (REPO_ROOT / tool).is_file():
        return
    assert tool in PROVIDERS, f"{hook['id']}: nothing provisions `{tool}`; add a setup step"
    assert _uses(PROVIDERS[tool]), f"{hook['id']}: `{tool}` needs a {PROVIDERS[tool]} step"


def _synced_groups() -> set[str]:
    syncs = [r for r in _runs() if r.startswith("uv sync")]
    assert len(syncs) == 1, f"expected one `uv sync`, found {syncs}"
    return set(re.findall(r"--group ([\w-]+)", syncs[0]))


def test_sync_installs_every_optional_group() -> None:
    """A group CI doesn't install turns its tests into skips and the run stays green.
    Derived from the registry, so a new group fails here until CI syncs it."""
    assert _synced_groups() == set(OPTIONAL_GROUPS)


def test_sync_covers_every_group_a_hook_names() -> None:
    named = {g for h in _hooks() for g in re.findall(r"--group ([\w-]+)", h["entry"])}
    assert named <= _synced_groups(), f"hooks name {sorted(named - _synced_groups())}"


def test_the_lock_is_asserted_not_resolved() -> None:
    """Without UV_LOCKED, `uv run` re-resolves a stale uv.lock and passes on a tree no
    one locked; `npm ci` already refuses a package-lock.json out of step."""
    assert str(_workflow().get("env", {}).get("UV_LOCKED")) == "1"
    assert "npm ci" in _runs()


def test_a_deploy_hook_test_that_cannot_run_fails_the_gate() -> None:
    """tests/deploy/ skips without flock, jq or GNU stat, which would read green (#1028)."""
    assert str(_workflow().get("env", {}).get("GNUBIN_REQUIRED")) == "1"


def test_submodules_are_checked_out() -> None:
    """The pytest-vendored and bats-vendored hooks read the vendored submodule (#755).

    Full history too: at checkout's default depth 1 the submodules are shallow, and
    8 pin-ancestry tests (test_socraticode_*_parity, test_doc_sensitive_paths, ...)
    skip as "ancestry unverifiable" where a local run checks them (#727)."""
    (checkout,) = _uses("actions/checkout")
    assert checkout.get("with", {}).get("submodules") == "recursive"
    assert checkout["with"].get("fetch-depth") == 0, "shallow submodules skip pin checks"


def test_node_meets_the_engines_floor() -> None:
    engines = json.loads((REPO_ROOT / "package.json").read_text(encoding="utf-8"))
    floor = re.fullmatch(r">=(\d+)\.\d+", engines["engines"]["node"])
    assert floor, f"unexpected engines.node {engines['engines']['node']!r}"
    (node,) = _uses("actions/setup-node")
    major = str(node["with"]["node-version"])
    assert major.isdigit() and int(major) >= int(floor.group(1)), (
        f"node-version {major!r}: a major, at or above engines' {floor.group(1)}"
    )


def test_terraform_meets_required_version() -> None:
    provider = (REPO_ROOT / "infra" / "terraform" / "provider.tf").read_text(encoding="utf-8")
    floor = re.search(r'required_version\s*=\s*">=\s*(\d+)\.(\d+)"', provider)
    assert floor, "required_version is no longer a `>= X.Y` floor"
    (tf,) = _uses("hashicorp/setup-terraform")
    version = tuple(int(p) for p in str(tf["with"]["terraform_version"]).split(".")[:2])
    assert version >= (int(floor.group(1)), int(floor.group(2)))
    assert tf["with"].get("terraform_wrapper") is False, "the wrapper rewrites fmt's exit"


def test_triggers_are_prs_main_pushes_dispatch_and_a_weekly_main_run() -> None:
    """`gate` is required with strict off (#1025), so a PR merges while behind `main`:
    only a push run tests the merge commit, and `pr-merge.sh wait-main` waits on it
    before the pull into production. The weekly run catches drift outside the tree."""
    assert set(_triggers()) == {"pull_request", "push", "workflow_dispatch", "schedule"}
    assert _triggers()["push"] == {"branches": ["main"]}, "push: main only, no filter"
    (cron,) = [c["cron"] for c in _triggers()["schedule"]]
    assert cron.split()[2:4] == ["*", "*"] and cron.split()[4] != "*", "weekly, not daily"


def test_a_push_run_has_its_own_group() -> None:
    """GitHub keeps one pending run per group and cancels the older, whatever
    `cancel-in-progress` says. Keyed on the ref, two quick merges or a merge during the
    weekly run could cancel a merge commit's push run, and `wait-main` would hang on it
    (CannObserv/watcher#510). Non-PR runs key on event and commit; PRs on the number."""
    group = (_workflow().get("concurrency") or {}).get("group", "")
    assert group == (
        "gate-${{ github.event_name }}-${{ github.event.pull_request.number || github.sha }}"
    ), "PRs key on the number (superseded pushes cancel); every other run on its commit"


def test_every_pr_runs_the_gate() -> None:
    """No path filter. Replayed over the 151 PRs merged in the 90 days to 2026-11-06:
    3 were Markdown-only and all 3 changed a doc the unit suite reads
    (test_context_surface, test_doc_sensitive_paths, ...): 3 skips, 3 false skips.
    And `gate` is a required check (#1025): a PR a filter skips never reports it, so
    it stays BLOCKED."""
    assert not (_triggers().get("pull_request") or {}), "pull_request takes no filter"


def test_job_hygiene() -> None:
    assert _workflow().get("permissions") == {"contents": "read"}
    concurrency = _workflow().get("concurrency") or {}
    assert "pull_request" in str(concurrency.get("cancel-in-progress")), (
        "cancel superseded PR pushes only; a scheduled run on main finishes"
    )
    for job_id, job in _jobs().items():
        assert job.get("timeout-minutes"), f"{job_id}: no timeout-minutes"
        # GitHub's own update jobs report as `Dependabot`, and one failed on
        # every refresh for a week (#92); a gate failure must not read as that.
        assert "gate" in job.get("name", ""), f"{job_id}: name it as the gate"


def test_no_image_is_pulled_from_docker_hub() -> None:
    hub = []
    for where, image in _images():
        if _from_docker_hub(image):
            unread = " (can't tell from the file)" if _unreadable(image) else ""
            hub.append(f"{where}: {image}{unread}")
    assert not hub, f"{HUB_ADVICE}: {'; '.join(hub)}"


@pytest.mark.parametrize(
    ("image", "hub"),
    [
        ("node:22", True),
        ("postgres@sha256:" + "0" * 64, True),
        ("library/postgres:16", True),
        ("docker.io/library/postgres:16", True),
        ("index.docker.io/library/postgres", True),
        ("registry-1.docker.io/library/postgres", True),
        ("${{ matrix.image }}", True),  # unreadable: refused
        ("ghcr.io/owner/image:1", False),
        ("public.ecr.aws/docker/library/postgres:16", False),
        ("localhost/image", False),
        ("localhost:5000/image", False),
        ("ghcr.io/${{ github.repository }}:1", False),  # registry still readable
    ],
)
def test_docker_hub_references_are_recognised(image: str, hub: bool) -> None:
    """gate.yml pulls no image today, so the guard above passes on nothing: pin the
    reference grammar here, or a broken helper stays green until it is needed."""
    assert _from_docker_hub(image) is hub


def test_every_pull_site_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """container (string and mapping), services and `docker://` steps; an empty image
    pulls nothing."""
    jobs = {
        "a": {"container": "node:22", "services": {"db": {"image": "postgres:16"}}},
        "b": {"container": {"image": "ghcr.io/o/i"}, "services": {"x": {"image": ""}}},
        "c": {"steps": [{"uses": "docker://alpine:3"}, {"uses": "actions/checkout@v4"}]},
    }
    monkeypatch.setitem(globals(), "_jobs", lambda: jobs)
    assert _images() == [
        ("a.container", "node:22"),
        ("a.services.db", "postgres:16"),
        ("b.container", "ghcr.io/o/i"),
        ("c.uses", "alpine:3"),
    ]


def test_ci_is_db_free() -> None:
    """The integration and browser tiers stay local: the DB is DO-only (#579)."""
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "secrets." not in text
    assert "DATABASE_URL" not in text
