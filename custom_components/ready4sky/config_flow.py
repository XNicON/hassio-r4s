"""Configuration flow for Ready4Sky Bluetooth devices."""

import asyncio
import logging
import secrets

from homeassistant import config_entries
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import async_discovered_service_info
from homeassistant.const import CONF_MAC, CONF_NAME, CONF_PASSWORD, CONF_SCAN_INTERVAL
from homeassistant.core import callback
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.translation import async_get_translations
import voluptuous as vol
from voluptuous import In, Required, Schema

from .core.const import DEFAULT_SCAN_INTERVAL, DOMAIN
from .core.device import Ready4SkyDevice
from .core.r4sconst import SUPPORTED_DEVICES

_LOGGER = logging.getLogger(__name__)


class Ready4SkyConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle setup of one physical Ready4Sky device per config entry."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return Ready4SkyOptionsFlow()

    def __init__(self) -> None:
        self._ble_devices: dict[str, str] = {}
        self._selected_address: str | None = None
        self._selected_name: str | None = None
        self._pairing_key = secrets.token_hex(8)

    @callback
    def _configured_macs(self) -> set[str]:
        """Return the addresses already owned by this integration."""
        return {
            format_mac(unique_id)
            for unique_id in self._async_current_ids(include_ignore=False)
            if unique_id
        }

    async def async_step_bluetooth(self, discovery_info):
        """Handle an automatically discovered supported device."""
        device_name = str(discovery_info.name or "").strip()
        if device_name not in SUPPORTED_DEVICES:
            return self.async_abort(
                reason="not_supported",
                description_placeholders={
                    "name": device_name or discovery_info.address
                }
            )
        await self.async_set_unique_id(format_mac(discovery_info.address))
        self._abort_if_unique_id_configured()
        self._selected_address = discovery_info.address
        self._selected_name = device_name
        self.context["title_placeholders"] = {
            "name": f"{device_name} ({discovery_info.address})"
        }
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(self, user_input=None):
        """Confirm an automatically discovered device."""
        assert self._selected_address is not None
        assert self._selected_name is not None
        if user_input is not None:
            device = Ready4SkyDevice(
                hass=self.hass,
                addr=self._selected_address.upper(),
                key=self._pairing_key,
                name=self._selected_name
            )
            try:
                async with asyncio.timeout(45):
                    await device.setNameAndType()
                    async with device._conn:
                        pass
            except Exception:
                _LOGGER.debug(
                    "Pairing failed for %s",
                    self._selected_address,
                    exc_info=True
                )
                return self.async_show_form(
                    step_id="bluetooth_pairing_failed",
                    description_placeholders={
                        "name": self._selected_name,
                        "address": format_mac(self._selected_address)
                    }
                )
            else:
                return await self._async_create_device_entry(self._selected_address, self._selected_name)
            finally:
                await device.disconnect()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={
                "name": self._selected_name,
                "address": format_mac(self._selected_address)
            }
        )

    async def async_step_bluetooth_pairing_failed(self, user_input=None):
        """Retry pairing after showing a translated error description."""
        return await self.async_step_bluetooth_confirm(user_input)

    async def async_step_user(self, user_input=None):
        """Show all cached Bluetooth devices and let the user choose one."""
        errors = {}
        if user_input is not None:
            address = user_input[CONF_MAC]
            name = self._ble_devices.get(address, "")
            if format_mac(address) in self._configured_macs():
                errors["base"] = "already_configured"
            elif address not in self._ble_devices:
                errors["base"] = "device_not_found"
            elif name not in SUPPORTED_DEVICES:
                errors["base"] = "device_not_supported"
            else:
                await self.async_set_unique_id(format_mac(address), raise_on_progress=False)
                self._abort_if_unique_id_configured()
                self._selected_address = address
                self._selected_name = name
                self.context["title_placeholders"] = {"name": f"{name} ({address})"}
                return await self.async_step_bluetooth_confirm()

        await bluetooth.async_request_active_scan(self.hass)
        self._ble_devices = {
            str(info.address): str(info.name or "")
            for info in async_discovered_service_info(self.hass, connectable=False)
        }
        configured = self._configured_macs()
        translations = await async_get_translations(
            hass=self.hass,
            language=self.hass.config.language,
            category="config",
            integrations={DOMAIN}
        )
        status_labels = {
            key: translations.get(f"component.{DOMAIN}.config.device_status.{key}", fallback)
            for key, fallback in {
                "configured": "Already configured",
                "supported": "Supported",
                "unsupported": "Not supported"
            }.items()
        }
        choices = {}
        priority = {}
        for address, name in self._ble_devices.items():
            label = f"{name} ({address})" if name else address
            if format_mac(address) in configured:
                status = status_labels["configured"]
                status_priority = 1
            elif name in SUPPORTED_DEVICES:
                status = status_labels["supported"]
                status_priority = 0
            else:
                status = status_labels["unsupported"]
                status_priority = 2
            choices[address] = f"{label} — {status}"
            priority[address] = (status_priority, label.casefold())
        choices = dict(sorted(choices.items(), key=lambda item: priority[item[0]]))
        if not choices:
            errors["base"] = "no_devices_found"
        return self.async_show_form(
            step_id="user",
            data_schema=Schema({Required(CONF_MAC): In(choices)}),
            errors=errors
        )

    async def _async_create_device_entry(self, address: str, name: str):
        """Create a device entry with its Bluetooth address as unique ID."""
        await self.async_set_unique_id(format_mac(address))
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=name,
            data={
                CONF_MAC: format_mac(address),
                CONF_PASSWORD: self._pairing_key,
                CONF_NAME: name
            },
            options={
                CONF_SCAN_INTERVAL: DEFAULT_SCAN_INTERVAL
            }
        )


class Ready4SkyOptionsFlow(config_entries.OptionsFlowWithReload):
    """Edit per-device Ready4Sky options."""

    async def async_step_init(self, user_input=None):
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        options = self.config_entry.options
        return self.async_show_form(
            step_id="init",
            data_schema=Schema({
                vol.Required(
                    CONF_SCAN_INTERVAL,
                    default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
                ): vol.All(vol.Coerce(int), vol.Range(min=5, max=3600))
            })
        )
