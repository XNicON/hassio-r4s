"""Extract fields present in Ready4Sky notifications without inventing state."""

from __future__ import annotations

from typing import Any


def _validate(*, frame: list[str], command: str, minimum_length: int) -> None:
    if len(frame) < minimum_length or frame[0] != "55" or frame[2] != command or frame[-1] != "aa":
        raise ValueError(f"Invalid Ready4Sky response for {command}")


def parse_status(*, device_type: int, frame: list[str]) -> dict[str, Any]:
    """Return only values carried by this device type's status response."""
    minimum_length = {0: 15, 1: 13, 2: 13, 3: 16, 4: 13, 5: 13}.get(device_type)
    if minimum_length is None:
        raise ValueError(f"Unsupported Ready4Sky device type: {device_type}")
    _validate(frame=frame, command="06", minimum_length=minimum_length)
    result: dict[str, Any] = {"status": frame[11]}
    if device_type in (0, 1, 2):
        result["mode"] = frame[3]
        result["current_temperature"] = int(frame[13 if device_type == 0 else 8], 16)
        if frame[5] != "00":
            result["target_temperature"] = int(frame[5], 16)
        if device_type in (1, 2) and len(frame) >= 20:
            # Panel lock lives in payload[7] (frame[10]): the app's parental
            # control field for G2xxS and the same slot plug/heat report their
            # lock in. Frame[6] is the lamp color interval, not the lock.
            result["button_lock"] = frame[10] == "01"
            result["boiling_adjustment"] = int(frame[16], 16) - 128
        if device_type in (1, 2):
            result["conf_sound_on"] = int(frame[7], 16) == 1
    elif device_type == 3:
        result.update(mode=frame[5], ionization=frame[14])
    elif device_type == 4:
        result["mode"] = frame[3]
    else:
        result.update(
            program=frame[3],
            subprogram=frame[4],
            reported_temperature=int(frame[5], 16),
            program_hours=int(frame[6], 16),
            program_minutes=int(frame[7], 16),
            timer_hours=int(frame[8], 16),
            timer_minutes=int(frame[9], 16),
            mode=frame[10]
        )
    return result


def parse_statistics(frame: list[str]) -> dict[str, int]:
    """Return the device-reported energy counter or start counter."""
    if len(frame) < 3:
        raise ValueError("Invalid Ready4Sky statistics response")
    if frame[2] == "47":
        _validate(frame=frame, command="47", minimum_length=18)
        if frame[4] != "00":
            raise ValueError("Device rejected heater statistics")
        return {
            "heater_runtime_seconds": int.from_bytes(bytes.fromhex("".join(frame[5:9])), "little"),
            "energy_wh": int.from_bytes(bytes.fromhex("".join(frame[9:13])), "little"),
            "relay_cycles": int.from_bytes(bytes.fromhex("".join(frame[13:17])), "little")
        }
    if frame[2] == "50":
        _validate(frame=frame, command="50", minimum_length=11)
        if frame[5] != "00":
            raise ValueError("Device rejected start statistics")
        return {"times_started": int.from_bytes(bytes.fromhex("".join(frame[6:10])), "little")}
    raise ValueError(f"Unsupported Ready4Sky statistics command: {frame[2]}")


def parse_version(frame: list[str]) -> dict[str, str]:
    """Return the firmware version reported by the device."""
    _validate(frame=frame, command="01", minimum_length=6)
    return {"firmware_version": f"{int(frame[3], 16)}.{int(frame[4], 16)}"}
