"""Split a double role into single-office roles (#876).

A role titled "Founder & CEO" records two offices, and ``roles.role_type_id``
holds one. A person confirms the parts and their types; :func:`apply_split`
then makes one role per office on the same org (design D1–D4,
``docs/plans/2026-11-29-876-split-double-roles-design.md``):

- **keep**: the original role is renamed to the first part whose title is free
  on the org (``uq_role_org_title``'s scope). It keeps its id, its assignments
  and everything attached to either.
- **new** / **attach**: every other part is a role minted on the org, or the
  role already there with that title. Each gets a copy of the original's active
  assignments (person, dates, currency, membership type, notes), except where
  the person already holds it from the same start. Role-level citations are
  copied too. Assignment-level contacts, links and citations stay on the
  original assignment: they describe the person at the org, not one office.
- **fold** (operator ruling A): every part's title is taken, as when a source
  sends a title again after its split. The original's assignments are
  re-pointed onto the first part's role (ids kept), copied to the rest, and the
  emptied role is archived, never deleted.

Each part's type is a person's ``set`` decision through
:func:`~src.core.role_classification.record_role_decision`; an attached role a
person already decided keeps its type. A part left untyped goes the #303 way:
Jev asks about it.

The double-title detector itself is
:func:`~src.core.role_classification.double_role_parts`.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

import asyncpg

from src.core.classification_drainer import wake
from src.core.classification_store import DecisionError
from src.core.db import generate_id
from src.core.logging import get_logger
from src.core.org_lifecycle import (
    AssignmentOutsideOrgLifespan,
    check_assignment_lifespan,
    lifespan_error_message,
)
from src.core.role_classification import (
    _ELIGIBLE,
    _latest_sql,
    double_role_parts,
    normalize_title,
    record_role_decision,
)

logger = get_logger(__name__)

NOTE = "split #876"

PartAction = Literal["keep", "new", "attach"]


@dataclass(frozen=True)
class Part:
    """One office a person confirmed: its title and ``org_*`` type (None: Jev asks)."""

    title: str
    role_type: str | None


@dataclass(frozen=True)
class PartPlan:
    """What the split does for one part."""

    title: str
    role_type: str | None
    action: PartAction
    # keep: the original; attach: the existing role; new: None until applied.
    role_id: str | None
    # attach: the existing role's current type slug.
    current_type: str | None = None


@dataclass(frozen=True)
class SplitPlan:
    """A role's split, or why it can't be split (``refusals`` non-empty)."""

    role_id: str
    org_id: str | None
    title: str | None
    parts: list[PartPlan] = field(default_factory=list)
    fold: bool = False
    assignments: int = 0
    refusals: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SplitResult:
    """What :func:`apply_split` did."""

    plan: SplitPlan
    new_role_ids: list[str]
    copied: int
    skipped_copies: int
    # Attached roles whose type a person (or the role page) had already decided.
    types_kept: list[tuple[str, str | None]]


class SplitRefused(Exception):
    """The split was refused; nothing changed. ``plan.refusals`` says why."""

    def __init__(self, plan: SplitPlan):
        super().__init__("; ".join(plan.refusals))
        self.plan = plan


_ROLE_SQL = """
SELECT r.id, r.title, r.organization_id, r.archived_at, r.jurisdiction_id, r.notes,
       t.slug,
       EXISTS (SELECT 1 FROM producer_crosswalk x WHERE x.kind = 'role' AND x.pm_id = r.id)
           AS produced
FROM roles r LEFT JOIN role_types t ON t.id = r.role_type_id
WHERE r.id = $1
"""
_ELIGIBLE_SQL = f"""
SELECT EXISTS (
    SELECT 1 FROM roles r JOIN organizations o ON o.id = r.organization_id
    WHERE r.id = $1 AND {_ELIGIBLE})
"""
_EDGE_SQL = """
SELECT EXISTS (
    SELECT 1 FROM role_assignment_relationships x
    JOIN role_assignments a ON a.id IN (x.from_assignment_id, x.to_assignment_id)
    WHERE a.role_id = $1 AND a.archived_at IS NULL AND x.archived_at IS NULL)
