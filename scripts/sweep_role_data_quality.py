"""Data-only sweep of role artifacts, typo'd titles and line breaks (#304, #919).

Follow-on to #266. Three mechanical rules. The first two act only on **plain
free-text roles** — ``role_type_id IS NULL AND jurisdiction_id IS NULL``, whose
match key is ``(organization_id, lower(title))`` (``uq_role_org_title``); a typed
role matches structurally, so they leave it be. The third reaches typed roles
too. No rule touches a jurisdictional role.

1. **Archive non-role artifacts** — ``Guest`` / ``Visitor or Guest``: attendance
   noise, not offices, that leaks into "membership" queries. Their active
   assignments are archived, then the role is archived (never hard-deleted).

2. **Normalize typo'd titles** — ``Principle`` → ``Principal`` and the rest of
   ``RENAME_MAP`` (#919 added three measured misspellings): a misspelling is
   an orphan ``(org, lower(title))`` match key, so a fresh observation of the
   correct spelling mints a *second* role instead of matching. The fix normally
   renames in place; when the same org **already** carries the canonical role, it
   would collide on ``uq_role_org_title``, so the typo role is instead **merged**
   into the canonical one through the shared role merge
   (:func:`src.core.role_merge.merge_role_into`): assignments re-pointed (same
   ``(person, start_date)`` deduped), ancillary, edges and overrides re-homed,
   tombstones written, and every producer anchor on a deleted row re-pointed to
   its survivor (#919).

3. **Collapse line breaks in titles** (#919) — a title carrying ``\n`` / ``\r``
   becomes single-spaced and trimmed, renamed or merged as above. A line break is
   in no match key, so this rule reaches typed roles too; jurisdictional roles,
   whose titles are structural, stay out of every rule.

Each action says whether a producer anchors the role (``anchored``): the producer
owns that role, so the dry run shows it before anyone passes --execute.

Scope intentionally excludes the judgment calls surfaced in #304 — ``Participant``
disposition, bare ``Chairman`` normalization, and the ``Ranking Democratic Member``
typed-fold — which are vocabulary decisions for #266, not a mechanical sweep.

Idempotent: canonical titles are not typo keys and artifact roles archive once, so
re-runs are no-ops. Coverage is unbounded — every matching active role is handled
each run (e.g. after upstream backfills add more).

Usage:
    uv run python -m scripts.sweep_role_data_quality            # dry run
    uv run python -m scripts.sweep_role_data_quality --execute  # commit
"""

import asyncio
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Literal, TypedDict

import asyncpg

from scripts._dsn import add_dsn_args, build_parser, resolve_dsn
from src.core.ingestion.crosswalk import IN_SCOPE
from src.core.logging import configure_logging, get_logger
from src.core.role_merge import merge_role_into

logger = get_logger(__name__)

# Non-role observation artifacts to archive (lowercased match keys, #304).
ARCHIVE_TITLES: frozenset[str] = frozenset({"guest", "visitor or guest"})

# Typo'd title (lowercased) → canonical display spelling (#304). Keys must be
# lowercase; values must not themselves be typo keys (no rename chains).
RENAME_MAP: dict[str, str] = {
    "principle": "Principal",
    # #919: measured in production 2026-12-04 (edit distance 1-2 from a title in
    # wider use) and approved by the operator; the near-misses that are style or
    # vocabulary variants (adviser/advisor, programs/program) were left out.
    "board memeber": "Board Member",
    "epidimeologist": "Epidemiologist",
    "principle officer": "Principal Officer",
}


def canonical_rename(title: str) -> str | None:
    """Return the canonical spelling for a typo'd ``title``, or None if not a typo.

    Case-insensitive and whitespace-tolerant. A title already at its canonical
    form is not a key, so returns None — keeps re-runs idempotent.
    """
    return RENAME_MAP.get(title.strip().lower())


