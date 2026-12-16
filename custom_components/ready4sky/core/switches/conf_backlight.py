from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity, SwitchEntityDescription
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.restore_state import RestoreEntity

from ..entity import Ready4SkyCoordinatorEntity
from ..state_model import ObservationSource
from ..scheduler import OperationPriority


class Ready4SkyBacklightSwitch(Ready4SkyCoordinatorEntity, RestoreEntity, SwitchEntity):
    def __init__(self, coordinator):
        super().__init__(coordinator)
        self.entity_description = SwitchEntityDescription(
            key="conf_use_backlight",
            translation_key="standby_backlight",
            icon="mdi:lightbulb-night",
            device_class=SwitchDeviceClass.SWITCH,
            entity_category=EntityCategory.CONFIG
        )
        self._attr_unique_id = self._build_unique_id("switch", self.entity_description.key)

    @property
    def is_on(self):
        return self.coordinator.data.get("use_backlight")

    async def async_added_to_hass(self):
        """
        Restore the preference or initialize it as disabled without a BLE write
        """
        await super().async_added_to_hass()
        state = await self.async_get_last_state()
        restored = state is not None and state.state in (STATE_ON, STATE_OFF)
        self._device.remember_backlight_setting(
            enabled=restored and state.state == STATE_ON,
            source=ObservationSource.RESTORED if restored else ObservationSource.LOCAL
        )

    async def async_turn_on(self, **kwargs):
        await self._optimistic_action(
            operation_key="standby_backlight",
            action=lambda: self._device.setUseBacklight(on=True),
            changes={"use_backlight": True},
            priority=OperationPriority.NORMAL
        )

    async def async_turn_off(self, **kwargs):
        await self._optimistic_action(
            operation_key="standby_backlight",
            action=lambda: self._device.setUseBacklight(on=False),
            changes={"use_backlight": False},
            priority=OperationPriority.NORMAL
        )
