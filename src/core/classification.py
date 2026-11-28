"""Org-kind classification: suggestion sources and operator decisions (#877).

Every source's answer for a classified field is an append-only row in
``classification_suggestions``: ``rules`` (derived from identifiers), ``jev``
(TypeSafe, phase 2) and ``manual`` (an operator). Sources only *suggest*. The
resolved kind, ``organizations.org_kind_id``, is written by
:func:`record_decision` and :func:`carry_kind_on_merge` alone: an operator's
decision, the operator-run bulk accept, or a merge keeping a decision. No
producer, applier or importer path sets it, and
``tests/core/test_classification_write_sweep.py`` holds every other module to
that.

The drain (:func:`drain`, phase 2) runs the sources: rules for every active
org, then Jev for the orgs with no live answer from the pinned model. It runs
in-process (``src/core/classification_drainer.py``), from the CLI and from the
daily timer (``scripts/classify_suggestions.py``), one at a time under a
Postgres advisory lock. It writes suggestions and run rows only. After the
org kinds it runs the role types under the same lock
(``src/core/role_classification.py``); what the two fields share lives in
``src/core/classification_store.py``.

Design: ``docs/plans/2026-11-24-org-kind-suggestions-design.md``.
"""

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, get_args

import asyncpg
import httpx

from src.core import classification_store as cs
from src.core import jev_client as jc
from src.core import org_kind_question as q
from src.core import role_classification as rc
from src.core.classification_store import ACTIONS as ACTIONS
from src.core.classification_store import DECIDING_ACTIONS as DECIDING_ACTIONS
from src.core.classification_store import DRAIN_LOCK_KEY as DRAIN_LOCK_KEY
from src.core.classification_store import (
    ORG_KIND,
    Action,
    AskFn,
    DecisionError,
    DrainResult,
    Origin,
)
from src.core.classification_store import DrainStatus as DrainStatus
from src.core.classification_store import is_deciding as is_deciding
from src.core.logging import get_logger

logger = get_logger(__name__)

# rules-2 (2026-11-27): one identifier-type rule retired (the seed in schema.sql says which).
RULES_VERSION = "rules-2"

SOURCES = ("rules", "jev", "manual")


def rules_kind(implied: Iterable[tuple[str, str]]) -> tuple[str | None, str | None]:
    """Return ``(kind, note)`` from an org's ``(kind, identifier_type_slug)`` pairs.

    The pairs are the org's identifiers whose type implies a kind
    (``entity_identifier_types.implies_org_kind_id``, reference data seeded in
    ``schema.sql``). ``(None, None)``: no rule applies. ``("none", note)``: the
    identifiers point to different kinds, and the note names them.
    """
    found = sorted(set(implied))
    kinds = {k for k, _ in found}
    if not kinds:
        return None, None
    if len(kinds) == 1:
        return kinds.pop(), None
    by_kind: dict[str, str] = {}
    for kind, slug in found:
        by_kind.setdefault(kind, slug)
    return "none", "conflict: " + ", ".join(f"{k} ({s})" for k, s in sorted(by_kind.items()))


def _touched(org_ref: str) -> str:
    """SQL: an operator has acted on the org at *org_ref* (:func:`cs.touched`)."""
    return cs.touched(ORG_KIND, org_ref)


async def latest_answers(db: asyncpg.Connection, org_id: str) -> dict[str, asyncpg.Record]:
    """Each source's current answer for an org, keyed by source; ignored rows skipped."""
    return await cs.latest_answers(db, ORG_KIND, org_id)


async def is_decided(db: asyncpg.Connection, org_id: str) -> bool:
    """True when the org's latest manual row is accept, set or dismiss."""
    return is_deciding((await latest_answers(db, org_id)).get("manual"))


