"""Tests for the pure-ASGI request-capture middleware (#260, step 3)."""

import asyncio
import hashlib
import json
import logging
import os
from unittest.mock import patch

import pytest
import pytest_asyncio

from src.api.public import middleware as mw
from src.api.public.middleware import (
    RequestLogMiddleware,
    _enrich,
    _pending_writes,
    drain_pending_writes,
    route_group_for_path,
)
from src.core.db import generate_id
from src.core.json_depth import MAX_JSON_DEPTH
from src.core.storable_text import find_unstorable
from tests.db_utils import drop_committed_key


async def _drain_pending_writes(timeout: float = 5.0):
    """Await any in-flight fire-and-forget capture writes (test helper).

    Thin wrapper over the production ``drain_pending_writes`` (#286) so the
    fixtures/tests exercise the same drain the ASGI shutdown hook uses.
    """
    await drain_pending_writes(timeout)


async def _poll_row(db, sql, *args, tries: int = 50, delay: float = 0.05):
    """Poll for a capture row written by the fire-and-forget task (#262).

    The capture INSERT now runs on a background task on the app's event loop, so
    it may land just after the sync TestClient request returns. Retry a few times
    before giving up rather than assuming the row is present immediately.
    """
    row = None
    for _ in range(tries):
        row = await db.fetchrow(sql, *args)
        if row is not None:
            return row
        await asyncio.sleep(delay)
    return row


# ---------------------------------------------------------------------------
# Unit — route classification (no DB)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/people/observations",
        "/api/v1/orgs/observations",
        "/api/v1/jurisdictions/observations",
        "/api/v1/observations",
        "/api/v1/people/observations/",
    ],
)
def test_route_group_observations(path):
    assert route_group_for_path(path) == "observations"


def test_retired_feed_path_is_other():
    """The /changes group retired with the feed (#502); a stray poll is just 'other'."""
    assert route_group_for_path("/api/v1/changes") == "other"
    assert route_group_for_path("/api/v1/changes/") == "other"


@pytest.mark.parametrize(
    "path",
    ["/api/v1/", "/api/v1/people/01ABC", "/api/v1/orgs", "/api/v1/link-types"],
)
def test_route_group_other(path):
    assert route_group_for_path(path) == "other"


# ---------------------------------------------------------------------------
# Unit — fire-and-forget scheduling (#262, no DB)
# ---------------------------------------------------------------------------


