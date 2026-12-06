from __future__ import annotations

import datetime
from collections.abc import Mapping
from typing import Any, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

T = TypeVar("T", bound="EmbeddingListItem")


@_attrs_define
class EmbeddingListItem:
    """Single row in an embedding listing response.

    Attributes:
        embedding_id (str):
        model_id (str):
        source_job_id (str):
        source_segment (int):
        source_ref (None | str):
        recorded_at (datetime.datetime):
        activity_ms (int):
        archived_at (datetime.datetime | None):
        created_at (datetime.datetime):
    """

    embedding_id: str
    model_id: str
    source_job_id: str
    source_segment: int
    source_ref: None | str
    recorded_at: datetime.datetime
    activity_ms: int
    archived_at: datetime.datetime | None
    created_at: datetime.datetime
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        embedding_id = self.embedding_id

        model_id = self.model_id

        source_job_id = self.source_job_id

        source_segment = self.source_segment

        source_ref: None | str
        source_ref = self.source_ref

        recorded_at = self.recorded_at.isoformat()

        activity_ms = self.activity_ms

        archived_at: None | str
        if isinstance(self.archived_at, datetime.datetime):
            archived_at = self.archived_at.isoformat()
        else:
            archived_at = self.archived_at

        created_at = self.created_at.isoformat()

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "embedding_id": embedding_id,
                "model_id": model_id,
                "source_job_id": source_job_id,
                "source_segment": source_segment,
                "source_ref": source_ref,
                "recorded_at": recorded_at,
                "activity_ms": activity_ms,
                "archived_at": archived_at,
                "created_at": created_at,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        embedding_id = d.pop("embedding_id")

        model_id = d.pop("model_id")

        source_job_id = d.pop("source_job_id")

        source_segment = d.pop("source_segment")

        def _parse_source_ref(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        source_ref = _parse_source_ref(d.pop("source_ref"))

        recorded_at = datetime.datetime.fromisoformat(d.pop("recorded_at"))

        activity_ms = d.pop("activity_ms")

        def _parse_archived_at(data: object) -> datetime.datetime | None:
            if data is None:
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                archived_at_type_0 = datetime.datetime.fromisoformat(data)

                return archived_at_type_0
            except (TypeError, ValueError, AttributeError, KeyError):
                pass
            return cast(datetime.datetime | None, data)

        archived_at = _parse_archived_at(d.pop("archived_at"))

        created_at = datetime.datetime.fromisoformat(d.pop("created_at"))

        embedding_list_item = cls(
            embedding_id=embedding_id,
            model_id=model_id,
            source_job_id=source_job_id,
            source_segment=source_segment,
            source_ref=source_ref,
            recorded_at=recorded_at,
            activity_ms=activity_ms,
            archived_at=archived_at,
            created_at=created_at,
        )

        embedding_list_item.additional_properties = d
        return embedding_list_item

    @property
    def additional_keys(self) -> list[str]:
        return list(self.additional_properties.keys())

    def __getitem__(self, key: str) -> Any:
        return self.additional_properties[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.additional_properties[key] = value

    def __delitem__(self, key: str) -> None:
        del self.additional_properties[key]

    def __contains__(self, key: str) -> bool:
        return key in self.additional_properties
