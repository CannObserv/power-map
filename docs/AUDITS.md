# power-map — Recurring Data Audits

The seven recurring integrity audits: what each one checks, the categories it
reports, and how to run it. Each is read-only in report mode; the ones that can
repair take `--execute`, and the resolver and target-echo rules are in
`docs/RUNBOOKS.md` §"Operational scripts — dry run by default & target echo".

Five run on a systemd timer — assignment-relationship windows (#301), per-key API
anomaly (#294), schema parity (#315/#331), ancillary orphans (#324/#326/#319) and
seat occupancy (#506). Those five exit 3 on findings (seat occupancy only above
its baseline), so a run surfaces in `systemctl --failed` (#363), and each carries
its own install block below. The org-lifecycle (#307) and
duplicate-assignment (#311) audits are on-demand: no timer, no exit-3. Five
guards at the end carry timers too: readiness (#347), egress IP (#410), OpenAPI
parity (#618), infra drift (#560) and the root disk, which is the cohort's
disk GC and sensor (#705). Every timer, these and the rest in
`docs/COMMANDS.md` § Scheduled timers, checks in with co-status after each run,
so a failure or a missed run reaches a person: [ALERTING.md](ALERTING.md).

The importer, the idempotent seeds and the TTL prune are in `docs/RUNBOOKS.md`;
incident triage for an unreachable database is in `docs/RUNBOOK_DB_TRIAGE.md`.

---

## Org-lifecycle assignment audit (issue #307)


`scripts/audit_org_lifecycle_assignments.py` checks every non-archived
assignment against its org's lifespan (`v_org_lifespan.ended_on`, derived from
`dissolved`/`merged_with` entity events — see `docs/OBSERVATIONS.md`
§ "Org lifespan bounds on assignments"). Categories:

- `current_on_ended` — auto-fixable; `--execute` closes at `ended_on`
  (`is_current=FALSE`, provenance note appended to `notes`)
- `end_after_ended` / `start_after_ended` — dated contradictions, report-only
- `unknown_end_on_ended` — unknown end left open, report-only
- `missing_end_event` — inactive/archived org with open assignments but no end
  event; record a `dissolved`/`merged_with` event in admin, then re-run

```bash
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)

uv run "${env_args[@]}" python -m scripts.audit_org_lifecycle_assignments            # report
uv run "${env_args[@]}" python -m scripts.audit_org_lifecycle_assignments --execute  # close
```

Idempotent — a compliant DB yields no findings and `--execute` is a no-op.

---

## Assignment-relationship window audit (issue #301)


`scripts/audit_assignment_relationship_windows.py` reconciles active
role-assignment relationship edges whose window has drifted outside the
intersection of both endpoint assignment windows (the observation path records
freely) — the steady-state counterpart to the `cascade_assignment_relationships`
trigger, sharing its exact clamp rule. Categories:

- `clamp` — `--execute` raises a defined `valid_from` up / lowers-or-materializes
  `valid_until` down to the endpoint intersection (unknown start never invented, #307)
- `inverted` — clamp inverts the window; `--execute` archives the edge
- `archived_endpoint` — an endpoint assignment is archived; `--execute` archives the edge

```bash
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)

uv run "${env_args[@]}" python -m scripts.audit_assignment_relationship_windows            # report
uv run "${env_args[@]}" python -m scripts.audit_assignment_relationship_windows --execute  # fix
```

Idempotent. Report mode **exits 3 when any drift is found** (0 when clean), so the
daily `power-map-assignment-rel-windows.timer` shows as failed in `systemctl --failed`
and alerts as `drift` — same convention as the ancillary-orphans / schema-parity
audits (#363). `--execute` reconciles the drift and always exits 0.

---

## Duplicate-assignment audit (issue #311)


`scripts/audit_assignment_duplicates.py` finds overlapping active assignment
pairs for the same `(person, role)` — the duplicates minted when a producer's
start_date correction missed the match key pre-#311 (see `docs/API_ASSIGNMENTS.md`
§ "Write semantics & provenance"). Categories:

**Coverage is the merge gate (#476).** Both auto-merge categories require the
same proof — the orphan's end is dated *and* the survivor covers it (dated end
≥ the orphan's, or the survivor open with `is_current`). Creation order only
picks which auto-merge category a covering pair lands in:

- `deepened_start` — covering, earlier-start row created later: the
  producer-correction signature; auto-merged by `--execute`
- `subsumed` — covering, earlier-start row created first; auto-merged
- `overlapping_review` — coverage unprovable (unknown end on the survivor, an
  open-ended orphan, or a survivor ending *before* its orphan), report-only

**Rule: this audit never invents a span, in either direction.** The merge keeps
the survivor's window as stored and reconciles no dates, so merging an unproven
pair discards the orphan's tenure outright — which is what `deepened_start` did
before #476 (#474: 21 archivals onto a survivor that ended first, 11 of the
orphans still open). Widening the survivor to the union was investigated and
**rejected**: 21 of those 22 survivors carry a producer-authored update, dated
after the audit ran, whose `end_date` is exactly what PM stores — real
departures, resignations and a death in office. Coverage the audit cannot prove
is a human decision; `overlapping_review` is where it belongs.

Merge = links/contact methods/addresses/identifiers move to the survivor
(would-be duplicates stay on the orphan), notes concatenate, orphan is
**archived** (never deleted) with a provenance note that names the survivor and
records the span the merge dropped — `Archived as duplicate of {id} (#311
audit). Span was {start}..{end}.` (`end` reads `open` when undated); the
archive moves its ETag. Undated tenures and disjoint terms (returning
legislators) are never flagged.

The 21 pre-#476 archivals stay as they are — they match the producer's own
newest assertions; no data repair is in scope.

```bash
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)

uv run "${env_args[@]}" python -m scripts.audit_assignment_duplicates            # report
uv run "${env_args[@]}" python -m scripts.audit_assignment_duplicates --execute  # merge
```

Idempotent — merged pairs leave the audit's scope (archived rows are ignored).

---

## Per-key API anomaly check (issue #294)


`scripts/check_api_anomalies.py` queries `api_request_log` for the trailing hour,
grouped per API key, and logs a journal `WARNING` for every key at/above the
threshold (default 5000/hr; env `API_ANOMALY_HOURLY_THRESHOLD`; `<= 0` disables).
Exits 3 when anomalous — distinct from argparse usage errors (exit 2) — so the
systemd unit shows failed (`systemctl --failed`) and alerts as `anomaly`. The threshold is deliberately **below** the rate-limit
ceiling (2 workers × 2/s ≈ 14.4k/hr) — the 2026-07-11 runaway ran at ~17.5k/hr,
so a "well above ceiling" threshold would have missed it. Human-facing layer:
Admin → Activity → API Requests per-key panel.

Manual run:

```bash
# Build --env-file flags (see § Environment)
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)

uv run "${env_args[@]}" python -m scripts.check_api_anomalies
uv run "${env_args[@]}" python -m scripts.check_api_anomalies --threshold 1000
```

Scheduled (production): an hourly systemd timer. Install / update:

```bash
sudo cp infra/power-map-anomaly.service infra/power-map-anomaly.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now power-map-anomaly.timer

# Inspect
systemctl list-timers power-map-anomaly.timer    # next/last run
sudo systemctl start power-map-anomaly.service   # run once, now
sudo journalctl -u power-map-anomaly -f          # WARNINGs per anomalous key
```

---

## Schema-parity audit (issues #315, #331, #632, #816)


`scripts/audit_schema_constraint_parity.py` snapshots every **constraint**
(`pg_get_constraintdef`), **function** (`pg_get_functiondef`), **trigger**
(`pg_get_triggerdef`) and standalone **unique index** (`pg_get_indexdef` plus
validity; PKs and constraint-backed indexes excluded) on a reference DB
(`--reference-url`, default `PARITY_REFERENCE_URL` → `TEST_DATABASE_URL`) and on
prod (`--target-url`, default `DATABASE_URL`), and exits 3 when prod is missing or
disagrees on any reference object, **full def** compared: inline-constraint drift
(#307/#312/#315), `CREATE OR REPLACE` body drift (#331), and a unique index a
warn-don't-abort `DO` block skipped or a failed `CONCURRENTLY` build left invalid
(#816). Report keys: `constraint.*` / `function.*` / `trigger.*` /
`unique_index.*`. Read-only.

**Reference ahead of the deploy (#632).** The default reference is
`co_pm_db_test`, and the worktree loop applies a *branch's* schema to it
(`bash scripts/apply-schema.sh --test`) before the PR deploys. So each object
missing in prod is classified against the **deployed** `schema.sql` (the main
checkout's, which the unit runs from; `--deployed-schema` overrides):

- **declared there** → real drift, exit 3;
- **not declared** → the reference is ahead (a pending deploy or a stray branch
  apply): a WARNING naming the objects, exit 4, which the unit's
  `SuccessExitStatus=4` counts as success. #458 and the 2026-10-09 run (PR #629)
  failed on exactly this before.

Matching is by name. Functions and triggers: `CREATE [OR REPLACE] FUNCTION|TRIGGER
name`; unique indexes: `CREATE UNIQUE INDEX … name` or `RENAME TO name`.
Constraints: most never appear in `schema.sql` (Postgres names an inline
`PRIMARY KEY` / `REFERENCES` / `CHECK` / `UNIQUE` itself), so one counts as
declared when its name is written there, or when it has the implicit shape
`<table>_<columns>_<pkey|fkey|key|check|excl|not_null>[N]` on a created table
whose column words all appear (`--` comments stripped; the column test is
schema-wide, so a new constraint on an existing table usually still reads as
drift until it deploys). Ambiguity reads as declared, i.e. as drift; an empty or
unreadable deployed schema fails as misconfigured. Changed bodies (mismatches)
are not classified: a branch that rewrites a function still fails the run until
it deploys, so **restart promptly after merging a schema change**.

An object ahead for more than 3 consecutive runs (`--escalate-after`; at most one
run counts per UTC day) fails with `ESCALATED`: a long-lived or abandoned branch,
not a deploy that is due. `apply-schema.sh --test` from main is additive and will
not remove it: ship the branch, or drop the named objects from the reference once
no worktree needs them, or rebuild it from empty. Per-object streaks live in
`data/schema_parity/reference_ahead.json` (`--state-file`); a run with a streak to
keep, or an unreadable file to replace, that cannot write it fails.

Function/trigger/index defs are PG-version-formatted, so on a **PG major mismatch**
between reference and target those three kinds are skipped (loud WARNING) rather
than misreported as drift; constraints are version-stable and always diff. Keep
the reference on prod's major (point `PARITY_REFERENCE_URL` at a same-major DB).
See `docs/SCHEMA_INDEXES.md` §"Unique Indexes" for why a fresh-DB-only unit guard
can't replace it.

**CONNECT allowlist (#680):** a missing or extra grantee is drift, exit 3. Target
state and fix → [RUNBOOK_DB_TRIAGE.md](RUNBOOK_DB_TRIAGE.md) § Connection boundary.

Manual run:

```bash
# Build --env-file flags (see § Environment)
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)

uv run "${env_args[@]}" python -m scripts.audit_schema_constraint_parity
# Gold-standard reference: a scratch DB freshly built from empty via apply_schema
uv run "${env_args[@]}" python -m scripts.audit_schema_constraint_parity --reference-url "$SCRATCH_URL"
```

Scheduled (production): a daily systemd timer. Install / update:

```bash
sudo cp infra/power-map-schema-parity.service infra/power-map-schema-parity.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now power-map-schema-parity.timer

# Inspect
systemctl list-timers power-map-schema-parity.timer    # next/last run
sudo systemctl start power-map-schema-parity.service   # run once, now
sudo journalctl -u power-map-schema-parity -f          # drift / reference-ahead report
```

---

## Polymorphic ancillary orphan audit & cleanup (issues #324, #326, #319, #609)


Polymorphic rows keyed on `(entity_type, entity_id)` with no FK are stranded when
any path drops the entity alone. The merge/delete paths re-home (or drop) them
first; `scripts/audit_ancillary_orphans.py` is the continuous guard: every
polymorphic table × each hard-deletable type it admits (`<type>.<table>`, plus
`<type>.entity_events_linked` for another entity's event linking the id, #611),
and citations on all seven citable types (`citation.*`). Coverage and the
`import_provenance` `action='error'` exclusion → `docs/ANCILLARY.md` §"Hard delete".
The recovery script stays role_assignment-only (its heuristics are
assignment-specific); anything else goes to manual triage.

```bash
# Build --env-file flags (see § Environment)
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)

# Guard: count orphans (exit 3 if any) — read-only
uv run "${env_args[@]}" python -m scripts.audit_ancillary_orphans

# Cleanup: heuristic re-home + redundant-link purge; manual rows reported only
uv run "${env_args[@]}" python -m scripts.cleanup_role_assignment_ancillary_orphans            # dry run
uv run "${env_args[@]}" python -m scripts.cleanup_role_assignment_ancillary_orphans --execute  # supervised
```

Scheduled (production): a daily audit timer. Install / update:

```bash
sudo cp infra/power-map-ancillary-orphans.service infra/power-map-ancillary-orphans.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now power-map-ancillary-orphans.timer

# Inspect
systemctl list-timers power-map-ancillary-orphans.timer    # next/last run
sudo systemctl start power-map-ancillary-orphans.service   # run once, now
sudo journalctl -u power-map-ancillary-orphans -f          # orphan breakdown on failure
```

---

## Seat-occupancy ratchet (issues #506, #671)


`scripts/audit_seat_occupancy.py` applies usa-wa's occupancy predicate (its spec
D7, outer bounds: the may tier). At each principal's start and each capacity
period's start (plus, PM's addition, the day after a closed period), more **different** people holding a role than its capacity is a
finding, reported as every pair of them. Capacity is the covering
`role_capacity_periods` row's `max_holders` (`valid_to` inclusive; null = no
limit), else the role type's `occupancy` (`single` → 1, otherwise none). No
constraint forbids concurrent holders, because at-large seats need them (#302).

- **Principals only.** A `membership_type` other than `principal` (a military
  substitute serving under a principal on leave) is never a second holder.
- **Same-day handoffs are not findings.** A span ending the day the next begins
  is mid-term succession; an inclusive rule would report 58 of those forever.
- **No span is invented.** An unknown start, or an unknown end that is not
  `is_current`, is out of scope; a current holder runs open-ended.
- **One person twice** on a role is the duplicate audit's shape (#311).
- Archived assignments, roles and periods are not live.

**It is a ratchet, not a zero gate.** `BASELINE` in the script is the measured
production count: 56 on 2026-10-10 (#506, listed on usa-wa#489), 55 after #639
truncated Robinson's legacy House row, 48 after #671's re-pin re-keyed 17 spans,
25 once #671's execute (2026-10-25) landed the lawful 1889–90 multi-member Senate
seats' capacity and the three substitutes, 22 once #703's execute (2026-10-27)
split four merged return tenures (usa-wa#517), 21 once #717's execute
(2026-10-30) archived three never-seated senators' spans (usa-wa#546), and 27 from
#993: the operator raised it ahead of usa-wa's pre-2008 House seats, whose six
appointees have no dated seating (2026-12-08; announced, not clearing a failure). The run
exits 3 only when the count
rises above it; a lower count passes with a WARNING naming the value to lower
`BASELINE` to, in a PR. Never raise it to clear a failure.

**Cross-check.** usa-wa's `assignments_seat_occupancy_may` test lists its pairs
(`store_failures`); a pair on one side only is a predicate divergence, or a PM
overlay such as #639.

Every run logs every pair (`seat overlap: <role> (<role_id>) — <name> (<a_id>) <span>
|| <name> (<b_id>) <span>`; the id alone when a person has no canonical name). A count cannot see a fix and a new defect landing together, so
on a failure diff the pair log against the last passing run to find the new one.

```bash
env_args=()
[ -f /etc/power-map/.env ] && env_args+=(--env-file /etc/power-map/.env)
[ -f .env ] && env_args+=(--env-file .env)

uv run "${env_args[@]}" python -m scripts.audit_seat_occupancy               # ratchet at BASELINE
uv run "${env_args[@]}" python -m scripts.audit_seat_occupancy --baseline 0  # every pair as a failure
```

Scheduled (production): a daily timer. Install / update:

```bash
sudo cp infra/power-map-seat-occupancy.service infra/power-map-seat-occupancy.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now power-map-seat-occupancy.timer

# Inspect
systemctl list-timers power-map-seat-occupancy.timer    # next/last run
sudo systemctl start power-map-seat-occupancy.service   # run once, now
sudo journalctl -u power-map-seat-occupancy -f          # pair log + verdict
```

---

## Readiness uptime guard (issue #347)

Not an integrity audit — an uptime guard — but it carries a timer and surfaces
the same way, so its detail lives here with the rest of the roster. Moved from
`docs/COMMANDS.md` § Scheduled timers (#518-class curation); it existed nowhere
else.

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

Also an uptime guard rather than an integrity audit, and here for the same
reason. Moved from `docs/COMMANDS.md` § Scheduled timers; it existed nowhere
else.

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
`localhost:8000/openapi.json` and compares it with the snapshot in the main
checkout, which is the deployed commit. A difference exits 3, and the journal
names what differs: `info.version`, paths and `components.schemas`, each list
capped at ten names. It catches a schema that depends on runtime configuration,
a deploy that skipped the gate, and a pull with no restart (the versions then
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

The host runs **copies** of `infra/`, made by the install lines in
[COMMANDS.md § Service Management](COMMANDS.md#service-management), so a merged
and pulled change to one does nothing until that line re-runs. On 2026-09-24 two
units had been stale for 15 and 46 days. `scripts/check_infra_drift.py` compares
each file with its copy once a day, from the main checkout (the deployed
commit). `infra/installed.toml` says where each copy lives, because the host
drop-ins are not at `/etc/systemd/system/<name>`. A unit test fails until every
file under `infra/` except `terraform/` is listed there, and until each host
file's path agrees with its `sudo install -t` line.

- **Directives differ** (the files differ once whole-line `#` comments and blank
  lines are dropped), **missing** copy, or an **orphan** (a `power-map*` unit or
  drop-in under `/etc/systemd/system`, `systemctl edit` overrides included, that
  no repo file accounts for), or a **disabled** unit (installed, but the `.wants/`
  link its `WantedBy=` asks for, or `RequiredBy=`'s `.requires/`, is absent):
  exit 3. The journal shows the directive diff.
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