async def _run_middleware(monkeypatch, *, downstream=None):
    """Drive one GET /api/v1/ request through the middleware with a stub app.

    Returns (send_messages, response_returned_at, write_scheduled). ``_write`` is
    patched so no DB is touched; scheduling is what we assert on.
    """

    async def _default_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    app = downstream or _default_app
    middleware = RequestLogMiddleware(app)

    scope = {
        "type": "http",
        "path": "/api/v1/",
        "method": "GET",
        "headers": [],
        "state": {},
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    sent = []

    async def send(message):
        sent.append(message)

    await middleware(scope, receive, send)
    return sent


async def test_write_scheduled_not_awaited_in_request_path(monkeypatch):
    """The INSERT is scheduled as a background task, not awaited synchronously.

    Simulated by a slow ``_write``: the request must return before the write
    resolves. We assert the middleware call completes with the write still
    pending, then drain it.
    """
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_write(_params):
        started.set()
        await release.wait()

    with patch.object(RequestLogMiddleware, "_write", side_effect=slow_write, autospec=False):
        sent = await _run_middleware(monkeypatch)
        # Response already produced by send()...
        assert any(m["type"] == "http.response.start" for m in sent)
        # ...but the write task is still pending (not awaited in the request path).
        await asyncio.wait_for(started.wait(), timeout=1)
        assert len(_pending_writes) >= 1
        assert not all(t.done() for t in _pending_writes)
        release.set()
        await _drain_pending_writes()

    assert len(_pending_writes) == 0  # task-reference set drained on completion


async def test_capture_failure_is_swallowed(monkeypatch):
    """A background write failure must never propagate to the request path."""

    async def boom(_self, _params):
        raise RuntimeError("insert exploded")

    with patch.object(RequestLogMiddleware, "_write", boom):
        # Request completes normally despite the scheduled write raising.
        sent = await _run_middleware(monkeypatch)
        assert any(m["type"] == "http.response.start" and m["status"] == 200 for m in sent)
        await _drain_pending_writes()

    # No lingering task references and no exception surfaced.
    assert len(_pending_writes) == 0


async def test_write_runs_and_reference_discarded(monkeypatch):
    """The scheduled write actually runs; its task reference is discarded on done."""
    calls = []

    async def record_write(_self, params):
        calls.append(params)

    with patch.object(RequestLogMiddleware, "_write", record_write):
        await _run_middleware(monkeypatch)
        await _drain_pending_writes()

    assert len(calls) == 1  # write executed exactly once
    assert len(_pending_writes) == 0  # reference set cleaned up


# ---------------------------------------------------------------------------
# Unit — shutdown drain (#286, no DB)
# ---------------------------------------------------------------------------


async def test_drain_awaits_in_flight_writes(monkeypatch):
    """``drain_pending_writes`` awaits a scheduled write to completion.

    Restores the pre-#262 durable-on-return contract for graceful shutdown:
    the row write finishes before the drain returns.
    """
    started = asyncio.Event()
    completed = []

    async def slow_write(_self, _params):
        started.set()
        await asyncio.sleep(0.05)
        completed.append(True)

    with patch.object(RequestLogMiddleware, "_write", slow_write):
        await _run_middleware(monkeypatch)
        await asyncio.wait_for(started.wait(), timeout=1)
        assert not completed  # not yet done when drain begins
        await drain_pending_writes()

    assert completed == [True]  # write finished during the drain
    assert len(_pending_writes) == 0


async def test_drain_is_bounded_and_swallows_timeout(monkeypatch):
    """A stalled write must not hang shutdown; the drain returns within its bound."""
    release = asyncio.Event()

    async def stalled_write(_self, _params):
        await release.wait()  # never released during the drain

    with patch.object(RequestLogMiddleware, "_write", stalled_write):
        await _run_middleware(monkeypatch)
        # Bounded: returns (no raise) even though the write never completes.
        await asyncio.wait_for(drain_pending_writes(timeout=0.1), timeout=1)
        # Cleanup: release the stalled task so it doesn't leak into other tests.
        release.set()
        await _drain_pending_writes()

    assert len(_pending_writes) == 0


async def test_drain_noop_when_nothing_pending():
    """Draining with an empty pending set returns immediately without error."""
    assert len(_pending_writes) == 0
    await drain_pending_writes()


async def test_drain_timeout_logs_accurate_lost_count(caplog):
    """The timeout warning reports how many writes were actually lost, not the
    total scheduled — a completed write in the same batch must not be counted."""
    release = asyncio.Event()
    calls = {"n": 0}

    async def mixed_write(_self, _params):
        calls["n"] += 1
        if calls["n"] == 1:
            await release.wait()  # first write stalls past the drain timeout
        # second write returns immediately (completes within the window)

    async def _noop_app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"{}"})

    mw = RequestLogMiddleware(_noop_app)
    with patch.object(RequestLogMiddleware, "_write", mixed_write):
        mw._schedule_write(("stalls",))  # scheduled first → stalls
        mw._schedule_write(("completes",))  # scheduled second → completes
        with caplog.at_level(logging.WARNING):
            await drain_pending_writes(timeout=0.1)
        # Exactly one write was lost; the other completed. Naive len() would say 2.
        assert "1 write(s) may be lost" in caplog.text
        # Cleanup: release the stalled task so it can't leak into other tests.
        release.set()
        await _drain_pending_writes()

    assert len(_pending_writes) == 0


# ---------------------------------------------------------------------------
# Unit — in-flight cap / backpressure shedding (#290, no DB)
# ---------------------------------------------------------------------------


@pytest.fixture
def reset_shed(monkeypatch):
    """Reset the module-global shed accounting so each test starts clean.

    ``_report_shedding`` mutates these via ``global`` (untracked by monkeypatch),
    so a prior test's residual could leak in; pin all three up front.
    """
    monkeypatch.setattr(mw, "_shed_count", 0)
    monkeypatch.setattr(mw, "_shed_reported", 0)
    monkeypatch.setattr(mw, "_shed_last_warn_s", None)


