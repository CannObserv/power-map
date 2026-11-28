"""The one question Jev is asked about a role's type (#303 step 3).

Both the production drain (``src/core/role_classification.py``) and the role
gold set build their requests from here, so the gold set scores exactly what
runs. One role per request: the state holds one ``role``, and the question is
one Choice named ``role_type`` over the seven ``org_*`` role types plus
``none``.

The criteria are written here, not read from ``role_types`` (operator decision,
2026-11-28): the table has no description column, and adding one would change
``GET /role-types`` for text only the classifier reads. Each criterion states
the concept from the vocabulary design's D1.

What is sent: the role's title, its org's display name, the org's kind (its
display name, once an operator has settled it), and the full names of the
public registries that list the org (never the identifier values). Never a
person's name: the role's holders are not read at all. Changing ``CONTEXT``,
``INSTRUCTIONS``, a criterion or the state means re-scoring the gold set.

Design: ``docs/plans/2026-11-24-org-role-type-vocabulary-design.md`` (D1, D4).
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

import asyncpg

CONTEXT = (
    "One role from a public-affairs database that maps people, organizations and the roles "
    "people hold in them. `role.title` is the role's title at its organization; "
    "`role.org_name` is the organization's name; `role.org_kind` is the kind of organization, "
    "if known; `role.org_listed_in` names the public registries that list the organization."
)
QUESTION_NAME = "role_type"
INSTRUCTIONS = (
    "What does a person holding `role` do for the organization? Choose the role type that "
    "fits the title; if the title names more than one, or none fits, choose none."
)
NONE_TYPE = "none"

#: The options, in vocabulary (seed id) order, then ``none``.
CRITERIA: dict[str, str] = {
    "org_owner": (
        "Holds equity or ownership in the organization: an owner, co-owner or managing member"
    ),
    "org_founder": "Founded or co-founded the organization",
    "org_executive": (
        "The organization's chief executive: a CEO, an executive director, or the appointed "
        "head of a company, nonprofit or agency (not an elected office)"
    ),
    "org_officer": (
        "A named officer below the chief executive: a chief operating or financial officer, "
        "general counsel, a vice president, or another chief officer"
    ),
    "org_board_member": (
        "A seat on the organization's governing board of directors, including its chair "
        "or president"
    ),
    "org_lobbyist": (
        "Lobbies government for or on behalf of the organization, as staff or under contract"
    ),
    "org_member": (
        "A member of a membership organization (an association, coalition, union, cooperative "
        "or network), or the organization's representative in one"
    ),
    NONE_TYPE: (
        "None of the others: an elected or public office, a legislative, committee or party "
        "role, a staff position or employee, a title naming more than one role, or anything else"
    ),
}


@dataclass(frozen=True)
class RoleState:
    """What Jev is told about one role."""

    title: str
    org_name: str
    org_kind: str | None
    org_listed_in: tuple[str, ...]


def build_questions(crit: dict[str, str]) -> dict[str, dict]:
    """Return the request's ``questions``: one Choice named ``QUESTION_NAME``."""
    return {QUESTION_NAME: {"type": "choice", "instructions": INSTRUCTIONS, "criteria": crit}}


def build_state(role: RoleState) -> dict:
    """Return the request's ``state`` for one role."""
    return {
        "context": CONTEXT,
        "role": {
            "title": " ".join(role.title.split()),
            "org_name": role.org_name,
            "org_kind": role.org_kind,
            "org_listed_in": list(role.org_listed_in),
        },
    }


_ROLES_SQL = """
SELECT r.id, r.title, r.organization_id, dn.display_name AS org_name, k.display_name AS org_kind
FROM roles r
JOIN organizations o ON o.id = r.organization_id
LEFT JOIN v_org_display_names dn ON dn.organization_id = o.id
LEFT JOIN org_kinds k ON k.id = o.org_kind_id
WHERE r.id = ANY($1::text[])
"""
_LISTED_SQL = """
SELECT DISTINCT i.entity_id, t.full_name
FROM identifiers i
JOIN entity_identifier_types t ON t.id = i.entity_identifier_type_id
WHERE i.entity_id = ANY($1::text[])
  AND t.entity_type = 'organization' AND NOT t.is_internal
ORDER BY i.entity_id, t.full_name
"""


async def load_states(db: asyncpg.Connection, role_ids: Sequence[str]) -> dict[str, RoleState]:
    """Return each role's :class:`RoleState` (an unnamed org gets ``org_name=""``)."""
    rows = {r["id"]: r for r in await db.fetch(_ROLES_SQL, list(role_ids))}
    org_ids = sorted({r["organization_id"] for r in rows.values()})
    listed: dict[str, list[str]] = defaultdict(list)
    for r in await db.fetch(_LISTED_SQL, org_ids):
        listed[r["entity_id"]].append(r["full_name"])
    return {
        rid: RoleState(
            title=r["title"],
            org_name=r["org_name"] or "",
            org_kind=r["org_kind"],
            org_listed_in=tuple(listed[r["organization_id"]]),
        )
        for rid, r in rows.items()
    }