"""
_ASSIGNMENTS_SQL = """
SELECT id, person_id, is_current, start_date, end_date, membership_type, notes
FROM role_assignments WHERE role_id = $1 AND archived_at IS NULL ORDER BY id
"""
# uq_role_org_title's scope: active, non-jurisdictional roles on the org.
_TAKEN_SQL = """
SELECT x.id, lower(x.title) AS key, t.slug,
       EXISTS (SELECT 1 FROM producer_crosswalk c WHERE c.kind = 'role' AND c.pm_id = x.id)
           AS produced
FROM roles x LEFT JOIN role_types t ON t.id = x.role_type_id
WHERE x.organization_id = $1 AND x.id <> $2 AND x.archived_at IS NULL
  AND x.jurisdiction_id IS NULL AND lower(x.title) = ANY($3::text[])
"""
_HOLDS_SQL = """
SELECT EXISTS (
    SELECT 1 FROM role_assignments
    WHERE person_id = $1 AND role_id = $2 AND start_date IS NOT DISTINCT FROM $3
      AND archived_at IS NULL)
"""
_ROLE_CITATIONS_SQL = """
SELECT field_name, url, title, excerpt, accessed_at, source_key_id
FROM citations WHERE entity_type = 'role' AND entity_id = $1 AND archived_at IS NULL
ORDER BY id
"""
_COPY_CITATION_SQL = """
INSERT INTO citations (id, entity_type, entity_id, field_name, url, title, excerpt,
                       accessed_at, source_key_id)
VALUES ($1, 'role', $2, $3, $4, $5, $6, $7, $8)
ON CONFLICT (entity_type, entity_id, field_name, url) WHERE archived_at IS NULL DO NOTHING
"""


# Eligible, untyped roles no person has decided (latest manual row none or a
# clear): the worksheet's and Type review's population for double roles (D6, D7).
_CANDIDATES_SQL = f"""
SELECT r.id AS role_id, r.organization_id AS org_id, dn.display_name AS org_name, r.title
FROM roles r
JOIN organizations o ON o.id = r.organization_id
LEFT JOIN LATERAL {_latest_sql("manual", "s.manual_action")} m ON TRUE
LEFT JOIN v_org_display_names dn ON dn.organization_id = o.id
WHERE {_ELIGIBLE} AND r.role_type_id IS NULL
  AND (m.manual_action IS NULL OR m.manual_action = 'clear')
