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
as revised by ``docs/plans/2026-11-29-303-role-vocabulary-revision-design.md``
(one vocabulary for public and private orgs); plan
``docs/plans/2026-11-28-303-step-3-role-type-suggestions.md``.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, get_args

import asyncpg
import httpx

from src.core import classification_store as cs
from src.core import jev_client as jc
from src.core import role_type_question as rq
from src.core.classification_store import (
    DRAIN_LOCK_KEY,
    ROLE_TYPE,
    Action,
    AskFn,
    BulkResult,
    DecisionError,
    DrainResult,
    JevView,
    Origin,
)
from src.core.logging import get_logger

logger = get_logger(__name__)

# role-rules-2 (2026-11-29): "President and CEO" / "President & CEO" retired: two
# roles, for #876 to split (operator ruling on the role gold set).
# role-rules-3 (2026-11-29 vocabulary revision): the chief executive's titles
# suggest org_officer (org_executive retired), and "Employee" / "Staff" suggest
# the new org_staff. Board titles apply on public boards too; they always did in
# code, and the revision makes that right.
RULES_VERSION = "role-rules-3"

# Exact titles (whitespace collapsed, case-folded) → the type they suggest: the
# vocabulary design's D1 table as revised, plus D3's known typo (`Board
# Memeber`). A title naming two roles ("CEO & Founder", "President & CEO") is
# #876's to split, so it has no rule.
RULES_TITLES: dict[str, str] = {
    "owner": "org_owner",
    "co-owner": "org_owner",
    "managing member": "org_owner",
    "founder": "org_founder",
    "co-founder": "org_founder",
    "ceo": "org_officer",
    "chief executive officer": "org_officer",
    "executive director": "org_officer",
    "interim executive director": "org_officer",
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
    "employee": "org_staff",
    "staff": "org_staff",
}
# D1's "other `Chief … Officer`": any chief officer (the chief executive is listed above).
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


# --- double roles (#876) ----------------------------------------------------

# #876 D4: the type proposed for a split part the rules leave open, per the
# operator's #303 rulings (a President or Managing Director takes
# org_board_member, the more powerful role; a principal or partner owns; an
# association's Secretary and Treasurer are officers). A person confirms each.
SPLIT_PART_TYPES: dict[str, str] = {
    "president": "org_board_member",
    "managing director": "org_board_member",
    "chair": "org_board_member",
    "chairman": "org_board_member",
    "co-chair": "org_board_member",
    "vice chair": "org_board_member",
    "chairman of the board": "org_board_member",
    "chair of the board": "org_board_member",
    "principal": "org_owner",
    "partner": "org_owner",
    "managing partner": "org_owner",
    "secretary": "org_officer",
    "treasurer": "org_officer",
    "vp": "org_officer",
}
# D5: ` and `, `&` or `/` joins the offices; a comma never does ("Manager, Operations").
_DOUBLE_SEPARATOR = re.compile(r"\s+and\s+|\s*&\s*|\s*/\s*", re.IGNORECASE)


def _known_office(part: str) -> bool:
    t = normalize_title(part)
    return rules_type(t) is not None or t in AMBIGUOUS_TITLES or t in SPLIT_PART_TYPES


def double_role_parts(title: str) -> list[str] | None:
    """The offices a double title names, in title order, or None (#876 D5).

    Two or more parts, every one an office the vocabulary knows, no office
    twice. Each part keeps its casing, its whitespace collapsed.
    """
    parts = [" ".join(p.split()) for p in _DOUBLE_SEPARATOR.split(title)]
    if len(parts) < 2 or not all(parts):
        return None
    if len({normalize_title(p) for p in parts}) < len(parts):
        return None
    return parts if all(_known_office(p) for p in parts) else None


def proposed_part_type(part: str) -> str | None:
    """The ``org_*`` type proposed for one split part, or None: a person picks (#876 D4)."""
    return rules_type(part) or SPLIT_PART_TYPES.get(normalize_title(part))


