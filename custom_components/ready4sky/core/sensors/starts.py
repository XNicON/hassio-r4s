from homeassistant.components.sensor import SensorEntity, SensorEntityDescription, SensorStateClass
from homeassistant.helpers.entity import EntityCategory

from ..entity import Ready4SkyCoordinatorEntity


class Ready4SkyStartsSensor(Ready4SkyCoordinatorEntity, SensorEntity):
    def __init__(self, coordinator):
        super().__init__(coordinator)
        self.entity_description = SensorEntityDescription(
            key="starts",
            translation_key="starts",
            icon="mdi:counter",
            state_class=SensorStateClass.TOTAL_INCREASING,
            suggested_display_precision=0,
            entity_category=EntityCategory.DIAGNOSTIC
        )
        self._attr_unique_id = self._build_unique_id(
            "sensor",
            self.entity_description.key
        )

    @property
    def native_value(self):
        """
        Keep the counter unknown until the device reports its cumulative value
        """
        return self.coordinator.data.get("times_started")
