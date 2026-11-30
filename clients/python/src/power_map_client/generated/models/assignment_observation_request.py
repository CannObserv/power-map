from __future__ import annotations

import datetime
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, TypeVar, cast

from attrs import define as _attrs_define
from attrs import field as _attrs_field

from ..models.assignment_observation_request_op import AssignmentObservationRequestOp
from ..types import UNSET, Unset

if TYPE_CHECKING:
    from ..models.citation_observation_item import CitationObservationItem
    from ..models.observation_additional_identifier import ObservationAdditionalIdentifier
    from ..models.observation_address import ObservationAddress
    from ..models.observation_contact_method import ObservationContactMethod
    from ..models.observation_link import ObservationLink


T = TypeVar("T", bound="AssignmentObservationRequest")


@_attrs_define
class AssignmentObservationRequest:
    """Payload for POST /api/v1/assignments/observations.

    Two resolution modes (mutually exclusive):
      - Standard:  person_id + role_id (match or create by person+role+start_date)
      - PM-native: identifier_type="pm_assignment_id" + identifier_value=<assignment ULID>
                   (attach to known assignment; never creates; person_id/role_id not required)

    ``op`` is ``observe`` (default) or ``retract`` (#391). ``retract`` archives the
    id-addressed assignment — always PM-native, refine payload ignored.

        Attributes:
            identifier_type (None | str | Unset):
            identifier_value (None | str | Unset):
            op (AssignmentObservationRequestOp | Unset):  Default: AssignmentObservationRequestOp.OBSERVE.
            person_id (None | str | Unset):
            role_id (None | str | Unset):
            start_date (datetime.date | None | Unset):
            end_date (datetime.date | None | Unset):
            is_current (bool | None | Unset):
            notes (None | str | Unset):
            links (list[ObservationLink] | Unset):
            contact_methods (list[ObservationContactMethod] | Unset):
            addresses (list[ObservationAddress] | Unset):
            additional_identifiers (list[ObservationAdditionalIdentifier] | Unset):
            citations (list[CitationObservationItem] | Unset):
    """

    identifier_type: None | str | Unset = UNSET
    identifier_value: None | str | Unset = UNSET
    op: AssignmentObservationRequestOp | Unset = AssignmentObservationRequestOp.OBSERVE
    person_id: None | str | Unset = UNSET
    role_id: None | str | Unset = UNSET
    start_date: datetime.date | None | Unset = UNSET
    end_date: datetime.date | None | Unset = UNSET
    is_current: bool | None | Unset = UNSET
    notes: None | str | Unset = UNSET
    links: list[ObservationLink] | Unset = UNSET
    contact_methods: list[ObservationContactMethod] | Unset = UNSET
    addresses: list[ObservationAddress] | Unset = UNSET
    additional_identifiers: list[ObservationAdditionalIdentifier] | Unset = UNSET
    citations: list[CitationObservationItem] | Unset = UNSET
    additional_properties: dict[str, Any] = _attrs_field(init=False, factory=dict)

    def to_dict(self) -> dict[str, Any]:
        identifier_type: None | str | Unset
        if isinstance(self.identifier_type, Unset):
            identifier_type = UNSET
        else:
            identifier_type = self.identifier_type

        identifier_value: None | str | Unset
        if isinstance(self.identifier_value, Unset):
            identifier_value = UNSET
        else:
            identifier_value = self.identifier_value

        op: str | Unset = UNSET
        if not isinstance(self.op, Unset):
            op = self.op.value

        person_id: None | str | Unset
        if isinstance(self.person_id, Unset):
            person_id = UNSET
        else:
            person_id = self.person_id

        role_id: None | str | Unset
        if isinstance(self.role_id, Unset):
            role_id = UNSET
        else:
            role_id = self.role_id

        start_date: None | str | Unset
        if isinstance(self.start_date, Unset):
            start_date = UNSET
        elif isinstance(self.start_date, datetime.date):
            start_date = self.start_date.isoformat()
        else:
            start_date = self.start_date

        end_date: None | str | Unset
        if isinstance(self.end_date, Unset):
            end_date = UNSET
        elif isinstance(self.end_date, datetime.date):
            end_date = self.end_date.isoformat()
        else:
            end_date = self.end_date

        is_current: bool | None | Unset
        if isinstance(self.is_current, Unset):
            is_current = UNSET
        else:
            is_current = self.is_current

        notes: None | str | Unset
        if isinstance(self.notes, Unset):
            notes = UNSET
        else:
            notes = self.notes

        links: list[dict[str, Any]] | Unset = UNSET
        if not isinstance(self.links, Unset):
            links = []
            for links_item_data in self.links:
                links_item = links_item_data.to_dict()
                links.append(links_item)

        contact_methods: list[dict[str, Any]] | Unset = UNSET
        if not isinstance(self.contact_methods, Unset):
            contact_methods = []
            for contact_methods_item_data in self.contact_methods:
                contact_methods_item = contact_methods_item_data.to_dict()
                contact_methods.append(contact_methods_item)

        addresses: list[dict[str, Any]] | Unset = UNSET
        if not isinstance(self.addresses, Unset):
            addresses = []
            for addresses_item_data in self.addresses:
                addresses_item = addresses_item_data.to_dict()
                addresses.append(addresses_item)

        additional_identifiers: list[dict[str, Any]] | Unset = UNSET
        if not isinstance(self.additional_identifiers, Unset):
            additional_identifiers = []
            for additional_identifiers_item_data in self.additional_identifiers:
                additional_identifiers_item = additional_identifiers_item_data.to_dict()
                additional_identifiers.append(additional_identifiers_item)

        citations: list[dict[str, Any]] | Unset = UNSET
        if not isinstance(self.citations, Unset):
            citations = []
            for citations_item_data in self.citations:
                citations_item = citations_item_data.to_dict()
                citations.append(citations_item)

        field_dict: dict[str, Any] = {}
        field_dict.update(self.additional_properties)
        field_dict.update({})
        if identifier_type is not UNSET:
            field_dict["identifier_type"] = identifier_type
        if identifier_value is not UNSET:
            field_dict["identifier_value"] = identifier_value
        if op is not UNSET:
            field_dict["op"] = op
        if person_id is not UNSET:
            field_dict["person_id"] = person_id
        if role_id is not UNSET:
            field_dict["role_id"] = role_id
        if start_date is not UNSET:
            field_dict["start_date"] = start_date
        if end_date is not UNSET:
            field_dict["end_date"] = end_date
        if is_current is not UNSET:
            field_dict["is_current"] = is_current
        if notes is not UNSET:
            field_dict["notes"] = notes
        if links is not UNSET:
            field_dict["links"] = links
        if contact_methods is not UNSET:
            field_dict["contact_methods"] = contact_methods
        if addresses is not UNSET:
            field_dict["addresses"] = addresses
        if additional_identifiers is not UNSET:
            field_dict["additional_identifiers"] = additional_identifiers
        if citations is not UNSET:
            field_dict["citations"] = citations

        return field_dict

    @classmethod
    def from_dict(cls: type[T], src_dict: Mapping[str, Any]) -> T:
        from ..models.citation_observation_item import CitationObservationItem  # noqa: PLC0415
        from ..models.observation_additional_identifier import (
            ObservationAdditionalIdentifier,  # noqa: PLC0415
        )
        from ..models.observation_address import ObservationAddress  # noqa: PLC0415
        from ..models.observation_contact_method import ObservationContactMethod  # noqa: PLC0415
        from ..models.observation_link import ObservationLink  # noqa: PLC0415

        d = dict(src_dict)

        def _parse_identifier_type(data: object) -> None | str | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(None | str | Unset, data)

        identifier_type = _parse_identifier_type(d.pop("identifier_type", UNSET))

        def _parse_identifier_value(data: object) -> None | str | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(None | str | Unset, data)

        identifier_value = _parse_identifier_value(d.pop("identifier_value", UNSET))

        _op = d.pop("op", UNSET)
        op: AssignmentObservationRequestOp | Unset
        if isinstance(_op, Unset):
            op = UNSET
        else:
            op = AssignmentObservationRequestOp(_op)

        def _parse_person_id(data: object) -> None | str | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(None | str | Unset, data)

        person_id = _parse_person_id(d.pop("person_id", UNSET))

        def _parse_role_id(data: object) -> None | str | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(None | str | Unset, data)

        role_id = _parse_role_id(d.pop("role_id", UNSET))

        def _parse_start_date(data: object) -> datetime.date | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                start_date_type_0 = datetime.date.fromisoformat(data)

                return start_date_type_0
            except (TypeError, ValueError, AttributeError, KeyError):
                pass
            return cast(datetime.date | None | Unset, data)

        start_date = _parse_start_date(d.pop("start_date", UNSET))

        def _parse_end_date(data: object) -> datetime.date | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            try:
                if not isinstance(data, str):
                    raise TypeError()
                end_date_type_0 = datetime.date.fromisoformat(data)

                return end_date_type_0
            except (TypeError, ValueError, AttributeError, KeyError):
                pass
            return cast(datetime.date | None | Unset, data)

        end_date = _parse_end_date(d.pop("end_date", UNSET))

        def _parse_is_current(data: object) -> bool | None | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(bool | None | Unset, data)

        is_current = _parse_is_current(d.pop("is_current", UNSET))

        def _parse_notes(data: object) -> None | str | Unset:
            if data is None:
                return data
            if isinstance(data, Unset):
                return data
            return cast(None | str | Unset, data)

        notes = _parse_notes(d.pop("notes", UNSET))

        _links = d.pop("links", UNSET)
        links: list[ObservationLink] | Unset = UNSET
        if _links is not UNSET:
            links = []
            for links_item_data in _links:
                links_item = ObservationLink.from_dict(links_item_data)

                links.append(links_item)

        _contact_methods = d.pop("contact_methods", UNSET)
        contact_methods: list[ObservationContactMethod] | Unset = UNSET
        if _contact_methods is not UNSET:
            contact_methods = []
            for contact_methods_item_data in _contact_methods:
                contact_methods_item = ObservationContactMethod.from_dict(contact_methods_item_data)

                contact_methods.append(contact_methods_item)

        _addresses = d.pop("addresses", UNSET)
        addresses: list[ObservationAddress] | Unset = UNSET
        if _addresses is not UNSET:
            addresses = []
            for addresses_item_data in _addresses:
                addresses_item = ObservationAddress.from_dict(addresses_item_data)

                addresses.append(addresses_item)

        _additional_identifiers = d.pop("additional_identifiers", UNSET)
        additional_identifiers: list[ObservationAdditionalIdentifier] | Unset = UNSET
        if _additional_identifiers is not UNSET:
            additional_identifiers = []
            for additional_identifiers_item_data in _additional_identifiers:
                additional_identifiers_item = ObservationAdditionalIdentifier.from_dict(
                    additional_identifiers_item_data
                )

                additional_identifiers.append(additional_identifiers_item)

        _citations = d.pop("citations", UNSET)
        citations: list[CitationObservationItem] | Unset = UNSET
        if _citations is not UNSET:
            citations = []
            for citations_item_data in _citations:
                citations_item = CitationObservationItem.from_dict(citations_item_data)

                citations.append(citations_item)

        assignment_observation_request = cls(
            identifier_type=identifier_type,
            identifier_value=identifier_value,
            op=op,
            person_id=person_id,
            role_id=role_id,
            start_date=start_date,
            end_date=end_date,
            is_current=is_current,
            notes=notes,
            links=links,
            contact_methods=contact_methods,
            addresses=addresses,
            additional_identifiers=additional_identifiers,
            citations=citations,
        )

        assignment_observation_request.additional_properties = d
        return assignment_observation_request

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
