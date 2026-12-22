# power-map — Development

The dev loop, run from a worktree: worktree setup, the dev server, the mapping
project, a schema change against the test database, the Python client, JS and
Python linting, the pre-commit hooks, and the host's Claude Code runtime.
Service management, deploy and the timers are in [COMMANDS.md](COMMANDS.md); the
test tiers in [TESTING.md](TESTING.md).

---

## Development


Dev server runs on port 8001 with `--reload`. Always run from a git worktree — never the main checkout.
Accessible via exe.dev proxy at `https://power-map.exe.xyz:8001/`.

### Worktree setup (run once, right after `worktree-create.sh`)

```bash
bash scripts/worktree-setup.sh <worktree-path>   # default: current directory
```

Gives the worktree **its own** `.venv` (`uv sync --group browser --group seed --group mapping`)
and **its own** `node_modules` (`npm ci`, skipped when `node_modules/.bin` is already there), initialises
the `skills-vendor/` submodules, and symlinks the gitignored `.env` and
`data/cannabis_observer` from the main checkout. Refuses (exit 2) against the main checkout.

It also merges `.claude/settings.local.json` with `SOCRATICODE_AUTO_RESUME=off`,
`SOCRATICODE_WATCHER=off` and the co-index key copied from the main checkout's copy (#568).
On the shared store every checkout addresses the same collections, and a session's auto-resume
and watcher would write the worktree's branch into them: a worktree searches, only the main
checkout writes. An explicit `codebase_index` from a worktree is still a write; don't. Nothing
is written unless git ignores the path — the key is shared by every cohort VM.

