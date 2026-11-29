"""Bulk-accept classification suggestions, as an operator: org kinds and role types.

**Org kinds** (``--field org_kind``; #877 phase 3, design D7).

Sets ``organizations.org_kind_id`` for the backlog through
``classification.record_decision``, the only writer, one org per transaction,
recorded as ``--operator``'s ``accept`` with the note ``bulk accept <model>``.
Of the active orgs with no kind that no operator has touched (no manual row at
all, so a Clear in the Kind panel keeps its org out), it accepts:

- a **rules** kind, by definition (decision C, 2026-11-25), unless Jev answers
  anything else;
- a **Jev** kind at or above ``JEV_CONFIDENCE_THRESHOLD``, on a kind trusted
  for the answering model (``classification.TRUSTED_JEV_KINDS``, from the gold
  set), when no rules kind applies.

Everything else waits for the review queue, counted by reason: ``disagree``,
``conflict``, ``low``, ``untrusted``, ``none``, ``unanswered``.

Dry run by default: it echoes the target and prints the counts, the Jev backlog
still unanswered, and the **skim list**: each rules acceptance outside
``legislature``, by name, with its gold-set label when it has one (decision C).
Names go to this terminal only; post aggregates. ``--execute`` refuses while
Jev has orgs to answer (a rules kind can't be checked against an answer that
hasn't arrived) unless ``--allow-unanswered``.

**Role types** (``--field role_type``; #303 step 3, design D3/D4 as revised
2026-11-29). Through ``role_classification.record_role_decision``, the only
writer of ``roles.role_type_id``, the same way, over the askable roles (eligible,
untyped, on an org whose kind is settled: the gold set's population) that no
operator has touched. Per slug (D4), there is no acceptance by definition:

- a **rules** type trusted for the deployed ``RULES_VERSION``
  (``role_classification.TRUSTED_RULES_ROLE_TYPES``), unless Jev answers
  anything else;
- a **Jev** type at or above the threshold on a type trusted for its model
  (``TRUSTED_JEV_ROLE_TYPES``); an untrusted rules type waits for Jev to agree.

D3's title fixes (``Board Memeber``, ``Principle Officer``, a lowercase
``owner`` / ``lobbyist`` / ``Co-owner``) ride on the acceptances; a fix that
would collide with another title on the org queues the row
(``title_collision``). No skim: each trusted slug cleared the bar. ``--execute``
also refuses while the rules are behind the deployed version (the drain writes
them within 15 minutes). The report names no role.

Usage:
    uv run python -m scripts.accept_classification_suggestions --field org_kind --operator EMAIL
    uv run python -m scripts.accept_classification_suggestions --field org_kind --operator EMAIL \\
        --execute
    uv run python -m scripts.accept_classification_suggestions --field role_type --operator EMAIL
"""

import asyncio
import logging
import sys
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

import asyncpg

from scripts._dsn import add_dsn_args, build_parser, resolve_dsn
from scripts.org_kind_gold import GOLD_PATH, read_gold
from src.core import classification as cls
from src.core import jev_client as jc
from src.core import role_classification as rc
from src.core.logging import configure_logging, get_logger

logger = get_logger(__name__)

FIELDS = ("org_kind", "role_type")
# record_decision logs each decision at INFO; a run makes ~1,400 of them, and
# the manual rows are the audit record. The run's own summary line remains.
QUIET_LOGGERS = ("src.core.classification", "src.core.role_classification")
# What each field's report calls its entities, and its queue reasons in order.
_NOUNS = {"org_kind": ("orgs", "kind"), "role_type": ("roles", "type")}
_REASONS = {"org_kind": cls.QUEUE_REASONS, "role_type": rc.QUEUE_REASONS}
# Rules kinds accepted without a skim: the legislature's own identifiers.
UNSKIMMED_RULES_KINDS = frozenset({"legislature"})


class UsageError(Exception):
    """A run that must not proceed; the message is for the operator."""


@dataclass(frozen=True)
class SkimRow:
    """A rules acceptance for the operator to skim: the org's name and its gold label."""

    org_id: str
    name: str | None
    kind: str
    gold: str | None