# SQL over organizations o: an org whose roles this module may classify (not
# archived, not a legislature or party by kind or by identifier).
_ORG_ELIGIBLE = f"""
    o.archived_at IS NULL
    AND NOT EXISTS (
        SELECT 1 FROM org_kinds gk
        WHERE gk.id = o.org_kind_id AND gk.slug IN ({_GUARDED_SQL}))
    AND NOT EXISTS (
        SELECT 1 FROM identifiers gi
        JOIN entity_identifier_types gt
          ON gt.id = gi.entity_identifier_type_id AND gt.entity_type = 'organization'
        JOIN org_kinds gik ON gik.id = gt.implies_org_kind_id
        WHERE gi.entity_id = o.id AND gik.slug IN ({_GUARDED_SQL}))
"""

# SQL over roles r JOIN organizations o: the roles this module classifies.
_ELIGIBLE = f"""
    r.archived_at IS NULL AND r.jurisdiction_id IS NULL AND {_ORG_ELIGIBLE}
    AND NOT EXISTS (
        SELECT 1 FROM producer_crosswalk gx WHERE gx.kind = 'role' AND gx.pm_id = r.id)
"""


_ELIGIBLE_ONE_SQL = f"""
SELECT EXISTS (
    SELECT 1 FROM roles r JOIN organizations o ON o.id = r.organization_id
    WHERE r.id = $1 AND {_ELIGIBLE})
"""


async def is_eligible(db: asyncpg.Connection, role_id: str) -> bool:
    """Whether this module classifies the role (active, non-jurisdictional, no producer...)."""
    return await db.fetchval(_ELIGIBLE_ONE_SQL, role_id)


_ORG_ELIGIBLE_ONE_SQL = (
    f"SELECT EXISTS (SELECT 1 FROM organizations o WHERE o.id = $1 AND {_ORG_ELIGIBLE})"
)


async def new_role_listed_double(
    db: asyncpg.Connection, organization_id: str, title: str, *, typed: bool
) -> bool:
    """Whether Type review would list a role an observation creates now as a Double role.

    The #987 title check's ``flag``. The queue (:data:`_QUEUE_INPUT_SQL`, then
    :func:`review_queue`) lists an :data:`_ELIGIBLE`, untyped role no person has
    decided whose title :func:`double_role_parts` reads as double, whether or not
    the org's kind is settled (#876 D6). For a role the observation path is
    about to create, only the org half of ``_ELIGIBLE`` is open: the new role is
    active and non-jurisdictional, no decision names it yet, and no producer
    owns it (``producer_crosswalk`` is written only by the dataset applier, never
    by an observation). Hence ``_ORG_ELIGIBLE`` here, the same SQL ``_ELIGIBLE``
    is built from.
    """
    if typed or not double_role_parts(title):
        return False
    return await db.fetchval(_ORG_ELIGIBLE_ONE_SQL, organization_id)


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


async def note_type_edit(
    db: asyncpg.Connection,
    *,
    role_id: str,
    before_id: str | None,
    after_id: str | None,
    user_id: str | None,
) -> None:
    """Record a type the role page's structural edit changed, as a ``manual`` row.

    Call in the edit's transaction. The page sets any type directly; this keeps
    the suggestion store in step, so bulk accept and the review queue treat the
    role as decided by a person (``set``) or sent back (``clear``). An edit that
    leaves the type as it was records nothing.
    """
    if before_id == after_id:
        return
    slug = None
    if after_id is not None:
        slug = await db.fetchval("SELECT slug FROM role_types WHERE id=$1", after_id)
    await cs.insert_manual(
        db,
        ROLE_TYPE,
        entity_id=role_id,
        action="set" if slug else "clear",
        value=slug,
        user_id=user_id,
        note="role page",
    )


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


