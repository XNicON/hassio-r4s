"""Typed successful outcomes of Ready4Sky operations"""

from dataclasses import dataclass
from enum import Enum


class ProtocolStepOutcome(Enum):
    """Describe whether a low-level protocol step used the radio"""

    EXECUTED = "executed"
    NOT_REQUIRED = "not_required"


@dataclass(frozen=True, slots=True)
class ProtocolOperationResult:
    """Describe whether a successful exchange confirmed the requested state"""

    confirmed: bool
    reason: str | None = None

    @classmethod
    def acknowledged(cls, *, reason: str) -> "ProtocolOperationResult":
        """
        Return an accepted operation whose physical state is not fully proven
        """
        return cls(
            confirmed=False,
            reason=reason
        )
