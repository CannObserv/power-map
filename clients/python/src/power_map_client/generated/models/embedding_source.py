from __future__ import annotations

import datetime
from collections.abc import Mapping
from typing import Any, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="EmbeddingSource")


@_attrs_define
class EmbeddingSource:
    """Source provenance for a voice embedding observation.

    ``(service, job_id, segment, ref)`` plus the person is the provenance key.
    ``ref`` (#972) is an optional sub-key, opaque to Power Map, that lets one
    segment hold several embeddings of one person (e.g. ``span:<digest>``,
    ``atom:<label>``). Omitted or null is one slot of its own: a writer that
    never sends a ref sees the pre-#972 key.

        Attributes:
            service (str):
            job_id (str):
            segment (int):
            recorded_at (datetime.datetime):
            ref (None | str | Unset): Optional provenance sub-key (#972): 1-64 characters, ASCII letters, digits and `:_.-`,
                starting with a letter or digit.
    """

    service: str
    job_id: str
    segment: int
    recorded_at: datetime.datetime
    ref: None | str | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        service = self.service

        job_id = self.job_id

        segment = self.segment

        recorded_at = self.recorded_at.isoformat()

        ref: None | str | Unset
        if isinstance(self.ref, Unset):
            ref = UNSET
        else:
            ref = self.ref

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "service": service,
                "job_id": job_id,
                "segment": segment,
                "recorded_at": recorded_at,
            }
        )
        if ref is not UNSET:
            field_dict["ref"] = ref

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        service = d.pop("service")

        job_id = d.pop("job_id")

        segment = d.pop("segment")

        recorded_at = datetime.datetime.fromisoformat(d.pop("recorded_at"))

        def _parse_ref(data: object) -> None | str | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(None | str | Unset, data)

        ref = _parse_ref(d.pop("ref", UNSET))

        embedding_source = cls(
            service=service,
            job_id=job_id,
            segment=segment,
            recorded_at=recorded_at,
            ref=ref,
        )

        embedding_source.additional_properties = d
        return embedding_source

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
