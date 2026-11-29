"""The suggestion store's field-agnostic machinery (#877, generalized for #303 step 3).

Org kinds (``src/core/classification.py``) and role types
(``src/core/role_classification.py``) keep their answers in the same
append-only ``classification_suggestions`` table and their Jev runs in
``classification_runs``. What is the same for both lives here, parameterized by
a :class:`FieldSpec`: the latest answers, the manual-row decision protocol, the
merge carry, the rules and Jev writes, and the Jev ask loop.

What differs stays in each field's module: the rules source, the Jev question
and its state, the backlog, and the one ``UPDATE`` of the resolved column. That
last split is deliberate: each module is the only writer of its column, which
the write sweeps check by reading the literal SQL.

Design: ``docs/plans/2026-11-28-303-step-3-role-type-suggestions.md``.
"""

import asyncio
import json
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

import asyncpg
import httpx

from src.core import jev_client as jc
from src.core.db import generate_id
from src.core.logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class FieldSpec:
    """One classified field: where its answers, its entity and its vocabulary live."""

    # classification_suggestions.entity_type, and the field in both tables.
    entity_type: str
    field: str
    # The classified entity's table (keyed by ``id``, with ``archived_at``).
    table: str
    # The vocabulary table, keyed by ``slug``.
    vocab_table: str
    # How messages name the entity and a value: "organization" / "kind".
    entity_noun: str
    value_noun: str


ORG_KIND = FieldSpec(
    "organization", "org_kind", "organizations", "org_kinds", "organization", "kind"
)
ROLE_TYPE = FieldSpec("role", "role_type", "roles", "role_types", "role", "type")

Action = Literal["accept", "set", "dismiss", "clear"]
ACTIONS: tuple[Action, ...] = ("accept", "set", "dismiss", "clear")
DECIDING_ACTIONS = frozenset({"accept", "set", "dismiss"})


class DecisionError(ValueError):
    """An operator decision that can't be recorded; the message is safe to show."""


# --- answers and decisions ------------------------------------------------


def _latest_sql(spec: FieldSpec) -> str:
    return f"""
SELECT DISTINCT ON (source)
       source, value, manual_action, accepted_source, confidence, model, note, created_by,
       created_at
FROM classification_suggestions
WHERE entity_type = '{spec.entity_type}' AND entity_id = $1 AND field = '{spec.field}'
  AND ignored_at IS NULL
ORDER BY source, created_at DESC, id DESC
"""


def touched(spec: FieldSpec, ref: str) -> str:
    """SQL: an operator has acted on the entity at *ref*: any ``manual`` row, an
    ignored one included. Bulk accept's test, and the review queue's for ``ready``."""
    return f"""EXISTS (
    SELECT 1 FROM classification_suggestions t
    WHERE t.entity_type = '{spec.entity_type}' AND t.entity_id = {ref}
      AND t.field = '{spec.field}' AND t.source = 'manual')"""


async def latest_answers(
    db: asyncpg.Connection, spec: FieldSpec, entity_id: str
) -> dict[str, asyncpg.Record]:
    """Each source's current answer for an entity, keyed by source; ignored rows skipped."""
    return {r["source"]: r for r in await db.fetch(_latest_sql(spec), entity_id)}


def is_deciding(manual: asyncpg.Record | None) -> bool:
    """True when a latest ``manual`` row decides: accept, set or dismiss."""
    return manual is not None and manual["manual_action"] in DECIDING_ACTIONS


