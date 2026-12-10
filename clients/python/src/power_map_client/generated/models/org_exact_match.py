from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.org_exact_match_field import OrgExactMatchField
from ..types import UNSET, Unset

T = TypeVar("T", bound="OrgExactMatch")


@_attrs_define
class OrgExactMatch:
    """The stored name or acronym that a search's ``q`` named exactly (#1001).

    Exact means equal after both sides are lowercased, trimmed and have each
    whitespace run collapsed to one space; punctuation still counts. ``value``
    is the stored string, as written. ``name_type`` is the name's type (legal,
    dba, former) and null for an acronym.

        Attributes:
            field (OrgExactMatchField):
            value (str):
            is_canonical (bool):
            name_type (None | str | Unset):
    """

    field: OrgExactMatchField
    value: str
    is_canonical: bool
    name_type: None | str | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        field = self.field.value

        value = self.value

        is_canonical = self.is_canonical

        name_type: None | str | Unset
        if isinstance(self.name_type, Unset):
            name_type = UNSET
        else:
            name_type = self.name_type

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "field": field,
                "value": value,
                "is_canonical": is_canonical,
            }
        )
        if name_type is not UNSET:
            field_dict["name_type"] = name_type

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        field = OrgExactMatchField(d.pop("field"))

        value = d.pop("value")

        is_canonical = d.pop("is_canonical")

        def _parse_name_type(data: object) -> None | str | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(None | str | Unset, data)

        name_type = _parse_name_type(d.pop("name_type", UNSET))

        org_exact_match = cls(
            field=field,
            value=value,
            is_canonical=is_canonical,
            name_type=name_type,
        )

        org_exact_match.additional_properties = d
        return org_exact_match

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