def collapse_line_breaks(title: str) -> str | None:
    """Return ``title`` single-spaced and trimmed when it holds a line break, else None.

    Only a title with ``\n`` or ``\r`` is this rule's business (#919); every
    whitespace run in it collapses to one space, so ``"Chair,\r\n Treasurer"``
    becomes ``"Chair, Treasurer"``. None keeps re-runs idempotent, and is also
    the answer for a title that is nothing but whitespace: never rename to ``""``.
    """
    if "\n" not in title and "\r" not in title:
        return None
    return " ".join(title.split()) or None


ArchiveStatus = Literal["archived", "planned"]
# Dry run distinguishes the two rename outcomes — an in-place UPDATE vs a
# destructive merge into an existing canonical role — so the risky path is
# visible before --execute. Execute reports the terminal "renamed" / "merged".
RenameStatus = Literal["renamed", "merged", "would_rename", "would_merge"]
RenameRule = Literal["typo", "line_break"]


class ArchiveAction(TypedDict):
    """Outcome for one archived artifact role."""

    role_id: str
    organization_id: str
    title: str
    active_assignments: int
    status: ArchiveStatus
    anchored: bool  # a producer anchor holds the role in scope (#919)


class RenameAction(TypedDict):
    """Outcome for one normalized title: renamed in place, or merged on collision."""

    role_id: str
    organization_id: str
    from_title: str
    to_title: str
    target_role_id: str | None  # set only when merged into an existing canonical role
    status: RenameStatus
    rule: RenameRule
    anchored: bool  # a producer anchor holds the role in scope: the producer owns its title


class Report(TypedDict):
    """Full sweep outcome."""

    archived: list[ArchiveAction]
    renamed: list[RenameAction]


# Plain free-text roles only: (org, lower(title)) is the match key exactly when
# both structural fields are NULL, so uq_role_org_title governs collisions here.
# Whether a producer anchor holds the role in its scope (#919).
_ANCHORED = """EXISTS (
    SELECT 1 FROM producer_crosswalk x
     WHERE x.kind = 'role' AND x.pm_id = r.id AND x.resolution = ANY($1)
) AS anchored"""

_ARTIFACT_ROLES_SQL = f"""
SELECT r.id, r.organization_id, r.title,
       count(ra.id) FILTER (WHERE ra.archived_at IS NULL) AS active_assignments,
       {_ANCHORED}
FROM roles r
LEFT JOIN role_assignments ra ON ra.role_id = r.id
WHERE r.archived_at IS NULL
  AND r.role_type_id IS NULL AND r.jurisdiction_id IS NULL
  AND lower(r.title) = ANY($2)
GROUP BY r.id, r.organization_id, r.title
ORDER BY r.title, r.id
"""

_TYPO_ROLES_SQL = f"""
SELECT r.id, r.organization_id, r.title, {_ANCHORED}
FROM roles r
WHERE r.archived_at IS NULL
  AND r.role_type_id IS NULL AND r.jurisdiction_id IS NULL
  AND lower(r.title) = ANY($2)
ORDER BY r.title, r.id
"""

# A line break is in no match key, so typed roles are in scope; jurisdictional
# roles are not, as for every rule here.
_LINE_BREAK_ROLES_SQL = f"""
SELECT r.id, r.organization_id, r.title, {_ANCHORED}
FROM roles r
WHERE r.archived_at IS NULL AND r.jurisdiction_id IS NULL
  AND r.title ~ '[\\r\\n]'
ORDER BY r.title, r.id
"""

# A same-org active role already at the canonical title (excluding self). Scoped
# to exactly uq_role_org_title's predicate (jurisdiction_id IS NULL AND
# archived_at IS NULL) — deliberately NOT also role_type_id IS NULL: the index
# covers non-jurisdictional roles regardless of role_type, so a *typed* peer at
# the canonical title would still collide on a bare in-place UPDATE. Detecting it
# routes the typo through a merge instead (untyped loser folds into the typed
# winner — the better outcome), never tripping the constraint.
_CANONICAL_PEER_SQL = """
SELECT r.id
FROM roles r
WHERE r.archived_at IS NULL AND r.jurisdiction_id IS NULL
  AND r.organization_id = $1 AND lower(r.title) = $2 AND r.id <> $3
ORDER BY r.id
LIMIT 1
"""

