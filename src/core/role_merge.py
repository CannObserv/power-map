"""The role merge primitive: fold one role into another (#919).

Three paths fold roles: the admin role merge (`src.api.admin.orgs_roles`), the
org merge's role pairs (`src.api.admin.orgs_merge`) and the role data-quality
sweep (`scripts/sweep_role_data_quality.py`). Each used to carry its own copy of
the fold, and the copies drifted: the sweep's skipped the tombstones (#467), the
overlay (#514) and the relationship edges (#301); the org merge's skipped the
role-type carry (#303). Every caller now folds through :func:`merge_role_into`,
so each step below is owed once.

Notes are the caller's: a curator's merge and the sweep each prepend their own
audit line to the survivor's notes, and the org merge writes none.
"""

import asyncpg

from src.core.ancillary_migrate import (
    rehome_assignment_relationships,
    rehome_conflicting_assignment_ancillary,
    rehome_curation_overlay,
    rehome_role_ancillary,
)
from src.core.ingestion.crosswalk import repoint_anchors
from src.core.merge_signals import record_merge_tombstones
from src.core.role_classification import carry_role_type_on_merge

__all__ = ["merge_role_into"]

# A loser assignment with an active winner-side twin on (person, start_date):
# exactly what `uq_role_assignment_person_role_start` refuses once re-pointed, so
# the one case a re-point cannot serve. Archived rows never collide (the index is
# partial on active rows) and re-point with the rest.
_CONFLICT_PAIRS_SQL = """
SELECT l.id AS loser_ra, w.id AS winner_ra
  FROM role_assignments l
  JOIN role_assignments w
    ON w.role_id = $2 AND w.archived_at IS NULL
   AND w.person_id = l.person_id
   AND w.start_date IS NOT DISTINCT FROM l.start_date
 WHERE l.role_id = $1 AND l.archived_at IS NULL
 ORDER BY l.id
"""


async def merge_role_into(
    db: asyncpg.Connection, *, winner_id: str, loser_id: str
) -> list[tuple[str, str]]:
    """Fold role ``loser_id`` into ``winner_id`` and hard-delete the loser.

    The caller owns the transaction and has validated the pair (both exist,
    whatever its own rules on org and archive state). Every loser assignment
    keeps its id and moves to the winner (#467), except a same-person,
    same-start duplicate of a winner assignment: that one is dropped, after its
    ancillary, relationship edges and curator overrides move to the survivor
    (#324, #301, #514). Each deleted row — the duplicates and the loser role —
    is tombstoned with its survivor (#467) and every producer anchor naming it is
    re-pointed there (#919). The loser's role-type decision carries (#303).

    Returns the ``(loser_assignment_id, winner_assignment_id)`` pairs dropped.

    Raises:
        ValueError: ``winner_id == loser_id``. Every assignment would pair with
            itself as a duplicate, and the fold would delete them all, then the role.
    """
    if winner_id == loser_id:
        raise ValueError(f"cannot merge role {winner_id} into itself")
    pairs = [
        (r["loser_ra"], r["winner_ra"])
        for r in await db.fetch(_CONFLICT_PAIRS_SQL, loser_id, winner_id)
    ]
    await rehome_conflicting_assignment_ancillary(db, pairs)
    await rehome_assignment_relationships(db, pairs)
    await rehome_curation_overlay(db, "assignment", pairs)
    # Delete exactly the rows just re-homed, from the same pair list, so the
    # re-homed set and the deleted set are provably identical (#324 CR2).
    await db.execute(
        "DELETE FROM role_assignments WHERE id = ANY($1::text[])",
        [loser_ra for loser_ra, _ in pairs],
    )
    await record_merge_tombstones(db, "role_assignment", pairs)
    await repoint_anchors(db, "assignment", pairs)
    await db.execute("UPDATE role_assignments SET role_id=$1 WHERE role_id=$2", winner_id, loser_id)

    # #326/#808: the loser's contacts/links/identifiers have no FK — re-home them
    # first (trg_roles_identifiers refuses the delete while an identifier remains).
    await rehome_role_ancillary(db, loser_id, winner_id)
    await rehome_curation_overlay(db, "role", [(loser_id, winner_id)])
    await carry_role_type_on_merge(db, loser_id=loser_id, survivor_id=winner_id)
    await db.execute("DELETE FROM roles WHERE id=$1", loser_id)
    await record_merge_tombstones(db, "role", [(loser_id, winner_id)])
    await repoint_anchors(db, "role", [(loser_id, winner_id)])
    return pairs
