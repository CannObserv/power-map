# power-map — Uptime & Drift Guards

The five guards that watch the host and the deployment rather than the data:
readiness (#347), egress IP (#410), OpenAPI parity (#618), infra drift (#560) and
the root disk, which is the cohort's disk GC and sensor (#705). Each carries a
systemd timer and checks in with co-status after each run, so a failure or a
missed run reaches a person: [ALERTING.md](ALERTING.md). The data-integrity
audits are in [AUDITS.md](AUDITS.md); every other timer in `docs/COMMANDS.md`
§ Scheduled timers.

---

## Readiness uptime guard (issue #347)

Moved from `docs/COMMANDS.md` § Scheduled timers (#518-class curation); it
existed nowhere else.

`scripts/check_ready.py` probes `GET localhost:8000/ready` every two minutes,
retries once after 10s, and exits 3 only when **both** attempts fail — a lone
blip stays quiet. The journal WARNING carries the reason slug, which is most of
the triage: `no_pool` / `pool_timeout` / `db_error` / `unreachable` /
`probe_timeout` / `http_<code>`. A `pool_timeout` usually means the egress IP
rotated out of DO Trusted Sources → [RUNBOOK_DB_TRIAGE.md](RUNBOOK_DB_TRIAGE.md).

A failing run checks in `not-ready` ([ALERTING.md](ALERTING.md)).
co-status folds the run of alerts into one fault, reminds hourly, and the next
green run's `ok` clears it, so no local state file is needed. Until #566 it
opened a `ready-regression` GitHub issue instead.

It exists because `/ready` was correct and unread throughout the 2026-08-09
outage (#347).

```bash
uv run "${env_args[@]}" python -m scripts.check_ready       # probe once, now
sudo journalctl -u power-map-ready -f                       # reason slug on failure
```

| Override | Effect |
|---|---|
| `READY_PROBE_URL`, `READY_PROBE_TIMEOUT` | target and per-attempt timeout |
| `READY_PROBE_ATTEMPTS`, `READY_PROBE_RETRY_DELAY` | retry shape |
| `READY_CHECK_FORCE_FAIL=1` | force the failure path: exit 3, so a `not-ready` check-in |

## Egress-IP drift guard (issue #410)

Moved from `docs/COMMANDS.md` § Scheduled timers; it existed nowhere else.

`scripts/check_egress_ip.py` runs every five minutes and compares this host's
public egress IP against the cluster's **live** Trusted Sources, read from the
DigitalOcean API (`DO_API_TOKEN`). A transient API failure (timeout, connection
error, 5xx, 429) is retried twice, 2 s then 5 s apart (#839). With no token, or an
API still unreachable after that, it falls back to `EGRESS_EXPECTED_IPS`. A
mismatch is exit 3 and a `drift` check-in; the journal WARNING names the **new**
address and where to paste it. (Until #566 an `egress-ip-drift` GitHub issue
carried it.)

Reading the allowlist live rather than keeping a hand-maintained copy is what
catches our rule being *removed*, which a copy cannot see (#409). The fallback is
still a hand-maintained copy, though: on every rotation, update
`EGRESS_EXPECTED_IPS` alongside Trusted Sources, or the next DO API timeout reads
as drift (#839; [RUNBOOK_DB_TRIAGE.md § Fix](RUNBOOK_DB_TRIAGE.md#fix)). Two readings are deliberately not drift: an **empty**
Trusted Sources list means DO is applying no IP restriction at all, which is
reported rather than alerted; and losing every lookup service is a WARNING at
exit 0, because "I cannot tell" is not "it changed" — unless no service's *name*
resolves either: that is this host's resolver, the DB host fails with it, and the
run exits 6, `resolver` (#944). A third (#839): with a token
present, a fallback mismatch after the API failed is a `cannot verify` WARNING at
exit 0. The hand-kept copy is the likelier suspect, and `power-map-ready` catches
a real cut-off. With no token the env var is the only list, so there it still
alerts.

It matters because the DO cluster gates on source IP while the exe.dev egress IP
is NAT'd and unpinned, so a rotation kills every DB-backed route — the
2026-08-09 outage (#410). Triage → [RUNBOOK_DB_TRIAGE.md](RUNBOOK_DB_TRIAGE.md).

```bash
uv run "${env_args[@]}" python -m scripts.check_egress_ip   # compare once, now
sudo journalctl -u power-map-egress-ip -f
```

Hatch: `EGRESS_CHECK_FORCE_FAIL=1`.

## OpenAPI parity guard (issue #618)

Not a data audit: a contract guard. It carries a timer and surfaces the same
way as the others, so its detail is kept here.

The gate for the published schema is in the unit tier.
`tests/clients/python/test_drift.py` fails when `app.openapi()` differs from the
committed `clients/python/openapi.json`, or when the generated client differs
from what that snapshot generates. The fix is
`uv run python -m scripts.regenerate_client`, with its diff reviewed in the same
PR (`clients/python/README.md`).

That gate checks the code. `scripts/check_openapi_parity.py` checks what the
production workers actually serve: once a day it fetches
`localhost:8000/openapi.json` and compares it with the snapshot in the live
release, which is the deployed commit. A difference exits 3, and the journal
names what differs: `info.version`, paths and `components.schemas`, each list
capped at ten names. It catches a schema that depends on runtime configuration,
a deploy that skipped the gate, and a switch with no restart (the versions then
differ). A fetch failure exits 1, because `/ready`'s guard owns liveness. It is
read-only, and alerts through its check-in as `drift`, `untagged` (exit 4,
below) or `unfetchable`.

It also checks the release tag (#631), the pin consumers install from.
`v<served info.version>` must exist on GitHub and point at a commit whose
`clients/python/openapi.json` equals the served schema, so a tag at the wrong
ref fails as well as a missing one. Either exits 4, and the journal names the
fix (`git tag -a v<version> -m v<version> && git push origin v<version>` from
the main checkout; `-f` on both to move a wrong one). A lightweight tag on the
right commit passes. Drift (3) outranks it. Nothing is authenticated: the tag
is resolved with one `git ls-remote` over https, not the REST API, whose
anonymous quota the egress IP shares (#824). The check is skipped, with a
log line and no effect on the exit, while `power-map.service` is under 2 h past
`ActiveEnterTimestamp` (a deploy just before the daily run gets until the next
one), and when git fails or times out, or GitHub is unreachable or answers
oddly (WARNING).
Any start opens the window, including the `Persistent=true` catch-up run after
a reboot, so that day's tag check is skipped.

```bash
uv run python -m scripts.check_openapi_parity                 # compare once, now
uv run python -m scripts.check_openapi_parity --no-tag-check --url http://localhost:8001/openapi.json
sudo journalctl -u power-map-openapi-parity -f
```

## Infra drift guard (issue #560)

A host guard, not a data audit; it carries a timer like the others.

The host runs **copies** of `infra/`: the units a deploy installs (#1028), the host
files by the install lines in
[COMMANDS.md § Service Management](COMMANDS.md#service-management), so a merged
change does nothing until that runs. On 2026-09-24 two
units had been stale for 15 and 46 days. `scripts/check_infra_drift.py` compares
each file with its copy once a day, from the live release (the deployed
commit). `infra/installed.toml` says where each copy lives, because the host
drop-ins are not at `/etc/systemd/system/<name>`. A unit test fails until every
file under `infra/` except `terraform/` is listed there, and until each host
file's path agrees with its `sudo install -t` line.

- **Directives differ** (the files differ once whole-line `#` comments and blank
  lines are dropped), **missing** copy, or an **orphan** (a `power-map*` unit or
  drop-in under `/etc/systemd/system`, `systemctl edit` overrides included, that
  no repo file accounts for), or a **disabled** unit (installed, but the `.wants/`
  link its `WantedBy=` asks for, or `RequiredBy=`'s `.requires/`, is absent, and the manifest's `not_enabled`
  doesn't name it): exit 3. The journal shows the directive diff.
- **resolvconf** (#944): host state rather than a copy. Any `resolvconf` on
  tailscaled's PATH (`/usr/{local/,}{s,}bin`) is exit 3: at its next start
  tailscaled can take the `systemd-resolved` shim for openresolv and drop every
  public name, as on 2026-12-02. The fix is the diversion in
  [COMMANDS.md § Tailnet (#568)](COMMANDS.md#tailnet-568).
- **journal-masked** (#944, provisioner#3): `systemd-journal-flush.service` masked
  (a `/dev/null` link), as the Feb-2026 image ships it. journald then never leaves
  `/run` and a reboot erases the journal. Exit 3; fix: `systemctl unmask` it.
- **Comments only**: a WARNING and exit 4, which the unit's `SuccessExitStatus=4`
  counts as success. The copy works, but is no longer byte-identical. Re-copy
  it at the next install.
- An unreadable copy, or a manifest that does not match `infra/`: exit 1.

`;` lines count as directives: a statement in the Perl needrestart drop-in, so a
`;` comment edit in a unit reads as drift (a false alarm, never a miss). Lines
compare as bytes, split only where systemd splits them, with trailing blanks kept.
Read-only and unprivileged. It never installs: restarts and `daemon-reload`
touch production, so the fix stays a person's.

```bash
uv run python -m scripts.check_infra_drift   # compare once, now
sudo journalctl -u power-map-infra-drift -f
```

## Release drift check (issue #1028)

`power-map-drift` (hourly, monitor `co-power-map-drift`) runs the vendored `scripts/deploy_drift.py` from the live release. It alerts when
`live` lags `main` in code that runs for over 8 h, is not on `main`, or when an installed unit
or host file differs from the release's. Its settings are `pyproject.toml`'s
`[tool.deploying-releases.drift]`; it needs no database and no env file. Its key is `/etc/power-map/status-checkin.key`
(root, 0400). GitHub not answering means no check-in, so a long outage reads `missing`. To
silence it on purpose, stop the timer **and** then disable the monitor: either alone can still page.
To resume, enable the timer, start the service once for a check-in, and only then enable the monitor.
It overlaps the infra guard on the units (#1062).

```bash
/srv/power-map/live/.venv/bin/python /srv/power-map/live/scripts/deploy_drift.py   # once, now
```

## Root disk: the cohort disk GC (issue #705)

`/`, `/home` and `/tmp` share one 19G volume (#665). Since #705 Provisioner's
disk GC and headroom sensor own it, through the vendored `maintaining-host-disk`
skill, which holds the procedure; `tests/test_infra_disk_units.py` keeps the
retired `prune_disk.py` / `check_disk_headroom.py` out. Installed under
`/usr/local/lib`, not `infra/` (no drift guard; never edit it), configured in
`/etc/cannobserv/disk-gc/disk-gc.conf`: lines 85/80, `gc_stale_hours = 72`.

- **`cannobserv-disk-gc`**, daily 05:15 UTC: idle editor builds, stale extension
  and tool caches, unpinned npx trees, `uv cache prune`.
- **`cannobserv-disk-headroom`**, 10 min, to `co-power-map-disk-headroom`:
  `low-headroom` at ≥ 85% (held to ≤ 80%), `gc-failed`, `gc-stale`.

```bash
sudo /usr/bin/python3 -I /usr/local/lib/cannobserv/disk-gc/disk-gc gc   # the plan, no change
sudo journalctl -u cannobserv-disk-headroom --since -1h --no-pager       # checked in ok (ok): HTTP 202
```