_ARCHIVE_ASSIGNMENTS_SQL = (
    "UPDATE role_assignments SET archived_at = NOW() WHERE role_id = $1 AND archived_at IS NULL"
)
_ARCHIVE_ROLE_SQL = "UPDATE roles SET archived_at = NOW() WHERE id = $1"
_RENAME_ROLE_SQL = "UPDATE roles SET title = $2 WHERE id = $1"

_LOSER_ROLE_SQL = "SELECT title, notes FROM roles WHERE id = $1"
_WINNER_NOTES_SQL = "SELECT notes FROM roles WHERE id = $1"
_APPEND_WINNER_NOTES_SQL = "UPDATE roles SET notes = $2 WHERE id = $1"


async def _archive_artifacts(conn: asyncpg.Connection, *, execute: bool) -> list[ArchiveAction]:
    """Archive artifact roles (Guest / Visitor or Guest) and their active assignments."""
    actions: list[ArchiveAction] = []
    for row in await conn.fetch(_ARTIFACT_ROLES_SQL, list(IN_SCOPE), list(ARCHIVE_TITLES)):
        action: ArchiveAction = {
            "role_id": row["id"],
            "organization_id": row["organization_id"],
            "title": row["title"],
            "active_assignments": row["active_assignments"],
            "status": "planned",
            "anchored": row["anchored"],
        }
        actions.append(action)
        if not execute:
            continue
        await conn.execute(_ARCHIVE_ASSIGNMENTS_SQL, row["id"])
        await conn.execute(_ARCHIVE_ROLE_SQL, row["id"])
        action["status"] = "archived"
        logger.info(
            "Archived artifact role %r (%s), %d assignment(s)",
            row["title"],
            row["id"],
            row["active_assignments"],
        )
    return actions


async def _merge_into_canonical(conn: asyncpg.Connection, loser_id: str, winner_id: str) -> None:
    """Fold a role into its same-org canonical peer through the shared role merge."""
    # Preserve the loser role's notes on the survivor before the hard-delete
    # (mirrors role_merge; the script is the actor in place of a curator email).
    loser = await conn.fetchrow(_LOSER_ROLE_SQL, loser_id)
    if loser is not None and loser["notes"]:
        winner_notes = await conn.fetchval(_WINNER_NOTES_SQL, winner_id)
        merge_date = datetime.now(UTC).strftime("%Y-%m-%d")
        prefix = (
            f"Merged from {loser['title']} on {merge_date}"
            " by scripts.sweep_role_data_quality (#304)"
        )
        appended = f"{prefix}\n{loser['notes']}"
        new_notes = f"{winner_notes}\n\n{appended}" if winner_notes else appended
        await conn.execute(_APPEND_WINNER_NOTES_SQL, winner_id, new_notes)
    await merge_role_into(conn, winner_id=winner_id, loser_id=loser_id)


