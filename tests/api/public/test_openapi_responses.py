"""OpenAPI declares the throttling and conditional-request contract (#292 CR).

Pure unit — inspects ``app.openapi()`` without touching the DB. Every public
route can 429 (the limiter runs in the shared auth dep), so the 429 response
is declared once at the router level; the conditional GET endpoints listed in
``_CONDITIONAL_GETS`` additionally declare 304.
"""

import ast
import inspect
import json
import textwrap

from src.api.main import app
from src.api.routing import iter_api_routes

_CONDITIONAL_GETS = [
    "/api/v1/assignments/{assignment_id}",
    "/api/v1/people/{person_id}",
    "/api/v1/people/{person_id}/events",
    "/api/v1/orgs/{org_id}",
    "/api/v1/orgs/{org_id}/events",
    "/api/v1/roles/{role_id}",
    "/api/v1/jurisdictions/{jurisdiction_id}",
    # #392 PR-B — sub-resources (watermark validator) + catalogs (content hash)
    "/api/v1/citations/{entity_type}/{entity_id}",
    "/api/v1/assignments/{pm_assignment_id}/relationships",
    "/api/v1/role-types",
    "/api/v1/link-types",
    "/api/v1/entity-event-types",
    # #459 — the fourth observation vocabulary catalog
    "/api/v1/entity-identifier-types",
    # #857 — the name-type catalogs (registry-backed, content hash)
    "/api/v1/person-name-types",
    "/api/v1/organization-name-types",
    # #877 phase 3c — the org-kind catalog (content hash)
    "/api/v1/org-kinds",
    # #392 PR-C — needed jurisdiction_relationships.updated_at first
    "/api/v1/jurisdictions/{jurisdiction_id}/relationships",
    "/api/v1/jurisdictions/{jurisdiction_id}/lineage",
]


def test_all_public_routes_document_429():
    schema = app.openapi()
    missing = [
        f"{method.upper()} {path}"
        for path, ops in schema["paths"].items()
        if path.startswith("/api/v1")
        for method, op in ops.items()
        if "429" not in op.get("responses", {})
    ]
    assert not missing, f"routes missing 429 in OpenAPI: {missing}"


def test_conditional_get_endpoints_document_304():
    schema = app.openapi()
    for path in _CONDITIONAL_GETS:
        responses = schema["paths"][path]["get"]["responses"]
        assert "304" in responses, f"GET {path} missing 304 in OpenAPI"


# ---------------------------------------------------------------------------
# Typed errors (#618): a generated client types every declared error body, and
# returns an undeclared one untyped. So each status a route can answer with is
# declared, with the body it carries.
# ---------------------------------------------------------------------------

_ERROR_DETAIL_REF = "#/components/schemas/ErrorDetail"


def _public_operations():
    for path, ops in app.openapi()["paths"].items():
        if path.startswith("/api/v1"):
            for method, op in ops.items():
                yield f"{method.upper()} {path}", op


def _body_ref(response: dict) -> str | None:
    schema = response.get("content", {}).get("application/json", {}).get("schema", {})
    return schema.get("$ref")


def test_error_detail_schema_is_a_detail_string():
    schema = app.openapi()["components"]["schemas"]["ErrorDetail"]
    assert schema["required"] == ["detail"]
    assert schema["properties"]["detail"]["type"] == "string"


def test_all_public_routes_type_auth_and_throttle_errors():
    """401 (bad key), 403 (no key / missing scope) and 429 come from the shared
    auth dep, so every route can answer with them, each a ``{detail}`` body."""
    wrong = [
        f"{name} {status}"
        for name, op in _public_operations()
        for status in ("401", "403", "429")
        if _body_ref(op["responses"].get(status, {})) != _ERROR_DETAIL_REF
    ]
    assert not wrong, f"auth/throttle errors not typed as ErrorDetail: {wrong}"


def _declared_statuses_by_endpoint() -> dict:
    """endpoint function → (operation name, declared response statuses)."""
    schema = app.openapi()
    out = {}
    for route in iter_api_routes(app):
        if not route.include_in_schema:
            continue
        if not route.path.startswith("/api/v1"):
            continue
        for method in route.methods:
            op = schema["paths"][route.path][method.lower()]
            out[route.endpoint] = (f"{method} {route.path}", set(op["responses"]))
    return out


