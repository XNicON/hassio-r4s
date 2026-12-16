"""Diagnostics support for Ready4Sky config entries"""

from typing import Any

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from . import Ready4SkyRuntimeData


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant,
    entry: ConfigEntry
) -> dict[str, Any]:
    """
    Return complete runtime diagnostics for troubleshooting
    """
    runtime_data: Ready4SkyRuntimeData = entry.runtime_data
    device = runtime_data.device
    service_info = bluetooth.async_last_service_info(
        hass=hass,
        address=device._mac.upper(),
        connectable=False
    )
    return {
        "entry": {
            "entry_id": entry.entry_id,
            "title": entry.title,
            "unique_id": entry.unique_id,
            "version": entry.version,
            "data": dict(entry.data),
            "options": dict(entry.options)
        },
        "bluetooth": None if service_info is None else {
            "source": service_info.source,
            "rssi": service_info.rssi,
            "connectable": service_info.connectable
        },
        "device": device.export_state(),
        "state_model": device.state_model.diagnostics_snapshot(),
        "scheduler": runtime_data.scheduler.diagnostics_snapshot(
            device=device._mac
        )
    }
