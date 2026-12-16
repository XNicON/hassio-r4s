from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription, SensorStateClass
from homeassistant.const import UnitOfTime

from ..entity import Ready4SkyCoordinatorEntity


class Ready4SkyProgramDurationSensor(Ready4SkyCoordinatorEntity, SensorEntity):
    def __init__(self, coordinator):
        super().__init__(coordinator)
        self.entity_description = SensorEntityDescription(
            key="program_duration",
            translation_key="program_duration",
            icon="mdi:timer-cog-outline",
            device_class=SensorDeviceClass.DURATION,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfTime.MINUTES
        )
        self._attr_unique_id = self._build_unique_id(
            "sensor",
            self.entity_description.key
        )

    @property
    def native_value(self):
        data = self.coordinator.data
        return int(data.get("program_hours", 0)) * 60 + int(
            data.get("program_minutes", 0)
        )


class Ready4SkyTimerSensor(Ready4SkyCoordinatorEntity, SensorEntity):
    def __init__(self, coordinator):
        super().__init__(coordinator)
        self.entity_description = SensorEntityDescription(
            key="timer",
            translation_key="timer",
            icon="mdi:timer-outline",
            device_class=SensorDeviceClass.DURATION,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfTime.MINUTES
        )
        self._attr_unique_id = self._build_unique_id(
            "sensor",
            self.entity_description.key
        )

    @property
    def native_value(self):
        data = self.coordinator.data
        return int(data.get("timer_hours", 0)) * 60 + int(
            data.get("timer_minutes", 0)
        )
