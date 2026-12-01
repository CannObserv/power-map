from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="CitationLookupItem")


@_attrs_define
class CitationLookupItem:
    """One citation identity to look up (#900): ``(entity_type, entity_id, field_name, url)``.

    An omitted ``field_name`` means the whole-entity citation (NULL), not "any
    field": the item names exactly the row a re-send would hit.

        Attributes:
            entity_type (str): One of: `entity_event`, `jurisdiction`, `organization`, `person`, `person_name`, `role`,
                `role_assignment`.
            entity_id (str):
            url (str): Matched exactly, as stored.
            field_name (None | str | Unset): Omit for the whole-entity citation. Otherwise a field citable on `entity_type`;
                any other value fails the whole call with 422.
    """

    entity_type: str
    entity_id: str
    url: str
    field_name: None | str | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        entity_type = self.entity_type

        entity_id = self.entity_id

        url = self.url

        field_name: None | str | Unset
        if isinstance(self.field_name, Unset):
            field_name = UNSET
        else:
            field_name = self.field_name

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "entity_type": entity_type,
                "entity_id": entity_id,
                "url": url,
            }
        )
        if field_name is not UNSET:
            field_dict["field_name"] = field_name

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        entity_type = d.pop("entity_type")

        entity_id = d.pop("entity_id")

        url = d.pop("url")

        def _parse_field_name(data: object) -> None | str | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(None | str | Unset, data)

        field_name = _parse_field_name(d.pop("field_name", UNSET))

        citation_lookup_item = cls(
            entity_type=entity_type,
            entity_id=entity_id,
            url=url,
            field_name=field_name,
        )

        citation_lookup_item.additional_properties = d
        return citation_lookup_item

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
