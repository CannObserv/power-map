from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.observation_reason_code import ObservationReasonCode
from ..models.role_title_check_result_on_create import RoleTitleCheckResultOnCreate

T = TypeVar("T", bound="RoleTitleCheckResult")


@_attrs_define
class RoleTitleCheckResult:
    """What a plain role create of one item would do (#987); the item is echoed back.

    ``parts``: the offices the title names, in order, when Power Map reads it as
    a double role, else null, whatever ``on_create`` is. ``on_create``:

    - ``reject``: the create is refused; ``reason_code`` is its own code.
    - ``exists``: an active role on the org holds the title (any case); the create
      attaches to ``role_id`` and creates nothing (a typed one fills an untyped
      role's type, #266).
    - ``flag``: the create makes a role Type review lists at once as a Double role.
    - ``accept``: the create makes a role; nothing lists it as a Double role.

    ``role_id`` is set iff ``exists``; ``reason_code`` iff ``reject``.

        Attributes:
            organization_id (str):
            title (str):
            role_type (None | str):
            parts (list[str] | None):
            on_create (RoleTitleCheckResultOnCreate):
            role_id (None | str):
            reason_code (None | ObservationReasonCode):
    """

    organization_id: str
    title: str
    role_type: None | str
    parts: list[str] | None
    on_create: RoleTitleCheckResultOnCreate
    role_id: None | str
    reason_code: None | ObservationReasonCode
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        organization_id = self.organization_id

        title = self.title

        role_type: None | str
        role_type = self.role_type

        parts: list[str] | None
        if isinstance(self.parts, list):
            parts = self.parts

        else:
            parts = self.parts

        on_create = self.on_create.value

        role_id: None | str
        role_id = self.role_id

        reason_code: None | str
        if isinstance(self.reason_code, ObservationReasonCode):
            reason_code = self.reason_code.value
        else:
            reason_code = self.reason_code

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update(
            {
                "organization_id": organization_id,
                "title": title,
                "role_type": role_type,
                "parts": parts,
                "on_create": on_create,
                "role_id": role_id,
                "reason_code": reason_code,
            }
        )

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        d = dict(src_dict)
        organization_id = d.pop("organization_id")

        title = d.pop("title")

        def _parse_role_type(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        role_type = _parse_role_type(d.pop("role_type"))

        def _parse_parts(data: object) -> list[str] | None:
            if data is None:
                return data
            try:
                if not isinstance(data, list):
                    raise TypeError()
                parts_type_0 = cast(list[str], data)

                return parts_type_0
            except (TypeError, ValueError, AttributeError, KeyError):
                pass
            return cast(list[str] | None, data)

        parts = _parse_parts(d.pop("parts"))

        on_create = RoleTitleCheckResultOnCreate(d.pop("on_create"))

        def _parse_role_id(data: object) -> None | str:
            if data is None:
                return data
            return cast(None | str, data)

        role_id = _parse_role_id(d.pop("role_id"))

        def _parse_reason_code(data: object) -> None | ObservationReasonCode:
            if data is None:
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                reason_code_type_0 = ObservationReasonCode(data)

                return reason_code_type_0
            except (TypeError, ValueError, AttributeError, KeyError):
                pass
            return cast(None | ObservationReasonCode, data)

        reason_code = _parse_reason_code(d.pop("reason_code"))

        role_title_check_result = cls(
            organization_id=organization_id,
            title=title,
            role_type=role_type,
            parts=parts,
            on_create=on_create,
            role_id=role_id,
            reason_code=reason_code,
        )

        role_title_check_result.additional_properties = d
        return role_title_check_result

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
