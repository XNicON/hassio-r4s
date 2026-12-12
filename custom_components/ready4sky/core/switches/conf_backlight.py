from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity, SwitchEntityDescription
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.restore_state import RestoreEntity

from ..entity import Ready4SkyCoordinatorEntity


class Ready4SkyBacklightSwitch(Ready4SkyCoordinatorEntity, RestoreEntity, SwitchEntity):
    def __init__(self, coordinator):
        super().__init__(coordinator)
        self.entity_description = SwitchEntityDescription(
            key="conf_use_backlight",
            name=f"{self._device._name} Standby backlight",
            icon="mdi:lightbulb-night",
            device_class=SwitchDeviceClass.SWITCH,
            entity_category=EntityCategory.CONFIG,
        )
        self._attr_unique_id = self._build_unique_id("switch", self.entity_description.key)

    @property
    def is_on(self):
        return self.coordinator.data.get("use_backlight")

    async def async_added_to_hass(self):
        """Restore the last known setting without changing the device."""
        await super().async_added_to_hass()
        state = await self.async_get_last_state()
        if state is not None and state.state in (STATE_ON, STATE_OFF):
            value = state.state == STATE_ON
            self._device._use_backlight = value
            self._optimistic_update(use_backlight=value)

    async def async_turn_on(self, **kwargs):
        self._optimistic_update(use_backlight=True)
        await self._device.setUseBacklight(True)

    async def async_turn_off(self, **kwargs):
        self._optimistic_update(use_backlight=False)
        await self._device.setUseBacklight(False)
