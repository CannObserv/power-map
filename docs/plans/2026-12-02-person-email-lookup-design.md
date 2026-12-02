# Person lookup by a non-public email (design for #875)

Status: **approved 2026-12-02** (decisions 1–5 as written, scope name `email_lookup:read`). Brief: #875 comment 7350422094. Its pre-flight corrections are in 7350979476.

## Goal

Observo knows its operator only by the email address the exe.dev proxy sends. At sign-off it needs the operator's Power Map Person ULID and displayed name, never the email (CannObserv/observo#852).

Power Map gets an exact, case-insensitive lookup from an address to the Person(s) holding it as an `email` contact method. The lookup returns ULID + displayed name for every active holder. The address never appears in any read, and it never reaches a log on the lookup path.

## Facts that constrain the design (`origin/main` @ `da040cc9`)

- **Storage.** `contact_methods` (`schema.sql:751`) is polymorphic, with no visibility column and no `source_key_id`. Its indexes are `(entity_type, entity_id)` and the case-sensitive `UNIQUE (entity_type, entity_id, contact_type, value)` (`:4294`). Neither serves a lookup by `value`.
- **Stored form.** `EmailNormalizer` keeps email-validator's `normalized` form: domain lowercased, local part's case kept. The observation path and admin entry both use it. Prod on 2026-12-02 (coordinator's measurement): 148 Person `email` rows, 147 distinct once lowercased, one address on two Persons, 5 mixed-case.
- **A Person's contact methods are not public today.** `GET /people/{id}` and `/people/search` don't read them. `search_tsv` is built from names and notes. No matcher reads them (`resolve_entity` goes by identifier). Neither exports nor the dbt project reference them. Only the authenticated admin person page shows them. Roles and assignments serve **their own** contact methods in their details (`roles.py:132`, `assignments.py:152`). Those are separate rows: an address on a Person never shows through a Role or Assignment it holds.
- **Logs.** `uvicorn.access` writes each request line, query string included, to the journal (2,105 `GET …?…` lines in 7 days). `api_request_log` stores the path without the query string, and stores bodies only for `*/observations` (`middleware.py:263`), kept until the 90-day prune. The validation and DataError handlers log the path only.
- **Precedent.** `POST /citations/lookup` (#900) is a read carried in a body: `require_scope("citations:read")`, with `openapi_extra={BUCKET_EXTRA_KEY: "read"}` charging the read bucket.

## Decisions

### 1. Transport: `POST /api/v1/people/lookup-by-email`, address in the body

```
POST /api/v1/people/lookup-by-email        X-API-Key: …
{"email": "Someone@Example.org"}

200 {"data": [{"id": "01K…", "display_name": "Jane Doe"}],
     "meta": {"count": 1, "has_more": false}}
```

- **Not** an `email` parameter on `GET /people/search` (Observo's narrowed ask, 7135988729). A query string writes the address to the journal on every call, and to any proxy hop that logs request lines. A body reaches neither the journal nor `api_request_log`, because the route group is `other`.
- `operation_id="lookupPeopleByEmail"`, a Pydantic `response_model`, and `openapi_extra={BUCKET_EXTRA_KEY: "read"}`.
- **Request.** `email: str`, 1–320 chars. It is normalised by `EmailNormalizer`, the same canonical form as storage. An invalid address is a 422, and the address appears only in that response, to the caller who sent it.
- **Match.** `lower(cm.value) = lower($1)` in SQL, so both sides go through the same function, and that function is also the index expression (§ 5).
- **Response.** Each holder appears once (`DISTINCT` on the Person: a case-variant pair can sit on one Person). It carries only `id` and `display_name` from `v_person_display_names`, which is `null` when the Person has no public name. There are no pronouns, no `archived_at`, and never the contact method. `ORDER BY p.id`, capped at 50 with `limit + 1` for `has_more` (#297). No address answers `data: []`, a 200, the same as for an address held only by an archived Person.
- **The route never logs the address**, not even at debug level. A holder count is the most it may log.

### 2. Gate: a dedicated read scope, `email_lookup:read`, on the read bucket

Option (b) from the brief. A seed row joins `api_key_scope_types` (`INSERT … ON CONFLICT (id) DO NOTHING`, next to `citations:read`). The maintainer grants it per key in Settings → API keys. At deploy, that's Observo's key only.

- **Not (a), any read key.** Any key could use the lookup to confirm whether an address belongs to a Person. Every people read uses (a) because those reads serve public data. This one doesn't.
- **Not (c), only the key that attached the address.** It needs `source_key_id` on `contact_methods` plus a stamp in the write path. It also needs a decision on admin-entered rows, which carry a NULL stamp. If NULL rows match any key, the gate is open to every key with the scope. If they match no key, the admin entry chosen in § 3 can never be looked up. The gate would also strand the mapping when Observo rotates its key, as `op="retract"` strands a rotated key's names (`API_PEOPLE.md`). It would tie the lookup to the observation path, which § 3 advises against.
- **Brute force.** Each call checks one address and spends one read token. The scope keeps the number of keys that can try small.

### 3. How the address gets onto the Person: admin entry is the supported path

The operator adds the address on the Person's admin page (Contacts → Email). That write path already exists, and it normalises the address as the API would. The address never crosses the public API, so it reaches neither the journal nor `api_request_log`.

The observation path (`POST /people/observations` with `contact_methods`) stays as it is, but this design doesn't recommend it for this use:

- The request body, address included, is stored in `api_request_log` and shown in admin Activity until the 90-day prune.
- It can address an existing Person only by an identifier. For Observo that means `pm_person_id` + the ULID, and an unknown one is rejected `pm_id_not_found`. So Observo would need the mapping before it could store it.

Neither path changes: this issue adds no code on the write side.

### 4. Archived and merged Persons

- **Archived: not returned.** A sign-off must name a live Person. An archived Person is a record a curator retired, and #481 already rejects observations against one. There is no `include_archived` switch, because Observo has no use for one (YAGNI). An address held only by an archived Person answers `data: []`, the same as no holder. That reveals nothing, and the operator then asks a curator to fix the record.
- **Merged: falls out of the merge.** `merge_person_into` re-points the loser's `contact_methods` to the winner in the merge transaction (`person_merge.py:429`, which drops exact duplicates). The loser id is gone from `people`, so the lookup returns only the survivor, and it needs no tombstone read. A case-variant pair that survives the merge on the winner gives one result, through the `DISTINCT`. A caller holding a stale ULID still gets `410` + `merged_into` from `GET /people/{id}` (#607).
- **Hard-deleted:** `delete_entity_ancillary` removes the rows (#605), so there is no holder.

### 5. Index: a partial, non-unique expression index

```sql
CREATE INDEX IF NOT EXISTS idx_contact_methods_person_email_lower
    ON contact_methods (lower(value))
    WHERE entity_type = 'person' AND contact_type = 'email';
```

- `IF NOT EXISTS` makes it idempotent. There's no reconciliation `DO` block: that rule covers inline `CHECK`/`FK`/`ON DELETE`. The build is trivial at about 150 rows.
- **Not unique.** One address is held by two Persons today, and the lookup's `count > 1` exists to surface duplicates like that one. Uniqueness would block the admin entry and observations that the merge workflow resolves later.
- The query repeats the partial predicate word for word so the planner can use the index. The schema-parity audit covers unique indexes only, so it needs no change.

## Wire, version, docs

- New route: a minor bump to **0.92.0** (`pyproject.toml` + `package.json`), with the client regenerated (`scripts.regenerate_client`). Observo moves off `power-map-client` 0.76.0 to pick it up.
- `docs/API_PEOPLE.md`: an endpoint row and a short subsection covering the scope, transport, match rule, archived and merged behaviour, and the admin-entry recommendation (about 8,003 + 400 tokens, under the 10,000 doc budget). `PUBLIC_API.md` is over budget, so it gets no new text.

## Testing (TDD, in the implementation PR)

- **Route:** case-insensitive match on both sides; each Person once when it holds two case variants; every holder, ordered by id; archived holder omitted; `data: []` when there's no holder; 422 on an invalid address; 403 without the scope; 401 on a bad key; the response never contains the address (asserted on the raw body).
- **Merge seam:** attach to the loser, merge, and the lookup returns the winner only.
- **Log seam (through the middleware):** a lookup writes an `api_request_log` row with a NULL `request_body` and a path without the address.
- **Rate limit:** the path is in the installed read-semantic set (`kind_for_request` → `read`).
- **Schema:** the scope seed row exists, and so does the index (`pg_indexes`). `EXPLAIN` uses it under `enable_seqscan=off`.
- **Contract:** OpenAPI has `lookupPeopleByEmail` and no `email` query parameter on `searchPeople`.

## Out of scope

- An `email` parameter on `GET /people/search` (§ 1), and phone lookup.
- Key provenance on `contact_methods` (option (c)).
- Redacting contact values from captured observation bodies. That's a follow-up only if Observo chooses the observation path.
- Storing the email as a Person identifier, since identifiers are served publicly.
- Observo's export and sign-off work (CannObserv/observo#852).
- `PUBLIC_API.md:25`, which is already inaccurate (see 7350979476 § 6).

## Operator decisions (approved 2026-12-02)

1. Transport: `POST /people/lookup-by-email`, body only (§ 1).
2. Gate: scope `email_lookup:read`, granted to Observo's key at deploy (§ 2).
3. Attach: admin entry recommended; observation not recommended, but left working (§ 3).
4. Archived not returned; merged handled by the merge itself (§ 4).
5. Index: partial, non-unique, on `lower(value)` (§ 5).