async def record_decision(
    db: asyncpg.Connection,
    *,
    org_id: str,
    action: Action,
    kind: str | None = None,
    source: str | None = None,
    user_id: str | None = None,
    note: str | None = None,
    untouched_only: bool = False,
    undecided_only: bool = False,
) -> None:
    """Record an operator decision on an org's kind, atomically.

    - ``set``: any kind. ``accept``: the kind ``source`` currently answers,
      recorded as the row's ``accepted_source``. Both write a ``manual`` row
      and set ``org_kind_id``.
    - ``dismiss``: decided, with no kind. ``clear``: back to undecided.
      Both clear ``org_kind_id``.

    With *untouched_only* (bulk accept), an org with any ``manual`` row is
    refused: the check runs under the org's row lock, so an operator's
    decision made after the run was planned still wins. With
    *undecided_only* (the review queue), an org whose latest ``manual`` row
    decides is refused the same way: a decision made elsewhere since the
    page loaded is never overwritten from a stale row.

    Raises :class:`DecisionError` for an unknown or archived org, an unknown
    kind, an ``accept`` whose source no longer answers that kind, or (with
    *untouched_only* / *undecided_only*) an org an operator has acted on or
    decided.
    """
    async with db.transaction():
        kind_id = await cs.prepare_decision(
            db,
            ORG_KIND,
            entity_id=org_id,
            action=action,
            value=kind,
            source=source,
            user_id=user_id,
            note=note,
            untouched_only=untouched_only,
            undecided_only=undecided_only,
        )
        await db.execute("UPDATE organizations SET org_kind_id=$1 WHERE id=$2", kind_id, org_id)
    logger.info("org kind decision org=%s action=%s kind=%s", org_id, action, kind)


async def carry_kind_on_merge(db: asyncpg.Connection, *, loser_id: str, survivor_id: str) -> None:
    """Merge the loser's classification into the survivor (#877 D2/D3).

    Run inside the merge's transaction, before the loser row goes. The survivor
    keeps its own decision; when it has none, it takes the loser's ``manual``
    rows and resolved kind. The loser's derived ``rules`` and ``jev`` rows are
    deleted: they describe an identity that no longer exists. Survivor rules are
    recomputed by the next rules run, because its identifiers changed.
    """
    if await cs.carry_decision_on_merge(db, ORG_KIND, loser_id=loser_id, survivor_id=survivor_id):
        await db.execute(
            "UPDATE organizations SET org_kind_id ="
            " (SELECT org_kind_id FROM organizations WHERE id=$2) WHERE id=$1",
            survivor_id,
            loser_id,
        )


@dataclass(frozen=True)
class RulesChange:
    """One rules row to insert: the org's answer differs from its latest rules row."""

    org_id: str
    value: str
    note: str | None
    previous: str | None


_RULES_INPUT_SQL = """
SELECT o.id AS org_id,
       -- Zipped by position in plan_rules: both aggregates share one ORDER BY.
       COALESCE(array_agg(k.slug ORDER BY t.slug) FILTER (WHERE k.slug IS NOT NULL), '{}')
           AS kinds,
       COALESCE(array_agg(t.slug ORDER BY t.slug) FILTER (WHERE k.slug IS NOT NULL), '{}')
           AS type_slugs,
       (SELECT s.value FROM classification_suggestions s
         WHERE s.entity_type = 'organization' AND s.entity_id = o.id
           AND s.field = 'org_kind' AND s.source = 'rules' AND s.ignored_at IS NULL
         ORDER BY s.created_at DESC, s.id DESC LIMIT 1) AS previous
FROM organizations o
LEFT JOIN identifiers i ON i.entity_id = o.id
LEFT JOIN entity_identifier_types t
       ON t.id = i.entity_identifier_type_id AND t.entity_type = 'organization'
LEFT JOIN org_kinds k ON k.id = t.implies_org_kind_id
WHERE o.archived_at IS NULL
GROUP BY o.id
ORDER BY o.id
"""