ORDER BY dn.display_name NULLS LAST, r.title, r.id
"""


async def candidates(db: asyncpg.Connection) -> list[asyncpg.Record]:
    """Every eligible, untyped, undecided role whose title the detector calls double."""
    return [r for r in await db.fetch(_CANDIDATES_SQL) if double_role_parts(r["title"])]


async def _org_type_slugs(db: asyncpg.Connection) -> set[str]:
    rows = await db.fetch("SELECT slug FROM role_types WHERE slug LIKE 'org\\_%'")
    return {r["slug"] for r in rows}


def _part_refusals(parts: Sequence[Part], org_types: set[str]) -> list[str]:
    refusals = []
    if len(parts) < 2:
        refusals.append("a split needs at least two parts")
    if any(not p.title.strip() for p in parts):
        refusals.append("a part has an empty title")
    keys = [normalize_title(p.title) for p in parts if p.title.strip()]
    if len(set(keys)) < len(keys):
        refusals.append("a part's title appears twice")
    for p in parts:
        if p.role_type is not None and p.role_type not in org_types:
            refusals.append(f"not an organization role type: {p.role_type!r}")
    return refusals


async def _role_refusals(db: asyncpg.Connection, role: asyncpg.Record) -> list[str]:
    if role["archived_at"] is not None:
        return ["the role is archived"]
    if role["jurisdiction_id"] is not None:
        return ["the role is a jurisdictional seat"]
    if role["produced"]:
        return ["a producer owns the role"]
    if not await db.fetchval(_ELIGIBLE_SQL, role["id"]):
        return ["the role is on a legislature or party org, or an archived one"]
    refusals = []
    if role["slug"] is not None and not role["slug"].startswith("org_"):
        refusals.append(f"typed {role['slug']} by a producer or the role page; change it there")
    if await db.fetchval(_EDGE_SQL, role["id"]):
        refusals.append("an assignment has a relationship edge; settle it first")
    return refusals


async def plan_split(db: asyncpg.Connection, role_id: str, parts: Sequence[Part]) -> SplitPlan:
    """What splitting *role_id* into *parts* would do, or why it can't (D1–D3). Reads only."""
    role = await db.fetchrow(_ROLE_SQL, role_id)
    if role is None:
        return SplitPlan(role_id=role_id, org_id=None, title=None, refusals=["no such role"])
    base = SplitPlan(role_id=role_id, org_id=role["organization_id"], title=role["title"])
    refusals = await _role_refusals(db, role) + _part_refusals(parts, await _org_type_slugs(db))
    if refusals:
        return replace(base, refusals=refusals)

    titles = [" ".join(p.title.split()) for p in parts]
    taken = {
        r["key"]: r
        for r in await db.fetch(
            _TAKEN_SQL, role["organization_id"], role_id, [t.lower() for t in titles]
        )
    }
    keep = next((i for i, t in enumerate(titles) if t.lower() not in taken), None)
    planned = []
    for i, (title, part) in enumerate(zip(titles, parts, strict=True)):
        if i == keep:
            planned.append(PartPlan(title, part.role_type, "keep", role_id))
        elif (hit := taken.get(title.lower())) is not None:
            planned.append(PartPlan(title, part.role_type, "attach", hit["id"], hit["slug"]))
        else:
            planned.append(PartPlan(title, part.role_type, "new", None))

    owned = [
        p.title for p in planned if p.action == "attach" and taken[p.title.lower()]["produced"]
    ]
    if owned:
        # CR 1: the producer owns that role's rows; a copy under it is its to retract.
        return replace(
            base,
            parts=planned,
            refusals=[f"“{t}” on this org belongs to a producer; split it by hand" for t in owned],
        )

    assignments = await db.fetch(_ASSIGNMENTS_SQL, role_id)
    plan = replace(base, parts=planned, fold=keep is None, assignments=len(assignments))
    if plan.fold:
        target = planned[0]
        for a in assignments:
            if await db.fetchval(_HOLDS_SQL, a["person_id"], target.role_id, a["start_date"]):
                return replace(
                    plan,
                    refusals=[
                        f"the person already holds “{target.title}” from that start;"
                        " merge or archive one first"
                    ],
                )
    return plan


def _append(notes: str | None, line: str) -> str:
    return f"{notes}\n\n{line}" if notes else line


async def _copy_assignments(
    db: asyncpg.Connection, assignments: Sequence[asyncpg.Record], role_id: str
) -> tuple[int, int]:
    copied = skipped = 0
    for a in assignments:
        if await db.fetchval(_HOLDS_SQL, a["person_id"], role_id, a["start_date"]):
            skipped += 1
            continue
        await check_assignment_lifespan(
            db,
            role_id,
            is_current=a["is_current"],
            start_date=a["start_date"],
            end_date=a["end_date"],
        )
        await db.execute(
            "INSERT INTO role_assignments (id, person_id, role_id, is_current, start_date,"
            " end_date, membership_type, notes) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)",
            generate_id(),
            a["person_id"],
            role_id,
            a["is_current"],
            a["start_date"],
            a["end_date"],
            a["membership_type"],
            a["notes"],
        )
        copied += 1
    return copied, skipped


async def _record_type(
    db: asyncpg.Connection, part: PartPlan, role_id: str, user_id: str | None
) -> bool:
    """Record the part's type; False when an attached role keeps the type it had."""
    try:
        await record_role_decision(
            db,
            role_id=role_id,
            action="set",
            role_type=part.role_type,
            user_id=user_id,
            note=NOTE,
            undecided_only=part.action == "attach",
        )
    except DecisionError:
        if part.action != "attach":
            raise
        return False
    return True


