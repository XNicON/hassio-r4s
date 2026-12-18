"""Pure classification of Ready4Sky Bluetooth discovery results"""

from dataclasses import dataclass
from enum import Enum
from collections.abc import Callable, Iterable, Mapping

from .devices import format_device_label


class DiscoveryStatus(Enum):
    """Classify a Bluetooth device for the setup UI"""

    SUPPORTED = "supported"
    CONFIGURED = "configured"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True, slots=True)
class DiscoveredDevice:
    """Represent one stable choice in the setup device list"""

    address: str
    name: str
    status: DiscoveryStatus

    @property
    def display_name(self) -> str:
        """Return a human-readable identity without a status suffix"""
        return f"{self.name} ({self.address})" if self.name else self.address


def classify_discovered_devices(
    *,
    discovered: Mapping[str, str],
    configured_macs: set[str],
    supported_names: set[str] | Mapping[str, object],
    normalize_mac: Callable[[str], str]
) -> list[DiscoveredDevice]:
    """Return every discovered device in the required setup order"""
    devices = []
    for address, name in discovered.items():
        if normalize_mac(address) in configured_macs:
            status = DiscoveryStatus.CONFIGURED
        elif name in supported_names:
            status = DiscoveryStatus.SUPPORTED
        else:
            status = DiscoveryStatus.UNSUPPORTED
        devices.append(
            DiscoveredDevice(
                address=address,
                name=name,
                status=status
            )
        )
    return sorted(
        devices,
        key=lambda device: (
            {
                DiscoveryStatus.SUPPORTED: 0,
                DiscoveryStatus.CONFIGURED: 1,
                DiscoveryStatus.UNSUPPORTED: 2
            }[device.status],
            device.display_name.casefold()
        )
    )


def build_device_choices(
    *,
    devices: Iterable[DiscoveredDevice],
    status_labels: Mapping[DiscoveryStatus, str],
    catalog: Mapping[str, Mapping[str, object]] | None = None,
    type_labels: Mapping[str, str] | None = None
) -> dict[str, str]:
    """Build stable select values with translated status labels"""
    return {
        device.address: (
            f"{format_device_label(device=catalog[device.name], address=device.address, type_label=(type_labels or {}).get(str(catalog[device.name].get('type', '')), ''))}"
            f" — {status_labels[device.status]}"
            if catalog and device.name in catalog
            else f"{device.display_name} — {status_labels[device.status]}"
        )
        for device in devices
    }
