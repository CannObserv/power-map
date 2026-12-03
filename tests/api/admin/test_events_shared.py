"""#947: a failed event save re-renders the form with what was typed.

Every create and edit error path in ``_events_shared`` answers with the form
row. Before #947 a create error rendered an empty form and an edit error the
stored row, so the curator's input was lost. Each test posts a full form that
trips one path and reads the re-rendered form back, field by field, for both
the person and the org events section.
"""

from html.parser import HTMLParser

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from src.api.admin.deps import get_db
from src.api.main import app
from src.core.db import generate_id
from src.core.ingestion.crosswalk import PRODUCER_SOURCE

pytestmark = [pytest.mark.integration]

AUTH_HEADERS = {"X-ExeDev-UserID": "usr_test", "X-ExeDev-Email": "admin@test.com"}
HTMX_HEADERS = {**AUTH_HEADERS, "HX-Request": "true"}

URL_BASE = {"person": "/admin/people", "organization": "/admin/orgs"}
ROW_PREFIX = {"person": "person-event-row", "organization": "org-event-row"}
LINKED_NAME = "Kept Link Org 947"
STORED_NOTE = "stored note — must not come back"


class _FormValues(HTMLParser):
    """What a rendered event form row would submit, plus its identity."""

    def __init__(self) -> None:
        super().__init__()
        self.values: dict[str, str] = {}
        self.form_action: str | None = None
        self.row_id: str | None = None
        self.search_label: str | None = None
        self._select: str | None = None
        self._textarea: str | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "tr" and self.row_id is None:
            self.row_id = a.get("id")
        elif tag == "form":
            self.form_action = a.get("hx-post")
        elif tag == "select":
            self._select = a.get("name")
        elif tag == "option" and self._select:
            # A select with no selected option submits its first.
            if "selected" in a or self._select not in self.values:
                self.values[self._select] = a.get("value") or ""
        elif tag == "textarea":
            self._textarea = a.get("name")
            self.values[self._textarea] = ""
        elif tag == "input":
            if (a.get("id") or "").startswith("linked-entity-search-"):
                self.search_label = a.get("value")
            elif a.get("name"):
                self.values[a["name"]] = a.get("value") or ""

    def handle_endtag(self, tag):
        if tag == "select":
            self._select = None
        elif tag == "textarea":
            self._textarea = None

    def handle_data(self, data):
        if self._textarea:
            self.values[self._textarea] += data


def _read_form(html: str) -> _FormValues:
    parser = _FormValues()
    parser.feed(html)
    return parser


@pytest_asyncio.fixture(loop_scope="session")
async def db(db_pool):
    """Pool-acquired connection wrapped in a rolled-back transaction."""
    async with db_pool.acquire() as conn:
        tr = conn.transaction()
        await tr.start()
        try:
            yield conn
        finally:
            await tr.rollback()


@pytest_asyncio.fixture(loop_scope="session")
async def client(db):
    """AsyncClient on the app, its get_db the test connection."""

    async def _get_db_override():
        yield db

    app.dependency_overrides[get_db] = _get_db_override
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c
    app.dependency_overrides.pop(get_db, None)


async def _org(db, *, name: str | None = None, anchored: bool = False, archived=False) -> str:
    org = generate_id()
    await db.execute(
        "INSERT INTO organizations (id, archived_at) VALUES ($1, CASE WHEN $2 THEN now() END)",
        org,
        archived,
    )
    if name:
        await db.execute(
            "INSERT INTO organization_names (id, organization_id, name, is_canonical)"
            " VALUES ($1, $2, $3, TRUE)",
            generate_id(),
            org,
            name,
        )
    if anchored:
        await db.execute(
            "INSERT INTO producer_crosswalk"
            " (id, source, kind, producer_id, exported_pm_id, pm_id, resolution)"
            " VALUES ($1, $2, 'organization', $3, $4, $4, 'live')",
            generate_id(),
            PRODUCER_SOURCE,
            f"P-{org}",
            org,
        )
    return org