async def plan_rules(db: asyncpg.Connection) -> list[RulesChange]:
    """The rules rows a run would insert, for every active org.

    A row is planned only when the answer changed: a kind where there was none
    or a different one, ``none`` + note on conflicting identifiers, and
    ``none`` ("no rule applies") when an earlier answer has lost its
    identifier. An org with no rule and no earlier answer gets nothing: an
    absent rules row already means "no rule".
    """
    changes = []
    for r in await db.fetch(_RULES_INPUT_SQL):
        kind, note = rules_kind(zip(r["kinds"], r["type_slugs"], strict=True))
        previous = r["previous"]
        if kind is None:
            if previous is None or previous == "none":
                continue
            kind, note = "none", "no rule applies"
        if kind == previous:
            continue
        changes.append(RulesChange(r["org_id"], kind, note, previous))
    return changes


async def apply_rules(db: asyncpg.Connection, changes: Iterable[RulesChange]) -> int:
    """Insert the planned rules rows in one transaction; return how many."""
    rows = [(c.org_id, c.value, c.note) for c in changes]
    return await cs.insert_rules(db, ORG_KIND, rows, version=RULES_VERSION)


# --- bulk accept (phase 3) ------------------------------------------------

# The Jev kinds bulk accept trusts, per answering model: the kinds that cleared
# the gold set's bar (>= 90 % precision on >= 20 answers at the threshold, design
# D6), approved by the operator 2026-11-27 (#877). A model not listed is trusted
# for nothing, so a model change means a re-score before any of its answers is
# bulk-accepted.
TRUSTED_JEV_KINDS: dict[str, frozenset[str]] = {
    "jev-1.14.0": frozenset({"association", "business", "government", "legislature"}),
}

QueueReason = Literal["disagree", "conflict", "low", "untrusted", "none", "unanswered"]
# In the order the bulk-accept report lists them.
QUEUE_REASONS: tuple[QueueReason, ...] = get_args(QueueReason)


@dataclass(frozen=True)
class JevView:
    """An org's live Jev answer, as bulk accept weighs it."""

    value: str
    confidence: float | None
    model: str


def bulk_outcome(
    rules: tuple[str, str | None] | None, jev: JevView | None, *, threshold: float
) -> tuple[str, str | None]:
    """What bulk accept does with an org's live answers (design D7, amended).

    *rules* is the latest rules ``(value, note)``, *jev* the live Jev answer.
    Returns ``("rules" | "jev", kind)`` to accept, or ``(reason, None)`` to
    leave the org for the review queue:

    - a rules kind is accepted by definition (decision C) unless Jev answers
      anything else (``disagree``), at any confidence;
    - rules found conflicting identifiers: ``conflict``;
    - with no rules kind, a Jev kind is accepted at or above *threshold* on a
      kind trusted for its model; otherwise ``low``, ``untrusted``, ``none``,
      or ``unanswered``.
    """
    rules_value, rules_note = rules or (None, None)
    if rules_value == "none" and (rules_note or "").startswith("conflict"):
        return "conflict", None
    if rules_value and rules_value != "none":
        if jev is None or jev.value == rules_value:
            return "rules", rules_value
        return "disagree", None
    if jev is None:
        return "unanswered", None
    if jev.value == "none":
        return "none", None
    if jev.confidence is None or jev.confidence < threshold:
        return "low", None
    if jev.value not in TRUSTED_JEV_KINDS.get(jev.model, frozenset()):
        return "untrusted", None
    return "jev", jev.value


@dataclass(frozen=True)
class BulkItem:
    """One org's bulk-accept outcome: a ``source`` and ``kind`` to accept, or a ``reason``."""

    org_id: str
    rules: str | None
    jev: str | None
    confidence: float | None
    source: Literal["rules", "jev"] | None
    kind: str | None
    # The accepted answer's model: the rules version or the Jev model.
    model: str | None
    reason: QueueReason | None


# Each org's latest live rules and jev answers.
_LIVE_CTE = """
live AS (
    SELECT DISTINCT ON (entity_id, source) entity_id, source, value, note, confidence, model
    FROM classification_suggestions
    WHERE entity_type = 'organization' AND field = 'org_kind'
      AND source IN ('rules', 'jev') AND ignored_at IS NULL
    ORDER BY entity_id, source, created_at DESC, id DESC)
"""