async def prepare_decision(
    db: asyncpg.Connection,
    spec: FieldSpec,
    *,
    entity_id: str,
    action: Action,
    value: str | None,
    source: str | None,
    user_id: str | None,
    note: str | None,
    untouched_only: bool,
    undecided_only: bool,
) -> str | None:
    """Lock the entity, check the decision, write its ``manual`` row; return the value's id.

    Call inside a transaction, then set the resolved column to the returned id
    (None for ``dismiss`` / ``clear``) in that same transaction: the caller owns
    the column. The checks and their messages are each field's
    ``record_decision`` contract; see :func:`src.core.classification.record_decision`.
    """
    noun = spec.value_noun
    if action not in ACTIONS:
        raise DecisionError(f"unknown action: {action!r}")
    if action in ("accept", "set") and not value:
        raise DecisionError(f"{action} needs a {noun}")
    if action == "accept" and source not in ("rules", "jev"):
        raise DecisionError("accept needs the source whose answer it takes (rules or jev)")
    locked = await db.fetchval(
        f"SELECT id FROM {spec.table} WHERE id=$1 AND archived_at IS NULL FOR UPDATE", entity_id
    )
    if locked is None:
        raise DecisionError(f"{spec.entity_noun} {entity_id} not found or archived")
    if untouched_only and await db.fetchval(f"SELECT {touched(spec, '$1')}", entity_id):
        raise DecisionError("an operator has acted on it")
    if undecided_only and is_deciding((await latest_answers(db, spec, entity_id)).get("manual")):
        raise DecisionError("already decided (stale page?)")
    value_id = None
    if action in ("accept", "set"):
        value_id = await db.fetchval(f"SELECT id FROM {spec.vocab_table} WHERE slug=$1", value)
        if value_id is None:
            raise DecisionError(f"unknown {noun}: {value!r}")
    if action == "accept":
        current = (await latest_answers(db, spec, entity_id)).get(source)
        if current is None or current["value"] != value:
            raise DecisionError(f"{source} no longer suggests {value!r} (stale page?)")
        note = note or f"accepted {source}"
    await insert_manual(
        db,
        spec,
        entity_id=entity_id,
        action=action,
        value=value if action in ("accept", "set") else None,
        source=source if action == "accept" else None,
        user_id=user_id,
        note=note,
    )
    return value_id


async def insert_manual(
    db: asyncpg.Connection,
    spec: FieldSpec,
    *,
    entity_id: str,
    action: Action,
    value: str | None,
    source: str | None = None,
    user_id: str | None = None,
    note: str | None = None,
) -> None:
    """Write one ``manual`` row as given: no lock, no checks (the caller's job)."""
    await db.execute(
        "INSERT INTO classification_suggestions"
        " (id, entity_type, entity_id, field, source, value, manual_action, accepted_source,"
        "  note, created_by)"
        " VALUES ($1, $2, $3, $4, 'manual', $5, $6, $7, $8, $9)",
        generate_id(),
        spec.entity_type,
        entity_id,
        spec.field,
        value,
        action,
        source,
        note,
        user_id,
    )


async def carry_decision_on_merge(
    db: asyncpg.Connection, spec: FieldSpec, *, loser_id: str, survivor_id: str
) -> bool:
    """Move a merge loser's decision onto the survivor; drop the loser's other rows.

    Run inside the merge's transaction, before the loser row goes. The survivor
    keeps its own decision; when it has none, it takes the loser's ``manual``
    rows, and True is returned: the caller then copies the loser's resolved
    column onto the survivor. The loser's derived ``rules`` and ``jev`` rows are
    deleted, since they describe an identity that no longer exists.
    """
    survivor_decided = is_deciding((await latest_answers(db, spec, survivor_id)).get("manual"))
    loser_decision = (await latest_answers(db, spec, loser_id)).get("manual")
    carried = not survivor_decided and is_deciding(loser_decision)
    if carried:
        await db.execute(
            "UPDATE classification_suggestions SET entity_id=$1"
            " WHERE entity_type=$3 AND field=$4 AND entity_id=$2 AND source='manual'",
            survivor_id,
            loser_id,
            spec.entity_type,
            spec.field,
        )
        # The moved rows keep their timestamps, so a newer `clear` of the
        # survivor's own would still read as latest. Restate the carried decision.
        await db.execute(
            "INSERT INTO classification_suggestions"
            " (id, entity_type, entity_id, field, source, value, manual_action, accepted_source,"
            "  note)"
            " VALUES ($1, $2, $3, $4, 'manual', $5, $6, $7, $8)",
            generate_id(),
            spec.entity_type,
            survivor_id,
            spec.field,
            loser_decision["value"],
            loser_decision["manual_action"],
            loser_decision["accepted_source"],
            f"carried from merged {loser_id}",
        )
    await db.execute(
        "DELETE FROM classification_suggestions WHERE entity_type=$1 AND entity_id=$2",
        spec.entity_type,
        loser_id,
    )
    return carried


async def insert_rules(
    db: asyncpg.Connection,
    spec: FieldSpec,
    rows: Sequence[tuple[str, str, str | None]],
    *,
    version: str,
) -> int:
    """Insert ``(entity_id, value, note)`` rules rows in one transaction; return how many."""
    if not rows:
        return 0
    async with db.transaction():
        await db.executemany(
            "INSERT INTO classification_suggestions"
            " (id, entity_type, entity_id, field, source, value, model, note)"
            " VALUES ($1, $2, $3, $4, 'rules', $5, $6, $7)",
            [
                (generate_id(), spec.entity_type, eid, spec.field, value, version, note)
                for eid, value, note in rows
            ],
        )
    return len(rows)


