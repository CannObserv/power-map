"""Split the double roles in the data, from a reviewed decisions file (#876, design D7).

A role titled "Founder & CEO" records two offices and can carry one type. This
script splits the backlog through ``role_split.apply_split`` (the admin Split
screen's path too): one role per office on the same org, each typed as a
person's ``set`` decision.

1. ``--worksheet PATH`` writes, never over an existing file, a CSV of every
   eligible, untyped, undecided role whose title the detector calls double:
   ``role_id, org_id, org, title, parts, types, decision``, parts and types
   ``|``-separated, decision blank.
2. The operator edits it: fixes parts and types (a blank type leaves the part
   for Jev), sets ``decision`` to ``split`` or ``skip``, and adds rows (a
   ``role_id`` plus parts, types and decision) for roles the detector missed.
   ``skip`` means not now: it writes nothing. To rule a title one office, type
   the role in Type review.
3. ``--decisions PATH --operator EMAIL`` validates every row and prints the
   plan; ``--execute`` applies it, one role per transaction, past each refusal.

Worksheets name roles and orgs: keep them under ``data/split-876/`` (git-ignored)
and post aggregates only.

Usage:
    uv run python -m scripts.split_double_roles --worksheet data/split-876/worksheet.csv
    uv run python -m scripts.split_double_roles --decisions data/split-876/worksheet.csv \\
        --operator EMAIL
    uv run python -m scripts.split_double_roles --decisions data/split-876/worksheet.csv \\
        --operator EMAIL --execute
"""

import asyncio
import csv
import logging
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import asyncpg

from scripts._dsn import add_dsn_args, build_parser, resolve_dsn
from src.core import role_split as rs
from src.core.logging import configure_logging, get_logger
from src.core.role_classification import (
    double_role_candidates,
    double_role_parts,
    proposed_part_type,
)

logger = get_logger(__name__)

COLUMNS = ("role_id", "org_id", "org", "title", "parts", "types", "decision")
QUIET_LOGGERS = ("src.core.role_classification", "src.core.role_split")


@dataclass(frozen=True)
class Decision:
    """One ``split`` row: its line, the role, the confirmed parts, the title it was read under.

    ``title`` is the worksheet's (empty on a row the operator added): a role whose
    title has changed since, as when a run already split it, is refused (CR 4).
    """

    line: int
    role_id: str
    parts: list[rs.Part]
    title: str = ""


@dataclass
class Report:
    """What a run planned and, with ``--execute``, did."""

    planned: list[rs.SplitPlan] = field(default_factory=list)
    refused: list[tuple[str, list[str]]] = field(default_factory=list)
    results: list[rs.SplitResult] = field(default_factory=list)


def worksheet_row(r: Mapping) -> dict[str, str]:
    """A candidate's worksheet row: the detector's parts and each one's proposed type."""
    parts = double_role_parts(r["title"]) or []
    return {
        "role_id": r["role_id"],
        "org_id": r["org_id"],
        "org": r["org_name"] or "",
        "title": r["title"],
        "parts": "|".join(parts),
        "types": "|".join(proposed_part_type(p) or "" for p in parts),
        "decision": "",
    }


async def worksheet(db: asyncpg.Connection) -> list[dict[str, str]]:
    """The worksheet's rows, from :func:`role_classification.double_role_candidates`."""
    return [worksheet_row(r) for r in await double_role_candidates(db)]


def worksheet_path_problem(path: Path) -> str | None:
    """Why *path* can't take a new worksheet, or None after making its folder (CR 5).

    Never overwrite: a worksheet on disk may hold the operator's review.
    """
    if path.exists():
        return f"{path} already exists; move it or name another file"
    path.parent.mkdir(parents=True, exist_ok=True)
    return None


def write_csv(path: Path, rows: Iterable[Mapping[str, str]]) -> None:
    """Write *rows* as the worksheet CSV."""
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)


def read_csv(path: Path) -> list[dict[str, str]]:
    """Read a worksheet or decisions CSV; missing cells read as empty."""
    with path.open(newline="", encoding="utf-8") as f:
        return [{c: (row.get(c) or "") for c in COLUMNS} for row in csv.DictReader(f)]


def parse_decisions(
    rows: Iterable[Mapping[str, str]],
) -> tuple[list[Decision], int, list[tuple[int, str]]]:
    """The ``split`` rows as decisions, the count skipped, and each bad row by line.

    Line numbers count the header as line 1, as a spreadsheet shows them.
    """
    decisions, skipped, errors = [], 0, []
    seen: dict[str, int] = {}
    for line, row in enumerate(rows, start=2):
        decision = row["decision"].strip().lower()
        if decision in ("", "skip"):
            skipped += 1
            continue
        if decision != "split":
            errors.append((line, f"decision must be split or skip, not {row['decision']!r}"))
            continue
        role_id = row["role_id"].strip()
        if not role_id:
            errors.append((line, "no role_id"))
            continue
        titles = row["parts"].split("|")
        types = row["types"].split("|")
        if len(titles) != len(types):
            errors.append((line, f"{len(titles)} parts but {len(types)} types"))
            continue
        parts = [
            rs.Part(t.strip(), ty.strip() or None) for t, ty in zip(titles, types, strict=True)
        ]
        if role_id in seen:
            errors.append((line, f"{role_id} is on line {seen[role_id]} too"))
            continue
        seen[role_id] = line
        decisions.append(Decision(line, role_id, parts, " ".join(row["title"].split())))
    return decisions, skipped, errors