async def test_writes_up_to_cap_not_shed(reset_shed, monkeypatch, caplog):
    """At or under the cap, every write is scheduled — nothing is shed or warned."""
    monkeypatch.setattr(mw, "_MAX_PENDING_WRITES", 3)
    release = asyncio.Event()

    async def blocked_write(_self, _params):
        await release.wait()

    inst = RequestLogMiddleware(None)
    with patch.object(RequestLogMiddleware, "_write", blocked_write):
        with caplog.at_level(logging.WARNING):
            for _ in range(3):
                inst._schedule_write(("p",))
        assert len(_pending_writes) == 3  # all scheduled
        assert mw._shed_count == 0  # none shed
        assert "shed" not in caplog.text.lower()  # steady state is silent
        release.set()
        await _drain_pending_writes()

    assert len(_pending_writes) == 0


async def test_pending_writes_bounded_by_cap(reset_shed, monkeypatch):
    """A burst past the cap sheds incoming writes (drop-newest) instead of
    piling unbounded tasks onto ``pool.acquire()``; the in-flight set never
    exceeds the cap and the overflow is counted."""
    monkeypatch.setattr(mw, "_MAX_PENDING_WRITES", 3)
    release = asyncio.Event()

    async def blocked_write(_self, _params):
        await release.wait()  # keep every scheduled write in-flight during the burst

    inst = RequestLogMiddleware(None)
    with patch.object(RequestLogMiddleware, "_write", blocked_write):
        for _ in range(10):
            inst._schedule_write(("p",))
        assert len(_pending_writes) == 3  # capped — never exceeds the soft cap
        assert mw._shed_count == 7  # 10 scheduled − 3 admitted
        release.set()
        await _drain_pending_writes()

    assert len(_pending_writes) == 0


async def test_shed_writes_counted_and_warned(reset_shed, monkeypatch, caplog):
    """A shed write is never silent: it increments the cumulative count and the
    first shed emits a warning carrying that running total."""
    monkeypatch.setattr(mw, "_MAX_PENDING_WRITES", 1)
    release = asyncio.Event()

    async def blocked_write(_self, _params):
        await release.wait()

    inst = RequestLogMiddleware(None)
    with patch.object(RequestLogMiddleware, "_write", blocked_write):
        with caplog.at_level(logging.WARNING):
            inst._schedule_write(("keep",))  # fills the cap
            inst._schedule_write(("shed",))  # over cap → shed + warn
        assert mw._shed_count == 1
        assert "1 write(s) shed" in caplog.text
        release.set()
        await _drain_pending_writes()

    assert len(_pending_writes) == 0


async def test_shed_warning_rate_limited_by_interval(reset_shed, monkeypatch, caplog):
    """A sustained overflow must not emit one warning per shed — warnings are
    rate-limited to once per ``_SHED_WARN_INTERVAL_S`` while the count keeps
    climbing accurately."""
    monkeypatch.setattr(mw, "_MAX_PENDING_WRITES", 0)  # everything sheds
    clock = {"t": 0.0}
    monkeypatch.setattr(mw.time, "monotonic", lambda: clock["t"])

    inst = RequestLogMiddleware(None)
    with caplog.at_level(logging.WARNING):
        for _ in range(5):
            inst._schedule_write(("shed",))  # #1 warns (onset); #2–5 within interval, gated
        clock["t"] = mw._SHED_WARN_INTERVAL_S  # interval elapses
        for _ in range(5):
            inst._schedule_write(("shed",))  # first past interval warns; rest gated

    warns = [r for r in caplog.records if "shed" in r.getMessage().lower()]
    assert mw._shed_count == 10  # every shed counted
    assert len(warns) == 2  # one per interval window, not per shed
    assert len(_pending_writes) == 0  # nothing was ever scheduled


async def test_shed_summary_flushed_on_burst_end(reset_shed, monkeypatch, caplog):
    """When a burst subsides, the remainder shed after the onset warning is
    flushed on the first post-interval admit — no burst stays hidden."""
    monkeypatch.setattr(mw, "_MAX_PENDING_WRITES", 0)  # burst: everything sheds
    clock = {"t": 0.0}
    monkeypatch.setattr(mw.time, "monotonic", lambda: clock["t"])

    async def noop_write(_self, _params):
        return

    inst = RequestLogMiddleware(None)
    with patch.object(RequestLogMiddleware, "_write", noop_write):
        with caplog.at_level(logging.WARNING):
            for _ in range(4):
                inst._schedule_write(("shed",))  # #1 warns (onset); #2–4 gated within interval
            # Burst ends: cap restored, interval elapses, next admit flushes the tail.
            monkeypatch.setattr(mw, "_MAX_PENDING_WRITES", 10)
            clock["t"] = mw._SHED_WARN_INTERVAL_S
            inst._schedule_write(("recover",))  # admit → trailing-edge summary
            await _drain_pending_writes()

    warns = [r for r in caplog.records if "shed" in r.getMessage().lower()]
    assert mw._shed_count == 4
    assert len(warns) == 2  # onset warn (1) + trailing flush of the remaining 3
    assert "3 write(s) shed since last report, 4 since startup" in caplog.text
    assert len(_pending_writes) == 0


