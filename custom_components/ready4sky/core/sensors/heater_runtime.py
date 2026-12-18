from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription, SensorStateClass
from homeassistant.const import UnitOfTime
from homeassistant.helpers.entity import EntityCategory

from ..entity import Ready4SkyCoordinatorEntity


class Ready4SkyHeaterRuntimeSensor(Ready4SkyCoordinatorEntity, SensorEntity):
    def __init__(self, coordinator):
        """
        Expose cumulative heating time reported by the appliance
        """
        super().__init__(coordinator)
        self.entity_description = SensorEntityDescription(
            key="heater_runtime",
            translation_key="heater_runtime",
            device_class=SensorDeviceClass.DURATION,
            state_class=SensorStateClass.TOTAL_INCREASING,
            native_unit_of_measurement=UnitOfTime.SECONDS,
            suggested_unit_of_measurement=UnitOfTime.HOURS,
            suggested_display_precision=2,
            entity_category=EntityCategory.DIAGNOSTIC
        )
        self._attr_unique_id = self._build_unique_id("sensor", self.entity_description.key)

    @property
    def native_value(self):
        """
        Leave the reading unknown until valid heater statistics arrive
        """
        return self.coordinator.data.get("heater_runtime_seconds")
