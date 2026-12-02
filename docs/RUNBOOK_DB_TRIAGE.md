# power-map — Database Unreachable (incident triage)

Incident-time reading for a `pool_timeout` on `/ready` and the other readiness
failure reasons, and the connection boundary behind them: TLS, the CA, the three
roles and credential rotation (§ Connection boundary). Recurring data operations are in `docs/RUNBOOKS.md`, the
recurring audits in `docs/AUDITS.md`, and the planned-cutover checklist in
`docs/RUNBOOK_DB_MIGRATION.md`.

---

## Database unreachable — triage (`pool_timeout`)

The 2026-08-09 outage: the VM's NAT egress IP rotated `67.213.124.9` →
`69.67.149.183` with no VM-side change, and DO's Trusted Sources still held the
old address. Every DB-backed route 500'd for ~35 minutes. Nothing on the VM had
changed — no network events in the journal, no config edit, no terraform run.

### Identify

Run the whole column; the combination is what names the failure, not any one row.

| Probe | Reading that means "remote source-IP gate" |
|---|---|
| `curl -s localhost:8000/health` | **200** — the process is fine, so `Restart=on-failure` will never fire |
| `curl -s localhost:8000/ready` | **503 `pool_timeout`** — the reason slug is the triage |
| `journalctl -u power-map` traceback | asyncpg dies in `sock_connect` → `TimeoutError` — **connect**, not query |
| `ping <cluster host>` | **replies** — the host is up and routable |
| `bash -c 'cat </dev/null >/dev/tcp/<host>/25060'` | **hangs, no RST** — and so do 25061 and 443 |
| `getent hosts <host>` vs a public resolver | **identical** — the record is not stale |
| `sudo iptables -S` / `sudo ufw status` | policies `ACCEPT` / inactive — nothing local is dropping |

ICMP answered while TCP is silently dropped on *every* port is the signature.
A closed port on an allowlisted host answers with an RST; a source-IP gate
answers with nothing.

### Look up the egress IP by hand

The address the cluster sees is this VM's NAT egress IP. exe.dev documents no
admin-UI field for it, so ask from the VM:

```bash
curl -s https://api.ipify.org        # the address to allowlist
curl -s https://ifconfig.me          # second opinion; must agree
```

Then ask the guard what it compared against. **Read the whole journal, don't grep
for one message**: a filter for the OK line hides the DRIFT lines.

```bash
journalctl -u power-map-egress-ip --since '-3h' -o cat | grep -v -E '^(Starting|Finished)'
uv run "${env_args[@]}" python -m scripts.check_egress_ip   # one comparison, now
```

