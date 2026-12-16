#!/usr/local/bin/python3
# coding: utf-8

from homeassistant.components.fan import FanEntity, FanEntityDescription, FanEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util.percentage import (
    ordered_list_item_to_percentage,
    percentage_to_ordered_list_item
)

from . import Ready4SkyRuntimeData
from .core.const import MODE_BOIL, STATUS_OFF, STATUS_ON
from .core.entity import Ready4SkyCoordinatorEntity

FAN_SPEEDS = ["01", "02", "03", "04", "05", "06"]


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback
) -> None:
    runtime_data: Ready4SkyRuntimeData = config_entry.runtime_data
    coordinator = runtime_data.coordinator
    if coordinator.device._type == 3:
        async_add_entities([Ready4SkyFan(coordinator)])


class Ready4SkyFan(Ready4SkyCoordinatorEntity, FanEntity):
    def __init__(self, coordinator):
        super().__init__(coordinator)
        self.entity_description = FanEntityDescription(
            key="fan_on",
            translation_key="fan",
            icon="mdi:fan"
        )
        self._attr_unique_id = self._build_unique_id(
            "fan",
            self.entity_description.key
        )
        self._attr_speed_count = len(FAN_SPEEDS)
        self._attr_supported_features = FanEntityFeature.SET_SPEED

    @property
    def is_on(self):
        return self.coordinator.data.get("status") == STATUS_ON

    @property
    def percentage(self) -> int:
        if not self.is_on:
            return 0
        mode = self.coordinator.data.get("mode", MODE_BOIL)
        speed = "01" if mode == MODE_BOIL else mode
        if speed not in FAN_SPEEDS:
            return 0
        return ordered_list_item_to_percentage(FAN_SPEEDS, speed)

    async def async_set_percentage(self, percentage: int) -> None:
        if percentage <= 0:
            await self.async_turn_off()
            return
        speed = percentage_to_ordered_list_item(FAN_SPEEDS, percentage)
        await self._optimistic_action(
            operation_key="control",
            action=lambda: self._device.modeFan(speed),
            changes={"status": STATUS_ON, "mode": speed}
        )

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs
    ) -> None:
        requested_percentage = percentage or self.percentage or 1
        await self.async_set_percentage(requested_percentage)

    async def async_turn_off(self, **kwargs) -> None:
        await self._optimistic_action(
            operation_key="control",
            action=self._device.modeOff,
            changes={"status": STATUS_OFF}
        )