async def _event_type(db, *, requires_year=False, requires_linked=False) -> str:
    etid = generate_id()
    await db.execute(
        "INSERT INTO entity_event_types"
        " (id, slug, display_name, applies_to, requires_year, requires_linked_entity)"
        " VALUES ($1, $2, $3, 'both', $4, $5)",
        etid,
        f"kept-947-{etid[-8:].lower()}",
        f"Kept 947 {etid[-6:]}",
        requires_year,
        requires_linked,
    )
    return etid


async def _subject(db, kind: str, *, anchored: bool = False) -> str:
    if kind == "organization":
        return await _org(db, anchored=anchored)
    pid = generate_id()
    await db.execute("INSERT INTO people (id) VALUES ($1)", pid)
    return pid


async def _stored_event(db, kind: str, subject: str, etid: str) -> str:
    """An event whose stored values differ from every submitted one."""
    eid = generate_id()
    await db.execute(
        "INSERT INTO entity_events"
        " (id, entity_type, entity_id, event_type_id, event_year, notes, visibility)"
        " VALUES ($1, $2, $3, $4, 2020, $5, 'public')",
        eid,
        kind,
        subject,
        etid,
        STORED_NOTE,
    )
    return eid


def _form(etid: str, linked_id: str, **overrides) -> dict[str, str]:
    """A full form: every field set, none to its default."""
    form = {
        "event_type_id": etid,
        "visibility": "legal_only",
        "event_month": "3",
        "event_day": "14",
        "event_year": "1951",
        "event_hour": "9",
        "event_minute": "5",
        "event_second": "7",
        "event_place_text": "Walla Walla 947",
        "event_place_address_id": "",
        "linked_entity_type": "organization",
        "linked_entity_id": linked_id,
        "notes": "kept note 947\nline two",
    }
    form.update(overrides)
    return form


def _assert_kept(
    r,
    form: dict[str, str],
    *,
    kind: str,
    event_id: str | None,
    label: str | None,
    unshown: tuple[str, ...] = (),
):
    """The answer is the form row again, holding every submitted value.

    ``unshown`` names fields the form has no way to show — a select whose options
    don't include the submitted value (#952); every other field must come back.
    """
    assert r.status_code == 200, r.text
    assert "alert--error" in r.text
    got = _read_form(r.text)
    kept = {k: v for k, v in form.items() if k not in unshown}
    assert {k: got.values.get(k) for k in kept} == kept
    assert got.search_label == (label if label is not None else form["linked_entity_id"])
    key = event_id or "new"
    assert got.row_id == f"{ROW_PREFIX[kind]}-{key}"
    assert r.headers["HX-Retarget"] == f"#{ROW_PREFIX[kind]}-{key}"
    events_url = f"{URL_BASE[kind]}/"
    assert got.form_action is not None and got.form_action.startswith(events_url)
    if event_id:
        assert got.form_action.endswith(f"/events/{event_id}/edit-row/")
    else:
        assert got.form_action.endswith("/events/")
    assert STORED_NOTE not in r.text


async def _post(client, kind, subject, event_id, form):
    url = f"{URL_BASE[kind]}/{subject}/events/"
    if event_id:
        url += f"{event_id}/edit-row/"
    return await client.post(url, headers=HTMX_HEADERS, data=form)


KINDS = ["person", "organization"]
MODES = ["create", "edit"]


@pytest.fixture(params=KINDS)
def kind(request):
    return request.param


@pytest.fixture(params=MODES)
def mode(request):
    return request.param


@pytest_asyncio.fixture(loop_scope="session")
async def case(db, kind, mode):
    """A subject, a plain event type, a linkable org, and — for edit — a stored event."""
    subject = await _subject(db, kind)
    etid = await _event_type(db)
    linked = await _org(db, name=LINKED_NAME)
    event_id = await _stored_event(db, kind, subject, etid) if mode == "edit" else None
    return {"kind": kind, "subject": subject, "etid": etid, "linked": linked, "event_id": event_id}


# --- one test per error path, each over person/org × create/edit ----------------