def _raised_statuses(func, seen: set | None = None) -> set[str]:
    """Statuses a handler answers with: a literal ``HTTPException`` status, plus
    404 and 410 when it calls ``not_found_or_gone``, followed into every helper
    defined in the handler's own module that it calls (#618 CR 5).

    A ratchet, not a proof: a helper imported from another module (a dep, a
    ``src.core`` function) is not followed, and a status held in a variable is
    not read. Every such raise today is a 401/403/422/429 that the router or
    FastAPI already declares.
    """
    seen = set() if seen is None else seen
    seen.add(func)
    module = inspect.getmodule(func)
    tree = ast.parse(textwrap.dedent(inspect.getsource(func)))
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
        if name == "HTTPException":
            for kw in node.keywords:
                if kw.arg == "status_code" and isinstance(kw.value, ast.Constant):
                    found.add(str(kw.value.value))
        elif name == "not_found_or_gone":
            found |= {"404", "410"}
        elif isinstance(node.func, ast.Name):
            helper = getattr(module, node.func.id, None)
            if (
                inspect.isfunction(helper)
                and helper.__module__ == module.__name__
                and helper not in seen
            ):
                found |= _raised_statuses(helper, seen)
    return found


def test_raised_statuses_are_declared():
    """Sweep: a status a handler raises is declared on its operation."""
    missing = []
    for endpoint, (name, declared) in _declared_statuses_by_endpoint().items():
        undeclared = _raised_statuses(endpoint) - declared
        if undeclared:
            missing.append(f"{name}: {sorted(undeclared)}")
    assert not missing, f"raised but not declared in OpenAPI: {missing}"


def test_sweep_sees_raise_sites():
    """Guards the sweep itself: it would pass vacuously if it found nothing."""
    raised = {
        name: _raised_statuses(endpoint)
        for endpoint, (name, _) in _declared_statuses_by_endpoint().items()
    }
    assert {"404", "410"} <= raised["GET /api/v1/orgs/{org_id}"]
    # 410 from not_found_or_gone on a non-GET route (#982).
    assert {"404", "409", "410", "422"} <= raised["POST /api/v1/people/{person_id}/embeddings"]
    # Raised in a same-module helper the handler calls, not in the handler body.
    assert "422" in raised["GET /api/v1/citations/{entity_type}/{entity_id}"]


def test_not_found_and_conflict_bodies_are_typed():
    wrong = [
        f"{name} {status}"
        for name, op in _public_operations()
        for status in ("404", "409")
        if status in op["responses"] and _body_ref(op["responses"][status]) != _ERROR_DETAIL_REF
    ]
    assert not wrong, f"404/409 not typed as ErrorDetail: {wrong}"


def test_validation_error_detail_may_be_a_string():
    """FastAPI's 422 body is ``{detail: [ValidationError]}``, but a route that
    rejects a request itself raises ``HTTPException(422, detail="...")`` (an
    embedding dimension mismatch, an unknown identifier type). The published
    model admits both, so a generated client parses either."""
    detail = app.openapi()["components"]["schemas"]["HTTPValidationError"]["properties"]["detail"]
    kinds = {branch.get("type") for branch in detail["anyOf"]}
    assert kinds == {"array", "string"}


def test_conditional_gets_accept_if_none_match():
    """A route that can answer 304 publishes the request header that earns it,
    so a generated client exposes it as an argument."""
    schema = app.openapi()
    missing = []
    for path in _CONDITIONAL_GETS:
        params = schema["paths"][path]["get"].get("parameters", [])
        header = [p for p in params if p["in"] == "header" and p["name"] == "If-None-Match"]
        if len(header) != 1 or header[0].get("required", False):
            missing.append(path)
    assert not missing, f"conditional GETs without an optional If-None-Match: {missing}"


def test_only_conditional_gets_accept_if_none_match():
    """The header is derived from the 304 declaration, never added blanket."""
    extra = [
        name
        for name, op in _public_operations()
        if "304" not in op["responses"]
        and any(p["name"] == "If-None-Match" for p in op.get("parameters", []))
    ]
    assert not extra


def test_api_root_is_named_and_typed():
    op = app.openapi()["paths"]["/api/v1/"]["get"]
    assert op["operationId"] == "getApiRoot"
    assert _body_ref(op["responses"]["200"]) == "#/components/schemas/ApiRootResponse"


def test_identify_similarity_is_a_required_number():
    """``IdentifyMatch.similarity`` is never null (#618 item 3).

    A zero-norm vector would make the cosine NaN, which serializes as ``null``.
    Since #299 every embedding that enters the API is rejected with 422 when it
    is zero or non-finite, both as a query and as a write, so the published
    type stays a required, non-null number. ``VerifyResult.similarity`` is
    nullable on purpose: null there means "no enrollment".
    """
    match = app.openapi()["components"]["schemas"]["IdentifyMatch"]
    assert "similarity" in match["required"]
    assert match["properties"]["similarity"]["type"] == "number"


def test_identify_batch_groups_reuse_identify_match():
    """identify-batch matches are ``IdentifyMatch`` itself (#638), so the
    per-match fields and nullability cannot drift from ``/identify``."""
    schemas = app.openapi()["components"]["schemas"]
    group = schemas["IdentifyBatchGroup"]
    assert set(group["required"]) == {"embedding_index", "matches"}
    assert group["properties"]["matches"]["items"]["$ref"] == "#/components/schemas/IdentifyMatch"
    op = app.openapi()["paths"]["/api/v1/people/identify-batch"]["post"]
    assert op["operationId"] == "identifyPeopleByVoiceBatch"
    assert _body_ref(op["responses"]["200"]) == "#/components/schemas/IdentifyBatchResponse"


