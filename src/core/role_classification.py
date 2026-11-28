"""Role-type classification: suggestion sources and operator decisions (#303 step 3).

Roles get ``org_*`` role-type suggestions the way orgs get kinds (#877): every
source's answer is an append-only row in ``classification_suggestions``
(``entity_type='role'``, ``field='role_type'``), and the shared machinery is
``src/core/classification_store.py``. Sources only suggest.

Unlike ``organizations.org_kind_id``, ``roles.role_type_id`` already has other
writers: producers (observations, the dataset applier) and the role page's structural edit
set it themselves, and they are unchanged. What this module owns is the one
path from a suggestion to a type, :func:`record_role_decision`, and it never
overwrites a type it didn't set: it acts only on a role that is untyped or
carries an ``org_*`` type. ``tests/core/test_role_classification_write_sweep.py``
holds every other module that reads the suggestion store to not writing the
column.

Who is classified (:data:`_ELIGIBLE`): an active, non-jurisdictional role on
an active org, unless the org is a legislature or a party (design D2): its kind
is one, or it carries an identifier whose type implies one
(``entity_identifier_types.implies_org_kind_id``, the org-kind rules' own
reference data), or a producer owns the role (it is in ``producer_crosswalk``).
The rules source suggests from the exact title; Jev asks about untyped eligible
roles.

Design: ``docs/plans/2026-11-24-org-role-type-vocabulary-design.md`` (D1–D4),
plan ``docs/plans/2026-11-28-303-step-3-role-type-suggestions.md``.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

import asyncpg

from src.core import classification_store as cs
from src.core.classification_store import ROLE_TYPE, Action, DecisionError
from src.core.logging import get_logger

logger = get_logger(__name__)

RULES_VERSION = "role-rules-1"

# Exact titles (whitespace collapsed, case-folded) → the type they suggest: the
# vocabulary design's D1 table, plus D3's known typo (`Board Memeber`). A title
# naming two roles ("CEO & Founder") is #876's to split, so it has no rule.
RULES_TITLES: dict[str, str] = {
    "owner": "org_owner",
    "co-owner": "org_owner",
    "managing member": "org_owner",
    "founder": "org_founder",
    "co-founder": "org_founder",
    "ceo": "org_executive",
    "chief executive officer": "org_executive",
    "executive director": "org_executive",
    "interim executive director": "org_executive",
    "president and ceo": "org_executive",
    "president & ceo": "org_executive",
    "coo": "org_officer",
    "chief operating officer": "org_officer",
    "cfo": "org_officer",
    "chief financial officer": "org_officer",
    "general counsel": "org_officer",
    "vice president": "org_officer",
    "board member": "org_board_member",
    "board memeber": "org_board_member",
    "board chair": "org_board_member",
    "board president": "org_board_member",
    "executive board member": "org_board_member",
    "founding board member": "org_board_member",
    "board of directors": "org_board_member",
    "bod member": "org_board_member",
    "lobbyist": "org_lobbyist",
    "contract lobbyist": "org_lobbyist",
    "associate lobbyist": "org_lobbyist",
    "state lobbyist": "org_lobbyist",
}
# D1's "other `Chief … Officer`": any chief officer but the chief executive.
_CHIEF_OFFICER = re.compile(r"^chief [a-z][a-z ]* officer$")

# D2: titles that mean different things on a board, a committee, a party or a
# company. They never get a rules answer; Jev may answer, and a person decides.
AMBIGUOUS_TITLES = frozenset(
    {
        "member",
        "chair",
        "chairman",
        "co-chair",
        "vice chair",
        "director",
        "president",
        "principal",
        "partner",
        "managing partner",
        "managing director",
        "treasurer",
        "secretary",
        "founding member",
        "advisory board member",
        "principal officer",
    }
)

# D2: org kinds whose roles belong to the legislative and party vocabularies.
GUARDED_ORG_KINDS = frozenset({"legislature", "political_party"})
_GUARDED_SQL = ", ".join(f"'{k}'" for k in sorted(GUARDED_ORG_KINDS))


def normalize_title(title: str) -> str:
    """Whitespace collapsed and case-folded: the form the rules match."""
    return " ".join(title.split()).casefold()


def rules_type(title: str) -> str | None:
    """The ``org_*`` type the title alone suggests, or None (D1, D2)."""
    t = normalize_title(title)
    if t in AMBIGUOUS_TITLES:
        return None
    if t in RULES_TITLES:
        return RULES_TITLES[t]
    if _CHIEF_OFFICER.match(t):
        return "org_officer"
    return None


# SQL over roles r JOIN organizations o: the roles this module classifies.
_ELIGIBLE = f"""
    r.archived_at IS NULL AND r.jurisdiction_id IS NULL AND o.archived_at IS NULL
    AND NOT EXISTS (
        SELECT 1 FROM org_kinds gk
        WHERE gk.id = o.org_kind_id AND gk.slug IN ({_GUARDED_SQL}))
    AND NOT EXISTS (
        SELECT 1 FROM identifiers gi
        JOIN entity_identifier_types gt
          ON gt.id = gi.entity_identifier_type_id AND gt.entity_type = 'organization'
        JOIN org_kinds gik ON gik.id = gt.implies_org_kind_id
        WHERE gi.entity_id = o.id AND gik.slug IN ({_GUARDED_SQL}))
    AND NOT EXISTS (
        SELECT 1 FROM producer_crosswalk gx WHERE gx.kind = 'role' AND gx.pm_id = r.id)
