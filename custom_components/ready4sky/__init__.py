#!/usr/local/bin/python3
# coding: utf-8

import asyncio
from dataclasses import dataclass
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_MAC, CONF_NAME, CONF_PASSWORD, EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .core.const import DOMAIN, SUPPORTED_DOMAINS
from .core.coordinator import Ready4SkyCoordinator
from .core.device import Ready4SkyDevice
from .core.scheduler import Ready4SkyScheduler
from .core.radio import get_radio

_LOGGER = logging.getLogger(__name__)


@dataclass
class Ready4SkyRuntimeData:
    device: Ready4SkyDevice
    coordinator: Ready4SkyCoordinator
    scheduler: Ready4SkyScheduler


async def async_setup(hass, config):
    data = hass.data.setdefault(DOMAIN, {})
    data.setdefault("startup_lock", asyncio.Lock())
    radio = get_radio(hass)
    if "scheduler" not in data:
        scheduler = Ready4SkyScheduler()
        data["scheduler"] = scheduler

        async def async_stop_scheduler(_event):
            """
            Stop scheduling and wait for the active operation on HA shutdown
            """
            await scheduler.async_close()
            await radio.async_close()

        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_stop_scheduler)
    return True


async def async_setup_entry(hass: HomeAssistant, config_entry: ConfigEntry):
    config = config_entry.data
    mac = dr.format_mac(config[CONF_MAC])
    name = config.get(CONF_NAME) or config_entry.title
    password = config[CONF_PASSWORD]
    scheduler: Ready4SkyScheduler = hass.data[DOMAIN]["scheduler"]

    kettler = Ready4SkyDevice(
        hass=hass,
        addr=mac,
        key=password,
        name=name
    )
    first_connect_ok = False
    startup_lock: asyncio.Lock = hass.data[DOMAIN]["startup_lock"]
    try:
        await kettler.setNameAndType()
        async with startup_lock:
            try:
                first_connect_ok = await kettler.firstConnect()
            except Exception:
                # Device can be offline during HA startup; keep integration loaded
                # and let coordinator retries bring it online later
                _LOGGER.debug("Initial connect to %s failed, continuing in unavailable state", mac)
    except BaseException:
        await kettler.disconnect()
        raise

    scheduler.register(mac)
    coordinator = None
    try:
        coordinator = Ready4SkyCoordinator(
            hass=hass,
            config_entry=config_entry,
            device=kettler,
            scheduler=scheduler
        )
        coordinator.async_set_initial_data(kettler.export_state())

        config_entry.runtime_data = Ready4SkyRuntimeData(
            device=kettler,
            coordinator=coordinator,
            scheduler=scheduler
        )

        dr.async_get(hass).async_get_or_create(
            config_entry_id=config_entry.entry_id,
            identifiers={(DOMAIN, mac)},
            connections={(dr.CONNECTION_NETWORK_MAC, mac)},
            manufacturer="Redmond",
            model=kettler._name,
            name=kettler._name,
            sw_version=kettler._firmware_ver
        )

        await hass.config_entries.async_forward_entry_setups(config_entry, SUPPORTED_DOMAINS)
    except BaseException:
        try:
            if coordinator is not None:
                await coordinator.async_unregister()
        finally:
            try:
                await scheduler.unregister(mac)
            finally:
                await kettler.disconnect()
        raise

    if not first_connect_ok:
        hass.async_create_task(coordinator.async_refresh())

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry):
    unload_ok = await hass.config_entries.async_unload_platforms(entry, SUPPORTED_DOMAINS)
    runtime_data: Ready4SkyRuntimeData | None = entry.runtime_data
    if unload_ok and runtime_data is not None:
        try:
            await runtime_data.coordinator.async_unregister()
        finally:
            try:
                await runtime_data.scheduler.unregister(runtime_data.device._mac)
            finally:
                await runtime_data.device.disconnect()
    return unload_ok