@dataclass
class Report:
    """What a run planned and, with ``--execute``, wrote."""

    items: list[cls.BulkItem] | list[rc.BulkItem]
    unanswered: int
    field_name: str = "org_kind"
    skim: list[SkimRow] = field(default_factory=list)
    result: cls.BulkResult | None = None
    # role_type: rules rows the deployed RULES_VERSION has yet to write.
    rules_pending: int = 0


def _value(item: cls.BulkItem | rc.BulkItem) -> str | None:
    return item.kind if isinstance(item, cls.BulkItem) else item.role_type


def summarize(items: Iterable[cls.BulkItem | rc.BulkItem]) -> tuple[Counter, Counter]:
    """Acceptances by ``(source, value)``, and the queue by reason."""
    to_accept: Counter = Counter()
    queue: Counter = Counter()
    for i in items:
        if i.source:
            to_accept[(i.source, _value(i))] += 1
        else:
            queue[i.reason] += 1
    return to_accept, queue


def skim_items(items: Iterable[cls.BulkItem]) -> list[cls.BulkItem]:
    """The rules acceptances decision C asks the operator to skim."""
    return [i for i in items if i.source == "rules" and i.kind not in UNSKIMMED_RULES_KINDS]


async def _operator_id(db: asyncpg.Connection, email: str) -> str:
    uid = await db.fetchval("SELECT id FROM app_users WHERE lower(email) = lower($1)", email)
    if uid is None:
        raise UsageError(f"no admin user with email {email!r}: sign in to the admin once first")
    return uid


async def _skim_rows(
    db: asyncpg.Connection, items: list[cls.BulkItem], gold: dict[str, str]
) -> list[SkimRow]:
    names = {
        r["organization_id"]: r["display_name"]
        for r in await db.fetch(
            "SELECT organization_id, display_name FROM v_org_display_names"
            " WHERE organization_id = ANY($1::text[])",
            [i.org_id for i in items],
        )
    }
    return [SkimRow(i.org_id, names.get(i.org_id), i.kind, gold.get(i.org_id)) for i in items]


async def accept(
    db: asyncpg.Connection,
    *,
    field_name: str = "org_kind",
    operator: str,
    execute: bool,
    allow_unanswered: bool,
    threshold: float,
    gold: dict[str, str],
) -> Report:
    """Plan the bulk accept and, with *execute*, run it as *operator*."""
    if field_name not in FIELDS:
        raise UsageError(f"no bulk accept for {field_name!r} (only {', '.join(FIELDS)})")
    user_id = await _operator_id(db, operator)
    if field_name == "role_type":
        return await _accept_roles(
            db,
            user_id=user_id,
            execute=execute,
            allow_unanswered=allow_unanswered,
            threshold=threshold,
        )
    items = await cls.plan_bulk_accept(db, threshold=threshold)
    unanswered = await cls.jev_backlog_count(db, jc.get_model())
    report = Report(
        items=items,
        unanswered=unanswered,
        field_name=field_name,
        skim=await _skim_rows(db, skim_items(items), gold),
    )
    if not execute:
        return report
    if unanswered and not allow_unanswered:
        raise UsageError(
            f"{unanswered} orgs are still unanswered by Jev; wait for the backlog to drain,"
            " or pass --allow-unanswered"
        )
    # Re-planned under the drain lock, so the acceptances match what is stored.
    ran = await cls.run_bulk_accept(db, threshold=threshold, user_id=user_id)
    if ran is None:
        raise UsageError("a classification drain is running; try again in a minute")
    report.items, report.result = ran
    return report


async def _accept_roles(
    db: asyncpg.Connection,
    *,
    user_id: str,
    execute: bool,
    allow_unanswered: bool,
    threshold: float,
) -> Report:
    """The role-type run: plan, and with *execute*, accept under the drain lock."""
    report = Report(
        items=await rc.plan_bulk_accept(db, threshold=threshold),
        unanswered=await rc.jev_backlog_count(db, jc.get_model()),
        field_name="role_type",
        rules_pending=await rc.rules_pending(db),
    )
    if not execute:
        return report
    if report.rules_pending:
        raise UsageError(
            f"the rules are behind {rc.RULES_VERSION}: {report.rules_pending} rows to write;"
            " the drain writes them within 15 minutes"
        )
    if report.unanswered and not allow_unanswered:
        raise UsageError(
            f"{report.unanswered} roles are still unanswered by Jev; wait for the backlog to"
            " drain, or pass --allow-unanswered"
        )
    ran = await rc.run_bulk_accept(db, threshold=threshold, user_id=user_id)
    if ran is None:
        raise UsageError("a classification drain is running; try again in a minute")
    report.items, report.result = ran
    return report


