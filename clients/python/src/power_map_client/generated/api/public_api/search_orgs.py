from http import HTTPStatus
from typing import Any

import httpx2

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.error_detail import ErrorDetail
from ...models.http_validation_error import HTTPValidationError
from ...models.org_search_response import OrgSearchResponse
from ...types import UNSET, Response, Unset


def _get_kwargs(
    *,
    q: str | Unset = "",
    limit: int | Unset = 10,
    offset: int | Unset = 0,
    include_archived: bool | Unset = False,
    active: bool | None | Unset = UNSET,
    jurisdiction: None | str | Unset = UNSET,
    identifier_type: None | str | Unset = UNSET,
    identifier_value: None | str | Unset = UNSET,
) -> dict[str, Any]:

    params: dict[str, Any] = {}

    params["q"] = q

    params["limit"] = limit

    params["offset"] = offset

    params["include_archived"] = include_archived

    json_active: bool | None | Unset
    if isinstance(active, Unset):
        json_active = UNSET
    else:
        json_active = active
    params["active"] = json_active

    json_jurisdiction: None | str | Unset
    if isinstance(jurisdiction, Unset):
        json_jurisdiction = UNSET
    else:
        json_jurisdiction = jurisdiction
    params["jurisdiction"] = json_jurisdiction

    json_identifier_type: None | str | Unset
    if isinstance(identifier_type, Unset):
        json_identifier_type = UNSET
    else:
        json_identifier_type = identifier_type
    params["identifier_type"] = json_identifier_type

    json_identifier_value: None | str | Unset
    if isinstance(identifier_value, Unset):
        json_identifier_value = UNSET
    else:
        json_identifier_value = identifier_value
    params["identifier_value"] = json_identifier_value

    params = {k: v for k, v in params.items() if v is not UNSET and v is not None}

    _kwargs: dict[str, Any] = {
        "method": "get",
        "url": "/api/v1/orgs/search",
        "params": params,
    }

    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx2.Response
) -> ErrorDetail | HTTPValidationError | OrgSearchResponse | None:
    if response.status_code == 200:
        response_200 = OrgSearchResponse.from_dict(response.json())

        return response_200

    if response.status_code == 401:
        response_401 = ErrorDetail.from_dict(response.json())

        return response_401

    if response.status_code == 403:
        response_403 = ErrorDetail.from_dict(response.json())

        return response_403

    if response.status_code == 422:
        response_422 = HTTPValidationError.from_dict(response.json())

        return response_422

    if response.status_code == 429:
        response_429 = ErrorDetail.from_dict(response.json())

        return response_429

    if client.raise_on_unexpected_status:
        raise errors.UnexpectedStatus(response.status_code, response.content)
    else:
        return None


def _build_response(
    *, client: AuthenticatedClient | Client, response: httpx2.Response
) -> Response[ErrorDetail | HTTPValidationError | OrgSearchResponse]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    *,
    client: AuthenticatedClient,
    q: str | Unset = "",
    limit: int | Unset = 10,
    offset: int | Unset = 0,
    include_archived: bool | Unset = False,
    active: bool | None | Unset = UNSET,
    jurisdiction: None | str | Unset = UNSET,
    identifier_type: None | str | Unset = UNSET,
    identifier_value: None | str | Unset = UNSET,
) -> Response[ErrorDetail | HTTPValidationError | OrgSearchResponse]:
    """Search Orgs

     Search organizations by name, acronym, or name variant.

    Parameter precedence (first match wins, others ignored):
    1. identifier_type + identifier_value — every org holding that identifier, ordered by
       id and paginated by limit and offset (#811). Identifiers are not unique: more
       than one holder (count > 1, or has_more) is a duplicate link, and an archived
       holder shows only with include_archived=true.
    2. jurisdiction (slug or ULID) — filters to orgs with a governing affiliation; q further
       narrows as in 3 when provided.
    3. q alone — full-text search over names, acronyms and notes, the last token
       matching as a prefix (#316); not substring.

    Each result's ``exact_match`` names the stored name or acronym that q equals
    (case and whitespace aside), or is null; exact hits sort first (#1001).

    Each result carries ``active`` (#240). The ``active`` filter (#1048) keeps only
    orgs whose flag equals it, in every mode; omitted, it filters nothing. It is not
    a mode of its own, and orthogonal to ``include_archived``.

    Args:
        q (str | Unset):  Default: ''.
        limit (int | Unset):  Default: 10.
        offset (int | Unset):  Default: 0.
        include_archived (bool | Unset):  Default: False.
        active (bool | None | Unset):
        jurisdiction (None | str | Unset):
        identifier_type (None | str | Unset):
        identifier_value (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ErrorDetail | HTTPValidationError | OrgSearchResponse]
    """

    kwargs = _get_kwargs(
        q=q,
        limit=limit,
        offset=offset,
        include_archived=include_archived,
        active=active,
        jurisdiction=jurisdiction,
        identifier_type=identifier_type,
        identifier_value=identifier_value,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    *,
    client: AuthenticatedClient,
    q: str | Unset = "",
    limit: int | Unset = 10,
    offset: int | Unset = 0,
    include_archived: bool | Unset = False,
    active: bool | None | Unset = UNSET,
    jurisdiction: None | str | Unset = UNSET,
    identifier_type: None | str | Unset = UNSET,
    identifier_value: None | str | Unset = UNSET,
) -> ErrorDetail | HTTPValidationError | OrgSearchResponse | None:
    """Search Orgs

     Search organizations by name, acronym, or name variant.

    Parameter precedence (first match wins, others ignored):
    1. identifier_type + identifier_value — every org holding that identifier, ordered by
       id and paginated by limit and offset (#811). Identifiers are not unique: more
       than one holder (count > 1, or has_more) is a duplicate link, and an archived
       holder shows only with include_archived=true.
    2. jurisdiction (slug or ULID) — filters to orgs with a governing affiliation; q further
       narrows as in 3 when provided.
    3. q alone — full-text search over names, acronyms and notes, the last token
       matching as a prefix (#316); not substring.

    Each result's ``exact_match`` names the stored name or acronym that q equals
    (case and whitespace aside), or is null; exact hits sort first (#1001).

    Each result carries ``active`` (#240). The ``active`` filter (#1048) keeps only
    orgs whose flag equals it, in every mode; omitted, it filters nothing. It is not
    a mode of its own, and orthogonal to ``include_archived``.

    Args:
        q (str | Unset):  Default: ''.
        limit (int | Unset):  Default: 10.
        offset (int | Unset):  Default: 0.
        include_archived (bool | Unset):  Default: False.
        active (bool | None | Unset):
        jurisdiction (None | str | Unset):
        identifier_type (None | str | Unset):
        identifier_value (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ErrorDetail | HTTPValidationError | OrgSearchResponse
    """

    return sync_detailed(
        client=client,
        q=q,
        limit=limit,
        offset=offset,
        include_archived=include_archived,
        active=active,
        jurisdiction=jurisdiction,
        identifier_type=identifier_type,
        identifier_value=identifier_value,
    ).parsed


