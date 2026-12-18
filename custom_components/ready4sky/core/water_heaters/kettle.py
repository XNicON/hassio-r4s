from typing import Any

from homeassistant.components.water_heater import (
    WaterHeaterEntity,
    WaterHeaterEntityDescription,
    WaterHeaterEntityFeature,
    WaterHeaterServiceArgument
)
from homeassistant.const import PRECISION_WHOLE, STATE_OFF, UnitOfTemperature

from ..const import CONF_MAX_TEMP, CONF_MIN_TEMP, MODE_BOIL, MODE_BOIL_AND_WARM, MODE_KEEP_WARM, STATUS_OFF, STATUS_ON
from ..entity import Ready4SkyCoordinatorEntity
from ..scheduler import OperationPriority

STATE_BOIL = 'boil'
STATE_KEEP_WARM = 'keep_warm'
STATE_BOIL_AND_WARM = 'boil_and_warm'


class Ready4SkyKettle(Ready4SkyCoordinatorEntity, WaterHeaterEntity):
    def __init__(self, coordinator):
        super().__init__(coordinator)
        self.entity_description = WaterHeaterEntityDescription(
            key="kettle",
            translation_key="kettle",
        )

        self._attr_unique_id = self._build_unique_id("water_heater", self.entity_description.key)
        self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        self._attr_precision = PRECISION_WHOLE
        self._attr_min_temp = CONF_MIN_TEMP
        self._attr_max_temp = CONF_MAX_TEMP
        self._attr_target_temperature_step = 5
        self._attr_operation_list = [STATE_OFF, STATE_BOIL, STATE_KEEP_WARM, STATE_BOIL_AND_WARM]
        self._attr_supported_features = (
            WaterHeaterEntityFeature.TARGET_TEMPERATURE
            | WaterHeaterEntityFeature.OPERATION_MODE
            | WaterHeaterEntityFeature.ON_OFF
        )

    @property
    def native_current_temperature(self):
        return self.coordinator.data.get("current_temperature")

    @property
    def native_target_temperature(self):
        if self.current_operation not in (STATE_KEEP_WARM, STATE_BOIL_AND_WARM):
            selected = self.coordinator.data.get("selected_target_temperature")
            if selected is not None:
                return selected
        return self.coordinator.data.get("target_temperature", CONF_MIN_TEMP)

    @property
    def current_operation(self):
        if self.coordinator.data.get("status") == STATUS_ON:
            mode = self.coordinator.data.get("mode")
            if mode == MODE_BOIL:
                return STATE_BOIL
            if mode == MODE_BOIL_AND_WARM:
                return STATE_BOIL_AND_WARM
            if mode == MODE_KEEP_WARM:
                return STATE_KEEP_WARM
        return STATE_OFF

    async def async_set_operation_mode(self, operation_mode: str) -> None:
        if operation_mode == STATE_OFF:
            await self._optimistic_action(
                operation_key="control",
                action=self._device.modeOff,
                changes={"status": STATUS_OFF},
                replaces=frozenset({"temperature"})
            )
        elif operation_mode == STATE_BOIL:
            await self._optimistic_action(
                operation_key="control",
                action=self._device.modeOn,
                changes={"status": STATUS_ON, "mode": MODE_BOIL},
                replaces=frozenset({"temperature"})
            )
        elif operation_mode in (STATE_KEEP_WARM, STATE_BOIL_AND_WARM):
            mode = MODE_BOIL_AND_WARM if operation_mode == STATE_BOIL_AND_WARM else MODE_KEEP_WARM
            target_temperature = self.native_target_temperature
            await self._optimistic_action(
                operation_key="control",
                action=lambda: self._device.modeOn(
                    mode=mode,
                    temp=target_temperature
                ),
                changes={
                    "status": STATUS_ON,
                    "mode": mode,
                    "target_temperature": target_temperature
                },
                replaces=frozenset({"temperature"})
            )

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temperature = kwargs.get(WaterHeaterServiceArgument.TEMPERATURE)
        if temperature is None:
            return
        new_target_temperature = int(temperature)
        self._device.select_target_temperature(temperature=new_target_temperature)
        if self.current_operation in (STATE_KEEP_WARM, STATE_BOIL_AND_WARM):
            mode = MODE_BOIL_AND_WARM if self.current_operation == STATE_BOIL_AND_WARM else MODE_KEEP_WARM
            await self._optimistic_action(
                operation_key="control",
                action=lambda: self._device.modeOn(
                    mode=mode,
                    temp=new_target_temperature
                ),
                changes={
                    "status": STATUS_ON,
                    "mode": mode,
                    "target_temperature": new_target_temperature
                },
                replaces=frozenset({"temperature"})
            )
        elif self.current_operation == STATE_OFF and self.coordinator.data.get("status") != STATUS_ON:
            await self._optimistic_action(
                operation_key="temperature",
                action=lambda: self._device.setTemperatureHeat(
                    temp=new_target_temperature
                ),
                changes={"target_temperature": new_target_temperature},
                priority=OperationPriority.NORMAL
            )

    async def async_turn_on(self):
        await self.async_set_operation_mode(STATE_BOIL)

    async def async_turn_off(self):
        await self.async_set_operation_mode(STATE_OFF)