# Active orgs with no kind and no manual row at all, with their live answers.
_BULK_INPUT_SQL = f"""
WITH {_LIVE_CTE}
SELECT o.id AS org_id,
       r.value AS rules_value, r.note AS rules_note, r.model AS rules_model,
       j.value AS jev_value, j.confidence AS jev_confidence, j.model AS jev_model
FROM organizations o
LEFT JOIN live r ON r.entity_id = o.id AND r.source = 'rules'
LEFT JOIN live j ON j.entity_id = o.id AND j.source = 'jev'
WHERE o.archived_at IS NULL AND o.org_kind_id IS NULL
  AND NOT {_touched("o.id")}
ORDER BY o.id
"""


def _row_outcome(r: asyncpg.Record, *, threshold: float) -> tuple[str, str | None]:
    """:func:`bulk_outcome` on a row of live answers: the one reading of a row that
    the bulk plan and the review queue share, so they can't weigh it differently."""
    rules = (r["rules_value"], r["rules_note"]) if r["rules_value"] else None
    jev = JevView(r["jev_value"], r["jev_confidence"], r["jev_model"]) if r["jev_value"] else None
    return bulk_outcome(rules, jev, threshold=threshold)


async def plan_bulk_accept(db: asyncpg.Connection, *, threshold: float) -> list[BulkItem]:
    """Every active, untouched org with no kind, and what bulk accept would do with it."""
    items = []
    for r in await db.fetch(_BULK_INPUT_SQL):
        outcome, kind = _row_outcome(r, threshold=threshold)
        accepted = outcome in ("rules", "jev")
        items.append(
            BulkItem(
                org_id=r["org_id"],
                rules=r["rules_value"],
                jev=r["jev_value"],
                confidence=r["jev_confidence"],
                source=outcome if accepted else None,
                kind=kind,
                model=(r["rules_model"] if outcome == "rules" else r["jev_model"])
                if accepted
                else None,
                reason=None if accepted else outcome,
            )
        )
    return items


@dataclass
class BulkResult:
    """What a bulk-accept run wrote: acceptances by ``(source, kind)``, and orgs it skipped."""

    accepted: Counter = field(default_factory=Counter)
    skipped: list[tuple[str, str]] = field(default_factory=list)


async def apply_bulk_accept(
    db: asyncpg.Connection, items: Iterable[BulkItem], *, user_id: str
) -> BulkResult:
    """Accept each planned item through :func:`record_decision`, one transaction per org.

    Queued items are passed over. An org an operator reached after the plan, or
    whose answer changed since, is skipped with the reason and left as it is.
    """
    result = BulkResult()
    for item in items:
        if item.source is None:
            continue
        try:
            await record_decision(
                db,
                org_id=item.org_id,
                action="accept",
                kind=item.kind,
                source=item.source,
                user_id=user_id,
                note=f"bulk accept {item.model}",
                untouched_only=True,
            )
        except DecisionError as e:
            result.skipped.append((item.org_id, str(e)))
        else:
            result.accepted[(item.source, item.kind)] += 1
    return result


async def run_bulk_accept(
    db: asyncpg.Connection, *, threshold: float, user_id: str
) -> tuple[list[BulkItem], BulkResult] | None:
    """Plan and apply a bulk accept under ``DRAIN_LOCK_KEY``; None when a drain holds it.

    The lock keeps the drain's rules and Jev writes out from between the plan
    and the acceptances, so an answer that would make a disagreement can't
    arrive after the plan and be overruled by it.
    """
    if not await db.fetchval("SELECT pg_try_advisory_lock($1)", DRAIN_LOCK_KEY):
        return None
    try:
        items = await plan_bulk_accept(db, threshold=threshold)
        return items, await apply_bulk_accept(db, items, user_id=user_id)
    finally:
        await db.execute("SELECT pg_advisory_unlock($1)", DRAIN_LOCK_KEY)


# --- the public wire (phase 3c, design D9) -------------------------------

