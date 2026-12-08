from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar

from attrs import define as _attrs_define
from attrs import field as _attrs_field

if TYPE_CHECKING:
    from ..models.role_title_check_item import RoleTitleCheckItem


T = TypeVar("T", bound="RoleTitleCheckRequest")


@_attrs_define
class RoleTitleCheckRequest:
    """Request body for POST /api/v1/roles/title-check (#987).

    Duplicates are answered each time, so results line up with ``items`` by position.

        Attributes:
            items (list[RoleTitleCheckItem]): Pairs to check, 1–500.
    """

    items: list[RoleTitleCheckItem]
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        items = []
        for items_item_data in self.items:
            items_item = items_item_data.to_dict()
            items.append(items_item)

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "items": items,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.role_title_check_item import RoleTitleCheckItem  # noqa: PLC0415

        d = dict(src_dict)
        items = []
        _items = d.pop("items")
        for items_item_data in _items:
            items_item = RoleTitleCheckItem.from_dict(items_item_data)

            items.append(items_item)

        role_title_check_request = cls(
            items=items,
        )

        role_title_check_request.additional_properties = d
        return role_title_check_request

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
