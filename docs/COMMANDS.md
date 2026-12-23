# Common Commands

Everyday commands: setup, env files, provisioning, deploy and the scheduled timers.
The dev loop — worktree setup, the dev server, linting, pre-commit hooks — is in
[DEVELOPMENT.md](DEVELOPMENT.md). Test commands are in `docs/TESTING.md`; one-off seeds, backfills,
migrations in `docs/RUNBOOKS.md` and the scheduled audits and guards in `docs/AUDITS.md` and `docs/GUARDS.md`.

---

## Setup


```bash
# Install Python dependencies (creates .venv automatically)
uv sync

# Install Node dependencies
npm install

# Install git pre-commit hooks (runs ruff, pytest, ESLint, Prettier, vitest on every commit)
uv run pre-commit install
```

Database: DO managed PostgreSQL for production, dev and tests; no local server is supported (#576, #579). `/etc/power-map/.env` and the cluster CA beside it, `do-ca.crt`, come from `bash scripts/write-db-secrets.sh` (§ Provisioning step 4); TLS, roles, rotation → `docs/RUNBOOK_DB_TRIAGE.md`.

---

## Environment


Two env files; both feed `uv run` via `--env-file`. uv has a proper dotenv parser and respects key/value quoting, unlike `cat … | xargs`. The flags are gated on existence because uv errors hard on a missing `--env-file`.

```bash
# Build --env-file flags once; reuse across uv run invocations below
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)
uv run "${env_args[@]}" <cmd>
```

Later files win on conflicting keys.

Plain shell: `source scripts/load-env.sh`. `gh` token, version floor, REST fallback: `skills/using-github-cli/SKILL.md` (#1006).

### Environment Variables

| File | Owner | Contents |
|---|---|---|
| `/etc/power-map/.env` | root:exedev (640) | `DATABASE_URL`, `MIGRATIONS_DATABASE_URL`, `TEST_DATABASE_URL`, `ADDRESS_VALIDATOR_API_KEY`, `ADDRESS_VALIDATOR_RUN_VALIDATION` (default false; true → calls `/validate` for validation status, false → `/standardize` only), `ADDRESS_VALIDATOR_BASE_URL` (optional; defaults to `https://address-validator.exe.xyz:8000`; override to point at dev server on port 8001), `DB_POOL_MIN_SIZE` (default 2), `DB_POOL_MAX_SIZE` (default 5; tune per DO tier connection limit), `API_REQUEST_LOG_MAX_PENDING` (optional; default 50; soft cap on in-flight fire-and-forget `api_request_log` capture writes before shedding — #290; tune relative to `DB_POOL_MAX_SIZE`; `0` disables capture entirely), `RATE_LIMIT_READ_PER_S` / `RATE_LIMIT_READ_BURST` / `RATE_LIMIT_WRITE_PER_S` / `RATE_LIMIT_WRITE_BURST` (optional; defaults 2/120/1/60; per-key token buckets on the public API — #292; read = GET/HEAD + read-semantic POSTs (`identify`, `identify-batch`, `verify`, `verify-batch`, `embeddings/presence`, `orgs/batch-get`) — routes declare `openapi_extra={BUCKET_EXTRA_KEY: "read"}` and `src.api.main` installs the derived path set at app build (#310); per-worker, so effective ceiling ≈ workers × rate; refill ≤ 0 disables that bucket), `API_KEY_LAST_USED_DEBOUNCE_S` (optional; default 60; min seconds between `api_keys.last_used_at` stamps per worker — #292; `0` stamps every request), `API_ANOMALY_HOURLY_THRESHOLD` (optional; default 5000; requests per key per hour at/above which the hourly anomaly check WARNs — #294; deliberately below the ~14.4k/hr rate-limit ceiling so near-ceiling runaways are caught; `<= 0` disables the check and the admin hot-row highlighting), `PARITY_REFERENCE_URL` (optional; reference DB for the daily schema-parity audit — #315/#331; falls back to `TEST_DATABASE_URL`; point at a scratch DB built from empty for a gold-standard run; keep it on prod's PG major, else the version-sensitive kinds self-skip) |
| `.env` (repo, gitignored) | developer | `GH_TOKEN` — never loaded by a production unit (#724) |

`POWER_MAP_ENV_FILE` (optional, **test-only**, #398) redirects where `apply-schema.sh` reads its
DSN fallback from, so the guard tests never see the real `/etc/power-map/.env`. Never set it in
production.

---

## Provisioning


One-time setup for the DO managed PostgreSQL cluster (`co-pm-db-1`, sfo3). State is stored in the `co-pm-spaces-1` DO Spaces bucket.

### Prerequisites

- `terraform` ≥1.9 installed (see <https://developer.hashicorp.com/terraform/install>)
- `infra/terraform/terraform.tfvars` and `infra/terraform/backend.hcl` — both gitignored, both **rebuilt from `/etc/power-map/.env`** by `uv run python -m scripts.write_terraform_credentials` (#409). Never hand-write them.
- `jq`, `psql`, `python3`, `openssl` on PATH (used by `write-db-secrets.sh`)

### First-time provisioning

```bash
# 0. Rebuild the two gitignored credential files from /etc/power-map/.env (#409).
#    Reads the live Trusted Sources from the DO API, so allowed_external_ips
#    matches reality rather than a guess. Writes 0600; logs paths, never values.
uv run python -m scripts.write_terraform_credentials

# 1. Initialise Terraform with the Spaces backend (run once per checkout)
terraform -chdir=infra/terraform init -backend-config=backend.hcl

# 2. Preview — confirm 8 resources: vpc, cluster, 2 databases, 3 users, firewall
terraform -chdir=infra/terraform plan

# 3. Apply (~5 min; cluster creation dominates)
terraform -chdir=infra/terraform apply

# 4. Write credentials to /etc/power-map/.env and apply database- and schema-level
#    grants. A `_doadmin_monitor does not exist yet` WARNING: re-run once DO creates it.
bash scripts/write-db-secrets.sh

# 5. Install extensions on both DBs; apply schema + seeds to the test DB
bash scripts/sync-schema-to-do.sh

# 6. First release: applies the schema, links live, installs the units (§ Deploy)
sudo install -d -o root -g root -m 755 /srv/power-map
sudo install -d -o exedev -g exedev -m 755 /var/lib/power-map
scripts/deploy.sh --no-restart

# 7. Seed BCP 47 / ISO 15924 lookup tables (once per fresh DB; needs step 6)
#    Writes; omit --execute to preview first (#402)
uv run --env-file /etc/power-map/.env --group seed scripts/seed_locales_scripts.py --execute

# 8. Enable the API (and each timer, § Scheduled timers), then prove the build
sudo systemctl enable power-map
scripts/deploy.sh --verify "$(cat /srv/power-map/live/REVISION)"
```

This builds an **empty** production DB. Disaster recovery is a restore of `co-pm-db-1` from DO's managed backups, not these steps (runbook: #582).

### Re-running after infrastructure changes

```bash
terraform -chdir=infra/terraform apply
bash scripts/write-db-secrets.sh   # if credentials changed
```

### Credential custody (#409)

The two terraform files are **derived**, never authored. Their source of truth is
`/etc/power-map/.env` (root-owned, `0640`, group `exedev`), beside the database
credentials:

| Secret in `/etc/power-map/.env` | Lands in | As |
|---|---|---|
| `DO_API_TOKEN` | `infra/terraform/terraform.tfvars` | `do_token` |
| *(read from the DO API)* | `infra/terraform/terraform.tfvars` | `allowed_external_ips` |
| `DO_SPACES_KEY` | `infra/terraform/backend.hcl` | `access_key` |
| `DO_SPACES_VALUE` | `infra/terraform/backend.hcl` | `secret_key` |

Rebuild both at any time — idempotent, `0600`, secret values never logged:

```bash
uv run python -m scripts.write_terraform_credentials              # live allowlist from the DO API
uv run python -m scripts.write_terraform_credentials --allowed-ips 1.2.3.4,5.6.7.8   # explicit
```

`scripts/write-db-secrets.sh` preflights all three artefacts and exits 2 with this
pointer rather than failing inside `terraform output`. **Remote state lives in the
`co-pm-spaces-1` Spaces bucket and is not at risk from losing these files** — they
are only the keys to reach it. Losing them in 2026-08 cost console-only allowlist
edits (which then drift) and a blocked credential rotation, not data.

---

## Service Management


Production runs on port 8000 under systemd.

```bash
# Status
sudo systemctl status power-map

# Restart the live release, for an env change — code ships by § Deploy. The check
# refuses (exit 3) while the DB is unreachable (#748)
cd /srv/power-map/live && bash scripts/pre-restart-check.sh && sudo systemctl restart power-map

# Tail logs
sudo journalctl -u power-map -f

# Quick health check (#343) — liveness (process up) + readiness (DB pool);
# exit non-zero on failure via -f. /ready 503 body carries a reason slug:
# no_pool | pool_timeout | db_error.
curl -fsS localhost:8000/health && curl -fsS localhost:8000/ready

# Units: a deploy installs the ones that differ (§ Deploy). The host files below are by hand.

# Host memory config (#541) — host-wide, affects every co-tenant process
sudo install -Dm644 -t /etc/systemd/system/system.slice.d infra/system.slice.d/90-power-map-memory.conf
sudo systemctl daemon-reload
cat /sys/fs/cgroup/system.slice/memory.low       # expect 536870912
sudo install -m644 -t /etc/sysctl.d infra/sysctl.d/90-power-map-memory.conf
sudo sysctl --system
sudo install -Dm644 -t /etc/systemd/system/tailscaled.service.d infra/tailscaled.service.d/90-power-map-oom.conf
sudo systemctl daemon-reload && sudo systemctl restart tailscaled   # adj applies at start; DNS blips
cat /proc/$(pgrep -xo tailscaled)/oom_score_adj   # expect -950

# needrestart list-only (#574) — before any apt run; apt's hook restarts services otherwise
sudo install -m644 -t /etc/needrestart/conf.d infra/needrestart.conf.d/power-map.conf
sudo needrestart -m u -r l -b   # expect "Disabling Ubuntu mode, ..." (only the conf prints it)
sudo apt-get purge -y earlyoom   # retired (#588); a no-op where it was never installed
sudo install -m644 -t /etc/apt/preferences.d infra/apt-preferences.d/90-power-map-origins.pref

# Persistent journal (#944, provisioner#3): the Feb-2026 image masks the flush, so
# journald stays in /run and a reboot erases the boot that went down. Unmask, as
# address-validator#241 and wslcb#186 did; it is static (sysinit.target), no enable.
# The cap is the cohort's 512M (zz-cannobserv-journal.conf); infra-drift flags a re-mask.
sudo systemctl unmask systemd-journal-flush.service && sudo journalctl --flush
journalctl --list-boots | tail -2   # after the next reboot: expect two boots

# systemd's own messages in the journal (#1028): the image logs them to the console, which
# hides why a unit failed. The drop-in is for the next boot; `log-target` sets it now.
sudo install -Dm644 -t /etc/systemd/system.conf.d infra/system.conf.d/zz-power-map-log-target.conf
sudo systemctl log-target journal-or-kmsg
systemctl log-target   # expect journal-or-kmsg; plain `journal` right after a boot is fine
```

`power-map.service`'s `MemoryLow=` is only as good as `system.slice`'s: cgroup2 here is
mounted without `memory_recursiveprot`, so the slice must claim at least the sum of its
children's `MemoryLow=` — raise the drop-in when a unit adds one
(`tests/test_infra_host_memory.py` fails until you do). No swap, by decision: the 64 MiB
atomic reserve closes the failure mode without it.

The kernel OOM killer is the only killer; earlyoom was retired (#588; why: the module
docstring of `tests/test_infra_host_memory.py`). `tailscaled` answers every DNS lookup
since #568 (the DB host's too), so a drop-in ranks it below the API. Measured from `oom_score`
on 2026-12-03: the exedev `systemd --user` and `(sd-pam)` (`oom_score_adj` 100), then the
session (`claude`, `node`, `code-…`, at 0), then `systemd-timesyncd`, `cron`, `journald` and the
rest, then the API (`-900`), then `tailscaled` (`-950`). Only `exe-init` sits at -1000.

Sessions rank first, the order #588 wanted, because exe.dev's 2026-12-02 bundle (`exe-init`
be81182, live since that day's reboot) starts them at 0 (#586, fixed upstream). Older builds
started them at -1000, where the OOM killer never looks. This block in `~/.profile` raised them
from 2026-09-29 and stays as a guard; it is home-directory state, so a rebuilt VM re-adds it
verbatim (revert: `~/.profile.pre-586`):

```sh
# CannObserv/power-map#586/#946: docs/COMMANDS.md § Service Management.
case "$(cat /proc/$PPID/comm 2>/dev/null)" in
exe-init | sshd | sshd-session)
    : "${POWER_MAP_LOGIN_OOM_ADJ:=$(cat /proc/$$/oom_score_adj 2>/dev/null)}"
    export POWER_MAP_LOGIN_OOM_ADJ ;;
esac
if [ "$(cat /proc/$$/oom_score_adj 2>/dev/null)" = -1000 ]; then
    echo 0 > /proc/$$/oom_score_adj 2>/dev/null
fi
```

It first records exe.dev's value in `POWER_MAP_LOGIN_OOM_ADJ` (#946), only in a shell exe.dev
spawned. `tests/test_infra_host_memory.py` fails if the record is ever -1000 again, and pins the
block to the live file. Measure from a fresh `ssh power-map.exe.xyz` login: a VS Code reconnect
can reuse a server started long before.

Read the live order from `/proc` (`comm` only, never the cmdline):
`for d in /proc/[0-9]*; do a=$(cat $d/oom_score_adj 2>/dev/null) && [ "$a" != -1000 ] && echo "$(cat $d/oom_score) $a $(cat $d/comm)"; done 2>/dev/null | sort -rn | head`

### Tailnet (#568)

Joined 2026-09-28 as `power-map` on `cannobserv.org.github`, single tag `tag:power-map`, no
Tailscale SSH. Outbound only: the ACL grants `tag:power-map → tag:index:6333,11434` (co-index,
the shared SocratiCode store), and nothing lists `tag:power-map` as a destination — the API is
served through the exe.dev proxy. Joining pattern and key hygiene: CannObserv/replicator
`docs/reference/tailscale.md` (the key reaches `tailscale up` as `--auth-key=file:`, never argv).

`--accept-dns` rewrote `/etc/resolv.conf` to MagicDNS (original kept at
`/etc/resolv.pre-tailscale-backup.conf`), so **every** lookup, the DB host's included, now goes
through `tailscaled` — hence its OOM drop-in above, and the triage row in
`docs/RUNBOOK_DB_TRIAGE.md`. That is cohort parity, not an exception: every node runs
`CorpDNS: true` in direct mode (notifier#43 D8, observo#631, CannObserv/processor#8).

**The resolvconf shim is diverted away (#944).** The `systemd-resolved` package (masked, but
installed with the image) ships `/usr/sbin/resolvconf -> resolvectl`. tailscaled picks its
DNS manager once, at start: the header of its *own* `/etc/resolv.conf` names
`…/s/resolvconf-overwrite`, so it reads the file as resolvconf's, finds the shim, takes it for
openresolv, fails to read the OS config and keeps no upstream. MagicDNS names still answer;
every public name, the DB host's included, SERVFAILs. That was the 2026-12-02 reboot outage.
Signature: `journalctl -u tailscaled | grep 'dns: \['` shows `rc=resolvconf
resolvconf=openresolv`, and `tailscale status` shows the `dns-read-os-config-failed` health
warning. Healthy reads `resolvconf=no ret=direct` (or `rc=unknown ret=direct`). The diversion
survives package upgrades; `power-map-infra-drift` fails while any `resolvconf` is back on
tailscaled's PATH, and the egress guard alerts `resolver` while public names fail.

```bash
sudo dpkg-divert --local --rename --divert /usr/sbin/resolvconf.disabled-by-power-map --add /usr/sbin/resolvconf
sudo systemctl restart tailscaled           # DNS blips ~2 s
dpkg-divert --list | grep resolvconf        # the diversion
# revert: sudo dpkg-divert --local --rename --remove /usr/sbin/resolvconf, then restart tailscaled
```

SocratiCode's index lives on co-index over this link; nothing of it is on this disk. Its config,
the key's installation (notifier's `install_qdrant_key.sh`, key on stdin, never by hand), the
main-checkout-only writer rule and the way back to a local store:
[SOCRATICODE.md § The store is co-index](SOCRATICODE.md#the-store-is-co-index-568).

```bash
tailscale status                           # `index … active; direct …` — `relay` means DERP
tailscale debug prefs | grep CorpDNS       # must be true, or every name lookup fails
sudo tailscale debug netmap | jq -c .PacketFilter   # [] — nothing may connect in
```

---

## Deploy

Production runs releases (#1028): root-owned, read-only builds under
`/srv/power-map/releases/<sha12>`, with `/srv/power-map/live` linking the one that
serves. A `git pull` deploys nothing. Once `main`'s gate is green, from the main checkout:

```bash
setsid -w scripts/deploy.sh             # origin/main; .skills/deploy_command, so a ship offers it
scripts/deploy.sh <sha12>               # roll back, or deploy another commit on main
curl -fsS localhost:8000/health         # .revision is the build that answers
journalctl -t power-map-deploy -n 20    # every switch, refusal and rollback
```

It checks CI, builds, checks the database is reachable, applies the schema
([SCHEMA.md § Applying in a deploy](SCHEMA.md#applying-in-a-deploy-1028)), switches the link,
installs the units that differ, restarts the API and proves `/health` and `/ready`; on a failure it
switches back. Exit 0: verified. 1: refused, or switched back to a build that answers. 4: production is
on a build that **doesn't** answer. Not between 09:00 and 09:45 UTC or around 00:00 UTC: a timer's run
could mix two builds.

- **v0.100.0 is the oldest build it can deploy.** Earlier commits have no `src/core/revision.py`, which
  the build check imports, and are refused.
- **Settings and hooks** are `scripts/deploy_hooks.sh`; `scripts/deploy.sh` is the vendored core, never
  edited. Decisions: `docs/plans/2026-12-22-releases.md`.
- **Host files** (§ Service Management: sysctl, needrestart, apt, the slice and tailscaled drop-ins) are
  compared, never installed: re-run their install line. A **new timer** is installed but not enabled.
- **State** is `/var/lib/power-map` (`exedev`'s), never the release.

Then tag the release, which is the pin for `power-map-client` consumers (#618):
`git tag -a v<version> -m v<version> && git push origin v<version>`, at the deployed
`main`. The daily `power-map-openapi-parity` run checks it (#631): an untagged or
mis-tagged deployed version exits 4, after a 2 h grace from the restart.

### Guards (#398)

The bare invocation writes to **production**. The guards (worktree refusal, TTY prompt, branch
warning), the target echo, the flags (`--test`, `--yes`, `--dry-run`) and the exit codes →
[SCHEMA.md § Guards (#398)](SCHEMA.md#guards-398).

---

## Operational script targets (#399)

Every script in `scripts/` that opens a connection takes the same two flags and
echoes a labelled target to stderr before connecting:

```bash
uv run python -m scripts.<name>                      # DATABASE_URL — production
uv run python -m scripts.<name> --test               # TEST_DATABASE_URL
uv run python -m scripts.<name> --database-url DSN   # somewhere else
```

```
target: co_pm_db_production_user@co-pm-db-1-….ondigitalocean.com:25060/co_pm_db_production (production)
```

`--test` **hard-errors** when `TEST_DATABASE_URL` is unset rather than falling
back to production, and choosing *where* is never choosing *whether* — a script
that writes still needs `--execute`. The label's keying, the remaining rules and
the sweep that enforces them → [RUNBOOKS.md](RUNBOOKS.md) §"Operational scripts".

---

## Git Submodules


```bash
# Init after cloning
git submodule update --init --recursive

# Force-refresh vendor skills
git submodule update --remote --merge skills-vendor/gregoryfoster-skills skills-vendor/obra-superpowers
```

---

## Scheduled timers

Every unit below reports failure through `systemctl --failed` and checks in with
co-status after each run, so a failed or missed run alerts ([ALERTING.md](ALERTING.md)). **The per-script detail is in the doc each
row names**; this is a roster, not a reference.

| Timer | Cadence | Runs | Detail |
|---|---|---|---|
| `power-map-ready` | 2 min | `check_ready.py` — probes `/ready`; exit 3 only when two attempts fail | [GUARDS.md](GUARDS.md) |
| `power-map-egress-ip` | 5 min | `check_egress_ip.py` — egress IP vs the cluster's live Trusted Sources | [GUARDS.md](GUARDS.md) |
| `power-map-anomaly` | hourly | `check_api_anomalies.py` — per-key request-rate threshold | [AUDITS.md](AUDITS.md) |
| `power-map-datasets-pull` | 09:00 UTC | `pull_datasets.py` — lands usa-wa snapshots; writes no DB rows | [RUNBOOK_DESIRED_STATE.md](RUNBOOK_DESIRED_STATE.md) |
| `power-map-desired-state` | 09:30 UTC | export → build → apply, the applier **dry run**; a failed step stops the chain; exit 4 = entries unapplied > 3 days (#656) | [RUNBOOK_DESIRED_STATE.md](RUNBOOK_DESIRED_STATE.md), [RUNBOOK_DIFF_APPLIER.md](RUNBOOK_DIFF_APPLIER.md) |
| `power-map-prune` | daily | `prune.py --execute` — per-table TTL: bare tombstones, request log | [RUNBOOKS.md](RUNBOOKS.md) |
| `power-map-schema-parity` | daily | `audit_schema_constraint_parity.py` — prod vs reference DDL | [AUDITS.md](AUDITS.md) |
| `power-map-ancillary-orphans` | daily | `audit_ancillary_orphans.py` — no-FK polymorphic orphans | [AUDITS.md](AUDITS.md) |
| `power-map-seat-occupancy` | daily | `audit_seat_occupancy.py` — two holders of one single seat; ratchet over a baseline | [AUDITS.md](AUDITS.md) |
| `power-map-assignment-rel-windows` | daily | `audit_assignment_relationship_windows.py` — drifted RA→RA edge windows | [AUDITS.md](AUDITS.md) |
| `power-map-classification` | daily | `classify_suggestions.py --source all --execute` — org-kind suggestions (rules, then Jev); exit 3 = `jev_failed` | [RUNBOOKS.md](RUNBOOKS.md) |
| `power-map-infra-drift` | daily | `check_infra_drift.py` — `infra/` vs the installed copies | [GUARDS.md](GUARDS.md) |
| `power-map-openapi-parity` | daily | `check_openapi_parity.py` — served vs committed `openapi.json`, and its `v<version>` tag | [GUARDS.md](GUARDS.md) |
| `power-map-drift` | hourly | `deploy_drift.py` — does `live` lag `main`, or the host the release? **Not enabled** until its monitor exists (#1028) | [GUARDS.md](GUARDS.md) |

Not in `infra/`: `cannobserv-disk-gc` (05:15 UTC) and `cannobserv-disk-headroom` (10 min), the cohort's disk GC (#705) → [GUARDS.md § Root disk](GUARDS.md#root-disk-the-cohort-disk-gc-issue-705).

An audit timer exits **3** on a finding, which is what puts it in
`systemctl --failed` (exit 4 fails openapi-parity, a tag finding, but is a
warning for schema-parity and infra-drift: `SuccessExitStatus=4`);
exit 1 is a real error. A deploy installs them; enabling a new one, and
inspecting any, takes the same shape:

```bash
sudo systemctl enable --now <unit>.timer

systemctl list-timers <unit>.timer     # next / last run
sudo systemctl start <unit>.service    # run once, now
sudo journalctl -u <unit> -f           # findings
```

---

## Operational script safety

Scripts that write are dry run by default and gate the write behind `--execute`;
every script that connects echoes a labelled target first. The rules, the
resolver and the no-allowlist AST sweep that enforces them →
[RUNBOOKS.md](RUNBOOKS.md) §"Operational scripts". `apply-schema.sh`'s own
guards are in [SCHEMA.md § Guards (#398)](SCHEMA.md#guards-398).