# ---------------------------------------------------------------------------
# Integration — capture end-to-end
# ---------------------------------------------------------------------------

pytestmark_integration = pytest.mark.integration


# The request-log middleware writes its row on a background task via the *global*
# pool (a deliberately separate, committed connection — never the request-scoped
# one). That connection can't see rows created in the rollback client's
# uncommitted transaction, so the api_key would FK-fail and no row would be
# written. Shadow db/client with the committing (autocommit) variants so the
# api_key is committed and visible to the middleware's connection (#288).
@pytest_asyncio.fixture(loop_scope="session")
async def db(committing_db):
    return committing_db


@pytest_asyncio.fixture(loop_scope="session")
async def client(committing_client):
    return committing_client


@pytest_asyncio.fixture(loop_scope="session")
async def plain_key(db):
    """A valid API key with no scopes (enough for require_api_key routes)."""
    uid = generate_id()
    kid = generate_id()
    raw = "pm_" + os.urandom(16).hex()
    key_hash = hashlib.sha256(raw.encode()).hexdigest()
    await db.execute("INSERT INTO app_users (id, email) VALUES ($1,$2)", uid, "arl_plain@test.com")
    await db.execute(
        "INSERT INTO api_keys (id, user_id, label, key_prefix, key_hash) VALUES ($1,$2,$3,$4,$5)",
        kid,
        uid,
        "ARL Plain Key",
        raw[:8],
        key_hash,
    )
    yield raw, kid
    # Committing fixture: drains in-flight middleware writes, then deletes the log
    # rows before the key (#819).
    await drop_committed_key(db, kid, uid)


@pytest_asyncio.fixture(loop_scope="session")
async def obs_key(db):
    """API key with observations:write scope (for the body-tee POST)."""
    scope_id = "observations:write"
    existing = await db.fetchrow("SELECT id FROM api_key_scope_types WHERE id=$1", scope_id)
    if not existing:
        await db.execute(
            "INSERT INTO api_key_scope_types (id, display_name, description) VALUES ($1,$2,$3)",
            scope_id,
            "Observations Write",
            "Create and update observations",
        )
    uid = generate_id()
    kid = generate_id()
    raw = "pm_" + os.urandom(16).hex()
    key_hash = hashlib.sha256(raw.encode()).hexdigest()
    await db.execute("INSERT INTO app_users (id, email) VALUES ($1,$2)", uid, "arl_obs@test.com")
    await db.execute(
        "INSERT INTO api_keys (id, user_id, label, key_prefix, key_hash) VALUES ($1,$2,$3,$4,$5)",
        kid,
        uid,
        "ARL Obs Key",
        raw[:8],
        key_hash,
    )
    await db.execute(
        "INSERT INTO api_key_scopes (api_key_id, scope_id) VALUES ($1,$2)", kid, scope_id
    )
    yield raw, kid
    # Committing fixture: drains in-flight middleware writes, then deletes the log
    # rows before the key; its scopes go with it (ON DELETE CASCADE) (#819).
    await drop_committed_key(db, kid, uid)


@pytest.mark.integration
async def test_valid_v1_get_logs_row(client, db, plain_key):
    raw, kid = plain_key
    resp = await client.get("/api/v1/", headers={"X-API-Key": raw})
    assert resp.status_code == 200
    row = await _poll_row(
        db, "SELECT * FROM api_request_log WHERE api_key_id=$1 ORDER BY id DESC LIMIT 1", kid
    )
    assert row is not None
    assert row["method"] == "GET"
    assert row["path"] == "/api/v1/"
    assert row["route_group"] == "other"
    assert row["status_code"] == 200
    assert row["latency_ms"] >= 0
    assert row["api_key_id"] == kid
    # Bodies are captured only for observations/changes; 'other' stores metadata only.
    assert row["request_body"] is None
    assert row["response_body"] is None


