from enum import StrEnum


class CitationLookupResultOutcome(StrEnum):
    ABSENT = "absent"
    CITED = "cited"
    RETRACTED = "retracted"

    def __str__(self) -> str:
        return str(self.value)
