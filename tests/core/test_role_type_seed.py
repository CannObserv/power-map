"""The `_elect` role types mirror their bases (#883 usa-wa#600, #1011 usa-wa#676).

usa-wa publishes a member-elect, a 2026 winner between the race call and the
term's first day, on a `seat-elect:` role of its own type. That office is
the seat's, held early: a House seat-elect is per-position like its seat, a
Senate seat-elect is one per district, and each holds one person at a time.
A projected committee officer (#1011), the caucus's 2027-28 pick before the
chamber votes, takes the officer type's `_elect` twin on a role of its own.
`role_types` has no remote write path (#302), so the seed is the only place the
vocabulary can change; this pins each `_elect` row to its base's flags in
`src/core/schema.sql`.
"""

import re
from pathlib import Path

SCHEMA = Path("src/core/schema.sql").read_text()

_SEED_BLOCK_RE = re.compile(
    r"INSERT INTO _seed_role_types \(id, slug, display_name, expects_jurisdiction,"
    r"[^)]*\) VALUES(.*?);",
    re.DOTALL,
)
_RETIRED_ID_RE = re.compile(r"DELETE FROM role_types WHERE id = '(\w+)'")
_ROW_RE = re.compile(
    r"\(\s*'(\w+)',\s*'(\w+)',\s*'([^']*)',\s*(TRUE|FALSE),\s*(TRUE|FALSE),\s*(TRUE|FALSE),"
    r"\s*'(\w+)'\s*\)"
)


def _seed_ids() -> list[str]:
    """Every id the seed block names, in order."""
    return [row[0] for row in _ROW_RE.findall(_SEED_BLOCK_RE.search(SCHEMA).group(1))]


def _seed() -> dict[str, tuple]:
    """Each seeded slug → (display_name, expects_jurisdiction, requires_qualifier,
    forbids_qualifier, occupancy)."""
    block = _SEED_BLOCK_RE.search(SCHEMA)
    assert block, "role_types seed block not found in schema.sql"
    return {slug: tuple(rest) for _id, slug, *rest in _ROW_RE.findall(block.group(1))}


def test_the_parser_reads_every_seeded_row():
    """Every row in the block parses, so a mirror check cannot pass vacuously."""
    block = _SEED_BLOCK_RE.search(SCHEMA).group(1)
    assert len(_seed()) == block.count("('01KX")
    assert _seed()["state_senator"] == ("State Senator", "TRUE", "FALSE", "FALSE", "single")


def test_each_member_elect_type_mirrors_its_seat():
    seed = _seed()
    for seat in ("state_representative", "state_senator"):
        elect = f"{seat}_elect"
        assert elect in seed, f"{elect} is not seeded"
        assert seed[elect][1:] == seed[seat][1:], f"{elect}'s flags differ from {seat}'s"
        assert seed[elect][0] == f"{seed[seat][0]}-elect"


# usa-wa's committee officer types, each with an `_elect` twin (#1011, usa-wa#676).
_COMMITTEE_OFFICERS = (
    "committee_chair",
    "committee_vice_chair",
    "committee_ranking_member",
    "committee_assistant_ranking_member",
)


def test_each_committee_officer_elect_type_mirrors_its_officer():
    """A projected officer's office is the officer's, held before the chamber votes.

    All four are seeded at once: the ranking-member pair arrives with the
    Republican caucuses' slates, and a type added then costs a deploy and a red night.
    """
    seed = _seed()
    for officer in _COMMITTEE_OFFICERS:
        elect = f"{officer}_elect"
        assert elect in seed, f"{elect} is not seeded"
        assert seed[elect][1:] == seed[officer][1:], f"{elect}'s flags differ from {officer}'s"
        assert seed[elect][0] == f"{seed[officer][0]}-elect"


def test_the_seed_reuses_no_id_and_no_retired_id():
    """The retire blocks delete by fixed id, so a seed row reusing one would be dropped."""
    ids = _seed_ids()
    retired = set(_RETIRED_ID_RE.findall(SCHEMA))
    assert retired >= {"01KX0000000000000000000003", "01KX000000000000000000000G"}
    assert len(ids) == len(set(ids))
    assert retired.isdisjoint(ids)