@pytest.mark.integration
async def test_non_v1_path_not_logged(client, db):
    before = await db.fetchval("SELECT COUNT(*) FROM api_request_log WHERE path LIKE '/admin%'")
    await client.get("/admin/")  # 307 redirect (no exe.dev headers) — must not be logged
    after = await db.fetchval("SELECT COUNT(*) FROM api_request_log WHERE path LIKE '/admin%'")
    assert after == before


@pytest.mark.integration
async def test_invalid_key_logs_null_key_row(client, db):
    # Tag the request so the poll finds only its own row (#813): earlier tests
    # (e.g. test_auth.py) commit identical 401 rows, some still in flight, which
    # would satisfy an untagged poll even if this request logged nothing.
    agent = f"test-invalid-key-{generate_id()}"
    resp = await client.get(
        "/api/v1/", headers={"X-API-Key": "pm_definitely_invalid", "User-Agent": agent}
    )
    assert resp.status_code == 401
    row = await _poll_row(
        db,
        "SELECT * FROM api_request_log WHERE user_agent=$1 ORDER BY id DESC LIMIT 1",
        agent,
    )
    assert row is not None
    assert (row["path"], row["status_code"]) == ("/api/v1/", 401)
    assert row["api_key_id"] is None
    assert row["route_group"] == "other"


@pytest.mark.integration
async def test_body_tee_preserves_downstream_and_captures_body(client, db, obs_key):
    """POSTing a body: downstream must still parse it (normal response) and we capture it."""
    raw, kid = obs_key
    payload = {"identifier_type": "definitely_unknown_type", "identifier_value": "x123"}
    resp = await client.post(
        "/api/v1/people/observations", json=payload, headers={"X-API-Key": raw}
    )
    # Downstream read the JSON body and produced a normal ObservationResponse.
    assert resp.status_code == 200
    assert "disposition" in resp.json()
    row = await _poll_row(
        db,
        "SELECT * FROM api_request_log WHERE api_key_id=$1 AND route_group='observations'"
        " ORDER BY id DESC LIMIT 1",
        kid,
    )
    assert row is not None
    assert row["method"] == "POST"
    assert json.loads(row["request_body"]) == payload
    assert row["response_body"] is not None


@pytest_asyncio.fixture(loop_scope="session")
async def email_lookup_key(db):
    """API key with email_lookup:read (#875), committed so the capture can see it."""
    uid = generate_id()
    kid = generate_id()
    raw = "pm_" + os.urandom(16).hex()
    await db.execute("INSERT INTO app_users (id, email) VALUES ($1,$2)", uid, "arl_email@test.com")
    await db.execute(
        "INSERT INTO api_keys (id, user_id, label, key_prefix, key_hash) VALUES ($1,$2,$3,$4,$5)",
        kid,
        uid,
        "ARL Email Lookup Key",
        raw[:8],
        hashlib.sha256(raw.encode()).hexdigest(),
    )
    await db.execute(
        "INSERT INTO api_key_scopes (api_key_id, scope_id) VALUES ($1,'email_lookup:read')", kid
    )
    yield raw, kid
    await drop_committed_key(db, kid, uid)


@pytest.mark.integration
async def test_email_lookup_logs_no_body_and_no_address(client, db, email_lookup_key):
    """#875: the lookup's address rides in the body, and the log keeps no body
    outside the observations group, so no copy of the address lands here."""
    raw, kid = email_lookup_key
    resp = await client.post(
        "/api/v1/people/lookup-by-email",
        json={"email": "arl-875@example.org"},
        headers={"X-API-Key": raw},
    )
    assert resp.status_code == 200, resp.text
    row = await _poll_row(
        db, "SELECT * FROM api_request_log WHERE api_key_id=$1 ORDER BY id DESC LIMIT 1", kid
    )
    assert row is not None
    assert row["path"] == "/api/v1/people/lookup-by-email"
    assert row["request_body"] is None
    assert row["response_body"] is None
    assert "arl-875" not in str(dict(row))


# ---------------------------------------------------------------------------
# Step 4 — domain enrichment (unit, no DB)
# ---------------------------------------------------------------------------


