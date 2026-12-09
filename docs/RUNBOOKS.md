# power-map — Operational Runbooks

Data operations: the importer, the idempotent seeds, the role data-quality sweep
and the TTL prune. Every writer here is dry-run by default and needs `--execute`;
the resolver and target-echo rules that make that uniform are below, in
§"Operational scripts — dry run by default & target echo".

The recurring integrity audits live in `docs/AUDITS.md`, incident triage for an
unreachable database in `docs/RUNBOOK_DB_TRIAGE.md`, and the planned-cutover
checklist in `docs/RUNBOOK_DB_MIGRATION.md`.

---

## Import


```bash
# Build --env-file flags (see § Environment)
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)

# Dry run (#402) — runs the real pipeline, rolls it back, prints the summary
uv run "${env_args[@]}" python scripts/import_cannabis_observer.py \
    --orgs   data/cannabis_observer/Organizations.csv \
    --people data/cannabis_observer/People.csv \
    --roles  data/cannabis_observer/Roles.csv

# Commit — the default DATABASE_URL is PRODUCTION, from any directory
uv run "${env_args[@]}" python scripts/import_cannabis_observer.py \
    --orgs   data/cannabis_observer/Organizations.csv \
    --people data/cannabis_observer/People.csv \
    --roles  data/cannabis_observer/Roles.csv \
    --execute

# Also run address validation (requires ADDRESS_VALIDATOR_API_KEY)
uv run "${env_args[@]}" python scripts/import_cannabis_observer.py \
    --orgs   data/cannabis_observer/Organizations.csv \
    --people data/cannabis_observer/People.csv \
    --roles  data/cannabis_observer/Roles.csv \
    --validate-addresses --execute

# Options
#   --execute                   Commit (default is a dry run, rolled back)
#   --database-url DSN          Target another database (default: DATABASE_URL)
#   --apply-schema              Apply schema.sql first — fresh DB only; requires
#                               --execute. Prefer scripts/apply-schema.sh (#398).
#   --source-reliability FLOAT  Source reliability score (0.0–1.0, default: 0.8)
#   --imported-by STRING        Importer label (default: cannabis-observer-csv-import)
#   --validate-addresses        Also call /validate for deliverability confirmation
```

