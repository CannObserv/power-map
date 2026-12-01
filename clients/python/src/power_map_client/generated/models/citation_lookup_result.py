from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.citation_lookup_result_outcome import CitationLookupResultOutcome

T = TypeVar("T", bound="CitationLookupResult")


@_attrs_define
class CitationLookupResult:
    """Whether one identity is cited (#900); the item's identity is echoed back.

    ``cited``: an active row holds it. ``retracted``: only archived rows do, and a
    re-send would quietly attach to the newest (``auto-attached`` with
    ``attached_archived``, #477). ``absent``: no row, or an entity id Power Map
    does not hold. ``citation_id`` is the matched row, null iff ``absent``.

        Attributes:
            entity_type (str):
            entity_id (str):
            url (str):
            field_name (None | str):
            outcome (CitationLookupResultOutcome):
            citation_id (None | str):
    """

    entity_type: str
    entity_id: str
    url: str
    field_name: None | str
    outcome: CitationLookupResultOutcome
    citation_id: None | str
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        entity_type = self.entity_type

        entity_id = self.entity_id

        url = self.url

        field_name: None | str
        field_name = self.field_name

        outcome = self.outcome.value

        citation_id: None | str
        citation_id = self.citation_id

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "entity_type": entity_type,
                "entity_id": entity_id,
                "url": url,
                "field_name": field_name,
                "outcome": outcome,
                "citation_id": citation_id,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        entity_type = d.pop("entity_type")

        entity_id = d.pop("entity_id")

        url = d.pop("url")

        def _parse_field_name(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        field_name = _parse_field_name(d.pop("field_name"))

        outcome = CitationLookupResultOutcome(d.pop("outcome"))

        def _parse_citation_id(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        citation_id = _parse_citation_id(d.pop("citation_id"))

        citation_lookup_result = cls(
            entity_type=entity_type,
            entity_id=entity_id,
            url=url,
            field_name=field_name,
            outcome=outcome,
            citation_id=citation_id,
        )

        citation_lookup_result.additional_properties = d
        return citation_lookup_result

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