def test_enrich_observation_success():
    out = _enrich(
        "observations",
        {"disposition": "new", "entity_id": "01ENTITY", "entity_type": "person", "reason": None},
    )
    assert out["disposition"] == "new"
    assert out["result_entity_id"] == "01ENTITY"
    assert out["entity_type"] == "person"
    assert out["reason"] is None
    assert out["item_count"] is None
    assert out["is_empty"] is False


def test_enrich_observation_rejected():
    out = _enrich(
        "observations",
        {"disposition": "rejected", "entity_id": None, "entity_type": None, "reason": "bad_type"},
    )
    assert out["disposition"] == "rejected"
    assert out["result_entity_id"] is None
    assert out["entity_type"] is None
    assert out["reason"] == "bad_type"


def test_enrich_other_and_nondict_noop():
    assert _enrich("other", {"disposition": "new"})["disposition"] is None
    assert _enrich("observations", None)["disposition"] is None
    assert _enrich("changes", "not-a-dict")["item_count"] is None


# ---------------------------------------------------------------------------
# Step 4 — domain enrichment (integration)
# ---------------------------------------------------------------------------


@pytest.mark.integration
async def test_observation_new_enriched(client, db, obs_key, committed_entities):
    raw, kid = obs_key
    payload = {"identifier_type": "person_wa_pdc", "identifier_value": "arl_" + os.urandom(6).hex()}
    resp = await client.post(
        "/api/v1/people/observations", json=payload, headers={"X-API-Key": raw}
    )
    assert resp.status_code == 200
    body = resp.json()
    committed_entities.append(("person", body["entity_id"]))
    assert body["disposition"] == "new"
    row = await _poll_row(
        db,
        "SELECT * FROM api_request_log WHERE api_key_id=$1 AND route_group='observations'"
        " ORDER BY id DESC LIMIT 1",
        kid,
    )
    assert row["disposition"] == "new"
    assert row["entity_type"] == "person"
    assert row["result_entity_id"] == body["entity_id"]
    assert row["reason"] is None


@pytest.mark.integration
async def test_observation_rejected_enriched(client, db, obs_key):
    raw, kid = obs_key
    payload = {"identifier_type": "zzz_nonexistent_xyz", "identifier_value": "v"}
    resp = await client.post(
        "/api/v1/people/observations", json=payload, headers={"X-API-Key": raw}
    )
    assert resp.status_code == 200
    assert resp.json()["disposition"] == "rejected"
    row = await _poll_row(
        db,
        "SELECT * FROM api_request_log WHERE api_key_id=$1 AND route_group='observations'"
        " ORDER BY id DESC LIMIT 1",
        kid,
    )
    assert row["disposition"] == "rejected"
    assert row["result_entity_id"] is None
    assert row["reason"] is not None


# ---------------------------------------------------------------------------
# #663 — text Postgres cannot store still logs a row, escaped
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [b'{"a": "x\\u0000y"}', b'{"a": ["\\ud800"]}', b'{"k\\u0000": 1}'])
def test_jsonb_param_escapes_unstorable_text(raw):
    stored = mw._body_to_jsonb_param(raw)
    assert find_unstorable(json.loads(stored)) is None
    assert "\\\\u" in stored  # kept, as a literal escape


def test_jsonb_param_raw_surrogate_bytes_are_replaced():
    # The capture decodes with errors="replace": raw ED A0 80 never survives as a surrogate.
    stored = mw._body_to_jsonb_param(b'{"a": "\xed\xa0\x80"}')
    assert json.loads(stored) == {"a": "\ufffd\ufffd\ufffd"}


def test_jsonb_param_keeps_clean_json_verbatim():
    assert mw._body_to_jsonb_param(b'{"a": "\\\\u0000", "b": 1}') == '{"a": "\\\\u0000", "b": 1}'


def test_jsonb_param_escapes_unparsed_nul():
    stored = mw._body_to_jsonb_param(b"not json \x00")
    assert json.loads(stored) == {"_unparsed": "not json \\u0000"}


def test_build_params_escapes_the_path():
    scope = {"path": "/api/v1/orgs/x\x00y", "method": "GET", "headers": []}
    params = RequestLogMiddleware(None)._build_params(scope, "other", False, [], 422, [], 1)
    assert params[2] == "/api/v1/orgs/x\\u0000y"


