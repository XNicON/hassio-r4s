from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription, SensorStateClass
from homeassistant.const import UnitOfEnergy

from ..entity import Ready4SkyCoordinatorEntity


class Ready4SkyEnergySensor(Ready4SkyCoordinatorEntity, SensorEntity):
    def __init__(self, coordinator):
        super().__init__(coordinator)
        self.entity_description = SensorEntityDescription(
            key="energy",
            translation_key="energy",
            icon="mdi:lightning-bolt",
            device_class=SensorDeviceClass.ENERGY,
            state_class=SensorStateClass.TOTAL_INCREASING,
            native_unit_of_measurement=UnitOfEnergy.WATT_HOUR,
            suggested_display_precision=0
        )

        self._attr_unique_id = self._build_unique_id("sensor", self.entity_description.key)

    @property
    def native_value(self):
        """
        Keep the counter unknown until the device reports its cumulative value
        """
        return self.coordinator.data.get("energy_wh")
