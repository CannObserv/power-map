from http import HTTPStatus
from typing import Any
from urllib.parse import quote

import httpx2

from ... import errors
from ...client import AuthenticatedClient, Client
from ...models.embedding_batch_archive_response import EmbeddingBatchArchiveResponse
from ...models.entity_gone import EntityGone
from ...models.error_detail import ErrorDetail
from ...models.http_validation_error import HTTPValidationError
from ...types import UNSET, Response


def _get_kwargs(
    person_id: str,
    *,
    model_id: str,
    source_job_id: str,
) -> dict[str, Any]:

    params: dict[str, Any] = {}

    params["model_id"] = model_id

    params["source_job_id"] = source_job_id

    params = {k: v for k, v in params.items() if v is not UNSET and v is not None}

    _kwargs: dict[str, Any] = {
        "method": "delete",
        "url": "/api/v1/people/{person_id}/embeddings".format(
            person_id=quote(str(person_id), safe=""),
        ),
        "params": params,
    }

    return _kwargs


def _parse_response(
    *, client: AuthenticatedClient | Client, response: httpx2.Response
) -> EmbeddingBatchArchiveResponse | EntityGone | ErrorDetail | HTTPValidationError | None:
    if response.status_code == 200:
        response_200 = EmbeddingBatchArchiveResponse.from_dict(response.json())

        return response_200

    if response.status_code == 401:
        response_401 = ErrorDetail.from_dict(response.json())

        return response_401

    if response.status_code == 403:
        response_403 = ErrorDetail.from_dict(response.json())

        return response_403

    if response.status_code == 404:
        response_404 = ErrorDetail.from_dict(response.json())

        return response_404

    if response.status_code == 410:
        response_410 = EntityGone.from_dict(response.json())

        return response_410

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
) -> Response[EmbeddingBatchArchiveResponse | EntityGone | ErrorDetail | HTTPValidationError]:
    return Response(
        status_code=HTTPStatus(response.status_code),
        content=response.content,
        headers=response.headers,
        parsed=_parse_response(client=client, response=response),
    )


def sync_detailed(
    person_id: str,
    *,
    client: AuthenticatedClient,
    model_id: str,
    source_job_id: str,
) -> Response[EmbeddingBatchArchiveResponse | EntityGone | ErrorDetail | HTTPValidationError]:
    """Batch Soft Delete Embeddings

     Batch soft-delete all active embeddings for ``person_id`` matching ``source_job_id``.

    Every row under the job goes, whatever its ``source_ref`` (#972) — the
    no-ref row and every ref'd row alike.  Already-archived rows are skipped.
    Returns ``archived_count`` (may be 0).
    404 if the person does not exist or is archived; 410 if it was merged away
    or deleted (#982) — a merge moved its rows to ``merged_into`` (#979).

    Args:
        person_id (str):
        model_id (str):
        source_job_id (str):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[EmbeddingBatchArchiveResponse | EntityGone | ErrorDetail | HTTPValidationError]
    """

    kwargs = _get_kwargs(
        person_id=person_id,
        model_id=model_id,
        source_job_id=source_job_id,
    )

    response = client.get_httpx_client().request(
        **kwargs,
    )

    return _build_response(client=client, response=response)


def sync(
    person_id: str,
    *,
    client: AuthenticatedClient,
    model_id: str,
    source_job_id: str,
) -> EmbeddingBatchArchiveResponse | EntityGone | ErrorDetail | HTTPValidationError | None:
    """Batch Soft Delete Embeddings

     Batch soft-delete all active embeddings for ``person_id`` matching ``source_job_id``.

    Every row under the job goes, whatever its ``source_ref`` (#972) — the
    no-ref row and every ref'd row alike.  Already-archived rows are skipped.
    Returns ``archived_count`` (may be 0).
    404 if the person does not exist or is archived; 410 if it was merged away
    or deleted (#982) — a merge moved its rows to ``merged_into`` (#979).

    Args:
        person_id (str):
        model_id (str):
        source_job_id (str):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        EmbeddingBatchArchiveResponse | EntityGone | ErrorDetail | HTTPValidationError
    """

    return sync_detailed(
        person_id=person_id,
        client=client,
        model_id=model_id,
        source_job_id=source_job_id,
    ).parsed


async def asyncio_detailed(
    person_id: str,
    *,
    client: AuthenticatedClient,
    model_id: str,
    source_job_id: str,
) -> Response[EmbeddingBatchArchiveResponse | EntityGone | ErrorDetail | HTTPValidationError]:
    """Batch Soft Delete Embeddings

     Batch soft-delete all active embeddings for ``person_id`` matching ``source_job_id``.

    Every row under the job goes, whatever its ``source_ref`` (#972) — the
    no-ref row and every ref'd row alike.  Already-archived rows are skipped.
    Returns ``archived_count`` (may be 0).
    404 if the person does not exist or is archived; 410 if it was merged away
    or deleted (#982) — a merge moved its rows to ``merged_into`` (#979).

    Args:
        person_id (str):
        model_id (str):
        source_job_id (str):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        Response[EmbeddingBatchArchiveResponse | EntityGone | ErrorDetail | HTTPValidationError]
    """

    kwargs = _get_kwargs(
        person_id=person_id,
        model_id=model_id,
        source_job_id=source_job_id,
    )

    response = await client.get_async_httpx_client().request(**kwargs)

    return _build_response(client=client, response=response)


async def asyncio(
    person_id: str,
    *,
    client: AuthenticatedClient,
    model_id: str,
    source_job_id: str,
) -> EmbeddingBatchArchiveResponse | EntityGone | ErrorDetail | HTTPValidationError | None:
    """Batch Soft Delete Embeddings

     Batch soft-delete all active embeddings for ``person_id`` matching ``source_job_id``.

    Every row under the job goes, whatever its ``source_ref`` (#972) — the
    no-ref row and every ref'd row alike.  Already-archived rows are skipped.
    Returns ``archived_count`` (may be 0).
    404 if the person does not exist or is archived; 410 if it was merged away
    or deleted (#982) — a merge moved its rows to ``merged_into`` (#979).

    Args:
        person_id (str):
        model_id (str):
        source_job_id (str):

    Raises:
        errors.UnexpectedStatus: If the server returns an undocumented status code and Client.raise_on_unexpected_status is True.
        httpx2.TimeoutException: If the request takes longer than Client.timeout.

    Returns:
        EmbeddingBatchArchiveResponse | EntityGone | ErrorDetail | HTTPValidationError
    """

    return (
        await asyncio_detailed(
            person_id=person_id,
            client=client,
            model_id=model_id,
            source_job_id=source_job_id,
        )
    ).parsed
