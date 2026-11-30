"""A throttled write had no effect (#901): the 429 is decided before any handler runs.

``ratelimit.check`` runs in ``_resolve_api_key``, inside the auth dep, so a
``429`` means the request was never processed and re-sending it after
``Retry-After`` is safe. Clients rely on that (cli re-sends a 429'd observation),
so this sweep pins it on every public write route: with the limiter forced to
deny, each answers 429, its endpoint is never entered, and the only database
call made is the key lookup.

Pure unit — ``get_db`` yields a recording mock, so it runs without a test DB.
It fails if the limiter moves into a handler, or behind a write through the
request's ``get_db`` connection: in the auth dep ahead of the limiter, or in a
dependency declared ahead of the auth dep. It does not see a side effect through
another channel (the global pool, an outbound HTTP call). The end-to-end case on
a real observation POST lives in ``test_ratelimit_deps.py``.
"""

import re
from unittest.mock import AsyncMock

import fastapi.routing
import pytest
from fastapi.testclient import TestClient

from src.api.deps import get_db
from src.api.main import app
from src.api.public import ratelimit
from src.api.routing import iter_api_routes

_KEY_ROW = {"id": "key_901", "user_id": "user_901"}
_DENIED = ratelimit.RateLimitDecision(allowed=False, limit=60, remaining=0, retry_after_s=7)
_READ_METHODS = {"GET", "HEAD", "OPTIONS"}


def _write_routes() -> list[tuple[str, str]]:
    """Every ``(method, concrete path)`` under ``/api/v1`` that isn't a GET.

    The read-semantic POSTs (#310) are included: they draw on the read bucket,
    but a 429 there is decided in the same place and must equally have no effect.
    """
    routes = []
    for ctx in iter_api_routes(app):
        if not ctx.path.startswith("/api/v1"):
            continue
        concrete = re.sub(r"\{[^}]+\}", "01KTEST901", ctx.path)
        routes.extend((method, concrete) for method in sorted(ctx.methods - _READ_METHODS))
    return routes


_WRITE_ROUTES = _write_routes()


@pytest.fixture
def recording_db():
    """A mock connection that finds the key and records every other call."""
    db = AsyncMock()
    db.fetchrow.return_value = _KEY_ROW

    async def _override():
        yield db

    app.dependency_overrides[get_db] = _override
    try:
        yield db
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def entered(monkeypatch) -> list:
    """Record each endpoint FastAPI enters, by spying on its one call site."""
    calls: list = []
    real = fastapi.routing.run_endpoint_function

    async def _spy(*, dependant, values, is_coroutine):
        calls.append(dependant.call)
        return await real(dependant=dependant, values=values, is_coroutine=is_coroutine)

    monkeypatch.setattr(fastapi.routing, "run_endpoint_function", _spy)
    return calls


@pytest.fixture
def deny_all(monkeypatch):
    """Force every limiter decision to deny."""
    monkeypatch.setattr(ratelimit, "check", lambda *a, **kw: _DENIED)


def test_sweep_finds_the_write_routes():
    """Guards the sweep: it would pass vacuously over an empty route list."""
    assert {m for m, _ in _WRITE_ROUTES} >= {"POST", "PATCH", "DELETE"}
    assert ("POST", "/api/v1/people/observations") in _WRITE_ROUTES
    assert ("POST", "/api/v1/assignments/observations") in _WRITE_ROUTES
    # A path parameter is filled in, so the request reaches the route.
    assert ("POST", "/api/v1/orgs/01KTEST901/events/observations") in _WRITE_ROUTES


def test_spy_sees_an_endpoint_run(recording_db, entered):
    """Guards the spy: an admitted request does enter its endpoint."""
    client = TestClient(app, raise_server_exceptions=False)
    client.get("/api/v1/", headers={"X-API-Key": "pm_x"})
    assert entered, "spy never fired: the sweep below would pass vacuously"


@pytest.mark.parametrize(("method", "path"), _WRITE_ROUTES)
def test_throttled_write_never_reaches_its_handler(method, path, recording_db, entered, deny_all):
    """Each write route answers a denied request with 429 and does nothing else.

    The body is ``{}``, so most routes would 422 if the auth dep let the request
    through: the status assertion is what catches a limiter moved out of the dep
    there, and the spy catches it on a route whose request validates.
    """
    client = TestClient(app, raise_server_exceptions=False)
    r = client.request(method, path, json={}, headers={"X-API-Key": "pm_x"})

    assert r.status_code == 429, r.text
    assert r.headers["retry-after"] == "7"
    assert entered == [], f"{method} {path}: endpoint ran on a 429"
    # The key lookup is the only statement: nothing was written.
    assert [c[0] for c in recording_db.method_calls] == ["fetchrow"], recording_db.method_calls