def report_lines(report: Report, *, execute: bool) -> list[str]:
    """The operator's summary. Only the org skim list names anything."""
    to_accept, queue = summarize(report.items)
    entities, noun = _NOUNS[report.field_name]
    lines = [
        f"{'EXECUTE' if execute else 'dry run'} ({report.field_name}):"
        f" {len(report.items)} untouched {entities} with no {noun};"
        f" Jev backlog still unanswered: {report.unanswered}",
        f"accept ({to_accept.total()}):",
        *(f"  {src:<5} {value:<20} {n}" for (src, value), n in sorted(to_accept.items())),
        f"review queue ({queue.total()}):",
        *(
            f"  {reason:<15} {queue[reason]}"
            for reason in _REASONS[report.field_name]
            if queue[reason]
        ),
    ]
    if report.field_name == "role_type":
        fixes = sum(1 for i in report.items if i.source and i.new_title)
        lines += [
            f"title fixes with the acceptances: {fixes}",
            f"rules still to write ({rc.RULES_VERSION}): {report.rules_pending}",
        ]
    else:
        lines += [
            f"skim: rules acceptances outside the legislature ({len(report.skim)}):",
            *(
                f"  {r.kind:<16} {r.name or '(no name)'}  [{r.org_id}]"
                + (f"  gold: {r.gold}" if r.gold else "  not in the gold set")
                for r in sorted(report.skim, key=lambda r: (r.kind, r.name or ""))
            ),
        ]
    if report.result is not None:
        accepted, skipped = report.result.accepted, report.result.skipped
        lines.append(f"accepted: {accepted.total()}; skipped: {len(skipped)}")
        if report.field_name == "role_type":
            lines.append(f"titles fixed: {report.result.retitled}")
        lines += [f"  skipped {entity_id}: {why}" for entity_id, why in skipped]
    return lines


def quiet_decision_logs() -> None:
    """Raise the per-decision loggers to WARNING, so the summary isn't buried."""
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


async def run(
    dsn: str, *, field_name: str, operator: str, execute: bool, allow_unanswered: bool
) -> int:
    """Connect, plan (and run), print the summary; exit 2 on a refused run."""
    quiet_decision_logs()
    gold = dict(read_gold(GOLD_PATH))
    conn = await asyncpg.connect(dsn)
    try:
        report = await accept(
            conn,
            field_name=field_name,
            operator=operator,
            execute=execute,
            allow_unanswered=allow_unanswered,
            threshold=jc.confidence_threshold(),
            gold=gold,
        )
    except UsageError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 2
    finally:
        await conn.close()
    print("\n".join(report_lines(report, execute=execute)))
    if report.result is not None:
        logger.info(
            "bulk accept: %d accepted, %d skipped",
            report.result.accepted.total(),
            len(report.result.skipped),
        )
    return 0


def main() -> None:
    """CLI entry point."""
    configure_logging()
    parser = build_parser(__doc__)
    add_dsn_args(parser)
    parser.add_argument("--field", choices=FIELDS, required=True, help="Classified field")
    parser.add_argument("--operator", required=True, metavar="EMAIL", help="Who is accepting")
    parser.add_argument("--execute", action="store_true", help="Accept (default: dry run)")
    parser.add_argument(
        "--allow-unanswered",
        action="store_true",
        help="Execute even while Jev has entities to answer",
    )
    args = parser.parse_args()
    dsn = resolve_dsn(args, parser)
    sys.exit(
        asyncio.run(
            run(
                dsn,
                field_name=args.field,
                operator=args.operator,
                execute=args.execute,
                allow_unanswered=args.allow_unanswered,
            )
        )
    )


if __name__ == "__main__":
    main()