"""


# --- answers and decisions ------------------------------------------------


async def latest_answers(db: asyncpg.Connection, role_id: str) -> dict[str, asyncpg.Record]:
    """Each source's current answer for a role, keyed by source; ignored rows skipped."""
    return await cs.latest_answers(db, ROLE_TYPE, role_id)


async def is_decided(db: asyncpg.Connection, role_id: str) -> bool:
    """True when the role's latest manual row is accept, set or dismiss."""
    return cs.is_deciding((await latest_answers(db, role_id)).get("manual"))


_CURRENT_TYPE_SQL = """
SELECT r.jurisdiction_id, t.slug FROM roles r
LEFT JOIN role_types t ON t.id = r.role_type_id WHERE r.id = $1
"""


def _ours(slug: str | None) -> bool:
    """A type this module may replace: none yet, or an ``org_*`` one."""
    return slug is None or slug.startswith("org_")


async def record_role_decision(
    db: asyncpg.Connection,
    *,
    role_id: str,
    action: Action,
    role_type: str | None = None,
    source: str | None = None,
    user_id: str | None = None,
    note: str | None = None,
    untouched_only: bool = False,
    undecided_only: bool = False,
) -> None:
    """Record an operator decision on a role's ``org_*`` type, atomically.

    The org-kind contract (:func:`src.core.classification.record_decision`),
    with three more refusals, all under the role's row lock:

    - ``accept`` / ``set`` name an ``org_*`` type: the suggestion vocabulary.
      Any other type is set on the role page's type field.
    - a role with a jurisdiction is refused: ``org_*`` types are for
      non-jurisdictional roles.
    - a role whose current type isn't ``org_*`` is refused: a producer or the
      role page set it, and a suggestion never overwrites it.

    ``dismiss`` and ``clear`` leave the role untyped.
    """
    async with db.transaction():
        type_id = await cs.prepare_decision(
            db,
            ROLE_TYPE,
            entity_id=role_id,
            action=action,
            value=role_type,
            source=source,
            user_id=user_id,
            note=note,
            untouched_only=untouched_only,
            undecided_only=undecided_only,
        )
        # Raising from here rolls back the manual row prepare_decision wrote.
        if action in ("accept", "set") and not role_type.startswith("org_"):
            raise DecisionError(f"not an organization role type: {role_type!r}")
        current = await db.fetchrow(_CURRENT_TYPE_SQL, role_id)
        if current["jurisdiction_id"] is not None:
            raise DecisionError("a role with a jurisdiction takes no organization role type")
        if not _ours(current["slug"]):
            raise DecisionError(
                f"typed {current['slug']} by a producer or the role page; change it there"
            )
        await db.execute("UPDATE roles SET role_type_id=$1 WHERE id=$2", type_id, role_id)
    logger.info("role type decision role=%s action=%s type=%s", role_id, action, role_type)


async def carry_role_type_on_merge(
    db: asyncpg.Connection, *, loser_id: str, survivor_id: str
) -> None:
    """Merge the loser role's classification into the survivor (the org-kind rule).

    Run inside the role merge's transaction, before the loser row goes. The
    survivor keeps its own decision; with none, it takes the loser's ``manual``
    rows, and the loser's type when its own is untyped or ``org_*`` (a
    producer's type is never overwritten). The loser's rules and Jev rows go.
    """
    if not await cs.carry_decision_on_merge(
        db, ROLE_TYPE, loser_id=loser_id, survivor_id=survivor_id
    ):
        return
    survivor = await db.fetchrow(_CURRENT_TYPE_SQL, survivor_id)
    if _ours(survivor["slug"]):
        await db.execute(
            "UPDATE roles SET role_type_id = (SELECT role_type_id FROM roles WHERE id=$2)"
            " WHERE id=$1",
            survivor_id,
            loser_id,
        )


# --- the rules source -------------------------------------------------------


@dataclass(frozen=True)
class RulesChange:
    """One rules row to insert: the role's answer differs from its latest rules row."""

    role_id: str
    value: str
    note: str | None
    previous: str | None


_RULES_INPUT_SQL = f"""
SELECT r.id AS role_id, r.title, ({_ELIGIBLE}) AS eligible,
       (SELECT s.value FROM classification_suggestions s
         WHERE s.entity_type = 'role' AND s.entity_id = r.id
           AND s.field = 'role_type' AND s.source = 'rules' AND s.ignored_at IS NULL
         ORDER BY s.created_at DESC, s.id DESC LIMIT 1) AS previous
FROM roles r
JOIN organizations o ON o.id = r.organization_id
WHERE r.archived_at IS NULL
ORDER BY r.id
"""


async def plan_rules(db: asyncpg.Connection) -> list[RulesChange]:
    """The rules rows a run would insert, for every active role.

    As for org kinds: a row only when the answer changed. An ineligible role
    (D2's guard, a jurisdiction, a producer's role) has no rule, so an earlier
    answer it carries is answered ``none`` ("no rule applies").
    """
    changes = []
    for r in await db.fetch(_RULES_INPUT_SQL):
        value = rules_type(r["title"]) if r["eligible"] else None
        note = None
        previous = r["previous"]
        if value is None:
            if previous is None or previous == "none":
                continue
            value, note = "none", "no rule applies"
        if value == previous:
            continue
        changes.append(RulesChange(r["role_id"], value, note, previous))
    return changes


async def apply_rules(db: asyncpg.Connection, changes: Iterable[RulesChange]) -> int:
    """Insert the planned rules rows in one transaction; return how many."""
    rows = [(c.role_id, c.value, c.note) for c in changes]
    return await cs.insert_rules(db, ROLE_TYPE, rows, version=RULES_VERSION)
