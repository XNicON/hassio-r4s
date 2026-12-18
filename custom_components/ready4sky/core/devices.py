"""Каталог BLE-имён, моделей и реализованных наборов команд."""

def _device(
    *,
    brand: str,
    model: str,
    device_type: str,
    setcmd: str
) -> dict[str, str]:
    return {
        "brand": brand,
        "model": model,
        "type": device_type,
        "setcmd": setcmd
    }


def format_device_label(
    *,
    device: dict[str, str],
    address: str,
    type_label: str
) -> str:
    """Format a localized device label for setup and discovery screens."""
    return f"{type_label} {device['model']} ({address})"


DEVICES: dict[str, dict[str, str]] = {
    "RFS-KKL002": _device(brand="REDMOND", model="RK-G212S", device_type="kettle", setcmd="kettleType1"),
    "RFS-KKL003": _device(brand="REDMOND", model="RK-G214S", device_type="kettle", setcmd="kettleType1"),
    "RFS-KKL004": _device(brand="REDMOND", model="RK-G213S", device_type="kettle", setcmd="kettleType1"),
    "RK-G200S": _device(brand="REDMOND", model="RK-G200S", device_type="kettle", setcmd="kettleType2"),
    "RK-G200S-A": _device(brand="REDMOND", model="RK-G200S-A", device_type="kettle", setcmd="kettleType2"),
    "RK-G200S-E": _device(brand="REDMOND", model="RK-G200S-E", device_type="kettle", setcmd="kettleType2"),
    "RK-G201S": _device(brand="REDMOND", model="RK-G201S", device_type="kettle", setcmd="kettleType1"),
    "RK-G202S": _device(brand="REDMOND", model="RK-G202S", device_type="kettle", setcmd="kettleType1"),
    "RK-G203S": _device(brand="REDMOND", model="RK-G203S", device_type="kettle", setcmd="kettleType1"),
    "RK-G204S": _device(brand="REDMOND", model="RK-G204S", device_type="kettle", setcmd="kettleType1"),
    "RK-G210S": _device(brand="REDMOND", model="RK-G210S", device_type="kettle", setcmd="kettleType1"),
    "RK-G211S": _device(brand="REDMOND", model="RK-G211S", device_type="kettle", setcmd="kettleType1"),
    "RK-G233S": _device(brand="REDMOND", model="RK-G233S", device_type="kettle", setcmd="kettleType1"),
    "RK-G240S": _device(brand="REDMOND", model="RK-G240S", device_type="kettle", setcmd="kettleType1"),
    "RK-M136S": _device(brand="REDMOND", model="RK-M136S", device_type="kettle", setcmd="kettleType0"),
    "RK-M139S": _device(brand="REDMOND", model="RK-M139S", device_type="kettle", setcmd="kettleType0"),
    "RK-M170S": _device(brand="REDMOND", model="RK-M170S", device_type="kettle", setcmd="kettleType0"),
    "RK-M170S-A": _device(brand="REDMOND", model="RK-M170S-A", device_type="kettle", setcmd="kettleType0"),
    "RK-M171S": _device(brand="REDMOND", model="RK-M171S", device_type="kettle", setcmd="kettleType0"),
    "RK-M173S": _device(brand="REDMOND", model="RK-M173S", device_type="kettle", setcmd="kettleType0"),
    "RK-M215S": _device(brand="REDMOND", model="RK-M215S", device_type="kettle", setcmd="kettleType2"),
    "RK-M216S": _device(brand="REDMOND", model="RK-M216S", device_type="kettle", setcmd="kettleType2"),
    "RK-M216S-E": _device(brand="REDMOND", model="RK-M216S-E", device_type="kettle", setcmd="kettleType2"),
    "RAC-3706S": _device(brand="REDMOND", model="RAC-3706S", device_type="air_cleaner", setcmd="airCleanerType1"),
    "RFS-HPL001": _device(brand="REDMOND", model="RSP-303S", device_type="socket", setcmd="powerType1"),
    "RSP-100S": _device(brand="REDMOND", model="RSP-100S", device_type="socket", setcmd="powerType1"),
    "RSP-103S": _device(brand="REDMOND", model="RSP-103S", device_type="socket", setcmd="powerType1"),
    "RCH-7001S": _device(brand="REDMOND", model="RCH-7001S", device_type="heater", setcmd="powerType1"),
    "RFS-KMC002": _device(brand="REDMOND", model="RMC-M225S", device_type="cooker", setcmd="cookerType1"),
    "RMC-M223S": _device(brand="REDMOND", model="RMC-M223S", device_type="cooker", setcmd="cookerType1"),
    "RMC-M40S": _device(brand="REDMOND", model="RMC-M40S", device_type="cooker", setcmd="cookerType1"),
    "RMC-M800S": _device(brand="REDMOND", model="RMC-M800S", device_type="cooker", setcmd="cookerType1"),
    "RMC-M92S": _device(brand="REDMOND", model="RMC-M92S", device_type="cooker", setcmd="cookerType1"),
    "RMC-M92S-E": _device(brand="REDMOND", model="RMC-M92S-E", device_type="cooker", setcmd="cookerType1"),
}

SETCMD_PROTOCOL_TYPES = {
    "kettleType0": 0,
    "kettleType1": 1,
    "kettleType2": 2,
    "airCleanerType1": 3,
    "powerType1": 4,
    "cookerType1": 5
}


def protocol_type(device: dict[str, str] | None) -> int | None:
    """Return the runtime protocol identifier for a complete command set name."""
    if not device:
        return None

    return SETCMD_PROTOCOL_TYPES.get(device.get("setcmd", ""))


SUPPORTED_DEVICES = {name: protocol_type(info) for name, info in DEVICES.items()}
