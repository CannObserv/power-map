"""Wire contract of the Person email lookup (#875), no DB.

The address must never ride in a query string: uvicorn's access log writes the
request line, query included, to the journal. So the lookup is a POST with a
body, and ``searchPeople`` gains no ``email`` parameter.
"""

from src.api.main import app

LOOKUP = "/api/v1/people/lookup-by-email"


def _openapi() -> dict:
    return app.openapi()


def test_lookup_is_a_post_with_its_operation_id():
    op = _openapi()["paths"][LOOKUP]["post"]
    assert op["operationId"] == "lookupPeopleByEmail"
    assert "requestBody" in op


def test_lookup_takes_no_query_or_path_parameters():
    op = _openapi()["paths"][LOOKUP]["post"]
    assert [p for p in op.get("parameters", []) if p["in"] != "header"] == []


def test_people_search_has_no_email_parameter():
    params = _openapi()["paths"]["/api/v1/people/search"]["get"].get("parameters", [])
    assert "email" not in {p["name"] for p in params}


def test_lookup_answers_ids_and_display_names_only():
    schemas = _openapi()["components"]["schemas"]
    holder = schemas["PersonEmailHolder"]
    assert set(holder["properties"]) == {"id", "display_name"}