async def apply_rules_locked(db: asyncpg.Connection) -> list[RulesChange] | None:
    """Plan and apply role rules under ``DRAIN_LOCK_KEY``; None when a drain holds it."""
    if not await db.fetchval("SELECT pg_try_advisory_lock($1)", DRAIN_LOCK_KEY):
        return None
    try:
        changes = await plan_rules(db)
        await apply_rules(db, changes)
        return changes
    finally:
        await db.execute("SELECT pg_advisory_unlock($1)", DRAIN_LOCK_KEY)


# --- Jev: the backlog and the drain -----------------------------------------

# Untyped eligible roles with no live answer from the model, on an org whose
# kind is settled: set, or dismissed. Each role is asked once per model, and the
# org's kind is part of what Jev reads, so a role on an org still in the kind
# review queue waits until the org is decided.
# SQL over roles r JOIN organizations o: the roles Jev is asked about (before
# the once-per-model test). The role gold set samples exactly this population.
# The org's kind is settled: set, or dismissed by a person.
_KIND_SETTLED = """(o.org_kind_id IS NOT NULL OR (
        SELECT m.manual_action FROM classification_suggestions m
        WHERE m.entity_type = 'organization' AND m.entity_id = o.id
          AND m.field = 'org_kind' AND m.source = 'manual' AND m.ignored_at IS NULL
        ORDER BY m.created_at DESC, m.id DESC LIMIT 1) = 'dismiss')"""
ASKABLE = f"""
    {_ELIGIBLE}
    AND r.role_type_id IS NULL
    AND {_KIND_SETTLED}
"""
_BACKLOG_WHERE = f"""
FROM roles r
JOIN organizations o ON o.id = r.organization_id
WHERE {ASKABLE}
  AND NOT EXISTS (
      SELECT 1 FROM classification_suggestions s
      WHERE s.entity_type = 'role' AND s.entity_id = r.id
        AND s.field = 'role_type' AND s.source = 'jev'
        AND s.model = $1 AND s.ignored_at IS NULL)
"""
_BACKLOG_SQL = f"SELECT r.id {_BACKLOG_WHERE} ORDER BY r.created_at DESC, r.id LIMIT $2"
_BACKLOG_COUNT_SQL = f"SELECT count(*) {_BACKLOG_WHERE}"


async def jev_backlog_count(db: asyncpg.Connection, model: str) -> int:
    """Untyped eligible roles, on a settled org, with no live Jev answer from *model*."""
    return await db.fetchval(_BACKLOG_COUNT_SQL, model)


async def _load_role_question(
    db: asyncpg.Connection, role_ids: Sequence[str]
) -> tuple[dict[str, rq.RoleState], dict[str, str]]:
    """What Jev is asked about *role_ids*: each role's state, and the type criteria."""
    return await rq.load_states(db, role_ids), dict(rq.CRITERIA)


async def drain_roles(
    db: asyncpg.Connection,
    *,
    origin: Origin,
    ask: AskFn = jc.ask_role_type,
    client: httpx.AsyncClient | None = None,
    limit: int | None = None,
) -> DrainResult:
    """Role rules, then Jev on the role backlog. The caller holds ``DRAIN_LOCK_KEY``.

    :func:`src.core.classification.drain` runs it after the org kinds, under the
    same lock. Jev is asked only with :func:`jc.is_role_enabled` (``disabled``
    otherwise), about at most *limit* roles (default ``JEV_MAX_PER_RUN``).
    """
    rules_written = await apply_rules(db, await plan_rules(db))
    if not jc.is_role_enabled():
        return DrainResult(status="disabled", rules_written=rules_written)
    rows = await db.fetch(_BACKLOG_SQL, jc.get_model(), limit or jc.max_per_run())
    if not rows:
        return DrainResult(status="idle", rules_written=rules_written)
    result = await cs.ask_and_record(
        db,
        ROLE_TYPE,
        [r["id"] for r in rows],
        load=_load_role_question,
        origin=origin,
        ask=ask,
        client=client,
        replace=False,
    )
    result.rules_written = rules_written
    return result


