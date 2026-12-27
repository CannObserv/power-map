# scripts/deploy_hooks.sh — this repo's half of its release deploy (#1028).
#
# Sourced by scripts/deploy.sh, the deploying-releases core
# (gregoryfoster/skills#372), which is installed, never edited here. This file is
# the repo's own: its configuration, and its hooks. The contract, each hook's
# arguments and exit codes: skills/deploying-releases/references/hook-contract.md.
# Why each choice was made: docs/plans/2026-12-22-releases.md.
# tests/deploy/test_deploy_hooks.py runs every hook through the core.
#
# A hook runs in a subshell with errexit on, from the directory the core names.
# Return non-zero to refuse (before the switch) or fail (after it). It defines
# no other function: the core may one day take the name.
#
# Every variable below is read by the core, which sources this file, and sets the
# ones a hook reads: $build, $sha, $release.
# shellcheck shell=bash disable=SC2034,SC2154

# --- configuration -------------------------------------------------------------

PROJECT="power-map"
SERVICE_DIR=.
UNITS_DIR=infra

# The newest push run of gate.yml for the commit must pass. A public repo, so
# GitHub is read anonymously: 60 requests an hour, shared with every host behind
# the same outbound address, and with the drift check. If deploys are refused for
# that quota, CI_AUTH=token is the remedy.
CI=github
CI_AUTH=anonymous
CI_WORKFLOW=gate.yml
GITHUB_REPO="CannObserv/power-map"
CI_JOBS=("gate (pre-commit, DB-free)")

# The system interpreter, never uv-managed (a unit's ProtectHome= hides /home).
PYTHON=/usr/bin/python3.12
UV_WRAPPER=
SOURCE_DIRS=(src scripts)
IMPORT_MODULES=()
# The app's own reader: what /health and the admin's asset URLs report.
REVISION_PROBE='from src.core.revision import REVISION; print(REVISION)'
REQUIRED_ARTIFACTS=()

# The host's drop-ins, installed by hand (docs/COMMANDS.md § Service Management)
# and compared after every deploy. The same files are in infra/installed.toml and
# in pyproject.toml's drift table; tests/test_deploy_config.py holds them equal.
HOST_CONFIGS=(
  "needrestart.conf.d/power-map.conf=/etc/needrestart/conf.d/power-map.conf"
  "apt-preferences.d/90-power-map-origins.pref=/etc/apt/preferences.d/90-power-map-origins.pref"
  "sysctl.d/90-power-map-memory.conf=/etc/sysctl.d/90-power-map-memory.conf"
  "system.slice.d/90-power-map-memory.conf=/etc/systemd/system/system.slice.d/90-power-map-memory.conf"
  "tailscaled.service.d/90-power-map-oom.conf=/etc/systemd/system/tailscaled.service.d/90-power-map-oom.conf"
  "system.conf.d/zz-power-map-log-target.conf=/etc/systemd/system.conf.d/zz-power-map-log-target.conf"
)
DERIVED_CONFIGS=()
# A new unit is installed and named; enabling it is the operator's decision.
ENABLE_NEW=()
# A release is ~460 MB on a 19 GB root disk: live, the one it replaced, one more.
# An older build is rebuilt from git in seconds.
KEEP=1

# --- hooks -------------------------------------------------------------------

# In the release, as the deploy user, before it is made read-only. dbt, which
# power-map-desired-state.service runs, is in the `mapping` group: the core's own
# sync takes the main dependencies alone. The core's flags, for the core's reasons.
build_extra() {
  env -u UV_PROJECT_ENVIRONMENT -u VIRTUAL_ENV UV_PYTHON_DOWNLOADS=never \
    uv sync --locked --no-dev --group mapping --compile-bytecode --link-mode copy \
    --python "$PYTHON" --quiet
}