async def _normalize_titles(
    conn: asyncpg.Connection,
    *,
    execute: bool,
    rule: RenameRule,
    sql: str,
    to_title: Callable[[str], str | None],
    args: tuple = (),
) -> list[RenameAction]:
    """Rename each matched title in place, or merge onto a same-org role already at it.

    ``sql`` takes the in-scope resolutions as ``$1`` (for ``anchored``), then ``args``.
    """
    actions: list[RenameAction] = []
    for row in await conn.fetch(sql, list(IN_SCOPE), *args):
        canonical = to_title(row["title"])
        if canonical is None:  # defensive; SQL already filters to the rule's titles
            continue
        peer = await conn.fetchval(
            _CANONICAL_PEER_SQL, row["organization_id"], canonical.lower(), row["id"]
        )
        action: RenameAction = {
            "role_id": row["id"],
            "organization_id": row["organization_id"],
            "from_title": row["title"],
            "to_title": canonical,
            "target_role_id": peer,
            "status": "would_merge" if peer is not None else "would_rename",
            "rule": rule,
            "anchored": row["anchored"],
        }
        actions.append(action)
        if not execute:
            continue
        if peer is None:
            await conn.execute(_RENAME_ROLE_SQL, row["id"], canonical)
            action["status"] = "renamed"
            logger.info("Renamed role %s %r → %r (%s)", row["id"], row["title"], canonical, rule)
        else:
            await _merge_into_canonical(conn, row["id"], peer)
            action["status"] = "merged"
            logger.info(
                "Merged role %s %r into %s (%r) (%s)",
                row["id"],
                row["title"],
                peer,
                canonical,
                rule,
            )
    return actions


async def sweep_role_data_quality(conn: asyncpg.Connection, *, execute: bool) -> Report:
    """Archive artifact roles, fix typo'd titles, collapse line breaks. Mutates only on execute."""
    archived = await _archive_artifacts(conn, execute=execute)
    renamed = await _normalize_titles(
        conn,
        execute=execute,
        rule="typo",
        sql=_TYPO_ROLES_SQL,
        to_title=canonical_rename,
        args=(list(RENAME_MAP),),
    )
    renamed += await _normalize_titles(
        conn,
        execute=execute,
        rule="line_break",
        sql=_LINE_BREAK_ROLES_SQL,
        to_title=collapse_line_breaks,
    )
    return Report(archived=archived, renamed=renamed)


def format_report(report: Report) -> list[str]:
    """One line per action, for the operator to read before --execute (#919).

    Titles print as ``repr`` so a line break shows; ``ANCHORED`` marks a role a
    producer holds in scope, whose title the producer owns.
    """
    lines = [
        f"archive {a['status']} {a['role_id']} {a['title']!r}"
        f" (org {a['organization_id']}, {a['active_assignments']} active assignment(s))"
        + (" ANCHORED" if a["anchored"] else "")
        for a in report["archived"]
    ]
    for a in report["renamed"]:
        into = f" into {a['target_role_id']}" if a["target_role_id"] else ""
        flag = " ANCHORED" if a["anchored"] else ""
        lines.append(
            f"{a['rule']} {a['status']} {a['role_id']} {a['from_title']!r} -> {a['to_title']!r}"
            f"{into} (org {a['organization_id']}){flag}"
        )
    return lines


async def run(dsn: str, *, execute: bool) -> None:
    """Connect to DATABASE_URL and run the sweep."""
    conn = await asyncpg.connect(dsn)
    try:
        if execute:
            async with conn.transaction():
                report = await sweep_role_data_quality(conn, execute=True)
        else:
            report = await sweep_role_data_quality(conn, execute=False)

        for line in format_report(report):
            logger.info("%s", line)
        archive_counts = Counter(a["status"] for a in report["archived"])
        rename_counts = Counter(a["status"] for a in report["renamed"])
        verb = "Swept" if execute else "Dry run — would sweep"
        logger.info(
            "%s: %d artifact role(s) archived (%s), %d title(s) normalized (%s)",
            verb,
            len(report["archived"]),
            ", ".join(f"{k}={v}" for k, v in sorted(archive_counts.items())) or "none",
            len(report["renamed"]),
            ", ".join(f"{k}={v}" for k, v in sorted(rename_counts.items())) or "none",
        )
        if not execute:
            logger.info("Pass --execute to commit")
    finally:
        await conn.close()


def main() -> None:
    configure_logging()
    parser = build_parser(__doc__)
    add_dsn_args(parser)
    parser.add_argument(
        "--execute", action="store_true", help="Commit changes (default is dry run)"
    )
    args = parser.parse_args()
    dsn = resolve_dsn(args, parser)
    asyncio.run(run(dsn, execute=args.execute))


if __name__ == "__main__":
    main()
