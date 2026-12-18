from homeassistant.components.number import NumberEntity, NumberEntityDescription, NumberMode
from homeassistant.helpers.entity import EntityCategory

from .core.entity import Ready4SkyCoordinatorEntity
from .core.scheduler import OperationPriority


async def async_setup_entry(hass, config_entry, async_add_entities):
    """
    Set up boiling correction for supported kettle families
    """
    coordinator = config_entry.runtime_data.coordinator
    if coordinator.device.capabilities.kettle_settings:
        async_add_entities([Ready4SkyBoilingAdjustment(coordinator)])


class Ready4SkyBoilingAdjustment(Ready4SkyCoordinatorEntity, NumberEntity):
    def __init__(self, coordinator):
        """
        Represent the application's correction scale without invented units
        """
        super().__init__(coordinator)
        self.entity_description = NumberEntityDescription(
            key="boiling_adjustment",
            translation_key="boiling_adjustment",
            entity_category=EntityCategory.CONFIG,
            native_min_value=-5,
            native_max_value=5,
            native_step=1,
            mode=NumberMode.BOX
        )
        self._attr_unique_id = self._build_unique_id("number", "boiling_adjustment")

    @property
    def native_value(self):
        """
        Return the device's correction or its pending projection
        """
        return self.coordinator.data.get("boiling_adjustment")

    async def async_set_native_value(self, value: float):
        """
        Apply the correction without starting or stopping heating
        """
        if value != int(value) or not -5 <= value <= 5:
            raise ValueError("Boiling correction must be an integer from -5 to 5")
        await self._optimistic_action(
            operation_key="boiling_adjustment",
            action=lambda: self._device.set_boiling_adjustment(adjustment=int(value)),
            changes={"boiling_adjustment": int(value)},
            priority=OperationPriority.NORMAL
        )
