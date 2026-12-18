from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.helpers.entity import EntityCategory

from ..entity import Ready4SkyCoordinatorEntity
from ..scheduler import OperationPriority


class Ready4SkyButtonLock(Ready4SkyCoordinatorEntity, SwitchEntity):
    def __init__(self, coordinator):
        """
        Expose the physical button lock as a configuration switch
        """
        super().__init__(coordinator)
        self.entity_description = SwitchEntityDescription(
            key="button_lock",
            translation_key="button_lock",
            entity_category=EntityCategory.CONFIG
        )
        self._attr_unique_id = self._build_unique_id("switch", "button_lock")

    @property
    def is_on(self):
        """
        Return observed or pending lock state
        """
        return self.coordinator.data.get("button_lock")

    async def _set_enabled(self, *, enabled: bool):
        """
        Schedule the setting through the shared device channel
        """
        await self._optimistic_action(
            operation_key="button_lock",
            action=lambda: self._device.set_button_lock(enabled=enabled),
            changes={"button_lock": enabled},
            priority=OperationPriority.NORMAL
        )

    async def async_turn_on(self, **kwargs):
        """
        Lock the physical buttons
        """
        await self._set_enabled(enabled=True)

    async def async_turn_off(self, **kwargs):
        """
        Unlock the physical buttons
        """
        await self._set_enabled(enabled=False)