KindSource = Literal["rules", "ai", "operator"]
# org_kind_source on the public API: who decided the resolved kind.
KIND_SOURCES: tuple[KindSource, ...] = get_args(KindSource)


def kind_source(action: str | None, accepted_source: str | None) -> KindSource | None:
    """Who decided an org's kind, from its latest ``manual`` row, in wire terms.

    An accept names the source it took (``jev`` shown as ``ai``, vendor-neutral
    as on the admin panel); a set is the ``operator``'s own choice. A dismiss,
    a clear or no decision has no kind, so no source.
    """
    if action == "set":
        return "operator"
    if action == "accept":
        return "ai" if accepted_source == "jev" else "rules"
    return None


# --- the review queue (phase 3b, design D5) -------------------------------

ReviewReason = Literal["disagree", "conflict", "low", "untrusted", "none", "unanswered", "cleared"]
# The queue's reasons: bulk accept's, then a cleared org whose answers it would take.
REVIEW_REASONS: tuple[ReviewReason, ...] = get_args(ReviewReason)
_DISPUTES = frozenset({"disagree", "conflict"})


@dataclass(frozen=True)
class ReviewItem:
    """One org in the review queue: its live answers and why it's there."""

    org_id: str
    name: str | None
    rules: str | None
    jev: str | None
    confidence: float | None
    reason: ReviewReason
    # The org's latest manual row is a ``clear``: an operator sent it back.
    cleared: bool


@dataclass(frozen=True)
class ReviewQueue:
    """The queue, in review order, and the untouched orgs the next bulk run would accept."""

    items: list[ReviewItem]
    ready: int


# Active orgs with no kind whose latest manual row, if any, is a clear.
_REVIEW_INPUT_SQL = f"""
WITH {_LIVE_CTE},
manual AS (
    SELECT DISTINCT ON (entity_id) entity_id, manual_action
    FROM classification_suggestions
    WHERE entity_type = 'organization' AND field = 'org_kind'
      AND source = 'manual' AND ignored_at IS NULL
    ORDER BY entity_id, created_at DESC, id DESC)
SELECT o.id AS org_id, dn.display_name AS name, m.manual_action,
       {_touched("o.id")} AS touched,
       r.value AS rules_value, r.note AS rules_note,
       j.value AS jev_value, j.confidence AS jev_confidence, j.model AS jev_model
FROM organizations o
LEFT JOIN live r ON r.entity_id = o.id AND r.source = 'rules'
LEFT JOIN live j ON j.entity_id = o.id AND j.source = 'jev'
LEFT JOIN manual m ON m.entity_id = o.id
LEFT JOIN v_org_display_names dn ON dn.organization_id = o.id
WHERE o.archived_at IS NULL AND o.org_kind_id IS NULL
  AND (m.manual_action IS NULL OR m.manual_action = 'clear')
"""


def order_review(items: Iterable[ReviewItem]) -> list[ReviewItem]:
    """Disputes (disagree, conflict) first, then Jev confidence ascending, no answer
    last, ending on the org id so the order is stable across pages."""
    return sorted(
        items,
        key=lambda i: (
            i.reason not in _DISPUTES,
            i.confidence is None,
            i.confidence or 0.0,
            i.org_id,
        ),
    )


async def review_queue(db: asyncpg.Connection, *, threshold: float) -> ReviewQueue:
    """Every undecided active org bulk accept leaves for an operator, in review order.

    The reason is :func:`bulk_outcome`'s, so the queue and the bulk-accept report
    agree. A cleared org is queued whatever its answers; when they are answers
    bulk accept would take, its reason is ``cleared``, because bulk accept leaves
    any org an operator has acted on (``_touched``). An untouched org it would
    take isn't queued: it is counted in ``ready``, for the next run.
    """
    items, ready = [], 0
    for r in await db.fetch(_REVIEW_INPUT_SQL):
        outcome, _ = _row_outcome(r, threshold=threshold)
        if outcome in ("rules", "jev"):
            if not r["touched"]:
                ready += 1
                continue
            # Bulk accept leaves an org an operator has acted on: it's a person's call.
            outcome = "cleared"
        items.append(
            ReviewItem(
                org_id=r["org_id"],
                name=r["name"],
                rules=r["rules_value"],
                jev=r["jev_value"],
                confidence=r["jev_confidence"],
                reason=outcome,
                cleared=r["manual_action"] == "clear",
            )
        )
    return ReviewQueue(items=order_review(items), ready=ready)


