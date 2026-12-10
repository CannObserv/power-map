"""Re-point usa-wa assignment anchors from an old ``span_key`` to a new one, in place (#993).

A usa-wa ``span_key`` ends in its tenure's start biennium, so a tenure that
starts earlier (usa-wa deepened its history) or is re-keyed to a neighbouring
biennium gets a new key. Since #998 the applier re-keys such a move itself when
the pairing is 1:1 on (person, role) with overlapping dates. This script is the
manual fallback for a pair it refuses (``effects.rekey_refused`` in its
summary: ``many_to_one``, ``one_to_many``, ``anchor_merged``), which it would
otherwise read as an **archive** of the old PM row plus a **create** under the
new key: a new PM id, and the links, confidence rows and anything else hanging
off the old one left on an archived row. Runbook: ``docs/RUNBOOK_DIFF_APPLIER.md``
§ Re-key.

This script moves ``producer_crosswalk.producer_id`` from old to new for each
pair in a CSV, so the next build and diff see the same PM row under its new key
and update its dates in place. ``pm_id`` and ``exported_producer_id`` are never
touched. It is what ``docs/plans/2026-09-13-crosswalk-span-key-design.md``
intended: "a later export that moves an anchor's key updates that row in place".

**The file** has a header row ``old_span_key,new_span_key`` and one pair per
line. A pair may change only the key's last segment (the biennium): same member,
same seat. No key may repeat, and no new key may also be an old one.

**All or nothing.** Every pair is checked before any write: the old key is a
live, unretracted ``assignment`` anchor (source ``usa_wa``) naming a live PM
row, and the new key is not anchored. One refusal and nothing is written. The
writes then run in one transaction, each must update exactly one row, and a dry
run makes them and rolls them back.

Rebuild and dry-run the applier after an execute: the build snapshots the
crosswalk.

Usage:
    uv run python -m scripts.repoint_assignment_anchors PAIRS.csv            # dry run
    uv run python -m scripts.repoint_assignment_anchors PAIRS.csv --execute  # commit
    uv run python -m scripts.repoint_assignment_anchors PAIRS.csv --test     # TEST_DATABASE_URL

Exit codes:
    0  planned (dry run) or re-pointed (--execute)
    1  an anchor moved under the run (a traceback); rolled back, nothing written; re-run
    2  refused: a bad file or a pair that fails a check; nothing written
"""

import asyncio
import csv
import sys
from dataclasses import dataclass, field
from pathlib import Path

import asyncpg

from scripts._dsn import add_dsn_args, build_parser, resolve_dsn
from src.core.ingestion.crosswalk import PRODUCER_SOURCE
from src.core.logging import configure_logging, get_logger

logger = get_logger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[1]
KIND = "assignment"
COLUMNS = ("old_span_key", "new_span_key")
KEY_SEGMENTS = 5  # member | role_key | chamber | seat | start biennium


@dataclass(frozen=True)
class Pair:
    """One old → new key move, with its line in the file."""

    line: int
    old: str
    new: str


@dataclass(frozen=True)
class Planned:
    """A pair that passed every check: its crosswalk row and PM row."""

    pair: Pair
    crosswalk_id: str
    pm_id: str


@dataclass
class Report:
    """What a run planned, refused and wrote."""

    planned: list[Planned] = field(default_factory=list)
    refusals: list[tuple[int, str]] = field(default_factory=list)
    updated: int = 0


def read_rows(path: Path) -> list[dict[str, str]]:
    """The CSV's rows as dicts keyed by its header."""
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def _pair_problem(old: str, new: str) -> str | None:
    if not old or not new:
        return "empty key"
    if old == new:
        return "same key on both sides"
    old_parts, new_parts = old.split("|"), new.split("|")
    if len(old_parts) != KEY_SEGMENTS or len(new_parts) != KEY_SEGMENTS:
        return f"a span_key has {KEY_SEGMENTS} segments"
    if old_parts[:-1] != new_parts[:-1]:
        return "a move may change only the biennium (same member, same seat)"
    return None


def parse_pairs(rows: list[dict[str, str]]) -> tuple[list[Pair], list[tuple[int, str]]]:
    """Pairs from the file's rows, and errors as (line, message); line 1 is the header."""
    if not rows:
        return [], [(1, "no pairs in the file")]
    if not set(COLUMNS) <= set(rows[0]):
        return [], [(1, f"the header must name {', '.join(COLUMNS)}")]
    pairs: list[Pair] = []
    errors: list[tuple[int, str]] = []
    olds: set[str] = set()
    news: set[str] = set()
    for line, row in enumerate(rows, start=2):
        old, new = ((row.get(column) or "").strip() for column in COLUMNS)
        if problem := _pair_problem(old, new):
            errors.append((line, problem))
            continue
        if old in olds:
            errors.append((line, f"old key repeats: {old}"))
        elif new in news:
            errors.append((line, f"new key repeats: {new}"))
        elif old in news or new in olds:
            errors.append((line, "a key is both an old and a new key (a chain); split the file"))
        else:
            pairs.append(Pair(line, old, new))
        olds.add(old)
        news.add(new)
    return pairs, errors