# --- Jev: ask, store, record the run ----------------------------------------

# pg_try_advisory_lock key: one drain at a time across workers and processes,
# for both fields (rules and Jev writes, and bulk accept's plan-then-accept).
# --- bulk accept: what both fields' plans share ------------------------------


@dataclass(frozen=True)
class JevView:
    """An entity's live Jev answer, as bulk accept weighs it."""

    value: str
    confidence: float | None
    model: str


@dataclass
class BulkResult:
    """What a bulk-accept run wrote: acceptances by ``(source, value)``, entities it
    skipped with the reason, and (role types) titles it fixed on the way (D3)."""

    accepted: Counter = field(default_factory=Counter)
    skipped: list[tuple[str, str]] = field(default_factory=list)
    retitled: int = 0


DRAIN_LOCK_KEY = 8770002

# Jev requests in flight at once; answers are stored after each group.
CONCURRENCY = 4
# Consecutive groups with no answer before a run gives up (the API is down).
MAX_DEAD_GROUPS = 2

DrainStatus = Literal["ok", "partial", "failed", "busy", "disabled", "idle"]
Origin = Literal["wake", "tick", "cli", "timer", "reask"]
AskFn = Callable[..., Awaitable[jc.JevAnswer]]
# Loads what Jev is asked about the given entities: (state per id, criteria).
LoadFn = Callable[[asyncpg.Connection, Sequence[str]], Awaitable[tuple[dict[str, Any], dict]]]


@dataclass
class DrainResult:
    """What one drain did. ``busy``/``disabled``/``idle`` asked nothing."""

    status: DrainStatus
    rules_written: int = 0
    asked: int = 0
    answered: int = 0
    failed: int = 0
    input_tokens: int = 0
    error: str | None = None
    # A failure that asking again won't fix: no key, a 4xx, a malformed reply,
    # another model answering. The timer alerts on one at once (#833).
    permanent: bool = False
    # The role-type drain that ran after the org kinds, under the same lock
    # (#303 step 3); None when this result is itself a field's own, or busy.
    roles: "DrainResult | None" = None


def _retire_jev_sql(spec: FieldSpec) -> str:
    return f"""
UPDATE classification_suggestions SET ignored_at = clock_timestamp()
WHERE entity_type = '{spec.entity_type}' AND entity_id = $1 AND field = '{spec.field}'
  AND source = 'jev' AND model = $2 AND ignored_at IS NULL
"""


def _insert_jev_sql(spec: FieldSpec) -> str:
    # Only for an entity still active: one archived, merged away or deleted while
    # its request was in flight gets no row (the table has no FK to catch an orphan).
    return f"""
INSERT INTO classification_suggestions
    (id, entity_type, entity_id, field, source, value, confidence, probabilities,
     model, input_tokens)
SELECT $1::text, '{spec.entity_type}', $2::text, '{spec.field}', 'jev', $3::text, $4::float8,
       $5::jsonb, $6::text, $7::int
WHERE EXISTS (SELECT 1 FROM {spec.table} WHERE id = $2::text AND archived_at IS NULL)
ON CONFLICT (entity_type, entity_id, field, model)
    WHERE source = 'jev' AND ignored_at IS NULL
DO NOTHING
"""


_INSERT_RUN_SQL = """
INSERT INTO classification_runs
    (id, field, origin, status, model, asked, answered, failed, input_tokens,
     error, started_at)
VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
"""


async def store_answers(
    db: asyncpg.Connection,
    spec: FieldSpec,
    answers: Sequence[tuple[str, jc.JevAnswer]],
    *,
    replace: bool,
) -> None:
    """Insert one ``jev`` row per answer; with *replace*, retire the live one first."""
    if not answers:
        return
    async with db.transaction():
        for entity_id, a in answers:
            if replace:
                await db.execute(_retire_jev_sql(spec), entity_id, a.model)
            await db.execute(
                _insert_jev_sql(spec),
                generate_id(),
                entity_id,
                a.kind,
                a.confidence,
                json.dumps(a.probabilities) if a.probabilities is not None else None,
                a.model,
                a.input_tokens,
            )


