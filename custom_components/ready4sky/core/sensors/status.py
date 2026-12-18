from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription

from ..const import (
    COOKER_STATUS_DELAYED_START,
    COOKER_STATUS_KEEP_WARM,
    COOKER_STATUS_PROGRAM,
    MODE_BOIL,
    MODE_BOIL_AND_WARM,
    MODE_KEEP_WARM,
    MODE_LIGHT,
    STATUS_ON,
)
from ..entity import Ready4SkyCoordinatorEntity


class Ready4SkySensor(Ready4SkyCoordinatorEntity, SensorEntity):
    def __init__(self, coordinator):
        super().__init__(coordinator)
        self.entity_description = SensorEntityDescription(
            key="status",
            translation_key="status",
            device_class=SensorDeviceClass.ENUM,
            options=[
                "off",
                "on",
                "boil",
                "boil_and_warm",
                "keep_warm",
                "light",
                "program",
                "delayed_start"
            ]
        )
        self._attr_unique_id = self._build_unique_id("sensor", self.entity_description.key)

    @property
    def native_value(self):
        data = self.coordinator.data
        device_type = data.get("type")
        status = data.get("status")
        mode = data.get("mode")

        if device_type == 5:
            if status == COOKER_STATUS_PROGRAM:
                return 'program'
            if status == STATUS_ON:
                return 'on'
            if status == COOKER_STATUS_KEEP_WARM:
                return 'keep_warm'
            if status == COOKER_STATUS_DELAYED_START:
                return 'delayed_start'
            return 'off'

        if status == STATUS_ON:
            if device_type in [3, 4]:
                return 'on'
            if mode == MODE_BOIL:
                return 'boil'
            if mode == MODE_BOIL_AND_WARM:
                return "boil_and_warm"
            if mode == MODE_KEEP_WARM:
                return 'keep_warm'
            if mode == MODE_LIGHT:
                return 'light'

        return 'off'

