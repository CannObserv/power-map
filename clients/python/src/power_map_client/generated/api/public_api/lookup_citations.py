from http import HTTPStatus
from typing import Any

import httpx2

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.citation_lookup_request import CitationLookupRequest
from ...models.citation_lookup_response import CitationLookupResponse
from ...models.error_detail import ErrorDetail
from ...models.http_validation_error import HTTPValidationError
from ...types import Response


def _get_kwargs(
    *,
    body: CitationLookupRequest,
) -> dict[str, Any]:
    headers: dict[str, Any] = {}

    _kwargs: dict[str, Any] = {
        "method": "post",
        "url": "/api/v1/citations/lookup",
    }

    _kwargs["json"] = body.to_dict()

    headers["Content-Type"] = "application/json"

    _kwargs["headers"] = headers
    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx2.Response
) -> CitationLookupResponse | ErrorDetail | HTTPValidationError | None:
    if response.status_code == 200:
        response_200 = CitationLookupResponse.from_dict(response.json())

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
) -> Response[CitationLookupResponse | ErrorDetail | HTTPValidationError]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    *,
    client: AuthenticatedClient,
    body: CitationLookupRequest,
) -> Response[CitationLookupResponse | ErrorDetail | HTTPValidationError]:
    """Lookup Citations Route

     Say, per item, whether that citation identity is held (#900).

    A producer checks a batch here before re-sending. It answers identity, not
    payload: ``cited`` means a re-send refines the active row, a no-op
    (``auto-attached``) only if ``title`` / ``excerpt`` / ``accessed_at`` are
    unchanged; ``retracted`` means a re-send changes nothing whatever its payload
    (anti-resurrection attaches to the archived row); ``absent`` means a re-send
    creates. Read-only, so it spends a **read** token.
    Identity is exact: an omitted ``field_name`` is the whole-entity citation. No
    existence check on the entity: an unknown id answers ``absent``, as the GET
    answers an empty list. Results in request order, duplicates answered each time.

    Args:
        body (CitationLookupRequest): Request body for POST /api/v1/citations/lookup (#900).

            Duplicates are answered each time, so results line up with ``items`` by
            position (unlike ``verify`` / ``orgs/batch-get``, which dedupe).

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[CitationLookupResponse | ErrorDetail | HTTPValidationError]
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
    body: CitationLookupRequest,
) -> CitationLookupResponse | ErrorDetail | HTTPValidationError | None:
    """Lookup Citations Route

     Say, per item, whether that citation identity is held (#900).

    A producer checks a batch here before re-sending. It answers identity, not
    payload: ``cited`` means a re-send refines the active row, a no-op
    (``auto-attached``) only if ``title`` / ``excerpt`` / ``accessed_at`` are
    unchanged; ``retracted`` means a re-send changes nothing whatever its payload
    (anti-resurrection attaches to the archived row); ``absent`` means a re-send
    creates. Read-only, so it spends a **read** token.
    Identity is exact: an omitted ``field_name`` is the whole-entity citation. No
    existence check on the entity: an unknown id answers ``absent``, as the GET
    answers an empty list. Results in request order, duplicates answered each time.

    Args:
        body (CitationLookupRequest): Request body for POST /api/v1/citations/lookup (#900).

            Duplicates are answered each time, so results line up with ``items`` by
            position (unlike ``verify`` / ``orgs/batch-get``, which dedupe).

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        CitationLookupResponse | ErrorDetail | HTTPValidationError
    """

    return sync_detailed(
        client=client,
        body=body,
    ).parsed


async def asyncio_detailed(
    *,
    client: AuthenticatedClient,
    body: CitationLookupRequest,
) -> Response[CitationLookupResponse | ErrorDetail | HTTPValidationError]:
    """Lookup Citations Route

     Say, per item, whether that citation identity is held (#900).

    A producer checks a batch here before re-sending. It answers identity, not
    payload: ``cited`` means a re-send refines the active row, a no-op
    (``auto-attached``) only if ``title`` / ``excerpt`` / ``accessed_at`` are
    unchanged; ``retracted`` means a re-send changes nothing whatever its payload
    (anti-resurrection attaches to the archived row); ``absent`` means a re-send
    creates. Read-only, so it spends a **read** token.
    Identity is exact: an omitted ``field_name`` is the whole-entity citation. No
    existence check on the entity: an unknown id answers ``absent``, as the GET
    answers an empty list. Results in request order, duplicates answered each time.

    Args:
        body (CitationLookupRequest): Request body for POST /api/v1/citations/lookup (#900).

            Duplicates are answered each time, so results line up with ``items`` by
            position (unlike ``verify`` / ``orgs/batch-get``, which dedupe).

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[CitationLookupResponse | ErrorDetail | HTTPValidationError]
    """

    kwargs = _get_kwargs(
        body=body,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    *,
    client: AuthenticatedClient,
    body: CitationLookupRequest,
) -> CitationLookupResponse | ErrorDetail | HTTPValidationError | None:
    """Lookup Citations Route

     Say, per item, whether that citation identity is held (#900).

    A producer checks a batch here before re-sending. It answers identity, not
    payload: ``cited`` means a re-send refines the active row, a no-op
    (``auto-attached``) only if ``title`` / ``excerpt`` / ``accessed_at`` are
    unchanged; ``retracted`` means a re-send changes nothing whatever its payload
    (anti-resurrection attaches to the archived row); ``absent`` means a re-send
    creates. Read-only, so it spends a **read** token.
    Identity is exact: an omitted ``field_name`` is the whole-entity citation. No
    existence check on the entity: an unknown id answers ``absent``, as the GET
    answers an empty list. Results in request order, duplicates answered each time.

    Args:
        body (CitationLookupRequest): Request body for POST /api/v1/citations/lookup (#900).

            Duplicates are answered each time, so results line up with ``items`` by
            position (unlike ``verify`` / ``orgs/batch-get``, which dedupe).

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        CitationLookupResponse | ErrorDetail | HTTPValidationError
    """

    return (
        await asyncio_detailed(
            client=client,
            body=body,
        )
    ).parsed
