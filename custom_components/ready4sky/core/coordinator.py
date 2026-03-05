from __future__ import annotations

import asyncio
import logging
import time
from datetime import timedelta
from typing import Any

from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

class Ready4SkyCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    _active_devices: set[str] = set()

    def __init__(self, hass: HomeAssistant, device, scan_interval: int) -> None:
        self._base_interval = timedelta(seconds=scan_interval)
        self._active_interval = timedelta(seconds=min(scan_interval, 3))
        self._cold_interval = timedelta(seconds=max(scan_interval * 2, 120))
        super().__init__(
            hass,
            logger=device.logger,
            name=f"ready4sky_{device._mac}",
            update_interval=self._base_interval,
        )
        self.device = device
        self._lock = asyncio.Lock()
        self._unsub_bt_callback = None
        self._last_adv_refresh_ts = 0.0
        self._adv_refresh_min_interval = 5.0
        self._adv_refresh_task: asyncio.Task | None = None
        self.device.set_state_callback(self._handle_device_push)
        self._register_bluetooth_wakeup_callback()

    def _register_bluetooth_wakeup_callback(self) -> None:
        """Wake up coordinator when device advertisement appears again.

        This is critical for intermittently powered devices (kettle/cooker/fan):
        as soon as BLE advertisement is visible, request immediate refresh instead
        of waiting for the next scheduled poll window.
        """
        matcher = {"address": self.device._mac}

        def _on_advertisement(*_args) -> None:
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
            self._last_adv_refresh_ts = now
            _LOGGER.debug(
                "BLE advertisement seen for %s, requesting immediate refresh",
                self.device._mac,
            )
            self._schedule_adv_refresh()

        try:
            self._unsub_bt_callback = bluetooth.async_register_callback(
                self.hass,
                _on_advertisement,
                matcher,
                bluetooth.BluetoothScanningMode.ACTIVE,
            )
        except Exception as ex:
            _LOGGER.debug("Unable to register BLE wakeup callback for %s: %s", self.device._mac, ex)
            self._unsub_bt_callback = None

    def _schedule_adv_refresh(self) -> None:
        """Coalesce repeated advertisement wakeups into one refresh flow."""
        if self._adv_refresh_task is not None and not self._adv_refresh_task.done():
            return
        self._adv_refresh_task = self.hass.async_create_task(self._run_adv_refresh())

    async def _run_adv_refresh(self) -> None:
        try:
            await self._async_refresh_from_advertisement()
        finally:
            self._adv_refresh_task = None

    async def _async_refresh_from_advertisement(self) -> None:
        """Force a connect-capable refresh path for device return-to-network events."""
        async with self._lock:
            _LOGGER.debug("Coordinator advertisement refresh start for %s", self.device._mac)
            await self.device.update(None, force_connect=True, source="ble_adv")
            data = self.device.export_state()
            self._apply_dynamic_interval(data)
            self.async_set_updated_data(data)
            _LOGGER.debug("Coordinator advertisement refresh done for %s", self.device._mac)

    def _apply_dynamic_interval(self, data: dict[str, Any]) -> None:
        status = data.get("status")
        available = bool(data.get("available", True))
        cold_mode = bool(data.get("cold_mode", False))
        # Active modes should be polled faster because devices don't push temp continuously.
        active_statuses = {"01", "02", "04", "05"}
        was_active_count = len(self._active_devices)
        if available and status in active_statuses:
            self._active_devices.add(self.device._mac)
        else:
            self._active_devices.discard(self.device._mac)

        if self._active_devices:
            self.update_interval = self._active_interval
        elif cold_mode or not available:
            self.update_interval = self._cold_interval
        else:
            self.update_interval = self._base_interval
        if len(self._active_devices) != was_active_count:
            _LOGGER.debug(
                "Active device set changed: %s (interval=%ss)",
                sorted(self._active_devices),
                int(self.update_interval.total_seconds()),
            )

    def _publish_push_update(self, data: dict[str, Any]) -> None:
        self._apply_dynamic_interval(data)
        self.async_set_updated_data(data)

    def _handle_device_push(self, data: dict[str, Any]) -> None:
        self.hass.loop.call_soon_threadsafe(self._publish_push_update, data)

    def unregister(self) -> None:
        self._active_devices.discard(self.device._mac)
        if self._adv_refresh_task is not None and not self._adv_refresh_task.done():
            self._adv_refresh_task.cancel()
            self._adv_refresh_task = None
        if self._unsub_bt_callback is not None:
            self._unsub_bt_callback()
            self._unsub_bt_callback = None
        _LOGGER.debug("Coordinator unregistered for %s", self.device._mac)

    async def _async_update_data(self) -> dict[str, Any]:
        async with self._lock:
            _LOGGER.debug("Coordinator poll start for %s", self.device._mac)
            await self.device.update(None)
            data = self.device.export_state()
            self._apply_dynamic_interval(data)
            _LOGGER.debug("Coordinator poll done for %s", self.device._mac)
            return data
