"""The double-role detector and each part's proposed type (#876 design D4, D5).

A title names two roles when ``and``, ``&`` or ``/`` joins two or more parts and
every part is an office the #303 vocabulary knows. Never a comma: "Manager,
Operations" is one office and its unit. Conservative on purpose: a miss is
added by a person, a false flag costs every reviewer a look.
"""

import pytest

from src.core import role_classification as rc


@pytest.mark.parametrize(
    ("title", "parts"),
    [
        ("Founder & CEO", ["Founder", "CEO"]),
        ("CEO & Founder", ["CEO", "Founder"]),
        ("Co-Founder and CEO", ["Co-Founder", "CEO"]),
        ("President and CEO", ["President", "CEO"]),
        ("President & CEO", ["President", "CEO"]),
        ("Founder/CEO", ["Founder", "CEO"]),
        ("Owner / Founder", ["Owner", "Founder"]),
        ("Co-Owner and Chief Operating Officer", ["Co-Owner", "Chief Operating Officer"]),
        ("Executive Director and Lobbyist", ["Executive Director", "Lobbyist"]),
        ("Principal and Lobbyist", ["Principal", "Lobbyist"]),
        ("Board President and Founder", ["Board President", "Founder"]),
        ("Co-Founder/Chairman of the Board", ["Co-Founder", "Chairman of the Board"]),
        ("Co-Founder/VP", ["Co-Founder", "VP"]),
        ("Secretary and Treasurer", ["Secretary", "Treasurer"]),
        ("Founder, CEO & Board Member", None),  # a comma never splits
        ("Founder and  ceo", ["Founder", "ceo"]),  # whitespace collapsed, casing kept
        ("Founder & CEO & Board Member", ["Founder", "CEO", "Board Member"]),
    ],
)
def test_a_double_title_splits_into_its_offices(title, parts):
    assert rc.double_role_parts(title) == parts


@pytest.mark.parametrize(
    "title",
    [
        "CEO",
        "President",
        "Research and Development Manager",
        "Political and Legislative Director",
        "Director of Public Affairs and Government Relations",
        "Manager, Operations",
        "Vice President, Business Development",
        "Sales/Tech Support",
        "Founder &",
        "& CEO",
        "Founder & Founder",  # one office named twice
        "",
    ],
)
def test_a_single_office_or_unknown_part_is_not_double(title):
    assert rc.double_role_parts(title) is None


def test_a_double_title_never_gets_a_rule():
    for title in ("Founder & CEO", "President and CEO", "Owner/Founder"):
        assert rc.rules_type(title) is None


@pytest.mark.parametrize(
    ("part", "expected"),
    [
        ("CEO", "org_officer"),
        ("Founder", "org_founder"),
        ("Co-Owner", "org_owner"),
        ("Lobbyist", "org_lobbyist"),
        ("President", "org_board_member"),  # ruling 4: the more powerful role
        ("Managing Director", "org_board_member"),
        ("Chairman of the Board", "org_board_member"),
        ("Chair", "org_board_member"),
        ("Principal", "org_owner"),
        ("Managing Partner", "org_owner"),
        ("Secretary", "org_officer"),
        ("Treasurer", "org_officer"),
        ("VP", "org_officer"),
        ("Director", None),  # a person picks
        ("Member", None),
    ],
)
def test_each_part_proposes_a_type(part, expected):
    assert rc.proposed_part_type(part) == expected


def test_every_proposal_is_an_org_type():
    for part in rc.SPLIT_PART_TYPES:
        assert rc.SPLIT_PART_TYPES[part].startswith("org_")
