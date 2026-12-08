from http import HTTPStatus
from typing import Any

import httpx2

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.error_detail import ErrorDetail
from ...models.http_validation_error import HTTPValidationError
from ...models.role_title_check_request import RoleTitleCheckRequest
from ...models.role_title_check_response import RoleTitleCheckResponse
from ...types import Response


def _get_kwargs(
    *,
    body: RoleTitleCheckRequest,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}

    _kwargs: dict[str, Any] = {
        "method": "post",
        "url": "/api/v1/roles/title-check",
    }

    _kwargs["json"] = body.to_dict()

    headers["Content-Type"] = "application/json"

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx2.Response
) -> ErrorDetail | HTTPValidationError | RoleTitleCheckResponse | None:
    if response.status_code == 200:
        response_200 = RoleTitleCheckResponse.from_dict(response.json())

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
) -> Response[ErrorDetail | HTTPValidationError | RoleTitleCheckResponse]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    *,
    client: AuthenticatedClient,
    body: RoleTitleCheckRequest,
) -> Response[ErrorDetail | HTTPValidationError | RoleTitleCheckResponse]:
    """Check Role Titles

     Say, per item, how Power Map reads a role title and what a create would do (#987).

    For a producer to call before it sends ``POST /roles/observations``: ``parts``
    names the offices of a double title, ``on_create`` what a plain role create
    of that title at that organization would do (``accept``, ``flag``, ``reject``
    or ``exists``). Built from the create's own checks, so a producer encodes
    none of Power Map's criteria. Read-only, any key, a **read** token. Results
    in request order, duplicates answered each time (computed once). Each
    distinct item costs a few queries in turn, so a large batch takes seconds.

    Args:
        body (RoleTitleCheckRequest): Request body for POST /api/v1/roles/title-check (#987).

            Duplicates are answered each time, so results line up with ``items`` by position.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ErrorDetail | HTTPValidationError | RoleTitleCheckResponse]
    """

    kwargs = _get_kwargs(
        body=body,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    *,
    client: AuthenticatedClient,
    body: RoleTitleCheckRequest,
) -> ErrorDetail | HTTPValidationError | RoleTitleCheckResponse | None:
    """Check Role Titles

     Say, per item, how Power Map reads a role title and what a create would do (#987).

    For a producer to call before it sends ``POST /roles/observations``: ``parts``
    names the offices of a double title, ``on_create`` what a plain role create
    of that title at that organization would do (``accept``, ``flag``, ``reject``
    or ``exists``). Built from the create's own checks, so a producer encodes
    none of Power Map's criteria. Read-only, any key, a **read** token. Results
    in request order, duplicates answered each time (computed once). Each
    distinct item costs a few queries in turn, so a large batch takes seconds.

    Args:
        body (RoleTitleCheckRequest): Request body for POST /api/v1/roles/title-check (#987).

            Duplicates are answered each time, so results line up with ``items`` by position.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ErrorDetail | HTTPValidationError | RoleTitleCheckResponse
    """

    return sync_detailed(
        client=client,
        body=body,
    ).parsed


async def asyncio_detailed(
    *,
    client: AuthenticatedClient,
    body: RoleTitleCheckRequest,
) -> Response[ErrorDetail | HTTPValidationError | RoleTitleCheckResponse]:
    """Check Role Titles

     Say, per item, how Power Map reads a role title and what a create would do (#987).

    For a producer to call before it sends ``POST /roles/observations``: ``parts``
    names the offices of a double title, ``on_create`` what a plain role create
    of that title at that organization would do (``accept``, ``flag``, ``reject``
    or ``exists``). Built from the create's own checks, so a producer encodes
    none of Power Map's criteria. Read-only, any key, a **read** token. Results
    in request order, duplicates answered each time (computed once). Each
    distinct item costs a few queries in turn, so a large batch takes seconds.

    Args:
        body (RoleTitleCheckRequest): Request body for POST /api/v1/roles/title-check (#987).

            Duplicates are answered each time, so results line up with ``items`` by position.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ErrorDetail | HTTPValidationError | RoleTitleCheckResponse]
    """

    kwargs = _get_kwargs(
        body=body,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    *,
    client: AuthenticatedClient,
    body: RoleTitleCheckRequest,
) -> ErrorDetail | HTTPValidationError | RoleTitleCheckResponse | None:
    """Check Role Titles

     Say, per item, how Power Map reads a role title and what a create would do (#987).

    For a producer to call before it sends ``POST /roles/observations``: ``parts``
    names the offices of a double title, ``on_create`` what a plain role create
    of that title at that organization would do (``accept``, ``flag``, ``reject``
    or ``exists``). Built from the create's own checks, so a producer encodes
    none of Power Map's criteria. Read-only, any key, a **read** token. Results
    in request order, duplicates answered each time (computed once). Each
    distinct item costs a few queries in turn, so a large batch takes seconds.

    Args:
        body (RoleTitleCheckRequest): Request body for POST /api/v1/roles/title-check (#987).

            Duplicates are answered each time, so results line up with ``items`` by position.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ErrorDetail | HTTPValidationError | RoleTitleCheckResponse
    """

    return (
        await asyncio_detailed(
            client=client,
            body=body,
        )
    ).parsed