async def apply_split(
    db: asyncpg.Connection, role_id: str, parts: Sequence[Part], *, user_id: str | None
) -> SplitResult:
    """Split *role_id* into *parts* in one transaction; :class:`SplitRefused` changes nothing.

    Plans again under the role's row lock, so what is applied is what holds now.
    """
    async with db.transaction():
        await db.execute("SELECT 1 FROM roles WHERE id = $1 FOR UPDATE", role_id)
        plan = await plan_split(db, role_id, parts)
        if plan.refusals:
            raise SplitRefused(plan)
        try:
            result = await _apply(db, plan, user_id=user_id)
        except AssignmentOutsideOrgLifespan as e:
            raise SplitRefused(replace(plan, refusals=[lifespan_error_message(e)])) from e
        except asyncpg.UniqueViolationError as e:
            # CR 3: a part's title arrived on the org between the plan and the write.
            raise SplitRefused(
                replace(plan, refusals=["a part's title was taken meanwhile; plan again"])
            ) from e
    if any(p.role_type is None for p in plan.parts):
        wake()  # #303: Jev asks about a part left untyped
    logger.info(
        "role split role=%s parts=%d fold=%s new=%d copied=%d",
        role_id,
        len(plan.parts),
        plan.fold,
        len(result.new_role_ids),
        result.copied,
    )
    return result


async def _apply(db: asyncpg.Connection, plan: SplitPlan, *, user_id: str | None) -> SplitResult:
    role = await db.fetchrow(_ROLE_SQL, plan.role_id)
    assignments = await db.fetch(_ASSIGNMENTS_SQL, plan.role_id)
    citations = await db.fetch(_ROLE_CITATIONS_SQL, plan.role_id)
    names = ", ".join(p.title for p in plan.parts)
    origin = f"Split from “{plan.title}” ({plan.role_id}) (#876)."
    new_ids, copied, skipped, kept_types = [], 0, 0, []
    targets: list[tuple[PartPlan, str]] = []

    for i, part in enumerate(plan.parts):
        if part.action == "keep":
            await db.execute(
                "UPDATE roles SET title = $1, notes = $2 WHERE id = $3",
                part.title,
                _append(role["notes"], f"Split from “{plan.title}” into {names} (#876)."),
                plan.role_id,
            )
            targets.append((part, plan.role_id))
            continue
        if part.action == "new":
            target = generate_id()
            await db.execute(
                "INSERT INTO roles (id, organization_id, title, notes) VALUES ($1, $2, $3, $4)",
                target,
                plan.org_id,
                part.title,
                origin,
            )
            new_ids.append(target)
        else:
            target = part.role_id
        if plan.fold and i == 0:
            # Re-pointed, not copied: each assignment keeps its id and ancillary (#467).
            await db.execute(
                "UPDATE role_assignments SET role_id = $1 WHERE role_id = $2"
                " AND archived_at IS NULL",
                target,
                plan.role_id,
            )
        else:
            c, s = await _copy_assignments(db, assignments, target)
            copied, skipped = copied + c, skipped + s
        for c in citations:
            await db.execute(_COPY_CITATION_SQL, generate_id(), target, *c.values())
        targets.append((part, target))

    if plan.fold:
        await db.execute(
            "UPDATE roles SET archived_at = now(), notes = $1 WHERE id = $2",
            _append(role["notes"], f"Folded into {names} (#876): its offices were split before."),
            plan.role_id,
        )

    for part, target in targets:
        if part.role_type is not None and not await _record_type(db, part, target, user_id):
            kept_types.append((target, part.current_type))
        elif part.action == "keep" and part.role_type is None and role["slug"] is not None:
            # CR 2: the renamed role's old type would contradict its new title.
            await record_role_decision(
                db, role_id=target, action="clear", user_id=user_id, note=NOTE
            )

    return SplitResult(
        plan=plan,
        new_role_ids=new_ids,
        copied=copied,
        skipped_copies=skipped,
        types_kept=kept_types,
    )