async def test_date_error_keeps_input(client, case):
    form = _form(case["etid"], case["linked"], event_month="2", event_day="31")

    r = await _post(client, case["kind"], case["subject"], case["event_id"], form)

    assert "does not exist" in r.text
    _assert_kept(r, form, kind=case["kind"], event_id=case["event_id"], label=LINKED_NAME)


async def test_year_required_error_keeps_input(client, db, case):
    etid = await _event_type(db, requires_year=True)
    blank_date = dict.fromkeys(
        ("event_year", "event_month", "event_day", "event_hour", "event_minute", "event_second"),
        "",
    )
    form = _form(etid, case["linked"], **blank_date)

    r = await _post(client, case["kind"], case["subject"], case["event_id"], form)

    assert "Year is required" in r.text
    _assert_kept(r, form, kind=case["kind"], event_id=case["event_id"], label=LINKED_NAME)


async def test_linked_required_error_keeps_input(client, db, case):
    etid = await _event_type(db, requires_linked=True)
    form = _form(etid, "", linked_entity_type="person")

    r = await _post(client, case["kind"], case["subject"], case["event_id"], form)

    assert "Linked entity is required" in r.text
    _assert_kept(r, form, kind=case["kind"], event_id=case["event_id"], label="")


async def test_linked_not_found_error_keeps_input(client, case):
    form = _form(case["etid"], "01MISSINGLINK947")

    r = await _post(client, case["kind"], case["subject"], case["event_id"], form)

    assert "Linked entity not found" in r.text
    _assert_kept(r, form, kind=case["kind"], event_id=case["event_id"], label=None)


async def test_address_error_keeps_input(client, case):
    form = _form(case["etid"], case["linked"], event_place_address_id="01MISSINGADDR947")

    r = await _post(client, case["kind"], case["subject"], case["event_id"], form)

    assert "Address not found" in r.text
    _assert_kept(r, form, kind=case["kind"], event_id=case["event_id"], label=LINKED_NAME)


async def test_link_vanished_error_keeps_input(client, db, case, monkeypatch):
    """#608: the linked entity is deleted between the check and the write."""
    target = await _org(db, archived=True)

    async def _place_check(conn, raw_id):
        await conn.execute("DELETE FROM organizations WHERE id = $1", target)
        return None, None

    monkeypatch.setattr("src.api.admin._events_shared._validate_event_place_address", _place_check)
    form = _form(case["etid"], target)

    r = await _post(client, case["kind"], case["subject"], case["event_id"], form)

    assert "Linked entity not found" in r.text
    _assert_kept(r, form, kind=case["kind"], event_id=case["event_id"], label=None)


@pytest.mark.parametrize("lock_mode", MODES)
async def test_dataset_locked_error_keeps_input(client, db, lock_mode):
    """#592's lock, org events only: a link between two anchored orgs is refused."""
    subject = await _org(db, anchored=True)
    linked = await _org(db, name=LINKED_NAME, anchored=True)
    succeeded_by = await db.fetchval(
        "SELECT id FROM entity_event_types WHERE slug = 'succeeded_by'"
    )
    event_id = None
    if lock_mode == "edit":
        event_id = await _stored_event(db, "organization", subject, await _event_type(db))
    form = _form(succeeded_by, linked)

    r = await _post(client, "organization", subject, event_id, form)

    assert "org_lineage" in r.text
    _assert_kept(r, form, kind="organization", event_id=event_id, label=LINKED_NAME)


# --- #952: date parts that won't parse, and event types that don't apply ---------

DATE_LABELS = {
    "event_year": "Year",
    "event_month": "Month",
    "event_day": "Day",
    "event_hour": "Hour",
    "event_minute": "Minute",
    "event_second": "Second",
}


async def _assert_nothing_written(db, case):
    """A refused save leaves no new event, and an edited one as it was stored."""
    if case["event_id"] is None:
        count = await db.fetchval(
            "SELECT count(*) FROM entity_events WHERE entity_type = $1 AND entity_id = $2",
            case["kind"],
            case["subject"],
        )
        assert count == 0
    else:
        row = await db.fetchrow(
            "SELECT event_type_id, event_year, event_month, notes FROM entity_events WHERE id = $1",
            case["event_id"],
        )
        assert dict(row) == {
            "event_type_id": case["etid"],
            "event_year": 2020,
            "event_month": None,
            "notes": STORED_NOTE,
        }