async def asyncio_detailed(
    *,
    client: AuthenticatedClient,
    q: str | Unset = "",
    limit: int | Unset = 10,
    offset: int | Unset = 0,
    include_archived: bool | Unset = False,
    active: bool | None | Unset = UNSET,
    jurisdiction: None | str | Unset = UNSET,
    identifier_type: None | str | Unset = UNSET,
    identifier_value: None | str | Unset = UNSET,
) -> Response[ErrorDetail | HTTPValidationError | OrgSearchResponse]:
    """Search Orgs

     Search organizations by name, acronym, or name variant.

    Parameter precedence (first match wins, others ignored):
    1. identifier_type + identifier_value — every org holding that identifier, ordered by
       id and paginated by limit and offset (#811). Identifiers are not unique: more
       than one holder (count > 1, or has_more) is a duplicate link, and an archived
       holder shows only with include_archived=true.
    2. jurisdiction (slug or ULID) — filters to orgs with a governing affiliation; q further
       narrows as in 3 when provided.
    3. q alone — full-text search over names, acronyms and notes, the last token
       matching as a prefix (#316); not substring.

    Each result's ``exact_match`` names the stored name or acronym that q equals
    (case and whitespace aside), or is null; exact hits sort first (#1001).

    Each result carries ``active`` (#240). The ``active`` filter (#1048) keeps only
    orgs whose flag equals it, in every mode; omitted, it filters nothing. It is not
    a mode of its own, and orthogonal to ``include_archived``.

    Args:
        q (str | Unset):  Default: ''.
        limit (int | Unset):  Default: 10.
        offset (int | Unset):  Default: 0.
        include_archived (bool | Unset):  Default: False.
        active (bool | None | Unset):
        jurisdiction (None | str | Unset):
        identifier_type (None | str | Unset):
        identifier_value (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ErrorDetail | HTTPValidationError | OrgSearchResponse]
    """

    kwargs = _get_kwargs(
        q=q,
        limit=limit,
        offset=offset,
        include_archived=include_archived,
        active=active,
        jurisdiction=jurisdiction,
        identifier_type=identifier_type,
        identifier_value=identifier_value,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    *,
    client: AuthenticatedClient,
    q: str | Unset = "",
    limit: int | Unset = 10,
    offset: int | Unset = 0,
    include_archived: bool | Unset = False,
    active: bool | None | Unset = UNSET,
    jurisdiction: None | str | Unset = UNSET,
    identifier_type: None | str | Unset = UNSET,
    identifier_value: None | str | Unset = UNSET,
) -> ErrorDetail | HTTPValidationError | OrgSearchResponse | None:
    """Search Orgs

     Search organizations by name, acronym, or name variant.

    Parameter precedence (first match wins, others ignored):
    1. identifier_type + identifier_value — every org holding that identifier, ordered by
       id and paginated by limit and offset (#811). Identifiers are not unique: more
       than one holder (count > 1, or has_more) is a duplicate link, and an archived
       holder shows only with include_archived=true.
    2. jurisdiction (slug or ULID) — filters to orgs with a governing affiliation; q further
       narrows as in 3 when provided.
    3. q alone — full-text search over names, acronyms and notes, the last token
       matching as a prefix (#316); not substring.

    Each result's ``exact_match`` names the stored name or acronym that q equals
    (case and whitespace aside), or is null; exact hits sort first (#1001).

    Each result carries ``active`` (#240). The ``active`` filter (#1048) keeps only
    orgs whose flag equals it, in every mode; omitted, it filters nothing. It is not
    a mode of its own, and orthogonal to ``include_archived``.

    Args:
        q (str | Unset):  Default: ''.
        limit (int | Unset):  Default: 10.
        offset (int | Unset):  Default: 0.
        include_archived (bool | Unset):  Default: False.
        active (bool | None | Unset):
        jurisdiction (None | str | Unset):
        identifier_type (None | str | Unset):
        identifier_value (None | str | Unset):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ErrorDetail | HTTPValidationError | OrgSearchResponse
    """

    return (
        await asyncio_detailed(
            client=client,
            q=q,
            limit=limit,
            offset=offset,
            include_archived=include_archived,
            active=active,
            jurisdiction=jurisdiction,
            identifier_type=identifier_type,
            identifier_value=identifier_value,
        )
    ).parsed
