"""Capabilities of the device command sets implemented by the integration"""

from dataclasses import dataclass


@dataclass(frozen=True)
class DeviceCapabilities:
    """
    Describe supported features without conflating different wire formats
    """

    known: bool = False
    kettle: bool = False
    kettle_settings: bool = False
    clock: bool = False
    air_cleaner: bool = False
    power_switch: bool = False
    cooker: bool = False


DEVICE_CAPABILITIES = {
    0: DeviceCapabilities(
        known=True,
        kettle=True
    ),
    1: DeviceCapabilities(
        known=True,
        kettle=True,
        kettle_settings=True,
        clock=True
    ),
    2: DeviceCapabilities(
        known=True,
        kettle=True,
        kettle_settings=True,
        clock=True
    ),
    3: DeviceCapabilities(
        known=True,
        air_cleaner=True
    ),
    4: DeviceCapabilities(
        known=True,
        clock=True,
        power_switch=True
    ),
    5: DeviceCapabilities(
        known=True,
        cooker=True
    )
}
UNKNOWN_CAPABILITIES = DeviceCapabilities()
