"""Admin role page › Type suggestions: a role's ``org_*`` type suggestions and decision (#303).

The role-type counterpart of the org Kind panel (``orgs_kind.py``). Sources
(the exact-title rules and TypeSafe Jev) only suggest; the panel shows each
source's latest answer and the decision, and the operator accepts one, sets
another ``org_*`` type, dismisses (decided: no organization type) or clears
(back to undecided). Every decision goes through
``role_classification.record_role_decision``, which never overwrites a type a
producer or the structural edit set: on such a role the panel shows the type
and says where to change it. No Re-ask yet: Jev for roles is off until the role
gold set (#303 step 3, PR 2).
"""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import escape

from src.api.admin.deps import (
    AdminUser,
    flash_trigger,
    get_admin_user,
    get_db,
    is_htmx,
    provision_app_user,
    with_flash,
)
from src.core import role_classification as rc
from src.core.classification_store import DECIDING_ACTIONS, DecisionError
from src.core.logging import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/roles", tags=["admin-roles-type"])
templates = Jinja2Templates(directory="src/templates")

_PANEL = "admin/roles/partials/_type_panel.html"
#: How each source is labelled, as on the org Kind panel.
SOURCE_LABELS = {"rules": "Rules", "jev": "AI", "manual": "Reviewed"}


async def _panel_context(db, role_id: str) -> dict:
    """Everything the panel renders; 404 for an unknown role."""
    role = await db.fetchrow(
        "SELECT r.id, r.archived_at, r.jurisdiction_id, t.slug AS type_slug,"
        "       t.display_name AS type_name"
        " FROM roles r LEFT JOIN role_types t ON t.id = r.role_type_id WHERE r.id = $1",
        role_id,
    )
    if role is None:
        raise HTTPException(status_code=404)
    types = await db.fetch(
        "SELECT slug, display_name FROM role_types WHERE slug LIKE 'org\\_%' ORDER BY id"
    )
    names = {t["slug"]: t["display_name"] for t in types}
    answers = await rc.latest_answers(db, role_id)
    manual = answers.get("manual")
    suggestions = [
        {
            "source": source,
            "label": SOURCE_LABELS[source],
            "value": a["value"],
            "name": names.get(a["value"]),
            "confidence": a["confidence"],
            "note": a["note"],
            "acceptable": a["value"] in names and a["value"] != role["type_slug"],
        }
        for source, a in answers.items()
        if source != "manual"
    ]
    # A producer's or the structural edit's type (not org_*), or a seat: the
    # panel shows it and decides nothing.
    foreign = role["type_slug"] is not None and not role["type_slug"].startswith("org_")
    return {
        "role": role,
        "types": types,
        "suggestions": suggestions,
        "accepted_from": SOURCE_LABELS.get(manual["accepted_source"])
        if manual is not None and manual["manual_action"] == "accept"
        else None,
        "decision": manual["manual_action"] if manual else None,
        "decided": manual is not None and manual["manual_action"] in DECIDING_ACTIONS,
        "foreign": foreign,
        "editable": role["archived_at"] is None and role["jurisdiction_id"] is None and not foreign,
    }


@router.get("/{role_id}/type/")
async def role_type_panel(
    role_id: str,
    request: Request,
    user: AdminUser = Depends(get_admin_user),
    db=Depends(get_db),
):
    """Return the Type suggestions panel partial."""
    return templates.TemplateResponse(request, _PANEL, await _panel_context(db, role_id))


@router.post("/{role_id}/type/")
async def role_type_decide(
    role_id: str,
    request: Request,
    action: str = Form(...),
    role_type: str = Form(""),
    source: str = Form(""),
    user: AdminUser = Depends(provision_app_user),
    db=Depends(get_db),
):
    """Record an operator decision on the role's ``org_*`` type; return the refreshed panel."""
    if not await db.fetchval("SELECT 1 FROM roles WHERE id=$1", role_id):
        raise HTTPException(status_code=404)
    try:
        await rc.record_role_decision(
            db,
            role_id=role_id,
            action=action,  # validated by record_role_decision
            role_type=role_type or None,
            source=source or None,
            user_id=user.id,
        )
    except DecisionError as e:
        if not is_htmx(request):
            return RedirectResponse(with_flash(f"/admin/roles/{role_id}/", "invalid"), 303)
        return templates.TemplateResponse(
            request,
            _PANEL,
            await _panel_context(db, role_id),
            headers=flash_trigger("warning", f"Type not changed: {escape(str(e))}"),
        )
    if not is_htmx(request):
        return RedirectResponse(with_flash(f"/admin/roles/{role_id}/", "saved"), 303)
    ctx = await _panel_context(db, role_id)
    if action in ("accept", "set"):
        body = f"Type set: <strong>{escape(ctx['role']['type_name'])}</strong>."
    elif action == "dismiss":
        body = "Dismissed: no organization role type applies."
    else:
        body = "Type cleared: back to undecided."
    # The structural block above shows the type too: it re-fetches on this event.
    headers = flash_trigger("success", body, extra={"roleTypeDecided": True})
    return templates.TemplateResponse(request, _PANEL, ctx, headers=headers)