async def last_answered_at(db: asyncpg.Connection) -> datetime | None:
    """When a run last stored a role-type Jev answer (any origin), or None."""
    return await cs.last_answered_at(db, ROLE_TYPE)


@dataclass(frozen=True)
class RoleJevHealth:
    """Jev on role types, for the dashboard: the flag, the backlog, failures, tokens."""

    enabled: bool
    backlog: int
    last_success: datetime | None
    failed_runs_7d: int
    tokens_all: int
    tokens_month: int


async def health(db: asyncpg.Connection) -> RoleJevHealth:
    """Read role-type Jev health: the flag from the environment, the rest from the runs."""
    row = await cs.run_stats(db, ROLE_TYPE)
    return RoleJevHealth(
        enabled=jc.is_role_enabled(),
        backlog=await jev_backlog_count(db, jc.get_model()),
        last_success=row["last_success"],
        failed_runs_7d=row["failed_7d"],
        tokens_all=int(row["tokens_all"]),
        tokens_month=int(row["tokens_month"]),
    )


# --- bulk accept and the review queue (PR 3, design D3/D4) -----------------

# The gold set's trust sets (operator, 2026-11-29; #303 comment 7251064239):
# the types that cleared the bar (>= 90 % on >= 20 answers). The rules' set is
# keyed by the rules version it was scored on, so a new RULES_VERSION trusts
# nothing until it is scored again; Jev's by the answering model.
TRUSTED_RULES_ROLE_TYPES: dict[str, frozenset[str]] = {
    "role-rules-3": frozenset(
        {"org_owner", "org_founder", "org_officer", "org_board_member", "org_lobbyist"}
    ),
}
TRUSTED_JEV_ROLE_TYPES: dict[str, frozenset[str]] = {
    "jev-1.14.0": frozenset(
        {
            "org_owner",
            "org_founder",
            "org_officer",
            "org_board_member",
            "org_lobbyist",
            "org_staff",
        }
    ),
}

QueueReason = Literal[
    "double", "disagree", "title_collision", "low", "untrusted", "none", "unanswered"
]
# In the order the bulk-accept report lists them.
QUEUE_REASONS: tuple[QueueReason, ...] = get_args(QueueReason)
ReviewReason = Literal[
    "double", "disagree", "title_collision", "low", "untrusted", "none", "unanswered", "cleared"
]
# The queue's reasons: bulk accept's, then a cleared role whose answers it would take.
REVIEW_REASONS: tuple[ReviewReason, ...] = get_args(ReviewReason)
_DISPUTES = frozenset({"disagree", "title_collision"})

# D3: the clear errors fixed on the rows bulk accept takes. Misspellings match
# case-folded; the lowercase forms match exactly, so the org's own casing of
# anything else (Chairman, Co-Founder) stays.
_SPELLING_FIXES = {"board memeber": "Board Member", "principle officer": "Principal Officer"}
_CASE_FIXES = {
    "owner": "Owner",
    "lobbyist": "Lobbyist",
    "co-owner": "Co-Owner",
    "Co-owner": "Co-Owner",
}


def trusted_rules_types(version: str = RULES_VERSION) -> frozenset[str]:
    """The rules types bulk accept takes for *version*: none for an unscored version."""
    return TRUSTED_RULES_ROLE_TYPES.get(version, frozenset())


def title_fix(title: str) -> str | None:
    """D3's fixed title, or None when the title needs no fix."""
    collapsed = " ".join(title.split())
    fixed = _SPELLING_FIXES.get(collapsed.casefold()) or _CASE_FIXES.get(collapsed)
    return fixed if fixed and fixed != title else None