# --- the drain: rules, then Jev (phase 2) ---------------------------------


_BACKLOG_WHERE = """
FROM organizations o
WHERE o.archived_at IS NULL
  AND NOT EXISTS (
      SELECT 1 FROM classification_suggestions s
      WHERE s.entity_type = 'organization' AND s.entity_id = o.id
        AND s.field = 'org_kind' AND s.source = 'jev'
        AND s.model = $1 AND s.ignored_at IS NULL)
"""
_BACKLOG_SQL = f"SELECT o.id {_BACKLOG_WHERE} ORDER BY o.created_at DESC, o.id LIMIT $2"
_BACKLOG_COUNT_SQL = f"SELECT count(*) {_BACKLOG_WHERE}"

_ACTIVE_SQL = """
SELECT o.id FROM organizations o
WHERE o.id = ANY($1::text[]) AND o.archived_at IS NULL
  AND (NOT $2 OR NOT EXISTS (
      SELECT 1 FROM (
          SELECT s.manual_action FROM classification_suggestions s
          WHERE s.entity_type = 'organization' AND s.entity_id = o.id
            AND s.field = 'org_kind' AND s.source = 'manual' AND s.ignored_at IS NULL
          ORDER BY s.created_at DESC, s.id DESC LIMIT 1) latest
      WHERE latest.manual_action IN ('accept', 'set', 'dismiss')))
ORDER BY o.id
"""


async def apply_rules_locked(db: asyncpg.Connection) -> list[RulesChange] | None:
    """Plan and apply rules under ``DRAIN_LOCK_KEY``; None when a drain holds it.

    For writers outside :func:`drain` (the CLI's rules and re-ask paths): the
    in-process drainer applies rules too, and two planners racing would each
    insert the same change.
    """
    if not await db.fetchval("SELECT pg_try_advisory_lock($1)", DRAIN_LOCK_KEY):
        return None
    try:
        changes = await plan_rules(db)
        await apply_rules(db, changes)
        return changes
    finally:
        await db.execute("SELECT pg_advisory_unlock($1)", DRAIN_LOCK_KEY)


async def last_answered_at(db: asyncpg.Connection) -> datetime | None:
    """When a run last stored an org-kind Jev answer (any origin), or None."""
    return await cs.last_answered_at(db, ORG_KIND)


async def jev_backlog_count(db: asyncpg.Connection, model: str) -> int:
    """Active orgs with no live Jev answer from *model*."""
    return await db.fetchval(_BACKLOG_COUNT_SQL, model)


async def _load_org_question(
    db: asyncpg.Connection, org_ids: Sequence[str]
) -> tuple[dict[str, q.OrgState], dict[str, str]]:
    """What Jev is asked about *org_ids*: each org's state, and the kind criteria."""
    return await q.load_states(db, org_ids), q.criteria(await q.load_kinds(db))


async def _ask_and_record(
    db: asyncpg.Connection,
    org_ids: Sequence[str],
    *,
    origin: Origin,
    ask: AskFn,
    client: httpx.AsyncClient | None,
    replace: bool,
) -> DrainResult:
    """Ask about *org_ids* and write the run row (there is always one here)."""
    return await cs.ask_and_record(
        db,
        ORG_KIND,
        org_ids,
        load=_load_org_question,
        origin=origin,
        ask=ask,
        client=client,
        replace=replace,
    )


