from http import HTTPStatus
from typing import Any

import httpx2

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.error_detail import ErrorDetail
from ...models.http_validation_error import HTTPValidationError
from ...models.person_email_lookup_request import PersonEmailLookupRequest
from ...models.person_email_lookup_response import PersonEmailLookupResponse
from ...types import Response


def _get_kwargs(
    *,
    body: PersonEmailLookupRequest,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}

    _kwargs: dict[str, Any] = {
        "method": "post",
        "url": "/api/v1/people/lookup-by-email",
    }

    _kwargs["json"] = body.to_dict()

    headers["Content-Type"] = "application/json"

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx2.Response
) -> ErrorDetail | HTTPValidationError | PersonEmailLookupResponse | None:
    if response.status_code == 200:
        response_200 = PersonEmailLookupResponse.from_dict(response.json())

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
) -> Response[ErrorDetail | HTTPValidationError | PersonEmailLookupResponse]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    *,
    client: AuthenticatedClient,
    body: PersonEmailLookupRequest,
) -> Response[ErrorDetail | HTTPValidationError | PersonEmailLookupResponse]:
    """Lookup People By Email

     Every active Person holding ``email`` as an email contact method (#875).

    Case-insensitive on the whole address; each Person once, ordered by id, with
    only its id and displayed name. A Person's addresses are served nowhere, so
    the scope is its own grant. An archived holder is left out. A merged-away
    Person holds nothing: the merge re-homed its addresses to the survivor.
    Never log the address.

    Args:
        body (PersonEmailLookupRequest): Body of ``POST /api/v1/people/lookup-by-email`` (#875).

            A body, never a query string: the access log writes the request line to the
            journal. ``email`` is normalised as storage normalises it; an invalid address
            is a 422, answered only to the caller who sent it.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ErrorDetail | HTTPValidationError | PersonEmailLookupResponse]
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
    body: PersonEmailLookupRequest,
) -> ErrorDetail | HTTPValidationError | PersonEmailLookupResponse | None:
    """Lookup People By Email

     Every active Person holding ``email`` as an email contact method (#875).

    Case-insensitive on the whole address; each Person once, ordered by id, with
    only its id and displayed name. A Person's addresses are served nowhere, so
    the scope is its own grant. An archived holder is left out. A merged-away
    Person holds nothing: the merge re-homed its addresses to the survivor.
    Never log the address.

    Args:
        body (PersonEmailLookupRequest): Body of ``POST /api/v1/people/lookup-by-email`` (#875).

            A body, never a query string: the access log writes the request line to the
            journal. ``email`` is normalised as storage normalises it; an invalid address
            is a 422, answered only to the caller who sent it.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ErrorDetail | HTTPValidationError | PersonEmailLookupResponse
    """

    return sync_detailed(
        client=client,
        body=body,
    ).parsed


async def asyncio_detailed(
    *,
    client: AuthenticatedClient,
    body: PersonEmailLookupRequest,
) -> Response[ErrorDetail | HTTPValidationError | PersonEmailLookupResponse]:
    """Lookup People By Email

     Every active Person holding ``email`` as an email contact method (#875).

    Case-insensitive on the whole address; each Person once, ordered by id, with
    only its id and displayed name. A Person's addresses are served nowhere, so
    the scope is its own grant. An archived holder is left out. A merged-away
    Person holds nothing: the merge re-homed its addresses to the survivor.
    Never log the address.

    Args:
        body (PersonEmailLookupRequest): Body of ``POST /api/v1/people/lookup-by-email`` (#875).

            A body, never a query string: the access log writes the request line to the
            journal. ``email`` is normalised as storage normalises it; an invalid address
            is a 422, answered only to the caller who sent it.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[ErrorDetail | HTTPValidationError | PersonEmailLookupResponse]
    """

    kwargs = _get_kwargs(
        body=body,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    *,
    client: AuthenticatedClient,
    body: PersonEmailLookupRequest,
) -> ErrorDetail | HTTPValidationError | PersonEmailLookupResponse | None:
    """Lookup People By Email

     Every active Person holding ``email`` as an email contact method (#875).

    Case-insensitive on the whole address; each Person once, ordered by id, with
    only its id and displayed name. A Person's addresses are served nowhere, so
    the scope is its own grant. An archived holder is left out. A merged-away
    Person holds nothing: the merge re-homed its addresses to the survivor.
    Never log the address.

    Args:
        body (PersonEmailLookupRequest): Body of ``POST /api/v1/people/lookup-by-email`` (#875).

            A body, never a query string: the access log writes the request line to the
            journal. ``email`` is normalised as storage normalises it; an invalid address
            is a 422, answered only to the caller who sent it.

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        ErrorDetail | HTTPValidationError | PersonEmailLookupResponse
    """

    return (
        await asyncio_detailed(
            client=client,
            body=body,
        )
    ).parsed
