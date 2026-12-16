from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription

from ..const import MODE_BOIL, STATUS_OFF, STATUS_ON
from ..entity import Ready4SkyCoordinatorEntity


class Ready4SkyPowerSwitch(Ready4SkyCoordinatorEntity, SwitchEntity):
    def __init__(self, coordinator):
        super().__init__(coordinator)
        self.entity_description = SwitchEntityDescription(
            key="power_on",
            translation_key="power"
        )
        self._attr_unique_id = self._build_unique_id("switch", self.entity_description.key)

    @property
    def is_on(self):
        return (
            self.coordinator.data.get("status") == STATUS_ON
            and self.coordinator.data.get("mode") == MODE_BOIL
        )

    async def async_turn_on(self, **kwargs):
        await self._optimistic_action(
            operation_key="control",
            action=self._device.modeOn,
            changes={"status": STATUS_ON, "mode": MODE_BOIL}
        )

    async def async_turn_off(self, **kwargs):
        await self._optimistic_action(
            operation_key="control",
            action=self._device.modeOff,
            changes={"status": STATUS_OFF}
        )