Why each piece exists (first-run test parity, the JS toolchain, the shared-venv trap) →
[TESTING.md § Worktree test parity](TESTING.md#worktree-test-parity-450-482-554).

```bash
# Build --env-file flags (see COMMANDS.md § Environment)
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)

# Kill any existing dev server on 8001, then start fresh from your worktree
fuser -k 8001/tcp 2>/dev/null; sleep 1
uv run "${env_args[@]}" uvicorn src.api.main:app --host 0.0.0.0 --port 8001 --reload --log-config src/core/log_config.json

# Inject admin auth headers locally via mitmdump reverse proxy (port 3000 → 8001)
mitmdump \
  --mode reverse:http://localhost:8001 \
  --listen-port 3000 \
  --set modify_headers='/~q/X-Exedev-Email/admin@example.com' \
  --set modify_headers='/~q/X-Exedev-Userid/usr_local_dev'
```

### Mapping project (dbt-duckdb, #497)

The `mapping` group is synced by `worktree-setup.sh`. The models' tests build the
project against fixtures and run in the unit tier; the real-snapshot check needs
the store provisioned in that checkout:

```bash
uv run --group mapping pytest tests/core/ingestion/mapping        # fixture tier (~20 builds, ~60s)
uv run "${env_args[@]}" python -m scripts.pull_datasets            # provision the store …
uv run --group mapping "${env_args[@]}" python -m scripts.export_pm_tables   # … and the export
uv run --group mapping "${env_args[@]}" pytest tests/core/ingestion/mapping/test_real_snapshot.py -m integration
uv run --group mapping "${env_args[@]}" python -m scripts.build_desired_state # the operator run
uv run --group mapping "${env_args[@]}" python -m scripts.apply_desired_state # the dry run (#499); --execute is gated
```

`export_pm_tables` is read-only but connects (DSN echoed, `--test` available);
`build_desired_state` never opens a database; `apply_desired_state` reads live
Postgres and, only under `--execute` after a clean streak, writes. Runbooks:
`docs/RUNBOOK_DESIRED_STATE.md`, `docs/RUNBOOK_DIFF_APPLIER.md`.

### Applying a schema change during development

From a worktree, apply to the **test** database — the bare command targets production and
refuses to run here (#398):

```bash
bash scripts/apply-schema.sh --test
```

Uses `TEST_DATABASE_URL`, the same DB the integration suite applies the schema to
(`tests/conftest.py`). Production picks the change up at the next deploy (`docs/COMMANDS.md` § Deploy).

### Python client (#618)

`clients/python/` is generated from the published schema. After a version bump (then also
`npm install --package-lock-only`, #672) or any change to the public schema, run `uv run python -m scripts.regenerate_client` and commit its diff.
The drift test blocks the commit until you do. Never edit `generated/` by hand. Details:
[`clients/python/README.md`](../clients/python/README.md) § Development.

---

## JS Linting & Formatting


```bash
# Lint JS (ESLint)
npm run lint:js

# Auto-fix lint issues
npm run lint:js:fix

# Format JS (Prettier)
npm run format:js

# Check formatting without writing
npm run format:js:check
```

ESLint config: `eslint.config.js` (flat config). Targets: `src/static/admin/` (browser globals, `no-eval` warn) and `tests/js/` (`no-eval` off — intentional in IIFE test harness).

---

## Pre-commit hooks


Hooks run automatically on `git commit`. Covers: ruff, pytest (unit), ESLint, Prettier check, vitest.

Install from the main checkout only (#715). The hook is shared by every worktree and pins the
installing venv (`INSTALL_PYTHON`). Once a worktree's venv is deleted, the hook falls back to the
`pre-commit` on `PATH`, which `uv.lock` doesn't govern.

```bash
# Install hooks (once per clone, main checkout)
uv run pre-commit install

# Run all hooks manually against all files
uv run pre-commit run --all-files

# Run a single hook by id
uv run pre-commit run pytest --all-files
```

Hook ids: `ruff`, `pytest`, `pytest-vendored`, `bats-vendored`, `eslint`, `prettier`, `vitest`, `bats`, `shellcheck`

Ship gate: `bash scripts/pre-ship.sh` — bats (#1012), both a11y tiers on an admin diff (#740),
then the vendored gate → [TESTING.md](TESTING.md) § Ship gate.

---

## Linting


```bash
# Check
uv run ruff check .

# Fix auto-fixable issues
uv run ruff check --fix .
```

---

## Claude Code on this host (#542)

One runtime for every client: `/usr/local/bin/claude`, a root-owned link into `/usr/local/lib/claude/versions/<v>`. `~/.local/bin/claude` and each VS Code extension's bundled `native-binary/claude` link to it. Updates are manual and need root. The native installer never moves a `~/.local/bin/claude` that doesn't already point into its own `versions/`, so the user auto-updater is switched off (`DISABLE_AUTOUPDATER`).

```bash
bash scripts/claude-system.sh                             # dry run: layout + plan
sudo bash scripts/claude-system.sh --execute              # install latest, relink everything
sudo bash scripts/claude-system.sh --execute --version stable   # or a pinned X.Y.Z
```

The SessionStart hook `.claude/hooks/claude-canonical-check.sh` warns when any link drifts (an extension update unpacks a fresh bundled binary) or when the last successful `--execute` is over 14 days old. It never repairs, and it stays silent on hosts without `/usr/local/lib/claude/versions`. `--execute` refuses a downgrade (exit 1) and keeps the current and previous version: to roll back, `sudo ln -sfn /usr/local/lib/claude/versions/<prev> /usr/local/bin/claude`.

---

## Design & Planning

Where a design lands once `AGENTS.md` § Design & Planning says to brainstorm — project preferences over the defaults of `brainstorming` and `writing-plans`.

- **Design doc:** `docs/plans/YYYY-MM-DD-<topic>-design.md`, committed as `#<n> docs: add design doc for <topic>`. Goal, approved approach, key decisions with rationale, out of scope.
- **After approval:** `gh issue create` (summary, the design doc's path, scope), then `using-git-worktrees` for a feature branch.
- **Plan:** after a design, `writing-plans` isn't automatic (obra's `brainstorming` makes it the next step). Its own Phase 1 decides: multi-session work or work across subsystems gets a plan; otherwise straight to TDD.
