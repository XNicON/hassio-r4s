from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity, SwitchEntityDescription
from homeassistant.helpers.entity import EntityCategory

from ..entity import Ready4SkyCoordinatorEntity
from ..scheduler import OperationPriority


class Ready4SkyConfSwitchSound(Ready4SkyCoordinatorEntity, SwitchEntity):
    def __init__(self, coordinator):
        super().__init__(coordinator)
        self.entity_description = SwitchEntityDescription(
            key="conf_sound_on",
            translation_key="sound",
            icon="mdi:volume-high",
            device_class=SwitchDeviceClass.SWITCH,
            entity_category=EntityCategory.CONFIG
        )

        self._attr_unique_id = self._build_unique_id("switch", self.entity_description.key)

    @property
    def is_on(self):
        return self.coordinator.data.get("conf_sound_on", False)

    async def async_turn_on(self, **kwargs):
        await self._optimistic_action(
            operation_key="sound",
            action=lambda: self._device.setConfEnableSound(on=True),
            changes={"conf_sound_on": True},
            priority=OperationPriority.NORMAL
        )

    async def async_turn_off(self, **kwargs):
        await self._optimistic_action(
            operation_key="sound",
            action=lambda: self._device.setConfEnableSound(on=False),
            changes={"conf_sound_on": False},
            priority=OperationPriority.NORMAL
        )