@pytest.mark.integration
async def test_unstorable_path_still_logs_a_row(client, db):
    tag = generate_id()
    resp = await client.get(f"/api/v1/orgs/{tag}%00")
    assert resp.status_code == 422
    row = await _poll_row(
        db, "SELECT * FROM api_request_log WHERE path=$1", f"/api/v1/orgs/{tag}\\u0000"
    )
    assert row is not None
    assert row["status_code"] == 422
    await db.execute("DELETE FROM api_request_log WHERE id=$1", row["id"])


@pytest.mark.integration
async def test_unstorable_observation_body_still_logs_both_bodies(client, db, obs_key):
    raw, _ = obs_key
    tag = generate_id()
    resp = await client.post(
        "/api/v1/people/observations",
        content=json.dumps({"identifier_type": "person_wa_pdc", "identifier_value": tag + "\x00"}),
        headers={"X-API-Key": raw, "content-type": "application/json"},
    )
    assert resp.status_code == 422
    # The rule runs before auth, so the row carries no key: find it by its body.
    row = await _poll_row(
        db,
        "SELECT * FROM api_request_log WHERE request_body->>'identifier_value' = $1",
        tag + "\\u0000",
    )
    assert row is not None
    assert json.loads(row["response_body"])["detail"][0]["input"] == tag + "\\u0000"
    await db.execute("DELETE FROM api_request_log WHERE id=$1", row["id"])


def test_jsonb_param_skips_the_walk_for_a_clean_body(monkeypatch):
    # The byte pre-screen guarantees storable text; only a candidate is walked.
    def _no_walk(_obj):
        raise AssertionError("walked a body the pre-screen cleared")

    monkeypatch.setattr(mw, "find_unstorable", _no_walk)
    assert mw._body_to_jsonb_param(b'{"a": [1, 2], "b": "ok"}') == '{"a": [1, 2], "b": "ok"}'


# ---------------------------------------------------------------------------
# #674 — a body nested too deep to walk still logs a row, unparsed
# ---------------------------------------------------------------------------


def _deep(depth: int, leaf: bytes) -> bytes:
    return b"[" * depth + leaf + b"]" * depth


@pytest.mark.parametrize("leaf", [b'"ok"', b'"x\\u0000y"'])
@pytest.mark.parametrize("depth", [MAX_JSON_DEPTH + 1, 972, 5000, 10_000])
def test_jsonb_param_stores_a_too_deep_body_unparsed(depth, leaf):
    # 5000 with a NUL leaf recursed past the limit in find_unstorable; 10000 in
    # json.loads itself, whose RecursionError is not a ValueError. Either lost the row.
    raw = _deep(depth, leaf)
    stored = json.loads(mw._body_to_jsonb_param(raw))
    assert list(stored) == ["_unparsed"]
    assert find_unstorable(stored) is None
    assert stored["_unparsed"].startswith("[" * depth)


def test_jsonb_param_keeps_a_body_at_the_bound_verbatim():
    raw = _deep(MAX_JSON_DEPTH, b'"ok"')
    assert mw._body_to_jsonb_param(raw) == raw.decode()


@pytest.mark.integration
async def test_too_deep_observation_body_still_logs_a_row(client, db, obs_key):
    raw, _ = obs_key
    tag = generate_id()
    body = b'{"identifier_value": "' + tag.encode() + b'", "x": ' + _deep(5000, b'"\\u0000"') + b"}"
    resp = await client.post(
        "/api/v1/people/observations",
        content=body,
        headers={"X-API-Key": raw, "content-type": "application/json"},
    )
    assert resp.status_code == 422
    assert resp.json()["detail"][0]["type"] == "json_too_deep"
    row = await _poll_row(
        db,
        "SELECT * FROM api_request_log WHERE request_body->>'_unparsed' LIKE $1",
        f'%"{tag}"%',
    )
    assert row is not None
    assert row["status_code"] == 422
    await db.execute("DELETE FROM api_request_log WHERE id=$1", row["id"])


def test_jsonb_param_builds_the_unparsed_form_only_when_needed(monkeypatch):
    # The common case is a clean, shallow body: no extra pass over it (CR 2).
    def _no_escape(_text):
        raise AssertionError("escaped a body that is stored verbatim")

    monkeypatch.setattr(mw, "escape_unstorable", _no_escape)
    assert mw._body_to_jsonb_param(b'{"a": [1, 2], "b": "ok"}') == '{"a": [1, 2], "b": "ok"}'
