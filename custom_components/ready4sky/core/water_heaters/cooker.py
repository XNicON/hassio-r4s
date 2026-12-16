from homeassistant.components.water_heater import (
    WaterHeaterEntity,
    WaterHeaterEntityDescription,
    WaterHeaterEntityFeature,
    WaterHeaterServiceArgument
)
from homeassistant.const import STATE_OFF, UnitOfTemperature

from ..const import (
    COOKER_STATUS_DELAYED_START,
    COOKER_STATUS_KEEP_WARM,
    STATUS_OFF,
    STATUS_ON,
)
from ..entity import Ready4SkyCoordinatorEntity
from ..r4sconst import COOKER_PROGRAMS
from ..scheduler import OperationPriority

STATE_BOIL = 'boil'
STATE_KEEP_WARM = 'keep_warm'
OPERATIONS_LIST = list(COOKER_PROGRAMS.keys())
OPERATIONS_LIST.append(STATE_OFF)

OPERATION_PROGRAM = "program"
OPERATION_POWER = "power"
OPERATION_TEMPERATURE = "temperature"
OPERATION_TIMER = "timer"
PROGRAM_DEPENDENT_OPERATIONS = frozenset({
    OPERATION_TEMPERATURE,
    OPERATION_TIMER
})


class Ready4SkyCooker(Ready4SkyCoordinatorEntity, WaterHeaterEntity):
    def __init__(self, coordinator):
        super().__init__(coordinator)
        self.entity_description = WaterHeaterEntityDescription(
            key="cooker",
            translation_key="cooker",
            icon="mdi:chef-hat"
        )

        self._attr_unique_id = self._build_unique_id("water_heater", self.entity_description.key)
        self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        self._attr_min_temp = 30
        self._attr_max_temp = 180
        self._attr_target_temperature_step = 5
        self._attr_operation_list = OPERATIONS_LIST
        self._attr_supported_features = (
            WaterHeaterEntityFeature.TARGET_TEMPERATURE
            | WaterHeaterEntityFeature.OPERATION_MODE
            | WaterHeaterEntityFeature.ON_OFF
        )

    @property
    def native_target_temperature(self):
        return self.coordinator.data.get("target_temperature", 30)

    @property
    def native_current_temperature(self):
        return self.coordinator.data.get("current_temperature")

    @property
    def current_operation(self):
        data = self.coordinator.data
        status = data.get("status")

        if status in [STATUS_ON, COOKER_STATUS_KEEP_WARM, COOKER_STATUS_DELAYED_START]:
            prog = data.get("program")
            for key, value in COOKER_PROGRAMS.items():
                if value[0] == prog:
                    return key
            return 'manual'

        return STATE_OFF

    async def async_set_operation_mode(self, operation_mode):
        if operation_mode == STATE_OFF:
            await self._optimistic_action(
                operation_key=OPERATION_POWER,
                action=self._device.modeOff,
                changes={"status": STATUS_OFF},
                replaces=frozenset({
                    OPERATION_PROGRAM,
                    *PROGRAM_DEPENDENT_OPERATIONS
                })
            )
        else:
            program = COOKER_PROGRAMS[operation_mode]
            await self._optimistic_action(
                operation_key=OPERATION_PROGRAM,
                action=lambda: self._device.modeOnCook(
                    prog=program[0],
                    sprog=program[1],
                    temp=program[2],
                    hours=program[3],
                    minutes=program[4],
                    dhours=program[5],
                    dminutes=program[6],
                    heat=program[7]
                ),
                changes={
                    "status": STATUS_ON,
                    "program": program[0],
                    "subprogram": program[1],
                    "target_temperature": int(program[2], 16),
                    "program_hours": int(program[3], 16),
                    "program_minutes": int(program[4], 16),
                    "timer_hours": int(program[5], 16),
                    "timer_minutes": int(program[6], 16)
                },
                replaces=frozenset({
                    OPERATION_POWER,
                    *PROGRAM_DEPENDENT_OPERATIONS
                })
            )

    async def async_set_manual_program(self, prog=None, subprog=None, temp=None, hours=None, minutes=None, dhours=None, dminutes=None, heat=None):
        if prog is None or subprog is None or temp is None or hours is None or minutes is None or dhours is None or dminutes is None or heat is None:
            return

        progh = self._device.decToHex(prog)
        subprogh = self._device.decToHex(subprog)
        temph = self._device.decToHex(temp)
        hoursh = self._device.decToHex(hours)
        minutesh = self._device.decToHex(minutes)
        dhoursh = self._device.decToHex(dhours)
        dminutesh = self._device.decToHex(dminutes)
        heath = self._device.decToHex(heat)
        await self._optimistic_action(
            operation_key=OPERATION_PROGRAM,
            action=lambda: self._device.modeOnCook(
                prog=progh,
                sprog=subprogh,
                temp=temph,
                hours=hoursh,
                minutes=minutesh,
                dhours=dhoursh,
                dminutes=dminutesh,
                heat=heath
            ),
            changes={
                "status": STATUS_ON,
                "program": progh,
                "subprogram": subprogh,
                "target_temperature": int(temp),
                "program_hours": int(hours),
                "program_minutes": int(minutes),
                "timer_hours": int(dhours),
                "timer_minutes": int(dminutes)
            },
            replaces=frozenset({
                OPERATION_POWER,
                *PROGRAM_DEPENDENT_OPERATIONS
            })
        )

    async def async_set_timer(self, hours=None, minutes=None):
        if hours is None or minutes is None:
            return

        hoursh = self._device.decToHex(hours)
        minutesh = self._device.decToHex(minutes)
        await self._optimistic_action(
            operation_key=OPERATION_TIMER,
            action=lambda: self._device.modeTimeCook(
                hours=hoursh,
                minutes=minutesh
            ),
            changes={
                "program_hours": int(hours),
                "program_minutes": int(minutes)
            },
            priority=OperationPriority.NORMAL,
            after_if_present=frozenset({OPERATION_PROGRAM})
        )

    async def async_set_temperature(self, **kwargs):
        temperature = kwargs.get(WaterHeaterServiceArgument.TEMPERATURE)
        if temperature is None:
            return

        await self._optimistic_action(
            operation_key=OPERATION_TEMPERATURE,
            action=lambda: self._device.modeTempCook(
                temp=self._device.decToHex(int(temperature))
            ),
            changes={"target_temperature": int(temperature)},
            priority=OperationPriority.HIGH,
            after_if_present=frozenset({OPERATION_PROGRAM})
        )

    async def async_turn_on(self):
        await self.async_set_operation_mode(next(iter(COOKER_PROGRAMS.keys())))

    async def async_turn_off(self):
        await self.async_set_operation_mode(STATE_OFF)