The target database is echoed (redacted) to stderr before the connection, so a
run is attributable in scrollback. A dry run parses addresses locally and never
calls address-validator (`local_addresses_only`, #402), so its address fields can
differ from a committed run's. Applying schema DDL was implicit before #402; it
is now opt-in, and `scripts/apply-schema.sh` is the door that carries the
production guards.

Defer an `--execute` run while address-validator is down. Each address row then
pays up to three refused attempts and 1.5 s of retry backoff before it falls back
(#589) — about 25 extra minutes per 1,000 rows — and still lands unstandardized,
marked `fallback: unavailable` in `field_confidence` for re-standardization (#595).
A 429 is different: the import waits out each `Retry-After` — up to 60 s a wait,
three retries — before it falls back the same way (#597).

---

## Seed BCP 47 / ISO 15924 lookup tables (after schema apply, idempotent)


```bash
# Build --env-file flags (see § Environment)
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)

# Populate bcp47_locales + iso15924_scripts from langcodes + pycountry.
# Idempotent — safe to re-run to pick up registry updates.
# Dry run (reports insert/update counts, writes nothing) without --execute:
uv run "${env_args[@]}" --group seed scripts/seed_locales_scripts.py

# Commit (#402 — the default DATABASE_URL is production):
uv run "${env_args[@]}" --group seed scripts/seed_locales_scripts.py --execute
```

To target the test database, use `scripts/sync-schema-to-do.sh` — it resolves
`TEST_DATABASE_URL` from `/etc/power-map/.env` itself and passes it through as
`--database-url`. `$TEST_DATABASE_URL` is **not** set in your shell by the
`--env-file` flags above; `uv run --env-file` populates the child process only.

Required after a fresh `apply_schema` on a brand-new DB. The FK on
`person_names.locale` / `.script` is active immediately, so any non-NULL
write fails until this script populates the lookup tables. `apply_schema`
logs a WARNING when either lookup table is empty.

---

## Seed jurisdictions from a pre-seed JSON file (idempotent)


Prerequisite: `apply_schema` must be run first so the `jurisdiction_relationship_types` seed
rows (including `is_fully_contained_by`) are present. Without it the script raises
`ValueError: Unknown relationship type`.

```bash
# Build --env-file flags (see § Environment)
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)

# Dry run — show counts, no DB writes
uv run "${env_args[@]}" python -m scripts.seed_jurisdictions data/cannabis_observer/2026_06_07-usa_wa-jurisdictions.json

# Execute — upsert jurisdictions + relationships and commit
uv run "${env_args[@]}" python -m scripts.seed_jurisdictions data/cannabis_observer/2026_06_07-usa_wa-jurisdictions.json --execute
```

Safe to re-run; upserts are idempotent.

---

## Retired cutover seeds (#502)


Two seeders served the #490 cutover and are gone. Recover either from git
history (`git log --diff-filter=D -- scripts/<name>.py`) rather than re-running
an old copy against today's schema.

- `scripts/seed_roles.py` (#263) replayed a WA role seed JSON. Legislative
  roles arrive through usa-wa's published `roles` dataset (#500).
- `scripts/seed_producer_crosswalk.py` (#495) seeded `producer_crosswalk` once
  from usa-wa's anchor export, resolving each PM id through merge history. The
  applier (#499) has been the table's writer since (`docs/SCHEMA.md` § Producer
  crosswalk).

---

## Role data-quality sweep (idempotent, #304)


`scripts/sweep_role_data_quality.py` — follow-on to #266, data-only; rules in its
docstring. Archive and typo rules touch only plain free-text roles (`role_type_id IS NULL
AND jurisdiction_id IS NULL`; match key `(org, lower(title))` = `uq_role_org_title`):

- **Archive non-role artifacts** — `Guest` / `Visitor or Guest`: assignments, then the
  role (never hard-deleted).
- **Normalize typo'd titles** — `RENAME_MAP` (`Principle` → `Principal`, +3 in #919).
  Renames in place, or on a `uq_role_org_title` collision **merges** through
  `merge_role_into`, the admin's own fold (#919: tombstones, re-homes, anchors
  re-pointed; loser notes carry).
- **Collapse line breaks** (#919) — as above; typed roles too, never jurisdictional.

Vocabulary calls (`Participant`, bare `Chairman`, `Ranking Democratic Member`) are out of
scope (#266). Idempotent. The dry run marks each title action `would_rename` or the
destructive `would_merge`, with its `rule` and `anchored` (a producer owns the title).

```bash
# Build --env-file flags (see § Environment)
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)

uv run "${env_args[@]}" python -m scripts.sweep_role_data_quality            # dry run
uv run "${env_args[@]}" python -m scripts.sweep_role_data_quality --execute  # commit
```

---

## Pull, build and apply the desired state (#496, #497, #499)


Moved to [`docs/RUNBOOK_DESIRED_STATE.md`](RUNBOOK_DESIRED_STATE.md): the
dataset pull, the three-step chain (export → `dbt build` → dry-run applier) and
the ownership manifest. The applier's entry kinds, verdicts, exit codes and
thresholds, the flip's flags, and the first production measurement are in
[`docs/RUNBOOK_DIFF_APPLIER.md`](RUNBOOK_DIFF_APPLIER.md).

---

## Tombstone + request-log TTL prune (issue #204)


`scripts/prune.py` deletes rows from **two** append-only tables, each
past **its own** retention window (`Retention` in `src/core/maintenance.py`, #502):

| Table | Flag | Default | What the window bounds |
|---|---|---|---|
| `deleted_entities` (bare-delete tombstones) | `--tombstone-retention-days` | 90 | How long a deleted id answers `410` before `404` (`docs/PUBLIC_API.md` § Retired ids) |
| `api_request_log` (#260) | `--request-log-retention-days` | 90 | The request log's PII footprint (`docs/CONVENTIONS.md`) |

**Merge tombstones (`merged_into` set) are exempt at any age (#607):** they drive
the detail GETs' `410` + `merged_into`, so a merge stays followable for good. One
row per merge, so the table stays small. The installed unit names no window, so
the defaults govern; the #495 104-day hold was released in #502, and the outbox's
window went with the outbox (#651).

Manual run:

```bash
# Build --env-file flags (see § Environment)
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)

# Dry run — count each table's eligible rows
uv run "${env_args[@]}" python -m scripts.prune

# Execute — delete (optionally override one table's window)
uv run "${env_args[@]}" python -m scripts.prune --execute
uv run "${env_args[@]}" python -m scripts.prune --execute --request-log-retention-days 30
```

Scheduled (production): a daily systemd timer runs `--execute`. Install / update:

```bash
sudo cp infra/power-map-prune.service infra/power-map-prune.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now power-map-prune.timer

# Inspect
systemctl list-timers power-map-prune.timer   # next/last run
sudo systemctl start power-map-prune.service   # run once, now
sudo journalctl -u power-map-prune -f          # logs (rows pruned per run)
```

## Address re-standardization sweep (#595)


`scripts/restandardize_addresses.py` retries addresses saved while address-validator
was down (`standardization_status='unavailable'`; the values and the merge rule are in
`docs/SCHEMA_VALIDITY.md` § Address standardization provenance). It never selects
`declined` (a curator's "Keep my input"), `rejected` or `no_result`. Needs
`ADDRESS_VALIDATOR_API_KEY` (exit 2 without it).

**It is also the on-demand audit.** Every run prints counts per status and the oldest
`unavailable` row's age, and **exits 3** when that age passes 3 days. The age is time
stuck: a retry that comes back with an unchanged status writes nothing, so
`standardization_checked_at` records when the status was decided (#797). No timer: no
address has been written since the 2026-06-15 import. Revisit once a producer or the
admin writes addresses again (a timer needs a co-status monitor, #566).

```bash
# Build --env-file flags (see § Environment)
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)

# Dry run — calls the validator (read-only), reports each outcome + merges, writes nothing
uv run "${env_args[@]}" python -m scripts.restandardize_addresses

# Execute — one transaction per address
uv run "${env_args[@]}" python -m scripts.restandardize_addresses --execute

# Opt-in statuses: after a local_only import, or once the validator covers a country
uv run "${env_args[@]}" python -m scripts.restandardize_addresses --status local --limit 20
```

A run inside address-validator's 00–06 UTC maintenance window writes no form: those
rows stay `unavailable`, and their age keeps counting. The `unavailable -> unavailable`
tally line says how many of this run's retries failed again.

Candidates go oldest `standardization_checked_at` first, ties by `id`. Since a failed
retry writes nothing, it keeps its place: under `--limit N`, the same N stuck rows head
every run, and rows behind them wait. Raise `--limit` past the stuck count (the status
counts give it) to reach them. This bites the opt-in statuses most: a `--status
unsupported` run re-asks the same rows until the validator covers their country.

## Org-kind and role-type suggestions (#877, #303)

`scripts/classify_suggestions.py` records suggestions; it never sets a kind (the admin Kind panel and bulk accept do). Each run also covers role types, Jev only with `JEV_ROLE_SUGGESTIONS_ENABLED` on too (`docs/SCHEMA.md` § role types).
- `--source rules`: an org's identifier-implied kind (`entity_identifier_types.implies_org_kind_id`), written only when it changed. Run after a deploy that changes the rule seed, and after bulk identifier changes.
- `--source all`: the drain. Rules, then TypeSafe Jev for the active orgs with no answer from the pinned model, at most `--limit` (default `JEV_MAX_PER_RUN`). The dry run prints the backlog and an estimate of input tokens. `--reask-ids FILE` asks again about those org ids, skipping any an operator decided. Changing `JEV_MODEL` needs no flag: the new model has its own backlog.

```bash
uv run "${env_args[@]}" python -m scripts.classify_suggestions --source rules            # dry run: counts by kind
uv run "${env_args[@]}" python -m scripts.classify_suggestions --source rules --execute  # write (supervised)
uv run "${env_args[@]}" python -m scripts.classify_suggestions --source all              # backlog, est. tokens
uv run "${env_args[@]}" python -m scripts.classify_suggestions --source all --execute    # drain (supervised)
```

**Bulk accept** (`scripts/accept_classification_suggestions.py`, phase 3, design D7) sets kinds, as `--operator`, through `record_decision`. It leaves alone any org with a manual row (a Clear included). It accepts a rules kind unless Jev answers otherwise (decision C), and a Jev kind at or above the threshold on a kind in `classification.TRUSTED_JEV_KINDS` for its model. Everything else waits for review, counted by reason, on Entities › Kind review (`docs/ADMIN_PANELS.md`); rerun when the dashboard's *ready* count grows. The dry run prints names only in the skim list (rules acceptances outside `legislature`, with gold labels): post aggregates. `--execute` refuses while Jev's backlog is nonzero unless `--allow-unanswered`, and while a drain holds the lock (it plans and accepts under it).

```bash
uv run "${env_args[@]}" python -m scripts.accept_classification_suggestions --field org_kind --operator EMAIL            # dry run
uv run "${env_args[@]}" python -m scripts.accept_classification_suggestions --field org_kind --operator EMAIL --execute  # supervised
```

**Role types:** `--field role_type` (#303), per slug, with D3's title fixes; the rules and refusals are in the script's docstring. The rest wait on Entities › Type review.

**Double roles** (#876): `scripts/split_double_roles.py` splits "Founder & CEO"-style roles into one role per office: worksheet → review → dry run → `--execute`; the procedure and rules are in its docstring. Worksheets under `data/split-876/` (ignored); post counts.

**Configuration** (`/etc/power-map/.env`, read at call time; the service needs a restart to see a change): `JEV_SUGGESTIONS_ENABLED` (1/true/yes to call Jev; off by default), `TYPESAFE_API_KEY`, `JEV_MODEL` (default `jev-1.14.0`), `JEV_CONFIDENCE_THRESHOLD` (0.7), `JEV_MAX_PER_RUN` (2000). One org per request, so production asks exactly the question the gold set scores (`src/core/org_kind_question.py`; changing its text or a kind's `description` means re-scoring).

**Three runners, one drain.** The API's in-process drainer (each worker, woken on org creation with a 5 s debounce, else every 15 min, at most 50 orgs; never checks in), this CLI, and `power-map-classification.timer` (daily, `--source all --execute --origin timer --limit 200`). The timer is the dead-man: it waits up to 60 s for a drain already running (else logs "skipped"), its DB connect and Jev calls ride out a blip on the #833 budget, and it exits 3 (`jev_failed`) on a permanent Jev failure (no key, a 4xx, a malformed reply, another model answering) or when Jev has failed with no stored answer for 48 h. co-status monitor `co-power-map-classification` (CannObserv/status#144).

Install the timer:

```bash
sudo cp infra/power-map-classification.service infra/power-map-classification.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now power-map-classification.timer
sudo journalctl -u power-map-classification -f
```

## Operational scripts — dry run by default & target echo (#402)


`DATABASE_URL` comes from `/etc/power-map/.env` and resolves to **production**
from any directory — main checkout, worktree, anywhere on the VM. Nothing about
a `scripts/…` invocation signals that. Two rules follow, and they are separate
concerns: the gate stops an unintended write, the echo makes an intended one
attributable afterwards.

**Every script that writes gates the write behind `--execute`.** The bare
invocation is read-only and reports what would change. #398 fixed
`apply-schema.sh`, the one script that wrote unconditionally; #402 found two
more (`import_cannabis_observer.py`, `seed_locales_scripts.py`) and closed
them. The convention was believed universal before that and was enforced by
nothing — #399's AST sweep is what makes it stop depending on memory.

**Every script echoes its target before connecting**, via `add_dsn_args()` +
`resolve_dsn()` from `scripts/_dsn.py`:

```
target: co_pm_db_production_user@co-pm-db-1-….ondigitalocean.com:25060/co_pm_db_production (production)
```

The label is derived by matching `(host, port, dbname)` — **not** the DSN
string. Production is reached as two different users (`DATABASE_URL` as the app
user, `MIGRATIONS_DATABASE_URL` as the migrations user); string equality would
label a migrations DSN `unknown`. Anything unmatched is
`unknown — assume production`, never `test`: the consequence of guessing wrong
runs one way.

The uniform flags (#399):

| Flag | Effect |
|---|---|
| *(none)* | `DATABASE_URL` — production |
| `--database-url DSN` | that DSN |
| `--test` | `TEST_DATABASE_URL`; **hard-errors when unset** — never falls back to `DATABASE_URL`, which would be a production write dressed as a test write |

**Resolve last.** The echo means "about to connect", so `resolve_dsn` goes
*after* any input validation that can abort the run — otherwise the journal
records a database the run never opened, which is the false attribution the
echo exists to prevent. `check_api_anomalies` extends this to its
`threshold <= 0` short-circuit: a disabled run resolves nothing.

Passing `--test` and `--database-url` together is an error, not a precedence
rule. A script whose target flags are domain-named (`audit_schema_constraint_parity`
takes `--target-url` / `--reference-url`) uses `default_dsn()` for the default
and calls `echo_target(..., role=…)` per connection, so each gets its own line.

**Every script builds its parser with `build_parser(__doc__)`** from
`scripts/_dsn.py` (#509). A bare `argparse.ArgumentParser(description=__doc__)`
lets argparse **reflow** the docstring, so a `Usage:` block and an
`Exit codes:` list arrive in `--help` as one paragraph — destroying the
invocation examples, which are the part an operator opened `--help` for.
`build_parser` sets `formatter_class=argparse.RawDescriptionHelpFormatter` and
passes through `prog`, `epilog` and the rest, so complying is shorter than not.

Four scripts legitimately pass something else and are out of scope: a one-line
literal (`check_egress_ip`, `check_ready`, `import_cannabis_observer`) or the
docstring's first line only (`seed_442_historical_parties`) — a single line has
no structure to destroy. The sweep is scoped to `description=__doc__` for that
reason rather than carrying an exemption list.

`redact_dsn()` drops the password *and* the query string, and returns `None`
for anything that is not a parseable URL. **Callers never fall back to printing
the raw string**: `urlparse` hands back a libpq keyword/value DSN
(`host=… password=…`) with the credentials in `path`, so a "best effort" echo
would put the password in the journal. An absent database name renders `?`.

Two shapes of dry run, both legitimate:

| Shape | Used by | Note |
|---|---|---|
| Read-only preview | `seed_locales_scripts.py`, the `audit_*` scripts | Classify against current state; write nothing |
| Real work, rolled back | `import_cannabis_observer.py` | The summary printed is the summary `--execute` produces |

The rolled-back shape has one trap: **side effects outside the transaction do
not roll back.** The importer parses addresses locally on a dry run
(`ImportConfig.local_addresses_only`) rather than spending the rate-limited
external validator's quota on a run that changes nothing — standardization
fires whenever `ADDRESS_VALIDATOR_API_KEY` is set, independent of
`--validate-addresses`, so that flag is the only lever. The cost is that
address fields in a preview may differ from a committed run; the dry-run notice
says so.

Schema DDL is never implicit. `scripts/apply-schema.sh` owns applying
`schema.sql` and carries the #398 production guards; the importer's
`--apply-schema` is opt-in and requires `--execute`, because DDL inside a run
about to be rolled back would be a lie.

All three rules are enforced by `tests/scripts/test_dsn_sweep.py`, an AST sweep
over every `scripts/*.py`: it connects ⇒ goes through `_dsn.py`; nobody reads
`DATABASE_URL` directly; write SQL ⇒ declares `--execute`. **It has no
allowlist** — an exemption set is a place for a live script to hide. If a new
script genuinely cannot comply, change the sweep with a reason in the diff.

`apply-schema.sh` deliberately keeps its **own copy** of the redaction logic
rather than importing `_dsn.py` — it runs as `ExecStartPre` on the systemd
unit, where an import failure would mean a failed production restart. The two
copies are pinned in agreement by
`tests/scripts/test_dsn.py::test_redaction_matches_apply_schema_sh`.

---

## Completed runbooks

One-off migrations and backfills already run against production are archived in
`docs/archive/RUNBOOKS_COMPLETED.md` — kept verbatim for provenance, excluded from
the live context surface. Nothing there is pending.