def bulk_outcome(
    rules: str | None, jev: JevView | None, *, threshold: float, title: str
) -> tuple[str, str | None]:
    """What bulk accept does with a role's live answers (design D4, per slug).

    *rules* is the latest rules value (``none`` or None: no rule applies), *jev*
    the live Jev answer. Returns ``("rules" | "jev", type)`` to accept, or
    ``(reason, None)`` to leave the role for the review queue:

    - a *title* naming two roles: ``double``, whatever the answers (#876 D6);
    - any rules type with a Jev answer naming anything else: ``disagree``;
    - a rules type trusted for :data:`RULES_VERSION`: accepted;
    - otherwise Jev's type at or above *threshold* on a type trusted for its
      model (an untrusted rules type waits for Jev to agree): else ``low``,
      ``untrusted``, ``none`` or ``unanswered``.
    """
    if double_role_parts(title):
        return "double", None
    rules = None if rules in (None, rq.NONE_TYPE) else rules
    if rules and jev is not None and jev.value != rules:
        return "disagree", None
    if rules and rules in trusted_rules_types():
        return "rules", rules
    if jev is None:
        return "unanswered", None
    if jev.value == rq.NONE_TYPE:
        return "none", None
    if jev.confidence is None or jev.confidence < threshold:
        return "low", None
    if jev.value not in TRUSTED_JEV_ROLE_TYPES.get(jev.model, frozenset()):
        return "untrusted", None
    return "jev", jev.value


@dataclass(frozen=True)
class BulkItem:
    """One role's bulk-accept outcome: a ``source`` and type to accept, or a ``reason``."""

    role_id: str
    title: str
    # D3's fix, applied with the acceptance; None when the title stays.
    new_title: str | None
    rules: str | None
    jev: str | None
    confidence: float | None
    source: Literal["rules", "jev"] | None
    role_type: str | None
    # The accepted answer's version: RULES_VERSION or the Jev model.
    model: str | None
    reason: QueueReason | None


def _latest_sql(source: str, cols: str) -> str:
    """A role's latest live row from *source*: one index lookup per role (LATERAL).

    Not a ``DISTINCT ON`` CTE joined back: the planner misjudges its size and
    scans it once per role (CR 1, ~400 ms on prod at 1,300 roles).
    """
    return f"""(
    SELECT {cols} FROM classification_suggestions s
    WHERE s.entity_type = 'role' AND s.entity_id = r.id AND s.field = 'role_type'
      AND s.source = '{source}' AND s.ignored_at IS NULL
    ORDER BY s.created_at DESC, s.id DESC LIMIT 1)"""


# #876: eligible, untyped roles no person has decided (latest manual row none
# or a clear) whose title is double: the split worksheet's population (D7).
_DOUBLE_CANDIDATES_SQL = f"""
SELECT r.id AS role_id, r.organization_id AS org_id, dn.display_name AS org_name, r.title
FROM roles r
JOIN organizations o ON o.id = r.organization_id
LEFT JOIN LATERAL {_latest_sql("manual", "s.manual_action")} m ON TRUE
LEFT JOIN v_org_display_names dn ON dn.organization_id = o.id
WHERE {_ELIGIBLE} AND r.role_type_id IS NULL
  AND (m.manual_action IS NULL OR m.manual_action = 'clear')
ORDER BY dn.display_name NULLS LAST, r.title, r.id
"""


async def double_role_candidates(db: asyncpg.Connection) -> list[asyncpg.Record]:
    """Every eligible, untyped, undecided role whose title :func:`double_role_parts` matches."""
    return [r for r in await db.fetch(_DOUBLE_CANDIDATES_SQL) if double_role_parts(r["title"])]