def test_if_none_match_parameters_share_no_objects():
    """Each operation owns its parameter: an edit to one must not edit all."""
    params = [
        p
        for _, op in _public_operations()
        for p in op.get("parameters", [])
        if p["name"] == "If-None-Match"
    ]
    assert len({id(p["schema"]) for p in params}) == len(params)


_BATCH_OUTCOMES = {
    "ok": "OrgBatchOk",
    "not_modified": "OrgBatchNotModified",
    "merged": "OrgBatchMerged",
    "gone": "OrgBatchGone",
    "not_found": "OrgBatchNotFound",
}


def test_org_batch_get_results_are_a_discriminated_union():
    """batch-get results (#654) are a ``oneOf`` discriminated on ``outcome``, one
    variant per ``getOrg`` answer, so the generated client parses each into its
    own class with no optional fields to UNSET-check."""
    openapi = app.openapi()
    op = openapi["paths"]["/api/v1/orgs/batch-get"]["post"]
    assert op["operationId"] == "batchGetOrgs"
    assert _body_ref(op["responses"]["200"]) == "#/components/schemas/OrgBatchGetResponse"

    schemas = openapi["components"]["schemas"]
    items = schemas["OrgBatchGetResponse"]["properties"]["results"]["items"]
    assert items["discriminator"]["propertyName"] == "outcome"
    assert items["discriminator"]["mapping"] == {
        k: f"#/components/schemas/{v}" for k, v in _BATCH_OUTCOMES.items()
    }
    for name in _BATCH_OUTCOMES.values():
        assert {"outcome", "id"} <= set(schemas[name]["required"]), name
    ok = schemas["OrgBatchOk"]
    assert set(ok["required"]) == {"outcome", "id", "etag", "org"}
    assert ok["properties"]["org"]["$ref"] == "#/components/schemas/OrgDetail"
    assert set(schemas["OrgBatchMerged"]["required"]) >= {"merged_into", "deleted_at"}


def test_org_batch_get_caps_ids_at_100():
    req = app.openapi()["components"]["schemas"]["OrgBatchGetRequest"]
    assert req["properties"]["ids"]["minItems"] == 1
    assert req["properties"]["ids"]["maxItems"] == 100
    assert req["properties"]["etags"]["maxProperties"] == 100
    assert req["required"] == ["ids"]


def test_every_operation_declares_the_validation_422():
    """Unstorable text answers 422 on every route (#663), parameterless ones included."""
    schema = app.openapi()
    ref = {"$ref": "#/components/schemas/HTTPValidationError"}
    missing = [
        f"{method.upper()} {path}"
        for path, operations in schema["paths"].items()
        for method, operation in operations.items()
        if operation.get("responses", {})
        .get("422", {})
        .get("content", {})
        .get("application/json", {})
        .get("schema")
        != ref
    ]
    assert not missing, missing


def test_additional_identifier_item_documents_an_optional_replaces():
    """#848: the generated client takes the field from this schema."""
    item = app.openapi()["components"]["schemas"]["ObservationAdditionalIdentifier"]

    assert "replaces" in item["properties"]
    assert "replaces" not in item.get("required", [])


def test_observation_reason_code_is_an_enum_in_the_spec():
    """#882: the generated client carries ``reason_code`` as an enum, not a string."""
    schemas = app.openapi()["components"]["schemas"]
    prop = schemas["ObservationResponse"]["properties"]["reason_code"]
    refs = [b.get("$ref") for b in prop.get("anyOf", [prop])]
    assert "#/components/schemas/ObservationReasonCode" in refs
    codes = set(schemas["ObservationReasonCode"]["enum"])
    assert {"provenance_conflict", "invalid", "identifier_taken"} <= codes
    assert "source_key_mismatch" not in codes


def test_spec_names_the_provenance_gate_one_way():
    """#888: no schema description still names the gate's retired reason texts."""
    spec = json.dumps(app.openapi())
    assert "name_provenance_conflict" not in spec
    assert "source_key_mismatch" not in spec


def test_ownership_is_an_enum_on_both_details():
    """#882: the generated client carries ownership as an enum on both detail reads."""
    schemas = app.openapi()["components"]["schemas"]
    ref = "#/components/schemas/Ownership"
    assert schemas["AssignmentDetail"]["properties"]["ownership"]["$ref"] == ref
    assert schemas["OrgDetail"]["properties"]["parent_ownership"]["$ref"] == ref
    assert "ownership" in schemas["AssignmentDetail"]["required"]
    assert schemas["Ownership"]["enum"] == ["self", "other", "none", "dataset"]
