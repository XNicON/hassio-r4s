from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    ACTIVE_POLL_INTERVAL_SECONDS,
    IDLE_POLL_INTERVAL_SECONDS,
    UNAVAILABLE_POLL_INTERVAL_SECONDS
)
from .scheduler import OperationFailed, OperationPriority, Ready4SkyScheduler

_LOGGER = logging.getLogger(__name__)


class Ready4SkyCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(
        self,
        *,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        device,
        scheduler: Ready4SkyScheduler
    ) -> None:
        self._base_interval = timedelta(seconds=IDLE_POLL_INTERVAL_SECONDS)
        self._active_interval = timedelta(seconds=ACTIVE_POLL_INTERVAL_SECONDS)
        self._cold_interval = timedelta(seconds=UNAVAILABLE_POLL_INTERVAL_SECONDS)
        super().__init__(
            hass=hass,
            logger=device.logger,
            config_entry=config_entry,
            name=f"ready4sky_{device._mac}",
            update_interval=self._base_interval
        )
        self.device = device
        self.scheduler = scheduler
        self._lock = asyncio.Lock()
        self._unsub_bt_callback = None
        self._last_adv_refresh_ts = 0.0
        self._adv_refresh_min_interval = 5.0
        self._adv_refresh_task: asyncio.Task | None = None
        self._cadence_refresh_task: asyncio.Task | None = None
        self._maintenance_task: asyncio.Task | None = None
        self._unloaded = False
        self.device.set_state_callback(self._handle_device_push)
        self._register_bluetooth_wakeup_callback()

    def _register_bluetooth_wakeup_callback(self) -> None:
        """Wake up coordinator when device advertisement appears again.

        This is critical for intermittently powered devices (kettle/cooker/fan):
        as soon as BLE advertisement is visible, request immediate refresh instead
        of waiting for the next scheduled poll window.
        """
        matcher = {"address": self.device._mac.upper()}

        def _on_advertisement(*_args) -> None:
            if self._unloaded:
                return
            now = time.monotonic()
            # Throttle refreshes to avoid log spam and redundant connects while
            # the device keeps advertising.
            if now - self._last_adv_refresh_ts < self._adv_refresh_min_interval:
                return
            data = self.data or self.device.export_state()
            available = bool(data.get("available", False))
            cold_mode = bool(data.get("cold_mode", False))
            # Advertisement-triggered refresh is needed only when device returns
            # from offline/unavailable state.
            if available and not cold_mode:
                return
            self.device.require_clock_sync()
            self._last_adv_refresh_ts = now
            _LOGGER.debug(
                "BLE advertisement seen for %s, requesting immediate refresh",
                self.device._mac
            )
            self.schedule_reconciliation("ble_adv")

        try:
            self._unsub_bt_callback = bluetooth.async_register_callback(
                hass=self.hass,
                callback=_on_advertisement,
                match_dict=matcher,
                mode=bluetooth.BluetoothScanningMode.ACTIVE
            )
        except Exception as ex:
            _LOGGER.debug("Unable to register BLE wakeup callback for %s: %s", self.device._mac, ex)
            self._unsub_bt_callback = None

    def schedule_reconciliation(self, source: str) -> None:
        """
        Share one background status refresh across wakeups and command failures
        """
        if self._unloaded:
            return
        if self._adv_refresh_task is not None and not self._adv_refresh_task.done():
            return
        self._adv_refresh_task = self.hass.async_create_task(self._run_reconciliation(source))

    async def _run_reconciliation(self, source: str) -> None:
        try:
            async with self._lock:
                await self._scheduled_update(
                    force_connect=True,
                    source=source
                )
                self._publish_device_update(
                    data=self.device.export_state(),
                    reset_poll_timer=True
                )
        finally:
            self._adv_refresh_task = None

    def _apply_dynamic_interval(self, data: dict[str, Any]) -> bool:
        """
        Select the polling cadence and report whether it became shorter
        """
        previous_interval = self.update_interval
        status = data.get("status")
        available = bool(data.get("available", True))
        cold_mode = bool(data.get("cold_mode", False))
        active_statuses = {"01", "02", "04", "05"}
        if available and status in active_statuses:
            next_interval = self._active_interval
        elif cold_mode or not available:
            next_interval = self._cold_interval
        else:
            next_interval = self._base_interval
        self.update_interval = next_interval
        return previous_interval is not None and next_interval < previous_interval

    def _publish_data(self, data: dict[str, Any]) -> None:
        """
        Store projected data and notify coordinator listeners
        """
        self.data = data
        self.last_update_success = True
        self.async_update_listeners()

    def async_set_initial_data(self, data: dict[str, Any]) -> None:
        """
        Initialize data and cadence before entities register listeners
        """
        if self._unloaded:
            return
        projected_data = self._apply_pending_values(data)
        self._apply_dynamic_interval(projected_data)
        self._publish_data(projected_data)

    def async_publish_projected_data(self, data: dict[str, Any]) -> None:
        """
        Publish UI data without moving the coordinator polling deadline
        """
        if self._unloaded:
            return
        self._publish_data(self._apply_pending_values(data))

    def _publish_device_update(
        self,
        *,
        data: dict[str, Any],
        reset_poll_timer: bool
    ) -> None:
        """
        Publish an observed device update and adjust its polling cadence
        """
        if self._unloaded:
            return
        projected_data = self._apply_pending_values(data)
        interval_shortened = self._apply_dynamic_interval(projected_data)
        if reset_poll_timer:
            self.async_set_updated_data(projected_data)
            return
        self._publish_data(projected_data)
        if interval_shortened:
            self._request_cadence_refresh()

    def _publish_push_update(self, data: dict[str, Any]) -> None:
        """
        Publish a notification without postponing an existing poll
        """
        self._publish_device_update(
            data=data,
            reset_poll_timer=False
        )

    def _request_cadence_refresh(self) -> None:
        """
        Refresh once when a device moves to a shorter polling cadence
        """
        if self._unloaded or self.hass is None:
            return
        if (
            self._cadence_refresh_task is not None
            and not self._cadence_refresh_task.done()
        ):
            return
        self._cadence_refresh_task = self.hass.async_create_task(
            self._run_cadence_refresh()
        )

    async def _run_cadence_refresh(self) -> None:
        """
        Run a coordinator refresh so HA schedules the new shorter interval
        """
        try:
            await self.async_refresh()
        finally:
            self._cadence_refresh_task = None

    def _apply_pending_values(self, data: dict[str, Any]) -> dict[str, Any]:
        """
        Preserve pending user intentions while tracking the latest device values
        """
        data = dict(data)
        data.update(self.device.state_model.pending_values())
        return data

    def _handle_device_push(self, data: dict[str, Any]) -> None:
        if self._unloaded:
            return
        self.hass.loop.call_soon_threadsafe(self._publish_push_update, data)

    async def async_unregister(self) -> None:
        """
        Remove callbacks and wait for an advertisement refresh to stop
        """
        self._unloaded = True
        self.device.set_state_callback(None)
        if self._unsub_bt_callback is not None:
            self._unsub_bt_callback()
            self._unsub_bt_callback = None
        tasks = [
            task
            for task in (self._adv_refresh_task, self._cadence_refresh_task, self._maintenance_task)
            if task is not None and not task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(
                *tasks,
                return_exceptions=True
            )
        self._adv_refresh_task = None
        self._cadence_refresh_task = None
        self._maintenance_task = None
        _LOGGER.debug("Coordinator unregistered for %s", self.device._mac)

    async def _async_update_data(self) -> dict[str, Any]:
        async with self._lock:
            _LOGGER.debug("Coordinator poll start for %s", self.device._mac)
            await self._scheduled_update(
                force_connect=False,
                source="poll"
            )
            data = self._apply_pending_values(self.device.export_state())
            self._apply_dynamic_interval(data)
            _LOGGER.debug("Coordinator poll done for %s", self.device._mac)
            return data

    async def _scheduled_update(self, *, force_connect: bool, source: str) -> None:
        """
        Queue a background update without hiding the device's unavailable state
        """
        try:
            updated = await self.scheduler.submit(
                device=self.device._mac,
                key="refresh_reconnect" if force_connect else "refresh",
                priority=OperationPriority.BACKGROUND,
                run=lambda: self.device.update(
                    now=None,
                    force_connect=force_connect,
                    source=source
                ),
                coalesce=True
            )
            if updated is True and self.hass is not None and not self._unloaded:
                self._schedule_maintenance()
        except OperationFailed:
            _LOGGER.debug("Scheduled refresh failed for %s", self.device._mac)

    def _schedule_maintenance(self) -> None:
        """
        Queue due slow reads after releasing the short status operation
        """
        if self._maintenance_task is not None and not self._maintenance_task.done():
            return
        due = self.device.background_reads_due()
        if due:
            self._maintenance_task = self.hass.async_create_task(self._run_maintenance(due))

    async def _run_maintenance(self, kinds: tuple[str, ...]) -> None:
        """
        Yield between individual reads so user commands retain priority
        """
        try:
            for kind in kinds:
                if self._unloaded:
                    return
                try:
                    await self.scheduler.submit(
                        device=self.device._mac,
                        key=f"maintenance_{kind}",
                        priority=OperationPriority.BACKGROUND,
                        run=lambda kind=kind: self.device.background_read(kind),
                        coalesce=True
                    )
                except Exception:
                    _LOGGER.debug("Maintenance %s failed for %s", kind, self.device._mac, exc_info=True)
        finally:
            self._maintenance_task = None