# Eligible untyped roles whose latest manual row, if any, is a clear; with their
# live rules and Jev answers. ``askable`` (the org's kind is settled) is the gold
# set's population, which bulk accept plans and the queue lists; the rest are
# listed only when double (#876 D6), so a double role on an org under Kind
# review still reaches a person.
_QUEUE_INPUT_SQL = f"""
SELECT r.id AS role_id, r.title, r.organization_id AS org_id, dn.display_name AS org_name,
       {_KIND_SETTLED} AS askable,
       m.manual_action, {cs.touched(ROLE_TYPE, "r.id")} AS touched,
       lr.value AS rules_value, j.value AS jev_value, j.confidence AS jev_confidence,
       j.model AS jev_model
FROM roles r
JOIN organizations o ON o.id = r.organization_id
LEFT JOIN LATERAL {_latest_sql("rules", "s.value")} lr ON TRUE
LEFT JOIN LATERAL {_latest_sql("jev", "s.value, s.confidence, s.model")} j ON TRUE
LEFT JOIN LATERAL {_latest_sql("manual", "s.manual_action")} m ON TRUE
LEFT JOIN v_org_display_names dn ON dn.organization_id = o.id
WHERE {_ELIGIBLE} AND r.role_type_id IS NULL
  AND (m.manual_action IS NULL OR m.manual_action = 'clear')
ORDER BY r.id
"""
# Another active, non-jurisdictional role on the org holds this title
# (uq_role_org_title's scope): a fix to it would collide.
_TITLE_TAKEN_SQL = """
SELECT EXISTS (
    SELECT 1 FROM roles o
    WHERE o.organization_id = $1 AND lower(o.title) = lower($2) AND o.id <> $3
      AND o.archived_at IS NULL AND o.jurisdiction_id IS NULL)
"""


async def _row_outcome(
    db: asyncpg.Connection, r: asyncpg.Record, *, threshold: float
) -> tuple[str, str | None, str | None]:
    """:func:`bulk_outcome` on a row, plus the D3 title fix: ``(outcome, type, new_title)``.

    The one reading of a row that the plan and the review queue share. An
    accepted row whose fix would collide is ``title_collision`` (D3: the whole
    row waits, so one seat isn't counted twice under two spellings).
    """
    jev = JevView(r["jev_value"], r["jev_confidence"], r["jev_model"]) if r["jev_value"] else None
    outcome, role_type = bulk_outcome(r["rules_value"], jev, threshold=threshold, title=r["title"])
    if outcome not in ("rules", "jev"):
        return outcome, None, None
    new_title = title_fix(r["title"])
    if new_title and new_title.casefold() != r["title"].casefold():
        if await db.fetchval(_TITLE_TAKEN_SQL, r["org_id"], new_title, r["role_id"]):
            return "title_collision", None, None
    return outcome, role_type, new_title


async def plan_bulk_accept(db: asyncpg.Connection, *, threshold: float) -> list[BulkItem]:
    """Every askable role no operator has touched, and what bulk accept would do with it."""
    items = []
    for r in await db.fetch(_QUEUE_INPUT_SQL):
        if r["touched"] or not r["askable"]:
            continue
        outcome, role_type, new_title = await _row_outcome(db, r, threshold=threshold)
        accepted = outcome in ("rules", "jev")
        items.append(
            BulkItem(
                role_id=r["role_id"],
                title=r["title"],
                new_title=new_title,
                rules=r["rules_value"],
                jev=r["jev_value"],
                confidence=r["jev_confidence"],
                source=outcome if accepted else None,
                role_type=role_type,
                model=(RULES_VERSION if outcome == "rules" else r["jev_model"])
                if accepted
                else None,
                reason=None if accepted else outcome,
            )
        )
    return items


