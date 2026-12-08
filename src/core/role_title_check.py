"""The role title check (#987): what a plain role create of a title would do.

A producer asks, before it sends anything, how Power Map reads a role title at
an organization: the offices it names when it is a double role
(:func:`~src.core.role_classification.double_role_parts`), and what a
non-jurisdictional create through the observation path would do with it. The
answer is built from the create's own pieces, never a copy of its rules:
:func:`~src.core.observation.plan_role` (every check and the match
:func:`~src.core.observation.resolve_role` makes) and
:func:`~src.core.role_classification.new_role_listed_double` (Type review's
"Double role" listing). Read-only: the plan writes nothing, so neither does
the check.

``on_create`` is one of:

- ``reject``: the create is refused; ``reason_code`` is the refusal's own code.
- ``exists``: an active role on the org already holds the title (any case), so
  the create attaches to ``role_id`` and creates nothing. A typed create fills
  an untyped role's type in place (#266).
- ``flag``: the create makes a role Type review lists at once as a Double role.
- ``accept``: the create makes a role and nothing lists it as a Double role.

A jurisdictional role matches on its structural key, not its title, so the
check takes no ``jurisdiction_id``. Nothing rejects a double title today; if a
create ever does, the plan refuses and the check answers ``reject`` with it.
``tests/core/test_role_title_check.py`` pins every value against the create.
"""

from dataclasses import dataclass
from typing import Literal

import asyncpg

from src.core.observation import plan_role
from src.core.refusals import ObservationReasonCode
from src.core.role_classification import double_role_parts, new_role_listed_double

OnCreate = Literal["accept", "flag", "reject", "exists"]


@dataclass(frozen=True)
class TitleCheck:
    """One title's answer: its parts, what a create would do, and that outcome's detail."""

    parts: list[str] | None
    on_create: OnCreate
    # The role a create would attach to: set iff ``exists``.
    role_id: str | None = None
    # The create's refusal code: set iff ``reject``.
    reason_code: ObservationReasonCode | None = None


async def check_role_title(
    db: asyncpg.Connection, organization_id: str, title: str, *, role_type: str | None = None
) -> TitleCheck:
    """What a plain role create of *title* at *organization_id* would do; writes nothing."""
    parts = double_role_parts(title) if title else None
    plan = await plan_role(db, organization_id, title, role_type=role_type)
    if plan.refusal is not None:
        return TitleCheck(parts, "reject", reason_code=plan.refusal.code)
    if plan.existing_id is not None:
        return TitleCheck(parts, "exists", role_id=plan.existing_id)
    typed = plan.role_type_id is not None
    if await new_role_listed_double(db, organization_id, title, typed=typed):
        return TitleCheck(parts, "flag")
    return TitleCheck(parts, "accept")
