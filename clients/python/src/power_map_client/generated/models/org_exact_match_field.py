from enum import StrEnum


class OrgExactMatchField(StrEnum):
    ACRONYM = "acronym"
    NAME = "name"

    def __str__(self) -> str:
        return str(self.value)