async def drain(
    db: asyncpg.Connection,
    *,
    origin: Origin,
    ask: AskFn = jc.ask_kind,
    ask_role: AskFn = jc.ask_role_type,
    client: httpx.AsyncClient | None = None,
    limit: int | None = None,
) -> DrainResult:
    """Run rules for every active org, then ask Jev about the backlog; then the roles.

    One drain at a time (``DRAIN_LOCK_KEY``): a second returns ``busy``. With
    ``JEV_SUGGESTIONS_ENABLED`` off it runs rules only (``disabled``). The
    backlog is the active orgs with no live answer from the pinned model,
    newest first, at most *limit* (default ``JEV_MAX_PER_RUN``). Then, under
    the same lock, :func:`rc.drain_roles` does the same for role types; its
    result is the returned one's ``roles``.
    """
    if not await db.fetchval("SELECT pg_try_advisory_lock($1)", DRAIN_LOCK_KEY):
        return DrainResult(status="busy")
    try:
        result = await _drain_orgs(db, origin=origin, ask=ask, client=client, limit=limit)
        result.roles = await rc.drain_roles(
            db, origin=origin, ask=ask_role, client=client, limit=limit
        )
        return result
    finally:
        await db.execute("SELECT pg_advisory_unlock($1)", DRAIN_LOCK_KEY)


async def _drain_orgs(
    db: asyncpg.Connection,
    *,
    origin: Origin,
    ask: AskFn,
    client: httpx.AsyncClient | None,
    limit: int | None,
) -> DrainResult:
    """The org-kind half of :func:`drain`; the caller holds the lock."""
    rules_written = await apply_rules(db, await plan_rules(db))
    if not jc.is_enabled():
        return DrainResult(status="disabled", rules_written=rules_written)
    model = jc.get_model()
    rows = await db.fetch(_BACKLOG_SQL, model, limit or jc.max_per_run())
    if not rows:
        return DrainResult(status="idle", rules_written=rules_written)
    result = await _ask_and_record(
        db, [r["id"] for r in rows], origin=origin, ask=ask, client=client, replace=False
    )
    result.rules_written = rules_written
    return result


async def reask_eligible(
    db: asyncpg.Connection, org_ids: Sequence[str], *, skip_decided: bool
) -> list[str]:
    """The active orgs among *org_ids* (with *skip_decided*, only undecided ones)."""
    return [r["id"] for r in await db.fetch(_ACTIVE_SQL, list(org_ids), skip_decided)]


async def reask(
    db: asyncpg.Connection,
    org_ids: Sequence[str],
    *,
    origin: Origin,
    ask: AskFn = jc.ask_kind,
    client: httpx.AsyncClient | None = None,
    skip_decided: bool = False,
) -> DrainResult:
    """Ask Jev again about *org_ids*, replacing each one's live answer.

    A second opinion: it never touches ``org_kind_id``. Archived orgs are
    skipped, and with *skip_decided* (the CLI refresh) so are orgs whose
    latest manual row decides them. Respects ``JEV_SUGGESTIONS_ENABLED``.
    """
    if not jc.is_enabled():
        return DrainResult(status="disabled")
    ids = await reask_eligible(db, org_ids, skip_decided=skip_decided)
    if not ids:
        return DrainResult(status="idle")
    return await _ask_and_record(db, ids, origin=origin, ask=ask, client=client, replace=True)


# --- health (the admin dashboard card) ------------------------------------


@dataclass(frozen=True)
class JevHealth:
    """Jev's state for the dashboard: config, the last success, failures, spend in tokens."""

    enabled: bool
    key_present: bool
    model: str
    last_success: datetime | None
    backlog: int
    failed_runs_7d: int
    tokens_all: int
    tokens_month: int


async def health(db: asyncpg.Connection) -> JevHealth:
    """Read Jev's health: config from the environment, the rest from ``classification_runs``."""
    model = jc.get_model()
    row = await cs.run_stats(db, ORG_KIND)
    return JevHealth(
        enabled=jc.is_enabled(),
        key_present=bool(jc.get_api_key()),
        model=model,
        last_success=row["last_success"],
        backlog=await jev_backlog_count(db, model),
        failed_runs_7d=row["failed_7d"],
        tokens_all=int(row["tokens_all"]),
        tokens_month=int(row["tokens_month"]),
    )