# In the release, once it is read-only and REVISION is written: everything a unit
# starts must import. The modules come from the release's own units, so a new
# timer is covered the day it is added. uvicorn's parent respawns a worker that
# dies at import for ever, so a unit would never say so itself.
post_build_check() {
  local modules
  mapfile -t modules < <(
    sed -nE 's/^ExecStart=.* python -m (scripts\.[A-Za-z0-9_.]+).*/\1/p' \
      "$UNITS_DIR/$PROJECT"*.service | sort -u
  )
  if ((${#modules[@]} == 0)); then
    note "no 'python -m scripts.<module>' in $UNITS_DIR's units: the import check has nothing to read"
    return 1
  fi
  .venv/bin/python -B -c \
    'import importlib, sys; [importlib.import_module(m) for m in sys.argv[1:]]' \
    src.api.main dbt.cli.main dbt.adapters.duckdb "${modules[@]}"
}

# Before migrate and the switch, on every deploy, a rollback to a kept release
# included: can the restarted app reach its database? A restart while it can't
# turns a degraded API into a down one (#748). The release's own script and venv,
# with the DSN from the host's env file as the units read it, never the caller's.
pre_switch_check() { # <target>
  env -u DATABASE_URL -u MIGRATIONS_DATABASE_URL \
    bash "$release/scripts/pre-restart-check.sh"
}

# Before the switch, while the old build still serves, so schema.sql is
# expand-only (docs/SCHEMA.md § Applying). schema.sql has no version of its own,
# and an older one puts old function and view bodies back: the last commit applied
# is recorded, and a commit it already contains is skipped (a rollback). As the
# deploy user, who can read the DSN, so there is no migrate@ unit.
# A database cutover deletes the record (docs/RUNBOOK_DB_MIGRATION.md).
migrate() { # <target>
  # POWER_MAP_STATE_DIR is a test seam. Production never sets it.
  local dir="${POWER_MAP_STATE_DIR:-/var/lib/power-map}" record applied=""
  record="$dir/schema_revision"
  if [[ ! -d "$dir" || ! -w "$dir" ]]; then
    note "$dir is missing, or $(id -un) can't write to it, so the schema's commit can't be recorded." \
      "Once: sudo install -d -o $(id -un) -g $(id -gn) -m 755 $dir"
    return 1
  fi
  if [[ -e "$record" ]]; then
    applied="$(<"$record")"
    if [[ ! "$applied" =~ ^[0-9a-f]{40}$ ]] ||
      ! git rev-parse --verify --quiet "$applied^{commit}" >/dev/null; then
      note "$record names no commit this checkout has ('$applied'), so whether $build is older than the" \
        "schema can't be told. Write the 40-digit commit last applied there, or delete it to apply $build's"
      return 1
    fi
    if [[ "$applied" != "$sha" ]] && git merge-base --is-ancestor "$sha" "$applied"; then
      note "the schema is at ${applied:0:12}, which contains $build: not applied"
      return 0
    fi
    if ! git merge-base --is-ancestor "$applied" "$sha"; then
      note "$build does not contain ${applied:0:12}, the commit whose schema is applied ($record):" \
        "applying it could undo that schema. Deploy a commit that has both"
      return 1
    fi
  fi
  env -u DATABASE_URL -u MIGRATIONS_DATABASE_URL \
    bash "$release/scripts/apply-schema.sh" --yes
  printf '%s\n' "$sha" >"$record.new"
  mv -f "$record.new" "$record"
  note "the schema is at $build ($record)"
}

# After the restart, per unit this deploy changed: 0 verified, 1 failed (the core
# switches back), 2 no check for this unit. /health proves the build and answers
# without the database; /ready proves the pool. A timer's unit has no check: an
# audit's exit code is about the data, not the build.
verify() { # <unit> <want>
  case "$1" in
    "$PROJECT.service")
      verify_http_health http://127.0.0.1:8000/health "$2" &&
        verify_http_health http://127.0.0.1:8000/ready "$2" '.status == "ok"'
      ;;
    *) return 2 ;;
  esac
}
