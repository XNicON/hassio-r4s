from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity, SwitchEntityDescription

from ..entity import Ready4SkyCoordinatorEntity
from ..scheduler import OperationPriority


class Ready4SkySwitchIonization(Ready4SkyCoordinatorEntity, SwitchEntity):
    def __init__(self, coordinator):
        super().__init__(coordinator)
        self.entity_description = SwitchEntityDescription(
            key="ionization_on",
            translation_key="ionization",
            icon="mdi:flash",
            device_class=SwitchDeviceClass.SWITCH
        )
        self._attr_unique_id = self._build_unique_id("switch", self.entity_description.key)

    @property
    def is_on(self):
        return self.coordinator.data.get("ionization") == '01'

    async def async_turn_on(self, **kwargs):
        await self._optimistic_action(
            operation_key="ionization",
            action=lambda: self._device.modeIon(onoff="01"),
            changes={"ionization": "01"},
            priority=OperationPriority.NORMAL
        )

    async def async_turn_off(self, **kwargs):
        await self._optimistic_action(
            operation_key="ionization",
            action=lambda: self._device.modeIon(onoff="00"),
            changes={"ionization": "00"},
            priority=OperationPriority.NORMAL
        )
