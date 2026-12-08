from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..types import UNSET, Unset

T = TypeVar("T", bound="RoleTitleCheckItem")


@_attrs_define
class RoleTitleCheckItem:
    """One (organization, title) pair to check (#987), as a plain role create would send it.

    ``role_type`` is optional and given as the create would give it: a typed
    create is never listed in Type review. There is no ``jurisdiction_id``: a
    jurisdictional role matches on its structural key, not its title.

        Attributes:
            organization_id (str):
            title (str): As the create would send it. Empty answers `reject`.
            role_type (None | str | Unset): A `role_types` slug, or omit.
    """

    organization_id: str
    title: str
    role_type: None | str | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        organization_id = self.organization_id

        title = self.title

        role_type: None | str | Unset
        if isinstance(self.role_type, Unset):
            role_type = UNSET
        else:
            role_type = self.role_type

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "organization_id": organization_id,
                "title": title,
            }
        )
        if role_type is not UNSET:
            field_dict["role_type"] = role_type

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        organization_id = d.pop("organization_id")

        title = d.pop("title")

        def _parse_role_type(data: object) -> None | str | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(None | str | Unset, data)

        role_type = _parse_role_type(d.pop("role_type", UNSET))

        role_title_check_item = cls(
            organization_id=organization_id,
            title=title,
            role_type=role_type,
        )

        role_title_check_item.additional_properties = d
        return role_title_check_item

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
