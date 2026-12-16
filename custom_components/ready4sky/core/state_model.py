"""Maintain observed device values separately from pending intentions."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum
from itertools import count
from types import MappingProxyType
import time
from typing import Any, Mapping


class ObservationSource(Enum):
    DEVICE = "device"
    RESTORED = "restored"
    LOCAL = "local"
    DERIVED = "derived"


class OperationPhase(Enum):
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    UNKNOWN = "unknown"
    REPLACED = "replaced"
    CANCELLED = "cancelled"


@dataclass(slots=True)
class OperationStatus:
    """Track a single intention without treating transport success as confirmation"""

    intention: Intention
    phase: OperationPhase = OperationPhase.QUEUED
    reason: str | None = None

    def transition(self, *, phase: OperationPhase, reason: str | None = None) -> None:
        """
        Enforce lifecycle transitions without inferring a physical result
        """
        permitted = {
            OperationPhase.QUEUED: {OperationPhase.RUNNING, OperationPhase.REPLACED, OperationPhase.CANCELLED, OperationPhase.REJECTED},
            OperationPhase.RUNNING: {OperationPhase.AWAITING_CONFIRMATION, OperationPhase.CONFIRMED, OperationPhase.REJECTED, OperationPhase.UNKNOWN},
            OperationPhase.AWAITING_CONFIRMATION: {OperationPhase.CONFIRMED, OperationPhase.REJECTED, OperationPhase.UNKNOWN}
        }
        if phase not in permitted.get(self.phase, set()):
            raise ValueError(f"Invalid operation transition: {self.phase.value} -> {phase.value}")
        self.phase = phase
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ObservedValue:
    value: Any
    source: ObservationSource
    received_at: float
    session: int | None


@dataclass(frozen=True, slots=True)
class Intention:
    id: int
    values: Mapping[str, Any]


class DeviceStateModel:
    """Keep the last observation and latest user intention per field"""

    def __init__(self) -> None:
        self._observed: dict[str, ObservedValue] = {}
        self._desired: dict[str, tuple[int, Any]] = {}
        self._sequence = count(1)
        self._active_session: int | None = None
        self._operations: OrderedDict[int, OperationStatus] = OrderedDict()

    def start_session(self, session: int) -> None:
        """
        Select the current local connection generation
        """
        self._active_session = session

    def end_session(self, session: int) -> None:
        """
        Ignore late notifications from the disconnected generation
        """
        if self._active_session == session:
            self._active_session = None

    def device_fields_fresh(self, *, fields: set[str], now: float, max_age: float) -> bool:
        """
        Check that every field comes from the current session within its age limit
        """
        if self._active_session is None or max_age < 0:
            return False
        for key in fields:
            value = self._observed.get(key)
            if (
                value is None
                or value.source != ObservationSource.DEVICE
                or value.session != self._active_session
                or not 0 <= now - value.received_at <= max_age
            ):
                return False
        return True

    def observe(
        self,
        *,
        values: Mapping[str, Any],
        source: ObservationSource,
        received_at: float,
        session: int | None
    ) -> None:
        """
        Record supplied fields with their provenance without clearing intentions
        """
        if source == ObservationSource.DEVICE:
            if session is None or session != self._active_session:
                return
        elif session is not None:
            raise ValueError("Only device observations can have a session")
        for key, value in values.items():
            previous = self._observed.get(key)
            if previous is not None:
                if source != ObservationSource.DEVICE and previous.source == ObservationSource.DEVICE:
                    continue
                if source != ObservationSource.DEVICE and received_at < previous.received_at:
                    continue
                if (source == ObservationSource.DEVICE and previous.source == source
                        and received_at < previous.received_at):
                    continue
            self._observed[key] = ObservedValue(
                value=value,
                source=source,
                received_at=received_at,
                session=session
            )

    def request(self, values: Mapping[str, Any]) -> Intention:
        """
        Apply a new intention immediately with its own immutable value snapshot
        """
        if not values:
            raise ValueError("An intention must contain at least one field")
        intention = Intention(
            id=next(self._sequence),
            values=MappingProxyType(dict(values))
        )
        for key, value in intention.values.items():
            self._desired[key] = (intention.id, value)
        self._operations[intention.id] = OperationStatus(intention=intention)
        while len(self._operations) > 32:
            self._operations.popitem(last=False)
        return intention

    def operation_status(self, intention: Intention) -> OperationStatus:
        """
        Return the bounded lifecycle record created with an intention
        """
        return self._operations[intention.id]

    def operation_statuses(self) -> tuple[OperationStatus, ...]:
        """
        Return recent lifecycle records in submission order
        """
        return tuple(self._operations.values())

    def finish(self, intention: Intention) -> None:
        """
        Remove only fields still owned by the completed or failed intention
        """
        for key in intention.values:
            desired = self._desired.get(key)
            if desired is not None and desired[0] == intention.id:
                del self._desired[key]

    def observed(self, key: str) -> ObservedValue | None:
        """
        Return the observation and its provenance when available
        """
        return self._observed.get(key)

    def displayed(self) -> dict[str, Any]:
        """
        Project current intentions over the last observed values
        """
        result = {key: value.value for key, value in self._observed.items()}
        result.update({key: value for key, (_, value) in self._desired.items()})
        return result

    def pending_values(self) -> dict[str, Any]:
        """
        Return the latest pending value for each field
        """
        return {key: value for key, (_, value) in self._desired.items()}

    def diagnostics_snapshot(self) -> dict[str, Any]:
        """
        Return complete observed, desired and lifecycle diagnostics
        """
        now = time.monotonic()
        return {
            "active_session": self._active_session,
            "observed": {
                key: {
                    "value": value.value,
                    "source": value.source.value,
                    "age_seconds": round(max(0.0, now - value.received_at), 3),
                    "session": value.session
                }
                for key, value in self._observed.items()
            },
            "pending": {
                key: {
                    "operation_id": operation_id,
                    "value": value
                }
                for key, (operation_id, value) in self._desired.items()
            },
            "operations": [
                {
                    "id": status.intention.id,
                    "values": dict(status.intention.values),
                    "phase": status.phase.value,
                    "reason": status.reason
                }
                for status in self._operations.values()
            ]
        }

    def owns(self, *, intention: Intention, key: str) -> bool:
        """
        Check whether an intention still owns the pending field
        """
        desired = self._desired.get(key)
        return desired is not None and desired[0] == intention.id

    def matches_device_snapshot(
        self,
        *,
        intention: Intention,
        expected: Mapping[str, Any],
        values: Mapping[str, Any],
        session: int,
        received_at: float,
        after: float
    ) -> bool:
        """
        Compare one fresh packet with currently owned expected fields

        The caller must separately establish that the packet is causally
        eligible to confirm the operation
        """
        if not expected or session != self._active_session or received_at <= after:
            return False
        for key, expected_value in expected.items():
            if key not in intention.values or intention.values[key] != expected_value:
                return False
            if not self.owns(intention=intention, key=key):
                return False
            if key not in values or values[key] != expected_value:
                return False
        return True

    def matches_current_device_values(
        self,
        *,
        expected: Mapping[str, Any],
        session: int,
        after: float
    ) -> bool:
        """
        Match fields from one causally eligible exchange in the current session

        The caller establishes eligibility by awaiting the correlated response
        """
        if not expected or session != self._active_session:
            return False
        for key, expected_value in expected.items():
            observed = self._observed.get(key)
            if (
                observed is None
                or observed.source != ObservationSource.DEVICE
                or observed.session != session
                or observed.received_at <= after
                or observed.value != expected_value
            ):
                return False
        return True