async def _plan(conn: asyncpg.Connection, pairs: list[Pair]) -> Report:
    """Check every pair against the crosswalk, locking the old anchors."""
    report = Report()
    olds = {
        r["producer_id"]: r
        for r in await conn.fetch(
            "SELECT pc.id, pc.producer_id, pc.pm_id, pc.resolution, pc.retracted_at,"
            "       ra.id IS NOT NULL AS row_exists, ra.archived_at"
            "  FROM producer_crosswalk pc"
            "  LEFT JOIN role_assignments ra ON ra.id = pc.pm_id"
            " WHERE pc.source = $1 AND pc.kind = $2 AND pc.producer_id = ANY($3::text[])"
            "   FOR UPDATE OF pc",
            PRODUCER_SOURCE,
            KIND,
            [p.old for p in pairs],
        )
    }
    taken = {
        r["producer_id"]: r["pm_id"]
        for r in await conn.fetch(
            "SELECT producer_id, pm_id FROM producer_crosswalk"
            " WHERE source = $1 AND kind = $2 AND producer_id = ANY($3::text[])",
            PRODUCER_SOURCE,
            KIND,
            [p.new for p in pairs],
        )
    }
    for pair in pairs:
        anchor = olds.get(pair.old)
        if anchor is None:
            problem = f"old key not anchored: {pair.old}"
        elif anchor["resolution"] != "live":
            problem = f"old anchor has resolution {anchor['resolution']}: {pair.old}"
        elif anchor["retracted_at"] is not None:
            problem = f"old anchor retracted {anchor['retracted_at']:%Y-%m-%d}: {pair.old}"
        elif not anchor["row_exists"] or anchor["archived_at"] is not None:
            problem = f"PM row {anchor['pm_id']} is missing or archived: {pair.old}"
        elif pair.new in taken:
            problem = f"new key already anchored (pm_id {taken[pair.new]}): {pair.new}"
        else:
            report.planned.append(Planned(pair, anchor["id"], anchor["pm_id"]))
            continue
        report.refusals.append((pair.line, problem))
    return report


async def _write(conn: asyncpg.Connection, planned: list[Planned]) -> int:
    """Move each anchor's key; each must touch exactly its own row, its pm_id unchanged."""
    for p in planned:
        pm_id = await conn.fetchval(
            "UPDATE producer_crosswalk SET producer_id = $3"
            " WHERE id = $1 AND producer_id = $2 RETURNING pm_id",
            p.crosswalk_id,
            p.pair.old,
            p.pair.new,
        )
        if pm_id != p.pm_id:
            raise RuntimeError(f"line {p.pair.line}: anchor {p.crosswalk_id} moved under the run")
    return len(planned)


async def repoint(conn: asyncpg.Connection, pairs: list[Pair], *, execute: bool) -> Report:
    """Plan every pair; with no refusal, write them in one transaction (rolled back dry)."""
    tr = conn.transaction()
    await tr.start()
    try:
        report = await _plan(conn, pairs)
        if not report.refusals:
            written = await _write(conn, report.planned)
            if execute:
                report.updated = written
    except BaseException:
        await tr.rollback()
        raise
    if execute and not report.refusals:
        await tr.commit()
    else:
        await tr.rollback()
    return report


def report_lines(report: Report, *, execute: bool) -> list[str]:
    """The run's outcome, one line per pair and a summary."""
    lines = [f"  {p.pair.old}  ->  {p.pair.new}  (pm_id {p.pm_id})" for p in report.planned]
    lines += [f"  refused line {line}: {message}" for line, message in report.refusals]
    if report.refusals:
        lines.append(f"refused: {len(report.refusals)} pairs; nothing written")
    elif execute:
        lines.append(f"re-pointed: {report.updated}")
    else:
        lines.append(
            f"would re-point: {len(report.planned)} (dry run, rolled back; --execute to commit)"
        )
    return lines


async def run(dsn: str, path: Path, *, execute: bool) -> int:
    """Parse the file, plan and (with --execute) write; exit 2 on any refusal."""
    pairs, errors = parse_pairs(read_rows(path))
    for line, message in errors:
        print(f"line {line}: {message}", file=sys.stderr)
    if errors:
        print(f"refused: {len(errors)} bad rows; nothing planned", file=sys.stderr)
        return 2
    conn = await asyncpg.connect(dsn)
    try:
        report = await repoint(conn, pairs, execute=execute)
    finally:
        await conn.close()
    print(f"pairs: {len(pairs)} from {path}")
    print("\n".join(report_lines(report, execute=execute)))
    return 2 if report.refusals else 0


def main() -> None:
    """CLI entry point."""
    configure_logging()
    parser = build_parser(__doc__)
    add_dsn_args(parser)
    parser.add_argument("pairs", type=Path, help="CSV: old_span_key,new_span_key")
    parser.add_argument("--execute", action="store_true", help="Commit (default: dry run)")
    args = parser.parse_args()
    if not args.pairs.is_file():
        parser.error(f"no such file: {args.pairs}")
    dsn = resolve_dsn(args, parser)
    sys.exit(asyncio.run(run(dsn, args.pairs, execute=args.execute)))


if __name__ == "__main__":
    main()
