from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
import asyncio
import time
from typing import Any

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import Ready4SkyCoordinator
from .protocol.errors import CommandError, CommandOutcomeUnknown, CommandRejected
from .protocol.result import ProtocolOperationResult
from .scheduler import OperationPriority, OperationReplaced, OperationTimedOut
from .state_model import ObservationSource, OperationPhase


class Ready4SkyCoordinatorEntity(CoordinatorEntity[Ready4SkyCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: Ready4SkyCoordinator) -> None:
        super().__init__(coordinator)
        self._device = coordinator.device
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._device._mac)},
            connections={(dr.CONNECTION_NETWORK_MAC, self._device._mac)},
            manufacturer="Redmond",
            name=self._device._name,
            model=self._device._name,
            sw_version=self._device._firmware_ver
        )

    @property
    def available(self) -> bool:
        return bool(self.coordinator.data and self.coordinator.data.get("available", False))

    @property
    def assumed_state(self) -> bool:
        """
        Mark stale readings as uncertain without declaring radio contention offline
        """
        data = self.coordinator.data or {}
        return bool(data.get("health", {}).get("status_stale", False))

    def _build_unique_id(self, platform: str, key: str) -> str:
        return f"{self._device._mac}_{platform}_{key}"

    def _optimistic_update(self, **changes) -> None:
        data = dict(self.coordinator.data or self._device.export_state())
        data.update(changes)
        self.coordinator.async_publish_projected_data(data)

    async def _optimistic_action(
        self,
        *,
        operation_key: str,
        action: Callable[[], Awaitable[bool | ProtocolOperationResult]],
        changes: Mapping[str, Any],
        priority: OperationPriority = OperationPriority.HIGH,
        replaces: frozenset[str] = frozenset(),
        after: frozenset[str] = frozenset(),
        after_if_present: frozenset[str] = frozenset()
    ) -> None:
        """
        Publish an intention and let the shared scheduler own its BLE lifecycle
        """
        model = self._device.state_model
        current = self.coordinator.data or self._device.export_state()
        model.observe(
            values={key: current[key] for key in changes if key in current and model.observed(key) is None},
            source=ObservationSource.LOCAL,
            received_at=time.monotonic(),
            session=None
        )
        intention = model.request(changes)
        operation = model.operation_status(intention)
        self._optimistic_update(**changes)

        settled = False

        def settle(result: asyncio.Future[Any] | None = None) -> None:
            """
            Remove only values still owned by this operation
            """
            nonlocal settled
            if settled:
                return
            settled = True
            error = result.exception() if result is not None and not result.cancelled() else None
            if operation.phase == OperationPhase.QUEUED:
                if result is not None and result.cancelled():
                    operation.transition(phase=OperationPhase.CANCELLED)
                elif isinstance(error, OperationReplaced):
                    operation.transition(
                        phase=OperationPhase.REPLACED,
                        reason=type(error).__name__
                    )
                else:
                    operation.transition(
                        phase=OperationPhase.REJECTED,
                        reason=type(error).__name__ if error is not None else "submission_failed"
                    )
            rollback = {}
            if result is None or result.cancelled() or error is not None:
                for key in intention.values:
                    if model.owns(
                        intention=intention,
                        key=key
                    ) and (observed := model.observed(key)) is not None:
                        rollback[key] = observed.value
            model.finish(intention)
            if rollback:
                self._optimistic_update(**rollback)
            if isinstance(error, (CommandError, OperationTimedOut)):
                self.coordinator.schedule_reconciliation(
                    "command_error" if isinstance(error, CommandError) else "operation_timeout"
                )

        async def run_action() -> bool | ProtocolOperationResult:
            operation.transition(phase=OperationPhase.RUNNING)
            try:
                result = await action()
            except CommandRejected as error:
                operation.transition(
                    phase=OperationPhase.REJECTED,
                    reason=type(error).__name__
                )
                raise
            except CommandOutcomeUnknown as error:
                operation.transition(
                    phase=OperationPhase.UNKNOWN,
                    reason=type(error).__name__
                )
                raise
            except asyncio.CancelledError:
                operation.transition(
                    phase=OperationPhase.UNKNOWN,
                    reason="cancelled_after_start"
                )
                raise
            except Exception as error:
                operation.transition(
                    phase=OperationPhase.REJECTED,
                    reason=type(error).__name__
                )
                raise
            if result is False:
                operation.transition(
                    phase=OperationPhase.REJECTED,
                    reason="operation_returned_false"
                )
            elif isinstance(result, ProtocolOperationResult) and not result.confirmed:
                operation.transition(
                    phase=OperationPhase.AWAITING_CONFIRMATION,
                    reason=result.reason
                )
            else:
                operation.transition(phase=OperationPhase.CONFIRMED)
            return result

        try:
            await self.coordinator.scheduler.submit(
                device=self._device._mac,
                key=operation_key,
                priority=priority,
                run=run_action,
                replaces=replaces,
                after=after,
                after_if_present=after_if_present,
                on_settled=settle
            )
        except asyncio.CancelledError:
            raise
        except Exception as error:
            settle()
            if isinstance(error, CommandError):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="command_rejected" if isinstance(error, CommandRejected) else "command_unknown",
                    translation_placeholders={"name": self._device._name}
                ) from error
            if isinstance(error, OperationTimedOut):
                raise HomeAssistantError(
                    translation_domain=DOMAIN,
                    translation_key="command_unknown",
                    translation_placeholders={"name": self._device._name}
                ) from error
            if isinstance(error, OperationReplaced):
                raise HomeAssistantError(
                    f"Ready4Sky operation was replaced for {self._device._name}"
                ) from error
            raise HomeAssistantError(
                f"Ready4Sky operation failed for {self._device._name}"
            ) from error
        settle()
