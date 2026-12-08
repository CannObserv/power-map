from enum import StrEnum


class RoleTitleCheckResultOnCreate(StrEnum):
    ACCEPT = "accept"
    EXISTS = "exists"
    FLAG = "flag"
    REJECT = "reject"

    def __str__(self) -> str:
        return str(self.value)