async def run_decisions(
    db: asyncpg.Connection, decisions: Iterable[Decision], *, execute: bool, user_id: str | None
) -> Report:
    """Plan each decision and, with *execute*, apply it; a refusal never stops the run."""
    report = Report()
    for d in decisions:
        plan = await rs.plan_split(db, d.role_id, d.parts)
        if d.title and plan.title is not None and " ".join(plan.title.split()) != d.title:
            report.refused.append(
                (d.role_id, [f"title changed since the worksheet (now “{plan.title}”)"])
            )
            continue
        if plan.refusals:
            report.refused.append((d.role_id, plan.refusals))
            continue
        report.planned.append(plan)
        if not execute:
            continue
        try:
            report.results.append(await rs.apply_split(db, d.role_id, d.parts, user_id=user_id))
        except rs.SplitRefused as e:
            report.refused.append((d.role_id, e.plan.refusals))
    return report


def plan_lines(report: Report) -> list[str]:
    """Each planned split, one line per role: for the operator's terminal only."""
    lines = []
    for p in report.planned:
        parts = "; ".join(f"{x.action} {x.title} [{x.role_type or 'Jev asks'}]" for x in p.parts)
        fold = " (fold)" if p.fold else ""
        lines.append(f"{p.role_id} {p.title}{fold} -> {parts}")
    return lines


def report_lines(report: Report, *, execute: bool) -> list[str]:
    """The aggregate summary: counts only, safe to post."""
    parts = [x for p in report.planned for x in p.parts]
    lines = [
        f"{'split' if execute else 'would split'}: "
        f"{len(report.results) if execute else len(report.planned)}",
        f"refused: {len(report.refused)}",
        f"folds: {sum(p.fold for p in report.planned)}",
        f"new roles: {sum(x.action == 'new' for x in parts)}",
        f"attached to existing roles: {sum(x.action == 'attach' for x in parts)}",
    ]
    if execute:
        lines += [
            f"assignments copied: {sum(r.copied for r in report.results)}",
            f"copies skipped (already held): {sum(r.skipped_copies for r in report.results)}",
            f"attached roles keeping their type: {sum(len(r.types_kept) for r in report.results)}",
        ]
    lines += [f"  refused {rid}: {'; '.join(why)}" for rid, why in report.refused]
    return lines


async def _operator_id(db: asyncpg.Connection, email: str) -> str | None:
    return await db.fetchval("SELECT id FROM app_users WHERE lower(email) = lower($1)", email)


async def run(
    dsn: str,
    *,
    worksheet_path: Path | None,
    decisions_path: Path | None,
    operator: str | None,
    execute: bool,
) -> int:
    """Write the worksheet, or plan (and apply) the decisions; exit 2 on a refused run."""
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    conn = await asyncpg.connect(dsn)
    try:
        if worksheet_path is not None:
            if problem := worksheet_path_problem(worksheet_path):
                print(f"refused: {problem}", file=sys.stderr)
                return 2
            rows = await worksheet(conn)
            write_csv(worksheet_path, rows)
            print(f"worksheet: {len(rows)} candidates -> {worksheet_path}")
            return 0
        decisions, skipped, errors = parse_decisions(read_csv(decisions_path))
        for line, message in errors:
            print(f"line {line}: {message}", file=sys.stderr)
        if errors:
            print(f"refused: {len(errors)} bad rows; nothing planned", file=sys.stderr)
            return 2
        user_id = await _operator_id(conn, operator)
        if user_id is None:
            print(f"refused: no admin user with email {operator!r}", file=sys.stderr)
            return 2
        report = await run_decisions(conn, decisions, execute=execute, user_id=user_id)
    finally:
        await conn.close()
    print("\n".join(plan_lines(report)))
    print(f"skipped rows: {skipped}")
    print("\n".join(report_lines(report, execute=execute)))
    return 0


def main() -> None:
    """CLI entry point."""
    configure_logging()
    parser = build_parser(__doc__)
    add_dsn_args(parser)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--worksheet", type=Path, metavar="PATH", help="Write the worksheet CSV")
    mode.add_argument("--decisions", type=Path, metavar="PATH", help="Plan a reviewed CSV")
    parser.add_argument("--operator", metavar="EMAIL", help="Who is splitting (with --decisions)")
    parser.add_argument("--execute", action="store_true", help="Split (default: dry run)")
    args = parser.parse_args()
    if args.decisions is not None and not args.operator:
        parser.error("--decisions needs --operator")
    if args.execute and args.decisions is None:
        parser.error("--execute needs --decisions")
    dsn = resolve_dsn(args, parser)
    sys.exit(
        asyncio.run(
            run(
                dsn,
                worksheet_path=args.worksheet,
                decisions_path=args.decisions,
                operator=args.operator,
                execute=args.execute,
            )
        )
    )


if __name__ == "__main__":
    main()