@pytest.mark.parametrize("part", list(DATE_LABELS))
async def test_unparseable_date_part_error_keeps_input(client, db, case, part):
    """``1e3`` passes a number input's step=1 check but not int(): an error, not a blank."""
    form = _form(case["etid"], case["linked"], **{part: "1e3"})

    r = await _post(client, case["kind"], case["subject"], case["event_id"], form)

    assert f"{DATE_LABELS[part]} must be a whole number written in digits." in r.text
    # The month is a select: a value it has no option for can't be shown again.
    unshown = ("event_month",) if part == "event_month" else ()
    _assert_kept(
        r,
        form,
        kind=case["kind"],
        event_id=case["event_id"],
        label=LINKED_NAME,
        unshown=unshown,
    )
    await _assert_nothing_written(db, case)


@pytest.mark.parametrize("mode", MODES)
async def test_unparseable_year_beside_month_on_birth(client, db, mode):
    """Since #947 a birth may stand without a year: a dropped year saved one silently."""
    subject = await _subject(db, "person")
    birth = await db.fetchval("SELECT id FROM entity_event_types WHERE slug = 'birth'")
    etid = await _event_type(db)
    event_id = await _stored_event(db, "person", subject, etid) if mode == "edit" else None
    case = {"kind": "person", "subject": subject, "etid": etid, "event_id": event_id}
    form = _form(
        birth,
        "",
        event_year="1e3",
        event_month="3",
        event_day="14",
        event_hour="",
        event_minute="",
        event_second="",
        linked_entity_type="",
    )

    r = await _post(client, "person", subject, event_id, form)

    assert "Year must be a whole number written in digits." in r.text
    _assert_kept(r, form, kind="person", event_id=event_id, label="")
    await _assert_nothing_written(db, case)


MISMATCHED_SLUG = {"person": "dissolved", "organization": "birth"}
ENTITY_NOUN = {"person": "a person", "organization": "an organization"}


async def test_applies_to_mismatch_error_keeps_input(client, db, case):
    """A hand-built POST of a type the dropdown would not offer: an org-only type on a
    person, a person-only one on an org. The public path's APPLIES_TO_MISMATCH."""
    slug = MISMATCHED_SLUG[case["kind"]]
    etid = await db.fetchval("SELECT id FROM entity_event_types WHERE slug = $1", slug)
    form = _form(etid, case["linked"])

    r = await _post(client, case["kind"], case["subject"], case["event_id"], form)

    assert f"This event type does not apply to {ENTITY_NOUN[case['kind']]}." in r.text
    # The dropdown lists only the types that apply, so it can't show this one.
    _assert_kept(
        r,
        form,
        kind=case["kind"],
        event_id=case["event_id"],
        label=LINKED_NAME,
        unshown=("event_type_id",),
    )
    await _assert_nothing_written(db, case)


@pytest.mark.parametrize("error", ["unparseable", "applies_to"])
async def test_new_errors_fall_back_without_htmx(client, db, case, error):
    """The non-HTMX answer to either error is the usual ``invalid`` redirect."""
    if error == "unparseable":
        form = _form(case["etid"], case["linked"], event_year="1e3")
    else:
        slug = MISMATCHED_SLUG[case["kind"]]
        etid = await db.fetchval("SELECT id FROM entity_event_types WHERE slug = $1", slug)
        form = _form(etid, case["linked"])
    url = f"{URL_BASE[case['kind']]}/{case['subject']}/events/"
    if case["event_id"]:
        url += f"{case['event_id']}/edit-row/"

    r = await client.post(url, headers=AUTH_HEADERS, data=form)

    assert r.status_code == 303
    assert r.headers["location"].endswith(f"/{case['subject']}/?flash=invalid")
    await _assert_nothing_written(db, case)
