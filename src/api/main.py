"""FastAPI application entry point."""

import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.staticfiles import StaticFiles

import src.core.db as db
from src.api.admin.assets import (
    inject_array_cap_into_admin_templates,
    inject_asset_version_into_admin_templates,
    inject_is_htmx_into_admin_templates,
    inject_non_decomposable_types_into_admin_templates,
    inject_rel_category_label_into_admin_templates,
)
from src.api.admin.router import admin_router
from src.api.health import APP_VERSION, health_router
from src.api.openapi import install_public_openapi
from src.api.public import ratelimit
from src.api.public.middleware import RequestLogMiddleware, drain_pending_writes
from src.api.public.router import router as public_router
from src.api.routing import iter_api_routes
from src.api.validation import install_validation_handlers, reject_unstorable_text
from src.core.classification_drainer import Drainer
from src.core.embedding_registry import EmbeddingRegistry
from src.core.logging import configure_logging

configure_logging()
inject_asset_version_into_admin_templates()
inject_array_cap_into_admin_templates()
inject_non_decomposable_types_into_admin_templates()
inject_rel_category_label_into_admin_templates()
inject_is_htmx_into_admin_templates()


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Create and close the asyncpg pool, and run this worker's classification drainer.

    The drainer (#877) suggests org kinds in the background; it is stopped
    before the pool closes. ``CLASSIFICATION_DRAINER=off`` leaves it out (the
    test suite sets it).
    """
    dsn = os.environ.get("DATABASE_URL")
    drainer: Drainer | None = None
    if dsn:
        pool = await db.create_pool(dsn)
        async with pool.acquire() as conn:
            app.state.embedding_registry = await EmbeddingRegistry.load(conn)
        if os.environ.get("CLASSIFICATION_DRAINER", "").strip().lower() != "off":
            drainer = Drainer(pool)
            drainer.start()
    else:
        app.state.embedding_registry = EmbeddingRegistry({})
    yield
    if drainer is not None:
        await drainer.stop()
    # Flush in-flight fire-and-forget api_request_log writes before the pool
    # closes (#286) — they acquire pool connections, so drain must precede close.
    await drain_pending_writes()
    await db.close_pool()


# Version derived from package metadata (#343) — never hardcode a third copy;
# check-version-sync guards the declared sites (pyproject.toml, package.json,
# clients/python/pyproject.toml), never a copy in code.
# Text Postgres cannot store is rejected ahead of every route's own dependencies
# (#663): one app-wide rule, so a new route is covered without opting in.
app = FastAPI(
    title="power-map",
    version=APP_VERSION,
    lifespan=lifespan,
    dependencies=[Depends(reject_unstorable_text)],
)
# /openapi.json is the contract clients/python is generated from (#618).
install_public_openapi(app)
# The 422 body, made renderable (#299/#663), and the unstorable-text backstop.
install_validation_handlers(app)

# Capture public API request/response telemetry (#260). Early-returns for any
# non-/api/v1 path, so admin/static traffic is untouched.
app.add_middleware(RequestLogMiddleware)

app.include_router(health_router)
# The admin dashboard is served but unpublished (#618): /openapi.json is the
# public contract a generated client is built from, so it lists /api/v1/* and
# /health only.
app.include_router(admin_router, include_in_schema=False)
app.include_router(public_router)

# Install the read-semantic POST path set for the rate limiter (#310): derived
# from route declarations, so classification can never drift from the routes.
ratelimit.set_post_read_paths(
    route.path
    for route in iter_api_routes(app)
    if "POST" in route.methods
    and (route.openapi_extra or {}).get(ratelimit.BUCKET_EXTRA_KEY) == "read"
)

app.mount("/static/admin", StaticFiles(directory="src/static/admin"), name="admin-static")
app.mount("/static/images", StaticFiles(directory="src/static/images"), name="static-images")
