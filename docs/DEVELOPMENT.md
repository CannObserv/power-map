# power-map — Development

The dev loop, run from a worktree: worktree setup, the dev server, the mapping
project, a schema change against the test database, the Python client, JS and
Python linting, the pre-commit hooks, the doc-check path list, and the host's Claude
Code runtime.
Service management, deploy and the timers are in [COMMANDS.md](COMMANDS.md); the
test tiers in [TESTING.md](TESTING.md).

---

## Development


Dev server runs on port 8001 with `--reload`. Always run from a git worktree — never the main checkout.
Accessible via exe.dev proxy at `https://power-map.exe.xyz:8001/`.

**All development work must be done in a git worktree** — never edit the main checkout directly. After teardown, run `git worktree prune`. Sole exemption (#505): a **spike** — a read-only or throwaway probe answering a feasibility question, keeping no code. Keeping anything re-classifies the task, and that lands in a worktree.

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
[§ Worktree test parity](#worktree-test-parity-450-482-554).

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

## Worktree test parity (#450, #482, #554)

Why `scripts/worktree-setup.sh` provisions what it does; the command and its list are in
§ Worktree setup above. Besides its own `.venv` and the SocratiCode settings, it
initialises the `skills-vendor/` submodules, symlinks `data/cannabis_observer`, and installs `node_modules`.

The rest exist so a worktree's first test run matches the main checkout's (#482).
`git worktree add` populates tracked files only: the submodule directories arrive empty, so
the vendored-driver guards skip (red banner) and `test_vendor_skills.py`'s happy-path
tests fail by design; `data/cannabis_observer` is absent, so
`test_seed_jurisdictions.py::test_load_seed_file_actual_wa_file` skips — a pass fewer
than main on an identical tree. All three are non-fatal warnings when the source
is unreachable, because a briefed baseline count is only useful if the provisioning is not
the variable.

`node_modules` is the JS half of the same argument, and it fails harder (#554): `vitest`,
`bats`, `eslint` and `prettier` are all devDependencies resolved through
`node_modules/.bin`, so an unprovisioned worktree does not report a skip — its first
`git commit` is **refused**, `vitest: not found`, exit 127, after the work is done and the
suite is green. (`eslint` and `prettier` are gated on `\.js$`, so a JS-touching commit is
refused before `vitest` is reached at all.) A worktree under
`<main>/.worktrees/` can look exempt because `npm run` prepends `node_modules/.bin` for
every *ancestor* directory and borrows the main checkout's; that is the shared-mutable-
environment trap below in another costume, and it disappears the moment `WORKTREE_ROOT`
points outside the repo. `npm ci` rather than `npm install` for the reason `uv sync` beats
`uv run`: lockfile-exact, not re-resolved.

`worktree-create.sh` (vendored skill) links a new worktree's `.venv` at the main checkout's.
A `uv run` in either reinstalls the project, so a shared venv gets its version metadata
restamped to the other's mid-suite, and a bare `uv sync` prunes the opt-in groups outright
(#450). With a warm uv cache the per-worktree sync takes under a second and hardlinks into
`~/.cache/uv`, so the link never paid for the shared mutable state. Production is out of
reach either way: it runs each release's own venv (#1028).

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

## Sensitive-path list and its advice (#488, #510/#540)

`.skills/doc-sensitive-paths` is this repo's replacement for the built-in `SENSITIVE_PATHS` in `shipping-work/scripts/doc-check.sh` (Step 1.5) — one path per line, blank lines and `#`-comments ignored, same grammar as `.skills/import-targets`. It **replaces** the defaults wholesale; five of those twelve (`CHANGELOG.md`, `alembic/versions/`, `deploy/`, `src/models/`, `.env.example`) describe a layout this service does not have.

- Entries match whole path **segments** at any depth (upstream skills#252), so `scripts/` also reaches `tests/scripts/`. Over-matching is the cheap failure for a gate that exits `1` and asks a human to look; the under-match it replaced printed as a clean green. Do not re-anchor.
- A list where **no** entry matches a tracked file exits `2`; dead entries on a green run print as a note. `tests/test_doc_sensitive_paths.py` is the ratchet: every entry must match a tracked file, each documented tree must stay covered, and the pin must contain skills#252 (below it the file is ignored in silence).
- `docs/` and `tests/` are deliberately absent — a doc edit is not a signal to check the docs, and TDD means every branch touches `tests/`, which would make the gate constant.
- The guard also mirrors the vendored `path_matches` in Python so an entry can be checked the way the gate will check it, and corroborates that mirror against the vendored source. A miss there is an upstream refactor to re-anchor against — never a reason to edit `skills-vendor/`.

`.skills/doc-sections` is the other half: the advice printed on a hit. The two files resolve **independently** and each replaces its defaults wholesale, so tailoring one alone is a supported state — the gate prints the other's defaults and names which half is still its own. #496 and #529 shipped that way, and their advice named sections #405/#407 had removed, not the doc that owed the edit.

- **Every line prints on every hit** — `doc-check.sh` has no per-path routing. So each line leads with its *paths*, docs following, and the file stays at ten lines rather than one per doc: advice nobody reads fails the same way as advice written for another repo.
- `tests/test_doc_sensitive_paths.py` guards it: every doc named must be tracked (a glob must match one), every line must name a doc, and each sensitive-path family must have somewhere to send a reader. The first is what the #407 split would otherwise break in silence.
- Empty or unreadable exits `2` rather than falling back, so a broken tailoring cannot silently revert.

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