| Journal reads | Meaning |
|---|---|
| `in the allowlist (source: the DO API)` | fine |
| `DRIFT … (source: the DO API)` | real rotation (or our rule was removed) → § Fix |
| `DO API attempt n/3 failed … retrying` | a transient API failure being retried; fine if a later line says `source: the DO API` |
| `DO API allowlist lookup failed — falling back`, then `cannot verify egress IP …` | **no alert** (#839): the API stayed down and the fallback disagrees. Usually the fallback is stale. Confirm with `curl -fsS localhost:8000/ready` (ok = the DB is reachable), then bring `EGRESS_EXPECTED_IPS` up to date (§ Fix step 1). Before #839 this read as `DRIFT … (source: EGRESS_EXPECTED_IPS)` and alerted |
| `DRIFT … (source: EGRESS_EXPECTED_IPS)` | a host with no `DO_API_TOKEN`, where the env var is the only list: treat as real → § Fix |
| `egress guard BLIND — this host cannot resolve public names …` | exit 6, `resolver` (#944): no echo service's name resolves, so neither does the DB host. Not the DO side → § Name resolution |
| `egress guard UNREADABLE — the DO API refused …` | exit 5, `unreadable` (#833): a 401/403/404 or no such cluster. The guard is blind, whatever the fallback says; the traceback above names the status. Re-mint `DO_API_TOKEN` (or fix `--cluster`) in `/etc/power-map/.env` |

### Fix

```bash
curl -s https://api.ipify.org        # the address to allowlist
```

Add it in DO → Databases → `co-pm-db-1` → Settings → **Trusted Sources**. The
pool reconnects on its own — **no restart needed**. Confirm:

```bash
curl -fsS localhost:8000/ready       # {"status":"ok"}
```

Then close the loop so it does not silently recur:

1. Update the guard's fallback, `EGRESS_EXPECTED_IPS` in `/etc/power-map/.env`,
   to the new address (comma-separate if both stay allowlisted). The guard reads
   the live Trusted Sources from the DO API (#409) and uses this list only when the
   API is unreachable, so a stale value stays silent until a DO API outage. Then
   it raises a false `drift` alert naming an address that is already allowlisted
   (2026-11-19, #839). No restart: the timer re-reads the file each run.
   ```bash
   sudo sed -i 's/^EGRESS_EXPECTED_IPS=.*/EGRESS_EXPECTED_IPS=<new-ip>/' /etc/power-map/.env
   sudo grep '^EGRESS_EXPECTED_IPS=' /etc/power-map/.env
   # exercise the fallback path: expect "in the allowlist (source: EGRESS_EXPECTED_IPS)"
   EGRESS_EXPECTED_IPS=<new-ip> DO_API_TOKEN= uv run python -m scripts.check_egress_ip
   ```
2. Re-sync terraform so the next `apply` does not revert the console edit:
   ```bash
   uv run python -m scripts.write_terraform_credentials   # re-reads the live allowlist
   terraform -chdir=infra/terraform plan                  # expect: No changes
   ```

### Restarting during an outage (#748)

**Don't.** `ExecStartPre`'s `apply-schema.sh` connects before the server starts.
While the source-IP gate drops it, each attempt hangs for asyncpg's 60 s connect
default, so the unit loops in `start-pre`. That turns a degraded API into a down
one, and any pending schema then applies unwatched when the DB returns. Every
documented restart therefore runs `bash scripts/pre-restart-check.sh` first. It
probes the migrations DSN directly, with a 10 s timeout, and refuses with exit 3
while that probe fails. `/ready` is only context, so the check works with :8000
down. `--force` overrides it. `shipping-work` runs it too: `.skills/pre_restart`
names it, so Step 8 offers no restart row while it refuses (#760).

**A unit stuck in `start-pre` is the signature of an outage, not of a bad
deploy.** The journal shows a connect `TimeoutError` from `apply-schema.sh`
about every 66 s. Fix the gate (§ Fix). The unit comes up on its own at the next
attempt: no restart, and no `reset-failed`.

The loop is kept on purpose. 10 starts take about 650 s, longer than the 600 s
window, so the start limit never trips and #566's crash-loop alert stays silent.
`power-map-ready` and `power-map-egress-ip` alert instead (§ Scheduled guards).
A bounded loop (a short connect timeout, or a tighter `StartLimit*`) would land
the unit in `failed` and need a person to restart it. That trade only pays on a
supervised restart, and the check now gates that. The restarts nobody issues
(a crash under `Restart=on-failure`, an OOM kill, a reboot) carry
already-applied schema, so for them coming back unaided is worth more.

### Other reasons on `/ready`

| Slug | Meaning | First move |
|---|---|---|
| `pool_timeout` | pool acquire or probe query timed out | the table above |
| `no_pool` | lifespan never built the pool | `journalctl -u power-map` around the last restart |
| `db_error` | the query raised | the logged exception carries the detail; `/ready` deliberately does not |
| `unreachable` (guard-side) | nothing listening on :8000 | `systemctl status power-map`; `activating (start-pre)` is an outage, so don't restart (§ Restarting during an outage) |

A TLS failure (`SSLCertVerificationError`, or `FileNotFoundError` naming the `sslrootcert`
path) reads as `db_error` on a running service. On a restart it is worse: `ExecStartPre`'s
`apply-schema.sh` connects first and fails, so :8000 never comes up (`unreachable`). First
move: § Connection boundary → *TLS failures*.

### Name resolution

A `gaierror` / `Temporary failure in name resolution` in the traceback, with `getent hosts
<cluster host>` failing too, is not the DB: since #568 `tailscaled` answers every DNS lookup
(MagicDNS). The egress guard checks in `resolver` (exit 6, #944) in this state. In order:

1. `systemctl status tailscaled`, then `tailscale debug prefs | grep CorpDNS` (must be true).
2. `tailscale status` with a `dns-read-os-config-failed` health warning, and
   `journalctl -u tailscaled | grep 'dns: \['` reading `rc=resolvconf resolvconf=openresolv`:
   tailscaled took the `systemd-resolved` shim for openresolv and has no upstream (the
   2026-12-02 reboot outage). Fix: divert the shim and restart tailscaled —
   [COMMANDS.md § Tailnet (#568)](COMMANDS.md#tailnet-568). Durable.
3. Last resort only, if tailscaled itself will not run: `sudo tailscale set --accept-dns=false`
   (tailscaled restores `/etc/resolv.pre-tailscale-backup.conf` itself). Public names come back;
   `index…ts.net`, `notifier` and `status` stop resolving, so SocratiCode and every co-status
   check-in fail until `--accept-dns=true`. Copying the backup over `resolv.conf` by hand is
   **not** a fix: the next tailscaled start rewrites it.

Then the egress IP: a reboot can rotate it as well (2026-12-02 did both), and the guard is
blind while names fail, so re-run it once they resolve —
`sudo systemctl start power-map-egress-ip.service` — before any restart (§ Restarting during an
outage).

### Scheduled guards

`power-map-ready.timer` (every 2 min, #347) catches the effect and alerts
`not-ready` through co-status (#566); the journal carries the slug. Both guards'
cadence, hatches and overrides are in [AUDITS.md](AUDITS.md). `power-map-egress-ip.timer`
(every 5 min, #410) catches this specific cause and names the new address in its journal.
Install / update either:

```bash
sudo cp infra/power-map-ready.service infra/power-map-ready.timer /etc/systemd/system/
sudo cp infra/power-map-egress-ip.service infra/power-map-egress-ip.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now power-map-ready.timer power-map-egress-ip.timer

# Verify the alert path end to end (opens then closes a real issue)
READY_CHECK_FORCE_FAIL=1 uv run python -m scripts.check_ready
uv run python -m scripts.check_ready
```

---

## Connection boundary — TLS and credentials (#667)

**Trusted Sources is not a per-VM boundary.** It admits power-map's exe.dev egress IP, and
exe.dev's outbound NAT is shared between VMs at least sometimes (two fresh VMs on one account
measured the same address, 2026-10-15). Any VM leaving through that address passes the
allowlist. What stands between it and the data is the credentials and TLS, so an audit or
threat model counts those, not the allowlist. The same holds for a new VM admitted at a
migration: its address may be shared too.

### Target state

- **Every DSN is `sslmode=verify-full`** against the cluster CA: the client checks the
  server's certificate chain *and* its hostname, so a man-in-the-middle cannot present
  another certificate. All three DSNs in `/etc/power-map/.env` carry
  `?sslmode=verify-full&sslrootcert=/etc/power-map/do-ca.crt`. No code sets TLS options;
  asyncpg (pool, `apply-schema.sh`, every `scripts/` DSN) and libpq (`psql`) both read
  them from the DSN.
- **The CA** is `/etc/power-map/do-ca.crt`, `0644 root:root`. It isn't a secret, and every
  unit runs as `exedev`. It is the DO *project* CA, so it is never committed: it comes from
  terraform (`data "digitalocean_database_ca"` → output `db_ca_certificate`), and
  `scripts/write-db-secrets.sh` stages it and connects through the staged copy before it
  goes live. The server
  refuses unencrypted connections (`pg_hba`: "no encryption").
- **Three roles, split by design** (`infra/terraform/database.tf`, grants in
  `write-db-secrets.sh`): `DATABASE_URL`'s app user has DML only, through the migrations
  user's default privileges; `MIGRATIONS_DATABASE_URL`'s user owns the schema and is the
  only DSN `apply-schema.sh` uses; `TEST_DATABASE_URL`'s user owns the test DB. None is
  superuser or holds `CREATEDB` / `CREATEROLE`. Any change to grants is the operator's call.
- **Each database admits only its own roles** (#680). `CONNECT` on `co_pm_db_production`
  belongs to its app and migrations users, and on `co_pm_db_test` to its test user. Both
  databases also admit `_doadmin_monitor` (DO's metrics role, a `pg_monitor` member) and their
  owner, `doadmin`. `PUBLIC` holds none, and `defaultdb` keeps PostgreSQL's default.
  `write-db-secrets.sh` grants this set, then revokes from `PUBLIC`, and raises if the revoke
  didn't take: a REVOKE without grant option only warns. If DO hasn't created
  `_doadmin_monitor` yet, the writer warns and goes on; re-run it once the role exists. It never
  revokes from a role it doesn't know. The daily schema-parity audit checks the exact set
  ([AUDITS.md](AUDITS.md)). Rollback: `GRANT CONNECT ON DATABASE <db> TO PUBLIC`.
- `tests/scripts/test_write_db_secrets.py` holds the writer to this. It fails on any
  `sslmode` / `PGSSLMODE` weaker than `verify-full` in a tracked file outside `tests/`, and
  on any `ssl=` passed to `connect` / `create_pool` — asyncpg's `ssl=` overrides the DSN.

### Proving a DSN change

Never edit `/etc/power-map/.env` on faith. A wrong CA path or mode takes the service down
at the next restart (§ Other reasons).

1. Prove the new DSN with a one-off **read-only** connection
   (`server_settings={"default_transaction_read_only": "on"}`), test DB first, printing no
   DSN.
2. Change `TEST_DATABASE_URL`, then run the integration tier **alone**.
3. Edit the prod lines, keeping each old line commented above its replacement for rollback.
4. Restart in a quiet window, not 00:00–00:06 or 09:00–09:35 UTC. Check `curl -fsS localhost:8000/ready`.
5. Rollback: swap the commented lines back and restart. Once `/ready` has held, delete the
   commented lines: they carry credentials, and `write-db-secrets.sh` keeps every `#` line.

### TLS failures

```bash
test -r /etc/power-map/do-ca.crt && ls -l /etc/power-map/do-ca.crt   # as exedev, the units' user; 0644 root:root
openssl x509 -in /etc/power-map/do-ca.crt -noout -subject -enddate        # "Project CA", not expired
# the two fingerprints must match
terraform -chdir=infra/terraform output -raw db_ca_certificate | openssl x509 -noout -fingerprint -sha256
openssl x509 -in /etc/power-map/do-ca.crt -noout -fingerprint -sha256
```

- **Missing or stale CA:** `terraform -chdir=infra/terraform apply -refresh-only` (a state
  write), then `bash scripts/write-db-secrets.sh`. It refuses (exit 2) if the output isn't a
  PEM certificate.
- **Hostname mismatch:** the DSN's host must be one the server certificate names. The
  cluster's public hostname is; a hand-typed alias or a resolver override is not.

### Rotating a credential

The operator decides when. Pick a quiet window: from the reset until the env file changes,
new connections with the old password fail. Pooled connections survive until they are
recycled, but the timers that start in that gap fail.

1. Reset the user's password: DO console → Databases → `co-pm-db-1` → *Users & Databases*,
   or the API's `POST /v2/databases/{id}/users/{name}/reset_auth`. **Never**
   `terraform apply -replace` a `digitalocean_database_user`: recreating the migrations
   user would orphan the objects it owns, and the app user would lose its grants.
2. `terraform -chdir=infra/terraform apply -refresh-only` so the state, and so the
   outputs, hold the new password. The first time, check that the output changed.
3. `bash scripts/write-db-secrets.sh`. It stages the CA, re-applies the idempotent grants
   (stopping on any failed statement) and smoke-tests all three new DSNs against the staged
   CA. Only then does it rename the CA and the env file into place. A failure exits non-zero
   with both untouched. Passwords travel in `PGPASSWORD`, never on a command line.
4. App or migrations user: `bash scripts/pre-restart-check.sh && sudo systemctl restart power-map`,
   then `curl -fsS localhost:8000/ready`. The check passes here even while `/ready` still
   fails on the old app password: it probes the migrations DSN, which step 3 smoke-tested
   (§ Restarting during an outage). The test user needs no restart. Timers read the env
   file on each run.
5. Delete any commented DSN lines that still carry the old password; the writer keeps them.
