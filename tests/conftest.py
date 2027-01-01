"""Root test configuration.

Redirects DATABASE_URL to TEST_DATABASE_URL when the latter is set, so that
integration tests never touch the production database when run with the
standard `.env` file loaded.

If TEST_DATABASE_URL is absent, all integration-marked tests are skipped.
The db_pool fixture hard-fails (not skips) when TEST_DATABASE_URL is unset —
this is a last-resort guard to prevent accidental production DB truncation if
a test requests db_pool without the integration marker.
"""

import os
import sys

import asyncpg
import pytest
import pytest_asyncio

from src.core.db import POOL_SERVER_SETTINGS, apply_schema
from src.core.normalizers import address as addr_mod
from tests import optional_groups, vendor_skills
from tests.db_utils import reset_data_tables

INTEGRATION_SKIP_REASON = (
    "TEST_DATABASE_URL not set — set it in .env (see docs/COMMANDS.md); skipping integration tests"
)


def pytest_configure(config):
    """Swap DATABASE_URL → TEST_DATABASE_URL before any test collection."""
    test_url = os.environ.get("TEST_DATABASE_URL")
    if test_url:
        os.environ["DATABASE_URL"] = test_url
    # Cap the app-level pool (created by TestClient lifespan) at two connections
    # so the full suite doesn't exhaust DO DB slots (issue #226).
    # The test db_pool fixture passes explicit min/max and ignores these.
    os.environ.setdefault("DB_POOL_MIN_SIZE", "1")
    os.environ.setdefault("DB_POOL_MAX_SIZE", "2")
    # #877: no in-process classification drainer under test. A TestClient
    # lifespan would otherwise start one, and a wake() from a test's org create
    # would drain (and write rules rows) outside that test's rollback.
    os.environ["CLASSIFICATION_DRAINER"] = "off"
    # #450: asking for the browser tier against an environment `uv sync` has
    # pruned collects nothing and exits 0. Abort instead of passing vacuously.
    reason = optional_groups.browser_guard_reason(getattr(config.option, "markexpr", "") or "")
    if reason:
        pytest.exit(reason, returncode=2)


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """Name anything this run could not cover (#450, #461 CR).

    Two ways coverage silently shrinks: a pruned environment makes whole tiers
    `importorskip` away, and an uninitialised `skills-vendor/` makes the
    vendored-driver guards skip. Without these lines a green summary overstates
    what was verified. An absent `skills-vendor/` also fails two tests, by design,
    so that run is red rather than banner-green: `test_vendor_skills.py`'s
    happy-path `test_present_is_true_when_the_submodule_is_initialised` and
    `test_contains_commit_defaults_to_the_vendored_submodule` (#1046;
    docs/DEVELOPMENT.md § Worktree test parity).
    """
    missing = optional_groups.missing_optional_groups()
    if missing:
        terminalreporter.write_sep("!", optional_groups.missing_groups_banner(missing), red=True)
    if not vendor_skills.vendor_skills_present():
        terminalreporter.write_sep("!", vendor_skills.absent_banner(), red=True)


def pytest_collection_modifyitems(config, items):
    """Skip integration tests when TEST_DATABASE_URL is not set."""
    if os.environ.get("TEST_DATABASE_URL"):
        return
    skip = pytest.mark.skip(reason=INTEGRATION_SKIP_REASON)
    for item in items:
        if "integration" in item.keywords:
            item.add_marker(skip)


class _DbtNeedsItsMarker:
    """Stands in for `dbtRunner` in a test without `pytest.mark.dbt` (#890)."""

    def __init__(self, nodeid: str):
        self.nodeid = nodeid

    def __call__(self, *args, **kwargs):
        return self

    def invoke(self, args):
        pytest.fail(
            f"{self.nodeid} runs dbt ({args[0] if args else '?'}) without pytest.mark.dbt. "
            "Mark it: the commit hook routes the dbt tier by that marker "
            "(scripts/commit_tests.py, docs/TESTING.md § Commit hook)."
        )


@pytest.fixture(autouse=True)
def _dbt_needs_its_marker(request, monkeypatch):
    """Fail a dbt build in an unmarked test (#890); `dbtRunner` is run_dbt's only door.

    The mapping package is imported at collection by every module that builds,
    so looking in sys.modules (never importing dbt here) is enough.
    """
    mapping = sys.modules.get("src.core.ingestion.mapping")
    if mapping is not None and request.node.get_closest_marker("dbt") is None:
        monkeypatch.setattr(mapping, "dbtRunner", _DbtNeedsItsMarker(request.node.nodeid))


@pytest.fixture(autouse=True)
def _jev_role_flag_off(monkeypatch):
    """Role-type Jev calls are off unless a test turns them on (#303 step 3).

    The tests load ``/etc/power-map/.env``, which turns the master
    ``JEV_SUGGESTIONS_ENABLED`` on and holds the real key. A drain that also read
    a role flag set there would call TypeSafe from any test that drains without
    faking the role ask.
    """
    monkeypatch.delenv("JEV_ROLE_SUGGESTIONS_ENABLED", raising=False)


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def db_pool():
    """Session-scoped asyncpg pool for integration test helpers.

    Eliminates per-helper-call TCP handshake + asyncpg type-introspection
    overhead. Schema is applied once on first acquisition; downstream fixtures
    reuse the prepared DB. Data tables (everything except reference/lookup
    tables) are truncated at session start to prevent cross-session accumulation.

    To consume this fixture from a test module, mark it as integration:

        pytestmark = pytest.mark.integration

    Then have fixtures and tests accept ``db_pool`` and use
    ``async with db_pool.acquire() as conn:`` instead of
    ``await asyncpg.connect(...)``.

    Hard-fails (not skips) when TEST_DATABASE_URL is unset — last-resort
    guard against accidental production DB truncation when a test requests
    this fixture without the integration marker.
    """
    test_url = os.environ.get("TEST_DATABASE_URL")
    if not test_url:
        pytest.fail(
            "db_pool requires TEST_DATABASE_URL — refusing to operate on a non-test database. "
            "Set TEST_DATABASE_URL in .env (see docs/COMMANDS.md)."
        )
    # The app pool's startup parameters (#664), so endpoint tests scan as prod does.
    pool = await asyncpg.create_pool(
        test_url, min_size=1, max_size=2, server_settings=POOL_SERVER_SETTINGS
    )
    try:
        async with pool.acquire() as conn:
            await apply_schema(conn)
            await reset_data_tables(conn)
        yield pool
    finally:
        await pool.close()


@pytest.fixture
def local_address_normalizer(monkeypatch):
    """Pin the local (usaddress) normalizer for tests that write address claims.

    Deletes ADDRESS_VALIDATOR_API_KEY and resets the cached normalizer so address
    claims normalize deterministically without depending on the external validator.
    Request it from any test — writer-level or endpoint-level — whose path reaches
    ``write_addresses``.
    """
    monkeypatch.delenv("ADDRESS_VALIDATOR_API_KEY", raising=False)
    addr_mod._reset_normalizer()
    try:
        yield
    finally:
        addr_mod._reset_normalizer()