async def apply_bulk_accept(
    db: asyncpg.Connection, items: Iterable[BulkItem], *, user_id: str
) -> BulkResult:
    """Accept each planned item, one transaction per role, fixing its title first (D3).

    Through :func:`record_role_decision` (``untouched_only``), the only writer
    of ``roles.role_type_id``: a role an operator reached after the plan, or
    whose answer changed since, is skipped with the reason and left as it was,
    title included. A fix that collides after all is skipped too.
    """
    result = BulkResult()
    for item in items:
        if item.source is None:
            continue
        try:
            async with db.transaction():
                if item.new_title:
                    await db.execute(
                        "UPDATE roles SET title=$1 WHERE id=$2", item.new_title, item.role_id
                    )
                await record_role_decision(
                    db,
                    role_id=item.role_id,
                    action="accept",
                    role_type=item.role_type,
                    source=item.source,
                    user_id=user_id,
                    note=f"bulk accept {item.model}",
                    untouched_only=True,
                )
        except DecisionError as e:
            result.skipped.append((item.role_id, str(e)))
        except asyncpg.UniqueViolationError:
            result.skipped.append((item.role_id, "title_collision"))
        else:
            result.accepted[(item.source, item.role_type)] += 1
            result.retitled += bool(item.new_title)
    return result


async def run_bulk_accept(
    db: asyncpg.Connection, *, threshold: float, user_id: str
) -> tuple[list[BulkItem], BulkResult] | None:
    """Plan and apply a bulk accept under ``DRAIN_LOCK_KEY``; None when a drain holds it.

    As for org kinds: the lock keeps the drain's writes out from between the
    plan and the acceptances.
    """
    if not await db.fetchval("SELECT pg_try_advisory_lock($1)", DRAIN_LOCK_KEY):
        return None
    try:
        items = await plan_bulk_accept(db, threshold=threshold)
        return items, await apply_bulk_accept(db, items, user_id=user_id)
    finally:
        await db.execute("SELECT pg_advisory_unlock($1)", DRAIN_LOCK_KEY)


async def rules_pending(db: asyncpg.Connection) -> int:
    """Rules rows the current RULES_VERSION would still write: the live answers are behind."""
    return len(await plan_rules(db))


@dataclass(frozen=True)
class ReviewItem:
    """One role in the review queue: its title, org, live answers and why it's there."""

    role_id: str
    title: str
    org_id: str
    org_name: str | None
    rules: str | None
    jev: str | None
    confidence: float | None
    reason: ReviewReason
    # The role's latest manual row is a ``clear``: an operator sent it back.
    cleared: bool


@dataclass(frozen=True)
class ReviewQueue:
    """The queue, in review order, and the untouched roles the next bulk run would accept."""

    items: list[ReviewItem]
    ready: int


def order_review(items: Iterable[ReviewItem]) -> list[ReviewItem]:
    """Double roles, then disputes, then Jev confidence ascending, no answer last, then id."""
    return sorted(
        items,
        key=lambda i: (
            i.reason != "double",
            i.reason not in _DISPUTES,
            i.confidence is None,
            i.confidence or 0.0,
            i.role_id,
        ),
    )


async def review_queue(db: asyncpg.Connection, *, threshold: float) -> ReviewQueue:
    """Every undecided askable role bulk accept leaves for an operator, in review order.

    The org-kind queue's contract (:func:`src.core.classification.review_queue`):
    the reason is the plan's; a cleared role bulk accept would otherwise take is
    ``cleared``; an untouched one is counted in ``ready``, not listed.
    """
    items, ready = [], 0
    for r in await db.fetch(_QUEUE_INPUT_SQL):
        # A role on an org whose kind isn't settled is listed only when double:
        # drop the rest before their outcome's queries (CR 7).
        if not r["askable"] and not double_role_parts(r["title"]):
            continue
        outcome, _, _ = await _row_outcome(db, r, threshold=threshold)
        if outcome in ("rules", "jev"):
            if not r["touched"]:
                ready += 1
                continue
            outcome = "cleared"
        items.append(
            ReviewItem(
                role_id=r["role_id"],
                title=r["title"],
                org_id=r["org_id"],
                org_name=r["org_name"],
                rules=r["rules_value"],
                jev=r["jev_value"],
                confidence=r["jev_confidence"],
                reason=outcome,
                cleared=r["manual_action"] == "clear",
            )
        )
    return ReviewQueue(items=order_review(items), ready=ready)
