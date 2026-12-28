"""usa-wa's `active`: taken at create (#1099), a hint ever after (#592).

The applier writes `organizations.active` in a create's INSERT and never again: PM
keeps the flag, and a warn test names drift. For committees `dissolved` already carries
it, and usa-wa flips every committee inactive at a biennium rollover — so the
hint reads only orgs with no `last_biennium` (Joint/Other, parties, chambers),
the class where usa-wa's flag says something PM's dissolved rule does not.
"""

import pytest

pytest.importorskip("dbt.adapters.duckdb")

from src.core.ingestion.applier import DesiredState, diff_desired  # noqa: E402
from src.core.ingestion.applier_report import entry_json  # noqa: E402
from src.core.ingestion.crosswalk import PRODUCER_SOURCE  # noqa: E402
from src.core.ingestion.mapping import load_manifest, write_desired_state  # noqa: E402
from tests.core.ingestion.applier_fakes import FakeLiveStore  # noqa: E402
from tests.core.ingestion.mapping.conftest import (  # noqa: E402
    DEFAULT_PM_ORGS,
    MO4,
    MO6,
    NOW,
    O6,
    ORG_ANCHORS,
    fixture_csv,
    pm_org_row,
)

HINT = "org_active_divergence"

# Every test here builds the dbt project (#890: the commit hook routes by it).
pytestmark = pytest.mark.dbt


def _with(pm_id, active, *, archived_at=None):
    return [r for r in DEFAULT_PM_ORGS if r[0] != pm_id] + [
        pm_org_row(pm_id, active, archived_at=archived_at)
    ]


def test_staging_carries_usa_was_active_flag(build):
    b = build()

    flags = {r[0]: r[-1] for r in b.rows("stg_usa_wa__organizations")}
    assert flags[O6] is True
    assert b.columns("stg_usa_wa__organizations")[-1] == "active"


def test_agreement_raises_nothing(build):
    assert HINT not in build().warnings


def test_a_joint_committee_pm_holds_active_that_usa_wa_does_not_is_named(build):
    """GFIE (#591): usa-wa had it inactive; PM had it live until a person looked."""
    b = build(pm_orgs=_with(MO6, False))

    assert HINT in b.warnings


def test_a_committee_mismatch_is_left_to_dissolved(build):
    """The rollover flips every committee in usa-wa at once: no hint for them."""
    b = build(pm_orgs=_with(MO4, False))

    assert HINT not in b.warnings


def test_an_org_pm_archived_is_not_named(build):
    b = build(pm_orgs=_with(MO6, False, archived_at=NOW))

    assert HINT not in b.warnings


async def test_a_published_flag_reaches_the_create_entry_and_no_anchored_one(build, tmp_path):
    """#1099, from usa-wa's CSV to the report line: a historical committee arrives
    inactive, and an anchored one whose flag flips in the same snapshot stays a noop."""
    historical = "01O13000000000000000000000A"
    flipped = {
        f"{O6},Joint Transportation Committee,,,Joint,other,,,true": (
            f"{O6},Joint Transportation Committee,,,Joint,other,,,false"
        )
    }
    csv = fixture_csv(
        "organizations",
        replace=flipped,
        add=[f"{historical},Joint Committee on Nothing,,,Joint,other,,,false"],
    )
    b = build(datasets={"organizations": csv})
    write_desired_state(b.duckdb_path, tmp_path)
    manifest = load_manifest()
    store = FakeLiveStore(
        crosswalk=[
            {
                "source": PRODUCER_SOURCE,
                "kind": "organization",
                "producer_id": producer_id,
                "pm_id": pm_id,
                "resolution": "live",
            }
            for producer_id, pm_id in ORG_ANCHORS
        ],
        tables={
            "organizations": [
                {"id": pm_id, "active": True, "archived_at": None} for _, pm_id in ORG_ANCHORS
            ]
        },
        lookups={
            ("entity_event_types", "slug", "id"): {
                slug: slug for slug in ("dissolved", "succeeded_by", "merged_with", "split_from")
            }
        },
    )

    diff = await diff_desired(DesiredState.load(tmp_path, manifest), manifest, store)

    entries = {e.producer_id: e for e in diff.entries if e.table == "desired_organizations"}
    assert entry_json(entries[historical])["kind"] == "create"
    assert entry_json(entries[historical])["changes"] == {"active": [None, False]}
    assert entries[O6].kind == "noop"
    assert b.warnings.count(HINT) == 1  # O6's drift is the hint's to name