async def _ask_all(
    db: asyncpg.Connection,
    spec: FieldSpec,
    ids: Sequence[str],
    *,
    load: LoadFn,
    ask: AskFn,
    client: httpx.AsyncClient,
    api_key: str,
    model: str,
    replace: bool,
) -> DrainResult:
    """Ask Jev about each entity, a few at a time, storing each group's answers.

    An entity with no state (merged or deleted since the backlog was read) is
    left out, not asked: the run goes on with the rest.
    """
    states, crit = await load(db, ids)
    ids = [i for i in ids if i in states]
    result = DrainResult(status="ok")
    dead_groups = 0
    for start in range(0, len(ids), CONCURRENCY):
        group = ids[start : start + CONCURRENCY]
        replies = await asyncio.gather(
            *(ask(states[i], crit, api_key=api_key, model=model, client=client) for i in group),
            return_exceptions=True,
        )
        result.asked += len(group)
        answers: list[tuple[str, jc.JevAnswer]] = []
        stop = False
        for entity_id, reply in zip(group, replies, strict=True):
            if isinstance(reply, jc.JevAnswer) and reply.model != model:
                reply = jc.JevError(f"answered by {reply.model}, not the pinned {model}")
            if isinstance(reply, jc.JevAnswer):
                answers.append((entity_id, reply))
                result.input_tokens += reply.input_tokens
            elif isinstance(reply, jc.JevError):
                result.failed += 1
                result.error = str(reply)
                result.permanent = result.permanent or not reply.transient
                stop = stop or reply.auth
            else:
                raise reply
        await store_answers(db, spec, answers, replace=replace)
        result.answered += len(answers)
        dead_groups = 0 if answers else dead_groups + 1
        if stop or dead_groups >= MAX_DEAD_GROUPS:
            break
    if result.failed:
        result.status = "partial" if result.answered else "failed"
    return result


async def ask_and_record(
    db: asyncpg.Connection,
    spec: FieldSpec,
    ids: Sequence[str],
    *,
    load: LoadFn,
    origin: Origin,
    ask: AskFn,
    client: httpx.AsyncClient | None,
    replace: bool,
) -> DrainResult:
    """Ask about *ids* and write the run row (there is always one here)."""
    started = datetime.now(UTC)
    model = jc.get_model()
    api_key = jc.get_api_key()
    kw = {"load": load, "ask": ask, "api_key": api_key, "model": model, "replace": replace}
    if not api_key:
        result = DrainResult(status="failed", error=f"{jc.API_KEY_ENV} is not set", permanent=True)
    elif client is None:
        async with httpx.AsyncClient() as own:
            result = await _ask_all(db, spec, ids, client=own, **kw)
    else:
        result = await _ask_all(db, spec, ids, client=client, **kw)
    await db.execute(
        _INSERT_RUN_SQL,
        generate_id(),
        spec.field,
        origin,
        result.status,
        model,
        result.asked,
        result.answered,
        result.failed,
        result.input_tokens,
        result.error,
        started,
    )
    if result.failed:
        logger.warning(
            "classification %s %s: %d/%d Jev answers failed (%s)",
            spec.field,
            origin,
            result.failed,
            result.asked,
            result.error,
        )
    return result


# --- health ----------------------------------------------------------------

_HEALTH_SQL = """
SELECT max(finished_at) FILTER (WHERE answered > 0) AS last_success,
       count(*) FILTER (WHERE failed > 0 AND finished_at >= now() - interval '7 days')
           AS failed_7d,
       COALESCE(sum(input_tokens), 0) AS tokens_all,
       COALESCE(sum(input_tokens) FILTER (
           WHERE finished_at >= date_trunc('month', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'),
           0) AS tokens_month
FROM classification_runs
WHERE field = $1
"""


async def run_stats(db: asyncpg.Connection, spec: FieldSpec) -> asyncpg.Record:
    """One field's run totals: ``last_success``, ``failed_7d``, ``tokens_all``, ``tokens_month``."""
    return await db.fetchrow(_HEALTH_SQL, spec.field)


async def last_answered_at(db: asyncpg.Connection, spec: FieldSpec) -> datetime | None:
    """When a run last stored a Jev answer for *spec* (any origin), or None."""
    return await db.fetchval(
        "SELECT max(finished_at) FROM classification_runs WHERE field = $1 AND answered > 0",
        spec.field,
    )
