"""Admin role page › Split: one role per office for a double role (#876 design D8).

A role titled "Founder & CEO" records two offices and can carry one type. The
Split screen proposes the parts the detector finds
(``role_classification.double_role_parts``), each with its proposed ``org_*``
type, in up to :data:`SLOTS` rows; a row left blank is ignored and a blank type
leaves the part for Jev. Preview (a GET) renders ``role_split.plan_split``'s
plan; Split POSTs ``role_split.apply_split``: the original keeps its id as the
first part whose title is free on the org, every other part is minted or joins
the role already there, each with a copy of the assignments, and when every
part is taken the original folds. HTMX gets an ``HX-Location`` to the role page
on success (part 1's role after a fold), the form back with the refusals
otherwise; other clients a 303.
"""

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from src.api.admin.deps import (
    AdminUser,
    flash_trigger,
    get_admin_user,
    get_db,
    is_htmx,
    provision_app_user,
    resolve_query_flash,
    with_flash,
)
from src.core import role_split as rs
from src.core.role_classification import double_role_parts, proposed_part_type

router = APIRouter(prefix="/roles/{role_id}/split", tags=["admin-roles-split"])
templates = Jinja2Templates(directory="src/templates")

#: Part rows on the screen: the double titles in the data name two or three offices.
SLOTS = 4
_REGION = "admin/roles/partials/_split_form.html"
_PREVIEW = "admin/roles/partials/_split_preview.html"

_FLASH_MESSAGES: dict[str, tuple[str, str]] = {
    "split_refused": ("warning", "Not split: check the parts and try again."),
}

_ROLE_SQL = """
SELECT r.id, r.title, r.organization_id AS org_id, dn.display_name AS org_name
FROM roles r LEFT JOIN v_org_display_names dn ON dn.organization_id = r.organization_id
WHERE r.id = $1
"""
_ASSIGNMENTS_SQL = """
SELECT a.id, a.person_id, pn.display_name, a.start_date, a.end_date, a.is_current
FROM role_assignments a
LEFT JOIN v_person_display_names pn ON pn.person_id = a.person_id
WHERE a.role_id = $1 AND a.archived_at IS NULL
ORDER BY a.start_date NULLS FIRST, a.id
"""
_ORG_TYPES_SQL = (
    "SELECT slug, display_name FROM role_types WHERE slug LIKE 'org\\_%' ORDER BY display_name"
)


def _parts(titles: list[str], types: list[str]) -> list[rs.Part]:
    """The submitted rows as parts; a row with no title is ignored."""
    padded = types + [""] * (len(titles) - len(types))
    return [
        rs.Part(" ".join(t.split()), ty.strip() or None)
        for t, ty in zip(titles, padded, strict=False)
        if t.strip()
    ]


def _slots(parts: list[rs.Part]) -> list[rs.Part]:
    """*parts* padded with empty rows to :data:`SLOTS`."""
    return list(parts) + [rs.Part("", None)] * max(0, SLOTS - len(parts))


def _proposed(title: str) -> list[rs.Part]:
    """The detector's parts and types, or the whole title as the first part."""
    found = double_role_parts(title)
    if not found:
        return [rs.Part(title, None)]
    return [rs.Part(p, proposed_part_type(p)) for p in found]


async def _role_or_404(db, role_id: str):
    role = await db.fetchrow(_ROLE_SQL, role_id)
    if role is None:
        raise HTTPException(status_code=404, detail="Role not found")
    return role


async def _form_context(db, role, slots: list[rs.Part], refusals: list[str]) -> dict:
    return {
        "role": role,
        "types": await db.fetch(_ORG_TYPES_SQL),
        "slots": slots,
        "refusals": refusals,
    }


@router.get("/")
async def role_split_page(
    role_id: str,
    request: Request,
    user: AdminUser = Depends(get_admin_user),
    db=Depends(get_db),
    flash: str | None = Query(None),
):
    """The Split screen: the role, its assignments, and the proposed parts."""
    role = await _role_or_404(db, role_id)
    blocked = await rs.blockers(db, role_id)
    flash_msg, headers = resolve_query_flash(request, _FLASH_MESSAGES, flash)
    return templates.TemplateResponse(
        request,
        "admin/roles/split.html",
        {
            "user": user,
            "active_section": "roles",
            "assignments": await db.fetch(_ASSIGNMENTS_SQL, role_id),
            "blockers": blocked,
            "flash_msg": flash_msg,
            **await _form_context(db, role, _slots(_proposed(role["title"])), []),
        },
        headers=headers,
    )


@router.get("/preview/")
async def role_split_preview(
    role_id: str,
    request: Request,
    part_title: list[str] = Query([]),
    part_type: list[str] = Query([]),
    user: AdminUser = Depends(get_admin_user),
    db=Depends(get_db),
):
    """What Split would do with these parts: ``plan_split``, read only."""
    await _role_or_404(db, role_id)
    plan = await rs.plan_split(db, role_id, _parts(part_title, part_type))
    names = {t["slug"]: t["display_name"] for t in await db.fetch(_ORG_TYPES_SQL)}
    return templates.TemplateResponse(request, _PREVIEW, {"plan": plan, "type_names": names})


@router.post("/")
async def role_split_post(
    role_id: str,
    request: Request,
    part_title: list[str] = Form([]),
    part_type: list[str] = Form([]),
    user: AdminUser = Depends(provision_app_user),
    db=Depends(get_db),
):
    """Split the role into the submitted parts; refused, nothing changes."""
    role = await _role_or_404(db, role_id)
    parts = _parts(part_title, part_type)
    try:
        result = await rs.apply_split(db, role_id, parts, user_id=user.id)
    except rs.SplitRefused as e:
        if not is_htmx(request):
            return RedirectResponse(
                with_flash(f"/admin/roles/{role_id}/split/", "split_refused"), status_code=303
            )
        # The reasons go in the form's alert; the toast only points at them, so a
        # screen reader hears them once.
        return templates.TemplateResponse(
            request,
            _REGION,
            await _form_context(db, role, _slots(parts), e.plan.refusals),
            headers=flash_trigger("warning", "Not split: the reasons are on the form."),
        )
    # A fold archives the original and moves its assignments to part 1: land there.
    landing = result.plan.parts[0].role_id if result.plan.fold else role_id
    target = with_flash(f"/admin/roles/{landing}/", "split")
    if is_htmx(request):
        return Response(status_code=204, headers={"HX-Location": target})
    return RedirectResponse(target, status_code=303)
