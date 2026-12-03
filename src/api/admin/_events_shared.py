"""Shared factory for entity events CRUD routers (people and organizations)."""

import re
from collections.abc import Callable

import asyncpg
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import escape

from src.api.admin._citations_shared import citation_count_lateral
from src.api.admin.deps import (
    AdminUser,
    flash_trigger,
    get_admin_user,
    get_db,
    is_htmx,
    provision_app_user,
    retarget_form_row,
    with_flash,
)
from src.api.admin.entity_lookup import ENTITY_TYPES, entity_exists, resolve_entity_label
from src.api.admin.overlay_slots import (
    LINK_LOCKED_MSG,
    flash_key,
    overlay_refresh,
    pinned_note,
    tracked,
)
from src.core.ancillary_migrate import delete_citations
from src.core.dataset_ownership import anchored_orgs, dataset_owned_link, owned_link
from src.core.db import generate_id, linked_entity_vanished
from src.core.types import EVENT_PLACE_PRECISIONS

templates = Jinja2Templates(directory="src/templates")

_MONTH_NAMES = [
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]
_MONTH_MAX_DAYS = [0, 31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]


def _is_leap_year(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def _validate_date_time(
    year: int | None,
    month: int | None,
    day: int | None,
    hour: int | None,
    minute: int | None,
    second: int | None,
) -> str | None:
    """Return an error string if any field is out of range or the date is calendar-invalid."""
    if year is not None and not (-9999 <= year <= 9999):
        return "Year must be between -9999 and 9999."
    if month is not None and not (1 <= month <= 12):
        return "Month must be between 1 and 12."
    if day is not None and not (1 <= day <= 31):
        return "Day must be between 1 and 31."
    if hour is not None and not (0 <= hour <= 23):
        return "Hour must be between 0 and 23."
    if minute is not None and not (0 <= minute <= 59):
        return "Minute must be between 0 and 59."
    if second is not None and not (0 <= second <= 59):
        return "Second must be between 0 and 59."

    # Hierarchical presence checks (mirrors DB constraints). A month may stand
    # without a year (#947); a type's own requires_year is checked by the route.
    if day is not None and month is None:
        return "A month is required when a day is provided."
    if hour is not None and day is None:
        return "A date is required when a time is provided."
    if minute is not None and hour is None:
        return "Hour is required when minute is provided."
    if second is not None and minute is None:
        return "Minute is required when second is provided."

    # Calendar accuracy. With no year, February allows 29: a leap-day birthday
    # with an unknown year is a real date (#947).
    if month is not None and day is not None:
        max_day = _MONTH_MAX_DAYS[month]
        if month == 2 and (year is None or _is_leap_year(year)):
            max_day = 29
        if day > max_day:
            when = _MONTH_NAMES[month] if year is None else f"{_MONTH_NAMES[month]} {year}"
            return f"Day {day} does not exist in {when}."

    return None


_EVENT_FETCH_QUERY = f"""
SELECT ee.id, ee.entity_type, ee.entity_id, ee.event_year, ee.event_month, ee.event_day,
       ee.event_hour, ee.event_minute, ee.event_second,
       ee.event_place_text, ee.event_place_address_id,
       ee.linked_entity_type, ee.linked_entity_id,
       ee.notes, ee.visibility, ee.archived_at,
       cc_j.citation_count,
       eet.slug AS event_type_slug, eet.display_name AS event_type_name,
       pa.city AS place_city, pa.region AS place_region,
       pa.standardized AS place_standardized, pa.precision AS place_precision
FROM entity_events ee
JOIN entity_event_types eet ON eet.id = ee.event_type_id
LEFT JOIN addresses pa ON pa.id = ee.event_place_address_id
{citation_count_lateral("entity_event", "ee.id")}
WHERE ee.entity_id = $1 AND ee.entity_type = $2
ORDER BY ee.archived_at IS NOT NULL, ee.event_year DESC NULLS LAST,
         ee.event_month DESC NULLS LAST, ee.event_day DESC NULLS LAST, ee.created_at DESC
"""

_EVENT_SINGLE_QUERY = f"""
SELECT ee.*,
       cc_j.citation_count,
       eet.slug AS event_type_slug, eet.display_name AS event_type_name,
       eet.requires_year, eet.requires_linked_entity,
       pa.city AS place_city, pa.region AS place_region,
       pa.standardized AS place_standardized, pa.precision AS place_precision
FROM entity_events ee
JOIN entity_event_types eet ON eet.id = ee.event_type_id
LEFT JOIN addresses pa ON pa.id = ee.event_place_address_id
{citation_count_lateral("entity_event", "ee.id")}
WHERE ee.id = $1 AND ee.entity_id = $2 AND ee.entity_type = $3
"""

_EVENT_TYPE_QUERY = (
    "SELECT slug, applies_to, requires_year, requires_linked_entity"
    " FROM entity_event_types WHERE id=$1"
)

_ENTITY_NOUN = {"person": "a person", "organization": "an organization"}

_EVENT_TYPES_QUERY = """
SELECT id, slug, display_name, requires_year, requires_linked_entity
FROM entity_event_types
WHERE applies_to = $1 OR applies_to = 'both'
ORDER BY display_name
"""


async def _validate_event_place_address(
    conn: asyncpg.Connection, raw_id: str
) -> tuple[str | None, str | None]:
    """Validate an address ID for use as event_place_address_id.

    Returns (address_id, None) on success, (None, error_string) on failure.
    Returns (None, None) when raw_id is blank (address linkage is optional).
    """
    aid = raw_id.strip()
    if not aid:
        return None, None
    row = await conn.fetchrow("SELECT id, precision FROM addresses WHERE id=$1", aid)
    if not row:
        return None, "Address not found."
    # NULL precision = pre-geocoding / historical record — allowed intentionally.
    # Only a known low-precision value (country, region) is rejected.
    if row["precision"] is not None and row["precision"] not in EVENT_PLACE_PRECISIONS:
        return None, (
            f"Address precision '{row['precision']}' is too low — "
            "city, postal, or street precision required."
        )
    return aid, None


async def fetch_entity_events(entity_id: str, entity_type: str, db: asyncpg.Connection) -> list:
    """Fetch all events for an entity, sorted for display.

    Exposed at module level so detail routes can include events in context. Each
    row carries ``dataset_owned`` (#592): a link a dataset owns renders read-only.
    """
    return await _with_ownership(db, await db.fetch(_EVENT_FETCH_QUERY, entity_id, entity_type))


async def _with_ownership(db: asyncpg.Connection, rows) -> list[dict]:
    """Rows as dicts, each flagged ``dataset_owned`` — one anchor read for the lot."""
    ids = {r["entity_id"] for r in rows} | {r["linked_entity_id"] for r in rows}
    anchored = (
        await anchored_orgs(db, sorted(i for i in ids if i))
        if any(r["entity_type"] == "organization" for r in rows)
        else set()
    )
    return [
        {
            **dict(r),
            "dataset_owned": owned_link(
                r["entity_type"],
                r["entity_id"],
                r["event_type_slug"],
                r["linked_entity_type"],
                r["linked_entity_id"],
                anchored,
            ),
        }
        for r in rows
    ]


_DATE_PARTS = (
    "event_year",
    "event_month",
    "event_day",
    "event_hour",
    "event_minute",
    "event_second",
)
_DATE_LABELS = ("Year", "Month", "Day", "Hour", "Minute", "Second")
# What a date part may be: ASCII digits and an optional minus. Not int()'s
# grammar, which also takes "1_000", "+5" and non-ASCII digits (#952 CR 2).
_WHOLE_NUMBER = re.compile(r"-?[0-9]+")


def _parse_date_parts(*raw: str) -> tuple[tuple[int | str | None, ...], str | None]:
    """The six date parts as submitted: each an int, or None when blank (#952).

    Text that won't parse is an error naming its field, never a blank: a number
    input passes ``1e3`` (it is 1000, so step=1 holds), and a dropped year would
    save a yearless event. Such a part comes back as the text typed, so the form
    can show it again; on no error every part is an int or None.
    """
    parts: list[int | str | None] = []
    error = None
    for label, text in zip(_DATE_LABELS, raw, strict=True):
        stripped = text.strip()
        if not stripped:
            parts.append(None)
            continue
        try:
            if not _WHOLE_NUMBER.fullmatch(stripped):
                raise ValueError(stripped)
            # int() still raises past its digit limit; that too is an error.
            parts.append(int(stripped))
        except ValueError:
            parts.append(stripped)
            error = error or f"{label} must be a whole number written in digits."
    return tuple(parts), error


def _as_typed(base: dict | None, date_parts: tuple[int | str | None, ...], **fields: str) -> dict:
    """The event form's values as submitted, over the row an edit started from (#947).

    An error re-renders the form from this, so it keeps what was typed. Date parts
    are the parsed ints the template compares against, or the text typed when it
    won't parse (#952). A create has no base, so its ``id`` is None and the form
    stays a create form.
    """
    return {
        **(base or {"id": None}),
        **dict(zip(_DATE_PARTS, date_parts, strict=True)),
        **fields,
    }


async def _validate_linked_entity(
    db: asyncpg.Connection, linked_entity_type: str, linked_entity_id: str
) -> tuple[str | None, str | None, str | None]:
    """Validate a polymorphic linked-entity reference.

    Returns ``(linked_type, linked_id, None)`` on success — both None when no link
    is supplied — or ``(None, None, error_string)`` on failure. ``linked_entity_id``
    is a polymorphic FK with no DB constraint, so type and existence are checked
    here.
    """
    linked_id = linked_entity_id.strip() or None
    if linked_id is None:
        return None, None, None
    linked_type = linked_entity_type.strip() or None
    if linked_type not in ENTITY_TYPES:
        return None, None, "Linked entity type must be a person or organization."
    if not await entity_exists(db, linked_type, linked_id):
        return None, None, "Linked entity not found."
    return linked_type, linked_id, None


async def _linked_label(db: asyncpg.Connection, ev) -> str | None:
    """Resolve the display name for an event's linked entity, for form prefill."""
    if ev is None or not ev["linked_entity_id"]:
        return None
    return await resolve_entity_label(db, ev["linked_entity_type"], ev["linked_entity_id"])


def make_events_router(
    *,
    entity_type: str,
    entity_id_key: str,
    prefix: str,
    tags: list[str],
    entity_table: str,
    entity_not_found_msg: str,
    tmpl_form_row: str,
    tmpl_read_row: str,
    tmpl_rows: str,
    row_prefix: str,
    detail_url: Callable[[str], str],
) -> APIRouter:
    """Return a configured events APIRouter for the given entity type.

    Parameters
    ----------
    entity_type:
        DB value stored in entity_events.entity_type (e.g. ``'person'``).
    entity_id_key:
        Template context key for the entity id (e.g. ``'org_id'`` or ``'person_id'``).
    prefix:
        Router URL prefix — must contain ``{entity_id}`` as the path variable.
    tags:
        FastAPI tags list.
    entity_table:
        Table name used to verify the parent entity exists.
    entity_not_found_msg:
        Detail string for 404 when parent entity is missing.
    tmpl_form_row:
        Template path for the event form row partial.
    tmpl_read_row:
        Template path for the event read row partial.
    tmpl_rows:
        Template path for the full tbody partial — every write's HTMX answer (#683).
    row_prefix:
        The rows' DOM id prefix (``<row_prefix>-new`` / ``<row_prefix>-<id>``),
        where a form-row error is retargeted (#683).
    detail_url:
        Callable accepting the entity id and returning the detail redirect URL.
    """
    router = APIRouter(prefix=prefix, tags=tags)
    # The applies_to error names the entity type: an unnamed one fails here, at
    # build, not as a 500 on the first mismatched POST (#952 CR 4).
    entity_noun = _ENTITY_NOUN[entity_type]

    # ---- helpers ----------------------------------------------------------------

    async def _get_entity_or_404(entity_id: str, db):
        row = await db.fetchrow(f"SELECT id FROM {entity_table} WHERE id=$1", entity_id)
        if not row:
            raise HTTPException(status_code=404, detail=entity_not_found_msg)
        return row

    async def _get_event_or_404(event_id: str, entity_id: str, db):
        row = await db.fetchrow(
            _EVENT_SINGLE_QUERY,
            event_id,
            entity_id,
            entity_type,
        )
        if not row:
            raise HTTPException(status_code=404)
        return (await _with_ownership(db, [row]))[0]

    def _locked_fallback(entity_id: str) -> RedirectResponse:
        """#592: the non-HTMX refusal of a write to a link a dataset owns."""
        return RedirectResponse(with_flash(detail_url(entity_id), "locked"), status_code=303)

    async def _locked_rows(request, entity_id: str, db):
        """#592: the button doors' HTMX refusal — the table as it was, and why."""
        events = await fetch_entity_events(entity_id, entity_type, db)
        return templates.TemplateResponse(
            request,
            tmpl_rows,
            _ctx(entity_id, events=events),
            headers=flash_trigger("warning", LINK_LOCKED_MSG),
        )

    def _ctx(entity_id: str, **extra) -> dict:
        """Build template context with the correct entity-id key."""
        return {entity_id_key: entity_id, **extra}

    def _form_response(
        request,
        entity_id: str,
        ev,
        event_types,
        error: str | None = None,
        linked_label: str | None = None,
    ):
        """Return form template response, used for new-row and validation errors.

        The form posts into the tbody (#683), so an error re-render is
        retargeted onto its own row.
        """
        headers = None
        if error:
            headers = retarget_form_row(f"{row_prefix}-{(ev and ev['id']) or 'new'}")
        return templates.TemplateResponse(
            request,
            tmpl_form_row,
            _ctx(
                entity_id,
                ev=ev,
                event_types=event_types,
                form_error=error,
                linked_entity_label=linked_label,
            ),
            headers=headers,
        )

    async def _error_form(request, entity_id: str, db, typed: dict, error: str):
        """A failed save's HTMX answer: the form again, holding what was typed (#947)."""
        event_types = await db.fetch(_EVENT_TYPES_QUERY, entity_type)
        return _form_response(
            request,
            entity_id,
            typed,
            event_types,
            error=error,
            linked_label=await _linked_label(db, typed),
        )

    async def _rows_response(request, entity_id: str, db, headers: dict):
        """The whole events tbody (#683): every write's HTMX answer."""
        events = await fetch_entity_events(entity_id, entity_type, db)
        return templates.TemplateResponse(
            request, tmpl_rows, _ctx(entity_id, events=events), headers=headers
        )

    # ---- routes -----------------------------------------------------------------

    @router.get("/new-row/")
    async def event_new_row(
        entity_id: str,
        request: Request,
        user: AdminUser = Depends(get_admin_user),
        db=Depends(get_db),
    ):
        """Return empty event form row."""
        await _get_entity_or_404(entity_id, db)
        event_types = await db.fetch(_EVENT_TYPES_QUERY, entity_type)
        return _form_response(request, entity_id, None, event_types)

    @router.post("/")
    async def event_create(
        entity_id: str,
        request: Request,
        event_type_id: str = Form(...),
        event_year: str = Form(""),
        event_month: str = Form(""),
        event_day: str = Form(""),
        event_hour: str = Form(""),
        event_minute: str = Form(""),
        event_second: str = Form(""),
        event_place_text: str = Form(""),
        event_place_address_id: str = Form(""),
        linked_entity_type: str = Form(""),
        linked_entity_id: str = Form(""),
        notes: str = Form(""),
        visibility: str = Form("public"),
        user: AdminUser = Depends(provision_app_user),
        db=Depends(get_db),
    ):
        """Create a new event."""
        await _get_entity_or_404(entity_id, db)

        date_parts, parse_error = _parse_date_parts(
            event_year, event_month, event_day, event_hour, event_minute, event_second
        )
        typed = _as_typed(
            None,
            date_parts,
            event_type_id=event_type_id,
            visibility=visibility,
            event_place_text=event_place_text,
            event_place_address_id=event_place_address_id,
            linked_entity_type=linked_entity_type,
            linked_entity_id=linked_entity_id,
            notes=notes,
        )

        date_error = parse_error or _validate_date_time(*date_parts)
        if date_error:
            if not is_htmx(request):
                return RedirectResponse(
                    with_flash(detail_url(entity_id), "invalid"), status_code=303
                )
            return await _error_form(request, entity_id, db, typed, date_error)
        year_val, month_val, day_val, hour_val, minute_val, second_val = date_parts

        # Validate event type constraints
        etype_row = await db.fetchrow(_EVENT_TYPE_QUERY, event_type_id)
        if not etype_row:
            raise HTTPException(status_code=400, detail="Unknown event type")
        if etype_row["applies_to"] not in ("both", entity_type):
            # #952: the dropdown offers only types that apply; a hand-built POST
            # can name any. The public path's APPLIES_TO_MISMATCH.
            if not is_htmx(request):
                return RedirectResponse(
                    with_flash(detail_url(entity_id), "invalid"), status_code=303
                )
            return await _error_form(
                request,
                entity_id,
                db,
                typed,
                f"This event type does not apply to {entity_noun}.",
            )
        if etype_row["requires_year"] and year_val is None:
            if not is_htmx(request):
                return RedirectResponse(
                    with_flash(detail_url(entity_id), "invalid"), status_code=303
                )
            return await _error_form(
                request, entity_id, db, typed, "Year is required for this event type."
            )
        if etype_row["requires_linked_entity"] and not linked_entity_id.strip():
            if not is_htmx(request):
                return RedirectResponse(
                    with_flash(detail_url(entity_id), "invalid"), status_code=303
                )
            return await _error_form(
                request, entity_id, db, typed, "Linked entity is required for this event type."
            )

        linked_type, linked_id, linked_error = await _validate_linked_entity(
            db, linked_entity_type, linked_entity_id
        )
        if linked_error:
            if not is_htmx(request):
                return RedirectResponse(
                    with_flash(detail_url(entity_id), "invalid"), status_code=303
                )
            return await _error_form(request, entity_id, db, typed, linked_error)

        if await dataset_owned_link(
            db, entity_type, entity_id, etype_row["slug"], linked_type, linked_id
        ):
            if not is_htmx(request):
                return _locked_fallback(entity_id)
            return await _error_form(request, entity_id, db, typed, LINK_LOCKED_MSG)

        place_addr_id, addr_error = await _validate_event_place_address(db, event_place_address_id)
        if addr_error:
            if not is_htmx(request):
                return RedirectResponse(
                    with_flash(detail_url(entity_id), "invalid"), status_code=303
                )
            return await _error_form(request, entity_id, db, typed, addr_error)

        eid = generate_id()
        try:
            async with (
                db.transaction(),
                tracked(
                    db, entity_type, entity_id, user_id=user.id, fields=("dissolved_year",)
                ) as edit,
            ):
                await db.execute(
                    """INSERT INTO entity_events
                       (id, entity_type, entity_id, event_type_id,
                        event_year, event_month, event_day,
                        event_hour, event_minute, event_second,
                        event_place_text, event_place_address_id,
                        linked_entity_type, linked_entity_id,
                        notes, visibility)
                       VALUES ($1, $2, $3, $4, $5, $6, $7, $8,
                               $9, $10, $11, $12, $13, $14, $15, $16)""",
                    eid,
                    entity_type,
                    entity_id,
                    event_type_id,
                    year_val,
                    month_val,
                    day_val,
                    hour_val,
                    minute_val,
                    second_val,
                    event_place_text.strip() or None,
                    place_addr_id,
                    linked_type,
                    linked_id,
                    notes.strip() or None,
                    visibility,
                )
        except asyncpg.ForeignKeyViolationError as exc:
            # #608: the linked entity was deleted after the check above.
            if not linked_entity_vanished(exc):
                raise
            if not is_htmx(request):
                return RedirectResponse(
                    with_flash(detail_url(entity_id), "invalid"), status_code=303
                )
            return await _error_form(request, entity_id, db, typed, "Linked entity not found.")
        row = await _get_event_or_404(eid, entity_id, db)
        if not is_htmx(request):
            return RedirectResponse(
                with_flash(detail_url(entity_id), flash_key("saved", edit.pinned)), status_code=303
            )
        return await _rows_response(
            request,
            entity_id,
            db,
            flash_trigger(
                "success",
                f"Event <strong>{escape(row['event_type_name'])}</strong> added."
                + pinned_note(edit.pinned),
                extra=overlay_refresh(edit.pinned),
            ),
        )

    @router.get("/{event_id}/read-row/")
    async def event_read_row(
        entity_id: str,
        event_id: str,
        request: Request,
        user: AdminUser = Depends(get_admin_user),
        db=Depends(get_db),
    ):
        """Return read-only event row (Cancel on edit form)."""
        row = await _get_event_or_404(event_id, entity_id, db)
        return templates.TemplateResponse(request, tmpl_read_row, _ctx(entity_id, ev=row))

    @router.get("/{event_id}/edit-row/")
    async def event_edit_row_get(
        entity_id: str,
        event_id: str,
        request: Request,
        user: AdminUser = Depends(get_admin_user),
        db=Depends(get_db),
    ):
        """Return event edit form row — or, for a link a dataset owns, the row and why."""
        row = await _get_event_or_404(event_id, entity_id, db)
        if row["dataset_owned"]:
            # CR 5: every save would be refused; serve no form that cannot save.
            return templates.TemplateResponse(
                request,
                tmpl_read_row,
                _ctx(entity_id, ev=row),
                headers=flash_trigger("warning", LINK_LOCKED_MSG),
            )
        event_types = await db.fetch(_EVENT_TYPES_QUERY, entity_type)
        linked_label = await _linked_label(db, row)
        return _form_response(request, entity_id, row, event_types, linked_label=linked_label)

    @router.post("/{event_id}/edit-row/")
    async def event_edit_row_post(
        entity_id: str,
        event_id: str,
        request: Request,
        event_type_id: str = Form(...),
        event_year: str = Form(""),
        event_month: str = Form(""),
        event_day: str = Form(""),
        event_hour: str = Form(""),
        event_minute: str = Form(""),
        event_second: str = Form(""),
        event_place_text: str = Form(""),
        event_place_address_id: str = Form(""),
        linked_entity_type: str = Form(""),
        linked_entity_id: str = Form(""),
        notes: str = Form(""),
        visibility: str = Form("public"),
        user: AdminUser = Depends(provision_app_user),
        db=Depends(get_db),
    ):
        """Update an event."""
        existing = await _get_event_or_404(event_id, entity_id, db)

        date_parts, parse_error = _parse_date_parts(
            event_year, event_month, event_day, event_hour, event_minute, event_second
        )
        typed = _as_typed(
            existing,
            date_parts,
            event_type_id=event_type_id,
            visibility=visibility,
            event_place_text=event_place_text,
            event_place_address_id=event_place_address_id,
            linked_entity_type=linked_entity_type,
            linked_entity_id=linked_entity_id,
            notes=notes,
        )

        date_error = parse_error or _validate_date_time(*date_parts)
        if date_error:
            if not is_htmx(request):
                return RedirectResponse(
                    with_flash(detail_url(entity_id), "invalid"), status_code=303
                )
            return await _error_form(request, entity_id, db, typed, date_error)
        year_val, month_val, day_val, hour_val, minute_val, second_val = date_parts

        # Validate event type constraints
        etype_row = await db.fetchrow(_EVENT_TYPE_QUERY, event_type_id)
        if not etype_row:
            raise HTTPException(status_code=400, detail="Unknown event type")
        if etype_row["applies_to"] not in ("both", entity_type):
            # #952: the dropdown offers only types that apply; a hand-built POST
            # can name any. The public path's APPLIES_TO_MISMATCH.
            if not is_htmx(request):
                return RedirectResponse(
                    with_flash(detail_url(entity_id), "invalid"), status_code=303
                )
            return await _error_form(
                request,
                entity_id,
                db,
                typed,
                f"This event type does not apply to {entity_noun}.",
            )
        if etype_row["requires_year"] and year_val is None:
            if not is_htmx(request):
                return RedirectResponse(
                    with_flash(detail_url(entity_id), "invalid"), status_code=303
                )
            return await _error_form(
                request, entity_id, db, typed, "Year is required for this event type."
            )
        if etype_row["requires_linked_entity"] and not linked_entity_id.strip():
            if not is_htmx(request):
                return RedirectResponse(
                    with_flash(detail_url(entity_id), "invalid"), status_code=303
                )
            return await _error_form(
                request, entity_id, db, typed, "Linked entity is required for this event type."
            )

        # Only re-validate the link when it actually changed. An existing link can
        # dangle (target hard-deleted or merged away — polymorphic ref, no FK), and
        # editing an unrelated field must not force the admin to repoint it first.
        linked_id_in = linked_entity_id.strip() or None
        linked_type_in = linked_entity_type.strip() or None
        if (
            linked_id_in == existing["linked_entity_id"]
            and linked_type_in == existing["linked_entity_type"]
        ):
            linked_type, linked_id, linked_error = linked_type_in, linked_id_in, None
        else:
            linked_type, linked_id, linked_error = await _validate_linked_entity(
                db, linked_entity_type, linked_entity_id
            )
        if linked_error:
            if not is_htmx(request):
                return RedirectResponse(
                    with_flash(detail_url(entity_id), "invalid"), status_code=303
                )
            return await _error_form(request, entity_id, db, typed, linked_error)

        # #592: as it is and as the edit would leave it — an edit can neither
        # touch a link a dataset owns nor move a link into or out of the lock.
        if existing["dataset_owned"] or await dataset_owned_link(
            db, entity_type, entity_id, etype_row["slug"], linked_type, linked_id
        ):
            if not is_htmx(request):
                return _locked_fallback(entity_id)
            return await _error_form(request, entity_id, db, typed, LINK_LOCKED_MSG)

        place_addr_id, addr_error = await _validate_event_place_address(db, event_place_address_id)
        if addr_error:
            if not is_htmx(request):
                return RedirectResponse(
                    with_flash(detail_url(entity_id), "invalid"), status_code=303
                )
            return await _error_form(request, entity_id, db, typed, addr_error)

        try:
            async with (
                db.transaction(),
                tracked(
                    db, entity_type, entity_id, user_id=user.id, fields=("dissolved_year",)
                ) as edit,
            ):
                await db.execute(
                    """UPDATE entity_events SET
                       event_type_id=$1,
                       event_year=$2, event_month=$3, event_day=$4,
                       event_hour=$5, event_minute=$6, event_second=$7,
                       event_place_text=$8, event_place_address_id=$9,
                       linked_entity_type=$10, linked_entity_id=$11,
                       notes=$12, visibility=$13
                       WHERE id=$14""",
                    event_type_id,
                    year_val,
                    month_val,
                    day_val,
                    hour_val,
                    minute_val,
                    second_val,
                    event_place_text.strip() or None,
                    place_addr_id,
                    linked_type,
                    linked_id,
                    notes.strip() or None,
                    visibility,
                    event_id,
                )
        except asyncpg.ForeignKeyViolationError as exc:
            # #608: the linked entity was deleted after the check above.
            if not linked_entity_vanished(exc):
                raise
            if not is_htmx(request):
                return RedirectResponse(
                    with_flash(detail_url(entity_id), "invalid"), status_code=303
                )
            return await _error_form(request, entity_id, db, typed, "Linked entity not found.")
        row = await _get_event_or_404(event_id, entity_id, db)
        if not is_htmx(request):
            return RedirectResponse(
                with_flash(detail_url(entity_id), flash_key("saved", edit.pinned)), status_code=303
            )
        return await _rows_response(
            request,
            entity_id,
            db,
            flash_trigger(
                "success",
                f"Event <strong>{escape(row['event_type_name'])}</strong> saved."
                + pinned_note(edit.pinned),
                extra=overlay_refresh(edit.pinned),
            ),
        )

    @router.post("/{event_id}/archive/")
    async def event_archive(
        entity_id: str,
        event_id: str,
        request: Request,
        user: AdminUser = Depends(provision_app_user),
        db=Depends(get_db),
    ):
        """Archive an event. Returns 409 if already archived."""
        ev = await _get_event_or_404(event_id, entity_id, db)
        if ev["archived_at"]:
            raise HTTPException(status_code=409, detail="Event is already archived")
        if ev["dataset_owned"]:
            if not is_htmx(request):
                return _locked_fallback(entity_id)
            return await _locked_rows(request, entity_id, db)
        async with (
            db.transaction(),
            tracked(
                db, entity_type, entity_id, user_id=user.id, fields=("dissolved_year",)
            ) as edit,
        ):
            await db.execute("UPDATE entity_events SET archived_at = NOW() WHERE id=$1", event_id)
        if not is_htmx(request):
            return RedirectResponse(
                with_flash(detail_url(entity_id), flash_key("saved", edit.pinned)), status_code=303
            )
        return await _rows_response(
            request,
            entity_id,
            db,
            flash_trigger(
                "success",
                "Event archived." + pinned_note(edit.pinned),
                extra=overlay_refresh(edit.pinned),
            ),
        )

    @router.post("/{event_id}/unarchive/")
    async def event_unarchive(
        entity_id: str,
        event_id: str,
        request: Request,
        user: AdminUser = Depends(provision_app_user),
        db=Depends(get_db),
    ):
        """Unarchive an event. Returns 409 if not archived."""
        ev = await _get_event_or_404(event_id, entity_id, db)
        if not ev["archived_at"]:
            raise HTTPException(status_code=409, detail="Event is not archived")
        if ev["dataset_owned"]:
            if not is_htmx(request):
                return _locked_fallback(entity_id)
            return await _locked_rows(request, entity_id, db)
        async with (
            db.transaction(),
            tracked(
                db, entity_type, entity_id, user_id=user.id, fields=("dissolved_year",)
            ) as edit,
        ):
            await db.execute("UPDATE entity_events SET archived_at = NULL WHERE id=$1", event_id)
        if not is_htmx(request):
            return RedirectResponse(
                with_flash(detail_url(entity_id), flash_key("saved", edit.pinned)), status_code=303
            )
        return await _rows_response(
            request,
            entity_id,
            db,
            flash_trigger(
                "success",
                "Event unarchived." + pinned_note(edit.pinned),
                extra=overlay_refresh(edit.pinned),
            ),
        )

    @router.delete("/{event_id}/")
    async def event_delete(
        entity_id: str,
        event_id: str,
        request: Request,
        user: AdminUser = Depends(get_admin_user),
        db=Depends(get_db),
    ):
        """Hard delete an event. Requires archived_at IS NOT NULL (409 otherwise)."""
        ev = await _get_event_or_404(event_id, entity_id, db)
        if not ev["archived_at"]:
            raise HTTPException(status_code=409, detail="Event must be archived before deletion")
        if ev["dataset_owned"]:
            if not is_htmx(request):
                return _locked_fallback(entity_id)
            return await _locked_rows(request, entity_id, db)
        # Drop the event's own citations first (no FK; would orphan otherwise, #319),
        # atomically with the event delete so a mid-op failure can't leave the event
        # citation-less (#319 CR).
        async with db.transaction():
            await delete_citations(db, "entity_event", event_id)
            await db.execute("DELETE FROM entity_events WHERE id=$1", event_id)
        if not is_htmx(request):
            return RedirectResponse(with_flash(detail_url(entity_id), "removed"), status_code=303)
        return await _rows_response(
            request, entity_id, db, flash_trigger("success", "Event deleted.")
        )

    return router
